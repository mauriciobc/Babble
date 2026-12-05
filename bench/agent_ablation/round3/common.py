# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared paths and constants for the round 3 ablation scripts."""
import json
import os
import statistics
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
CONDITION_DIRS = {'A': 'A', 'B3': 'B3', 'C': 'C'}
TASKS = ('T3', 'T4')
REPLICATES = 3
MODEL = 'claude-sonnet-5-5'
JUDGE_MODEL = 'claude-opus-5-5'
# Folders deleted from every replicate tree: they hold the rubric and
# the condition texts.
STRIPPED = ('bench/agent_ablation', 'Docs/agent-ablation')
INSTRUCTION_FILES = ('CLAUDE.md', 'AGENTS.md')
MUTTER = ('dbus-run-session', '--', 'mutter', '--headless', '--wayland',
          '--no-x11', '--virtual-monitor', '1280x1024', '--')


def cache_root():
    base = os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache')
    return Path(base) / 'babble-ablation'


def layout(root=None):
    """The run folders. The private map sits beside, not inside, ``r3``."""
    root = Path(root) if root else cache_root()
    r3 = root / 'r3'
    return {
        'root': r3, 'trees': r3 / 'trees', 'runs': r3 / 'runs',
        'probes': r3 / 'probes', 'bundles': r3 / 'bundles',
        'judge': r3 / 'judge', 'leak': r3 / 'leak',
        'index': r3 / 'index.json',
        'private': root / 'r3-private' / 'map.json',
    }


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
