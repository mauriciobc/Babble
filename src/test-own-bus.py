# SPDX-License-Identifier: GPL-3.0-or-later
"""A test that constructs BabbleApplication runs on its own D-Bus session.

The application id is registered once per session bus. Two such tests on
one bus (meson test -jN) make the second a remote instance, and it crashes.
src/meson.build therefore runs each of them as the ``own_bus`` executable
(`dbus-run-session -- python3 test-X.py`) with ``is_parallel:
own_bus_parallel``, which is false when dbus-run-session is missing. This
test reads the scripts and meson.build (no display) and fails for a test
that builds the application and is not set up that way.
"""

import os

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

import glob  # noqa: E402
import re  # noqa: E402
import sys  # noqa: E402

srcdir = os.environ.get('BABBLE_SRCDIR', os.path.dirname(__file__))
failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s%s' % (name, (': ' + detail) if detail else ''))


with open(os.path.join(srcdir, 'meson.build'), encoding='utf-8') as f:
    meson = f.read()
# One entry per test() call, keyed by the script it runs.
blocks = {}
for block in re.split(r'\n(?=test\()', meson):
    if not block.startswith('test('):
        continue
    script = re.search(r"files\('(test-[\w-]+\.py)'\)", block)
    if script:
        blocks[script.group(1)] = block

registering = []
for path in sorted(glob.glob(os.path.join(srcdir, 'test-*.py'))):
    name = os.path.basename(path)
    if name == os.path.basename(__file__):
        continue
    with open(path, encoding='utf-8') as f:
        if re.search(r'\bBabbleApplication\(', f.read()):
            registering.append(name)

check('some tests construct the application', len(registering) >= 10,
      '%d found' % len(registering))
for name in registering:
    block = blocks.get(name)
    check('%s is a meson test' % name, block is not None)
    if block is None:
        continue
    check('%s runs on its own bus' % name,
          re.match(r"test\('[^']+',\s*own_bus,", block) is not None
          and 'own_bus_args +' in block)
    check('%s is serial when it cannot' % name,
          re.search(r'is_parallel:\s*own_bus_parallel', block) is not None)

if failures:
    print('%d failed' % len(failures))
    sys.exit(1)
