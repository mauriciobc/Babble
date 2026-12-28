#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Legacy revision gates have one registry, not scattered magic numbers.

Stored audit records are a compatibility contract: a reader must keep
reading revisions 5 through 17. The gates that choose a legacy branch used
bare literals (``revision < 14``) in the live package and in the bench, so
a new reader could invent a different boundary with nothing to review it
against. ``auditconst`` now names them; this test keeps them named:

* the boundaries are ordered and end at ``ENGINE_REV``;
* no package or bench module compares a revision with a bare number;
* the scanner itself rejects the exact shape that used to be common.

Display-free. This is the cleanup that makes a future sunset tractable:
remove one named boundary, not a scavenger hunt.
"""

import os
import re
import sys

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
root = os.path.dirname(srcdir)
sys.path.insert(0, root)

from src.feedchef import auditconst

failures = 0


def check(label, condition):
    global failures
    if not condition:
        failures += 1
        print('FAIL - %s' % label)
    else:
        print('ok - %s' % label)


BOUNDARIES = (
    auditconst.REV_FLOOR_UNCONDITIONAL,
    auditconst.REV_HEAT_JUDGED,
    auditconst.REV_LOG_SCORE,
    auditconst.REV_HEAT_CLAMP,
    auditconst.REV_CLUSTER_SMOOTH,
)
check('the revision boundaries are ordered and end at ENGINE_REV',
      list(BOUNDARIES) == sorted(BOUNDARIES)
      and BOUNDARIES[-1] <= auditconst.ENGINE_REV)
check('every boundary is below the live revision',
      all(value < auditconst.ENGINE_REV for value in BOUNDARIES[:-1]))

# A revision compared with a number: the shape the registry replaced.
BARE = re.compile(
    r'\b(engine_rev|revision|rev)\s*(<=|>=|<|>)\s*\d')

paths = []
for directory in (os.path.join(srcdir, 'feedchef'),
                  os.path.join(root, 'bench', 'feedchefaudit')):
    for name in sorted(os.listdir(directory)):
        if name.endswith('.py') and not name.startswith('test-'):
            paths.append(os.path.join(directory, name))
offenders = []
for path in paths:
    text = open(path, encoding='utf-8').read()
    for line_number, line in enumerate(text.splitlines(), 1):
        if BARE.search(line):
            offenders.append('%s:%d: %s'
                             % (os.path.relpath(path, root), line_number,
                                line.strip()))
for offender in offenders:
    print('    %s' % offender)
check('no module compares a revision with a bare number (%d files)'
      % len(paths), not offenders)
check('the bare-number scanner catches the old shape',
      bool(BARE.search('if revision < 14:'))
      and not BARE.search('if revision < REV_LOG_SCORE:'))

if failures:
    print('%d checks failed' % failures)
    sys.exit(1)
print('all legacy gate checks passed')
