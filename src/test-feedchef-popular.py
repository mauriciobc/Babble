#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef, engine revision 15: the heat cut is an exact rational count
(monotone in the percent, and a page keeps four posts), the Popular badge
is strictly above the 90th percentile of scores above 0, and the pantry
keeps the newest wrapper of each post.

Display-free."""

import math
import os
import sys
from fractions import Fraction
from types import SimpleNamespace

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))
sys.path.insert(0, os.path.join(os.path.dirname(srcdir), 'bench'))

from src.testkit.feedchefkit import check, failures
from src.feedchef import audit as auditmod
from src.feedchef import auditbuild
from src.feedchef import auditreport, cookreport
from src.feedchef import heat
from src.feedchef import pantry as pantrymod
from src.feedchef import quality
from src.feedchef.audit import PantryTrace
from src.feedchef.recipe import Modifier, default_recipe
from feedchefaudit import evaluate as evalmod


def oracle(percent, total, kept=0):
    """The revision-15 hide count, written out here with Fraction and not
    read from ``heat.hidden_count``."""
    number = heat.clean(percent)
    if number <= 0 or total <= 0:
        return 0
    share = Fraction(str(number)) * total / 100
    asked = min(share.numerator // share.denominator, total - 1)
    try:
        spare = int(kept)
    except (TypeError, ValueError):
        spare = 0
    return min(max(0, asked), max(0, total + spare - heat.MIN_LEFT))


ANCHORS = (
    (90, 1, 0, 0), (90, 2, 0, 0), (90, 3, 0, 0), (90, 4, 0, 0),
    (90, 5, 0, 1), (90, 6, 0, 2), (90, 5, 1, 2), (90, 5, 3, 4),
    (90, 6, 2, 4), (25, 40, 0, 10), (90, 40, 0, 36), (90, 30, 0, 26),
    (25, 4, 1, 1), (50, 4, 1, 1), (7.3, 100, 0, 7), (7.3, 40, 0, 2),
    (7.3, 10, 0, 0), (29.999, 100, 0, 29), (29.999, 10, 0, 2),
    (18.4, 375, 0, 69), (0, 40, 0, 0), (90, 0, 4, 0),
)
for percent, total, kept, wanted in ANCHORS:
    found = heat.hidden_count(percent, total, kept)
    check('hide floor(%s%% of %d, %d kept) is %d (got %d)'
          % (percent, total, kept, wanted, found),
          found == wanted == oracle(percent, total, kept))

check('18.4 of 375 is 69; the binary float floor is 68',
      heat.hidden_count(18.4, 375) == 69
      and math.floor(18.4 * 375 / 100.0) == 68)
check('Fire of 30 is trimmed, Fire of 40 is not, and a batch of one is not',
      heat.trimmed(90, 30) and not heat.trimmed(90, 40)
      and not heat.trimmed(90, 1))

PERCENTS = (0, 1, 7.3, 25, 29.999, 50, 75, 90, 95, 100)
broke = []
for total in range(0, 41):
    for kept in (0, 1, 5, 30):
        counts = [heat.hidden_count(percent, total, kept)
                  for percent in PERCENTS]
        if counts != sorted(counts):
            broke.append((total, kept, counts))
        if total + kept >= heat.MIN_LEFT:
            left = [total + kept - count for count in counts]
            if any(have < heat.MIN_LEFT for have in left):
                broke.append(('left', total, kept, left))
        if total > 0 and any(count >= total for count in counts):
            broke.append(('all', total, kept, counts))
check('a higher percent never hides fewer, and the page keeps %d'
      % heat.MIN_LEFT, not broke)

check('the revision-14 step-down is not monotone: 50 percent of 4 with '
      '1 kept hid nothing, 25 percent hid one; the clamp hides one either '
      'way',
      heat.legacy_hidden_count(heat.legacy_used(25, 4, 1), 4) == 1
      and heat.legacy_hidden_count(heat.legacy_used(50, 4, 1), 4) == 0
      and heat.hidden_count(25, 4, 1) == heat.hidden_count(50, 4, 1) == 1)


def badges(scores):
    threshold = heat.fire_threshold(scores)
    if threshold is None:
        return None, 0
    return threshold, sum(score > threshold for score in scores
                          if isinstance(score, (int, float))
                          and math.isfinite(score))


check('40 distinct positive scores wear 4 badges, 100 wear 10',
      badges([float(i) for i in range(1, 41)])[1] == 4
      and badges([float(i) for i in range(1, 101)])[1] == 10)
check('equal scores, and a page of zeros, badge nobody (no 0.0 threshold)',
      heat.fire_threshold([3.0] * 40) is None
      and heat.fire_threshold([0.0] * 40) is None
      and heat.fire_threshold([0.0, 0.0, 1.0]) is None)
line, worn = badges([1.0] * 35 + [100.0] * 5)
check('five posts tied at the top of 40 reach p90, so nobody is above it '
      '(threshold %s)' % line, line == 100.0 and worn == 0)
check('four posts tied at the top of 40 are still badged',
      badges([1.0] * 36 + [100.0] * 4)[1] == 4)
check('a non-finite score is ignored and does not raise',
      badges([float('nan'), float('inf'), 1.0, 2.0, 3.0])[1] == 1)
huge = heat.fire_threshold([10 ** 10000, 1.0, 2.0, 3.0])
check('an integer too large to become a float is ignored and does not raise',
      huge is not None and sum(score > huge for score in (1.0, 2.0, 3.0)) == 1)


def post(sid, content=None):
    status = {'id': str(sid), 'content': '<p>x</p>',
              'account': {'id': 'a'}, 'reblog': None}
    if content is not None:
        status['reblog'] = {'id': str(content), 'content': '<p>y</p>',
                             'account': {'id': 'b'}}
    return status


def merged_ids(mlt=(), tags=(), scope=()):
    trace = PantryTrace()
    found = pantrymod.merge_pantry(
        more_like_this=list(mlt), hashtag_posts=list(tags),
        scope_posts=list(scope), includes=[], excludes=[], origins=trace)
    again = pantrymod.merge_pantry(
        more_like_this=list(mlt), hashtag_posts=list(tags),
        scope_posts=list(scope), includes=[], excludes=[],
        origins=PantryTrace())
    return [item['id'] for item in found], trace, [item['id'] for item in again]


ids, trace, again = merged_ids(
    mlt=[post(10, 'c1'), post(30, 'c1')],
    tags=[post(20, 'c1')], scope=[post(40)])
check('three boosts of one post keep the newest, in its own slot (%s)'
      % ids, ids == ['30', '40'] == again
      and trace.removed['10'] == 'pantry_duplicate_content'
      and trace.removed['20'] == 'pantry_duplicate_content'
      and trace.duplicates == 0)
ids, trace, again = merged_ids(
    mlt=[post(100)], scope=[post(200, 100)])
check('an original and a newer boost of it keep the boost (%s)' % ids,
      ids == ['200'] == again
      and trace.removed['100'] == 'pantry_duplicate_content')
ids, trace, _again = merged_ids(
    mlt=[post(5)], tags=[post(5)])
check('the same wrapper id twice is still a duplicate, not a content one',
      ids == ['5'] and trace.duplicates == 1
      and 'pantry_duplicate_content' not in trace.removed.values())
ids, trace, _again = merged_ids(scope=[{'id': '', 'content': '<p>x</p>'}])
check('a post with no id is counted and not merged',
      ids == [] and trace.no_id == 1)
ids, _trace, again = merged_ids(
    mlt=[post(50, 'c9')], scope=[post(10, 'c9')])
check('a newer id in an earlier bucket keeps that bucket\'s place (%s)'
      % ids, ids == ['50'] == again)

recipe = default_recipe('dedup')
recipe.pantry.hashtags_include = ['cats']
record = SimpleNamespace(guard_broken={}, recipe=recipe)
build = auditbuild.Build()
passed = auditbuild._rules(record, build, '1', None)
dropped = auditbuild._rules(record, build, '1', 'pantry_duplicate_content')
heated = auditbuild._rules(record, build, '1', 'heat_cut')
check('a content duplicate was dropped before any promise, and a heat '
      'cut still shows the pantry promise as passed',
      passed['hashtags_include'] == 'pass'
      and set(dropped.values()) == {'n/a'}
      and heated['hashtags_include'] == 'pass'
      and auditmod.is_reason('pantry_duplicate_content'))
check('the report names a second boost in the reader\'s words',
      auditreport.reason_text('pantry_duplicate_content')
      == 'Same post reached through another boost')

shown = {'outcome': {'status': 'ok'}, 'posts': [],
         'heat': [{'requested': 90, 'used': 90, 'trimmed': True}]}
plain = {'outcome': {'status': 'ok'}, 'posts': [],
         'heat': [{'requested': 90, 'used': 90, 'trimmed': False}]}
stepped = {'outcome': {'status': 'ok'}, 'posts': [],
           'heat': [{'requested': 90, 'used': 75}]}
check('the cook summary says the floor trimmed, and an old stepped row '
      'still counts',
      quality.cook_summary([shown])['heat_stepped']
      and not quality.cook_summary([plain])['heat_stepped']
      and quality.cook_summary([stepped])['heat_stepped'])


def _report_title(row):
    report = cookreport.cook_report([{
        'outcome': {'status': 'ok'}, 'summary': {}, 'heat': [row],
        'recipe': {'snapshot': {
            'pantry': {'scope': 'home'}, 'diet': {'hard_filters': {}},
            'kitchen': {'modifiers': []}}}}])
    return [item.title for section in report.sections for item in section.rows]


check('a trimmed row is titled Heat Level Trimmed, and a false flag is not '
      'a step-down',
      'Heat Level Trimmed' in _report_title(
          {'requested': 90, 'used': 90, 'before': 30, 'after': 4,
           'judged': 30, 'trimmed': True})
      and 'Heat Level Stepped Down' not in _report_title(
          {'requested': 90, 'used': 90, 'before': 40, 'after': 4,
           'judged': 40, 'trimmed': False}))

loser = {'id': '1', 'cid': 'c', 'facts': {'tags': []}}
kept = {'id': '9', 'cid': 'c', 'removal': None}
rebuilt = SimpleNamespace(
    recipe=default_recipe('justify'), entries=lambda: [loser, kept])
check('a content duplicate is justified when a newer copy was kept',
      evalmod._justified(loser, 'pantry_duplicate_content', rebuilt, {}, [])
      is None)
older = {'id': '9', 'cid': 'c', 'facts': {'tags': []}}
newer = {'id': '1', 'cid': 'c', 'removal': None}
rebuilt = SimpleNamespace(
    recipe=default_recipe('justify'), entries=lambda: [older, newer])
check('and not when the copy that stayed is the older one',
      evalmod._justified(older, 'pantry_duplicate_content', rebuilt, {}, [])
      == 'no newer copy of this post was kept')

bare = default_recipe('no rows')
bare.kitchen.modifiers = [Modifier(type='heat', percentile_threshold=90)]
clamped, clamped_why = evalmod._heat_expected(bare, 10, None, 0, 15)
plain, plain_why = evalmod._heat_expected(bare, 10, None, 0, 14)
check('a revision-15 record with no heat rows still clamps (6, not 9)',
      clamped == 6 and clamped_why == ''
      and plain == 9 and plain_why == '')
custom = default_recipe('decimal')
custom.kitchen.modifiers = [
    Modifier(type='heat', percentile_threshold=18.4)]
decimal_row = {'requested': 18.4, 'used': 18.4, 'before': 375,
               'after': 306, 'judged': 375}
binary_row = dict(decimal_row, after=307)
decimal_hide, decimal_why = evalmod._heat_expected(
    custom, 375, [decimal_row], 0, 14)
_binary_hide, binary_why = evalmod._heat_expected(
    custom, 375, [binary_row], 0, 14)
check('a revision-14 row of 18.4% of 375 hides 69, and 68 does not pass',
      decimal_hide == 69 and decimal_why == '' and binary_why != '')
selected = [
    {'id': '1', 'score': {'final': 10 ** 10000, 'fire': False}},
    {'id': '2', 'score': {'final': 1.0, 'fire': False}},
    {'id': '3', 'score': {'final': 3.0, 'fire': True}},
]
tally = evalmod.Tally()
evalmod._check_fire(tally, selected, 15)
check('a revision-15 audit with a huge score returns a tally',
      tally.verdict('fire') in ('PASS', 'FAIL'))

sys.exit(1 if failures else 0)
