#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The cook-level cap counts appended pages, never re-cooked window pages.

A time-window emission re-cooks the fast path's posts and starts its own
cap baselines empty because it replaces the list (``src/feedchef/window.py``).
The collector used to sum every page of the cook, so one author's three
posts in a 20-emission window read as sixty. The same check must keep
working for the pages that do append: an older page or a refresh suffix
carries the session counts and can genuinely exceed the cap.

Display-free: this is the arithmetic of ``evaluate._cook_cap_counts``.
"""

import os
import sys

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
root = os.path.dirname(srcdir)
sys.path.insert(0, root)
sys.path.insert(0, os.path.join(root, 'bench'))

from src.testkit.feedchefkit import bootstrap, check, finish

bootstrap('feedchef-audit-cap-', display=False)

from feedchefaudit import evaluate as evalmod


def post(post_id, person, host='h.example'):
    return {
        'id': post_id,
        'removal': None,
        'facts': {'author_id': person, 'booster_id': None,
                  'boost': False, 'host': host},
    }


def record(*posts, window=None, protected=()):
    return {
        'window': window,
        'posts': list(posts),
        'recomposition': {'protected_ids': list(protected)}
        if protected else None,
    }


person, other = '110849792367043387', '106781451822364174'
first = record(post('1', person), post('2', person), post('3', other))
older = record(post('4', person), post('5', person))
emission = record(post('1', person), post('2', person), post('6', person),
                  window={'time_window_hours': 6})

counts, hosts, spared, host_spared = evalmod._cook_cap_counts(
    [first, older])
check('two appended pages count every shown post (%r)'
      % (counts.get(person),), counts.get(person) == 4)
check('the server count follows the appended pages (%r)'
      % (hosts.get('h.example'),), hosts.get('h.example') == 5)

counts, hosts, spared, host_spared = evalmod._cook_cap_counts(
    [first, emission])
check('a window emission is not counted again (%r)'
      % (counts.get(person),), counts.get(person) == 2)
check('the server count does not double the emission (%r)'
      % (hosts.get('h.example'),), hosts.get('h.example') == 3)

counts, hosts, spared, host_spared = evalmod._cook_cap_counts([emission])
check('a window-only cook has no cook-level cap tally',
      not counts and not hosts)

protected = record(post('7', person), post('8', person), protected=['8'])
counts, hosts, spared, host_spared = evalmod._cook_cap_counts([protected])
check('a protected post counts toward the cap but is marked spared',
      counts.get(person) == 2 and spared.get(person) == 1)

# The regression this test was written for: three posts in each of twenty
# emissions used to read as sixty under one author.
emissions = [record(post(str(n), person), post('a%s' % n, person),
                    post('b%s' % n, person),
                    window={'time_window_hours': 6})
             for n in range(20)]
counts, hosts, spared, host_spared = evalmod._cook_cap_counts(emissions)
check('twenty emissions with three posts each count zero, not sixty',
      not counts and not hosts)

finish()
