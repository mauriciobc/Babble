#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef score, revision 14.

Golden values, the half-life, monotonicity, a strictly positive score,
and the logarithm ordering the same way as the linear score. The
contract's freshness is an independent copy of the formula.
"""

import math
import os
import random
import sys
from datetime import datetime, timedelta, timezone

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures
from src.feedchef import contract, heat, quality
from src.feedchef.audit import ENGINE_REV, Recorder
from src.feedchef.auditconst import ENGINE_REV as REV_CONST
from src.feedchef.kitchen import (
    EMPTY_TRENDS, ServerTrendContext, order_statuses, score_statuses,
)
from src.feedchef.kitchenfactors import (
    BOOST_CAP, EPSILON, FRESH_GAMMA, FRESH_TAU_PER_H, SERVER_TREND,
    TREND_CAP, freshness_factor, trending_factor,
)
from src.feedchef.recipe import (
    CONNECTION_SCALE, FeedRecipe, KitchenConfig, Modifier, connection_points,
    default_recipe)

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def near(got, want, tol=5e-4):
    return abs(got - want) <= tol


def post(sid, minutes, fav=0, reblog=0, reply=0, author='a', tags=()):
    return {
        'id': sid,
        'created_at': (NOW - timedelta(minutes=minutes)).isoformat(),
        'content': '<p>x</p>', 'spoiler_text': '',
        'favourites_count': fav, 'reblogs_count': reblog,
        'replies_count': reply,
        'account': {'id': author, 'url': 'https://ex.ample/@a'},
        'tags': [{'name': tag} for tag in tags],
        'media_attachments': [],
    }


def fade(decay=360):
    return Modifier(type='freshness', decay_minutes=decay)


def recipe(*mods):
    return FeedRecipe(kitchen=KitchenConfig(modifiers=list(mods)))


def factor_of(minutes, decay=360):
    return freshness_factor(post('p', minutes), fade(decay), NOW)


# --- golden anchors -------------------------------------------------------

check('half-life scale: τ is one half-life for the plain hyperbola',
      near(FRESH_TAU_PER_H, 1.0) and FRESH_GAMMA == 1.0
      and near(FRESH_TAU_PER_H * 180, 180.0))
check('F(h) is one half for a 1 h, 6 h and 24 h fade-out',
      all(near(factor_of(h, h * 2), 0.5, 1e-9) for h in (30, 180, 720)))
anchors = {0: 1.0000, 60: 0.7500, 180: 0.5000, 360: 0.3333,
           720: 0.2000, 1440: 0.1111}
check('F at h = 180 minutes matches the anchors',
      all(near(factor_of(age), want) for age, want in anchors.items()))
check('a future date and a missing date are unfaded',
      factor_of(-30) == 1.0
      and freshness_factor({'id': 'x', 'content': 'x'}, fade(), NOW) == 1.0)
check('a year-old post is still above zero',
      0 < factor_of(365 * 24 * 60) < anchors[1440])


def engagement(base, bonus=0.0):
    return math.log1p(base + bonus) + EPSILON


check('engagement anchors',
      near(engagement(0), 0.5000) and near(engagement(1), 1.1931)
      and near(engagement(10), 2.8979) and near(engagement(100), 5.1151)
      and near(engagement(0, 2), 1.5986) and EPSILON == 0.5)

heat_mod = Modifier(type='trending', growth_threshold=2.2)
hot = post('h', 5, tags=('news',))
check('trending: under the threshold is not hot, at it the amplitude '
      'is about 1.5816, and heat 5 is about 1.8959',
      trending_factor(hot, {'news': 2.0}, EMPTY_TRENDS, heat_mod) is None
      and near(trending_factor(hot, {'news': 2.2}, EMPTY_TRENDS, heat_mod),
               1.5816)
      and near(trending_factor(hot, {'news': 5.0}, EMPTY_TRENDS, heat_mod),
               1.8959))
server_only = trending_factor(
    hot, {}, ServerTrendContext(trending_status_ids={'h'}), heat_mod)
both = trending_factor(
    hot, {'news': 5.0}, ServerTrendContext(trending_status_ids={'h'}),
    heat_mod)
check('a server trend is 1.35, and heat times that caps at 2',
      server_only == SERVER_TREND == 1.35 and both == TREND_CAP == 2.0)
check('non-finite heat is very high, so the factor caps at 2',
      trending_factor(hot, {'news': float('inf')}, EMPTY_TRENDS, heat_mod)
      == TREND_CAP)


# --- connection points ----------------------------------------------------

check('stored points become reactions: 50 is 2, text and a bool are not',
      connection_points(50) == 2.0 and connection_points('50') == 2.0
      and connection_points(0) is None and connection_points(-1) is None
      and connection_points('fifty') is None and connection_points(True)
      is None and connection_points(float('nan')) is None
      and CONNECTION_SCALE == 25.0)
check('a stored bonus above one million is capped, then scaled',
      connection_points(1e9) == 1_000_000 / 25)


# --- the cook: positive, monotone, ordered by the logarithm ---------------

def cooked(statuses, mods, following=None, server=None):
    return score_statuses(statuses, recipe(*mods), now=NOW,
                          following_ids=following, server=server)


plain = [post('a', 10, fav=1), post('b', 10, fav=10), post('c', 10, fav=100)]
ordered, scores, meta = cooked(plain, [fade()])
check('more reactions rank higher, and every score is above zero',
      [item['id'] for item in ordered] == ['c', 'b', 'a']
      and all(scores[item['id']] > 0 for item in plain))
ages = [post(str(n), n * 60, fav=10) for n in (1, 6, 24)]
ordered, scores, meta = cooked(ages, [fade(360)])
check('the same engagement ranks newer first',
      [item['id'] for item in ordered] == ['1', '6', '24']
      and meta['fresh']['1'] > meta['fresh']['6'] > meta['fresh']['24'] > 0)
bonus = Modifier(type='connection', bonus_score=50)
followed = post('f', 30, author='me')
other = post('o', 30, author='them')
ordered, scores, _meta = cooked([other, followed], [bonus, fade()], {'me'})
check('a connection bonus raises the followed post, and fades with it',
      ordered[0]['id'] == 'f' and scores['f'] > scores['o']
      and scores['f'] < engagement(0, 2))

# Realistic ages (up to about ten years) and engagement up to a million:
# the logarithm and the linear score put the page in the same order.
rng = random.Random(14)
sample = [post('s%d' % n, rng.randint(0, 10 * 365 * 24 * 60),
               fav=rng.choice([0, 1, 10, 100, 10 ** 6]),
               reblog=rng.choice([0, 1, 20]), reply=rng.choice([0, 3]))
          for n in range(40)]
ordered, scores, meta = cooked(sample, [fade(360), heat_mod])
by_linear = order_statuses(sample, scores, 'score')
by_log = order_statuses(sample, scores, 'score', meta['log_scores'])
check('the logarithm orders the page the same way as the linear score',
      [item['id'] for item in by_linear] == [item['id'] for item in by_log]
      == [item['id'] for item in ordered]
      and all(math.isfinite(meta['log_scores'][item['id']])
              and scores[item['id']] > 0 for item in sample))
check('a missing log key sorts last, below a negative rank',
      [item['id'] for item in order_statuses(
          sample[:2], scores, 'score', {'s0': -1.0})] == ['s0', 's1'])

inner_old = (NOW - timedelta(days=30)).isoformat()
boost = post('boost', 0, fav=4)
boost['reblog'] = post('inner', 0, fav=4)
boost['reblog']['created_at'] = inner_old
direct = post('direct', 0, fav=4)
direct['created_at'] = inner_old
check('a boost is aged by the boosted post, not by the boost',
      freshness_factor(boost, fade(), NOW)
      == freshness_factor(direct, fade(), NOW) < 1.0)


# --- contract and quality agree with the kitchen -------------------------

rng = random.Random(7)
disagree = 0
for n in range(200):
    minutes = rng.choice([-5, 0, 1, 30, 180, 1440, 20_000])
    decay = rng.choice([60, 120, 360, 720, 1440])
    status = post('c%d' % n, minutes, fav=rng.randint(0, 50))
    got = freshness_factor(status, fade(decay), NOW)
    want = contract.expected_freshness(status, decay, NOW)
    if want is None or abs(got - want) > 1e-9:
        disagree += 1
check('the contract fade matches the kitchen on 200 posts', disagree == 0)

old = {'fav': 10, 'created_c': '2026-01-01T00:00:00+00:00'}
when = datetime(2026, 1, 11, tzinfo=timezone.utc)
check('quality keeps the 0.2 floor for revision 13 and drops it at 14',
      quality.quality_score(old, [60.0], when, revision=13) == 2.0
      and 0 < quality.quality_score(old, [60.0], when, revision=14) < 2)

bare = post('bare', 0, fav=10)
_, bare_scores, bare_meta = cooked([bare], [fade()])
check('the returned score is the engagement, unfaded at age 0',
      abs(bare_meta['fresh']['bare'] - 1.0) < 1e-12
      and abs(bare_scores['bare'] - (math.log1p(10) + EPSILON)) < 1e-9)
audit = Recorder(default_recipe('score'))
scored = post('z', 20, fav=3, author='me')
_ordered, got, _meta = score_statuses(
    [scored], recipe(fade(), bonus), now=NOW, audit=audit,
    following_ids={'me'})
row = audit.factors['z']
check('the returned score is the recorded engagement times its fade',
      near(row['engagement'], engagement(3, 2))
      and abs(got['z'] - row['engagement'] * row['fresh']) < 1e-9
      and not audit.floored and not audit.trend_lifted)
tiny = math.ldexp(1.0, -1074)
check('a fade whose half underflows stays positive and does not raise',
      freshness_factor(post('old', 60), fade(tiny), NOW) > 0
      and freshness_factor(post('new', 0), fade(tiny), NOW) == 1.0
      and contract.expected_freshness(post('old', 60), tiny, NOW) > 0
      and 0 < quality.quality_score(
          {'fav': 10, 'created_c': (NOW - timedelta(minutes=60)).isoformat()},
          [tiny], NOW) < 1)
# --- trending times sentiment: capped under one reaction ------------------

check('the boost cap sits just under one reaction over none',
      1.0 < BOOST_CAP < (math.log1p(1.0) + EPSILON) / EPSILON
      and TREND_CAP * 2.0 > BOOST_CAP)
boosted = [post('z0', 30, tags=('news',)), post('one', 30, fav=1)]
mods = [fade(), Modifier(type='trending', growth_threshold=2.2),
        Modifier(type='sentiment_boost', sentiment_boost=1.0)]
ordered, scores, meta = score_statuses(
    boosted, recipe(*mods), now=NOW, sentiment_by_id={'z0': 1.0},
    server=ServerTrendContext(trending_status_ids={'z0'}))
check('a post with no reactions, trending and positive, stays under a '
      'post with one reaction of the same age (1.35 x 2 would pass it)',
      [item['id'] for item in ordered] == ['one', 'z0']
      and scores['z0'] < scores['one']
      and near(scores['z0'] / meta['fresh']['z0'], EPSILON * BOOST_CAP,
               1e-9))
ordered, scores, meta = score_statuses(
    [post('t', 30)], recipe(*mods), now=NOW,
    server=ServerTrendContext(trending_status_ids={'t'}))
check('a boost under the cap is left as it is',
      near(scores['t'] / meta['fresh']['t'], EPSILON * SERVER_TREND, 1e-9))

# --- the heat cut counts in decimals ---------------------------------------

check('18.4 % of 375 hides 69 (float arithmetic gives 68)',
      heat.hidden_count(18.4, 375) == 69
      and heat.hidden_count('18.4', 375) == 69
      and heat.legacy_hidden_count(18.4, 375) == 69)
check('the revision-14 cut floors, never empties a page and hides none '
      'of none',
      heat.legacy_hidden_count(50, 7) == 3
      and heat.legacy_hidden_count(100, 5) == 4
      and heat.legacy_hidden_count(99.9, 1) == 0
      and heat.legacy_hidden_count(30, 0) == 0
      and heat.legacy_hidden_count(30, -3) == 0
      and heat.legacy_hidden_count(0, 10) == 0
      and heat.legacy_hidden_count(float('nan'), 10) == 0)
check('the revision-15 cut also keeps the page floor',
      heat.hidden_count(50, 7) == 3 and heat.hidden_count(100, 5) == 1
      and heat.hidden_count(99.9, 1) == 0 and heat.hidden_count(30, 0) == 0
      and heat.hidden_count(30, -3) == 0
      and heat.hidden_count(float('nan'), 10) == 0)

# --- a record with no revision is read as the oldest -----------------------

_no_rev = {
    'outcome': {'status': 'ok'},
    'clock': {'now_utc': '2026-01-11T00:00:00+00:00'},
    'recipe': {'snapshot': {'kitchen': {'modifiers': [
        {'type': 'freshness', 'decay_minutes': 60}]}}},
    'posts': [{'id': '1', 'rules': {}, 'facts': {
        'fav': 10, 'created_c': '2026-01-01T00:00:00+00:00'}}]}
check('the quality report reads a record with no revision as the oldest '
      '(linear, unfloored), as the Kitchen Report rows do',
      quality.assess_pages([_no_rev])['kitchen']['avg_quality_score'] == 0.0
      and quality.assess_pages([dict(_no_rev, engine_rev=14)])
      ['kitchen']['avg_quality_score'] > 0.0)

check('the engine revision is 18',
      ENGINE_REV == REV_CONST == 18)

sys.exit(1 if failures else 0)
