#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the 18 round 3 replicate trees (3 conditions x 2 tasks x 3).

    python3 bench/agent_ablation/round3/prepare.py [--commit SHA]
    python3 bench/agent_ablation/round3/prepare.py --self-test

The default commit is c13eca3 (``common.SOURCE_COMMIT``). Each tree is a
fresh one-commit repository made from ``git archive`` of it (no history,
no remote), with root CLAUDE.md and AGENTS.md swapped for the condition's
text and the ablation folders and graphify-out deleted. ``meson setup``
runs inside the sandbox, so the build dir has the path the tree has there.
The id -> condition map is written outside the trees.
"""
import argparse
import itertools
import os
import random
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

GIT_ENV = {'GIT_AUTHOR_NAME': 'work', 'GIT_AUTHOR_EMAIL': 'w@example.invalid',
           'GIT_COMMITTER_NAME': 'work',
           'GIT_COMMITTER_EMAIL': 'w@example.invalid'}


def assert_b3_matches(sha):
    """Condition B3 must be the root files of the source commit."""
    for name in common.INSTRUCTION_FILES:
        shipped = subprocess.run(
            ['git', 'show', '%s:%s' % (sha, name)], cwd=common.REPO,
            check=True, capture_output=True).stdout
        copy = (common.REPO / 'bench/agent_ablation/conditions/B3' / name
                ).read_bytes()
        if shipped != copy:
            raise SystemExit('condition B3 %s differs from %s' % (name, sha))


def git(*args, cwd=None, **kw):
    return subprocess.run(('git',) + args, cwd=cwd, check=True, text=True,
                          capture_output=True, **kw)


def resolve(commit):
    return git('rev-parse', '%s^{commit}' % commit, cwd=common.REPO
               ).stdout.strip()


def build_tree(sha, condition, dest, setup=True):
    """One replicate tree at *dest*; returns its base commit."""
    dest = Path(dest)
    dest.mkdir(parents=True)
    archive = subprocess.run(
        ['git', 'archive', '--format=tar', sha], cwd=common.REPO,
        check=True, capture_output=True).stdout
    subprocess.run(['tar', '-x', '-C', str(dest)], input=archive, check=True)
    for folder in common.STRIPPED:
        shutil.rmtree(dest / folder, ignore_errors=True)
    source = common.REPO / 'bench' / 'agent_ablation' / 'conditions' \
        / common.CONDITION_DIRS[condition]
    for name in common.INSTRUCTION_FILES:
        shutil.copyfile(source / name, dest / name)
    env = {**os.environ, **GIT_ENV}
    # -f: some tracked paths (reports/) match .gitignore; the archive holds
    # only tracked files, so forcing adds nothing else.
    for args in (('init', '-q'), ('add', '-Af'),
                 ('commit', '-q', '-m', 'base')):
        subprocess.run(('git',) + args, cwd=dest, check=True, env=env,
                       capture_output=True)
    assert not git('remote', cwd=dest).stdout.strip()
    if setup:
        # Inside the sandbox, so the build dir records the path the tree
        # has there (HOME/work) and works for the agent and the probes.
        code, out = common.run_sandboxed(
            ['sh', '-c', 'meson setup build && meson compile -C build'],
            tree=dest, timeout=900)
        if code != 0:
            raise SystemExit('meson setup failed in %s:\n%s' % (dest, out))
    return git('rev-parse', 'HEAD', cwd=dest).stdout.strip()


def plan(rng=None):
    """18 (condition, task, replicate) rows with distinct random ids."""
    rng = rng or secrets.SystemRandom()
    rows = list(itertools.product(common.CONDITION_DIRS, common.TASKS,
                                  range(1, common.REPLICATES + 1)))
    ids = set()
    while len(ids) < len(rows):
        ids.add('r%s' % secrets.token_hex(4))
    ids = list(ids)
    rng.shuffle(ids)
    return [dict(id=i, condition=c, task=t, replicate=n)
            for i, (c, t, n) in zip(ids, rows, strict=True)]


def prepare(commit, root=None, setup=True):
    lay = common.layout(root)
    sha = resolve(commit)
    assert_b3_matches(sha)
    rows = plan()
    for row in rows:
        row['base'] = build_tree(sha, row['condition'],
                                 lay['trees'] / row['id'], setup)
    common.write_json(lay['index'], {r['id']: {'task': r['task']}
                                     for r in rows})
    common.write_json(lay['private'], {'source_commit': sha, 'runs': {
        r['id']: {k: r[k] for k in ('condition', 'task', 'replicate',
                                    'base')} for r in rows}})
    os.chmod(lay['private'], 0o600)
    return rows


def self_test():
    failures = []

    def check(label, ok):
        print('%s - %s' % ('ok' if ok else 'FAIL', label))
        if not ok:
            failures.append(label)

    rows = plan()
    check('plan has 18 rows with unique ids',
          len(rows) == 18 and len({r['id'] for r in rows}) == 18)
    check('every condition x task has 3 replicates',
          all(sum(1 for r in rows if r['condition'] == c and r['task'] == t)
              == 3 for c in common.CONDITION_DIRS for t in common.TASKS))
    sha = resolve(common.SOURCE_COMMIT)
    try:
        assert_b3_matches(sha)
        check('B3 equals the root CLAUDE.md/AGENTS.md of %s' % sha[:7], True)
    except SystemExit as error:
        check(str(error), False)
    check('the sandbox hides HOME and the cache root',
          '--tmpfs' in common.sandbox(['true']) and not any(
              'bbl-work' in a for a in common.sandbox(['true'])))
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / 'trees' / 'rtest'
        build_tree(sha, 'C', tree, setup=False)
        check('no remote and a single commit',
              not git('remote', cwd=tree).stdout.strip()
              and len(git('rev-list', 'HEAD', cwd=tree).stdout.split()) == 1)
        src = {}
        for line in git('ls-tree', '-rz', sha, cwd=common.REPO
                        ).stdout.split('\0'):
            if not line:
                continue

            meta, path = line.split('\t', 1)
            src[path] = meta.split()[2]
        dst = {}
        for line in git('ls-files', '-sz', cwd=tree).stdout.split('\0'):
            if not line:
                continue

            meta, path = line.split('\t', 1)
            dst[path] = meta.split()[1]
        stripped = tuple(p + '/' for p in common.STRIPPED)
        removed = {p for p in src if p.startswith(stripped)}
        changed = {p for p in dst if p in src and src[p] != dst[p]}
        added = set(dst) - set(src)
        check('stripped folders are gone',
              not any(p.startswith(stripped) for p in dst))
        check('only CLAUDE.md/AGENTS.md differ, nothing is added',
              changed <= set(common.INSTRUCTION_FILES) and not added)
        check('everything else is identical to the source commit',
              set(src) - removed - set(common.INSTRUCTION_FILES)
              <= set(dst))
        cond = (common.REPO / 'bench/agent_ablation/conditions/C/CLAUDE.md'
                ).read_bytes()
        check('CLAUDE.md is the condition text',
              (tree / 'CLAUDE.md').read_bytes() == cond)
    sys.exit(1 if failures else 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--commit', default=common.SOURCE_COMMIT)
    parser.add_argument('--root', help='cache root (default: XDG cache)')
    parser.add_argument('--no-setup', action='store_true',
                        help='skip meson setup/compile in each tree')
    parser.add_argument('--self-test', '--dry-run', action='store_true')
    args = parser.parse_args()
    if args.self_test:
        self_test()
    random.seed()
    for row in prepare(args.commit, args.root, not args.no_setup):
        print(row['id'], row['task'])
    print('private map:', common.layout(args.root)['private'])


if __name__ == '__main__':
    main()
