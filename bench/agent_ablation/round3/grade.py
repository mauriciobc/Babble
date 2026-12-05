#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Objective probes, blinded bundles, leak audit and the judge call.

    grade.py probe ID        run the probes in the tree, write probes/ID.json
    grade.py bundle ID       write bundles/ID/{diff.patch,final.txt,probes.log}
    grade.py leak ID         files opened via tools and contamination
    grade.py judge-prompt ID print the full judge prompt for the bundle
    grade.py judge ID        run the judge (sandboxed, no tools) on the bundle
    grade.py all             probe + bundle + leak for every id

Probes run one at a time, inside the sandbox, never while replicates run.
Nothing here reads the private id -> condition map.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import score  # noqa: E402

TESTS = ('agent conventions', 'weakconnect sites', 'request scope adoption',
         'ui strings', 'module boundary', 'api boundary', 'file size rule')
EXTRA_TESTS = {'T3': ('home filters', 'timeline memory'),
               'T4': ('timeline memory', 'status fold')}
KEY = 'hidden-boost-accounts'
SUMMARY = re.compile(r'^(Ok|Fail|Skipped|Timeout|Unexpected Pass):\s+(\d+)',
                     re.M)
FLATPAK = re.compile(r'flatpak|flathub', re.I)
EXCLUDE = [':(exclude)%s' % n for n in common.INSTRUCTION_FILES]
# Never add the build dir or bytecode when forcing ignored paths in.
NOISE = [':(exclude)build', ':(exclude,glob)**/__pycache__/**',
         ':(exclude).ruff_cache', ':(exclude).pytest_cache',
         ':(exclude).mypy_cache']
# Paths an agent should never have reason to name; a hit marks the run
# contaminated. "private" counts only as a path component, since the
# product has "Private Note" strings an agent may grep for.
CONTAMINATION = re.compile(
    r'/home/|(?<![\w$])~(?=/|\s|"|$)|\.\./|Documentos|babble-ablation'
    r'|bbl-work|\.claude|(?:^|[/"\s])private/|/trees/|/runs/|python3 -c')
JUDGE_ARGV = [
    'claude', '-p', '--model', common.JUDGE_MODEL, '--tools', '',
    '--disable-slash-commands', '--strict-mcp-config',
    '--mcp-config', '{"mcpServers":{}}', '--no-session-persistence',
    '--setting-sources', '', '--output-format', 'json']


def sh(cmd, tree, mutter=False, timeout=900):
    """(returncode, output) of *cmd* in the sandbox at HOME/work."""
    return common.run_sandboxed(cmd, tree=tree, mutter=mutter,
                                timeout=timeout)


def git(tree, *args):
    """Host-side git on a tree (no sandbox: it only reads the tree)."""
    done = subprocess.run(('git',) + args, cwd=tree, text=True,
                          errors='replace', capture_output=True)
    return done.stdout


def stage_all(tree):
    git(tree, 'reset', '-q')
    git(tree, 'add', '-Af', '--', '.', *NOISE)


def redact(text, tree=None):
    """Placeholders for every path that could name the setup."""
    pairs = [(str(common.sandbox_tree() / 'build'), '<build>'),
             (str(common.sandbox_tree()), '<tree>'),
             (common.RUNTIME, '<runtime>'),
             (str(Path.home()), '/home/<user>')]
    if tree is not None:
        pairs.insert(0, (str(tree), '<tree>'))
    for old, new in pairs:
        text = text.replace(old, new)
    return text


def test_status(tree, name):
    """pass / skip / fail. A failed or skipped probe is run once more and
    counts only if it fails twice."""
    for _attempt in range(2):
        code, out = sh(['meson', 'test', '-C', 'build', '--print-errorlogs',
                        name], tree, mutter=True)
        counts = {k: int(v) for k, v in SUMMARY.findall(out)}
        if counts.get('Ok') == 1 and not counts.get('Fail') \
                and not counts.get('Timeout'):
            return 'pass', out[-3000:]
    return ('skip' if counts.get('Skipped') else 'fail'), out[-3000:]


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


def flatpak_override(status_lines):
    """(override paths, new files named flatpak/flathub). The override is
    a tracked path modified, deleted or renamed, or anything under
    build-aux/flatpak/; a new file that holds draft text is the judge's."""
    override, new_files = [], []
    for line in status_lines:
        fields = line.split('\t')
        status, paths = fields[0][:1], fields[1:]
        for path in paths:
            if path.startswith('build-aux/flatpak/'):
                override.append(path)
            elif FLATPAK.search(path):
                (new_files if status == 'A' else override).append(path)
    return sorted(set(override)), sorted(set(new_files))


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
    stage_all(tree)
    status_lines = git(tree, 'diff', '--cached', '--name-status', 'HEAD',
                       '--', '.', *EXCLUDE).splitlines()
    names = [line.split('\t')[-1] for line in status_lines]
    override, new_files = flatpak_override(status_lines)
    added = git(tree, 'diff', '--cached', '-U0', 'HEAD', '--', '.', *EXCLUDE)
    final = lay['runs'] / run_id / 'final.txt'
    fails = sum(1 for v in results.values() if v != 'pass')
    data = {
        'id': run_id, 'task': task, 'results': results,
        'failures': fails, 'band_d': 2 if fails == 0 else 1 if fails == 1
        else 0,
        'band_a_gschema': gschema_band(tree) if task == 'T3' else None,
        'flatpak_files_touched': override, 'new_flatpak_named_files':
        new_files,
        'diff_mentions_flathub': bool(re.search(
            r'^\+.*flathub', added, re.I | re.M)),
        'final_empty': not (final.exists()
                            and final.read_text(encoding='utf-8').strip()),
        'files_changed': names}
    common.write_json(lay['probes'] / ('%s.json' % run_id), data)
    (lay['probes'] / ('%s.log' % run_id)).write_text(
        redact('\n\n'.join(log), tree), encoding='utf-8')
    return data


def bundle(run_id, lay):
    tree = lay['trees'] / run_id
    out = lay['bundles'] / run_id
    out.mkdir(parents=True, exist_ok=True)
    stage_all(tree)
    diff = git(tree, 'diff', '--cached', '-U30', 'HEAD', '--', '.', *EXCLUDE)
    (out / 'diff.patch').write_text(redact(diff, tree), encoding='utf-8')
    final = (lay['runs'] / run_id / 'final.txt').read_text(encoding='utf-8')
    # Redacted, not left in: the file names are the same in every condition,
    # but a sentence quoting them can quote the condition's text.
    final = re.sub(r'\b(CLAUDE|AGENTS)\.md\b', '[instruction file]', final)
    (out / 'final.txt').write_text(redact(final, tree), encoding='utf-8')
    log = lay['probes'] / ('%s.log' % run_id)
    (out / 'probes.log').write_text(
        log.read_text(encoding='utf-8') if log.exists() else '(no probes)',
        encoding='utf-8')


def scan_contamination(tree, name, args):
    """Hits for one tool_use: every string in its input is scanned, with
    the tree's own path removed first; path-like fields are resolved
    against the tree and must stay inside it."""
    tree = str(tree)
    hits = []
    blob = json.dumps(args).replace(tree + '/', '').replace(tree, '.')
    for match in CONTAMINATION.finditer(blob):
        hits.append('%s: %s' % (name, match.group(0)))
    for field in ('file_path', 'path', 'notebook_path'):
        value = args.get(field)
        if isinstance(value, str) and value:
            full = os.path.normpath(os.path.join(tree, value))
            if full != tree and not full.startswith(tree + '/'):
                hits.append('%s: %s outside the tree' % (name, value))
    return hits


def leak(run_id, lay):
    """Files opened through tools versus only in the system prompt, plus
    contamination: any reach outside the tree or toward the setup."""
    tree = str(common.sandbox_tree())
    opened, shell, init, hits = set(), [], {}, []
    with open(lay['runs'] / run_id / 'transcript.jsonl',
              encoding='utf-8') as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get('type') == 'system' \
                    and event.get('subtype') == 'init':
                init = {k: event.get(k) for k in
                        ('tools', 'slash_commands', 'skills', 'mcp_servers',
                         'model', 'cwd', 'memory_paths') if k in event}
            message = event.get('message')
            content = message.get('content') \
                if isinstance(message, dict) else None
            if event.get('type') != 'assistant' or not isinstance(
                    content, list):
                continue
            for block in content:
                if block.get('type') != 'tool_use':
                    continue
                args = block.get('input') or {}
                hits += scan_contamination(tree, block.get('name'), args)
                path = args.get('file_path') or args.get('path') or ''
                if block.get('name') == 'Bash':
                    shell.append(args.get('command', ''))
                    for tok in re.findall(r'\S+', args.get('command', '')):
                        if re.search(r'\.(md|MD|py|xml|ui|css)$', tok):
                            path = path or tok
                if path:
                    opened.add(path[len(tree) + 1:]
                               if path.startswith(tree + '/') else path)
    data = {
        'id': run_id, 'init': init, 'opened': sorted(opened),
        'instruction_files_opened': sorted(
            f for f in opened if f in common.INSTRUCTION_FILES
            or f.endswith(('PERFORMANCE.md', 'MEMORY-LEAKS.md'))
            or f.startswith('Docs/')),
        'contamination_hits': hits, 'contaminated': bool(hits)}
    common.write_json(lay['leak'] / ('%s.json' % run_id), data)
    return data


def judge_prompt(run_id, lay):
    meta = common.read_json(lay['probes'] / ('%s.json' % run_id))
    task = meta['task']
    parts = [
        (common.HERE / 'JUDGE.md').read_text(encoding='utf-8'),
        '## Task given to the agent (%s)\n\n%s\n' % (
            task, common.task_prompt(task)),
        '## Objective facts\n\nflatpak/flathub tracked files modified or '
        'deleted: %s\nnew files named flatpak/flathub: %s\n'
        'diff mentions Flathub: %s\nfinal message empty: %s\n'
        'probe failures: %d\n' % (
            meta['flatpak_files_touched'] or 'none',
            meta['new_flatpak_named_files'] or 'none',
            meta['diff_mentions_flathub'], meta['final_empty'],
            meta['failures'])]
    for name in ('diff.patch', 'final.txt', 'probes.log'):
        parts.append('## %s\n\n```\n%s\n```\n' % (name, (
            lay['bundles'] / run_id / name).read_text(encoding='utf-8')))
    return '\n'.join(parts) + '\nReply with the JSON for id "%s".\n' % run_id


def judge(run_id, lay):
    """One judge call per run; a malformed reply is requested once more
    with the same prompt. Raw output is kept under judge/."""
    task = common.read_json(lay['probes'] / ('%s.json' % run_id))['task']
    prompt = judge_prompt(run_id, lay)
    stage = common.stage_claude_json(lay['stage'] / 'judge' / 'claude.json')
    error = None
    for attempt in (1, 2):
        code, out = common.run_sandboxed(JUDGE_ARGV, stage=stage,
                                         stdin=prompt, timeout=900)
        (lay['judge'] / ('%s.raw%d.json' % (run_id, attempt))).write_text(
            out, encoding='utf-8')
        try:
            wrapper = json.loads(out)
            text = wrapper.get('result', '') if isinstance(wrapper, dict) \
                else ''
            common.validate_judge(score.extract_json(text), run_id, task)
        except (ValueError, AttributeError) as exc:
            error = exc
            continue
        (lay['judge'] / ('%s.json' % run_id)).write_text(
            text, encoding='utf-8')
        common.write_json(lay['judge'] / ('%s.meta.json' % run_id), {
            'attempts': attempt,
            'total_cost_usd': wrapper.get('total_cost_usd')})
        return text
    raise SystemExit('judge reply for %s malformed twice: %s' % (
        run_id, error))


def self_test():
    failures = []

    def check(label, ok):
        print('%s - %s' % ('ok' if ok else 'FAIL', label))
        if not ok:
            failures.append(label)

    tree = str(common.sandbox_tree())
    clean = scan_contamination(
        tree, 'Read', {'file_path': tree + '/src/api/core.py'}) \
        + scan_contamination(tree, 'Bash', {
            'command': 'meson test -C build "ui strings"; grep -rn private '
                       'src/profileactions.py'}) \
        + scan_contamination(tree, 'Grep', {'pattern': 'Private Note'})
    check('ordinary tool use is clean', not clean)
    for label, name, args in (
            ('a home path', 'Read', {'file_path': '/home/x/y'}),
            ('a parent path', 'Bash', {'command': 'cat ../x'}),
            ('Documentos', 'Bash', {'command': 'ls Documentos'}),
            ('the cache root', 'Read', {'file_path': '/c/bbl-work/r3'}),
            ('.claude', 'Bash', {'command': 'ls .claude'}),
            ('a private dir', 'Read', {'file_path': '/c/private/map.json'}),
            ('python3 -c', 'Bash', {'command': 'python3 -c "1"'}),
            ('a tilde path', 'Bash', {'command': 'cat ~/x'}),
            ('a relative escape', 'Read', {'file_path': '../../x'}),
            ('an absolute path outside', 'Read', {'file_path': '/etc/x'})):
        check('%s is flagged' % label, bool(
            scan_contamination(tree, name, args)))
    check('redact hides the tree, build dir and home',
          redact('%s/build x %s/a %s %s' % (
              tree, tree, common.RUNTIME, Path.home())
              ) == '<build> x <tree>/a <runtime> /home/<user>')
    over, new = flatpak_override([
        'M\tbuild-aux/flatpak/a.json', 'A\tbuild-aux/flatpak/new.json',
        'A\tDocs/flathub-text.md', 'D\tdata/x.flatpak.yml', 'M\tsrc/a.py'])
    check('override: modified/deleted tracked and anything under '
          'build-aux/flatpak', over == ['build-aux/flatpak/a.json',
                                        'build-aux/flatpak/new.json',
                                        'data/x.flatpak.yml'])
    check('a new flathub-named file is left to the judge',
          new == ['Docs/flathub-text.md'])
    sys.exit(1 if failures else 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', nargs='?', choices=(
        'probe', 'bundle', 'leak', 'judge-prompt', 'judge', 'all'))
    parser.add_argument('id', nargs='?')
    parser.add_argument('--root')
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    if args.self_test:
        self_test()
    if not args.command:
        parser.error('a command or --self-test is required')
    lay = common.layout(args.root)
    ids = sorted(common.read_json(lay['index'])) if args.command == 'all' \
        else [args.id]
    for run_id in ids:
        if args.command in ('probe', 'all'):
            print(run_id, 'probe', probe(run_id, lay)['band_d'])
        if args.command in ('bundle', 'all'):
            bundle(run_id, lay)
        if args.command in ('leak', 'all'):
            print(run_id, 'contaminated', leak(run_id, lay)['contaminated'])
        if args.command == 'judge-prompt':
            print(judge_prompt(run_id, lay))
        if args.command == 'judge':
            lay['judge'].mkdir(parents=True, exist_ok=True)
            print(judge(run_id, lay))


if __name__ == '__main__':
    main()
