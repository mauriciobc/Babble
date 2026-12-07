#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef quality and health over damaged audit records. No display.

A log that was edited, truncated or written by something else must be left
out rather than break the numbers of a recipe, whether it comes from disk or
is handed in live; a server count that is not a usable number is 0 and
flagged; and the report functions skip a damaged field rather than raise.
"""

import copy
import json
import os
import random
import sys
import tempfile

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))
sys.path.insert(0, os.path.join(os.path.dirname(srcdir), 'bench'))

from src.testkit.feedchefkit import check, finish
from feedchefaudit import fuzz
from src.feedchef import auditreport, history, quality
from src.feedchef import audit as auditmod
from src.feedchef import decisionlog as logmod

TMP = tempfile.mkdtemp(prefix='feedchef-quality-records-')
logmod.set_root(os.path.join(TMP, 'logs'))
KEY = 'https://records.example#1'

# --- count_of is total -----------------------------------------------------

def count_is(value, want):
    try:
        return quality.count_of(value) == want
    except Exception as error:
        print('# count_of(%.20r) raised %r' % (value, error))
        return False


check('count_of(10**400) is (0.0, True)',
      count_is(10 ** 400, (0.0, True)))
check('count_of of a huge negative int is flagged too',
      count_is(-10 ** 400, (0.0, True)))
check('count_of: text, NaN, infinity and a negative are flagged; None and a '
      'plain count are not',
      all(count_is(v, (0.0, True))
          for v in ('many', float('nan'), float('inf'), -1, True, [1]))
      and count_is(None, (0.0, False)) and count_is(7, (7.0, False)))

# --- good records ----------------------------------------------------------

GOOD = []
for case in range(80):
    rng = random.Random(7000 + case)
    recipe = fuzz.random_recipe(rng)
    world = fuzz.World(rng, recipe)
    for result in fuzz.cook(world, recipe, case, pages=1, now=fuzz.NOW):
        record = result.logger.record
        if (record and record['outcome']['status'] in auditmod.SHOWN
                and len(record['posts']) >= 3
                and any(p.get('score') and not p.get('removal')
                        for p in record['posts'])):
            GOOD.append(record)
    if len(GOOD) >= 3:
        break
check('the fuzz wrote three shown records to damage (%d)' % len(GOOD),
      len(GOOD) >= 3)
GOOD = [copy.deepcopy(r) for r in GOOD[:3]]
for number, record in enumerate(GOOD):
    record['cook_id'] = 'c%d' % number
    record['recipe']['hash'] = 'hash%d' % number


def damaged(change, base=0):
    record = copy.deepcopy(GOOD[base])
    record['cook_id'] = 'bad'
    record['recipe']['hash'] = 'hashbad'
    change(record)
    return record


def no_stage(record):
    record['posts'][0]['removal'] = {'reason': 'heat_cut'}


def heat_text(record):
    record['heat'] = ['x']


def hash_list(record):
    record['recipe']['hash'] = ['a', 'b']


def ranked(record):
    """A post that was ranked (the explanation reads its reactions)."""
    return next(p for p in record['posts']
                if p.get('score') and not p.get('removal'))


def fav_huge(record):
    ranked(record)['facts']['fav'] = 10 ** 400


def fav_text(record):
    ranked(record)['facts']['fav'] = 'many'


def stage_number(record):
    record['posts'][0]['removal'] = {'stage': 3, 'reason': 'heat_cut'}


def status_list(record):
    record['outcome']['status'] = ['ok']


def modifiers_number(record):
    record['recipe']['snapshot']['kitchen']['modifiers'] = 5


def by_reason_text(record):
    record['summary']['by_reason'] = {'heat_cut': 'lots'}


# (label, change, left out): a record the shape check refuses is left out;
# one whose counts are unusable stays, with the counts read as 0 and flagged.
CASES = (('removal without a stage', no_stage, True),
         ('heat as a list of text', heat_text, True),
         ('an unhashable recipe hash', hash_list, True),
         ('a stage that is not text', stage_number, True),
         ('a status that is a list', status_list, True),
         ('modifiers that are a number', modifiers_number, True),
         ('a huge favourite count', fav_huge, False),
         ('a textual favourite count', fav_text, False),
         ('reasons with a text count', by_reason_text, False))


def write(recipe_id, record, stamp):
    """A log file the way the decision log names and shapes one."""
    directory = logmod.log_dir(KEY)
    os.makedirs(directory, exist_ok=True)
    session = '%d_%s' % (1_700_000_000_000 + stamp, recipe_id)
    path = os.path.join(directory, 'session_%s__c%s_%06d.json' % (
        session, record['cook_id'], stamp))
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump({'session_id': session, 'recipe_id': recipe_id,
                   'timestamp': 1_700_000_000 + stamp, 'audit': record},
                  handle)


def seed(recipe_id, extra=None):
    for number, record in enumerate(GOOD):
        write(recipe_id, record, number)
    if extra is not None:
        write(recipe_id, extra, 10)


seed('base')
BASE = history.health_of('base', account_key=KEY)
check('the good records alone have a health to compare with',
      BASE != history.health_of('none', account_key=KEY))
LIVE_BASE = history.analyze(fuzz.default_recipe('base'), GOOD,
                            account_key=KEY)

for number, (label, change, left_out) in enumerate(CASES):
    bad = damaged(change)
    recipe_id = 'case%d' % number

    # From disk.
    seed(recipe_id, bad)
    try:
        health_disk = history.health_of(recipe_id, account_key=KEY)
        mapped = history.health_map([recipe_id], account_key=KEY)[recipe_id]
        ok = True
    except Exception as error:
        print('# %s raised %r' % (label, error))
        health_disk = mapped = None
        ok = False
    check('%s: health_of and health_map on disk do not raise' % label, ok)
    if left_out:
        check('%s: the record on disk is left out, so the health is that '
              'of the good records alone' % label,
              health_disk == BASE and mapped == BASE)
    else:
        check('%s: the record on disk is kept and judged' % label,
              len(history.load_records(recipe_id, account_key=KEY)) == 4)

    # Live.
    try:
        live_health = history.health_of(recipe_id, [bad], account_key=KEY)
        found = history.analyze(fuzz.default_recipe(recipe_id),
                                GOOD + [bad], account_key=KEY)
        ok = True
    except Exception as error:
        print('# %s raised %r' % (label, error))
        live_health = found = None
        ok = False
    check('%s: health_of and analyze with the record live do not raise'
          % label, ok)
    if left_out and ok:
        check('%s: the live record is left out too: the same metrics and '
              'recommendations as the good records alone' % label,
              found.metrics == LIVE_BASE.metrics
              and [r.id for r in found.recommendations]
              == [r.id for r in LIVE_BASE.recommendations]
              and live_health == health_disk)
    if not left_out and ok:
        # The pantry stage holds every post of the page, the damaged one
        # included, whatever removed it later.
        flagged = found.metrics['pantry']['bad_counts']
        check('%s: the page is still judged (%d flagged counts)'
              % (label, flagged),
              found.metrics['pages'] == 4
              and (flagged >= 1 or 'fav' not in label))

    # The report functions, on the raw record.
    try:
        auditreport.cook_report([bad])
        for entry in bad['posts']:
            auditreport.explain_post(entry, bad)
        ok = True
    except Exception as error:
        print('# %s raised %r' % (label, error))
        ok = False
    check('%s: cook_report and explain_post do not raise' % label, ok)

# An analysis that cannot be judged says so once and is Unknown.
broken = copy.deepcopy(GOOD[0])
broken['posts'][0]['facts'] = {'fav': 1}
check('a record of the right shape but with an engine fault is not '
      'breaking analyze: it returns an Analysis',
      isinstance(history.analyze(fuzz.default_recipe('x'), [broken],
                                 account_key=KEY), history.Analysis))

# Top-level shapes `_shaped` refuses never come from disk, but the engine's
# in-memory records go to the report as they are.
def entry_is(key, value):
    def change(record):
        ranked(record)[key] = value
    return change


def record_is(key, value):
    def change(record):
        record[key] = value
    return change


SHAPES = (('facts a list', entry_is('facts', [1])),
          ('score a list', entry_is('score', [1])),
          ('follow a string', entry_is('follow', 'x')),
          ('rules a list', entry_is('rules', ['a'])),
          ('sent a string', entry_is('sent', 'x')),
          ('removal a list', entry_is('removal', [1])),
          ('outcome a string', record_is('outcome', 'ok')),
          ('summary a list', record_is('summary', [1])),
          ('recipe a string', record_is('recipe', 'x')),
          ('clock a list', record_is('clock', [1])),
          ('merge a string', record_is('merge', 'x')),
          ('cluster a list', record_is('cluster', [1])),
          ('posts a dict', record_is('posts', {'a': 1})),
          ('env a list', record_is('env', [1])),
          ('app a string', record_is('app', 'x')))
TOTAL = auditreport.cook_report(GOOD)
check('cook_report of the good records sums their own summaries '
      '(%d gathered, %d shown)' % (TOTAL.gathered, TOTAL.selected),
      TOTAL.gathered == sum(r['summary']['raw_fetched'] for r in GOOD)
      and TOTAL.selected == sum(r['summary']['selected'] for r in GOOD)
      and TOTAL.removed == {
          reason: sum(r['summary']['by_reason'].get(reason, 0)
                      for r in GOOD)
          for reason in {k for r in GOOD for k in r['summary']['by_reason']}
          if sum(r['summary']['by_reason'].get(reason, 0)
                 for r in GOOD)})
for label, change in SHAPES:
    shaped = copy.deepcopy(GOOD[0])
    change(shaped)
    try:
        auditreport.cook_report([shaped])
        for entry in (shaped['posts'] if isinstance(shaped['posts'], list)
                      else [GOOD[0]['posts'][0]]):
            auditreport.explain_post(entry, shaped)
        # The damaged post itself, read from the original list.
        for entry in GOOD[0]['posts']:
            auditreport.explain_post(entry, shaped)
        ok = True
    except Exception as error:
        print('# %s raised %r' % (label, error))
        ok = False
    check('report: %s does not raise' % label, ok)
    # What a damaged section does not hold is still reported: the good
    # sections of the same record read as they would from a good one.
    if ok and label.split()[0] not in ('outcome', 'summary', 'recipe'):
        same = auditreport.cook_report([shaped])
        base = auditreport.cook_report([GOOD[0]])
        check('report: %s leaves the counts of the good sections as they '
              'are' % label,
              (same.gathered, same.selected, same.removed)
              == (base.gathered, base.selected, base.removed))

# Damaged fields of the report's other readers.
worse = copy.deepcopy(GOOD[0])
worse['recipe']['snapshot']['pantry'] = 'x'
worse['recipe']['snapshot']['diet'] = ['y']
worse['merge'] = {'inserted': 5}
worse['summary'] = {'raw_fetched': 10 ** 400, 'selected': 'x',
                    'by_reason': ['z']}
worse['posts'][0]['facts'] = {'fav': 10 ** 400, 'reblog': 'x',
                              'reply': float('inf')}
worse['posts'][0]['score'] = {'base': 1, 'final': 2, 'relevance': float('nan'),
                              'fresh': 'x'}
worse['posts'][0]['removal'] = None
worse['page_index'] = 'x'
try:
    auditreport.cook_report([worse])
    for entry in worse['posts']:
        auditreport.explain_post(entry, worse)
    ok = True
except Exception as error:
    print('# raised %r' % (error,))
    ok = False
check('cook_report and explain_post skip damaged fields of every kind', ok)
check('the report counts a damaged count as 0',
      auditreport.cook_report([worse]).gathered == 0)

finish()
