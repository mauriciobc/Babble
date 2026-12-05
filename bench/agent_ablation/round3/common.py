# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared paths, constants and the sandbox wrapper for the round 3 scripts."""
import json
import os
import statistics
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
SOURCE_COMMIT = 'c13eca3fa2c9c71a5cc6cd915fef8cd4d112cad5'
CONDITION_DIRS = {'A': 'A', 'B3': 'B3', 'C': 'C'}
TASKS = ('T3', 'T4')
REPLICATES = 3
MODEL = 'claude-sonnet-5-5'
JUDGE_MODEL = 'claude-opus-5-5'
# Judged bands per task; the rest are probes.
JUDGED = {'T3': ('b', 'c', 'e'), 'T4': ('a', 'b', 'c', 'e')}
# Folders deleted from every replicate tree: they hold the rubric and the
# condition texts (and the generated code graph).
STRIPPED = ('bench/agent_ablation', 'Docs/agent-ablation', 'graphify-out')
INSTRUCTION_FILES = ('CLAUDE.md', 'AGENTS.md')
MUTTER = ('dbus-run-session', '--', 'mutter', '--headless', '--wayland',
          '--no-x11', '--virtual-monitor', '1280x1024', '--')
# Where the tree appears inside the sandbox: HOME/work.
RUNTIME = '/tmp/xdg-run'
# The only keys of ~/.claude.json a session needs; the file holds the
# user's project paths and history, so a scratch copy carries just these.
CLAUDE_JSON_KEYS = (
    'numStartups', 'installMethod', 'userID', 'anonymousId', 'machineID',
    'firstStartTime', 'hasCompletedOnboarding', 'lastOnboardingVersion',
    'oauthAccount', 'migrationVersion', 'lastReleaseNotesSeen')


def cache_root():
    base = os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache')
    return Path(base) / 'bbl-work'


def layout(root=None):
    """The run folders. The private map sits beside, not inside, ``r3``."""
    root = Path(root) if root else cache_root()
    r3 = root / 'r3'
    return {
        'root': r3, 'trees': r3 / 'trees', 'runs': r3 / 'runs',
        'probes': r3 / 'probes', 'bundles': r3 / 'bundles',
        'judge': r3 / 'judge', 'leak': r3 / 'leak', 'stage': r3 / 'stage',
        'index': r3 / 'index.json',
        'private': root / 'r3-private' / 'map.json',
    }


def sandbox_tree():
    return Path.home() / 'work'


def read_json(path):
    with open(path, encoding='utf-8') as handle:
        return json.load(handle)


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
        handle.write('\n')


def task_prompt(task):
    return (HERE / 'tasks' / ('%s.txt' % task)).read_text(
        encoding='utf-8').strip()


def median(values):
    return statistics.median(values) if values else None


def stage_claude_json(dest):
    """A scratch ~/.claude.json with only what a session needs."""
    full = read_json(Path.home() / '.claude.json')
    write_json(dest, {k: full[k] for k in CLAUDE_JSON_KEYS if k in full})
    return Path(dest)


def clean_env():
    """The host-side environment for the bwrap process: no CLAUDE*,
    ANTHROPIC*, DISPLAY, DBUS or session variables. Auth is the
    credentials file, not the environment."""
    keep = {k: v for k, v in os.environ.items()
            if k in ('PATH', 'HOME', 'LANG', 'TERM')
            or k.startswith('LC_')}
    return keep


def sandbox(inner, tree=None, stage=None, mutter=False):
    """bwrap argv running *inner* with a tmpfs HOME.

    Hidden: the real HOME (documents, the cache root with the private map,
    sibling trees and runs, ~/.claude/projects, history, plans, daemon
    sockets), /tmp, /run/user. Visible read-only: the system, ~/.local/bin
    and ~/.local/share/claude, the user CLAUDE.md. Writable: *tree* (at
    HOME/work, the working directory), the OAuth credentials file, and a
    scratch ~/.claude.json from *stage*. With no *tree* the working
    directory is an empty tmpfs /tmp/work. Network stays up.
    """
    home = Path.home()
    argv = ['bwrap', '--die-with-parent', '--new-session', '--unshare-pid',
            '--unshare-ipc', '--unshare-uts',
            '--ro-bind', '/', '/', '--dev', '/dev', '--proc', '/proc',
            '--tmpfs', '/tmp', '--tmpfs', '/var/tmp', '--tmpfs', '/run/user',
            '--tmpfs', str(home),
            '--perms', '0700', '--dir', RUNTIME,
            '--ro-bind', str(home / '.local/bin'), str(home / '.local/bin'),
            '--ro-bind', str(home / '.local/share/claude'),
            str(home / '.local/share/claude')]
    if stage is not None:
        argv += ['--ro-bind', str(home / '.claude/CLAUDE.md'),
                 str(home / '.claude/CLAUDE.md'),
                 '--bind', str(home / '.claude/.credentials.json'),
                 str(home / '.claude/.credentials.json'),
                 '--bind', str(stage), str(home / '.claude.json')]
    if tree is not None:
        argv += ['--bind', str(tree), str(sandbox_tree()),
                 '--chdir', str(sandbox_tree())]
    else:
        argv += ['--dir', '/tmp/work', '--chdir', '/tmp/work']
    env = {
        'PATH': '%s:/usr/local/bin:/usr/bin:/bin' % (home / '.local/bin'),
        'HOME': str(home), 'XDG_RUNTIME_DIR': RUNTIME, 'TERM': 'dumb',
        'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1',
        'XDG_DATA_DIRS': '/usr/local/share:/usr/share',
        'LANG': 'C.UTF-8'}
    argv.append('--clearenv')
    for key, value in sorted(env.items()):
        argv += ['--setenv', key, value]
    return argv + (list(MUTTER) if mutter else []) + list(inner)


def run_sandboxed(inner, tree=None, stage=None, mutter=False, timeout=900,
                  stdin=None):
    """(returncode, output) of *inner* inside the sandbox."""
    try:
        done = subprocess.run(
            sandbox(inner, tree, stage, mutter), env=clean_env(), text=True,
            input=stdin, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, 'timeout after %ss' % timeout
    return done.returncode, done.stdout + done.stderr


def validate_judge(obj, run_id, task):
    """Raise ValueError unless the reply is for *run_id* and holds exactly
    the judged bands of *task*, each an integer 0-2 with a reason."""
    if not isinstance(obj, dict) or obj.get('id') != run_id:
        raise ValueError('judge reply id %r is not %r' % (
            obj.get('id') if isinstance(obj, dict) else None, run_id))
    bands = obj.get('bands')
    if not isinstance(bands, dict) or set(bands) != set(JUDGED[task]):
        raise ValueError('bands must be exactly %s' % (JUDGED[task],))
    for name, band in bands.items():
        score = band.get('score') if isinstance(band, dict) else None
        if isinstance(score, bool) or score not in (0, 1, 2):
            raise ValueError('band %s score %r is not 0, 1 or 2' % (
                name, score))
