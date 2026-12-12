#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef "Connections": extra reactions for first-degree follows.

The stored slider stays 0–100. Read as reactions inside the engagement
log: 25 points are one reaction, so 50 is 2. The bonus fades with the
post, several connection modifiers sum, and nothing happens when the
follow list is unknown."""

import math
import os
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures
from src.feedchef import kitchen, stages
from src.feedchef.recipe import (FeedRecipe, KitchenConfig,
                                 Modifier)

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


def post(sid, author, minutes=5, **extra):
    status = {
        'id': sid, 'account': {'id': author,
                               'url': 'https://host/%s' % author},
        'created_at': (NOW - timedelta(minutes=minutes)).isoformat(),
        'favourites_count': 1, 'reblogs_count': 0, 'replies_count': 0,
    }
    status.update(extra)
    return status


def recipe(*mods):
    return FeedRecipe(kitchen=KitchenConfig(modifiers=list(mods)))


def scored(statuses, mods, following):
    found, _scores, _meta = kitchen.score_statuses(
        statuses, recipe(*mods), now=NOW, following_ids=following)
    return [str(status['id']) for status in found]


FOLLOW_BONUS = Modifier(type='connection', bonus_score=50)
boost = post('w1', 'booster', reblog={
    'id': 'inner', 'account': {'id': 'inner'},
    'created_at': (NOW - timedelta(minutes=5)).isoformat(),
    'favourites_count': 1, 'reblogs_count': 0, 'replies_count': 0})

# --- what the bonus is ------------------------------------------------------

check('a post of someone followed gets 50 stored points as 2 reactions',
      kitchen.connection_bonus(post('1', 'a'), {'a'}, FOLLOW_BONUS) == 2.0)
check('a post of a stranger gets none',
      kitchen.connection_bonus(post('1', 'b'), {'a'}, FOLLOW_BONUS) is None)
check('an unknown follow list gives no bonus',
      kitchen.connection_bonus(post('1', 'a'), None, FOLLOW_BONUS) is None
      and kitchen.connection_bonus(post('1', 'a'), set(),
                                   FOLLOW_BONUS) is None)
check('a missing, zero, negative, text, bool or infinite bonus is none',
      all(kitchen.connection_bonus(
          post('1', 'a'), {'a'}, Modifier(type='connection', bonus_score=v))
          is None for v in (None, 0, -5, 'fifty', True, math.inf,
                            math.nan)))
check('a numeric string is scaled, and a million is the cap',
      kitchen.connection_bonus(
          post('1', 'a'), {'a'},
          Modifier(type='connection', bonus_score='50')) == 2.0
      and kitchen.connection_bonus(
          post('1', 'a'), {'a'},
          Modifier(type='connection', bonus_score=1e9)) == 1_000_000 / 25)
check('a boost counts for the author of the post it shows, like reach',
      kitchen.connection_bonus(
          boost, {'inner'}, FOLLOW_BONUS) == 2.0
      and kitchen.connection_bonus(
          boost, {'booster'}, FOLLOW_BONUS) is None)

# --- in the kitchen ---------------------------------------------------------

followed = post('f', 'a')
stranger = post('s', 'b')
check('the bonus decides the order of equal engagement',
      scored([stranger, followed], [FOLLOW_BONUS], {'a'}) == ['f', 's']
      and scored([stranger, followed], [FOLLOW_BONUS], {'b'}) == ['s', 'f']
      and scored([stranger, followed], [FOLLOW_BONUS], None) == ['s', 'f'])

old = post('old', 'a', minutes=720, favourites_count=0, reblogs_count=0,
           replies_count=0)
companion = post('companion', 'b', minutes=5, favourites_count=100,
                 reblogs_count=0, replies_count=0)
first_then_second = kitchen.score_statuses(
    [old, companion], recipe(FOLLOW_BONUS,
                             Modifier(type='freshness', decay_minutes=360)),
    now=NOW, following_ids={'a'})[1]['old']
second_then_first = kitchen.score_statuses(
    [old, companion], recipe(Modifier(type='freshness', decay_minutes=360),
                             FOLLOW_BONUS),
    now=NOW, following_ids={'a'})[1]['old']
check('the bonus sits inside the log and fades, whatever the order '
      '(an old followed post, base 0, scores under ln(3)+0.5 both ways)',
      first_then_second == second_then_first
      and 0 < first_then_second < math.log(3) + 0.5)
check('no date, no engagement: the bonus alone is ln(1 + 2) + 0.5',
      abs(kitchen.score_statuses(
          [{'id': 'x', 'account': {'id': 'a'}}], recipe(FOLLOW_BONUS),
          now=NOW, following_ids={'a'})[1]['x']
          - (math.log(3) + 0.5)) < 1e-9)


# --- the stage hands the follow list in -------------------------------------

class Audit:
    """Only the calls the kitchen makes; it records the factors."""

    enabled = False
    trace = None
    identity: dict = {}

    def __init__(self):
        self.factors = []

    def factor(self, sid, kind, value):
        self.factors.append((sid, kind, value))

    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


audit = Audit()
args = SimpleNamespace(author_counts=None, instance_counts=None,
                       protected=None, cluster_limit=None)
ctx = SimpleNamespace(
    recipe=recipe(FOLLOW_BONUS, Modifier(type='connection', bonus_score=25)),
    now=NOW, args=args, audit=audit,
    engine=SimpleNamespace(reach=SimpleNamespace(
        cache_snapshot=lambda: SimpleNamespace(following_ids={'a'}))))
ordered, _scores, _meta = stages.kitchen(
    ctx, [stranger, followed], stages._Judge(), None)
check('the kitchen stage reads the reach cache and applies the bonus',
      [str(status['id']) for status in ordered] == ['f', 's'])
check('the audit records the bonus once, summed over its modifiers',
      [row for row in audit.factors if row[1] == 'connection']
      == [('f', 'connection', 3.0)])

sys.exit(1 if failures else 0)
