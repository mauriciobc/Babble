#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""WP4: a recipe page's refresh recomposes the list in place.

Over a stub engine that answers ``refresh_candidates`` (the real engine is
exercised by ``test-feedchef-refresh.py``), the page keeps the old list and
its rows while the refresh runs, applies the ranked union with
``replace_ordered()`` (never ``clear()``), and commits the newer-than mark,
counts, audits, scores, Hot badges and session recipe exactly once. A failed
or superseded refresh changes nothing the reader sees. The source's
candidate pool is fed by accepted pages, kept honest by streamed edits,
deletes and inserts, and round-trips through ``snapshot_state`` /
``restore_state`` (including a version-1 snapshot). The A/B planner's recipe
and variant tag are forwarded to the recomposition. Exits 77 (skip) without
a display."""

import copy
import os
import sys
from types import SimpleNamespace


# Never the user's real dconf, data or cache.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from src.testkit.feedchefkit import (  # noqa: E402
    Client, bootstrap, check, failures, ids, install_ui_stubs, pump,
    pump_until, register_app, release_widgets)

_TMP = bootstrap('babble-feedchef-refresh-ui-')

from gi.repository import Adw, Gio, GLib  # noqa: E402

from src import feedback, feedchefbuilder, feedchefpages  # noqa: E402
from src.feedchef import candidates as candmod  # noqa: E402
from src.feedchef import decisionlog, stages  # noqa: E402
from src.feedchefwindowctl import TOP_SLACK  # noqa: E402
from src.feedchef import storage as storagemod  # noqa: E402
from src import feedchefrefreshsource as taskmod  # noqa: E402
from src.feedchef.recipe import default_recipe  # noqa: E402
from src.feedchef.refresh import RefreshResult  # noqa: E402
from src.feedchefsource import FeedChefSource  # noqa: E402

BUNDLES, app = register_app()
storagemod.set_root(os.path.join(_TMP, 'recipes'))
decisionlog.set_root(os.path.join(_TMP, 'logs'))

STUBS = install_ui_stubs(engine=None, live=False, lists=False, toasts=True)
TOASTS = STUBS.toasts
ANNOUNCE = []


def record_announce(_widget, text, priority=None):
    ANNOUNCE.append(text)


feedback.announce = record_announce


def completions():
    """The completion messages so far (R11): announcements other than the
    start, and every toast."""
    return ([text for text in ANNOUNCE if text != 'Refreshing posts']
            + [toast.text for toast in TOASTS])


def post(number, *, text='post', fav=0):
    """A full status, as a fake engine answers one."""
    return {'id': '%05d' % number,
            'content': '<p>%s %d</p>' % (text, number), 'tags': [],
            'account': {'acct': 'user%d' % number, 'id': str(number),
                        'display_name': 'User %d' % number},
            'visibility': 'public', 'created_at': '2026-01-01T00:00:00.000Z',
            'favourites_count': fav}


# --- a stub engine with the recomposition entry point ----------------------


class CursorPage:
    """What one ``process_feed`` answers."""

    def __init__(self, items=(), has_more=False, cursor=None):
        self.items = list(items)
        self.has_more = has_more
        self.cursor = cursor


class RefreshEngine:
    """``process_feed`` answers queued pages; ``refresh_candidates`` holds
    its answer until the test releases it, so the state during the refresh
    can be read. Every call records what the source asked for."""

    made = []

    def __init__(self):
        self.calls = []
        self.refresh_calls = []
        self.queue = []
        self.hold = False
        self.held = []
        self.result = None
        self.preloads = 0
        self.cancelled = 0
        self.shutdown_called = False
        RefreshEngine.made.append(self)

    def init_preload(self):
        self.preloads += 1

    def cancel(self):
        self.cancelled += 1

    def shutdown(self):
        self.shutdown_called = True

    def process_feed(self, recipe, *, max_id=None, on_done=None,
                     on_error=None, **kwargs):
        self.calls.append(max_id)
        if max_id is not None:
            # An older page the page asked for while the test pumped: an
            # empty page that keeps the same cursor and counts (it must not
            # end the paging, and it must not reset the session).
            page = stages.FeedResult(
                items=[], next_page_max_id=max_id, has_more=True,
                scope_oldest_id=max_id, scope_items=[],
                kitchen_meta={'heat_steps': [], 'fire': {'ids': []}},
                score_map={}, logger=None,
                author_counts=dict(kwargs.get('author_counts') or {}),
                instance_counts=dict(kwargs.get('instance_counts') or {}))

            def deliver_older():
                on_done(page)
                return GLib.SOURCE_REMOVE
            GLib.idle_add(deliver_older)
            return 'gen'
        entry = self.queue.pop(0) if self.queue else CursorPage()
        page = stages.FeedResult(
            items=list(entry.items), next_page_max_id=entry.cursor,
            has_more=entry.has_more, scope_oldest_id=entry.cursor,
            scope_items=list(entry.items),
            kitchen_meta={'heat_steps': [], 'fire': {'ids': []}},
            score_map={}, logger=None)

        def deliver():
            on_done(page)
            return GLib.SOURCE_REMOVE
        GLib.idle_add(deliver)
        return 'gen'

    def refresh_candidates(self, recipe, *, candidates, visible_ids=(),
                           newest_scope_id=None, cursor=None, has_more=False,
                           count=0, hide=None, cook_id=None, page_index=0,
                           variant=None, on_stage=None, on_done=None,
                           on_error=None, **_kwargs):
        call = SimpleNamespace(
            recipe=recipe, candidates=candidates,
            visible_ids=tuple(visible_ids), newest_scope_id=newest_scope_id,
            cursor=cursor, has_more=has_more, count=count, cook_id=cook_id,
            page_index=page_index, variant=variant)
        self.refresh_calls.append(call)
        pending = SimpleNamespace(on_done=on_done, on_error=on_error)
        if self.hold:
            self.held.append(pending)
        else:
            pending.on_done(self.result)
        return 'gen'

    def release(self, result=None, error=None, index=-1):
        pending = self.held[index]
        if error is not None:
            pending.on_error(error)
        else:
            pending.on_done(self.result if result is None else result)


def pool_of(*batches):
    pool = candmod.CandidatePool()
    for batch, origin in batches:
        pool.extend(batch, origin)
    return pool


def refresh_result(items, *, candidates, cursor, has_more, newest,
                   counts=None, record=None, fire=(), hidden=(), new=0,
                   new_shown=None):
    """The ``RefreshResult`` the engine worker would hand the source.

    The pool is the retained one with the delta merged (the engine returns
    a merged copy), so the candidates of this refresh are the union.
    *new* is the fetched-candidate count and *new_shown* the new posts the
    ranking showed (the completion message reads it when present)."""
    for status_ in list(items) + list(hidden):
        candidates.upsert(status_, 'scope')
    record = record if record is not None else {
        'schema': 2, 'posts': [], 'summary': {'raw_fetched': 0}}
    result = stages.FeedResult(
        items=list(items), next_page_max_id=cursor, has_more=has_more,
        scope_oldest_id=cursor,
        score_map={str(item.get('id') or ''): 1.0 for item in items},
        kitchen_meta={'heat_steps': [], 'fire': {'ids': list(fire)},
                      'relevance_scores': {}},
        logger=SimpleNamespace(record=record),
        author_counts=dict(counts or {}), instance_counts={},
        scope_items=list(items))
    deltas = {'scope': 0, 'new': new, 'updated': 0}
    if new_shown is not None:
        deltas['new_shown'] = new_shown
    return RefreshResult(
        result=result, candidates=candidates, newest_scope_id=newest,
        deltas=deltas, candidate_count=len(candidates), cursor=cursor,
        has_more=has_more)


# --- the page --------------------------------------------------------------

account = {'id': '1', 'acct': 'me', 'instance': 'https://example.org'}
store = feedchefbuilder.storage_for(account)
client = Client()
window = Adw.Window(default_width=900, default_height=700)
window.present()

recipe = default_recipe('Refresh')
store.save_recipe(recipe)
engine = RefreshEngine()
feedchefpages.make_engine = lambda *_args, **_kwargs: engine

OLD = [post(3), post(2), post(1)]
BOOST = {'id': '00050', 'content': '', 'created_at': '2026-01-01T00:00:00Z',
         'account': {'acct': 'user50', 'id': '50', 'display_name': 'User 50'},
         'reblog': {'id': '00077', 'content': '<p>boosted</p>',
                    'created_at': '2026-01-01T00:00:00Z',
                    'account': {'acct': 'user77', 'id': '77'}}}


def open_page():
    page = feedchefpages.FeedChefTimelinePage(client, account, recipe)
    view = Adw.NavigationView()
    view.add(Adw.NavigationPage(title=recipe.meta.name, child=page))
    window.set_content(view)
    return page, view


engine.queue = [CursorPage(OLD, True, '00001')]
page, view = open_page()
pump_until(lambda: ids(page) == ['00003', '00002', '00001'])
check('cook: the first page is shown and its raw posts are candidates',
      ids(page) == ['00003', '00002', '00001']
      and [item['id'] for item in page.source.candidates.ordered_statuses()]
      == ['00003', '00002', '00001'])
check('cook: the first cook seeds the newer-than mark from its scope page',
      page.source.newest_scope_id == '00003')
check('cook: the page tells the source which wrappers are on screen',
      page.source.visible_ids == {'00003', '00002', '00001'})
page.cache.close()

# --- during a refresh the old list stays, with the spinner over it ---------

starts = ANNOUNCE.count('Refreshing posts')
page.set_pill_count(3)
page.new_posts_revealer.set_reveal_child(True)
engine.hold = True
page.pull_refresh()
check('refresh: a held pill is hidden and reset when refresh starts (R5)',
      not page.new_posts_revealer.get_reveal_child()
      and page._pill_count == 0)
check('refresh: the old rows stay while the refresh is out',
      ids(page) == ['00003', '00002', '00001']
      and page.stack.get_visible_child_name() == 'list'
      and page.model.loading)
check('refresh: the pull spinner runs over the list, not a loading page',
      page.refresh_spinner.get_spinning()
      and page.refresh_revealer.get_reveal_child())
check('refresh: the start is announced once, and only when mapped (R3)',
      ANNOUNCE.count('Refreshing posts') == starts + 1)
check('refresh: a repeated pull does not start a second refresh (R4)',
      (page.pull_refresh(), page.pull_refresh(),
       len(engine.refresh_calls))[2] == 1)
check('refresh: the source asks the engine for a recomposition, not a page',
      len(engine.refresh_calls) == 1 and page.source.busy
      and page.source.newest_scope_id == '00003')
call = engine.refresh_calls[-1]
check('refresh: the visible wrapper ids are passed to the engine',
      call.visible_ids == ('00001', '00002', '00003'))
check('refresh: the older cursor and has_more are carried into the request',
      call.cursor == '00001' and call.has_more is True
      and call.newest_scope_id == '00003')
check('refresh: the worker is handed a copy of the candidate pool',
      call.candidates is not page.source.candidates
      and [item['id'] for item in call.candidates.ordered_statuses()]
      == ['00003', '00002', '00001'])

# The union the engine would rank: old + two new, id 2 with a newer payload.
updated_two = post(2, fav=99)
ranked = [post(9), updated_two, post(8), post(1), post(3)]
union = pool_of((OLD, 'scope'), ([post(9), updated_two, post(8)], 'scope'))
record = {'schema': 2, 'posts': [], 'summary': {'raw_fetched': 5}}
engine.result = refresh_result(
    ranked, candidates=union, cursor='00001', has_more=True,
    newest='00009', counts={'u1': 2, 'u3': 1}, record=record,
    fire=['00009'], hidden=[post(5)], new=2)

before_items = {item.status_id: item for item in page.model}
cleared = []
real_clear = page.model.clear
page.model.clear = lambda: (cleared.append(1), real_clear())[1]
replaced = []
real_replace = page.model.replace_ordered
page.model.replace_ordered = lambda statuses: (
    replaced.append(list(statuses)), real_replace(statuses))[1]
try:
    engine.release()
    pump_until(lambda: ids(page) == ['00009', '00002', '00008',
                                     '00001', '00003'])
finally:
    page.model.clear = real_clear
    page.model.replace_ordered = real_replace

order = ['00009', '00002', '00008', '00001', '00003']
check('apply: the old and new posts are in the kitchen order (AC-01)',
      ids(page) == order)
check('apply: the list is replaced in place, never cleared',
      cleared == [] and len(replaced) == 1)
check('apply: every row still present keeps its StatusItem (UX-R06)',
      all(page.model.get_item(position) is before_items[wrapper]
          for position, wrapper in enumerate(order) if wrapper in before_items))
check('apply: a reused row takes the newer payload in place (AC-02)',
      page.model.get_item(1) is before_items['00002']
      and page.model.get_item(1).raw['favourites_count'] == 99)
check('apply: the refresh spinner and the loading flag end',
      not page.refresh_spinner.get_spinning()
      and not page.refresh_revealer.get_reveal_child()
      and not page.model.loading)
check('apply: the newer-than mark comes from the scope delta',
      page.source.newest_scope_id == '00009')
check('apply: the older cursor and has_more survive the refresh (AC-06)',
      page.source.cursor == '00001' and page.source.has_more)
check('apply: the counts come from the full result',
      page.source._author_counts == {'u1': 2, 'u3': 1})
check('apply: the audits and the Hot badges come from the full result',
      page.source.last_audit is record
      and page.source.cook_audits() == [record]
      and page.source.fire_ids == {'00009'})
check('apply: the session recipe is the one the recomposition cooked',
      page.source._session_recipe is recipe)
check('apply: the retained pool keeps a candidate the kitchen left out',
      '00005' in page.source.candidates and '00005' not in ids(page))
check('apply: the page tells the source the new visible wrappers',
      page.source.visible_ids == set(order))
check('apply: one completion message at the top, the announcement (R11)',
      completions() == ['2 new posts'])
check('apply: no toast competes with that announcement (R11)',
      not any(toast.text.startswith('No new posts') for toast in TOASTS))

# --- an empty delta still applies the recomposition (D5) -------------------

engine.hold = True
page.refresh()
check('empty: a refresh with nothing new still leaves the list on screen',
      ids(page) == order)
reordered = [post(3), post(1), post(8), updated_two, post(9)]
engine.result = refresh_result(
    reordered, candidates=union, cursor='00001', has_more=True,
    newest='00009', counts={'u1': 2})
toasts_before = len(TOASTS)
engine.release()
check('empty: an empty delta still applies the recomposition (D5)',
      pump_until(lambda: ids(page) == ['00003', '00001', '00008',
                                       '00002', '00009']))
check('empty: and the newer-than mark does not move',
      page.source.newest_scope_id == '00009')
check('empty: the reader is told no new posts, exactly once (R10, R11)',
      len(TOASTS) == toasts_before + 1
      and TOASTS[-1].text == 'No new posts')

# --- the completion count is what the ranking showed (N2) ------------------

# Announced at the top, a toast scrolled down (R11); judged at decision (N12).


def place_reader(scrolled):
    adjustment = page.viewport.get_vadjustment()
    adjustment.configure(200 if scrolled else 0, 0, 1000, 0, 0, 100)
    return adjustment.get_value()


def count_refresh():
    """A refresh of 40 fetched / 35 shown; (messages, px where decided)."""
    engine.hold = True
    page.refresh()
    engine.result = refresh_result(
        reordered, candidates=union, cursor='00001', has_more=True,
        newest='00009', counts={'u1': 2}, new=40, new_shown=35)
    before = len(ANNOUNCE), len(TOASTS)
    decided, say_done = [], page.refresh_ctl._say_done
    def at_decision(added):
        decided.append(page.viewport.get_vadjustment().get_value())
        return say_done(added)
    page.refresh_ctl._say_done = at_decision
    try:
        engine.release()
        pump_until(lambda: (len(ANNOUNCE), len(TOASTS)) != before)
    finally:
        page.refresh_ctl._say_done = say_done
    return (([text for text in ANNOUNCE[before[0]:]
              if text != 'Refreshing posts'],
             [toast.text for toast in TOASTS[before[1]:]]),
            decided[0] if decided else None)


place_reader(False)
delivered, decided = count_refresh()
check('count: at the top, 40 fetched with 5 filtered announces 35 new '
      'posts (%r at %.0f px)' % (delivered, decided),
      decided is not None and decided <= TOP_SLACK
      and delivered == (['35 new posts'], [])
      and page.source.last_deltas.get('new_shown') == 35)
place_reader(True)
delivered, decided = count_refresh()
check('count: a scrolled reader gets the 35-new-posts toast instead '
      '(%r at %.0f px)' % (delivered, decided),
      decided is not None and decided > TOP_SLACK
      and delivered == ([], ['35 new posts']))

# --- a failure keeps the list, the cursor and the candidates ---------------

# No older page may land in the middle of this comparison.
page.model.exhausted = True
pump(20)
state_before = page.source.snapshot_state()
cursor_before = page.source.cursor
pool_before = page.source.candidates
mark_before = page.source.newest_scope_id
toasts_before = len(TOASTS)
engine.hold = True
page.pull_refresh()
engine.release(error=RuntimeError('scope down'))
check('failure: the reader gets the copy of R14, not the old one (AC-04)',
      pump_until(lambda: len(TOASTS) > toasts_before)
      and TOASTS[-1].text == 'Could not refresh this recipe')
check('failure: the toast carries Try Again (R14)',
      callable(TOASTS[-1].undo))
check('failure: the list stays usable and visible (AC-04)',
      ids(page) == ['00003', '00001', '00008', '00002', '00009']
      and page.stack.get_visible_child_name() == 'list'
      and not page.model.loading)
check('failure: the refresh spinner ends',
      not page.refresh_spinner.get_spinning()
      and not page.refresh_revealer.get_reveal_child())
check('failure: the cursor, candidates and mark are as they were',
      page.source.cursor == cursor_before
      and page.source.candidates is pool_before
      and page.source.newest_scope_id == mark_before
      and page.source.snapshot_state() == state_before)
# The toast's button starts a new refresh (and is released like any other).
requests_before = len(engine.refresh_calls)
TOASTS[-1].undo()
check('failure: Try Again asks the engine for a new recomposition',
      len(engine.refresh_calls) == requests_before + 1)
engine.release()
pump_until(lambda: not page.model.loading)

# --- a superseded refresh never lands (AC-11) ------------------------------

engine.held = []
engine.hold = True
completed = len(completions())
page.refresh()
first = engine.held[-1]
page.refresh()
check('supersede: the newer refresh holds the source', page.source.busy
      and len(engine.held) == 2)
check('supersede: the spinner stays up across the hand-over (R17)',
      page.refresh_spinner.get_spinning()
      and page.refresh_revealer.get_reveal_child())
engine.result = refresh_result(
    [post(20), post(2), post(1)], candidates=union, cursor='00001',
    has_more=True, newest='00020', counts={'u20': 1}, new=1)
engine.release()
stale = refresh_result(
    [post(99), post(98)], candidates=union, cursor='00002',
    has_more=False, newest='00099')
first.on_done(stale)
check('supersede: only the newer refresh is applied (AC-11)',
      pump_until(lambda: ids(page) == ['00020', '00002', '00001']))
check('supersede: the older result commits nothing',
      page.source.newest_scope_id == '00020' and page.source.cursor
      == '00001' and page.source.has_more
      and ids(page) == ['00020', '00002', '00001'])
check('supersede: the loser is silent, one completion for the pair (R17)',
      len(completions()) == completed + 1)

# --- the A/B planner's arm is what the refresh cooks ----------------------

arm = copy.deepcopy(recipe)
arm.kitchen.modifiers = []
landed = []
page.source.planner = lambda: SimpleNamespace(recipe=arm, tag={'arm': 'B'})
page.source.variant_listener = lambda tag, found: landed.append((tag, found))
arm_record = {'schema': 2, 'posts': [], 'summary': {'raw_fetched': 2}}
engine.held = []
engine.hold = True
page.refresh()
engine.result = refresh_result(
    [post(21), post(20)], candidates=union, cursor='00001', has_more=True,
    newest='00021', counts={'u21': 1}, record=arm_record, new=1)
engine.release()
check('experiment: the planner arm and its tag reach the engine',
      pump_until(lambda: ids(page) == ['00021', '00020'])
      and engine.refresh_calls[-1].recipe is arm
      and engine.refresh_calls[-1].variant == {'arm': 'B'})
check('experiment: the arm becomes the session recipe, not the reader\'s',
      page.source._session_recipe is arm
      and engine.refresh_calls[-1].recipe is arm)
check('experiment: exactly one trial record is handed back',
      landed == [({'arm': 'B'}, arm_record)])
page.source.planner = None
page.source.variant_listener = None

# --- the visible set is wrapper ids, never boosted posts -------------------

page.model.append_old([BOOST])
page.note_visible()
check('visible: a boost counts by its wrapper id, not the boosted post',
      '00050' in page.source.visible_ids
      and '00077' not in page.source.visible_ids)
page.model.remove_status('00050')
page.note_visible()

# --- streamed edits and deletes keep the retained candidates honest -------

page.on_stream_status_update(post(2, text='edited'))
candidate_two = [item for item in page.source.candidates.ordered_statuses()
                 if item.get('id') == '00002'][0]
check('stream: an edited post updates its retained candidate payload',
      'edited' in candidate_two['content']
      and '00002' not in ids(page))
page.on_stream_delete('00003')
check('stream: a deleted post leaves the candidate pool and the list',
      '00003' not in page.source.candidates and '00003' not in ids(page))
page.on_stream_update(post(70))
check('stream: a streamed insert becomes a candidate',
      '00070' in page.source.candidates and '00070' in ids(page))
page.on_stream_delete('00070')

# --- the candidate pool round-trips through the snapshot -------------------

visible_now = [item.raw for item in page.model]
state = page.source.snapshot_state(page.source.visible_ids)
check('snapshot: the source state carries the mark and the hidden pool',
      state['newest_scope_id'] == '00021'
      and isinstance(state['hidden_candidates'], list)
      and all(entry['status']['id'] != '00020'
              for entry in state['hidden_candidates'])
      and any(entry['status']['id'] == '00005'
              for entry in state['hidden_candidates']))
restored = FeedChefSource(SimpleNamespace(), recipe)
restored.restore_state(state, visible_statuses=visible_now)
check('restore: the visible posts and the hidden candidates rebuild the pool',
      sorted(item['id']
             for item in restored.candidates.ordered_statuses())
      == sorted(item['id'] for item in page.source.candidates
                .ordered_statuses())
      and restored.newest_scope_id == '00021'
      and restored.cursor == page.source.cursor
      and restored.has_more == page.source.has_more)
check('restore: the visible set is the snapshot posts',
      restored.visible_ids == page.source.visible_ids)

v1_state = {'cursor': '00001', 'has_more': True}
v1 = FeedChefSource(SimpleNamespace(), recipe)
v1.restore_state(v1_state, visible_statuses=visible_now)
check('restore: a version-1 snapshot seeds the pool from its visible posts',
      sorted(item['id'] for item in v1.candidates.ordered_statuses())
      == sorted(str(item.get('id')) for item in visible_now)
      and v1.newest_scope_id is None)
check('restore: a version-1 snapshot without visible posts is safe',
      FeedChefSource(SimpleNamespace(), recipe).restore_state(v1_state)
      is None)

broken = FeedChefSource(SimpleNamespace(), recipe)
broken.candidates.extend([post(1)], 'scope')
before_broken = broken.snapshot_state()
try:
    broken.restore_state(
        {'hidden_candidates': [{'status': {'id': ''}, 'origins': []}]},
        visible_statuses=[post(9)])
except candmod.CandidateError:
    damage_refused = True
else:
    damage_refused = False
check('restore: a damaged candidate snapshot is refused before any change',
      damage_refused and broken.snapshot_state() == before_broken)

# --- a boosted candidate takes an edit of the boosted post ----------------

plain = FeedChefSource(SimpleNamespace(), recipe)
plain.candidates.extend([dict(BOOST)], 'scope')
edited = post(77, text='edited')
plain.update_candidate(edited)
check('boost: an edit of the boosted post updates the wrapper candidate',
      [item for item in plain.candidates.ordered_statuses()
       if item.get('id') == '00050'][0]['reblog']['content']
      == edited['content']
      and '00077' not in plain.candidates)
check('boost: deleting the boosted post drops the wrapper candidate',
      plain.forget_candidate('00077')
      and '00050' not in plain.candidates)

# --- the approved overflow: visible posts outrank the disk cache cap ------

big = [post(number) for number in range(1, 1002)]
over_pool = candmod.CandidatePool(cap=2000)
over_pool.extend(big, 'scope')
over_pool.cap = candmod.DEFAULT_CAP
over_result = RefreshResult(
    result=stages.FeedResult(
        items=big[:5], next_page_max_id=None, has_more=False,
        scope_oldest_id=None, score_map={}, kitchen_meta={},
        logger=SimpleNamespace(record={'schema': 2, 'posts': []}),
        author_counts={}, instance_counts={}),
    candidates=over_pool, newest_scope_id=big[-1]['id'],
    deltas={}, candidate_count=len(over_pool))

overflowing = FeedChefSource(SimpleNamespace(), recipe)
overflowing.visible_ids = {item['id'] for item in big}
overflowing._active = taskmod._Cook(
    Gio.Task.new(None, None, lambda *_args: None, None), None,
    taskmod.CookMode.RECOMPOSE, {}, 'overflow')
overflowing._on_recomposed(overflowing._active, over_result)
check('overflow: a refresh result past the pool cap is kept whole',
      len(overflowing.candidates) == 1001
      and '00001' in overflowing.candidates)
overflow_state = overflowing.snapshot_state()
check('overflow: the snapshot reports the count and that it is over',
      overflow_state['candidate_count'] == 1001
      and overflow_state['overflow'] is True
      and overflow_state['hidden_candidates'] == [])
before_stream = len(overflowing.candidates)
overflowing.remember_candidate(post(2000))
check('overflow: a streamed insert does not evict a visible candidate',
      len(overflowing.candidates) == before_stream + 1
      and '00001' in overflowing.candidates
      and '02000' in overflowing.candidates)
after_stream = len(overflowing.candidates)
overflowing._ingest_candidates(SimpleNamespace(
    scope_items=[post(number) for number in range(3000, 3050)],
    hashtag_posts=[], more_like_this=[]))
visible_all = set(overflowing.visible_ids)
check('overflow: a cook-page ingest never evicts a visible candidate and '
      'commits the protected bound (len %d)'
      % len(overflowing.candidates),
      visible_all <= set(item['id'] for item in
                         overflowing.candidates.ordered_statuses())
      and len(overflowing.candidates)
      <= max(candmod.DEFAULT_CAP, len(visible_all)))

copy_engine = RefreshEngine()
copy_engine.hold = True
copy_source = FeedChefSource(copy_engine, recipe)
copy_pool = candmod.CandidatePool(cap=2000)
copy_pool.extend(big, 'scope')
copy_pool.cap = candmod.DEFAULT_CAP
copy_source.candidates = copy_pool
copy_source.recompose(lambda _task: None,
                      visible_ids={item['id'] for item in big})
copied = copy_engine.refresh_calls[-1].candidates
check('overflow: the worker copy of an over-cap pool keeps every candidate',
      len(copied.ordered_statuses()) == 1001
      and '00001' in copied)

at_cap = FeedChefSource(SimpleNamespace(), recipe)
at_cap.candidates.extend(big[:1000], 'scope')
check('overflow: a pool of exactly the cap is not an overflow',
      at_cap.snapshot_state()['candidate_count'] == 1000
      and at_cap.snapshot_state()['overflow'] is False)

trimmed = FeedChefSource(SimpleNamespace(), recipe)
hidden_over = [{'status': post(number), 'origins': ['scope']}
               for number in range(2000, 2006)]
trimmed.restore_state({'hidden_candidates': hidden_over},
                      visible_statuses=big[:1000])
check('restore: the cap drops hidden candidates, never visible ones',
      len(trimmed.candidates) == 1000
      and '00001' in trimmed.candidates
      and not any('%05d' % number in trimmed.candidates
                  for number in range(2000, 2006)))
try:
    FeedChefSource(SimpleNamespace(), recipe).restore_state(
        {}, visible_statuses=big[:1001])
except candmod.CandidateError:
    too_many_visible = True
else:
    too_many_visible = False
check('restore: visible posts alone past the cap are refused, not cut',
      too_many_visible)

# --- the focus fade is one transaction (R6) -------------------------------

kit = page.recipe.kitchen
kit.active_focus_keywords = ['coffee']
kit.active_focus_weights = None
kit.focus_decay = 0.5
store.save_recipe(page.recipe)
page.focus_ctl.update_ui()
banner_before = page.focus_ctl.banner.get_title()
engine.held = []
engine.hold = True
page.refresh()
while_held = store.get_recipe_by_id(recipe.id)
check('focus: the saved recipe and the banner wait for the result',
      while_held.kitchen.active_focus_weights is None
      and page.focus_ctl.banner.get_title() == banner_before)
engine.release(error=RuntimeError('nope'))
pump_until(lambda: not page.model.loading)
check('focus: a failed refresh restores the weights and the banner',
      page.recipe.kitchen.active_focus_weights is None
      and page.recipe.kitchen.active_focus_keywords == ['coffee']
      and store.get_recipe_by_id(recipe.id)
      .kitchen.active_focus_weights is None
      and page.focus_ctl.banner.get_title() == banner_before)
engine.held = []
engine.hold = True
page.refresh()
engine.result = refresh_result(
    [post(20), post(2), post(1)], candidates=union, cursor='00001',
    has_more=True, newest='00020', counts={'u20': 1})
engine.release()
pump_until(lambda: not page.model.loading)
check('focus: an accepted refresh commits the faded weights and saves them',
      page.recipe.kitchen.active_focus_weights == [0.5]
      and store.get_recipe_by_id(recipe.id)
      .kitchen.active_focus_weights == [0.5])
check('focus: the banner names the focus the faded recipe kept',
      page.focus_ctl.banner.get_revealed()
      and 'coffee' in page.focus_ctl.banner.get_title())

# --- a scrolled reader gets the toast, not the announcement (R11) ---------

adjustment = page._scrolled.get_vadjustment()
adjustment.set_upper(1000)
adjustment.set_page_size(100)
adjustment.set_value(200)
engine.held = []
engine.hold = True
page.refresh()
engine.result = refresh_result(
    [post(30), post(31), post(2)], candidates=union, cursor='00001',
    has_more=True, newest='00031', new=2)
before = len(completions())
engine.release()
pump_until(lambda: len(completions()) > before)
check('completion: a scrolled reader gets the new-posts toast (R11)',
      TOASTS[-1].text == '2 new posts')
adjustment.set_value(0)

# --- an unmapped page announces no start (R3) -----------------------------

lone_engine = RefreshEngine()
lone_engine.queue = [CursorPage([post(1)], False, None)]
feedchefpages.make_engine = lambda *_args, **_kwargs: lone_engine
lone = feedchefpages.FeedChefTimelinePage(client, account, recipe)
pump_until(lambda: ids(lone) == ['00001'])
lone.cache.close()
starts = ANNOUNCE.count('Refreshing posts')
lone_engine.hold = True
lone.refresh()
check('start: an unmapped page announces nothing (R3)',
      not lone.get_mapped()
      and ANNOUNCE.count('Refreshing posts') == starts)
lone_engine.result = refresh_result(
    [post(1)], candidates=pool_of(([post(1)], 'scope')), cursor=None,
    has_more=False, newest=None)
lone_engine.release()
pump_until(lambda: not lone.model.loading)
lone_engine.hold = True
lone.refresh()
check('close: a refresh shows its spinner while it is out',
      lone.refresh_spinner.get_spinning()
      and lone.refresh_revealer.get_reveal_child())
lone.close_requests()
pump(10)
check('close: cancelling the page stops the spinner (R2)',
      not lone.refresh_spinner.get_spinning()
      and not lone.refresh_revealer.get_reveal_child())
lone = None
feedchefpages.make_engine = lambda *_args, **_kwargs: engine

window.set_content(None)
page.cache.close()
window.destroy()
pump()
release_widgets(globals())
if failures:
    print('%d failed' % len(failures))
sys.exit(1 if failures else 0)
