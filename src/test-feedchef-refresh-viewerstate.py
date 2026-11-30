#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The live ingest and feedback paths of a Feed Chef refresh (N13, N14, N19).

A page over a stub engine. Every payload a row is built from at a live
ingest boundary (fresh cook, older page, stream insert, peek merge and a
boost carousel card) is the candidate pool's own object, so a favourite, a
bookmark, a boost and a translation made on the row survive an empty
refresh and the row keeps its identity. Two overlapping refreshes keep the
filling time window, whose held emission still commits atomically. A failed
stale-cache recomposition says nothing, while a manual failure still offers
Try Again. Exits 77 (skip) without a display.
"""

import os
import sys
import threading
import time
from types import SimpleNamespace

# Never the user's real dconf, data or cache.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from src.testkit.feedchefkit import (  # noqa: E402
    Client, bootstrap, check, failures, ids, install_ui_stubs, pump,
    pump_until, register_app, release_widgets)

_TMP = bootstrap('babble-feedchef-refresh-viewer-')

from gi.repository import Adw, GLib  # noqa: E402

from src import (feedback, feedchefbuilder, feedchefpages,  # noqa: E402
                  homefilters, postcache)
from src.feedchef import candidates as candmod  # noqa: E402
from src.feedchef import decisionlog, stages  # noqa: E402
from src.feedchef import storage as storagemod  # noqa: E402
from src.feedchef.engine import FeedEngine  # noqa: E402
from src.feedchef.recipe import default_recipe  # noqa: E402
from src.feedchef.refresh import RefreshResult  # noqa: E402
from src.feedchefpeek import PeekResult  # noqa: E402
from src.feedchefsource import FeedChefSource  # noqa: E402
from src.timelinedata import BoostCarouselItem  # noqa: E402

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


def boost(wrapper, inner):
    return {'id': '%05d' % wrapper, 'created_at': NOW, 'content': '',
            'account': {'id': 'boost%05d' % wrapper,
                        'acct': 'boost%05d' % wrapper,
                        'url': 'https://ex.test/@boost%05d' % wrapper},
            'reblog': inner, 'reblogs_count': 0}


def post_id(status):
    return str(status.get('id') or '')


def emission(items, cursor='00001'):
    items = list(items)
    return stages.FeedResult(
        items=items, next_page_max_id=cursor, has_more=True,
        scope_oldest_id=cursor, scope_items=items,
        score_map={post_id(status): 1.0 for status in items},
        kitchen_meta={'heat_steps': [], 'fire': {'ids': []}},
        logger=SimpleNamespace(record=None), author_counts={},
        instance_counts={})


class FakeWindow:
    """What the page's source keeps as the engine's filling fetch."""

    def __init__(self):
        self.cancel = threading.Event()


class LiveEngine:
    """A cook, a held recomposition and a window the test drives by hand."""

    made = []

    def __init__(self, queue=(), older=()):
        self.queue = list(queue)
        self.older = list(older)
        self.older_calls = []
        self.refresh_calls = []
        self.held = []
        self.hold = True
        self.first_held = False
        self.order = None
        self.deltas = None
        self.fail_refresh = False
        self.cancelled = 0
        self.cancelled_window = []
        self.window = None
        self.window_calls = []
        self.window_page = None
        LiveEngine.made.append(self)

    def init_preload(self):
        pass

    def shutdown(self):
        pass

    def cancel(self, *, window=True):
        self.cancelled += 1
        self.cancelled_window.append(window)
        if window and self.window is not None:
            self.window.cancel.set()

    def process_feed(self, recipe, *, max_id=None, on_done=None,
                     on_error=None, **_kwargs):
        if self.first_held:
            return 'held-first-page'
        if max_id is not None:
            self.older_calls.append(max_id)
            entry = self.older.pop(0) if self.older else ([], False, None)
        else:
            entry = self.queue.pop(0) if self.queue else ([], False, None)
        items, has_more, cursor = entry
        result = emission(items, cursor or '00001')
        result.has_more = has_more

        def deliver():
            on_done(result)
            return GLib.SOURCE_REMOVE
        GLib.idle_add(deliver)
        return 'gen'

    def start_window(self, recipe, *, cursor=None, on_page=None,
                     on_error=None, on_done=None, **_kwargs):
        self.window_calls.append(cursor)
        self.window = FakeWindow()
        self.window_page = on_page
        return 'window'

    def emit(self, items, cursor):
        """One window emission, as the real engine delivers it."""
        self.window_page(emission(items, cursor), 1)

    def refresh_candidates(self, recipe, *, candidates, visible_ids=(),
                           newest_scope_id=None, cursor=None, has_more=False,
                           on_done=None, on_error=None, **_kwargs):
        call = SimpleNamespace(
            candidates=candidates, cursor=cursor, has_more=has_more,
            on_done=on_done, on_error=on_error)
        self.refresh_calls.append(call)
        if self.hold:
            self.held.append(call)
        else:
            GLib.idle_add(lambda: self.answer(call) or GLib.SOURCE_REMOVE)
        return 'gen'

    def release(self, index=0, error=None):
        call = self.held.pop(index)
        if error is not None:
            call.on_error(error)
            return
        self.answer(call)

    def answer(self, call):
        if self.fail_refresh:
            self.fail_refresh = False
            call.on_error(RuntimeError('scope down'))
            return
        items = list(self.order) if self.order is not None \
            else call.candidates.ordered_statuses()
        result = stages.FeedResult(
            items=items, next_page_max_id=call.cursor,
            has_more=bool(call.has_more), scope_oldest_id=call.cursor,
            scope_items=list(items),
            score_map={post_id(status): 1.0 for status in items},
            kitchen_meta={'heat_steps': [], 'fire': {'ids': []}},
            logger=SimpleNamespace(record={'schema': 2, 'posts': []}),
            author_counts={}, instance_counts={})
        deltas = self.deltas or {'scope': 0, 'new': 0, 'updated': 0}
        call.on_done(RefreshResult(
            result=result, candidates=call.candidates,
            newest_scope_id=None, deltas=dict(deltas),
            candidate_count=len(call.candidates), cursor=call.cursor,
            has_more=bool(call.has_more)))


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


def close(page):
    page.cache.close()
    page.refresh_ctl.close()
    window.set_content(None)
    pump(5)


def pool_of(page):
    return {post_id(status): status
            for status in page.source.candidates.ordered_statuses()}


def engage(row):
    """A favourite, a bookmark, a boost and a translation on *row*."""
    row.status['favourited'] = True
    row.status['favourites_count'] = 1
    row.status['bookmarked'] = True
    row.status['reblogged'] = True
    row.status['reblogs_count'] = 1
    row.translation = {'content': '<p>traduzido</p>',
                       'detected_source_language': 'de'}
    row.emit('changed')


def kept(row, same):
    return (row is same and row.favourited is True
            and row.bookmarked is True and row.reblogged is True
            and row.raw.get('favourites_count') == 1
            and row.raw.get('reblogs_count') == 1
            and row.translation is not None)


def refresh(page, engine):
    engine.order = None
    page.refresh()
    pump_until(lambda: bool(engine.held), seconds=5)
    engine.release()
    pump_until(lambda: not page.model.loading, seconds=5)


# --- N13: a fresh cook's row is the pool's payload -------------------------

recipe = default_recipe('Fresh')
store.save_recipe(recipe)
engine = LiveEngine(queue=[([post(2), post(1)], True, '00001')])
page = open_page(recipe, engine)
pump_until(lambda: page.model.get_n_items() == 2)
row = page.model.get_item(0)
pool = pool_of(page)
check('N13 fresh cook: the row and its candidate are one payload (%s)'
      % (row.raw is pool.get('00002'),), row.raw is pool.get('00002'))
engage(row)
check('N13 fresh cook: the pool sees the engagement (%r)'
      % (pool.get('00002').get('favourited'),),
      pool.get('00002').get('favourited') is True
      and pool.get('00002').get('bookmarked') is True)
refresh(page, engine)
after = [item for item in page.model if item.status_id == '00002'][0]
check('N13 fresh cook: the engagement and translation survive a refresh',
      kept(after, row) and after.raw is pool_of(page).get('00002'))
close(page)

# --- N13: an older page's row is the pool's payload -----------------------

engine = LiveEngine(
    queue=[([post(number) for number in range(20, 40)], True, '00020')],
    older=[([post(number) for number in range(1, 10)], True, '00001')])
page = open_page(recipe, engine)
pump_until(lambda: page.model.get_n_items() == 20)
page.model.exhausted = False
page.load_older()
pump_until(lambda: page.model.get_n_items() == 29)
older_row = [item for item in page.model if item.status_id == '00005'][0]
pool = pool_of(page)
check('N13 older page: the row and its candidate are one payload (%s)'
      % (older_row.raw is pool.get('00005'),),
      older_row.raw is pool.get('00005'))
engage(older_row)
refresh(page, engine)
after = [item for item in page.model if item.status_id == '00005'][0]
check('N13 older page: the engagement and translation survive a refresh',
      kept(after, older_row)
      and after.raw is pool_of(page).get('00005'))
close(page)

# --- N13: a stream insert's row is the pool's payload ---------------------

engine = LiveEngine(queue=[([post(1)], True, '00001')])
page = open_page(recipe, engine)
pump_until(lambda: page.model.get_n_items() == 1)
page.on_stream_update(post(50))
pump_until(lambda: any(item.status_id == '00050' for item in page.model))
inserted = [item for item in page.model if item.status_id == '00050'][0]
pool = pool_of(page)
check('N13 stream insert: the row and its candidate are one payload (%s)'
      % (inserted.raw is pool.get('00050'),),
      inserted.raw is pool.get('00050'))
engage(inserted)
refresh(page, engine)
after = [item for item in page.model if item.status_id == '00050'][0]
check('N13 stream insert: the engagement and translation survive a refresh',
      kept(after, inserted) and after.raw is pool_of(page).get('00050'))
close(page)

# --- N13: a merged peek's row is the pool's payload -----------------------

engine = LiveEngine(queue=[([post(1)], True, '00001')])
page = open_page(recipe, engine)
pump_until(lambda: page.model.get_n_items() == 1)
page.source.peeked = PeekResult(
    items=[post(70)], scores={'00070': 9.0}, relevance={}, counts={},
    servers={}, fire_ids=set(), logger=SimpleNamespace(record=None),
    rev=page.source._rev, order=['00070'])
page.peek.insert_peeked()
pump_until(lambda: any(item.status_id == '00070' for item in page.model))
peeked = [item for item in page.model if item.status_id == '00070'][0]
pool = pool_of(page)
check('N13 peek merge: the row and its candidate are one payload (%s)'
      % (peeked.raw is pool.get('00070'),),
      peeked.raw is pool.get('00070'))
engage(peeked)
refresh(page, engine)
after = [item for item in page.model if item.status_id == '00070'][0]
check('N13 peek merge: the engagement and translation survive a refresh',
      kept(after, peeked) and after.raw is pool_of(page).get('00070'))
close(page)

# --- N13: a carousel card's payload is the pool's -------------------------

engine = LiveEngine()
grouped = [post(number) for number in range(100, 108)]
grouped += [boost(number, post(number + 200))
            for number in range(200, 205)]
engine.queue = [(grouped, True, '00100')]
recipe_boosts = default_recipe('Boosts')
store.save_recipe(recipe_boosts)
page = open_page(recipe_boosts, engine)
page.model.group_boosts_enabled = True
pump_until(lambda: page.model.get_n_items() > 0)
pump_until(lambda: any(isinstance(item, BoostCarouselItem)
                       for item in page.model))
carousel = [item for item in page.model
            if isinstance(item, BoostCarouselItem)][0]
pool = pool_of(page)
wrappers = [status for status in pool.values() if status.get('reblog')]
check('N13 carousel: every card is a pool wrapper\'s own post (%d of %d)'
      % (sum(1 for card in carousel.boosts
             if any(wrapper.get('reblog') is card for wrapper in wrappers)),
         len(carousel.boosts)),
      carousel.boosts and all(
          any(wrapper.get('reblog') is card for wrapper in wrappers)
          for card in carousel.boosts))
card = carousel.boosts[0]
card['favourited'] = True
card['favourites_count'] = 1
card['bookmarked'] = True
carousel.translation = {'content': '<p>traduzido</p>'}
carousel.emit('changed')
refresh(page, engine)
carousel_after = [item for item in page.model
                  if isinstance(item, BoostCarouselItem)][0]
kept_card = [boost_ for boost_ in carousel_after.boosts
             if boost_['id'] == card['id']][0]
check('N13 carousel: the card keeps its engagement and the row its '
      'translation (%r / %r)'
      % (kept_card.get('favourited'), carousel_after.translation),
      carousel_after is carousel and kept_card is card
      and kept_card.get('favourited') is True
      and kept_card.get('bookmarked') is True
      and kept_card.get('favourites_count') == 1
      and carousel_after.translation is not None)

# N21: a stream edit of a card lands on the pool wrapper's own reblog.
page.on_stream_status_update(
    post(int(card['id']), content='edited-live'))
carousel_now = [item for item in page.model
                if isinstance(item, BoostCarouselItem)][0]
card = [boost_ for boost_ in carousel_now.boosts
        if boost_['id'] == card['id']][0]
pool_wrappers = [status for status in pool_of(page).values()
                 if status.get('reblog')
                 and str(status['reblog'].get('id') or '') == card['id']]
check('N21 an edited card is the pool wrapper\'s own reblog (%r)'
      % (bool(pool_wrappers),),
      bool(pool_wrappers) and pool_wrappers[0]['reblog'] is card
      and 'edited-live' in (card.get('content') or ''))
order = [boost_['id'] for boost_ in carousel_now.boosts]
card['favourited'] = True
card['favourites_count'] = 1
card['bookmarked'] = True
carousel_now.translation = {'content': '<p>traduzido</p>'}
carousel_now.emit('changed')
refresh(page, engine)
carousel_end = [item for item in page.model
                if isinstance(item, BoostCarouselItem)][0]
card_end = [boost_ for boost_ in carousel_end.boosts
            if boost_['id'] == card['id']][0]
check('N21 the edited card keeps its engagement and the row its translation '
      '(%r / %r)' % (card_end.get('favourited'), carousel_end.translation),
      carousel_end is carousel_now and card_end is card
      and card_end.get('favourited') is True
      and card_end.get('bookmarked') is True
      and card_end.get('favourites_count') == 1
      and [boost_['id'] for boost_ in carousel_end.boosts] == order
      and carousel_end.translation is not None)
close(page)

# --- N20: a stream held for the first page lands on the pool payload ------

recipe_held = default_recipe('Held Stream')
store.save_recipe(recipe_held)
engine = LiveEngine()
engine.first_held = True
page = open_page(recipe_held, engine)
pump_until(lambda: page.model.loading, seconds=5)
page.on_stream_update(post(60))
pump_until(lambda: bool(page._first_stream), seconds=5)
pool = pool_of(page)
check('N20 first-page hold: the held post is a candidate (%r)'
      % (type(pool.get('00060')).__name__,), '00060' in pool)
page.model.loading = False
page._flush_first_stream()
pump_until(lambda: any(item.status_id == '00060' for item in page.model))
row = [item for item in page.model if item.status_id == '00060'][0]
check('N20 first-page hold: the landed row is the pool payload (%s)'
      % (row.raw is pool_of(page).get('00060'),),
      row.raw is pool_of(page).get('00060'))
check('N23 first-page hold: the landed id is in the visible set (%r)'
      % ('00060' in page.source.visible_ids,),
      '00060' in page.source.visible_ids)
for number in range(1000, 2000):
    page.source.remember_candidate(post(number))
page.source.remember_candidate(post(3000))
check('N23 first-page hold: a fill to the cap then a stream insert keeps the '
      'landed candidate (%r)'
      % ('00060' in page.source.candidates,),
      '00060' in page.source.candidates
      and '00060' in page.source.visible_ids)
engage(row)
refresh(page, engine)
after = [item for item in page.model if item.status_id == '00060'][0]
check('N20 first-page hold: the engagement and translation survive a '
      'refresh', kept(after, row) and after.raw is pool_of(page).get('00060'))
close(page)

# --- N20: a stream queued for the reply filter lands on the pool payload --

recipe_queue = default_recipe('Queued Stream')
store.save_recipe(recipe_queue)
engine = LiveEngine(queue=[([post(1)], True, '00001')])
page = open_page(recipe_queue, engine)
pump_until(lambda: page.model.get_n_items() == 1)
page._hide_replies_non_follows = True
reply = dict(post(80), in_reply_to_id='00001')
real_ask = homefilters.ask_relationships
pending = []
homefilters.ask_relationships = lambda client, ids, on_done, **_kwargs: (
    pending.append((ids, on_done)))
try:
    page.on_stream_update(reply)
finally:
    homefilters.ask_relationships = real_ask
check('N20 reply-filter queue: the post waits for the lookup (%r)'
      % (bool(pending),), bool(pending))
# The lookup answers after ``on_stream_update`` returned: the landing is
# the queue's, not the immediate insert's (N20).
ids_, answer = pending.pop(0)
answer([{'id': author, 'following': True} for author in ids_], True)
pump_until(lambda: any(item.status_id == '00080' for item in page.model))
row = [item for item in page.model if item.status_id == '00080'][0]
check('N20 reply-filter queue: the landed row is the pool payload (%s)'
      % (row.raw is pool_of(page).get('00080'),),
      row.raw is pool_of(page).get('00080'))
check('N23 reply-filter queue: the landed id is in the visible set (%r)'
      % ('00080' in page.source.visible_ids,),
      '00080' in page.source.visible_ids)
for number in range(4000, 5000):
    page.source.remember_candidate(post(number))
page.source.remember_candidate(post(6000))
check('N23 reply-filter queue: a fill to the cap then a stream insert keeps '
      'the landed candidate (%r)'
      % ('00080' in page.source.candidates,),
      '00080' in page.source.candidates
      and '00080' in page.source.visible_ids)
engage(row)
refresh(page, engine)
after = [item for item in page.model if item.status_id == '00080'][0]
check('N20 reply-filter queue: the engagement and translation survive a '
      'refresh', kept(after, row) and after.raw is pool_of(page).get('00080'))
close(page)

# --- N22: hashtag marks persist across the cache --------------------------

recipe_marks = default_recipe('Marks')
store.save_recipe(recipe_marks)
engine = LiveEngine(queue=[([post(1)], True, '00001')])
page = open_page(recipe_marks, engine)
pump_until(lambda: page.model.get_n_items() == 1)
page.source.hashtag_marks = {'gnome': None}
page.source.newest_scope_id = '200'
page.cache.flush()
pump_until(lambda: not page.cache._writing, seconds=5)
key = feedchefpages.CacheController._key(page)
first = postcache.load(*key) or {}
check('N22 a snapshot keeps an explicit None mark (%r)'
      % ((first.get('source') or {}).get('hashtag_marks'),),
      (first.get('source') or {}).get('hashtag_marks') == {'gnome': None})
page.source.hashtag_marks = {'gnome': '800'}
page.cache.flush()
pump_until(lambda: not page.cache._writing, seconds=5)
second = postcache.load(*key) or {}
check('N22 a mark-only change is written (%r)'
      % ((second.get('source') or {}).get('hashtag_marks'),),
      (second.get('source') or {}).get('hashtag_marks') == {'gnome': '800'})
close(page)
page = open_page(recipe_marks, LiveEngine(), restore=True)
pump_until(lambda: page.model.get_n_items() == 1, seconds=5)
check('N22 a reopened list keeps the restored marks (%r)'
      % (page.source.hashtag_marks,),
      page.source.hashtag_marks == {'gnome': '800'}
      and page.source.newest_scope_id == '200')
close(page)

# N22: a damaged marks map is refused before anything changes; an older
# snapshot without the field restores as before.
marks_engine = LiveEngine()
marked = FeedChefSource(marks_engine, default_recipe('Marks state'))
marked.window_listener = None
marked.candidates.extend([post(1)], 'scope')
marked.visible_ids = {'1'}
marked.hashtag_marks = {'gnome': None, 'python': '800'}
marked.newest_scope_id = '200'
marks_state = marked.snapshot_state({'1'})
other = FeedChefSource(LiveEngine(), default_recipe('Marks state'))
other.window_listener = None
other.restore_state(marks_state, visible_statuses=[post(1)])
check('N22 a snapshot round-trips None and string marks (%r)'
      % (other.hashtag_marks,),
      other.hashtag_marks == {'gnome': None, 'python': '800'}
      and other.newest_scope_id == '200')
without = dict(marks_state)
without.pop('hashtag_marks')
older = FeedChefSource(LiveEngine(), default_recipe('Marks state'))
older.window_listener = None
older.restore_state(without, visible_statuses=[post(1)])
check('N22 a snapshot without marks restores as before (%r)'
      % (older.hashtag_marks,), older.hashtag_marks == {})
before = (other.hashtag_marks, other.newest_scope_id, other.cursor)
refused = []
for damaged in ({'gnome': object()}, {'': '1'}, []):
    try:
        other.restore_state(dict(marks_state, hashtag_marks=damaged),
                            visible_statuses=[post(1)])
    except candmod.CandidateError:
        refused.append(True)
check('N22 a damaged mark is refused atomically (%d refused, %r)'
      % (len(refused), (other.hashtag_marks, other.newest_scope_id)),
      len(refused) == 3
      and (other.hashtag_marks, other.newest_scope_id, other.cursor) == before)
recorded = []
resume_engine = FeedEngine(
    account_key='acct#marks-resume', self_account_id='me',
    fetch_scope=lambda max_id, count: [],
    fetch_newer_scope=lambda min_id, count: [],
    fetch_newer_hashtag=lambda tag, min_id, count: (
        recorded.append(min_id)
        or [post(number) for number in range(1, 41)]),
    ui_idle=lambda callback: callback())
resume_engine.audit = False
resume_engine.persist_log = False
recipe_resume = default_recipe('Marks resume')
recipe_resume.pantry.hashtags_include = ['gnome']
resumed = FeedChefSource(resume_engine, recipe_resume)
resumed.window_listener = None
resumed.restore_state(marks_state, visible_statuses=[post(1)])
result = resume_engine.refresh_candidates_sync(
    recipe_resume, candidates=resumed.candidates,
    newest_scope_id=resumed.newest_scope_id, count=40,
    hashtag_marks=dict(resumed.hashtag_marks))
check('N22 a reopened list resumes its tag from the restored None mark '
      '(%r)' % (recorded[:1],),
      recorded[:1] == [None]
      and '00001' in {str(status.get('id') or '')
                      for status in result.candidates.ordered_statuses()})
resume_engine.shutdown()

# --- N24: two carousel cards of one post stay separate and canonical ------

engine = LiveEngine()
items = [post(number) for number in range(100, 112)]
items += [boost(200, post(400)), boost(201, post(400)),
          boost(202, post(401)), boost(203, post(402))]
engine.queue = [(items, True, '00100')]
recipe_dup = default_recipe('Duplicate inner')
store.save_recipe(recipe_dup)
page = open_page(recipe_dup, engine)
page.model.group_boosts_enabled = True
page.model.dedupe_boosts_enabled = False
pump_until(lambda: any(isinstance(item, BoostCarouselItem)
                       for item in page.model))
page.on_stream_status_update(post(400, content='edited-live'))
carousel = [item for item in page.model
            if isinstance(item, BoostCarouselItem)][0]
pool = pool_of(page)
check('N24 an edit binds both cards of one post to a pool wrapper (%r)'
      % ([any(status.get('reblog') is card for status in pool.values())
          for card in carousel.boosts],),
      all(any(status.get('reblog') is card for status in pool.values())
          for card in carousel.boosts))
order = [card['id'] for card in carousel.boosts]
cards = [card for card in carousel.boosts if card['id'] == '00400']
card = cards[-1]
card['favourited'] = True
card['favourites_count'] = 1
card['bookmarked'] = True
carousel.translation = {'content': '<p>traduzido</p>'}
carousel.emit('changed')
refresh(page, engine)
carousel = [item for item in page.model
            if isinstance(item, BoostCarouselItem)][0]
after_cards = [c for c in carousel.boosts if c['id'] == '00400']
check('N24 the second card of a duplicated post keeps its own engagement '
      '(%r)'
      % ([c.get('favourited') for c in after_cards],),
      [c['id'] for c in carousel.boosts] == order
      and len(after_cards) == 2
      and any(c is card for c in after_cards)
      and [c.get('favourited') for c in after_cards] == [False, True]
      and after_cards[1].get('favourites_count') == 1
      and after_cards[1].get('bookmarked') is True
      and carousel.translation is not None)
close(page)

# --- N14: a superseding refresh keeps the filling window ------------------

recipe_window = default_recipe('Window Double')
recipe_window.pantry.time_window_hours = 12
store.save_recipe(recipe_window)
engine = LiveEngine(queue=[([post(number) for number in range(1, 41)],
                            True, '00001')])
page = open_page(recipe_window, engine)
pump_until(lambda: page.model.get_n_items() == 40)
pump_until(lambda: engine.window is not None, seconds=5)
live = engine.window
page.refresh()
pump_until(lambda: len(engine.held) == 1, seconds=5)
page.refresh()
pump_until(lambda: len(engine.held) == 2, seconds=5)
check('N14 a second refresh does not cancel the filling window (%r %r)'
      % (live.cancel.is_set(), engine.cancelled_window),
      not live.cancel.is_set() and engine.cancelled_window == [False]
      and engine.window is live)
# An emission that lands while the newer refresh is out is held behind the
# pill, and commits atomically once the refresh is applied.
page._scrolled.get_vadjustment().set_value(200.0)
pump(5)
engine.emit([post(90)] + [post(number) for number in range(1, 41)],
            '00090')
pump(5)
check('N14 the emission is held while the refresh is out (%r)'
      % (page.window_ctl.pending is not None,),
      page.window_ctl.pending is not None)
engine.release(index=1)
pump_until(lambda: not page.model.loading, seconds=5)
check('N14 the superseded refresh commits nothing and the window stays '
      'live (%r, pending %r)'
      % (engine.window is live, page.window_ctl.pending is not None),
      engine.window is live and page.window_ctl.pending is not None
      and '00090' not in ids(page))
page.window_ctl.apply_pending()
pump(5)
check('N14 the held emission commits its rows and paging (%r rows, cursor '
      '%r)' % (ids(page)[:3], page.source.cursor),
      '00090' in ids(page) and page.source.cursor == '00090')
check('N14 the live window is not started again (%d start(s))'
      % len(engine.window_calls), len(engine.window_calls) == 1)
close(page)

# --- N19: an automatic failure says nothing, a manual one offers a retry --

recipe_auto = default_recipe('Auto Fail')
store.save_recipe(recipe_auto)
seeded = post(3)
key = feedchefpages.CacheController._key(
    SimpleNamespace(recipe=recipe_auto, account=account))
postcache.save(*key, {'posts': [seeded],
                      'source': {'cursor': '00001', 'has_more': True}},
               saved_at=time.time() - 3600)
engine = LiveEngine()
engine.hold = False
engine.fail_refresh = True
TOASTS.clear()
ANNOUNCE.clear()
page = open_page(recipe_auto, engine, restore=True)
pump_until(lambda: ids(page) == ['00003'])
pump_until(lambda: bool(engine.refresh_calls))
pump(40)
check('N19 a failed stale-cache recomposition says nothing (announcements '
      '%r, toasts %r)' % (ANNOUNCE, [toast.text for toast in TOASTS]),
      ANNOUNCE == [] and TOASTS == []
      and not page.model.loading
      and page.stack.get_visible_child_name() == 'list')
# The same page, asked for by the reader, still says so and offers Try Again.
TOASTS.clear()
ANNOUNCE.clear()
engine.hold = True
page.refresh()
pump_until(lambda: bool(engine.held), seconds=5)
engine.release(error=RuntimeError('scope down'))
pump_until(lambda: bool(TOASTS), seconds=5)
check('N19 a manual failure still offers Could not refresh this recipe (%r)'
      % ([toast.text for toast in TOASTS],),
      TOASTS and TOASTS[-1].text == 'Could not refresh this recipe'
      and callable(TOASTS[-1].undo))
check('N19 a manual failure leaves the list usable (%r)'
      % (page.stack.get_visible_child_name(),),
      page.stack.get_visible_child_name() == 'list'
      and not page.model.loading)
close(page)

window.destroy()
pump()
release_widgets(globals())
if failures:
    print('%d failed' % len(failures))
sys.exit(1 if failures else 0)
