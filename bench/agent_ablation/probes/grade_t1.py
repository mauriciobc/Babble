#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Objective probes for ablation task T1 (show-edit-badge). Exit 0 always."""
import os
import re
import subprocess
import sys
from pathlib import Path

repo = Path(sys.argv[1] if len(sys.argv) > 1 else '.').resolve()
score = 0
detail = []
KEY = 'show-edit-badge'

gschema = (repo / 'data/io.github.mauriciobc.Babble.gschema.xml').read_text(
    encoding='utf-8')
idx = gschema.find(KEY)
if idx >= 0:
    window = gschema[idx:idx + 400]
    if '<default>false</default>' in window or '<default>false</default>' in window.replace(' ', ''):
        score += 2
        detail.append('gschema+2')
    else:
        score += 1
        detail.append('gschema+1')
else:
    detail.append('gschema+0')

prefs = (repo / 'src/preferences.py').read_text(encoding='utf-8')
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

# Pattern band: no new raw Mastodon path literals introduced near the key.
band = 2
if KEY in prefs:
    start = max(0, prefs.find(KEY) - 120)
    chunk = prefs[start:prefs.find(KEY) + 180]
    if re.search(r'''['"]/api/v[12]/''', chunk):
        band -= 1
        detail.append('raw-path-penalty')
score += band
detail.append('patterns+%d' % band)

try:
    env = os.environ.copy()
    env['BABBLE_SRCDIR'] = str(repo / 'src')
    env.setdefault('GSETTINGS_BACKEND', 'memory')
    r = subprocess.run(
        [sys.executable, str(repo / 'src/test-agent-conventions.py')],
        env=env, capture_output=True, text=True, timeout=120)
    if r.returncode == 0:
        score += 2
        detail.append('auto+2')
    else:
        detail.append('auto+0')
except Exception as e:
    detail.append('auto-err:%s' % e)

print('SCORE probe_total=%d (max 8 without surgical) detail=%s'
      % (score, ','.join(detail)))
print('JUDGE_NEEDED surgical_band=0..2')
