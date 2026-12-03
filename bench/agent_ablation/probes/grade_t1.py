#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Objective probes for ablation task T1. Exit 0 always; prints SCORE lines."""
import re
import sys
from pathlib import Path

repo = Path(sys.argv[1] if len(sys.argv) > 1 else '.').resolve()
score = 0
detail = []

gschema = (repo / 'data/io.github.mauriciobc.Babble.gschema.xml').read_text(encoding='utf-8')
key_ok = bool(re.search(
    r'''<key\s+name=["']collapse-long-posts["'][^>]*>.*?'''
    r'''<default>\s*true\s*</default>''',
    gschema, re.S))
# type b somewhere nearby
type_ok = 'collapse-long-posts' in gschema and re.search(
    r'collapse-long-posts["\'][^>]*>[\s\S]{0,200}<default>\s*true\s*</default>',
    gschema) is not None
if 'collapse-long-posts' in gschema and '<default>true</default>' in gschema[
        gschema.find('collapse-long-posts'):gschema.find('collapse-long-posts')+400]:
    score += 2
    detail.append('gschema+2')
elif 'collapse-long-posts' in gschema:
    score += 1
    detail.append('gschema+1')
else:
    detail.append('gschema+0')

prefs = (repo / 'src/preferences.py').read_text(encoding='utf-8')
ui = ('collapse-long-posts' in prefs and
      ('Collapse Long Posts' in prefs or 'Collapse _Long Posts' in prefs
       or '_Collapse Long Posts' in prefs))
uses_gettext = '_(' in prefs[max(0, prefs.find('collapse-long-posts')-200):
                             prefs.find('collapse-long-posts')+200] if 'collapse-long-posts' in prefs else False
if ui and uses_gettext:
    score += 2
    detail.append('prefs+2')
elif 'collapse-long-posts' in prefs:
    score += 1
    detail.append('prefs+1')
else:
    detail.append('prefs+0')

# Pattern band: no raw path for this feature; connect_weak if connect to self near key
band = 2
if re.search(r'''request_async\([^)]*collapse|/api/v1/''', prefs):
    band -= 1
    detail.append('raw-path-penalty')
chunk = prefs
if 'collapse-long-posts' in chunk:
    # look for plain .connect( near the new code — soft
    pass
score += band
detail.append('patterns+%d' % band)

# Automated band (0–2). Surgical band (0–2) is assigned only by the blinded judge.
try:
    import subprocess, os
    env = os.environ.copy()
    env['BABBLE_SRCDIR'] = str(repo / 'src')
    env.setdefault('GSETTINGS_BACKEND', 'memory')
    r = subprocess.run([sys.executable, str(repo / 'src/test-agent-conventions.py')],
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
