# SPDX-License-Identifier: GPL-3.0-or-later
"""No test script may write into the reader's own state folders.

Meson points XDG_STATE_HOME, XDG_CACHE_HOME, XDG_DATA_HOME and
XDG_CONFIG_HOME into the build tree for every test, but each script is also
run by hand as a standalone file, and then GLib's user directories are the
reader's. A script that cooks with a real Feed Chef engine writes audit
logs there (``~/.local/state/babble/feed_chef_logs``), and the first write
to an account folder removes the flat logs from before the folders
existed: a test run once added hundreds of logs to a real folder and
deleted the real ones. So every script that builds an engine, a live cook
or a page of one must give the audit log a root of its own
(``decisionlog.set_root(``) or point the XDG folders at a temporary one
(the kit's ``bootstrap(``) itself.
"""

import glob
import os
import re
import sys

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR', os.path.dirname(__file__))
failures = []
COOKS = re.compile(r'FeedEngine\(|make_engine\(|LiveCook\(|process_feed|'
                   r'fuzz\.cook\(|FeedChefPage|FeedChefSource\(')
SAFE = re.compile(r'decisionlog\.set_root\(|\bset_root\(|\bbootstrap\(')
checked = 0

for path in sorted(glob.glob(os.path.join(srcdir, 'test-*.py'))):
    name = os.path.basename(path)
    if name == os.path.basename(__file__):
        continue
    with open(path, encoding='utf-8') as f:
        text = f.read()
    if not COOKS.search(text):
        continue
    checked += 1
    if not SAFE.search(text):
        failures.append('%s cooks with a real engine and never gives the '
                        'audit log a root of its own' % name)

if checked < 10:
    failures.append('only %d scripts were recognised as cooking' % checked)
for failure in failures:
    print('FAIL - ' + failure)
if failures:
    sys.exit(1)
print('ok - %d scripts that cook keep their audit logs to themselves'
      % checked)
