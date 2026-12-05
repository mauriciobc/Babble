#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run round 3 replicates: one fresh `claude -p` session per tree.

    python3 bench/agent_ablation/round3/run.py [--id rXXXX ...] [--jobs 3]
    python3 bench/agent_ablation/round3/run.py --print-command

The session runs inside headless mutter (1280x1024) so display tests work
for the agent. Nothing is pushed; each run is capped at 60 minutes of wall
clock. Saves transcript.jsonl, final.txt, stderr.txt and meta.json under
runs/<id>/.
"""
import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

WALL_CLOCK_S = 3600
BUDGET_USD = '20'
ALLOWED = ','.join((
    'Read', 'Edit', 'Write', 'Glob', 'Grep',
    'Bash(meson *)', 'Bash(ruff *)', 'Bash(git diff*)', 'Bash(git status*)',
    'Bash(python3 *)', 'Bash(ls *)'))


def command():
    """The claude argv; the prompt goes in on stdin (the tool lists are
    variadic and would swallow a positional prompt)."""
    return ['claude', '-p', '--model', common.MODEL,
            '--output-format', 'stream-json', '--verbose',
            '--disable-slash-commands', '--strict-mcp-config',
            '--mcp-config', '{"mcpServers":{}}',
            '--setting-sources', 'project,local',
            '--permission-mode', 'dontAsk',
            '--no-session-persistence',
            '--max-budget-usd', BUDGET_USD,
            '--allowedTools', ALLOWED]


def run_one(run_id, lay, timeout=WALL_CLOCK_S):
    tree = lay['trees'] / run_id
    out = lay['runs'] / run_id
    out.mkdir(parents=True, exist_ok=True)
    task = common.read_json(lay['index'])[run_id]['task']
    prompt = common.task_prompt(task)
    started = time.time()
    timed_out = False
    with tempfile.TemporaryDirectory() as runtime, \
            open(out / 'transcript.jsonl', 'w') as transcript, \
            open(out / 'stderr.txt', 'w') as stderr:
        env = {**os.environ, 'XDG_RUNTIME_DIR': runtime}
        proc = subprocess.Popen(
            list(common.MUTTER) + command(), cwd=tree, env=env, text=True,
            stdin=subprocess.PIPE, stdout=transcript, stderr=stderr,
            start_new_session=True)
        try:
            proc.communicate(prompt, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
    final = ''
    with open(out / 'transcript.jsonl', encoding='utf-8') as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get('type') == 'result':
                final = event.get('result') or ''
    (out / 'final.txt').write_text(final, encoding='utf-8')
    common.write_json(out / 'meta.json', {
        'id': run_id, 'task': task, 'exit': proc.returncode,
        'timed_out': timed_out, 'seconds': round(time.time() - started, 1),
        'model': common.MODEL})
    return run_id, proc.returncode, timed_out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--id', action='append')
    parser.add_argument('--jobs', type=int, default=3)
    parser.add_argument('--root')
    parser.add_argument('--print-command', action='store_true')
    args = parser.parse_args()
    if args.print_command:
        print(' '.join(shlex.quote(a) for a in
                       list(common.MUTTER) + command()))
        return
    lay = common.layout(args.root)
    ids = args.id or sorted(common.read_json(lay['index']))
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for run_id, code, timed_out in pool.map(
                lambda i: run_one(i, lay), ids):
            print('%s exit=%s timed_out=%s' % (run_id, code, timed_out))


if __name__ == '__main__':
    main()
