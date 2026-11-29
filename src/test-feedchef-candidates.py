#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef's candidate pool, with no display and no request: the ordered
merge of retained posts and a newer delta (new payload wins, position and
origins kept), deletion, wrapper ids, numeric-aware high-water marks, the
JSON snapshot round trip, malformed snapshots that change nothing, and the
1,000-candidate bound with visible-first eviction.

The ordering is held against ``timelinebase.id_key`` itself, and a
subprocess proves the module imports and works with ``gi`` blocked, so the
engine worker can use it without GTK.
"""

import ast
import json
import os
import random
import subprocess
import sys

# Never the user's real dconf, data, state or cache.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
root = os.path.dirname(srcdir)
sys.path.insert(0, root)

from src.testkit.feedchefkit import check, failures  # noqa: E402
from src import postcache  # noqa: E402
from src.feedchef import candidates as cand  # noqa: E402
from src.timelinebase import id_key as timeline_id_key  # noqa: E402


def status(status_id, **fields):
    return {'id': status_id, **fields}


def ids(statuses):
    return [entry['id'] for entry in statuses]


def pool_of(*numbers, cap=cand.DEFAULT_CAP, origin='scope'):
    pool = cand.CandidatePool(cap=cap)
    pool.extend([status(str(number)) for number in numbers], origin)
    return pool


def refused(pool, entries):
    """*pool* refuses *entries* with CandidateError and is unchanged."""
    before = pool.snapshot()
    order = ids(pool.ordered_statuses())
    try:
        pool.restore(entries)
    except cand.CandidateError:
        raised = True
    else:
        raised = False
    return (raised and pool.snapshot() == before
            and ids(pool.ordered_statuses()) == order)


def cap_refused(value):
    try:
        cand.CandidatePool(cap=value)
    except cand.CandidateError:
        return True
    return False


# --- the module is pure: standard library only, no GTK at import ------------

with open(os.path.join(srcdir, 'feedchef', 'candidates.py'),
          encoding='utf-8') as handle:
    tree = ast.parse(handle.read())
imports = set()
for node in ast.walk(tree):
    if isinstance(node, ast.Import):
        imports.update(name.split('.')[0]
                       for name in (alias.name for alias in node.names))
    elif isinstance(node, ast.ImportFrom):
        imports.add((node.module or '').split('.')[0])
check('candidates.py imports the standard library only: no gi, no Feed '
      'Chef module (%s)' % ', '.join(sorted(imports)),
      bool(imports)
      and all(name in sys.stdlib_module_names for name in imports))

blocked = """
import sys


class NoGi:
    def find_spec(self, name, path=None, target=None):
        if name == 'gi' or name.startswith('gi.'):
            raise ImportError('gi is blocked')
        return None


sys.meta_path.insert(0, NoGi())
sys.path.insert(0, %r)
from src.feedchef.candidates import CandidatePool, newest_scope_id
pool = CandidatePool(cap=2)
pool.extend([{'id': '2'}, {'id': '1'}], 'scope')
assert [entry['id'] for entry in pool.ordered_statuses()] == ['2', '1']
snapshot = pool.snapshot()
clone = CandidatePool(cap=2)
clone.restore(snapshot)
assert clone.snapshot() == snapshot
assert pool.discard('2') is True and len(pool) == 1
assert newest_scope_id([{'id': '9'}, {'id': '10'}]) == '10'
print('no-gi-ok')
""" % root
blocked_run = subprocess.run([sys.executable, '-c', blocked],
                             capture_output=True, text=True)
check('the pool imports and works in a subprocess with gi blocked, as it '
      'does on the engine worker (%s)'
      % ((blocked_run.stderr.strip().splitlines() or [''])[-1]
         if blocked_run.returncode else 'clean'),
      blocked_run.returncode == 0 and 'no-gi-ok' in blocked_run.stdout)

# --- an empty pool and the cap ---------------------------------------------

pool = cand.CandidatePool()
check('a new pool is empty and sits at the D3 cap of 1,000',
      len(pool) == 0 and pool.cap == cand.DEFAULT_CAP == 1000
      and pool.ordered_statuses() == [] and pool.snapshot() == []
      and pool.evict() == [] and cand.newest_scope_id([]) is None)
check('the candidate cap is the post cache cap D3 names',
      cand.DEFAULT_CAP == postcache.MAX_POSTS)
check('CandidateError is a ValueError, the shape a damaged cache raises',
      issubclass(cand.CandidateError, ValueError))
check('the cap is a positive integer, never a bool, a float or text',
      [cap_refused(value) for value in
       (0, -1, True, 1.5, '10', None)] == [True] * 6
      and cand.CandidatePool(cap=1).cap == 1)

# --- insertion order, snapshot shape ---------------------------------------

pool = cand.CandidatePool()
evicted = pool.extend([status('3'), status('1'), status('2')], 'scope')
check('extend keeps the fetch order, not id order, and returns no eviction',
      evicted == [] and ids(pool.ordered_statuses()) == ['3', '1', '2']
      and len(pool) == 3 and '1' in pool and '9' not in pool)
rows = pool.ordered_statuses()
rows.clear()
check('ordered_statuses hands out a new list each time', len(pool) == 3)
snapshot = pool.snapshot()
check('the snapshot is in order, carries the origin and is JSON-friendly',
      [entry['status']['id'] for entry in snapshot] == ['3', '1', '2']
      and all(entry['origins'] == ['scope'] for entry in snapshot)
      and json.loads(json.dumps(snapshot)) == snapshot)
check('membership normalizes the id the same way the pool keys it',
      '1' in pool_of(1) and 1 in pool_of(1) and True not in pool_of(1))

# --- a newer payload wins, in place, and origins are unioned ----------------

pool = pool_of(3, 1, 2)
evicted = pool.upsert(status('1', favourites_count=99), 'hashtag')
check('a newer payload for an existing id wins',
      evicted == [] and pool.ordered_statuses()[1]['favourites_count'] == 99)
check('the update keeps the insertion position',
      ids(pool.ordered_statuses()) == ['3', '1', '2'])
pool.upsert(status('1', favourites_count=100), 'scope')
check('origins are unioned, sorted and unique',
      pool.snapshot()[1]['origins'] == ['hashtag', 'scope'])
pool.upsert(status('1', favourites_count=101), 'scope')
check('an origin already there is not duplicated',
      pool.snapshot()[1]['origins'] == ['hashtag', 'scope'])
pool.upsert(status('4'), 'focus')
pool.upsert(status('3', favourites_count=1), 'focus')
check('a new id is appended, a repeated one stays where it was',
      ids(pool.ordered_statuses()) == ['3', '1', '2', '4']
      and pool.snapshot()[0]['origins'] == ['focus', 'scope'])

# --- a duplicate inside one batch, and the whole batch validated first ------

pool = cand.CandidatePool()
pool.extend([status('a', content='old'), status('b'),
             status('a', content='new')], 'focus')
check('a duplicate inside a batch keeps the first position and the last '
      'payload, with one origin',
      ids(pool.ordered_statuses()) == ['a', 'b']
      and pool.ordered_statuses()[0]['content'] == 'new'
      and pool.snapshot()[0]['origins'] == ['focus'])
pool = pool_of(1)
try:
    pool.extend([status('2'), {'id': ''}], 'scope')
except cand.CandidateError:
    changed = True
else:
    changed = False
check('a batch with one unusable status changes nothing, not even its '
      'good first entry', changed and ids(pool.ordered_statuses()) == ['1'])

# --- what a candidate and an origin may be ---------------------------------

def upsert_refused(candidate, origin='scope'):
    pool = cand.CandidatePool()
    try:
        pool.upsert(candidate, origin)
    except cand.CandidateError:
        return len(pool) == 0
    return False


check('a candidate must be a dictionary with a non-empty scalar id',
      all(upsert_refused(value) for value in (
          None, 'x', [], {}, status(''), status(None), status(True),
          status(1.5), status([]))))
check('an origin must be a non-empty string',
      upsert_refused(status('1'), '') and upsert_refused(status('1'), None)
      and upsert_refused(status('1'), 3))
bad_origin = cand.CandidatePool()
try:
    bad_origin.extend([status('1')], '')
except cand.CandidateError:
    origin_refused = True
else:
    origin_refused = False
check('a bad origin on a batch changes nothing',
      origin_refused and len(bad_origin) == 0)

# --- discard ---------------------------------------------------------------

pool = pool_of(3, 2, 1)
check('discard removes the candidate and keeps the order',
      pool.discard('2') is True and ids(pool.ordered_statuses()) == ['3', '1']
      and len(pool) == 2)
check('discarding a missing, empty or unknown id is a no-op',
      pool.discard('2') is False and pool.discard('') is False
      and pool.discard(None) is False and pool.discard('nope') is False)
check('an integer id is the same candidate as its text',
      pool.discard(3) is True and ids(pool.ordered_statuses()) == ['1'])

# --- numeric and non-numeric ids -------------------------------------------

samples = (None, '', '10', '9', '0012', 12, 3.5, 'abc', 'ABC', '0', 0, True)
check('the candidate ordering is exactly timelinebase.id_key',
      all(cand.id_key(value) == timeline_id_key(value) for value in samples))
check('numeric ids are newest numerically, not as text',
      cand.newest_scope_id([status('9'), status('10')]) == '10'
      and cand.newest_scope_id([status(9), status(10)]) == '10')
check('an id that is not a number sorts after every numeric one, as '
      'timelinebase does',
      cand.newest_scope_id([status('999'), status('abc')]) == 'abc'
      and cand.newest_scope_id(
          [status('10'), status('abc'), status('9')]) == 'abc')
check('statuses without a usable id are skipped, and an empty page has no '
      'high-water mark',
      cand.newest_scope_id([]) is None
      and cand.newest_scope_id(
          [{}, status(''), status(None), 'not-a-status', status('7')]) == '7'
      and cand.newest_scope_id(
          [{}, status(''), status(None), 'not-a-status']) is None)
page = [status('10'), status('9'), status('ABC'), status('abc'), status(12)]
check('the high-water mark is max(ids, key=timelinebase.id_key)',
      [str(value) for value in ids(page)]
      == ['10', '9', 'ABC', 'abc', '12']
      and cand.newest_scope_id(page) == max(ids(page),
                                            key=timeline_id_key) == 'abc')

# --- a boost wrapper is a candidate, the boosted post is not ----------------

inner = status('500', content='<p>the post</p>')
first_boost = {'id': '9002', 'reblog': inner, 'content': ''}
second_boost = {'id': '9001', 'reblog': inner, 'content': ''}
pool = cand.CandidatePool()
pool.extend([first_boost, second_boost], 'scope')
check('two boosts of one post are two candidates, keyed by wrapper id',
      len(pool) == 2 and ids(pool.ordered_statuses()) == ['9002', '9001']
      and '500' not in pool)
check('visibility is the wrapper id: one boost visible leaves the other '
      'hidden, and a single id is one id',
      ids(pool.hidden_statuses({'9002'})) == ['9001']
      and ids(pool.hidden_statuses('9002')) == ['9001'])
pool.upsert({'id': '9002',
             'reblog': status('500', content='<p>edited</p>'),
             'content': ''}, 'hashtag')
check('a boost wrapper takes a new payload and a new origin like any '
      'other candidate',
      pool.ordered_statuses()[0]['reblog']['content'] == '<p>edited</p>'
      and pool.snapshot()[0]['origins'] == ['hashtag', 'scope'])
pool.extend([inner], 'focus')
check('the boosted post can be a candidate too, and is hidden apart from '
      'its wrappers',
      '500' in pool
      and ids(pool.hidden_statuses({'9002', '9001'})) == ['500'])

# --- hidden candidates and the cache's half of the snapshot ----------------

pool = pool_of(3, 2, 1)
pool.upsert(status('2'), 'hashtag')
visible = {'3', '1'}
check('hidden_statuses keeps the pool order and uses the wrapper keys',
      ids(pool.hidden_statuses(visible)) == ['2']
      and ids(pool.hidden_statuses([])) == ['3', '2', '1']
      and ids(pool.hidden_statuses(['3', '9'])) == ['2', '1']
      and ids(pool.hidden_statuses([3])) == ['2', '1'])
check('hidden_snapshot is only the hidden candidates, with their origins',
      [entry['status']['id'] for entry in pool.hidden_snapshot(visible)]
      == ['2']
      and pool.hidden_snapshot([]) == pool.snapshot()
      and pool.hidden_snapshot(visible)[0]['origins']
      == ['hashtag', 'scope'])

# --- a snapshot round-trips through JSON, and replaces what is there --------

pool = cand.CandidatePool()
pool.extend([status('3'), status('2')], 'scope')
pool.upsert(status('3', favourites_count=7), 'hashtag')
pool.extend([status('1')], 'focus')
snapshot = pool.snapshot()
restored = cand.CandidatePool()
restored.extend([status('9')], 'cache')
restored.restore(json.loads(json.dumps(snapshot)))
check('a snapshot round-trips through JSON to the same pool',
      restored.snapshot() == snapshot
      and ids(restored.ordered_statuses()) == ['3', '2', '1']
      and restored.cap == cand.DEFAULT_CAP)
check('restore replaces the pool it is given, it does not merge into it',
      '9' not in restored)
check('the union of origins survives the round trip',
      restored.snapshot()[0]['origins'] == ['hashtag', 'scope'])
restored.restore([])
check('an empty snapshot is a valid empty pool',
      len(restored) == 0 and restored.snapshot() == [])
restored.restore(tuple(snapshot))
check('restore takes the tuple a decoder may hand it',
      restored.snapshot() == snapshot)
snapshot.append({'status': status('8'), 'origins': ['scope']})
snapshot[0]['origins'].append('focus')
check('a snapshot is a new list of new entry dictionaries',
      len(pool) == 3 and pool.snapshot()[0]['origins'] == ['hashtag',
                                                          'scope'])

# --- a malformed snapshot changes nothing ----------------------------------

pool = cand.CandidatePool()
pool.extend([status('1'), status('2')], 'scope')
pool.upsert(status('2'), 'hashtag')
valid_entry = {'status': status('3'), 'origins': ['scope']}
bad_snapshots = (
    ('a snapshot that is not a list', {'candidates': []}),
    ('None in place of a snapshot', None),
    ('an entry that is not a dictionary', ['x']),
    ('an entry with no status', [{'origins': ['scope']}]),
    ('an entry with no origins', [{'status': status('3')}]),
    ('a status that is not a dictionary',
     [{'status': '3', 'origins': ['scope']}]),
    ('a status with no id', [{'status': {}, 'origins': ['scope']}]),
    ('a status with an empty id',
     [{'status': status(''), 'origins': ['scope']}]),
    ('a status with a bool id',
     [{'status': status(True), 'origins': ['scope']}]),
    ('a status with a float id',
     [{'status': status(1.5), 'origins': ['scope']}]),
    ('origins that are not a list',
     [{'status': status('3'), 'origins': 'scope'}]),
    ('an origin that is not a string',
     [{'status': status('3'), 'origins': [1]}]),
    ('an empty origin', [{'status': status('3'), 'origins': ['']}]),
    ('a duplicate id',
     [valid_entry, {'status': status('3'), 'origins': ['focus']}]),
    ('a good entry before the bad one',
     [valid_entry, {'status': status('4'), 'origins': 3}]),
)
for label, entries in bad_snapshots:
    check('restore refuses %s and leaves the pool exactly as it was' % label,
          refused(pool, entries))
check('restore refuses a snapshot past the cap',
      refused(cand.CandidatePool(cap=2),
              [{'status': status(str(number)), 'origins': ['scope']}
               for number in (1, 2, 3)]))
at_cap = cand.CandidatePool(cap=2)
at_cap.restore([{'status': status('1'), 'origins': ['scope']},
                {'status': status('2'), 'origins': ['scope']}])
check('a snapshot exactly at the cap is restored',
      ids(at_cap.ordered_statuses()) == ['1', '2'])
check('after a refused snapshot the pool still takes a good one',
      refused(pool, [{'status': status('4'), 'origins': 3}]))
pool.restore([valid_entry])
check('the good snapshot after the refusals is applied normally',
      ids(pool.ordered_statuses()) == ['3']
      and pool.snapshot()[0]['origins'] == ['scope'])

# --- the cap: hidden first, oldest id first, visible as the last resort -----

bulk = cand.CandidatePool()
bulk.extend([status(str(number)) for number in range(1000, 0, -1)], 'scope')
evicted = bulk.upsert(status('1001'), 'scope')
check('the default cap holds 1,000 and the oldest id leaves first, even '
      'though it was the last one inserted',
      len(bulk) == 1000 and evicted == ['1'] and '1' not in bulk
      and '1000' in bulk and '1001' in bulk
      and ids(bulk.ordered_statuses())[-1] == '1001')

pool = cand.CandidatePool(cap=4)
pool.extend([status('1'), status('2'), status('3'), status('4')], 'scope')
evicted = pool.extend([status('5'), status('6')], 'scope',
                      visible_ids={'5', '6'})
check('an over-cap batch evicts hidden candidates first, oldest id first',
      evicted == ['1', '2']
      and ids(pool.ordered_statuses()) == ['3', '4', '5', '6'])

pool = cand.CandidatePool(cap=3)
evicted = pool.extend([status('100'), status('900'), status('50'),
                       status('1')], 'scope', visible_ids={'900'})
check('a visible candidate is kept even when it has the oldest id',
      evicted == ['1'] and '900' in pool and '1' not in pool)

pool = cand.CandidatePool(cap=2)
evicted = pool.extend([status('1'), status('2'), status('3')], 'scope',
                      visible_ids={'1', '2', '3'})
check('when every candidate is visible the cap still wins, and the oldest '
      'visible id goes last',
      evicted == ['1'] and ids(pool.ordered_statuses()) == ['2', '3'])

pool = cand.CandidatePool(cap=3)
evicted = pool.extend([status('5'), status('4'), status('3'),
                       status('2'), status('1')], 'scope')
check('a batch over the cap reports every eviction in the order removed',
      evicted == ['1', '2']
      and ids(pool.ordered_statuses()) == ['5', '4', '3'])

pool = cand.CandidatePool(cap=2)
pool.extend([status('z'), status('a'), status('10')], 'scope')
check('eviction follows the id ordering: numeric before text',
      ids(pool.ordered_statuses()) == ['z', 'a'])
pool.extend([status('b')], 'scope')
check('and text ids are evicted in text order',
      ids(pool.ordered_statuses()) == ['z', 'b'])

pool = cand.CandidatePool(cap=2)
pool.extend([status('01'), status('1'), status('2')], 'scope')
check('ids that sort equally are evicted in insertion order',
      ids(pool.ordered_statuses()) == ['1', '2'])

pool = cand.CandidatePool(cap=2)
pool.extend([status('1'), status('2')], 'scope')
check('replacing a payload at the cap evicts nothing',
      pool.upsert(status('1'), 'hashtag') == [] and len(pool) == 2)

pool = cand.CandidatePool(cap=2)
pool.extend([status('1'), status('2'), status('3')], 'scope',
            visible_ids='3')
check('a single visible id is one id, not its characters',
      ids(pool.ordered_statuses()) == ['2', '3'])

# --- a seeded run of mixed operations keeps every invariant ----------------

random.seed(11)
pool = cand.CandidatePool(cap=6)
order = []
problems = []
for step in range(200):
    before_ids = ids(pool.ordered_statuses())
    before = set(before_ids)
    visible = {status_id for status_id in before_ids
               if random.random() < 0.35}
    origin = random.choice(('scope', 'hashtag', 'focus'))
    action = random.choice(('upsert', 'extend', 'extend', 'discard'))
    if action == 'upsert':
        status_id = random.choice(('1', '2', '3', '4', '5', '6', '7',
                                   'a', 'b'))
        evicted = pool.upsert(status(status_id, step=step), origin,
                              visible_ids=visible)
        added = 0 if status_id in before else 1
        if added:
            order.append(status_id)
    elif action == 'extend':
        batch = [status(random.choice(('1', '2', '3', '4', '5', '6', '7',
                                      'a', 'b')), step=step)
                 for _ in range(random.randint(1, 4))]
        evicted = pool.extend(batch, origin, visible_ids=visible)
        added = 0
        for item in batch:
            if item['id'] not in before and item['id'] not in order:
                order.append(item['id'])
                added += 1
    else:
        status_id = random.choice(('1', '2', '3', '4', '5', '6', '7',
                                   'a', 'b'))
        removed = pool.discard(status_id)
        evicted = []
        added = 0
        if removed != (status_id in before):
            problems.append('step %d discarded the wrong answer' % step)
    order = [status_id for status_id in order if status_id in pool]
    if len(pool) > pool.cap:
        problems.append('step %d is past the cap' % step)
    if len(evicted) != max(0, len(before) + added - pool.cap):
        problems.append('step %d evicted %d, expected %d'
                        % (step, len(evicted),
                           max(0, len(before) + added - pool.cap)))
    if len(set(evicted)) != len(evicted) \
            or any(status_id in pool for status_id in evicted):
        problems.append('step %d evicted something twice or kept it' % step)
    if ids(pool.ordered_statuses()) != order:
        problems.append('step %d lost the insertion order' % step)
    snapshot = pool.snapshot()
    if json.loads(json.dumps(snapshot)) != snapshot:
        problems.append('step %d snapshot is not JSON-stable' % step)
    if any(entry['origins'] != sorted(set(entry['origins']))
           for entry in snapshot):
        problems.append('step %d has unsorted origins' % step)
    hidden = ids(pool.hidden_statuses(visible))
    if set(hidden) | {status_id for status_id in visible
                      if status_id in pool} != set(order) \
            or set(hidden) & visible:
        problems.append('step %d splits visible and hidden wrongly' % step)
    if [entry['status']['id']
            for entry in pool.hidden_snapshot(visible)] != hidden:
        problems.append('step %d hidden_snapshot disagrees' % step)
    current = ids(pool.ordered_statuses())
    if current and cand.newest_scope_id(pool.ordered_statuses()) \
            != max(current, key=timeline_id_key):
        problems.append('step %d has the wrong high-water mark' % step)
    if step % 20 == 0:
        clone = cand.CandidatePool(cap=6)
        clone.restore(snapshot)
        if clone.snapshot() != snapshot:
            problems.append('step %d does not round-trip a restore' % step)
check('200 seeded operations keep the cap, the eviction count, the '
      'insertion order, the visible split and a JSON round trip (%s)'
      % ('; '.join(problems[:4]) or 'clean'), not problems)

# --- the refresh shape this pool exists for (AC-01, AC-02, AC-03, D5) ------

pool = cand.CandidatePool()
pool.extend([status('3', favourites_count=3),
             status('2', favourites_count=2),
             status('1', favourites_count=1)], 'scope')
visible = ids(pool.ordered_statuses())
delta = [status('9'), status('8'), status('1', favourites_count=20)]
evicted = pool.extend(delta, 'scope', visible_ids=visible)
check('a refresh keeps the old candidates and adds the delta',
      evicted == [] and set(ids(pool.ordered_statuses()))
      == {'1', '2', '3', '8', '9'})
check('the updated duplicate keeps its place and takes the new payload',
      ids(pool.ordered_statuses()) == ['3', '2', '1', '9', '8']
      and pool.ordered_statuses()[2]['favourites_count'] == 20)
check('the high-water mark is the newest wrapper id of the delta',
      cand.newest_scope_id(delta) == '9')
check('the old posts are the visible set, the delta is hidden',
      ids(pool.hidden_statuses(visible)) == ['9', '8'])
evicted = pool.extend(None, 'scope', visible_ids=visible)
check('a missing bucket is an empty batch, not an error',
      evicted == [] and len(pool) == 5)
evicted = pool.extend([], 'scope', visible_ids=visible)
check('an empty delta recomposes nothing, changes nothing and evicts '
      'nothing (D5)', evicted == [] and len(pool) == 5
      and ids(pool.ordered_statuses()) == ['3', '2', '1', '9', '8'])

sys.exit(1 if failures else 0)
