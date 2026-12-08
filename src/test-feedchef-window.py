#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef: the time window's backfill (PRD §5.4.1).

Display-free (GLib main loop only). The page cap, the stop conditions in
the PRD's order (empty page, cutoff, cap, timeout, error), the emissions
cooked over everything the window fetched with the fast path's hashtags
and More Like This posts carried in, the window facts in the decision
log and the audit record, cancellation by a new cook but not by a peek,
the recipe field's reading, and the source's token guard."""

import copy
import json
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures

import gi

gi.require_version('Gio', '2.0')

from gi.repository import GLib

from src.feedchef import decisionlog as logmod
from src.feedchef import window as windowmod
from src.feedchef import network_reach as reachmod
from src.feedchef.engine import FeedEngine
from src.feedchef.recipe import (Modifier, default_recipe,
                                 recipe_from_dict, validate_for_import,
                                 window_hours)
from src.feedchef.window import page_cap
from src.feedchefsource import FeedChefSource

# The real pause between window pages is a second; the checks below do
# not wait for it (the one that does, sets its own).
FeedEngine.page_pause = 0.0
NOW = datetime.now(timezone.utc)
TMP = tempfile.mkdtemp(prefix='feedchef-window-')
reachmod.set_root(os.path.join(TMP, 'reach'))
logmod.set_root(os.path.join(TMP, 'logs'))
_next = [1000]


def post(minutes=10, **extra):
    _next[0] += 1
    body = {
        'id': str(_next[0]),
        'created_at': (NOW - timedelta(minutes=minutes)).isoformat(),
        'content': '<p>hello world</p>', 'spoiler_text': '',
        'sensitive': False, 'language': 'en', 'favourites_count': 0,
        'reblogs_count': 0, 'replies_count': 0,
        'account': {'id': 'f1'}, 'tags': [], 'media_attachments': [],
    }
    body.update(extra)
    return body


def windowed(hours):
    result = default_recipe('t')
    result.kitchen.modifiers = []
    result.pantry.time_window_hours = hours
    return result


class Scope:
    """The scope timeline as pages of *size* posts, one page per call,
    aging *step* minutes per page. ``pages=None`` is an endless supply
    of fresh pages."""

    def __init__(self, pages, size=2, step=20, delay=0.0, fail=False):
        self.pages = pages          # None means: pages forever
        self.size = size
        self.step = step
        self.delay = delay
        self.fail = fail
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, max_id, count):
        with self.lock:
            index = len(self.calls)
            self.calls.append(max_id)
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise RuntimeError('network down')
        if self.pages is not None and (
                index >= len(self.pages) or self.pages[index] is None):
            return []
        age = 10 + index * self.step
        return [post(minutes=age - offset) for offset in range(self.size)]


def run_window(eng, recipe, cursor, pages, size=2, timeout=10.0,
               wait=True, has_more: bool = False, cook_id='w1'):
    """Start the window on the engine and collect emissions and facts.
    *wait* False returns at once: the caller drives the run."""
    out = {'emissions': [], 'errors': [], 'facts': None,
           'done': threading.Event()}
    generation = eng.start_window(
        recipe, cursor=cursor, count=size, cook_id=cook_id, page_index=0,
        scope_items=list(pages.get('scope') or []),
        hashtag_posts=list(pages.get('tags') or []),
        more_like_this=list(pages.get('mlt') or []),
        has_more=has_more,
        hide=None,
        on_page=lambda result, page_index: out['emissions'].append(
            (result, page_index)),
        on_error=lambda error: out['errors'].append(error),
        on_done=lambda facts, cancelled: (out.__setitem__(
            'facts', facts), out.__setitem__(
            'cancelled', cancelled), out['done'].set()))
    if generation is None:
        return None
    if wait:
        out['done'].wait(timeout)
    return out


# --- 1. the recipe field ------------------------------------------------

check('recipe: window_hours reads 1..12 and nothing else',
      [window_hours(v) for v in (1, 6, 12)] == [1, 6, 12]
      and all(window_hours(v) is None
              for v in (0, 13, -1, 'x', 1.5, True, [], None)))
parsed = recipe_from_dict({'id': 'a', 'pantry': {'time_window_hours': 8}})
check('recipe: the field parses from the pantry section',
      parsed.pantry.time_window_hours == 8)
parsed = recipe_from_dict({'id': 'a', 'pantry': {'time_window_hours': 99}})
check('recipe: an out-of-range value parses as no window',
      parsed.pantry.time_window_hours is None)
try:
    validate_for_import({'meta': {}, 'pantry': {'time_window_hours': 0}})
    check('recipe: import rejects a window that is not 1..12', False)
except ValueError as error:
    check('recipe: import rejects a window that is not 1..12',
          '1 to 12' in str(error))
check('recipe: import accepts a window of 1..12',
      validate_for_import({'meta': {}, 'pantry': {'time_window_hours': 3}})
      .pantry.time_window_hours == 3)

# --- 2. the page cap ----------------------------------------------------

check('window: the page cap is max(5, min(100, hours x 10))',
      [page_cap(h) for h in (1, 5, 11, 12)] == [10, 50, 100, 100])

# --- 3. stop conditions -------------------------------------------------

scope = Scope([None])
out = run_window(FeedEngine(
    account_key='k1', self_account_id='me', fetch_scope=scope,
    ui_idle=lambda cb: cb()), windowed(1), cursor='100', pages={})
check('window: an empty page stops with empty_page and nothing complete',
      out is not None and out['facts'].stopped_reason == 'empty_page'
      and not out['facts'].complete and out['facts'].pages_fetched == 0)

# A window of 1 h with posts aging 30 minutes per page of 2: the third
# page's last entry is 69 minutes old, past the cutoff.
scope = Scope(['p', 'p', 'p'], size=2, step=30)
out = run_window(FeedEngine(
    account_key='k2', self_account_id='me', fetch_scope=scope,
    ui_idle=lambda cb: cb()), windowed(1), cursor='100', pages={})
check('window: hit_cutoff stops the fetch and says complete',
      out['facts'].stopped_reason == 'hit_cutoff'
      and out['facts'].complete and out['facts'].pages_fetched == 3)
check('window: the emissions grew with every page (accumulated)',
      [len(result.items) for result, _page in out['emissions']]
      == sorted(len(result.items) for result, _page in out['emissions'])
      and len(out['emissions']) == 3)
check('window: the emissions cook the carried posts in too',
      all(all('hello world' in str(item.get('content') or '')
              for item in result.items)
          for result, _page in out['emissions']))
check('window: has_more follows the last page fetched (full: more below '
      'the cutoff)', out['emissions'][-1][0].has_more is True)
check('window: the oldest timestamp is the last entry of the last page',
      out['facts'].oldest_post_timestamp is not None)
check('window: the cursor of the last emission is the scope oldest id',
      out['emissions'][-1][0].scope_oldest_id is not None)

# The fast path's hashtag and More Like This posts are carried into every
# emission, not just the scope pages the window itself fetched.
carry_out = run_window(FeedEngine(
    account_key='k2b', self_account_id='me',
    fetch_scope=Scope(['p', 'p', 'p'], size=2, step=30),
    ui_idle=lambda cb: cb()), windowed(1), cursor='100', pages={
        'tags': [post(minutes=5, content='<p>tagged</p>')],
        'mlt': [post(minutes=6, content='<p>similar</p>')]})
carry_items = carry_out['emissions'][-1][0].items if carry_out \
    and carry_out['emissions'] else []
check('window: emissions carry the fast path hashtag and similar posts',
      any('tagged' in str(p.get('content') or '') for p in carry_items)
      and any('similar' in str(p.get('content') or '')
              for p in carry_items))

# The page cap: 1 h allows 10 pages; 11 pages of fresh posts stop at 10.
scope = Scope(['p'] * 11, size=2, step=1)
out = run_window(FeedEngine(
    account_key='k3', self_account_id='me', fetch_scope=scope,
    ui_idle=lambda cb: cb()), windowed(1), cursor='100', pages={})
check('window: max_pages stops at the cap without completing',
      out['facts'].stopped_reason == 'max_pages'
      and not out['facts'].complete
      and out['facts'].pages_fetched == 10
      and len(out['emissions']) == 10)

# A page that misses its budget stops with timeout, posts kept.
scope = Scope(['p'], delay=0.5)
eng = FeedEngine(account_key='k4', self_account_id='me', fetch_scope=scope,
                 ui_idle=lambda cb: cb())
eng.window_page_timeout = 0.05
out = run_window(eng, windowed(1), cursor='100', pages={})
check('window: a page over its budget stops with timeout',
      out['facts'].stopped_reason == 'timeout'
      and len(out['errors']) == 1)

# A failed page stops with error, posts kept.
scope = Scope(['p'], fail=True)
out = run_window(FeedEngine(
    account_key='k5', self_account_id='me', fetch_scope=scope,
    ui_idle=lambda cb: cb()), windowed(1), cursor='100', pages={})
check('window: a failed page stops with error',
      out['facts'].stopped_reason == 'error' and len(out['errors']) == 1
      and out['facts'].pages_fetched == 0)

# The fast path's paging is carried in: a failure before any page lands
# must not declare the end of the timeline.
out = run_window(FeedEngine(
    account_key='k5a', self_account_id='me',
    fetch_scope=Scope([None], fail=True), ui_idle=lambda cb: cb()),
    windowed(1), cursor='100', pages={}, has_more=True)
check('window: a first-page failure keeps the fast path has_more',
      out['facts'].stopped_reason == 'error'
      and out['facts'].has_more is True)

# A late exception after several pages must publish the running cursor,
# not the original fast-path cursor the fetch started from.
_emit = windowmod.WindowFetcher._emit
_emit_cursors = []


def _failing_emit(self, args, **kwargs):
    _emit_cursors.append(args.max_id)
    if self.facts.pages_fetched >= 2:
        raise RuntimeError('emission broke')
    return _emit(self, args, **kwargs)


windowmod.WindowFetcher._emit = _failing_emit
try:
    out = run_window(FeedEngine(
        account_key='k5b', self_account_id='me',
        fetch_scope=Scope(['p'] * 4, size=2, step=1),
        ui_idle=lambda cb: cb()), windowed(1), cursor='100', pages={})
finally:
    windowmod.WindowFetcher._emit = _emit
check('window: a late error keeps the cursor of the last fetched page',
      out['facts'].stopped_reason == 'error' and len(_emit_cursors) >= 2
      and out['facts'].cursor == _emit_cursors[-1]
      and out['facts'].cursor != '100')

# --- 4. cancellation, and what does not cancel --------------------------

scope = Scope(['p'] * 4, size=2, step=1, delay=0.3)
eng = FeedEngine(account_key='k6', self_account_id='me', fetch_scope=scope,
                 ui_idle=lambda cb: cb())
out = run_window(eng, windowed(1), cursor='100', pages={}, wait=False)
# Wait for one emission, then cancel; a page fetched before the cancel
# still cooks, and then nothing does.
deadline = time.monotonic() + 5
while time.monotonic() < deadline and not out['emissions']:
    time.sleep(0.02)
eng.cancel()
out['done'].wait(5)
check('window: a cancel stops the fetch and no emission lands after it',
      out['cancelled'] and out['facts'].stopped_reason == 'cancelled'
      and len(out['emissions']) <= 2)

# A peek does not cancel the window (a peek supersedes nothing): the
# window runs to its page cap while a peek cook shares the scope.
scope = Scope(None, size=2, step=1, delay=0.05)
eng = FeedEngine(account_key='k7', self_account_id='me', fetch_scope=scope,
                 ui_idle=lambda cb: cb())
out = run_window(eng, windowed(1), cursor='100', pages={}, wait=False)
eng.process_feed(windowed(1), peek=True, count=2)
out['done'].wait(10)
check('window: a peek does not stop the window fetch',
      not out['cancelled'] and out['facts'].stopped_reason == 'max_pages'
      and out['facts'].pages_fetched == 10)

# A reader cook does cancel it.
scope = Scope(['p'] * 4, size=2, step=1, delay=0.3)
eng = FeedEngine(account_key='k8', self_account_id='me', fetch_scope=scope,
                 ui_idle=lambda cb: cb())
out = run_window(eng, windowed(1), cursor='100', pages={}, wait=False)
deadline = time.monotonic() + 5
while time.monotonic() < deadline and not out['emissions']:
    time.sleep(0.02)
eng.process_feed(windowed(1), count=2)
out['done'].wait(5)
check('window: a new reader cook cancels the window fetch',
      out['cancelled'] and len(out['emissions']) <= 2)

# A cancel during the pause between pages ends it at once, without
# waiting out the pause and without another fetch.
scope = Scope(None, size=2, step=1)
eng = FeedEngine(account_key='k8b', self_account_id='me', fetch_scope=scope,
                 ui_idle=lambda cb: cb())
eng.page_pause = 30.0
out = run_window(eng, windowed(1), cursor='100', pages={}, wait=False)
deadline = time.monotonic() + 5
while time.monotonic() < deadline and not out['emissions']:
    time.sleep(0.02)
time.sleep(0.2)
started = time.monotonic()
eng.cancel()
out['done'].wait(5)
check('window: a cancel during the pause between pages ends it at once',
      out['cancelled'] and out['facts'].stopped_reason == 'cancelled'
      and time.monotonic() - started < 3.0 and len(scope.calls) == 1)

# A cancel while a page is out (a fetch that blocks) ends the run within
# a slice, as cancelled, not after the page budget and not as a timeout.
gate = threading.Event()
entered = threading.Event()


def blocked_scope(max_id, count):
    entered.set()
    gate.wait(20)
    return []


eng = FeedEngine(account_key='k8d', self_account_id='me',
                 fetch_scope=blocked_scope, ui_idle=lambda cb: cb())
out = run_window(eng, windowed(1), cursor='100', pages={}, wait=False)
entered.wait(5)
started = time.monotonic()
eng.cancel()
out['done'].wait(5)
took = time.monotonic() - started
gate.set()
check('window: a cancel while a page is out ends it promptly, as cancelled '
      '(%.2fs)' % took,
      out['cancelled'] and out['facts'].stopped_reason == 'cancelled'
      and took < 2.0 and not out['errors'])

# With a pause, the pages are spaced by it.
scope = Scope(None, size=2, step=1)
eng = FeedEngine(account_key='k8c', self_account_id='me', fetch_scope=scope,
                 ui_idle=lambda cb: cb())
eng.page_pause = 0.15
started = time.monotonic()
out = run_window(eng, windowed(1), cursor='100', pages={}, wait=False)
deadline = time.monotonic() + 5
while time.monotonic() < deadline and len(scope.calls) < 3:
    time.sleep(0.01)
spent = time.monotonic() - started
eng.cancel()
out['done'].wait(5)
check('window: pages are spaced by the page pause (%.2fs for 3 pages)'
      % spent, spent >= 0.3)

# --- 5. the window facts in the logs ------------------------------------

# A window of 1 h cut by the cutoff on its third page: the last
# emission (and the record beside it) carry the final facts.
window_recipe = windowed(1)
scope = Scope(['p', 'p', 'p'], size=2, step=30)
eng = FeedEngine(account_key='k9', self_account_id='me', fetch_scope=scope,
                 ui_idle=lambda cb: cb())
out = run_window(eng, window_recipe, cursor='100', pages={}, cook_id='a1')
_last = out['emissions'][-1][0].logger
check('window: the audit record carries the window facts',
      _last.record['window'] == {
          'time_window_hours': 1, 'cache_window_complete': True,
          'cache_window_stopped_reason': 'hit_cutoff',
          'cache_window_pages_fetched': 3,
          'cache_window_oldest_post_timestamp':
              _last.record['window']['cache_window_oldest_post_timestamp']}
      and _last.record['window']['cache_window_oldest_post_timestamp'])
check('window: the on_done facts say the same',
      out['facts'].stopped_reason == 'hit_cutoff'
      and out['facts'].complete and out['facts'].pages_fetched == 3)

# The window facts must be on disk, not just in the in-memory record.
_cooks = logmod.recent_cooks_many([window_recipe.id], account_key='k9')
with open(_cooks[window_recipe.id][-1][-1]) as _handle:
    _persisted = json.load(_handle)['audit']['window']
check('window: the persisted decision log carries the window facts',
      _persisted['cache_window_stopped_reason'] == 'hit_cutoff')

# --- 6. the source: the window starts after page one, dies with a cook --

class SourceScope:
    """A scope whose pages the test shapes while the source runs."""

    def __init__(self):
        self.pages = []
        self.calls = []

    def __call__(self, max_id, count):
        self.calls.append(max_id)
        index = len(self.calls) - 1
        page = self.pages[index] if index < len(self.pages) else []
        return copy.deepcopy(page)


def pump(until, seconds=5.0):
    """Iterate the default context without ever blocking forever."""
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not until():
        context.iteration(False)
        time.sleep(0.01)
    return until()


eng = FeedEngine(account_key='k10', self_account_id='me',
                 fetch_scope=None, ui_idle=lambda cb: GLib.idle_add(cb))
recipe_ = windowed(1)
source = FeedChefSource(eng, recipe_)
emissions = []


def on_emission(epoch, result, page_index):
    """What the page's WindowController does at the top of the list: take
    the rows and commit the emission's paging."""
    emissions.append(list(result.items))
    source.commit_window(epoch, result, page_index)


source.window_listener = on_emission

scope = SourceScope()
# Page one: 2 fresh posts. The window: one page inside the window, one
# past the cutoff (its last entry is 80 minutes old), then nothing.
fresh = [post(minutes=1), post(minutes=2)]
inside = [post(minutes=40), post(minutes=50)]
past = [post(minutes=70), post(minutes=80)]
scope.pages = [fresh, inside, past, []]
eng.fetch_scope = scope
fetched = {}


def on_page_done(_src, result, *_args):
    try:
        fetched['items'] = source.finish(result)
    except GLib.Error as error:
        fetched['error'] = error.message
    fetched['done'] = True


source.fetch({}, on_page_done)
pump(lambda: 'done' in fetched)
mark = source.newest_scope_id
check('source: the fast path lands and the window starts',
      len(fetched.get('items') or []) == 2 and source._window_running
      and mark == fresh[1]['id'])
pump(lambda: source._window_running is False)
check('source: the emissions arrive and move the cursor',
      len(emissions) >= 2 and source.cursor is not None)
check('source: the window pages enter the candidate pool',
      {item['id'] for item in fresh + inside + past}
      <= {item['id'] for item in source.candidates.ordered_statuses()})
check('source: the window does not move the newer-than mark',
      source.newest_scope_id == mark)
check('source: the window ends by cutoff',
      source._window_running is False and source.busy is False
      and source.window_facts is not None
      and source.window_facts.complete is True)
# A new cook invalidates the window: a late emission never lands.
scope.pages = scope.pages + [[post(minutes=90), post(minutes=100)]]
fetched.clear()
source.fetch({'max_id': '1'}, on_page_done)
pump(lambda: 'done' in fetched)
late = len(emissions)
pump(lambda: False, seconds=0.5)
check('source: a new cook stops the window emissions',
      len(emissions) == late and not source._window_running)
check('source: a new cook clears busy (no stuck window_running)',
      source.busy is False)
check('source: an older page does not move the newer-than mark',
      source.newest_scope_id == mark)

# Moshidon gate: no window field, no backfill at all.
no_window = default_recipe('t')
no_window.pantry.time_window_hours = None
no_scope = SourceScope()
no_scope.pages = [[post(minutes=1), post(minutes=2)]]
no_eng = FeedEngine(account_key='no-window', self_account_id='me',
                    fetch_scope=no_scope,
                    ui_idle=lambda cb: GLib.idle_add(cb))
no_source = FeedChefSource(no_eng, no_window)
no_fetched = {}


def no_window_done(_src, result, *_args):
    try:
        no_fetched['items'] = no_source.finish(result)
    except GLib.Error as error:
        no_fetched['error'] = error.message
    no_fetched['done'] = True


no_source.fetch({}, no_window_done)
pump(lambda: 'done' in no_fetched)
check('source: a recipe without a window starts no backfill',
      len(no_fetched.get('items') or []) == 2
      and not no_source._window_running
      and no_source.window_facts is None)

# --- 6. emissions must not double-count the fast path's cap baseline ----
# Three posts of the same author on the fast path, diversity max 3: if the
# emission carried those counts as a baseline, every one of them would be
# dropped and the list would go empty when the emission lands.
cap_recipe = windowed(1)
cap_recipe.kitchen.modifiers = [
    Modifier(type='diversity', max_per_cluster=3)]
same = 'author-cap'
fast = [post(minutes=1, account={'id': same}),
        post(minutes=2, account={'id': same}),
        post(minutes=3, account={'id': same})]
window_page = [post(minutes=40, account={'id': same}),
               post(minutes=50, account={'id': 'other'})]
cap_pages = [window_page, []]


def cap_scope(_max_id, _count):
    return cap_pages.pop(0) if cap_pages else []


eng = FeedEngine(
    account_key='cap', self_account_id='me',
    fetch_scope=cap_scope, ui_idle=lambda cb: cb())
eng.clock = lambda: NOW
out = run_window(eng, cap_recipe, cursor=fast[-1]['id'],
                 pages={'scope': fast}, size=2)
first = out['emissions'][0][0].items if out and out['emissions'] else []
check('window: an emission keeps the fast path under a diversity cap',
      len(first) >= 3
      and {p['account']['id'] for p in first} >= {same, 'other'}
      and sum(1 for p in first if p['account']['id'] == same) == 3)

# --- 7. after the window the reader can page on (short fast path) -------
# A sparse newest page leaves has_more False; the window then hits the
# cutoff. Paging on below the window must still work.
below = [post(minutes=100), post(minutes=110)]
older_supply = [
    [post(minutes=1), post(minutes=2)],                 # fast path
    [post(minutes=40), post(minutes=50)],               # window
    [post(minutes=70), post(minutes=80)],               # hit_cutoff
    below,
    [],
]
calls = []


def older_scope(max_id, _count):
    calls.append(max_id)
    return older_supply.pop(0) if older_supply else []


eng = FeedEngine(
    account_key='page-on', self_account_id='me',
    fetch_scope=older_scope, ui_idle=lambda cb: cb())
eng.clock = lambda: NOW
source = FeedChefSource(eng, windowed(1))
fetched = {}


def on_page_done(_src, result, *_args):
    try:
        fetched['items'] = source.finish(result)
    except GLib.Error as error:
        fetched['error'] = error.message
    fetched['done'] = True


source.fetch({}, on_page_done)
pump(lambda: 'done' in fetched)
pump(lambda: source._window_running is False)
window_cursor = source.cursor
check('source: after hit_cutoff the window leaves has_more for paging on',
      source.window_facts is not None
      and source.window_facts.stopped_reason == 'hit_cutoff'
      and source._has_more is True and window_cursor is not None)
fetched.clear()
source.fetch({'max_id': 'ignored'}, on_page_done)
pump(lambda: 'done' in fetched)
check('source: scrolling to the end cooks the next older page',
      [p['id'] for p in fetched.get('items') or []]
      == [p['id'] for p in below]
      and calls[-1] == window_cursor)

# --- proof: a window emission cannot group unbounded posts, the whole
# window has a budget, and cancelling the window reaches its fetch ---
from src.feedchef import kitchen as kitchenmod

_captured = {}
_real_run = windowmod.WindowFetcher.run


def _capture_run(self, args, **kw):
    _captured['args'] = args
    kw['on_done'](windowmod.WindowFacts(), False)


windowmod.WindowFetcher.run = _capture_run
try:
    eng_cl = FeedEngine(
        account_key='cluster-limit', self_account_id='me',
        fetch_scope=lambda max_id, count: [],
        ui_idle=lambda cb: cb())
    eng_cl.start_window(
        windowed(1), cursor='x', count=2, cook_id='cl', page_index=0,
        scope_items=[], hashtag_posts=[], more_like_this=[], hide=None,
        on_page=lambda result, index: None,
        on_error=lambda error: None,
        on_done=lambda facts, cancelled: None)
    _deadline = time.monotonic() + 5
    while 'args' not in _captured and time.monotonic() < _deadline:
        time.sleep(0.01)
finally:
    windowmod.WindowFetcher.run = _real_run
check('proof: window emissions carry the recomposition cluster bound '
      '(500), not an unbounded grouping over everything fetched',
      _captured.get('args') is not None
      and _captured['args'].cluster_limit == kitchenmod.CLUSTER_LIMIT)
eng_cl.shutdown()

eng_budget = FeedEngine(
    account_key='window-budget', self_account_id='me',
    fetch_scope=Scope(pages=None, size=2), ui_idle=lambda cb: cb())
eng_budget.clock = lambda: NOW
eng_budget.window_total_timeout = 0.001
_budget_out = run_window(eng_budget, windowed(12), 'start', {})
check('proof: the time window stops on its total budget with the '
      'posts it has (stopped=%r)'
      % ((_budget_out['facts'].stopped_reason if _budget_out['facts']
          else None),),
      _budget_out['facts'] is not None
      and _budget_out['facts'].stopped_reason == 'timeout')
eng_budget.shutdown()

_seen_cancel = {}


def _slow_scope(max_id, count):
    _seen_cancel['event'] = eng_cancel.fetch_cancel()
    time.sleep(0.4)
    return [post()]


eng_cancel = FeedEngine(
    account_key='window-cancel', self_account_id='me',
    fetch_scope=_slow_scope, ui_idle=lambda cb: cb())
eng_cancel.clock = lambda: NOW
eng_cancel.start_window(
    windowed(12), cursor='x', count=2, cook_id='wc', page_index=0,
    scope_items=[], hashtag_posts=[], more_like_this=[], hide=None,
    on_page=lambda result, index: None,
    on_error=lambda error: None,
    on_done=lambda facts, cancelled: None)
_deadline = time.monotonic() + 5
while 'event' not in _seen_cancel and time.monotonic() < _deadline:
    time.sleep(0.01)
_bound = _seen_cancel.get('event')
eng_cancel.cancel_window()
check('proof: the window fetch is bound to the fetcher\'s own cancel '
      '(not the engine\'s current cook cancel), so cancel_window '
      'reaches the in-flight request',
      _bound is not None and _bound is not eng_cancel._cancel
      and _bound.is_set())
time.sleep(0.5)
eng_cancel.shutdown()

# --- proof: cooks share one in-flight trends fetch, and a failure is
# not retried by every cook on the single trends worker ---
_trend_calls = []
_trend_release = threading.Event()


def _slow_trends():
    _trend_calls.append(1)
    _trend_release.wait(5)
    return kitchenmod.EMPTY_TRENDS


eng_trends = FeedEngine(
    account_key='trends-shared', self_account_id='me',
    fetch_scope=lambda max_id, count: [], fetch_trends=_slow_trends,
    ui_idle=lambda cb: cb())
_trend_recipe = windowed(1)
_trend_recipe.kitchen.modifiers = [Modifier(type='trending')]
_f1 = eng_trends.trends_future(_trend_recipe)
_f2 = eng_trends.trends_future(_trend_recipe)
_deadline = time.monotonic() + 5
while not _trend_calls and time.monotonic() < _deadline:
    time.sleep(0.01)
_trend_release.set()
_f1.result(timeout=5)
check('proof: two cooks asking while a trends fetch runs share the '
      'same job (one fetch, not a queue behind it)',
      _f1 is _f2 and len(_trend_calls) == 1)
eng_trends.shutdown()

_fail_calls = []


def _failing_trends():
    _fail_calls.append(1)
    raise RuntimeError('server down')


eng_fail = FeedEngine(
    account_key='trends-fail', self_account_id='me',
    fetch_scope=lambda max_id, count: [], fetch_trends=_failing_trends,
    ui_idle=lambda cb: cb())
_first_fail = eng_fail.server_trends(_trend_recipe)
_second_fail = eng_fail.server_trends(_trend_recipe)
check('proof: a failed trends fetch is not retried by the next cook '
      '(one attempt, empty trends both times, for a minute)',
      _first_fail is kitchenmod.EMPTY_TRENDS
      and _second_fail is kitchenmod.EMPTY_TRENDS
      and len(_fail_calls) == 1)
eng_fail.shutdown()

# Partial trends (one endpoint down): used, never cached as success.
_partial_calls = []


def _partial_trends():
    _partial_calls.append(1)
    return kitchenmod.ServerTrendContext(
        trending_hashtags={'cats': 1.0}, partial=True)


eng_partial = FeedEngine(
    account_key='trends-partial', self_account_id='me',
    fetch_scope=lambda max_id, count: [post()],
    fetch_trends=_partial_trends, ui_idle=lambda cb: cb())
_partial_recipe = windowed(1)
_partial_recipe.kitchen.modifiers = [Modifier(type='trending')]
_partial_first = eng_partial.server_trends(_partial_recipe)
_partial_second = eng_partial.server_trends(_partial_recipe)
check('proof: a partial trends answer is used but not cached as '
      'success (served through the cooldown, refetched after it)',
      _partial_first.partial and _partial_first.trending_hashtags
      and _partial_second is _partial_first and len(_partial_calls) == 1
      and eng_partial._trend_cache is None)
eng_partial._trend_failure_until = 0.0
eng_partial.server_trends(_partial_recipe)
check('proof: after the cooldown a partial answer is refetched',
      len(_partial_calls) == 2)
# Aged partials expire; a both-endpoints failure clears the stored one.
eng_partial._trend_partial = (
    time.time() - 301, eng_partial._trend_partial[1])
eng_partial._trend_failure_until = time.time() + 60
_aged = eng_partial.server_trends(_partial_recipe)
check('proof: a partial older than the trends TTL is not served again',
      _aged is kitchenmod.EMPTY_TRENDS
      and eng_partial._trend_partial is None)
eng_partial._trend_partial = (time.time(), _partial_first)
eng_partial._trend_failure_until = 0.0


def _both_down():
    raise RuntimeError('server down')


eng_partial.fetch_trends = _both_down
_hard_first = eng_partial.server_trends(_partial_recipe)
_hard_second = eng_partial.server_trends(_partial_recipe)
check('proof: a both-endpoints failure clears the stored partial '
      '(cooldown cooks get empty trends, not the stale half)',
      _hard_first is kitchenmod.EMPTY_TRENDS
      and _hard_second is kitchenmod.EMPTY_TRENDS
      and eng_partial._trend_partial is None)
_partial_result = eng_partial.process_feed_sync(
    _partial_recipe, count=1)
check('proof: a partial trends answer records a trends soft failure '
      'on the cook',
      'trends' in (_partial_result.logger.record.get('soft_failures')
                   or ()))
eng_partial.shutdown()

# --- 7. a window the time window cut short is done; a refresh must not
#        start it again (E), and one that was cut short mid-fetch still
#        gets its backfill ---------------------------------------------------

complete_scope = SourceScope()
complete_scope.pages = [[post(minutes=1), post(minutes=2)],
                        [post(minutes=40), post(minutes=50)],
                        [post(minutes=70), post(minutes=80)]]
complete_eng = FeedEngine(
    account_key='window-complete', self_account_id='me',
    fetch_scope=complete_scope,
    fetch_newer_scope=lambda min_id, count: [],
    ui_idle=lambda cb: GLib.idle_add(cb))
complete_source = FeedChefSource(complete_eng, windowed(1))
complete_emissions = []
complete_source.window_listener = lambda epoch, result, page_index: (
    complete_emissions.append(list(result.items))
    or complete_source.commit_window(epoch, result, page_index))
complete_fetched = {}
complete_source.fetch({}, lambda _src, result, *_args: (
    complete_fetched.setdefault('items', complete_source.finish(result)),
    complete_fetched.setdefault('done', True)))
pump(lambda: 'done' in complete_fetched)
pump(lambda: complete_source._window_running is False)
check('source: the window ended by the cutoff and is complete (%r)'
      % complete_source._window_complete,
      complete_source._window_complete is True
      and complete_source.window_facts.complete is True
      and len(complete_emissions) >= 1)
complete_calls = len(complete_scope.calls)
complete_cursor = complete_source.cursor
complete_source._last_window_start = time.monotonic() - 10
complete_done = []
complete_source.recompose(lambda *_args: complete_done.append(True),
                          visible_ids=set())
pump(lambda: len(complete_done) == 1)
pump(lambda: complete_source._window_running is False)
check('source: a refresh does not restart the completed window '
      '(%d scope calls, cursor %r)' % (len(complete_scope.calls),
                                       complete_source.cursor),
      len(complete_scope.calls) == complete_calls
      and complete_source.cursor == complete_cursor
      and complete_source._window_running is False
      and complete_source._window_complete is True
      and not complete_source.busy)
complete_eng.shutdown()

sys.exit(1 if failures else 0)
