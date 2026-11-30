#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The candidate-pool and reconciliation invariants of a Feed Chef refresh.

No display: the real engine, source and candidate pool run over injected
fetches. A committed candidate cap stays fixed across 52 refreshes (and
snapshots resume); the audit record, the result and the snapshot agree on
the ranked input versus the committed pool; an older page, a merged Smart
New Posts row and a streamed insert enter the pool before anything can
evict them; and a stream edit/insert/delete that lands while a refresh is
out wins over the refresh snapshot in the pool and in a later refresh.
"""

import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

# Never the user's real dconf, data or state.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures, pump_until  # noqa: E402

from gi.repository import Gio, GLib  # noqa: E402

from src.feedchef import candidates as candmod  # noqa: E402
from src.feedchef import decisionlog, network_reach  # noqa: E402
from src.feedchef import pantry as pantrymod  # noqa: E402
from src.feedchef import stages  # noqa: E402
from src.feedchef.engine import FeedEngine  # noqa: E402
from src.feedchef.recipe import default_recipe  # noqa: E402
from src.feedchefsource import FeedChefSource  # noqa: E402
from src.feedchefpeek import PeekResult  # noqa: E402
from src import postcache  # noqa: E402

_TMP = tempfile.TemporaryDirectory()
decisionlog.set_root(os.path.join(_TMP.name, 'logs'))
network_reach.set_root(os.path.join(_TMP.name, 'reach'))
postcache.set_root(os.path.join(_TMP.name, 'posts'))

NOW = '2026-01-01T00:00:00.000Z'


def post(number, *, content='post', author=None, fav=0):
    number = int(number)
    return {'id': str(number), 'created_at': NOW,
            'content': '<p>%s %d</p>' % (content, number),
            'sensitive': False, 'favourites_count': fav,
            'reblogs_count': 0, 'replies_count': 0, 'favourited': False,
            'reblogged': False, 'bookmarked': False, 'visibility': 'public',
            'account': {'id': author or 'a%d' % number,
                        'acct': author or 'a%d' % number,
                        'url': 'https://ex.test/@a%d' % number},
            'tags': [], 'media_attachments': []}


def text_id(status):
    return str(status.get('id') or '')


def ids(statuses):
    return [text_id(status) for status in statuses]


def make_engine(*, newer=None, hashtag=None, scope=None, search=None,
                ui_idle=None):
    """A real engine whose fetches come from mutable lists the test owns."""
    state = {'newer': list(newer or ()), 'hashtag': dict(hashtag or {}),
             'scope': list(scope or ())}
    calls = {'newer': [], 'hashtag': [], 'scope': []}

    def fetch_scope(max_id, count):
        calls['scope'].append(max_id)
        return list(state['scope'])

    def fetch_newer_scope(min_id, count):
        calls['newer'].append((min_id, count))
        return list(state['newer'])

    def fetch_hashtag(tag, count):
        calls['hashtag'].append((tag, None, count))
        return list(state['hashtag'].get(tag) or ())

    def fetch_newer_hashtag(tag, min_id, count):
        calls['hashtag'].append((tag, min_id, count))
        return list(state['hashtag'].get(tag) or ())

    def search_statuses(query):
        return list(search(query)) if search is not None else []

    engine = FeedEngine(
        account_key='acct#state', self_account_id='me',
        fetch_scope=fetch_scope, fetch_hashtag=fetch_hashtag,
        fetch_newer_scope=fetch_newer_scope,
        fetch_newer_hashtag=fetch_newer_hashtag,
        search_statuses=search_statuses,
        ui_idle=ui_idle or (lambda callback: GLib.idle_add(callback)))
    engine.audit = False
    engine.persist_log = False
    return engine, state, calls


def source_of(engine, recipe):
    source = FeedChefSource(engine, recipe)
    source.window_listener = None
    return source


def recompose(source, visible_ids, seconds=10):
    """Run ``source.recompose`` and pump until its task answered."""
    done = []
    source.recompose(lambda *_args: done.append(True),
                     visible_ids=visible_ids)
    pump_until(lambda: done or source._active is None, seconds=seconds)
    return source


def refresh_sync(engine, recipe, pool, **kwargs):
    pantrymod._mlt_cache.clear()
    return engine.refresh_candidates_sync(recipe, candidates=pool, **kwargs)


def _worker_copy(source):
    """The copy ``SourceRefresh.recompose`` hands its worker."""
    pool = candmod.CandidatePool(
        cap=max(source.candidates.cap, len(source.candidates)))
    pool.restore(source.candidates.snapshot())
    return pool


# --- WP1: the committed cap is fixed over many refreshes --------------------

recipe = default_recipe('Cap')
# One author, so the default recipe's diversity keeps a handful of rows and
# the rest of the pool is genuinely hidden (as in the review's probe).
retained = [post(number, author='a1') for number in range(1, 1001)]
engine, state, _calls = make_engine()
source = source_of(engine, recipe)
source.candidates.extend(retained, 'scope')
visible = tuple(str(number) for number in range(971, 1001))
source.visible_ids = set(visible)
postcache.save('acct#p52', 'p52', 'fp',
               {'posts': [post(number) for number in range(1, 31)],
                'source': {'cursor': '1', 'has_more': True}},
               saved_at=time.time() - 100)
first_saved = postcache.load('acct#p52', 'p52', 'fp')['saved_at']
writes, evicted, sizes, caps = 0, [], [], []
next_new = 1001
for _round_no in range(1, 53):
    state['newer'] = [post(next_new + offset, author='a1')
                      for offset in range(5)]
    next_new += 5
    before = set(ids(source.candidates.ordered_statuses()))
    recompose(source, visible)
    pool = source.candidates
    after = set(ids(pool.ordered_statuses()))
    sizes.append(len(pool))
    caps.append(pool.cap)
    evicted.extend(sorted(before - after, key=int))
    # What the page's cache controller does: a snapshot while it fits.
    snapshot = source.snapshot_candidate_state(visible)
    if not snapshot['overflow']:
        writes += 1
        postcache.save('acct#p52', 'p52', 'fp',
                       {'posts': [post(number, author='a1')
                                  for number in range(971, 1001)],
                        'source': snapshot}, saved_at=time.time())

last_saved = postcache.load('acct#p52', 'p52', 'fp')['saved_at']
check('52 refreshes keep the candidate pool at or under the fixed cap '
      '(max %d, cap %s)' % (max(sizes), sorted(set(caps))),
      max(sizes) <= candmod.DEFAULT_CAP
      and set(caps) == {candmod.DEFAULT_CAP})
check('every refresh evicted only hidden candidates (visible kept: %s)'
      % all(str(number) in source.candidates for number in range(971, 1001)),
      all(str(number) in source.candidates
          for number in range(971, 1001)))
check('the evicted ids are never one of the visible rows (%d evicted)'
      % len(evicted), len(evicted) >= 52
      and all(value not in visible for value in evicted))
check('a snapshot is written after every refresh that fits the cache '
      '(%d of 52)' % writes, writes == 52)
check('the snapshots resume: saved_at advanced (%r -> %r)'
      % (first_saved, last_saved), last_saved > first_saved)
last = postcache.load('acct#p52', 'p52', 'fp') or {}
last_source = last.get('source') or {}
check('the last snapshot holds the fixed candidate count and no overflow',
      isinstance(last_source.get('candidate_count'), int)
      and last_source['candidate_count'] <= candmod.DEFAULT_CAP
      and last_source.get('overflow') is False)
engine.shutdown()


# --- WP1/WP5: the record, the result and the snapshot agree on the bound --


def _worker_copy_of(pool):
    copy_pool = candmod.CandidatePool(cap=max(pool.cap, len(pool)))
    copy_pool.restore(pool.snapshot())
    return copy_pool


recipe = default_recipe('Audit Bound')
engine, state, _calls = make_engine()
engine.audit = True
engine.persist_log = True
pool = candmod.CandidatePool(cap=2000)
pool.extend([post(number, author='a1') for number in range(1, 1006)],
            'scope')
pool.cap = candmod.DEFAULT_CAP
visible = {str(number) for number in range(971, 1001)}
result = refresh_sync(engine, recipe, _worker_copy_of(pool),
                      visible_ids=visible, newest_scope_id='1005',
                      cursor='1', has_more=True)
meta = result.result.kitchen_meta['recomposition']
record_meta = result.result.logger.record['recomposition']
snapshot = {'candidate_count': len(result.candidates),
            'overflow': len(result.candidates) > postcache.MAX_POSTS}
check('a ranked union past the disk cap trims back and both the audit '
      'record and the result say the committed pool is persistable '
      '(%r/%r -> %r)' % (meta['candidate_count'], meta['persistable'],
                         meta['committed_candidate_count']),
      meta['candidate_count'] == 1005 and meta['persistable'] is False
      and meta['committed_candidate_count'] == candmod.DEFAULT_CAP
      and meta['committed_overflow'] is False
      and meta['committed_persistable'] is True
      and result.candidate_count == candmod.DEFAULT_CAP
      and result.overflow is False and result.persistable is True)
check('the record carries the same committed facts the result and the '
      'snapshot do (%r/%r/%r)'
      % (record_meta['committed_candidate_count'],
         record_meta['committed_overflow'],
         record_meta['committed_persistable']),
      record_meta['committed_candidate_count'] == result.candidate_count
      and record_meta['committed_overflow'] is result.overflow
      and record_meta['committed_persistable'] is result.persistable
      and snapshot['candidate_count'] == result.candidate_count
      and snapshot['overflow'] is False)
check('the committed trim evicted only hidden candidates (%d)'
      % len(result.evictions),
      len(result.evictions) == 5
      and all(value not in visible for value in result.evictions))
engine.shutdown()


def _worker_copy_of(pool):
    copy_pool = candmod.CandidatePool(
        cap=max(pool.cap, len(pool)))
    copy_pool.restore(pool.snapshot())
    return copy_pool


# --- WP1: an older page enters the pool before it can be evicted -----------

recipe = default_recipe('Older')
engine, state, _calls = make_engine()
source = source_of(engine, recipe)
source.candidates.extend([post(number) for number in range(1000, 2000)],
                         'scope')
source.visible_ids = {str(number) for number in range(1970, 2000)}
older_page = [post(number) for number in range(960, 1000)]
before_ingest = set(ids(source.candidates.ordered_statuses()))
source._ingest_candidates(SimpleNamespace(
    items=list(older_page), scope_items=list(older_page),
    hashtag_posts=[], more_like_this=[]))
kept_older = sum(1 for status in older_page
                 if text_id(status) in source.candidates)
evicted = before_ingest - set(ids(source.candidates.ordered_statuses()))
check('an older page at the cap stays a candidate 40/40 (kept %d)'
      % kept_older, kept_older == len(older_page))
check('an older page at the cap leaves the pool at the fixed cap, the '
      'visible rows and the shown older rows intact (len %d, cap %d)'
      % (len(source.candidates), source.candidates.cap),
      len(source.candidates) == candmod.DEFAULT_CAP
      and source.candidates.cap == candmod.DEFAULT_CAP
      and all(str(number) in source.candidates for number in range(1970, 2000))
      and all(text_id(status) in source.candidates for status in older_page))
check('the older-page ingest evicted only hidden candidates (%d evicted)'
      % len(evicted), len(evicted) == len(older_page)
      and all(value not in source.visible_ids for value in evicted))
source.visible_ids |= {text_id(status) for status in older_page}
result = refresh_sync(engine, recipe, _worker_copy(source),
                      visible_ids=source.visible_ids, newest_scope_id='1999',
                      cursor='960', has_more=True)
shown = set(ids(result.result.items))
check('the older page survives the next refresh (missing %d)'
      % len([status for status in older_page
             if text_id(status) not in shown]),
      all(text_id(status) in shown for status in older_page))
engine.shutdown()


# --- WP1: a merged peek row enters the pool before it can be evicted -------

recipe = default_recipe('Peek')
engine, state, _calls = make_engine()
source = source_of(engine, recipe)
source.candidates.extend([post(number) for number in range(1000, 2000)],
                         'scope')
source.visible_ids = {str(number) for number in range(1970, 2000)}
source._cook_id = 'cook1'
peeked = post(50, content='peeked')
held = PeekResult(items=[peeked], scores={'50': 0.9}, relevance={},
                  counts={}, servers={}, fire_ids=set(),
                  logger=SimpleNamespace(record=None), rev=source._rev,
                  order=['50'])
source.peeked = held
before_merge = set(ids(source.candidates.ordered_statuses()))
source.commit_merge(held, {'inserted': ['50']})
source.visible_ids |= {'50'}
evicted = before_merge - set(ids(source.candidates.ordered_statuses()))
check('a merged Smart New Posts row is a candidate at the cap, and the '
      'pool stays fixed (len %d, has 50: %s)'
      % (len(source.candidates), '50' in source.candidates),
      '50' in source.candidates
      and len(source.candidates) == candmod.DEFAULT_CAP
      and source.candidates.cap == candmod.DEFAULT_CAP
      and all(value not in source.visible_ids for value in evicted))
check('the merge trimmed hidden candidates, not the visible or inserted '
      'rows (%r evicted)' % (sorted(evicted),),
      len(evicted) == 1 and sorted(evicted) == ['1000'])
result = refresh_sync(engine, recipe, _worker_copy(source),
                      visible_ids=source.visible_ids,
                      newest_scope_id='1999')
check('the merged peek row survives an empty-delta refresh (rows %r)'
      % len(result.result.items), '50' in ids(result.result.items))
engine.shutdown()


# --- WP1: a streamed insert at a visible-only overflow is admitted --------

recipe = default_recipe('Stream In')
engine, state, _calls = make_engine()
source = source_of(engine, recipe)
source.candidates = candmod.CandidatePool(cap=2000)
source.candidates.extend([post(number) for number in range(1, 1001)],
                         'scope')
source.candidates.cap = candmod.DEFAULT_CAP
source.visible_ids = {str(number) for number in range(1, 1001)}
source.remember_candidate(post(2000))
check('a streamed insert is protected during its own upsert, even at a '
      'visible-only cap (has 2000: %s, len %d)'
      % ('2000' in source.candidates, len(source.candidates)),
      '2000' in source.candidates
      and len(source.candidates) == candmod.DEFAULT_CAP + 1
      and source.candidates.cap == candmod.DEFAULT_CAP)
source.visible_ids |= {'2000'}
result = refresh_sync(engine, recipe, _worker_copy(source),
                      visible_ids=source.visible_ids,
                      newest_scope_id='2000')
check('the streamed insert survives the refresh that follows (rows %d)'
      % len(result.result.items), '2000' in ids(result.result.items))
engine.shutdown()


# --- WP2: a stream mutation during a refresh wins over its snapshot --------

recipe = default_recipe('Race')
started, release = threading.Event(), threading.Event()


def blocking_newer(min_id, count):
    started.set()
    release.wait(10)
    return []


engine, state, _calls = make_engine()
engine.fetch_newer_scope = blocking_newer
source = source_of(engine, recipe)
source.candidates.extend([post(2), post(1)], 'scope')
source.visible_ids = {'2', '1'}
done = []
source.recompose(lambda *_args: done.append(True),
                 visible_ids=source.visible_ids)
started.wait(5)
source.forget_candidate('1')
source.update_candidate(post(2, content='edited'))
source.remember_candidate(post(50))
release.set()
pump_until(lambda: done, seconds=10)
pool_ids = set(ids(source.candidates.ordered_statuses()))
content = {text_id(status): status.get('content')
           for status in source.candidates.ordered_statuses()}
check('a delete during a refresh stays deleted (resurrected: %s)'
      % ('1' in pool_ids), '1' not in pool_ids)
check('an insert during a refresh stays in the pool (has 50: %s)'
      % ('50' in pool_ids), '50' in pool_ids)
check('an edit during a refresh stays applied (%r)'
      % content.get('2'), 'edited' in (content.get('2') or ''))
# A later empty-delta refresh keeps the reconciled state.
state['newer'] = []
recompose(source, source.visible_ids)
pool_ids = set(ids(source.candidates.ordered_statuses()))
check('a second empty-delta refresh preserves the reconciled pool',
      '1' not in pool_ids and '50' in pool_ids
      and 'edited' in {text_id(status): status.get('content')
                       for status in source.candidates.ordered_statuses()}
      .get('2', ''))
check('a commit compacts the journal it replayed (%r)' % source._journal,
      source._journal == [])
source.remember_candidate(post(70))
check('only a mutation after the commit stays in the journal (%d)'
      % len(source._journal), len(source._journal) == 1)
recompose(source, source.visible_ids)
rows = ids(source.candidates.ordered_statuses())
check('a later refresh does not replay the old journal entries (70 once: '
      '%s; 1 absent: %s)' % (rows.count('70'), '1' not in rows),
      '70' in rows and rows.count('70') == 1 and '1' not in rows
      and source._journal == [])
engine.shutdown()


def emission(items, cursor='00002'):
    return stages.FeedResult(
        items=list(items), next_page_max_id=cursor, has_more=True,
        scope_oldest_id=cursor, scope_items=list(items),
        score_map={text_id(status): 1.0 for status in items},
        kitchen_meta={'heat_steps': [], 'fire': {'ids': []}},
        logger=SimpleNamespace(record={'schema': 2, 'posts': []}),
        author_counts={}, instance_counts={})


def held_source():
    started, release = threading.Event(), threading.Event()

    def blocking(min_id, count):
        started.set()
        release.wait(10)
        return []

    engine, _state, _calls = make_engine()
    engine.audit = True
    engine.persist_log = True
    engine.fetch_newer_scope = blocking
    source = source_of(engine, default_recipe('Replay'))
    return engine, source, started, release


def held_pool_refresh():
    """Start a refresh over a full pool and return its pieces."""
    engine, source, started, release = held_source()
    source.candidates.extend([post(number) for number in range(1, 1001)],
                             'scope')
    source.visible_ids = {str(number) for number in range(971, 1001)}
    finished = []
    source.recompose(
        lambda _src, task, _data: finished.append(source.finish(task)),
        visible_ids=source.visible_ids)
    started.wait(5)
    return engine, source, release, finished


def empty_refresh(source):
    source.engine.fetch_newer_scope = lambda min_id, count: []
    finished = []
    source.recompose(
        lambda _src, task, _data: finished.append(source.finish(task)),
        visible_ids=source.visible_ids)
    pump_until(lambda: finished, seconds=10)
    return finished[0] if finished else []


def pool_ids(source):
    return set(ids(source.candidates.ordered_statuses()))


# A stream insert during a held refresh over a full pool must not evict a
# hidden candidate the worker already returned: every applied row stays a
# candidate, and the next empty refresh loses nothing.
engine, source, release, finished = held_pool_refresh()
source.remember_candidate(post(5000))
source.visible_ids |= {'5000'}
release.set()
pump_until(lambda: finished, seconds=10)
rows = ids(finished[0]) if finished else []
pool = pool_ids(source)
check('a stream insert in a held full-pool refresh keeps every applied row '
      'a candidate (%d rows, %d pool, missing %r)'
      % (len(rows), len(pool), [sid for sid in rows if sid not in pool][:3]),
      len(rows) == 1001 and len(pool) == 1001
      and all(sid in pool for sid in rows))
second = ids(empty_refresh(source))
check('the next empty refresh loses none of those rows (lost %r)'
      % ([sid for sid in rows if sid not in set(second)][:3],),
      set(rows) <= set(second) and len(second) >= len(rows))
engine.shutdown()

# The same invariant for an applied window emission.
engine, source, release, finished = held_pool_refresh()
source.commit_window(source.window_epoch,
                     emission([post(6000)], '00001'), 1)
release.set()
pump_until(lambda: finished, seconds=10)
rows = ids(finished[0]) if finished else []
pool = pool_ids(source)
check('an applied window emission in a held full-pool refresh keeps every '
      'applied row a candidate (%d rows, %d pool)'
      % (len(rows), len(pool)),
      len(rows) == 1001 and len(pool) == 1001
      and all(sid in pool for sid in rows))
second = ids(empty_refresh(source))
check('the window refresh rows survive the next empty refresh (%r)'
      % ([sid for sid in rows if sid not in set(second)][:3],),
      set(rows) <= set(second))
engine.shutdown()


# A delete is authoritative for the whole refresh transaction: a boost
# wrapper that showed the post, and a stale window copy fetched before the
# delete, must not resurrect it in the pool, the rows or the record.
boost = {'id': '100', 'created_at': NOW, 'content': '',
         'account': {'id': 'a1', 'acct': 'a1'},
         'reblog': post(5)}
engine, source, started, release = held_source()
source.candidates.extend([boost, post(5)], 'scope')
source.visible_ids = {'100', '5'}
done = []
source.recompose(lambda *_args: done.append(True),
                 visible_ids=source.visible_ids)
started.wait(5)
# The reader edits the boosted post and its wrapper first; the delete that
# follows must outrank both edits for this transaction.
source.update_candidate(post(5, content='edited-inner'))
source.update_candidate(dict(boost, reblog=post(5, content='edited-inner')))
source.forget_candidate('5')
source.commit_window(source.window_epoch,
                     emission([boost, post(5), post(60)], '00005'), 1)
release.set()
pump_until(lambda: done, seconds=10)
pool = {text_id(status): status
        for status in source.candidates.ordered_statuses()}
record = source.last_audit or {}
reconciled = record.get('reconciliation') or {}
check('a boost wrapper of a deleted post is gone from the replayed pool '
      '(%r)' % sorted(pool), '100' not in pool and '5' not in pool)
check('a stale window copy cannot resurrect the deleted post in the pool '
      'or the record (%r)'
      % (reconciled,), '60' in pool
      and reconciled.get('deleted') == ['5']
      and reconciled.get('removed') == ['100', '5']
      and reconciled.get('edited') == []
      and '5' not in reconciled.get('inserted', [])
      and '100' not in reconciled.get('inserted', []))
check('a delete outranks an edit of its removed family in the record (%r)'
      % (reconciled.get('edited'),), reconciled.get('edited') == [])
meta = record.get('recomposition') or {}
input_ids = {row.get('id') for row in meta.get('input') or []}
removed = set(reconciled.get('removed') or [])
inserted = set(reconciled.get('inserted') or [])
evicted = set(meta.get('evicted_ids') or [])
check('the record derives the committed count by set union: '
      '|(input - removed - evicted) ∪ inserted| = %d'
      % (meta.get('committed_candidate_count') or -1),
      meta.get('committed_candidate_count') == len(
          (input_ids - removed - evicted) | inserted))
engine.shutdown()

# A live edit wins over a stale window copy of the same id, whatever the
# arrival order; the stale copy is not applied to the pool or the record.
engine, source, started, release = held_source()
source.candidates.extend([post(2)], 'scope')
source.visible_ids = {'2'}
done = []
source.recompose(lambda *_args: done.append(True),
                 visible_ids=source.visible_ids)
started.wait(5)
source.update_candidate(post(2, content='edited-live'))
source.commit_window(source.window_epoch,
                     emission([post(2, content='stale-window'), post(9)]), 1)
release.set()
pump_until(lambda: done, seconds=10)
pool = {text_id(status): status
        for status in source.candidates.ordered_statuses()}
record = source.last_audit or {}
reconciled = record.get('reconciliation') or {}
check('a live edit outranks a later stale window copy in the pool '
      '(%r)' % (pool.get('2', {}).get('content'),),
      'edited-live' in (pool.get('2', {}).get('content') or '')
      and 'stale-window' not in (pool.get('2', {}).get('content') or '')
      and reconciled.get('edited') == ['2']
      and '2' not in reconciled.get('inserted', []))
engine.shutdown()


# A held refresh replays an edit of a boosted post over every row and pool
# entry that shows it (N5), not only the first match.
boost = {'id': '100', 'created_at': NOW, 'content': '',
         'account': {'id': 'a1', 'acct': 'a1'},
         'reblog': post(5)}
engine, source, started, release = held_source()
source.candidates.extend([boost, post(5)], 'scope')
source.visible_ids = {'100', '5'}
done = []
source.recompose(lambda _src, task, _data: done.append(source.finish(task)),
                 visible_ids=source.visible_ids)
started.wait(5)
source.update_candidate(post(5, content='edited-live'))
release.set()
pump_until(lambda: done, seconds=10)
rows = done[0] if done else []
shown = [(status.get('reblog') or status).get('content') for status in rows
         if text_id(status) in ('100', '5')]
pool_content = [(status.get('reblog') or status).get('content')
                for status in source.candidates.ordered_statuses()
                if text_id(status) in ('100', '5')]
check('a held refresh replays an edit over every row that shows the post '
      '(%r)' % (shown,),
      len(shown) == 2 and all('edited-live' in (text or '')
                              for text in shown))
check('and over every pool entry that shows it (%r)' % (pool_content,),
      len(pool_content) == 2
      and all('edited-live' in (text or '') for text in pool_content))
pool = {text_id(status): status
        for status in source.candidates.ordered_statuses()}
check('every returned row is the pool payload of its wrapper id (%r)'
      % ([text_id(status) for status in rows],),
      len(rows) == 2
      and all(status is pool.get(text_id(status)) for status in rows))
engine.shutdown()

# A new post the worker fetched, then deleted by a stream during the same
# refresh, is not counted as shown (N2); ``delta.new`` stays the fetched
# count and the record agrees with the source.
engine, source, _started, _release = held_source()
started, release = threading.Event(), threading.Event()


def late_newer(min_id, count):
    started.set()
    release.wait(10)
    return [post(300)]


engine.fetch_newer_scope = late_newer
source.candidates.extend([post(2)], 'scope')
source.visible_ids = {'2'}
outcomes = []
source.recompose(lambda _src, task, _data: outcomes.append(
    source.finish(task)), visible_ids=source.visible_ids)
started.wait(5)
source.forget_candidate('300')      # a stream delete of the new post
release.set()
pump_until(lambda: outcomes, seconds=20)
deltas = source.last_deltas or {}
record = source.last_audit or {}
record_delta = (record.get('recomposition') or {}).get('delta') or {}
rows = ids(outcomes[0]) if outcomes and isinstance(outcomes[0], list) else []
check('a new post deleted during a held refresh is not announced as shown '
      '(new %r, shown %r)'
      % (deltas.get('new'), deltas.get('new_shown')),
      deltas.get('new') == 1 and deltas.get('new_shown') == 0
      and '300' not in rows
      and '300' not in ids(source.candidates.ordered_statuses()))
check('the record says the same after the replay (%r)' % (record_delta,),
      record_delta.get('new') == 1 and record_delta.get('new_shown') == 0
      and (record.get('reconciliation') or {}).get('deleted') == ['300'])
engine.shutdown()

# --- N11: a page-cap-truncated hashtag resumes from its own mark ----------

CAPPED = 1000
cap_calls = []


def capped_hashtag(tag, min_id, count):
    cap_calls.append((tag, min_id))
    start = 1 if min_id is None else int(min_id) + 1
    ids = list(range(start, min(start + count, CAPPED + 1)))
    return [post(number, content='tag') for number in ids]


def capped_source():
    """A quiet scope and one included hashtag with 1,000 posts."""
    engine, _state, _calls = make_engine()
    engine.fetch_newer_scope = lambda min_id, count: []
    engine.fetch_newer_hashtag = capped_hashtag
    recipe = default_recipe('Hashtag resume')
    recipe.pantry.hashtags_include = ['gnome']
    source = source_of(engine, recipe)
    source.visible_ids = set()
    return engine, source


def finish_or_error(source, task):
    """The rows a task answered, or the GLib.Error it refused with."""
    try:
        return source.finish(task)
    except GLib.Error as error:
        return error


def pull(source, cancellable=None):
    done = []
    source.recompose(lambda _src, task, _data: done.append(
        finish_or_error(source, task)), cancellable, visible_ids=set())
    pump_until(lambda: done, seconds=30)
    return done[0] if done else None


engine, source = capped_source()
first = pull(source)
first_have = set(ids(source.candidates.ordered_statuses()))
first_mark = (getattr(source, 'hashtag_marks', None) or {}).get('gnome')
check('N11 a page-cap pull marks the hashtag where it stopped (%d pages, '
      'mark %r, %d ids)'
      % (len(cap_calls), first_mark, len(first_have)),
      isinstance(first, list) and len(cap_calls) == 20
      and first_mark == '800'
      and all(str(number) in first_have for number in range(1, 801))
      and not any(str(number) in first_have for number in range(801, 1001))
      and source.newest_scope_id is None)
cap_calls.clear()
second = pull(source)
second_have = set(ids(source.candidates.ordered_statuses()))
check('N11 the next pull resumes at 801 and covers all 1,000 ids (%r)'
      % (cap_calls[:1],),
      isinstance(second, list) and cap_calls
      and cap_calls[0] == ('gnome', '800')
      and all(str(number) in second_have for number in range(1, 1001))
      and (getattr(source, 'hashtag_marks', None) or {}).get('gnome')
      == '1000' and source.newest_scope_id is None)
engine.shutdown()

# A cancelled pull keeps the mark of the pull it never committed.
engine, source = capped_source()
pull(source)
before_pool = source.candidates
held, release = threading.Event(), threading.Event()


def blocked_tag(tag, min_id, count):
    held.set()
    release.wait(10)
    return []


engine.fetch_newer_hashtag = blocked_tag
cancellable = Gio.Cancellable()
source.recompose(lambda *_args: None, cancellable, visible_ids=set())
held.wait(5)
cancellable.cancel()
release.set()
pump_until(lambda: source._active is None, seconds=20)
marks = getattr(source, 'hashtag_marks', None) or {}
check('N11 a cancelled pull changes no mark and no pool (%r, pool kept %s)'
      % (marks, source.candidates is before_pool),
      marks.get('gnome') == '800' and source.candidates is before_pool)
engine.shutdown()

# A failed pull (its scope is hard) changes nothing either.
engine, source = capped_source()
pull(source)
engine.fetch_newer_scope = lambda min_id, count: (_ for _ in ()).throw(
    RuntimeError('scope down'))
outcomes = []
source.recompose(lambda _src, task, _data: outcomes.append(
    finish_or_error(source, task)), visible_ids=set())
pump_until(lambda: outcomes, seconds=20)
marks = getattr(source, 'hashtag_marks', None) or {}
check('N11 a failed pull leaves the mark and the pool as they were (%r)'
      % (marks,),
      bool(outcomes) and isinstance(outcomes[0], GLib.Error)
      and marks.get('gnome') == '800')
engine.shutdown()


sys.exit(1 if failures else 0)
