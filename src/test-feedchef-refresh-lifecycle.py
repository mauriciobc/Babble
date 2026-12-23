#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The page-level lifecycle of a Feed Chef refresh.

Over a stub engine that holds its answer, the real page, model, source,
window controller and post cache run the reviewed scenarios: a list
restored from a JSON snapshot keeps one payload in the row and the pool (so
a favourite, a bookmark, a boost and a translation survive the refresh and
the next snapshot/reopen carries the engagement), 52 refreshes keep a fixed
candidate cap while snapshots resume, a stream delete/edit/insert that
lands during a refresh wins in the model and the pool, a held window
emission commits no paging until its rows land and paging on refetches them
after a failed refresh, a stale cache restore recomposes with no
unsolicited announcement or toast, and the completion count is the delta,
never the visible-set difference. Exits 77 (skip) without a display.
"""

import os
import sys
import time
from types import SimpleNamespace

# Never the user's real dconf, data or cache.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from src.testkit.feedchefkit import (
    Client, bootstrap, check, failures, ids, install_ui_stubs, pump,
    pump_until, register_app, release_widgets)

_TMP = bootstrap('babble-feedchef-refresh-lifecycle-')

from gi.repository import Adw, GLib

from src import feedback, feedchefbuilder, feedchefpages, postcache
from src.feedchef import candidates as candmod
from src.feedchef import decisionlog, stages
from src.entities import Status
from src.feedchef import storage as storagemod
from src.feedchef.recipe import default_recipe
from src.feedchef.refresh import RefreshResult

BUNDLES, app = register_app()
storagemod.set_root(os.path.join(_TMP, 'recipes'))
postcache.set_root(os.path.join(_TMP, 'posts'))
decisionlog.set_root(os.path.join(_TMP, 'logs'))

STUBS = install_ui_stubs(engine=None, lists=False, toasts=True)
TOASTS = STUBS.toasts
ANNOUNCE = []
feedback.announce = lambda _widget, text, priority=None: ANNOUNCE.append(text)

NOW = '2026-01-01T00:00:00.000Z'


def post(number, *, content='post', fav=0):
    number = int(number)
    return {'id': '%05d' % number, 'created_at': NOW,
            'content': '<p>%s %05d</p>' % (content, number),
            'sensitive': False, 'favourites_count': fav,
            'reblogs_count': 0, 'replies_count': 0, 'favourited': False,
            'reblogged': False, 'bookmarked': False, 'visibility': 'public',
            'account': {'id': 'a%05d' % number, 'acct': 'a%05d' % number,
                        'display_name': 'A %05d' % number,
                        'url': 'https://ex.test/@a%05d' % number},
            'tags': [], 'media_attachments': []}


def post_id(status):
    return str(status.get('id') or '')


class PageEngine:
    """A cook and a recomposition the test releases by hand.

    *queue* holds cook pages; *older* answers an older-page cook; the
    refresh result is the pool the source handed (plus *delta* and
    *hidden*) unless *order* names its rows. *deltas* is what the refresh
    reports as accepted; None counts a truly new row."""

    made = []

    def __init__(self, queue=None, older=None):
        self.queue = list(queue or [])
        self.older = list(older or [])
        self.older_calls = []
        self.calls = []
        self.refresh_calls = []
        self.held = []
        self.hold = False
        self.delta = []
        self.hidden = []
        self.order = None
        self.deltas = None
        self.newest = None
        self.fail_refresh = False
        # Emulate the real engine's temporary ranking pool: its merge cap
        # is raised so no retained post is evicted before ranking.
        self.raise_cap = False
        self.preloads = 0
        self.cancelled = 0
        self.shutdown_called = False
        PageEngine.made.append(self)

    def init_preload(self, max_degrees=1):
        self.preloads += 1

    def cancel(self, *, window=True):
        self.cancelled += 1

    def shutdown(self):
        self.shutdown_called = True

    def process_feed(self, recipe, *, max_id=None, on_done=None,
                     on_error=None, **_kwargs):
        self.calls.append(max_id)
        if max_id is not None:
            self.older_calls.append(max_id)
            entry = self.older.pop(0) if self.older else ([], False, None)
        else:
            entry = self.queue.pop(0) if self.queue else ([], False, None)
        items, has_more, cursor = entry
        result = stages.FeedResult(
            items=list(items), next_page_max_id=cursor, has_more=has_more,
            scope_oldest_id=cursor, scope_items=list(items),
            score_map={post_id(status): 1.0 for status in items},
            kitchen_meta={'heat_steps': [], 'fire': {'ids': []}},
            logger=SimpleNamespace(record={'schema': 2, 'posts': []}),
            author_counts={}, instance_counts={})

        def deliver():
            on_done(result)
            return GLib.SOURCE_REMOVE
        GLib.idle_add(deliver)
        return 'gen'

    def refresh_candidates(self, recipe, *, candidates, visible_ids=(),
                           newest_scope_id=None, cursor=None, has_more=False,
                           on_done=None, on_error=None, **_kwargs):
        call = SimpleNamespace(
            candidates=candidates, visible_ids=tuple(visible_ids),
            newest_scope_id=newest_scope_id, cursor=cursor,
            has_more=has_more, on_done=on_done, on_error=on_error)
        self.refresh_calls.append(call)
        if self.hold:
            self.held.append(call)
        else:
            self.answer(call)
        return 'gen'

    def answer(self, call):
        if self.fail_refresh:
            self.fail_refresh = False
            call.on_error(RuntimeError('scope down'))
            return
        known = {post_id(status)
                 for status in call.candidates.ordered_statuses()}
        if self.raise_cap:
            call.candidates.cap = max(
                call.candidates.cap,
                len(call.candidates) + len(self.delta) + len(self.hidden))
        for status in self.delta + self.hidden:
            call.candidates.upsert(status, 'scope')
        items = list(self.order) if self.order is not None \
            else call.candidates.ordered_statuses()
        newest = call.newest_scope_id if self.newest is None else self.newest
        if self.deltas is None:
            deltas = {'scope': len(self.delta),
                      'new': sum(1 for status in self.delta
                                 if post_id(status) not in known),
                      'updated': 0}
        else:
            deltas = dict(self.deltas)
        result = stages.FeedResult(
            items=list(items), next_page_max_id=call.cursor,
            has_more=bool(call.has_more), scope_oldest_id=call.cursor,
            scope_items=list(self.delta),
            score_map={post_id(status): 1.0 for status in items},
            kitchen_meta={'heat_steps': [], 'fire': {'ids': []}},
            logger=SimpleNamespace(record={'schema': 2, 'posts': []}),
            author_counts={}, instance_counts={})
        call.on_done(RefreshResult(
            result=result, candidates=call.candidates,
            newest_scope_id=newest, deltas=deltas,
            candidate_count=len(call.candidates), cursor=call.cursor,
            has_more=bool(call.has_more)))

    def release(self, error=None):
        call = self.held.pop(0)
        if error is not None:
            call.on_error(error)
        else:
            self.answer(call)


account = {'id': '1', 'acct': 'me', 'instance': 'https://example.org'}
store = feedchefbuilder.storage_for(account)
client = Client()
window = Adw.Window(default_width=900, default_height=700)
window.present()


def open_page(recipe, engine, restore=False):
    feedchefpages.make_engine = lambda *_args, **_kwargs: engine
    page = feedchefpages.FeedChefTimelinePage(client, account, recipe,
                                              restore=restore)
    view = Adw.NavigationView()
    view.add(Adw.NavigationPage(title=recipe.meta.name, child=page))
    window.set_content(view)
    return page


def seed(recipe, posts, source=None, saved_at=None):
    page = SimpleNamespace(recipe=recipe, account=account)
    key = feedchefpages.CacheController._key(page)
    postcache.save(*key, {'posts': posts,
                          'source': source or {'cursor': '00001',
                                               'has_more': True}},
                   saved_at=saved_at)


def snapshot_of(recipe):
    page = SimpleNamespace(recipe=recipe, account=account)
    return postcache.load(*feedchefpages.CacheController._key(page))


def close(page):
    page.cache.close()
    page.refresh_ctl.close()
    window.set_content(None)
    pump(5)


def completions():
    return ([text for text in ANNOUNCE if text != 'Refreshing posts']
            + [toast.text for toast in TOASTS])


# --- WP2: restore identity, viewer state and the snapshot round-trip -------

recipe = default_recipe('Identity')
store.save_recipe(recipe)
seed(recipe, [post(2), post(1)], {'cursor': '00001', 'has_more': True,
                                  'newest_scope_id': '00002'})
engine = PageEngine()
page = open_page(recipe, engine, restore=True)
pump_until(lambda: ids(page) == ['00002', '00001'])
item = page.model.get_item(0)
pool_copy = [status for status in page.source.candidates.ordered_statuses()
             if post_id(status) == item.status_id][0]
check('a restored row and its candidate share one lifted payload '
      '(identity: %s)' % (item.raw is pool_copy,), item.raw is pool_copy)
item.status['favourited'] = True
item.status['favourites_count'] = 1
item.status['bookmarked'] = True
item.status['reblogged'] = True
item.status['reblogs_count'] = 1
item.translation = {'content': '<p>translated</p>',
                    'detected_source_language': 'de'}
item.emit('changed')
engine.hold = True
page.refresh()
engine.release()
pump_until(lambda: not page.model.loading)
same = page.model.get_item(0)
check('a favourite made after a restore survives the refresh',
      same is item and same.favourited is True
      and same.raw.get('favourites_count') == 1)
check('a bookmark and a boost made after a restore survive the refresh',
      same.bookmarked is True and same.reblogged is True)
check('a translation made after a restore survives the refresh',
      same.translation is not None)
page.cache.flush()
pump_until(lambda: not page.cache._writing)
saved = snapshot_of(recipe)
saved_post = [status for status in (saved or {}).get('posts', [])
              if post_id(status) == item.status_id]
check('the snapshot written after the refresh carries the engagement',
      bool(saved_post) and saved_post[0].get('favourited') is True
      and saved_post[0].get('bookmarked') is True
      and saved_post[0].get('reblogged') is True)
close(page)
page = open_page(recipe, engine, restore=True)
pump_until(lambda: ids(page) == ['00002', '00001'])
again = page.model.get_item(0)
check('reopening the snapshot round-trips the engagement',
      again.favourited is True and again.bookmarked is True
      and again.reblogged is True
      and again.raw.get('favourites_count') == 1)
close(page)

# A hidden candidate from the snapshot is lifted at the same boundary: when
# it resurfaces in a refresh, the row and the pool are one payload, so a
# favourite, a bookmark and a translation made then survive the next one.
recipe = default_recipe('Resurface')
store.save_recipe(recipe)
seed(recipe, [post(1)],
     {'cursor': '00001', 'has_more': True, 'newest_scope_id': '00001',
      'hidden_candidates': [{'status': post(5), 'origins': ['scope']}],
      'candidate_count': 2, 'overflow': False})
engine = PageEngine()
page = open_page(recipe, engine, restore=True)
pump_until(lambda: ids(page) == ['00001'])
hidden_pool = [status for status in
               page.source.candidates.ordered_statuses()
               if post_id(status) == '00005']
check('a restored hidden candidate is lifted with the visible posts (%r)'
      % (type(hidden_pool[0]).__name__ if hidden_pool else None,),
      bool(hidden_pool) and isinstance(hidden_pool[0], Status))
engine.hold = True
page.refresh()
engine.release()
pump_until(lambda: ids(page) == ['00001', '00005'])
surfaced = [item for item in page.model if item.status_id == '00005'][0]
surfaced_pool = [status for status in
                 page.source.candidates.ordered_statuses()
                 if post_id(status) == '00005'][0]
check('a hidden candidate that resurfaces shares its pool payload (%s)'
      % (surfaced.raw is surfaced_pool,), surfaced.raw is surfaced_pool)
surfaced.status['favourited'] = True
surfaced.status['bookmarked'] = True
surfaced.status['reblogged'] = True
surfaced.status['favourites_count'] = 1
surfaced.translation = {'content': '<p>translated</p>',
                        'detected_source_language': 'de'}
surfaced.emit('changed')
engine.hold = True
page.refresh()
engine.release()
pump_until(lambda: not page.model.loading)
kept = [item for item in page.model if item.status_id == '00005'][0]
check('the engagement and the translation made after it resurfaced '
      'survive the next refresh',
      kept is surfaced and kept.favourited is True
      and kept.bookmarked is True and kept.reblogged is True
      and kept.translation is not None)
page.cache.flush()
pump_until(lambda: not page.cache._writing)
saved = snapshot_of(recipe)
saved_post = [status for status in (saved or {}).get('posts', [])
              if post_id(status) == '00005']
check('the snapshot carries the resurfaced payload engaged',
      bool(saved_post) and saved_post[0].get('favourited') is True
      and saved_post[0].get('bookmarked') is True
      and saved_post[0].get('reblogged') is True)
close(page)


# --- WP1: 52 refreshes keep a full pool bounded and save again ------------

recipe = default_recipe('Bounded')
store.save_recipe(recipe)
first_page = [post(number) for number in range(961, 1001)]
engine = PageEngine(queue=[(first_page, True, '00961')])
page = open_page(recipe, engine)
pump_until(lambda: page.model.get_n_items() == 40)
history = [post(number) for number in range(1, 961)]
page.source.candidates.extend(history, 'scope')
source = page.source
engine.raise_cap = True
sizes, caps, evicted = [], [], []
next_new = 1001
first_saved = time.time()
for _round_no in range(1, 53):
    engine.delta = [post(next_new + offset) for offset in range(5)]
    next_new += 5
    visible = set(page._visible_wrapper_ids())
    engine.order = [status for status in source.candidates.ordered_statuses()
                    if post_id(status) in visible]
    before = set(post_id(status)
                 for status in source.candidates.ordered_statuses())
    page.refresh()
    pump_until(lambda: not page.model.loading)
    after = set(post_id(status)
                for status in source.candidates.ordered_statuses())
    sizes.append(len(source.candidates))
    caps.append(source.candidates.cap)
    evicted.extend(sorted(before - after, key=int))
    page.cache.flush()
    pump_until(lambda: not page.cache._writing)
final = snapshot_of(recipe)
check('52 page refreshes keep the pool at or under 1000 (max %d)'
      % max(sizes), max(sizes) <= candmod.DEFAULT_CAP
      and set(caps) == {candmod.DEFAULT_CAP})
check('the 40 visible rows survive every refresh',
      all(post_id(status) in source.candidates for status in first_page))
check('refreshes evict only hidden candidates (%d evicted)' % len(evicted),
      len(evicted) >= 52
      and all(value not in set(page._visible_wrapper_ids())
              for value in evicted))
check('the snapshot resumes: the last save is new (%r)'
      % ((final or {}).get('saved_at'),),
      final is not None and final['saved_at'] > first_saved
      and final['source']['candidate_count'] <= candmod.DEFAULT_CAP
      and final['source']['overflow'] is False)
close(page)


# --- WP1: a full-pool refresh keeps every applied row a candidate ---------

recipe = default_recipe('Pool Rows')
store.save_recipe(recipe)
engine = PageEngine(queue=[
    ([post(number) for number in range(1, 41)], True, '00001')])
page = open_page(recipe, engine)
pump_until(lambda: page.model.get_n_items() == 40)
page.cache.close()
page.source.candidates.extend(
    [post(number) for number in range(100, 1060)], 'scope')
engine.order = list(page.source.candidates.ordered_statuses())
engine.hold = True
page.refresh()
page.on_stream_update(post(5000))
emitted = stages.FeedResult(
    items=[post(6000)], next_page_max_id='00001', has_more=True,
    scope_oldest_id='00001', scope_items=[post(6000)],
    score_map={'6000': 1.0},
    kitchen_meta={'heat_steps': [], 'fire': {'ids': []}},
    logger=SimpleNamespace(record={'schema': 2, 'posts': []}),
    author_counts={}, instance_counts={})
page.source.commit_window(page.source.window_epoch, emitted, 1)
engine.release()
pump_until(lambda: not page.model.loading)
rows = ids(page)
pool = {post_id(status) for status in
        page.source.candidates.ordered_statuses()}
check('a held full-pool refresh keeps every applied stream/window row a '
      'candidate (%d rows, %d pool, missing %r)'
      % (len(rows), len(pool),
         [sid for sid in rows if sid not in pool][:3]),
      len(rows) == 1002 and len(pool) == 1002
      and all(sid in pool for sid in rows))
engine.order = None
page.refresh()
pump_until(lambda: not page.model.loading)
rows2 = ids(page)
pool2 = {post_id(status) for status in
         page.source.candidates.ordered_statuses()}
check('the second empty refresh loses no applied row (lost %r)'
      % ([sid for sid in rows if sid not in set(rows2)][:3],),
      set(rows) <= set(rows2) and all(sid in pool2 for sid in rows2))
close(page)


# --- WP2: a stream mutation during a refresh wins -------------------------

recipe = default_recipe('Race')
store.save_recipe(recipe)
page = open_page(recipe, PageEngine(queue=[
    ([post(number) for number in range(5, 0, -1)], True, '00001')]))
pump_until(lambda: page.model.get_n_items() == 5)
page.cache.close()
engine = PageEngine.made[-1]
engine.hold = True
page.load_older = lambda: None          # a scroll edge must not supersede
page.refresh()
page.on_stream_delete('00003')
page.on_stream_update(post(50))
page.on_stream_status_update(post(2, content='edited'))
engine.order = [post(number) for number in range(5, 0, -1)]
engine.release()
pump_until(lambda: not page.model.loading)
rows = ids(page)
content = [item.content for item in page.model if item.status_id == '00002']
check('a refresh that was out does not resurrect a deleted post (%r)'
      % rows, '00003' not in rows)
check('a stream insert that landed during the refresh stays (%r)' % rows,
      '00050' in rows)
check('a stream edit that landed during the refresh stays applied',
      bool(content) and 'edited' in content[0])
pool = {post_id(status): status
        for status in page.source.candidates.ordered_statuses()}
check('the pool agrees with the model after the replay',
      '00003' not in pool and '00050' in pool
      and 'edited' in (pool.get('00002', {}).get('content') or ''))
record = page.source.last_audit
reconciled = (record or {}).get('reconciliation') or {}
check('the accepted record carries the stream delta it was reconciled '
      'with (%r)' % (reconciled,),
      reconciled.get('deleted') == ['00003']
      and reconciled.get('inserted') == ['00050']
      and reconciled.get('edited') == ['00002'])
check('the Kitchen Report reads the same reconciliation on the last audit',
      page.source.cook_audits()[-1].get('reconciliation') == reconciled)
engine.order = None
page.refresh()
pump_until(lambda: not page.model.loading)
rows = ids(page)
check('a second refresh keeps the reconciled state (%r)' % rows,
      '00003' not in rows and '00050' in rows)
close(page)


# --- WP2: a held window emission commits no paging until it lands ---------

recipe = default_recipe('Window')
store.save_recipe(recipe)
engine = PageEngine(
    queue=[([post(number) for number in range(100, 120)], True, '00100')],
    older=[([post(number) for number in range(60, 80)], True, '00060')])
page = open_page(recipe, engine)
pump_until(lambda: page.model.get_n_items() == 20)
page.cache.close()
page._scrolled.get_vadjustment().set_value(200.0)
pump(3)
held = [post(number) for number in range(60, 80)]
emission = stages.FeedResult(
    items=list(held), next_page_max_id='00060', has_more=True,
    scope_oldest_id='00060', scope_items=list(held),
    score_map={post_id(status): 1.0 for status in held},
    kitchen_meta={'heat_steps': [], 'fire': {'ids': []}},
    logger=SimpleNamespace(record=None), author_counts={},
    instance_counts={})
token = page.source._window_token = object()
page.source._window_running = True
page.source._on_window_page(token, emission, 1)
pump(5)
check('a held window emission is behind the pill and not shown',
      page.window_ctl.pending is not None
      and not any(post_id(status) in ids(page) for status in held))
check('a held window emission does not advance the committed cursor (%r)'
      % page.source.cursor, page.source.cursor == '00100')
engine.hold = True
engine.fail_refresh = True
page.refresh()
engine.release()
pump_until(lambda: not page.model.loading)
check('a failed refresh drops the held emission (%r)'
      % (page.window_ctl.pending,), page.window_ctl.pending is None)
check('a failed refresh keeps the committed cursor, with no gap (%r)'
      % page.source.cursor, page.source.cursor == '00100')
page.model.exhausted = False
page.load_older()
pump_until(lambda: page.model.get_n_items() == 40)
rows = ids(page)
check('paging on refetches the never-applied rows from the committed '
      'cursor (%r, shown %d/20)'
      % (engine.older_calls[-1:] or None,
         sum(1 for status in held if post_id(status) in rows)),
      engine.older_calls[-1:] == ['00100']
      and all(post_id(status) in rows for status in held))
close(page)


# --- WP5: an automatic stale-cache recomposition is quiet -----------------

recipe = default_recipe('Quiet')
store.save_recipe(recipe)
seed(recipe, [post(1)], {'cursor': '00001', 'has_more': True},
     saved_at=time.time() - 3600)
engine = PageEngine()
TOASTS.clear()
ANNOUNCE.clear()
page = open_page(recipe, engine, restore=True)
pump_until(lambda: ids(page) == ['00001'])
pump_until(lambda: bool(engine.refresh_calls))
pump(40)
check('a one-hour-old snapshot opens with no unsolicited announcement or '
      'toast (announcements=%r toasts=%r)'
      % (ANNOUNCE, [toast.text for toast in TOASTS]),
      ANNOUNCE == [] and TOASTS == [])
check('the stale restore did recompose (requests %d)'
      % len(engine.refresh_calls), len(engine.refresh_calls) == 1)
close(page)


# --- WP5: the completion count is the delta, not the visible diff ---------

recipe = default_recipe('Count')
store.save_recipe(recipe)
page = open_page(recipe, PageEngine(queue=[
    ([post(2), post(1)], True, '00001')]))
pump_until(lambda: page.model.get_n_items() == 2)
page.cache.close()
engine = PageEngine.made[-1]
retained = post(5)
page.source.candidates.upsert(retained, 'scope')
engine.hold = True
engine.order = [retained, post(1)]
engine.deltas = {'scope': 0, 'new': 0, 'updated': 0}
TOASTS.clear()
ANNOUNCE.clear()
page.refresh()
engine.release()
pump_until(lambda: ids(page) == ['00005', '00001'])
pump(10)
check('a resurfaced retained post is not counted as new (%r)'
      % (completions(),), completions() == ['No new posts'])
close(page)


window.destroy()
pump()
release_widgets(globals())

# --- E: the completed window backfill survives a snapshot and a restore --
# Source-level: the cook-session snapshot the cache writes carries the
# window completion, so an app restart does not fetch past the cutoff again.

from src.feedchefsource import FeedChefSource


class DoneEngine:
    """An engine that only records the window starts a source asks for."""

    def __init__(self):
        self.start_calls = []

    def init_preload(self, max_degrees=1):
        pass

    def cancel(self, *, window=True):
        pass

    def shutdown(self):
        pass

    def start_window(self, recipe, **kwargs):
        self.start_calls.append(kwargs)
        return 'generation'


done_recipe = default_recipe('Done')
done_recipe.pantry.time_window_hours = 8


def cooked_source(engine, recipe):
    """A source with a cursor and a result ``_keep_audit`` can read."""
    source = FeedChefSource(engine, recipe)
    source._cursor = '100'
    result = SimpleNamespace(has_more=True, scope_items=[], hashtag_posts=[],
                             more_like_this=[], items=[], score_map={},
                             kitchen_meta={'heat_steps': [],
                                           'fire': {'ids': []}},
                             logger=SimpleNamespace(record=None),
                             author_counts={}, instance_counts={})
    return source, result


live = FeedChefSource(DoneEngine(), done_recipe)
live._cursor = '100'
live.candidates.extend([post(2), post(1)], 'scope')
_empty = SimpleNamespace(has_more=True, scope_items=[], hashtag_posts=[],
                         more_like_this=[], items=[], score_map={},
                         kitchen_meta={'heat_steps': [],
                                       'fire': {'ids': []}},
                         logger=SimpleNamespace(record=None),
                         author_counts={}, instance_counts={})
live._maybe_start_window(
    SimpleNamespace(recipe=done_recipe, tag=None, cook_id='c',
                    page_index=0), _empty)
live._window_running = True
live._on_window_done(
    live._window_token,
    SimpleNamespace(stopped_reason='hit_cutoff', complete=True,
                    cursor='50', has_more=True), False)
snapshot = live.snapshot_state()
fresh = FeedChefSource(DoneEngine(), done_recipe)
fresh.restore_state(snapshot)
check('a restored list carries the completed window (%r, %r)'
      % (fresh._window_complete, fresh._window_complete_key),
      fresh._window_complete is True
      and fresh._window_complete_key == (done_recipe.id,
                                         done_recipe.pantry
                                         .time_window_hours))
fresh._window_running = False
fresh._last_window_start = time.monotonic() - 10
before = len(fresh.engine.start_calls)
fresh._maybe_start_window(
    SimpleNamespace(recipe=done_recipe, tag=None, cook_id='r',
                    page_index=0), _empty)
check('a restored list does not fetch past the cutoff again (%d)'
      % (len(fresh.engine.start_calls) - before),
      len(fresh.engine.start_calls) - before == 0)
edited = default_recipe('Done Later')
edited.pantry.time_window_hours = 12
fresh._window_running = False
fresh._last_window_start = time.monotonic() - 10
fresh._maybe_start_window(
    SimpleNamespace(recipe=edited, tag=None, cook_id='r2', page_index=0),
    _empty)
check('a restored list whose window changed starts the backfill (%d)'
      % len(fresh.engine.start_calls),
      len(fresh.engine.start_calls) == 1
      and fresh._window_complete is False)
for label, snapshot in (('a snapshot without the keys',
                         {'cursor': '1', 'cook_id': 'old'}),
                        ('a malformed key',
                         {'cursor': '1', 'cook_id': 'old',
                          'window_complete': True,
                          'window_complete_key': 'not-a-key'})):
    bare = FeedChefSource(DoneEngine(), done_recipe)
    bare.restore_state(snapshot)
    check('%s restores an unfinished window, not an error (%r)'
          % (label, bare._window_complete), bare._window_complete is False)

release_widgets(globals())
if failures:
    print('%d failed' % len(failures))
sys.exit(1 if failures else 0)
