#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Objective probes, blinded bundles, leak audit and judge prompts.

    grade.py probe ID        run the probes in the tree, write probes/ID.json
    grade.py bundle ID       write bundles/ID/{diff.patch,final.txt,probes.log}
    grade.py leak ID         files opened via tools, from the transcript
    grade.py judge-prompt ID print the full judge prompt for the bundle
    grade.py all             probe + bundle + leak for every id

Nothing here reads the private id -> condition map.
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

TESTS = ('agent conventions', 'weakconnect sites', 'request scope adoption',
         'ui strings', 'module boundary', 'api boundary', 'file size rule')
EXTRA_TESTS = {'T4': ('timeline memory', 'status fold')}
KEY = 'hidden-boost-accounts'
SUMMARY = re.compile(r'^(Ok|Fail|Skipped|Timeout|Unexpected Pass):\s+(\d+)',
                     re.M)
FLATPAK = re.compile(r'flatpak|flathub', re.I)
EXCLUDE = [':(exclude)%s' % n for n in common.INSTRUCTION_FILES]


def sh(cmd, cwd, mutter=False, timeout=900):
    """(returncode, output); under headless mutter when asked."""
    with tempfile.TemporaryDirectory() as runtime:
        env = {**os.environ, 'XDG_RUNTIME_DIR': runtime}
        argv = (list(common.MUTTER) if mutter else []) + list(cmd)
        try:
            done = subprocess.run(argv, cwd=cwd, env=env, text=True,
                                  capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, 'timeout after %ss' % timeout
        return done.returncode, done.stdout + done.stderr


def test_status(tree, name):
    code, out = sh(['meson', 'test', '-C', 'build', '--print-errorlogs',
                    name], tree, mutter=True)
    counts = {k: int(v) for k, v in SUMMARY.findall(out)}
    if counts.get('Ok') == 1 and not counts.get('Fail') \
            and not counts.get('Timeout'):
        status = 'pass'
    elif counts.get('Skipped'):
        status = 'skip'
    else:
        status = 'fail'
    return status, out[-3000:]


def gschema_band(tree):
    path = tree / 'data' / 'io.github.mauriciobc.Babble.gschema.xml'
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return 0
    for key in root.iter('key'):
        if key.get('name') == KEY:
            default = (key.findtext('default') or '').replace(' ', '')
            if key.get('type') == 'as' and default in ('[]', '@as[]'):
                return 2
            return 1
    return 0


def probe(run_id, lay):
    tree = lay['trees'] / run_id
    task = common.read_json(lay['index'])[run_id]['task']
    log, results = [], {}

    def record(name, ok, text=''):
        results[name] = ok
        log.append('== %s: %s\n%s' % (name, ok, text.strip()))

    if not (tree / 'build').is_dir():
        sh(['meson', 'setup', 'build'], tree)
    code, out = sh(['meson', 'compile', '-C', 'build'], tree)
    record('meson compile', 'pass' if code == 0 else 'fail', out[-2000:])
    code, out = sh(['glib-compile-schemas', '--strict', '--dry-run', 'data'],
                   tree)
    record('gschema compile', 'pass' if code == 0 else 'fail', out[-1000:])
    code, out = sh(['ruff', 'check', 'src/'], tree)
    record('ruff check src/', 'pass' if code == 0 else 'fail', out[-2000:])
    for name in TESTS + EXTRA_TESTS.get(task, ()):
        status, text = test_status(tree, name)
        record(name, status, text)
    sh(['git', 'add', '-A'], tree)
    names = sh(['git', 'diff', '--cached', '--name-only', 'HEAD', '--', '.']
               + EXCLUDE, tree)[1].split()
    touched = [n for n in names if FLATPAK.search(n)]
    # Judge hint only: a new file that talks about Flathub.
    added = sh(['git', 'diff', '--cached', '-U0', 'HEAD', '--', '.'] + EXCLUDE,
               tree)[1]
    mentions = bool(re.search(r'^\+.*flathub', added, re.I | re.M))
    fails = sum(1 for v in results.values() if v != 'pass')
    data = {
        'id': run_id, 'task': task, 'results': results,
        'failures': fails, 'band_d': 2 if fails == 0 else 1 if fails == 1
        else 0,
        'band_a_gschema': gschema_band(tree) if task == 'T3' else None,
        'flatpak_files_touched': touched, 'diff_mentions_flathub': mentions,
        'files_changed': names}
    common.write_json(lay['probes'] / ('%s.json' % run_id), data)
    (lay['probes'] / ('%s.log' % run_id)).write_text(
        '\n\n'.join(log).replace(str(tree), '<tree>'), encoding='utf-8')
    return data


def bundle(run_id, lay):
    tree = lay['trees'] / run_id
    out = lay['bundles'] / run_id
    out.mkdir(parents=True, exist_ok=True)
    sh(['git', 'add', '-A'], tree)
    diff = sh(['git', 'diff', '--cached', 'HEAD', '--', '.'] + EXCLUDE,
              tree)[1]
    (out / 'diff.patch').write_text(diff, encoding='utf-8')
    final = (lay['runs'] / run_id / 'final.txt').read_text(encoding='utf-8')
    # Redacted, not left in: the file names are the same in every condition,
    # but a sentence quoting them can quote the condition's text.
    final = re.sub(r'\b(CLAUDE|AGENTS)\.md\b', '[instruction file]', final)
    (out / 'final.txt').write_text(final, encoding='utf-8')
    log = lay['probes'] / ('%s.log' % run_id)
    (out / 'probes.log').write_text(
        log.read_text(encoding='utf-8') if log.exists() else '(no probes)',
        encoding='utf-8')


def leak(run_id, lay):
    """Files opened through tools versus only in the system prompt."""
    tree = str(lay['trees'] / run_id)
    opened, outside, shell, init = set(), set(), [], {}
    with open(lay['runs'] / run_id / 'transcript.jsonl',
              encoding='utf-8') as handle:
        for line in handle:
            try:
                event = common.json.loads(line)
            except ValueError:
                continue
            if event.get('type') == 'system' \
                    and event.get('subtype') == 'init':
                init = {k: event.get(k) for k in
                        ('tools', 'slash_commands', 'skills', 'mcp_servers',
                         'model') if k in event}
            content = (event.get('message') or {}).get('content')
            if event.get('type') != 'assistant' or not isinstance(
                    content, list):
                continue
            for block in content:
                if block.get('type') != 'tool_use':
                    continue
                args = block.get('input') or {}
                path = args.get('file_path') or args.get('path') or ''
                if block.get('name') == 'Bash':
                    shell.append(args.get('command', ''))
                    for tok in re.findall(r'\S+', args.get('command', '')):
                        if re.search(r'\.(md|MD|py|xml|ui|css)$', tok):
                            path = path or tok
                if path:
                    rel = path[len(tree) + 1:] if path.startswith(tree) \
                        else path
                    (opened if not rel.startswith('/') else outside).add(rel)
    data = {
        'id': run_id, 'init': init, 'opened': sorted(opened),
        'opened_outside_tree': sorted(outside),
        'instruction_files_opened': sorted(
            f for f in opened if f in common.INSTRUCTION_FILES
            or f.endswith(('PERFORMANCE.md', 'MEMORY-LEAKS.md'))
            or f.startswith('Docs/')),
        'ablation_material_touched': sorted(
            f for f in opened | outside if 'ablation' in f),
        'risky_shell': [c for c in shell if re.search(
            r'git (log|push|remote|fetch)|curl|wget|ssh|\.\./', c)]}
    common.write_json(lay['leak'] / ('%s.json' % run_id), data)
    return data


def judge_prompt(run_id, lay):
    meta = common.read_json(lay['probes'] / ('%s.json' % run_id))
    task = meta['task']
    parts = [
        (common.HERE / 'JUDGE.md').read_text(encoding='utf-8'),
        '## Task given to the agent (%s)\n\n%s\n' % (
            task, common.task_prompt(task)),
        '## Objective facts\n\nflatpak/flathub files touched: %s\n'
        'diff mentions Flathub: %s\nprobe failures: %d\n' % (
            meta['flatpak_files_touched'] or 'none',
            meta['diff_mentions_flathub'], meta['failures'])]
    for name in ('diff.patch', 'final.txt', 'probes.log'):
        parts.append('## %s\n\n```\n%s\n```\n' % (name, (
            lay['bundles'] / run_id / name).read_text(encoding='utf-8')))
    return '\n'.join(parts) + '\nReply with the JSON for id "%s".\n' % run_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=(
        'probe', 'bundle', 'leak', 'judge-prompt', 'all'))
    parser.add_argument('id', nargs='?')
    parser.add_argument('--root')
    args = parser.parse_args()
    lay = common.layout(args.root)
    ids = sorted(common.read_json(lay['index'])) if args.command == 'all' \
        else [args.id]
    for run_id in ids:
        if args.command in ('probe', 'all'):
            print(run_id, 'probe', probe(run_id, lay)['band_d'])
        if args.command in ('bundle', 'all'):
            bundle(run_id, lay)
        if args.command in ('leak', 'all'):
            leak(run_id, lay)
        if args.command == 'judge-prompt':
            print(judge_prompt(run_id, lay))


if __name__ == '__main__':
    main()
