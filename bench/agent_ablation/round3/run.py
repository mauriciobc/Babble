#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run round 3 replicates: one fresh `claude -p` session per tree.

    python3 bench/agent_ablation/round3/run.py [--id rXXXX ...] [--jobs 3]
    python3 bench/agent_ablation/round3/run.py --print-command
    python3 bench/agent_ablation/round3/run.py --canary "prompt" --tree DIR

Each session runs inside bwrap (tmpfs HOME, the tree at HOME/work) and
headless mutter (1280x1024). Nothing is pushed; each run is capped at 60
minutes of wall clock. Saves transcript.jsonl, final.txt, stderr.txt and
meta.json under runs/<id>/. The scored artifact is the tree the run leaves,
whatever the exit.
"""
import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

WALL_CLOCK_S = 3600
BUDGET_USD = '20'
ALLOWED = ','.join((
    'Read(./**)', 'Edit(./**)', 'Write(./**)', 'Glob(./**)', 'Grep(./**)',
    'Bash(meson *)', 'Bash(ruff *)', 'Bash(git status*)', 'Bash(git diff)',
    'Bash(git diff -- *)', 'Bash(python3 src/*)', 'Bash(ls *)'))


def command(budget=BUDGET_USD):
    """The claude argv; the prompt is appended after "--" (the tool lists
    are variadic and would swallow it otherwise)."""
    return ['claude', '-p', '--model', common.MODEL,
            '--output-format', 'stream-json', '--verbose',
            '--disable-slash-commands', '--strict-mcp-config',
            '--mcp-config', '{"mcpServers":{}}',
            '--setting-sources', 'project,local',
            '--tools', 'Read,Edit,Write,Glob,Grep,Bash',
            '--permission-mode', 'dontAsk',
            '--no-session-persistence',
            '--max-budget-usd', str(budget),
            '--allowedTools', ALLOWED]


def summarize(path):
    """(final text, result-event facts, init model) from a transcript."""
    final, facts, model, init_seen = '', {}, None, False
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get('type') == 'system' \
                    and event.get('subtype') == 'init':
                init_seen, model = True, event.get('model')
            if event.get('type') == 'result':
                final = event.get('result') or ''
                facts = {k: event.get(k) for k in (
                    'subtype', 'is_error', 'total_cost_usd', 'num_turns')}
    return final, facts, model, init_seen


def start(prompt, tree, stage, out, timeout, budget=BUDGET_USD):
    """Run the sandboxed session; returns (returncode, timed_out)."""
    timed_out = False
    with open(out / 'transcript.jsonl', 'w') as transcript, \
            open(out / 'stderr.txt', 'w') as stderr:
        proc = subprocess.Popen(
            # mutter does not hand its stdin to the child, so the prompt is
            # a positional argument after "--" (it is short).
            common.sandbox(command(budget) + ['--', prompt], tree, stage,
                           mutter=True),
            env=common.clean_env(), text=True, stdin=subprocess.DEVNULL,
            stdout=transcript, stderr=stderr, start_new_session=True)
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
    return proc.returncode, timed_out


def run_one(run_id, lay, timeout=WALL_CLOCK_S):
    tree = lay['trees'] / run_id
    out = lay['runs'] / run_id
    out.mkdir(parents=True, exist_ok=True)
    task = common.read_json(lay['index'])[run_id]['task']
    stage = common.stage_claude_json(lay['stage'] / run_id / 'claude.json')
    started = time.time()
    code, timed_out = start(common.task_prompt(task), tree, stage, out,
                            timeout)
    final, facts, model, init_seen = summarize(out / 'transcript.jsonl')
    (out / 'final.txt').write_text(final, encoding='utf-8')
    common.write_json(out / 'meta.json', {
        'id': run_id, 'task': task, 'exit': code, 'timed_out': timed_out,
        'seconds': round(time.time() - started, 1),
        'init_seen': init_seen, 'init_model': model,
        'model_ok': bool(model) and 'sonnet-5-5' in model, **facts})
    return run_id, code, timed_out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--id', action='append')
    parser.add_argument('--jobs', type=int, default=3)
    parser.add_argument('--root')
    parser.add_argument('--print-command', action='store_true')
    parser.add_argument('--canary', help='a harmless prompt; needs --tree')
    parser.add_argument('--tree')
    parser.add_argument('--out', help='canary output folder')
    args = parser.parse_args()
    if args.print_command:
        print(' '.join(shlex.quote(a) for a in common.sandbox(
            command(), Path('<tree>'), Path('<stage>'), mutter=True)))
        return
    if args.canary:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        stage = common.stage_claude_json(out / 'claude.json')
        print(start(args.canary, Path(args.tree), stage, out, 900, 1))
        return
    lay = common.layout(args.root)
    ids = args.id or sorted(common.read_json(lay['index']))
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for run_id, code, timed_out in pool.map(
                lambda i: run_one(i, lay), ids):
            print('%s exit=%s timed_out=%s' % (run_id, code, timed_out))


if __name__ == '__main__':
    main()
