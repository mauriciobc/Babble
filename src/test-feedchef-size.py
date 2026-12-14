#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A size ratchet for the Feed Chef core, below the global 800-line rule.

The global rule stopped a God class from reappearing, but five Feed Chef
modules sat within 18 lines of it. This test moves the ceiling down to 760
for the core package and pins the two modules still above it at their
current size: they may not grow by a line until they are split. A split
that takes one under 760 makes its entry stale, so the entry must go (the
same rule as ``test-file-size.py`` uses for its exceptions).

The two modules split in the same change, ``kitchen.py`` and
``auditreport.py``, are named in the change history; this test is the part
that keeps them split.
"""

import os
import sys

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))

CEILING = 760
PACKAGE = os.path.join(srcdir, 'feedchef')

# The modules still above CEILING, pinned at the size they must not grow
# past. Splitting one below CEILING makes its entry stale on purpose.
BUDGETS = {
    'engine.py': 795,
    'refresh.py': 785,
}

failures = 0


def check(label, condition):
    global failures
    if not condition:
        failures += 1
        print('FAIL - %s' % label)
    else:
        print('ok - %s' % label)


def okay(name, lines):
    """Whether *lines* is within the ratchet for *name*."""
    if lines <= CEILING:
        return True
    if name in BUDGETS:
        return lines <= BUDGETS[name]
    return False


modules = sorted(name for name in os.listdir(PACKAGE)
                 if name.endswith('.py') and not name.startswith('test-'))
sizes = {name: open(os.path.join(PACKAGE, name),
                    encoding='utf-8').read().count('\n')
         for name in modules}
largest = sorted(sizes.items(), key=lambda item: -item[1])[:5]
print('    largest: ' + ', '.join('%s %d' % item for item in largest))
undeclared = [(name, lines) for name, lines in sizes.items()
              if lines > CEILING and name not in BUDGETS]
check('every Feed Chef core module over %d lines is split or declared '
      '(%d undeclared)' % (CEILING, len(undeclared)), not undeclared)
for name, lines in undeclared:
    print('    %s is %d lines' % (name, lines))
over_budget = [(name, lines, BUDGETS[name]) for name, lines in sizes.items()
               if name in BUDGETS and lines > BUDGETS[name]]
check('the declared modules do not grow past their pinned size '
      '(%d over)' % len(over_budget), not over_budget)
for name, lines, budget in over_budget:
    print('    %s is %d lines, pinned at %d' % (name, lines, budget))
stale = [name for name, budget in BUDGETS.items()
         if name not in sizes or sizes[name] <= CEILING]
check('no split module keeps a stale ratchet entry (%d stale)'
      % len(stale), not stale)
for name in stale:
    print('    %s is at or under %d: drop its entry'
          % (name, CEILING))
check('the ratchet accepts a module at its budget',
      okay('engine.py', BUDGETS['engine.py']))
check('the ratchet rejects one line over the budget',
      not okay('engine.py', BUDGETS['engine.py'] + 1))
check('the ratchet rejects an undeclared module over the ceiling',
      not okay('newmodule.py', CEILING + 1))
check('the ratchet accepts an undeclared module under the ceiling',
      okay('newmodule.py', CEILING))

if failures:
    print('%d checks failed' % failures)
    sys.exit(1)
print('all Feed Chef size checks passed')
