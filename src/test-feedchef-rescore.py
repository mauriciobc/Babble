#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The rescoring of a refresh in place: ``kitchen.rescore`` (one pass over
the posts, no cuts, on the clock, the page's context and the focus), and the
engine's step over a peek's head: fresh counts in chunks of 20 (one chunk
may fail, the request is cancelled with the run), the gap page one may
leave before the list, trends that fail, and a peek that is told to stop.
No display needed."""

import os
import sys
import threading

# Never the user's real dconf, data or state.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(srcdir)),
                                'bench'))
sys.path.insert(0, srcdir)

from src.testkit.feedchefkit import check, failures  # noqa: E402

from datetime import timedelta  # noqa: E402

from feedchefaudit import fuzz  # noqa: E402
from src.feedchef import kitchen as kitchenmod  # noqa: E402
from src.feedchef import rescoring  # noqa: E402
from src.feedchef.engine import FeedEngine  # noqa: E402
from src.feedchef.recipe import Modifier, default_recipe  # noqa: E402
from src.timelinedata import COUNT_FIELDS  # noqa: E402

# --- rescore: one pass over the posts, no cuts ----------------------------

from datetime import datetime, timezone  # noqa: E402

_NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _rpost(sid, fav, minutes, tags=(), author=None, text='plain note'):
    return {'id': sid, 'created_at': (_NOW - timedelta(
        minutes=minutes)).isoformat(), 'content': '<p>%s</p>' % text,
        'spoiler_text': '', 'sensitive': False, 'language': 'en',
        'favourites_count': fav, 'reblogs_count': 0, 'replies_count': 0,
        'account': {'id': author or sid}, 'tags': [
            {'name': t} for t in tags], 'media_attachments': []}


_rr = default_recipe('Rescore')
_rr.kitchen.modifiers = [
    Modifier(type='freshness', decay_minutes=120),
    Modifier(type='heat', percentile_threshold=50),
    Modifier(type='diversity', max_per_cluster=1,
             diversity_dimensions=['author'])]
_rposts = [_rpost('a', 10, 10, author='x'), _rpost('b', 10, 20, author='x'),
           _rpost('c', 2, 5), _rpost('d', 1, 5)]
_scores, _rel, _fire = kitchenmod.rescore(_rposts, _rr, now=_NOW)
check('rescore: no cut (heat, cap): every post has a score',
      {p['id'] for p in _rposts} <= set(_scores) and _rel is None)
_ordered, _kept_scores, _meta = kitchenmod.score_statuses(
    _rposts, _rr, now=_NOW)
check('rescore: scores equal a cook\'s over the same posts',
      all(_scores[sid] == _kept_scores[sid] for sid in _kept_scores)
      and len(_ordered) < len(_rposts))
_two = [_rpost('p', 14, 60), _rpost('q', 6, 0)]
_early, _, _ = kitchenmod.rescore(_two, _rr, now=_NOW)
_later, _, _ = kitchenmod.rescore(
    _two, _rr, now=_NOW + timedelta(minutes=40))
check('rescore: two posts swap order as the clock advances',
      _early['p'] > _early['q'] and _later['p'] < _later['q'])
_tagged = [_rpost('t1', 1, 5, tags=['wow'], author='u1'),
           _rpost('t2', 1, 5, tags=['wow'], author='u2')]
_heat_rec = default_recipe('Heat')
_heat_rec.kitchen.modifiers = [Modifier(type='trending',
                                        growth_threshold=0.3)]
_alone, _, _ = kitchenmod.rescore(_tagged[:1], _heat_rec, now=_NOW)
_union, _, _ = kitchenmod.rescore(_tagged, _heat_rec, now=_NOW)
check('rescore: tag heat is computed over the union of the posts',
      _union['t1'] > _alone['t1'])
_stale = [_rpost('s%d' % n, 3, 600) for n in range(3)]
_fall = default_recipe('Fall')
_fall.kitchen.modifiers = [Modifier(type='freshness', decay_minutes=60)]
_fs, _, _ = kitchenmod.rescore(_stale, _fall, now=_NOW)
check('rescore: a page freshness zeroed uses the floor of 0.2',
      all(v > 0 for v in _fs.values()))
_foc = default_recipe('Focus')
_foc.kitchen.modifiers = []
_fposts = [_rpost('f1', 1, 5, text='weather forecast'),
           _rpost('f2', 1, 5, text='cats')]
_, _foc_none, _ = kitchenmod.rescore(_fposts, _foc, now=_NOW)
check('rescore: no focus gives no relevance', _foc_none is None)
_foc.kitchen.active_focus_keywords = ['weather']
_foc.kitchen.active_focus_weights = [1.0]
_, _foc_rel, _ = kitchenmod.rescore(_fposts, _foc, now=_NOW)
check('rescore: a focus gives each post its relevance',
      _foc_rel is not None and _foc_rel['f1'] > _foc_rel['f2'])
_foc.kitchen.active_focus_keywords = None
_, _foc_gone, _ = kitchenmod.rescore(_fposts, _foc, now=_NOW)
check('rescore: a focus that faded away gives relevance None',
      _foc_gone is None)
_hot = [_rpost('h%d' % n, n * 5, 10) for n in range(1, 12)]
_, _, _fids = kitchenmod.rescore(_hot, default_recipe('Hot'), now=_NOW)
check('rescore: the fire ids are judged over the whole set',
      _fids and set(_fids) <= {p['id'] for p in _hot})


# --- the engine rescores the head of a peek ------------------------------


def post(sid, author, fav=1, minutes=30):
    return {'id': sid, 'created_at': (
        fuzz.NOW - timedelta(minutes=minutes)).isoformat(),
        'content': '<p>a plain note about the weather today</p>',
        'spoiler_text': '', 'sensitive': False, 'language': 'en',
        'favourites_count': fav, 'reblogs_count': 0, 'replies_count': 0,
        'account': {'id': author}, 'tags': [], 'media_attachments': []}


world = {'scope': [post('p1', 'a1', 4), post('p2', 'a2', 3),
                   post('p3', 'a3', 2)]}
cap_recipe = fuzz.default_recipe('caps')
cap_recipe.kitchen.modifiers = [Modifier(
    type='diversity', max_per_cluster=1, diversity_dimensions=['author'])]
engine = FeedEngine(
    account_key='h#1', self_account_id='me',
    fetch_scope=lambda max_id, count: list(world['scope']))
engine.audit = False
engine.persist_log = False
engine.clock = lambda: fuzz.NOW
first = engine.process_feed_sync(
    cap_recipe, count=40, cook_id='cx', page_index=0)
shown = {item['id'] for item in first.items}
world['scope'] = [post('p4', 'a1', 9), post('p1', 'a1', 4),
                  post('p2', 'a2', 3), post('p5', 'a4', 2)]
# --- the engine rescores the head of a peek in one pass ------------------


asked = []


def fetch_statuses(ids, stop=None, timeout=10):
    asked.append(list(ids))
    if len(asked) == 2 and len(ids) < 20:
        raise RuntimeError('chunk 2 failed')
    return [dict(post('x', 'z'), id=sid, favourites_count=500,
                 favourited=True) for sid in ids if sid != 'gone']


def peek_with(head, fetch_counts, fetcher=fetch_statuses, scope=None,
              exclude=None, recipe=None, trends=None):
    twin = FeedEngine(
        account_key='h#1', self_account_id='me',
        fetch_scope=lambda max_id, count: list(
            world['scope'] if scope is None else scope),
        fetch_statuses=fetcher, fetch_trends=trends)
    twin.audit = False
    twin.persist_log = False
    twin.clock = lambda: fuzz.NOW
    box = {}
    flag = threading.Event()
    twin.process_feed(
        recipe or cap_recipe, count=40, author_counts=first.author_counts,
        on_done=lambda r: (box.update(result=r), flag.set()),
        on_error=lambda e: (box.update(error=e), flag.set()),
        peek=True, exclude=frozenset(shown if exclude is None else exclude),
        head=head,
        fetch_counts=fetch_counts)
    flag.wait(10)
    return box


head_posts = [dict(p) for p in first.items]
got = peek_with(head_posts, True)['result']
check('engine: a peek with a head carries one rescoring pass',
      got.rescored is not None and set(got.rescored.scores) >= {
          'p1', 'p2', 'p3', 'p5'})
check('engine: the head\'s counts were fetched and carried',
      set(got.fresh_counts) == {'p1', 'p2', 'p3'}
      and got.fresh_counts['p1']['favourites_count'] == 500
      and asked == [['p1', 'p2', 'p3']])
check('engine: the rescoring used the fresh counts (p1 now outranks p5)',
      got.rescored.scores['p1'] > got.rescored.scores['p5'])
check('engine: the head the caller passed was never changed',
      head_posts[0]['favourites_count'] == first.items[0][
          'favourites_count'])
check('engine: the overlap is what the scope shared with the screen',
      got.overlap == 2)
plain = peek_with(head_posts, False)['result']
check('engine: no counts fetch when not asked, still rescored',
      plain.fresh_counts == {} and plain.rescored is not None
      and len(asked) == 1)
failed = peek_with(head_posts, True)['result']
check('engine: a counts chunk that fails leaves the old counts',
      failed.fresh_counts == {} and failed.rescored is not None)
check('engine: no head, no rescoring',
      peek_with(None, True)['result'].rescored is None)
many = [dict(post('m%d' % n, 'u%d' % n)) for n in range(45)]
asked.clear()
callers = []


def record(ids, _stop, _left):
    asked.append(list(ids))
    callers.append(threading.current_thread())
    return []


rescoring.fetch_counts(record, [p['id'] for p in many], threading.Event())
check('fetch counts: ids go in chunks of 20, one after the other',
      [len(a) for a in asked] == [20, 20, 5])
check('fetch counts: on the calling thread, no pool of its own',
      set(callers) == {threading.current_thread()})
boost = {'id': 'w1', 'reblog': post('b1', 'z', 1), 'account': {'id': 'q'}}
patched = rescoring.with_counts(
    [boost], {'b1': {'favourites_count': 77}})[0]
check('fetch counts: a boost patches the boosted post, on a copy',
      patched['reblog']['favourites_count'] == 77
      and boost['reblog']['favourites_count'] == 1)
# One chunk of a counts fetch fails, the others still count.
many2 = ['n%d' % n for n in range(45)]


def partly(ids, _stop, _left):
    if 'n20' in ids:
        raise RuntimeError('the second chunk failed')
    return [{'id': sid, 'favourites_count': 7} for sid in ids]


found = rescoring.fetch_counts(partly, many2, threading.Event())
check('fetch counts: a failed chunk is left out, the others still count',
      set(found) == set(many2[:20]) | set(many2[40:]) and all(
          v['favourites_count'] == 7 for v in found.values()))
asked.clear()
mid = threading.Event()
rescoring.fetch_counts(
    lambda ids, stop, left: (asked.append(list(ids)), mid.set())[0] or [],
    many2, mid)
check('fetch counts: a cancel between chunks stops the next one',
      len(asked) == 1)
asked.clear()
rescoring.fetch_counts(record, many2, threading.Event(), budget=0.0)
check('fetch counts: no chunk starts once the budget is spent',
      asked == [])
lefts = []
rescoring.fetch_counts(lambda ids, stop, left: lefts.append(left) or [],
                       many2[:3], threading.Event(), budget=7.0)
check('fetch counts: each request is given the time that is left',
      len(lefts) == 1 and 0 < lefts[0] <= 7.0)

# The gap: page one that leaves a hole before the list.
numeric = ['1000', '1001']
fetched = [dict(post(sid, 'a' + sid), id=sid) for sid in ('1010', '1011')]
check('gap: a page of posts all newer than the list is a gap',
      peek_with([], False, scope=fetched, exclude=numeric
                )['result'].gap is True)
check('gap: an empty page one is not',
      peek_with([], False, scope=[], exclude=numeric)['result'].gap
      is False)
older = [dict(post(sid, 'a' + sid), id=sid) for sid in ('0990', '0991')]
check('gap: a page the recipe cut, which reaches back past the list, is '
      'not', peek_with([], False, scope=older, exclude=numeric
                       )['result'].gap is False)
share = [dict(post(sid, 'a' + sid), id=sid) for sid in ('1011', '1001')]
check('gap: a page that has a post on screen is not',
      peek_with([], False, scope=share, exclude=numeric)['result'].gap
      is False)

# Trends: a recipe that reads them is not rescored without them.
trending = fuzz.default_recipe('trending')
trending.kitchen.modifiers = [Modifier(type='trending',
                                       growth_threshold=0.3)]


def broken_trends():
    raise RuntimeError('trends are down')


def good_trends():
    return kitchenmod.ServerTrendContext(
        trending_hashtags={'x': 1.0}, trending_status_ids=set())


check('trends: a failed trends fetch skips the rescoring (the merge uses '
      'the peek\'s own scores)',
      peek_with(head_posts, False, recipe=trending, trends=broken_trends
                )['result'].rescored is None)
check('trends: with them the head is rescored',
      peek_with(head_posts, False, recipe=trending, trends=good_trends
                )['result'].rescored is not None)

# A refresh stops the peek it supersedes: the worker is not left on it.
gate = threading.Event()
started = threading.Event()


def slow_scope(max_id, count):
    started.set()
    gate.wait(5)
    return list(world['scope'])


slow = FeedEngine(account_key='h#1', self_account_id='me',
                  fetch_scope=slow_scope)
slow.audit = False
slow.persist_log = False
done_calls = []
slow.process_feed(cap_recipe, count=40, peek=True,
                  on_done=lambda r: done_calls.append(r),
                  on_error=lambda e: done_calls.append(e),
                  exclude=frozenset(shown))
started.wait(5)
slow.cancel_peek()
free = threading.Event()
slow.run_background(free.set)
check('cancel_peek: the worker is free again at once, not after the '
      'fetch', free.wait(3) and not done_calls)
gate.set()
slow.shutdown()

check('counts: the fields a row takes are the fields the engine fetches',
      COUNT_FIELDS == rescoring.COUNT_KEYS)
stopped = threading.Event()
stopped.set()
check('fetch counts: a set cancel returns at once with nothing',
      rescoring.fetch_counts(lambda ids, _stop, _left: [], ['a'], stopped) == {})


print()
print('%d failure(s)' % len(failures) if failures else 'all passed')
sys.exit(1 if failures else 0)
