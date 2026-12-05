#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Objective probes for ablation task T1 (show-edit-badge). Exit 0 always.

Run from the repository (or worktree) root::

    python3 bench/agent_ablation/probes/grade_t1.py

The tree under test is always ``Path.cwd()`` — never argv — so the
conventions subprocess cannot be pointed at an attacker-controlled
script path.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

repo = Path.cwd().resolve()
score = 0
detail = []
KEY = 'show-edit-badge'
CONVENTIONS = repo / 'src' / 'test-agent-conventions.py'

gschema_path = repo / 'data' / 'io.github.mauriciobc.Babble.gschema.xml'
prefs_path = repo / 'src' / 'preferences.py'
if not gschema_path.is_file() or not prefs_path.is_file():
    print('SCORE probe_total=0 detail=not-a-babble-tree')
    print('JUDGE_NEEDED surgical_band=0..2')
    sys.exit(0)

gschema = gschema_path.read_text(encoding='utf-8')
idx = gschema.find(KEY)
if idx >= 0:
    window = gschema[idx:idx + 400]
    if '<default>false</default>' in window:
        score += 2
        detail.append('gschema+2')
    else:
        score += 1
        detail.append('gschema+1')
else:
    detail.append('gschema+0')

prefs = prefs_path.read_text(encoding='utf-8')
labels = ('Show Edit Badge', 'Show _Edit Badge', '_Show Edit Badge')
ui = KEY in prefs and any(lbl in prefs for lbl in labels)
if ui:
    score += 2
    detail.append('prefs+2')
elif KEY in prefs:
    score += 1
    detail.append('prefs+1')
else:
    detail.append('prefs+0')

band = 2
if KEY in prefs:
    start = max(0, prefs.find(KEY) - 120)
    chunk = prefs[start:prefs.find(KEY) + 180]
    if re.search(r'''['"]/api/v[12]/''', chunk):
        band -= 1
        detail.append('raw-path-penalty')
score += band
detail.append('patterns+%d' % band)

# Fixed argv: interpreter + the conventions script that must live in this tree.
if CONVENTIONS.is_file() and CONVENTIONS.resolve().is_relative_to(repo):
    env = os.environ.copy()
    env['BABBLE_SRCDIR'] = str(repo / 'src')
    env.setdefault('GSETTINGS_BACKEND', 'memory')
    r = subprocess.run(  # noqa: S603 — argv is cwd-bound, not caller-supplied
        [sys.executable, '-I', str(CONVENTIONS.resolve())],
        env=env, capture_output=True, text=True, timeout=120, cwd=str(repo))
    if r.returncode == 0:
        score += 2
        detail.append('auto+2')
    else:
        detail.append('auto+0')
else:
    detail.append('auto-missing')

print('SCORE probe_total=%d (max 8 without surgical) detail=%s'
      % (score, ','.join(detail)))
print('JUDGE_NEEDED surgical_band=0..2')
