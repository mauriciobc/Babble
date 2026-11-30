#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""What a cache flush costs the main thread (finding F9).

A recipe whose pool holds 1,000 candidates must not be fingerprinted or
serialized on the main thread to decide whether to write: the flush
decision reads an O(1) pool revision beside the visible rows' scalar
signature, and the hidden half is built on the worker. The test times the
real ``CacheController._signature`` over 40 visible rows and 960 hidden
candidates, counts ``postcache.fingerprint`` calls on that path, proves a
hidden-only change still changes the signature, and checks the worker job
is the one that builds the hidden snapshot. No display.
"""

import inspect
import os
import statistics
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures  # noqa: E402

from src import feedchefcache, postcache  # noqa: E402
from src.feedchef import candidates as candmod  # noqa: E402
from src.feedchef import decisionlog, network_reach  # noqa: E402
from src.feedchef.recipe import default_recipe  # noqa: E402
from src.feedchefsource import FeedChefSource  # noqa: E402

_TMP = tempfile.TemporaryDirectory()
decisionlog.set_root(os.path.join(_TMP.name, 'logs'))
network_reach.set_root(os.path.join(_TMP.name, 'reach'))
postcache.set_root(os.path.join(_TMP.name, 'posts'))

NOW = '2026-01-01T00:00:00.000Z'


def post(number, *, content='post'):
    return {'id': str(number), 'created_at': NOW,
            'content': '<p>%s %d</p>' % (content, number),
            'sensitive': False,
            'favourites_count': 0, 'reblogs_count': 0, 'replies_count': 0,
            'favourited': False, 'reblogged': False, 'bookmarked': False,
            'visibility': 'public',
            'account': {'id': 'a%d' % number, 'acct': 'a%d' % number,
                        'url': 'https://ex.test/@a%d' % number},
            'tags': [], 'media_attachments': []}


statuses = [post(number) for number in range(1, 1001)]
visible = statuses[:40]
visible_ids = {status['id'] for status in visible}
pool = candmod.CandidatePool()
pool.extend(statuses, 'cache')

page = SimpleNamespace(
    model=[SimpleNamespace(raw=status) for status in visible],
    source=SimpleNamespace(
        cursor='1', has_more=True, stalled=False, cacheable=True,
        newest_scope_id='1000', candidates=pool),
    _visible_wrapper_ids=lambda: set(visible_ids))
state = {'cursor': '1', 'has_more': True,
         'candidate_count': len(pool), 'overflow': False,
         'hidden_candidates': pool.hidden_snapshot(visible_ids)}

fingerprints = []
real_fingerprint = postcache.fingerprint


def counting_fingerprint(data):
    fingerprints.append(data)
    return real_fingerprint(data)


postcache.fingerprint = counting_fingerprint
runs = []
try:
    for _attempt in range(7):
        started = time.perf_counter()
        signature = feedchefcache.CacheController._signature(
            page, state, visible_ids)
        runs.append((time.perf_counter() - started) * 1e3)
finally:
    postcache.fingerprint = real_fingerprint

median = statistics.median(runs)
print('flush decision over %d visible + %d hidden: '
      '%.2f..%.2f ms, median %.2f ms'
      % (len(visible), len(statuses) - len(visible), min(runs), max(runs),
         median))
check('the main-thread flush decision stays under 5 ms for 1,000 '
      'candidates (median %.2f ms)' % median, median < 5.0)
check('no hidden candidate is fingerprinted on the main thread (%d calls)'
      % len(fingerprints), fingerprints == [])

# A hidden-only change is still a change (the revision is part of it).
first = feedchefcache.CacheController._signature(page, state, visible_ids)
pool.upsert(post(2001), 'stream')
state = dict(state, candidate_count=len(pool),
             hidden_candidates=pool.hidden_snapshot(visible_ids))
second = feedchefcache.CacheController._signature(page, state, visible_ids)
check('a hidden-only candidate change changes the flush signature',
      first != second)
check('the pool exposes an O(1) mutation revision (%r)'
      % (getattr(pool, 'revision', None),),
      getattr(pool, 'revision', None) is not None
      and pool.revision >= 1)

# The main thread captures the hidden generation; the worker encodes it.
check('the snapshot writer receives the captured generation and the pool '
      'it came from',
      'entries' in inspect.signature(feedchefcache._write_job).parameters
      and 'revision' in inspect.signature(
          feedchefcache._write_job).parameters
      and 'pool' in inspect.signature(feedchefcache._write_job).parameters)
check('the main-thread snapshot state can leave the hidden half out',
      'include_hidden' in inspect.signature(
          FeedChefSource.snapshot_state).parameters)

engine = SimpleNamespace(init_preload=lambda: None)
source = FeedChefSource(engine, default_recipe('Cost'))
source.candidates = pool
source.visible_ids = set(visible_ids)
pool.hidden_snapshot, real_hidden = (
    lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError('hidden_snapshot walked on the main thread')),
    pool.hidden_snapshot)
try:
    sparse = source.snapshot_state(visible_ids, include_hidden=False)
except TypeError:
    sparse = None
finally:
    pool.hidden_snapshot = real_hidden
check('a sparse snapshot state is O(1): scalar paging and the count only',
      isinstance(sparse, dict) and 'hidden_candidates' not in sparse
      and sparse['candidate_count'] == len(pool)
      and sparse['newest_scope_id'] == source.newest_scope_id)
full = source.snapshot_state(visible_ids)
hidden_now = [status for status in pool.ordered_statuses()
              if status['id'] not in visible_ids]
check('the full snapshot state still carries the hidden candidates',
      isinstance(full.get('hidden_candidates'), list)
      and len(full['hidden_candidates']) == len(hidden_now))

# --- a coherent generation, even when the pool moves while encoding -------

# The main thread captures the hidden candidates and their revision; the
# worker pauses before saving. A hidden candidate is then replaced on the
# main thread. What lands is the captured generation, whole: its count and
# revision agree with its payloads, and no newer payload sneaks into an
# older count (or the reverse).
fresh_pool = candmod.CandidatePool()
fresh_pool.extend(statuses, 'cache')
source.candidates = fresh_pool
source.visible_ids = set(visible_ids)
state, revision, entries = source.snapshot_candidates_for_cache(visible_ids)
assert state['candidate_count'] == len(fresh_pool)

started, release = threading.Event(), threading.Event()
real_epoch = postcache.epoch


def paused_epoch(account, recipe_id):
    """Block the worker between the capture and the payload encoding."""
    if threading.current_thread().name == 'coherence-worker':
        started.set()
        release.wait(5)
    return real_epoch(account, recipe_id)


key = ('acct#coherence', 'recipe', 'fp')
epoch = real_epoch(*key[:2])
postcache.epoch = paused_epoch
worker = threading.Thread(
    name='coherence-worker',
    target=feedchefcache._write_job,
    args=(key, visible[:40], state, entries, revision, fresh_pool,
          time.time(), epoch),
    daemon=True)
try:
    worker.start()
    started.wait(3)
    # The pool moves to a newer generation after the capture: post 500 is
    # hidden (the visible rows are 1..40).
    fresh_pool.upsert(post(500, content='newer generation'), 'stream')
    newer = fresh_pool.revision
    release.set()
    worker.join(5)
finally:
    postcache.epoch = real_epoch

snapshot = postcache.load(*key)
written = {entry['status']['id']: entry['status']
           for entry in (snapshot or {}).get('source', {}).get(
               'hidden_candidates', [])}
written_visible = {status['id'] for status in (snapshot or {}).get('posts',
                                                                   [])}
check('a write interrupted by a pool mutation holds one coherent generation '
      '(revision %r, count %r)'
      % ((snapshot or {}).get('source', {}).get('candidate_revision'),
         (snapshot or {}).get('source', {}).get('candidate_count')),
      snapshot is not None
      and snapshot['source']['candidate_revision'] == revision
      and newer != revision
      and written_visible == visible_ids
      and snapshot['source']['candidate_count'] == len(visible_ids)
      + len(written)
      and 'newer generation' not in (written.get('500', {}).get('content')
                                     or ''))

sys.exit(1 if failures else 0)
