#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The recipe and time-window transactions of a Feed Chef refresh.

No display. A refresh's focus fade lands as a field-level update under the
storage lock: a concurrent rename or blocklist edit survives, a deleted
recipe stays deleted, and a failed write restores the page and its source
from the committed recipe. A refresh keeps a filling time window (or starts
the backfill a restored list never had), and a held window emission commits
no paging until its rows land.
"""

import copy
import os
import sys
import tempfile
import threading
from types import SimpleNamespace

# Never the user's real dconf, data or state.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures, pump_until  # noqa: E402

from gi.repository import GLib, GObject  # noqa: E402

from src import feedchefrefreshctl, postcache  # noqa: E402
from src.feedchef import decisionlog, network_reach  # noqa: E402
from src.feedchef import refresh as refreshmod  # noqa: E402
from src.feedchef import stages  # noqa: E402
from src.feedchef import storage as storagemod  # noqa: E402
from src.feedchef.engine import FeedEngine  # noqa: E402
from src.feedchef.recipe import default_recipe  # noqa: E402
from src.feedchefsource import FeedChefSource  # noqa: E402

_TMP = tempfile.TemporaryDirectory()
decisionlog.set_root(os.path.join(_TMP.name, 'logs'))
network_reach.set_root(os.path.join(_TMP.name, 'reach'))
postcache.set_root(os.path.join(_TMP.name, 'posts'))
storagemod.set_root(os.path.join(_TMP.name, 'recipes'))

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


def make_engine(*, newer=None, scope=None):
    """A real engine whose fetches come from lists the test owns."""
    state = {'newer': list(newer or ()), 'scope': list(scope or ())}

    def fetch_scope(max_id, count):
        return list(state['scope'])

    def fetch_newer_scope(min_id, count):
        return list(state['newer'])

    engine = FeedEngine(
        account_key='acct#transaction', self_account_id='me',
        fetch_scope=fetch_scope,
        fetch_newer_scope=fetch_newer_scope,
        ui_idle=lambda callback: GLib.idle_add(callback))
    engine.audit = False
    engine.persist_log = False
    return engine, state, {}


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

# --- WP4: a recipe edit during a refresh only touches the focus fields -----

store = storagemod.FeedRecipeStorage('acct#recipe')
check('storage updates a stored recipe only while it exists',
      hasattr(storagemod.FeedRecipeStorage, 'update_recipe')
      and hasattr(storagemod.FeedRecipeStorage, 'update_recipe_focus'))
focused = default_recipe('Mine')
focused.kitchen.active_focus_keywords = ['coffee']
focused.kitchen.active_focus_weights = None
focused.kitchen.focus_decay = 0.5
focused.diet.keyword_blocklist = ['spam']
store.save_recipe(focused)
store.delete_recipe(focused.id)
try:
    resurrected = storagemod.FeedRecipeStorage.update_recipe(store, focused)
except AttributeError:
    resurrected = None
check('a deleted recipe stays deleted (update_recipe returns False)',
      resurrected is False and store.get_recipe_by_id(focused.id) is None)

stored = default_recipe('Original')
stored.kitchen.active_focus_keywords = ['coffee']
stored.kitchen.active_focus_weights = None
stored.kitchen.focus_decay = 0.5
stored.diet.keyword_blocklist = ['spam']
store.save_recipe(stored)
other = store.get_recipe_by_id(stored.id)    # the other window's read
other.meta.name = 'Edited elsewhere'
other.diet.keyword_blocklist = ['other']
store.save_recipe(other)
try:
    updated = storagemod.FeedRecipeStorage.update_recipe_focus(
        store, stored.id, active_focus_strength=0.5,
        active_focus_weights=[0.5], active_focus_keywords=['coffee'],
        active_focus_hashtags=[])
except AttributeError:
    updated = None
after = store.get_recipe_by_id(stored.id)
check('a focus update lands while a concurrent name/blocklist edit survives '
      '(%r / %r / %r)' % (after.meta.name if after else None,
                          after.diet.keyword_blocklist if after else None,
                          after.kitchen.active_focus_weights if after else None),
      after is not None and after.meta.name == 'Edited elsewhere'
      and after.diet.keyword_blocklist == ['other']
      and after.kitchen.active_focus_weights == [0.5]
      and updated is not None)


# --- WP4: the refresh controller commits the fade as a field update --------

toasts = []
feedchefrefreshctl.feedback = SimpleNamespace(
    show_toast=lambda _widget, text, **_kwargs: toasts.append(text),
    report_error=lambda *_args: None)


class _Page(GObject.Object):
    pass


def controller_for(stored):
    page = _Page()
    page.storage = store
    page.recipe = stored
    page.source = SimpleNamespace(recipe=stored)
    page.focus_ctl = SimpleNamespace(update_ui=lambda: None)
    return feedchefrefreshctl.RefreshController(page), page


focused = default_recipe('Deleted')
focused.kitchen.active_focus_keywords = ['coffee']
focused.kitchen.focus_decay = 0.5
store.save_recipe(focused)
ctl, kept_page = controller_for(focused)
faded = copy.deepcopy(focused)
faded.kitchen.active_focus_weights = [0.5]
ctl._begin_pending(faded)
store.delete_recipe(focused.id)
ctl.commit_pending()
check('a recipe deleted during a refresh stays deleted, and the page keeps '
      'its committed recipe',
      store.get_recipe_by_id(focused.id) is None
      and kept_page.recipe is focused and toasts)
edited = default_recipe('Edited')
edited.kitchen.active_focus_keywords = ['coffee']
edited.kitchen.focus_decay = 0.5
store.save_recipe(edited)
ctl, page_now = controller_for(edited)
faded = copy.deepcopy(edited)
faded.kitchen.active_focus_weights = [0.5]
ctl._begin_pending(faded)
other = store.get_recipe_by_id(edited.id)
other.meta.name = 'Edited elsewhere'
other.diet.keyword_blocklist = ['other']
store.save_recipe(other)
ctl.commit_pending()
after = store.get_recipe_by_id(edited.id)
check('the controller leaves a concurrent name and blocklist edit intact '
      'while the fade lands (%r / %r / %r)'
      % (after.meta.name, after.diet.keyword_blocklist,
         after.kitchen.active_focus_weights),
      after.meta.name == 'Edited elsewhere'
      and after.diet.keyword_blocklist == ['other']
      and after.kitchen.active_focus_weights == [0.5]
      and page_now.recipe.kitchen.active_focus_weights == [0.5])

# A storage write that fails must put the page and its source back on the
# committed recipe before the error is reported (UX-R07).
reported = []
feedchefrefreshctl.feedback.report_error = (
    lambda _widget, text, error: reported.append((text, error)))


class _FailingStore:
    def update_recipe_focus(self, *_args, **_kwargs):
        raise OSError('disk full')


failing = default_recipe('Failing')
committed = failing
ctl, failing_page = controller_for(committed)
failing_page.storage = _FailingStore()
faded = copy.deepcopy(committed)
faded.kitchen.active_focus_weights = [0.5]
ctl._begin_pending(faded)
ctl.commit_pending()
check('a failed focus write restores the page and the source from the '
      'committed recipe and reports the error',
      failing_page.recipe is committed
      and failing_page.source.recipe is committed
      and len(reported) == 1 and isinstance(reported[0][1], OSError))


# --- WP4: a refresh preserves the filling time window ---------------------


class WindowEngine:
    """An engine that answers a recomposition at once and records window
    calls: the source-level half of F8."""

    def __init__(self, pool):
        self.pool = pool
        self.start_calls = []
        self.window_running = False

    def init_preload(self):
        pass

    def cancel(self):
        pass

    def shutdown(self):
        pass

    def start_window(self, recipe, **kwargs):
        self.start_calls.append(kwargs)
        self.window_running = True
        return 'generation'

    def refresh_candidates(self, recipe, *, candidates, visible_ids=(),
                           newest_scope_id=None, cursor=None, has_more=False,
                           on_done=None, on_error=None, **_kwargs):
        items = list(candidates.ordered_statuses())
        result = stages.FeedResult(
            items=items, next_page_max_id=cursor, has_more=bool(has_more),
            scope_oldest_id=cursor, scope_items=items,
            score_map={text_id(status): 1.0 for status in items},
            kitchen_meta={'heat_steps': [], 'fire': {'ids': []}},
            logger=SimpleNamespace(record={'schema': 2, 'posts': []}),
            author_counts={}, instance_counts={})
        on_done(refreshmod.RefreshResult(
            result=result, candidates=candidates,
            newest_scope_id=newest_scope_id,
            deltas={'scope': 0, 'new': 0, 'updated': 0},
            candidate_count=len(candidates), cursor=cursor,
            has_more=bool(has_more)))
        return 'gen'


window_recipe = default_recipe('Window')
window_recipe.pantry.time_window_hours = 12
window_engine = WindowEngine(None)
window_source = source_of(window_engine, window_recipe)
window_source.candidates.extend([post(2), post(1)], 'scope')
window_source._window_token = 'live'
window_source._window_running = True
window_source.window_facts = 'facts'
window_source._cursor, window_source._has_more = '1', True
recompose(window_source, {'2', '1'})
check('a refresh keeps the filling time window (token=%r running=%r)'
      % (window_source._window_token, window_source._window_running),
      window_source._window_token == 'live'
      and window_source._window_running is True)
check('a refresh does not clear the window facts (%r)'
      % (window_source.window_facts,), window_source.window_facts == 'facts')
check('a running window is not restarted by a refresh (%d start(s))'
      % len(window_engine.start_calls), window_engine.start_calls == [])

# A restored list never started a backfill. Its first accepted refresh
# starts one from the committed cursor over the union it just ranked, and
# a burst of refreshes does not start another (finding F8).
window_source._window_token = None
window_source._window_running = False
window_source._last_window_start = 0.0
window_source._cursor = '1'
window_engine.start_calls.clear()
recompose(window_source, {'2', '1'})
check('a stale restored list starts the backfill it never had (%d start(s))'
      % len(window_engine.start_calls), len(window_engine.start_calls) == 1
      and {text_id(status) for status in
           window_engine.start_calls[0]['scope_items']} == {'1', '2'}
      and window_engine.start_calls[0]['cursor'] == '1')
recompose(window_source, {'2', '1'})
check('a second refresh does not restart the filling backfill (%d)'
      % len(window_engine.start_calls), len(window_engine.start_calls) == 1)


# --- WP2 (#170): a held window emission commits no paging until it lands ---

recipe = default_recipe('Window State')
engine, state, _calls = make_engine()
source = source_of(engine, recipe)
source.candidates.extend([post(2), post(1)], 'scope')
source._cursor, source._has_more = '1', True
source.newest_scope_id = '2'
source._window_token = 'token'
source._window_running = True
source.window_epoch = 0
source.window_listener = lambda *_args: None      # holds the emission
emission = stages.FeedResult(
    items=[post(50)], next_page_max_id='50', has_more=True,
    scope_oldest_id='50', scope_items=[post(50)],
    score_map={'50': 1.0}, kitchen_meta={},
    logger=SimpleNamespace(record=None), author_counts={},
    instance_counts={})
source._on_window_page('token', emission, 1)
check('a held window emission leaves the committed cursor alone (%r)'
      % source.cursor, source.cursor == '1')
check('a held window emission puts no row in the candidate pool (has 50: %s)'
      % ('50' in source.candidates), '50' not in source.candidates)
check('a held emission is staged for the list to commit (%r)'
      % (getattr(source, '_window_staged', None),),
      getattr(source, '_window_staged', None) is not None)
try:
    source.commit_window(0, emission, 1)
    committed = True
except AttributeError:
    committed = False
check('committing the emission moves the cursor with its rows (%r)'
      % source.cursor,
      committed and source.cursor == '50' and '50' in source.candidates)
source.close()

# --- N17: an edit of a post absent from the pool is journaled -------------


def finish_or_error(source, task):
    """The rows a task answered, or the GLib.Error it refused with."""
    try:
        return source.finish(task)
    except GLib.Error as error:
        return error


def held_edit(newer_item):
    """A held refresh; an edit lands before its scope page does."""
    started, release = threading.Event(), threading.Event()

    def late_scope(min_id, count):
        started.set()
        release.wait(10)
        return [newer_item] if newer_item is not None else []

    engine, _state, _calls = make_engine()
    engine.fetch_newer_scope = late_scope
    engine.audit = True
    engine.persist_log = True
    source = source_of(engine, default_recipe('Absent'))
    source.candidates.extend([post(1)], 'scope')
    source.visible_ids = {'1'}
    outcomes = []
    source.recompose(lambda _s, task, _d: outcomes.append(
        finish_or_error(source, task)), visible_ids=source.visible_ids)
    started.wait(5)
    reported = source.update_candidate(post(2, content='edited-live'))
    release.set()
    pump_until(lambda: outcomes, seconds=20)
    pool = {text_id(status): status
            for status in source.candidates.ordered_statuses()}
    record = source.last_audit or {}
    return reported, pool, record


reported, pool, record = held_edit(post(2, content='stale-fetch'))
reconciliation = record.get('reconciliation') or {}
check('N17 an edit of a post the refresh fetched is replayed over the '
      'stale payload (reported %r, %r)'
      % (reported, (pool.get('2') or {}).get('content')),
      reported is False
      and 'edited-live' in (pool.get('2') or {}).get('content', ''))
check('N17 the reconciliation names the edit (%r)'
      % (reconciliation.get('edited'),),
      reconciliation.get('edited') == ['2'])
reported, pool, record = held_edit(None)
check('N17 an edit of a post the refresh never fetched is not recorded '
      '(reported %r, %r)'
      % (reported, record.get('reconciliation')),
      reported is False and 'reconciliation' not in record)
engine.shutdown()

# A journaled edit of a post the refresh had not fetched is still kept
# for precedence: a later stale window copy in the same refresh loses to
# it, and touching that row makes the edit part of the reconciliation.
engine, _state, _calls = make_engine()
engine.audit = True
engine.persist_log = True
started, release = threading.Event(), threading.Event()


def late_newer(min_id, count):
    started.set()
    release.wait(10)
    return []


engine.fetch_newer_scope = late_newer
source = source_of(engine, default_recipe('Late Window'))
source.candidates.extend([post(1)], 'scope')
source.visible_ids = {'1'}
outcomes = []
source.recompose(lambda _s, task, _d: outcomes.append(
    finish_or_error(source, task)), visible_ids=source.visible_ids)
started.wait(5)
reported = source.update_candidate(post(2, content='edited-live'))
emission = stages.FeedResult(
    items=[post(2, content='stale-window'), post(9)],
    next_page_max_id='9', has_more=True, scope_oldest_id='9',
    scope_items=[post(2, content='stale-window'), post(9)],
    score_map={'2': 1.0, '9': 1.0}, kitchen_meta={},
    logger=SimpleNamespace(record=None), author_counts={},
    instance_counts={})
source.commit_window(source.window_epoch, emission, 1)
release.set()
pump_until(lambda: outcomes, seconds=20)
rows = {text_id(status): status for status in
        (outcomes[0] if outcomes and isinstance(outcomes[0], list) else ())}
pool = {text_id(status): status
        for status in source.candidates.ordered_statuses()}
record = source.last_audit or {}
reconciliation = record.get('reconciliation') or {}
check('N17 an edit of a post absent before a later window copy still wins '
      'in the rows and the pool (%r / %r)'
      % ((rows.get('2') or {}).get('content'),
         (pool.get('2') or {}).get('content')),
      reported is False
      and 'edited-live' in (rows.get('2') or {}).get('content', '')
      and 'edited-live' in (pool.get('2') or {}).get('content', '')
      and 'stale-window' not in (rows.get('2') or {}).get('content', '')
      and 'stale-window' not in (pool.get('2') or {}).get('content', ''))
check('N17 a later window copy makes the journaled edit part of the '
      'reconciliation (%r)' % (reconciliation.get('edited'),),
      reconciliation.get('edited') == ['2'])
engine.shutdown()

sys.exit(1 if failures else 0)
