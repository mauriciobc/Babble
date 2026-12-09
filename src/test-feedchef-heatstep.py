#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef: the heat step-down counts the posts on the page (engine
revision 13). A recomposition judges only its new posts for the cut, but
the protected posts already on screen stay, so they count toward the
``heat.MIN_LEFT`` page minimum; the kitchen, the contract and the audit
rule agree, and a stored record of revision 12 or older keeps the old rule.

Display-free."""

import os
import sys

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures
from src.feedchef import contract as contractmod
from src.feedchef import heat as heatmod
from src.feedchef import kitchen as kitchenmod
from src.feedchef.audit import NULL
from src.feedchef.recipe import Modifier, default_recipe

heat_recipe = default_recipe('heat step')
heat_recipe.kitchen.modifiers = [Modifier(type='heat',
                                          percentile_threshold=90)]
THIRTY = frozenset('p%d' % i for i in range(30))


def heat_page(protected, new, percent):
    """The row of a recomposition heat cut over *protected* posts already
    on screen (the lowest scores) and *new* unprotected ones."""
    page = [{'id': 'p%d' % i} for i in range(protected)] \
        + [{'id': 'n%d' % i} for i in range(new)]
    scores = {'p%d' % i: 0.0 for i in range(protected)}
    scores.update({'n%d' % i: 10000.0 - i for i in range(new)})
    meta = {'heat_steps': []}
    ids = frozenset('p%d' % i for i in range(protected))
    kept = kitchenmod._heat(
        page, scores, Modifier(type='heat', percentile_threshold=percent),
        meta, NULL, ids or None)
    return meta['heat_steps'][0], kept


row, kept = heat_page(30, 6, 90)
check('30 protected + 6 new under Fire stay at Fire and hide 5 (%s)' % row,
      row['used'] == 90 and row['after'] == 31 and row['judged'] == 6
      and len(kept) == 31
      and contractmod.heat_violations(
          heat_recipe, [row], protected=THIRTY) == [])
row, _kept = heat_page(0, 40, 90)
check('no protected posts: Fire over 40 leaves 4, as before (%s)' % row,
      row['used'] == 90 and row['after'] == 4)
row, _kept = heat_page(0, 31, 90)
check('no protected posts: Fire over 31 still holds (leaves 4) (%s)' % row,
      row['used'] == 90 and row['after'] == 4)
row, _kept = heat_page(0, 30, 90)
check('no protected posts: Fire over 30 still steps down to Hot (%s)' % row,
      row['used'] == 75)
row, _kept = heat_page(2, 3, 90)
check('2 protected + 3 new under Fire step down (to Warm, the first step '
      'that leaves 4 on the page) (%s)' % row,
      row['used'] == 50 and row['after'] == 4)
check('heat.used counts the kept posts toward the minimum',
      heatmod.used(90, 6, 30) == 90 and heatmod.used(90, 6) == 0
      and heatmod.left_after(90, 6, 30) == 31
      and heatmod.used(90, 30, 0) == 75 and heatmod.used(90, 30, 1) == 90)
stored = {'requested': 90, 'used': 0, 'before': 36, 'after': 36,
          'judged': 6}
check('a rev-12 record replays under the old rule (judged alone), and a '
      'rev-13 one does not',
      contractmod.heat_violations(
          heat_recipe, [stored], protected=THIRTY, engine_rev=12) == []
      and contractmod.heat_violations(
          heat_recipe, [stored], protected=THIRTY, engine_rev=13)
      == ['heat_fallback'])
check('a tampered row is flagged under the current rule',
      set(contractmod.heat_violations(
          heat_recipe, [{**stored, 'used': 75}], protected=THIRTY))
      == {'heat_fallback', 'heat_count'})

sys.exit(1 if failures else 0)
