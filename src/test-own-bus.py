# SPDX-License-Identifier: GPL-3.0-or-later
"""A test that constructs BabbleApplication runs on its own D-Bus session.

The application id is registered once per session bus. Two such tests on
one bus (meson test -jN) make the second a remote instance, and it crashes.
src/meson.build therefore runs each of them as the ``own_bus`` executable
(`dbus-run-session -- python3 test-X.py`) with ``is_parallel:
own_bus_parallel``, which is false when dbus-run-session is missing. This
test reads the scripts and meson.build (no display) and fails for a test
that builds the application and is not set up that way.

What counts as registering the application, comments and docstrings
ignored: a call to BabbleApplication(...), or an Application(...) call
with the real application id and no NON_UNIQUE flag in that call.

Deliberate exemptions, none of them flagged by the rule:
  test-feedchef-experiment-ui.py  the real id, but NON_UNIQUE
  test-media-quit.py              a different id (QuitTest), NON_UNIQUE
  test-oauth-loopback.py          imports BabbleApplication, never calls it
A src/testkit helper that trips the rule must be listed in
TESTKIT_ALLOWED with a reason.
"""

import os

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

import ast
import glob
import re
import sys

srcdir = os.environ.get('BABBLE_SRCDIR', os.path.dirname(__file__))
failures = []

REAL_ID = 'io.github.mauriciobc.Babble'
TESTKIT_ALLOWED = {}


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s%s' % (name, (': ' + detail) if detail else ''))


def registers_app(source):
    """True if the code builds the application on the real id."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else (
            func.attr if isinstance(func, ast.Attribute) else '')
        if name == 'BabbleApplication':
            return True
        if name.endswith('Application'):
            call = ast.dump(node)
            if ("'%s'" % REAL_ID) in call and 'NON_UNIQUE' not in call:
                return True
    return False


def wrapped(block):
    return (re.match(r"test\('[^']+',\s*own_bus,", block) is not None
            and 'own_bus_args +' in block)


# The rule's own checks.
check('rule flags an unwrapped BabbleApplication(',
      registers_app('from src.main import BabbleApplication\n'
                    'app = BabbleApplication (version="x")\n'))
check('rule flags the real id without NON_UNIQUE',
      registers_app("app = Adw.Application(application_id='%s')\n"
                    % REAL_ID))
check('rule spares the real id with NON_UNIQUE',
      not registers_app("app = Adw.Application(application_id='%s',\n"
                        "    flags=Gio.ApplicationFlags.NON_UNIQUE)\n"
                        % REAL_ID))
check('rule ignores BabbleApplication( in a comment or docstring',
      not registers_app('"""Builds BabbleApplication(...)."""\n'
                        '# BabbleApplication(version)\n'
                        'x = 1\n'))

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
        if registers_app(f.read()):
            registering.append(name)

check('some tests construct the application', len(registering) >= 10,
      '%d found' % len(registering))
for name in registering:
    block = blocks.get(name)
    check('%s is a meson test' % name, block is not None)
    if block is None:
        continue
    check('%s runs on its own bus' % name, wrapped(block))
    check('%s is serial when it cannot' % name,
          re.search(r'is_parallel:\s*(own_bus_parallel|false)\b', block)
          is not None)

for path in sorted(glob.glob(os.path.join(srcdir, 'testkit', '*.py'))):
    name = 'testkit/' + os.path.basename(path)
    with open(path, encoding='utf-8') as f:
        hit = registers_app(f.read())
    check('%s does not register the application unlisted' % name,
          not hit or name in TESTKIT_ALLOWED)

if failures:
    print('%d failed' % len(failures))
    sys.exit(1)
