#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef network reach: the bounded breadth-first follow graph.

Display-free. A fake following fetch serves a small graph, and the test
checks the degree each account gets (its first one wins), that
``max_degrees`` is the filter's bound, that the page budget bounds the
walk, that the graph is persisted, and that a failed account page only
truncates it.
"""

import math
import os
import random
import sys
import tempfile
import threading
import time
from concurrent.futures import Future

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))
sys.path.insert(0, os.path.join(os.path.dirname(srcdir), 'bench'))

from src.testkit.feedchefkit import check, failures
from feedchefaudit import replay as replaymod
from feedchefaudit.records import expand, load
from src.feedchef import auditreport, cookreport
from src.feedchef import decisionlog as logmod
from src.feedchef import network_reach as reachmod
from src.feedchef.engine import FeedEngine
from src.feedchef.network_reach import (
    NetworkReachCalculator, apply_network_reach, preload_following,
)
from src.feedchef.recipe import (
    FeedRecipe, Modifier, NetworkReachConfig, default_recipe,
)
from src.feedchefsource import FeedChefSource

TMP = tempfile.TemporaryDirectory()
reachmod.set_root(os.path.join(TMP.name, 'reach'))
# The cooks below write audit logs: into the temp folder, never the
# reader's state.
logmod.set_root(os.path.join(TMP.name, 'logs'))


def post_by(sid, author):
    return {'id': sid, 'created_at': '2026-12-06T12:00:00Z',
            'content': 'hello',
            'account': {'id': author, 'url': 'https://host/@%s' % author},
            'favourites_count': 1, 'reblogs_count': 0, 'replies_count': 0}


graph = {'a': ['c', 'd'], 'b': ['d', 'e'], 'c': ['f'],
         'd': [], 'e': [], 'f': []}


def following_page(max_id):
    return [{'id': 'a'}, {'id': 'b'}], None


def account_following(account_id, max_id):
    return [{'id': sid} for sid in graph.get(account_id, ())], None


deep = NetworkReachCalculator('acct#deep', 'me')
preload_following(deep, following_page,
                  fetch_account_following=account_following,
                  max_degrees=2, pages_per_account=1, page_budget=10)
snap = deep.cache_snapshot()
check('the graph keeps each account at its first degree',
      snap.degrees['me'] == 0 and snap.degrees['a'] == 1
      and snap.degrees['c'] == 2 and snap.degrees['d'] == 2
      and snap.degrees['e'] == 2 and 'f' not in snap.degrees)

recipe = FeedRecipe()
recipe.pantry.network_reach = NetworkReachConfig(
    enabled=True, max_degrees=2, include_self=True)
posts = [post_by('own', 'me'), post_by('d1', 'b'), post_by('d2', 'c'),
         post_by('d3', 'f')]
kept, _stats = apply_network_reach(posts, recipe, deep)
check('max_degrees 2 keeps self, a follow and degree 2, not degree 3',
      {item['id'] for item in kept} == {'own', 'd1', 'd2'})
recipe.pantry.network_reach.max_degrees = 1
kept, _stats = apply_network_reach(posts, recipe, deep)
check('max_degrees 1 keeps only self and follows',
      {item['id'] for item in kept} == {'own', 'd1'})

deeper = NetworkReachCalculator('acct#deeper', 'me')
preload_following(deeper, following_page,
                  fetch_account_following=account_following,
                  max_degrees=3, pages_per_account=1, page_budget=10)
check('degree 3 is reached when the recipe asks for it',
      deeper.cache_snapshot().degrees['f'] == 3)

class InOrder:
    """An rng that keeps the frontier as given (id order), so a test of the
    budget or of a cancel knows which account is read first."""

    @staticmethod
    def shuffle(_items):
        return None


tight = NetworkReachCalculator('acct#tight', 'me')
preload_following(tight, following_page,
                  fetch_account_following=account_following,
                  max_degrees=3, pages_per_account=1, page_budget=1,
                  rng=InOrder())
tight_snap = tight.cache_snapshot()
check('the page budget bounds the walk and the graph says so',
      tight_snap.degrees['c'] == 2 and 'e' not in tight_snap.degrees
      and tight_snap.truncated)

loads = []
_original_load = reachmod.NetworkReachCalculator._load_disk


def _counted_load(self):
    loads.append(self.account_key)
    return _original_load(self)


reachmod.NetworkReachCalculator._load_disk = _counted_load
try:
    again = NetworkReachCalculator('acct#deep', 'me')
    check('a calculator reads no cached graph before it is needed (a page '
          'opens without disk I/O)', not loads)
    again_snap = again.cache_snapshot()
finally:
    reachmod.NetworkReachCalculator._load_disk = _original_load
check('the graph is persisted and used at once, stale',
      loads == ['acct#deep']
      and again_snap.degrees == snap.degrees and again_snap.stale)


def flaky(account_id, max_id):
    if account_id == 'a':
        raise RuntimeError('private account')
    return account_following(account_id, max_id)


partial_graph = NetworkReachCalculator('acct#partial', 'me')
preload_following(partial_graph, following_page,
                  fetch_account_following=flaky,
                  max_degrees=2, page_budget=10)
partial_snap = partial_graph.cache_snapshot()
check('a failed account page is a truncated graph, not a failed load',
      partial_snap.following_ids == {'a', 'b'}
      and 'c' not in partial_snap.degrees
      and partial_snap.degrees['e'] == 2 and partial_snap.truncated)

# A cancelled walk (shutdown, account removed) writes nothing: the graph a
# previous session persisted stays, and no further page is asked for.
cancelled = threading.Event()
asked = []


def cancelling(account_id, max_id):
    asked.append(account_id)
    cancelled.set()
    return [{'id': 'c'}], None


persisted = NetworkReachCalculator('acct#cancel', 'me')
persisted.set_following({'a'}, degrees={'me': 0, 'a': 1, 'x': 2})
preload_following(persisted, following_page,
                  fetch_account_following=cancelling,
                  max_degrees=2, page_budget=10, cancel=cancelled,
                  rng=InOrder())
after_cancel = NetworkReachCalculator('acct#cancel', 'me').cache_snapshot()
check('a cancelled walk stops after its page and keeps the persisted graph',
      asked == ['a'] and after_cancel.degrees.get('x') == 2
      and 'c' not in after_cancel.degrees)

# One page judges one follow-graph snapshot: reach, Connections and the
# final guard never disagree because the background walk moved. Every read
# after the first three (the wait's two and ready's one) answers a list that
# would let 'b' in; if any stage read again, 'b' would be cooked.
reads = []


def moving_snapshot():
    reads.append(1)
    allowed = {'a'} if len(reads) <= 3 else {'a', 'b'}
    return reachmod.ReachCache(
        status='ready', following_ids=allowed,
        degrees={'me': 0, 'a': 1} | ({'b': 1} if 'b' in allowed else {}))


engine = FeedEngine(
    account_key='acct#one', self_account_id='me',
    fetch_scope=lambda max_id, count: [post_by('1', 'a'), post_by('2', 'b')],
    fetch_following_page=lambda max_id: ([{'id': 'a'}], None))
engine.reach.set_following({'a'}, degrees={'me': 0, 'a': 1})
engine.reach.cache_snapshot = moving_snapshot
one_page = default_recipe()
one_page.kitchen.modifiers = [Modifier(type='connection', bonus_score=10)]
one_page.pantry.network_reach = NetworkReachConfig(
    enabled=True, max_degrees=1, include_self=True)
result = engine.process_feed_sync(one_page, count=10)
engine.shutdown()
check('one page judges one follow-graph snapshot (%d reads): b, let in only '
      'by a later one, is not cooked'
      % len(reads), [str(s['id']) for s in result.items] == ['1'])

# The first preload asks the recipe's depth: a degree-2 recipe gets its
# graph on the first cook, not the next one.
first_engine = FeedEngine(
    account_key='acct#first', self_account_id='me',
    fetch_scope=lambda max_id, count: [],
    fetch_following_page=lambda max_id: ([{'id': 'a'}, {'id': 'b'}], None),
    fetch_account_following=account_following)
first_recipe = FeedRecipe()
first_recipe.pantry.network_reach = NetworkReachConfig(
    enabled=True, max_degrees=2, include_self=True)
FeedChefSource(first_engine, first_recipe).ensure_preload()
first_engine._preload_future.result(10)
first_snap = first_engine.reach.cache_snapshot()
check('the first preload asks the recipe\'s depth: degree 2 is there',
      first_snap.degrees.get('c') == 2 and first_snap.degrees.get('e') == 2)
first_engine.shutdown()


class DepthEngine:
    """An engine that records the depth the source asks it to preload."""

    def __init__(self):
        self.asked = []

    def init_preload(self, max_degrees=1):
        self.asked.append(max_degrees)


depth_asked = DepthEngine()
FeedChefSource(depth_asked, first_recipe).ensure_preload()
check('the source asks the engine for the recipe\'s depth',
      depth_asked.asked == [2])

# Item 8: a follow-reading modifier preloads (Preview asks this), and a cook
# that runs before the list lands records the fallback instead of doing
# nothing silently.
plain = FeedRecipe()
connections = FeedRecipe()
connections.kitchen.modifiers = [Modifier(type='connection', bonus_score=10)]
check('a recipe reads the follow graph for reach or for Connections',
      reachmod.reads_follow_graph(first_recipe)
      and reachmod.reads_follow_graph(connections)
      and not reachmod.reads_follow_graph(plain))

fallback_engine = FeedEngine(
    account_key='acct#fallback', self_account_id='me',
    fetch_scope=lambda max_id, count: [post_by('1', 'a')])
first = fallback_engine.process_feed_sync(connections, count=10)
check('Connections without the follow list records the fallback and adds '
      'nothing', first.logger.record.get('connection_fallback') is True
      and abs(first.score_map['1'] - (math.log(2) + 0.5)) < 1e-9)
fallback_engine.reach.set_following({'a'})
second = fallback_engine.process_feed_sync(connections, count=10)
check('with the follow list the bonus applies and no fallback is recorded',
      not second.logger.record.get('connection_fallback')
      and abs(second.score_map['1'] - (math.log(2.4) + 0.5)) < 1e-9)
fallback_engine.shutdown()

# The depth a recipe walks: the reach filter's, or one for Connections.
connections_only = FeedRecipe()
connections_only.kitchen.modifiers = [
    Modifier(type='connection', bonus_score=10)]
connections_only.pantry.network_reach = NetworkReachConfig(
    enabled=False, max_degrees=5)
check('Connections alone walks only the first degree',
      reachmod.graph_depth(connections_only) == 1)
depth_recipe = FeedRecipe()
depth_recipe.pantry.network_reach = NetworkReachConfig(
    enabled=True, max_degrees=3)
check('the reach filter walks the recipe\'s depth',
      reachmod.graph_depth(depth_recipe) == 3)

# A first-degree walk keeps a deeper saved graph; a deeper walk replaces it,
# so someone who left the extended network is not kept for ever.
NetworkReachCalculator('acct#keep', 'me').set_following(
    {'a'}, degrees={'me': 0, 'a': 1, 'gone': 2})
preload_following(NetworkReachCalculator('acct#keep', 'me'), following_page,
                  max_degrees=1)
check('a first-degree walk keeps the deeper saved graph',
      NetworkReachCalculator('acct#keep', 'me')
      .cache_snapshot().degrees.get('gone') == 2)
preload_following(NetworkReachCalculator('acct#keep', 'me'), following_page,
                  fetch_account_following=account_following,
                  max_degrees=2, page_budget=10)
check('a deeper walk replaces it: an account it did not reach is gone',
      'gone' not in NetworkReachCalculator('acct#keep', 'me')
      .cache_snapshot().degrees)

# The page waits for the depth it asked for (bounded), not just the list.
depth_engine = FeedEngine(
    account_key='acct#depth', self_account_id='me',
    fetch_scope=lambda max_id, count: [post_by('1', 'a')],
    fetch_following_page=lambda max_id: ([{'id': 'a'}, {'id': 'b'}], None),
    fetch_account_following=account_following)
depth_engine.process_feed_sync(depth_recipe, count=10)
depth_snap = depth_engine.reach.cache_snapshot()
depth_engine.shutdown()
check('the page waits (bounded) for the deeper walk: degree 2 by its end',
      depth_snap.degrees.get('c') == 2 and depth_snap.degrees.get('e') == 2)

# Item 2: a recorded page with Connections replays identically. The record
# says each author's degree, so reach gets every allowed author back while
# Connections boosts the first degree only (b is degree 2: shown by reach,
# never boosted).
for case, (label, reach_on, authors) in enumerate((
        ('Connections only', False, ('a', 'b')),
        ('reach to degree 2', True, ('a', 'b')),
        ('degree 2 with no first-degree author', True, ('b',)))):
    logmod.set_root(os.path.join(TMP.name, 'logs-replay-%d' % case))
    engine = FeedEngine(
        account_key='acct#replay#%d' % case, self_account_id='me',
        fetch_scope=lambda max_id, count, names=tuple(authors): [
            post_by(str(index), author)
            for index, author in enumerate(names)])
    engine.reach.set_following({'a'}, degrees={'me': 0, 'a': 1, 'b': 2})
    replayed_recipe = FeedRecipe()
    replayed_recipe.kitchen.modifiers = [
        Modifier(type='connection', bonus_score=10)]
    if reach_on:
        replayed_recipe.pantry.network_reach = NetworkReachConfig(
            enabled=True, max_degrees=2, include_self=True)
    engine.process_feed_sync(replayed_recipe, count=10)
    engine.shutdown()
    loaded = [load(path) for path in expand([logmod.log_dir()])]
    degrees = {entry['facts']['author_id']:
               (entry.get('follow') or {}).get('degree')
               for entry in loaded[0].record['posts']
               if entry['facts'].get('author_id')}
    again = [replaymod.replay(item) for item in loaded]
    check('%s: the record keeps each author\'s degree (a=%s, b=%s) and '
          'replays identically'
          % (label, degrees.get('a'), degrees.get('b')),
          degrees.get('b') == 2
          and degrees.get('a') == (1 if 'a' in authors else None)
          and again and all(result.status == 'identical' for result in again))

# --- the saved graph keeps `truncated` when it keeps deeper entries ---------

sample_calc = NetworkReachCalculator('acct#sampled', 'me')
sample_calc.set_following({'a'}, truncated=True,
                          degrees={'me': 0, 'a': 1, 'x': 2}, depth=2)
NetworkReachCalculator('acct#sampled', 'me').set_following(
    {'a'}, truncated=False, keep_deeper=True)
sampled = NetworkReachCalculator('acct#sampled', 'me').cache_snapshot()
check('a complete first-degree walk keeps the deeper entries AND the '
      'sampled flag, so the graph does not look complete after a restart',
      sampled.degrees.get('x') == 2 and sampled.truncated is True
      and sampled.depth == 2)

NetworkReachCalculator('acct#whole', 'me').set_following(
    {'a'}, truncated=False, degrees={'me': 0, 'a': 1, 'x': 2}, depth=2)
NetworkReachCalculator('acct#whole', 'me').set_following(
    {'a'}, truncated=False, keep_deeper=True)
whole = NetworkReachCalculator('acct#whole', 'me').cache_snapshot()
check('a complete first-degree walk over a complete file stays complete',
      whole.degrees.get('x') == 2 and whole.truncated is False)

NetworkReachCalculator('acct#flat', 'me').set_following(
    {'a'}, truncated=True)
NetworkReachCalculator('acct#flat', 'me').set_following(
    {'a'}, truncated=False, keep_deeper=True)
check('with no deeper entry to keep, the new walk\'s own flag is written',
      NetworkReachCalculator('acct#flat', 'me')
      .cache_snapshot().truncated is False)

# --- the walk samples a different part of a big graph each time -------------

many = ['p%02d' % number for number in range(60)]


def many_following(_max_id):
    return [{'id': sid} for sid in many], None


def walk_with(seed, label):
    asked_here = []

    def record_following(account_id, _max_id):
        asked_here.append(account_id)
        return [], None

    preload_following(
        NetworkReachCalculator('acct#many-%s' % label, 'me'),
        many_following, fetch_account_following=record_following,
        max_degrees=2, page_budget=10, rng=random.Random(seed))
    return asked_here


first_walk = walk_with(1, 'a')
check('a walk over more accounts than its budget reads exactly the budget',
      len(first_walk) == 10)
check('the same seed reads the same accounts', walk_with(1, 'b') == first_walk)
check('another seed reads other accounts (not the first ten in id order)',
      set(walk_with(2, 'c')) != set(first_walk)
      and set(first_walk) != set(many[:10]))

# --- a page over a partial graph says so ------------------------------------


def cook_over(label, **graph):
    logmod.set_root(os.path.join(TMP.name, 'logs-partial-%s' % label))
    engine = FeedEngine(
        account_key='acct#partial#%s' % label, self_account_id='me',
        fetch_scope=lambda max_id, count: [post_by('1', 'a'),
                                           post_by('2', 'b')])
    engine.reach.set_following({'a'}, **graph)
    partial_recipe = FeedRecipe()
    partial_recipe.pantry.network_reach = NetworkReachConfig(
        enabled=True, max_degrees=2, include_self=True)
    engine.process_feed_sync(partial_recipe, count=10)
    engine.shutdown()
    return load(expand([logmod.log_dir()])[0]).record


def shown_rows(record, author='b'):
    entry = next(item for item in record['posts']
                 if item['facts'].get('author_id') == author)
    return [row.title for section in auditreport.explain_post(entry, record)
            for row in section.rows]


PARTIAL_TITLE = auditreport.partial_network_row(auditreport.ENGLISH).title
sampled_rec = cook_over('sampled', truncated=True, depth=2,
                        degrees={'me': 0, 'a': 1, 'b': 2})
shallow_rec = cook_over('shallow', depth=1,
                        degrees={'me': 0, 'a': 1, 'b': 2})
whole_rec = cook_over('whole', depth=2, degrees={'me': 0, 'a': 1, 'b': 2})
check('a page cooked over a sampled or a too-shallow graph records partial',
      sampled_rec['env']['follow'].get('partial') is True
      and shallow_rec['env']['follow'].get('partial') is True)
check('a page cooked over a complete graph records no partial',
      'partial' not in whole_rec['env']['follow'])
check('Why This Post? shows the partial-network row for a degree-2 post of '
      'a partial page, not for a degree-1 post of it, nor on a whole page',
      PARTIAL_TITLE in shown_rows(sampled_rec, 'b')
      and PARTIAL_TITLE in shown_rows(shallow_rec, 'b')
      and PARTIAL_TITLE not in shown_rows(sampled_rec, 'a')
      and PARTIAL_TITLE not in shown_rows(shallow_rec, 'a')
      and PARTIAL_TITLE not in shown_rows(whole_rec, 'b')
      and PARTIAL_TITLE not in shown_rows(whole_rec, 'a'))
check('the Kitchen Report shows it for a partial cook and not for a whole one',
      any(row.title == 'Network Only Partly Loaded'
          for section in cookreport.cook_report([sampled_rec]).sections
          for row in section.rows)
      and not any(row.title == 'Network Only Partly Loaded'
                  for section in cookreport.cook_report([whole_rec]).sections
                  for row in section.rows))

# --- the depth recorded is the depth walked ---------------------------------

no_fetcher = NetworkReachCalculator('acct#nofetcher', 'me')
preload_following(no_fetcher, following_page, max_degrees=2)
nobody_new = NetworkReachCalculator('acct#nobodynew', 'me')
preload_following(nobody_new, following_page,
                  fetch_account_following=lambda account, max_id: ([], None),
                  max_degrees=2, page_budget=10)
check('with no way to fetch accounts the BFS never ran: depth 1, so a '
      'degree-2 recipe sees a partial graph',
      no_fetcher.cache_snapshot().depth == 1)
loner = NetworkReachCalculator('acct#loner', 'me')
preload_following(loner, lambda max_id: ([], None), max_degrees=2)
check('a viewer who follows nobody has a whole graph even with no fetcher',
      loner.cache_snapshot().depth == 2)
check('a full walk where nobody is new at degree 2 keeps depth 2',
      nobody_new.cache_snapshot().depth == 2
      and not nobody_new.cache_snapshot().truncated)


# --- a depth change does not walk twice -------------------------------------

class CountingWalk:
    """Counting fetchers; the first following page waits on *gate*."""

    def __init__(self, gate=None):
        self.gate = gate
        self.entered = threading.Event()
        self.following_calls = 0
        self.account_calls = []
        self._count = threading.Lock()

    def following(self, max_id):
        with self._count:
            self.following_calls += 1
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(10)
        return [{'id': 'a'}, {'id': 'b'}], None

    def account(self, account_id, max_id):
        with self._count:
            self.account_calls.append(account_id)
        return account_following(account_id, max_id)

    def engine(self, label):
        return FeedEngine(
            account_key='acct#change-%s' % label, self_account_id='me',
            fetch_scope=lambda max_id, count: [],
            fetch_following_page=self.following,
            fetch_account_following=self.account)


gate = threading.Event()
walk = CountingWalk(gate)
running_engine = walk.engine('running')
running_engine.init_preload(1)
walk.entered.wait(10)
first_future = running_engine._preload_future
running_engine.init_preload(2)
gate.set()
running_engine._preload_future.result(10)
running_snap = running_engine.reach.cache_snapshot()
check('a deeper request behind a running walk fetches the viewer\'s '
      'following once (%d) and runs the BFS once (%d accounts)'
      % (walk.following_calls, len(walk.account_calls)),
      walk.following_calls == 1 and sorted(walk.account_calls) == ['a', 'b']
      and first_future.done() and not first_future.cancelled()
      and running_snap.degrees.get('c') == 2 and running_snap.depth == 2)
running_engine.shutdown()

gate = threading.Event()
walk = CountingWalk()
queued_engine = walk.engine('queued')
blocker = queued_engine._reach_executor.submit(gate.wait, 10)
queued_engine.init_preload(1)
shallow_future = queued_engine._preload_future
queued_engine.init_preload(2)
gate.set()
queued_engine._preload_future.result(10)
queued_snap = queued_engine.reach.cache_snapshot()
check('a deeper request before the shallow walk started replaces it: one '
      'walk (%d following fetch), at the deeper depth'
      % walk.following_calls,
      shallow_future.cancelled() and walk.following_calls == 1
      and sorted(walk.account_calls) == ['a', 'b']
      and queued_snap.depth == 2 and queued_snap.degrees.get('c') == 2)
queued_engine.shutdown()

# A cook that asked for the shallow list while the change happened gets a
# usable list: no CancelledError, no hang.
gate = threading.Event()
walk = CountingWalk()
waiting_engine = walk.engine('waiting')
waiting_engine._reach_executor.submit(gate.wait, 10)
outcome = {}


def cook_waits():
    try:
        outcome['cache'] = waiting_engine.await_follow_list(
            threading.Event(), max_degrees=1)
    except BaseException as error:  # the test reports what it got
        outcome['error'] = error


waiter = threading.Thread(target=cook_waits)
waiter.start()
while waiting_engine._preload_future is None:
    waiter.join(0.01)
waiting_engine.init_preload(2)
gate.set()
waiter.join(10)
check('a cook waiting while its walk is replaced still gets the list '
      '(no CancelledError, no hang)',
      not waiter.is_alive() and 'error' not in outcome
      and outcome['cache'].following_ids == {'a', 'b'}
      and walk.following_calls == 1)
waiting_engine.shutdown()

# After shutdown() a queued walk is cancelled with the executor and nothing
# replaces it: the wait must return at once, not run out its budget.
gate = threading.Event()
shut_engine = CountingWalk().engine('shutdown')
shut_engine._reach_executor.submit(gate.wait, 10)
shut_engine.init_preload(1)
shut_engine.init_preload(2)
shut_engine.shutdown()
began = time.monotonic()
shut_engine._await_preload(threading.Event(), 1.0)
shut_took = time.monotonic() - began
gate.set()
check('after shutdown the wait for a cancelled queued walk returns at once '
      '(%.0f ms)' % (shut_took * 1000), shut_took < 0.2)

orphan_engine = CountingWalk().engine('orphan')
orphan = Future()
orphan.cancel()
orphan_engine._preload_future = orphan
began = time.monotonic()
orphan_engine._await_preload(threading.Event(), 1.0)
orphan_took = time.monotonic() - began
check('a cancelled walk that nothing replaced ends the wait at once '
      '(%.0f ms)' % (orphan_took * 1000), orphan_took < 0.2)
orphan_engine.shutdown()


# Two callers asking the same depth: the one past the unlocked check queues
# nothing when the other has already queued a walk by the time it has the
# lock.
class ProbeLock:
    def __init__(self):
        self.real = threading.Lock()
        self.arrived = threading.Event()

    def __enter__(self):
        self.arrived.set()
        self.real.acquire()

    def __exit__(self, *_exc):
        self.real.release()


race_engine = CountingWalk().engine('race')
probe = ProbeLock()
race_engine._preload_lock = probe
submitted = []
real_submit = race_engine._reach_executor.submit
race_engine._reach_executor.submit = (
    lambda *args: submitted.append(args) or real_submit(*args))
probe.real.acquire()
second = threading.Thread(target=race_engine.init_preload, args=(1,))
second.start()
probe.arrived.wait(10)
other = Future()
race_engine._preload_future = other
race_engine._preload_degrees = 1
probe.real.release()
second.join(10)
check('a caller that lost the race for the lock does not queue a second '
      'walk of the same depth',
      not second.is_alive() and not submitted
      and race_engine._preload_future is other)
race_engine.shutdown()


# A deeper walk reuses the viewer's list only from a degree-1 walk: the
# truncation of an earlier BFS is not carried into a walk that is whole.
class FlakyFirstAccount(CountingWalk):
    def account(self, account_id, max_id):
        with self._count:
            first = not self.account_calls
        if first:
            self.account_calls.append(account_id)
            raise RuntimeError('private account')
        return super().account(account_id, max_id)


gate = threading.Event()
flaky = FlakyFirstAccount(gate)
chain_engine = flaky.engine('chain')
chain_engine.init_preload(2)
flaky.entered.wait(10)
chain_engine.init_preload(3)
gate.set()
chain_engine._preload_future.result(10)
chain_snap = chain_engine.reach.cache_snapshot()
check('a depth-3 walk queued behind a truncated depth-2 walk fetches the '
      'list again and its truncated flag is its own (%d fetches)'
      % flaky.following_calls,
      flaky.following_calls == 2 and chain_snap.truncated is False
      and chain_snap.depth == 3)
chain_engine.shutdown()

sys.exit(1 if failures else 0)
