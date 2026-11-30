# SPDX-License-Identifier: GPL-3.0-or-later
"""TimelinePage source over a Feed Chef cook.

TimelinePage asks a source for pages with ``fetch(params, callback,
cancellable)`` and decodes the answer with ``finish(result)``. A cook is
not an id-paged read: its older pages continue from the scope's own
cursor (``FeedResult.scope_oldest_id``), not from the oldest id on screen,
which a merged hashtag or More Like This post would pull too far back. The
source therefore ignores TimelinePage's cursor and keeps its own.
"""

import datetime
import logging
import uuid
from dataclasses import dataclass, field
from functools import partial

from gi.repository import Gio, GLib, GObject

from . import filterrules
from .feedchef.engine import ScopeFetchError
from .feedchef.network_reach import FollowListError
from .feedchef.smartmerge import ScoreCache
from .feedchefpeek import SourcePeek
from .i18n import gettext as _

_log = logging.getLogger('babble.feedchef')

# Posts asked of the engine for one page.
COOK_COUNT = 40
# A page the diet and the kitchen emptied is followed by the next older one
# rather than shown as the end, up to this many times in a row.
MAX_EMPTY_HOPS = 3


def viewer_hides(status, now=None):
    """Whether the viewer's own filters hide *status* in this timeline.

    The filter context is the one TimelinePage gives a source that has no
    path (``timelinepage.filter_context_for``): the home one. Only the
    action 'hide' counts; a 'warn' or 'blur' post stays in the page, which
    shows it collapsed or covered with a Show Anyway button. Called by the
    engine before the kitchen, so a hidden post uses no one's slot of
    "Limit Posts per Person". *now* is the page's one clock reading, which
    the engine passes (``takes_now``)."""
    rule = filterrules.strongest(
        status, filterrules.HOME,
        now or datetime.datetime.now(datetime.timezone.utc))
    return rule is not None and rule[0] == filterrules.HIDE


viewer_hides.takes_now = True

# The audit records of the last pages of a cook kept for Why This Post?.
AUDIT_PAGES = 10


def _disconnect(cancellable, handler):
    cancellable.disconnect(handler)
    return GLib.SOURCE_REMOVE


def _batch(items):
    """A Python list as a task value: a plain list cannot go through
    ``Gio.Task.return_value``, a PYOBJECT GValue can."""
    return GObject.Value(GObject.TYPE_PYOBJECT, items)


@dataclass(slots=True, eq=False)
class _Cook:
    """One ``fetch()``: its task, and whether it is still open.

    ``counts`` are the person counts the next hop of this cook starts from
    (the session's, or none for a refresh), ``servers`` the same for the
    servers of the posts (the 'instance' dimension of "Limit Posts per
    Person"). ``cook_id`` is the session this page belongs to (a refresh
    starts a new one), ``recipe`` what it cooks (the reader's, or an
    experiment's arm) and ``tag`` the variant tag the audit records."""

    task: object
    cancellable: object
    older: bool
    counts: dict
    cook_id: str = ''
    page_index: int = 0
    servers: dict = field(default_factory=dict)
    recipe: object = None
    tag: object = None
    handler: int = 0
    done: bool = False


class FeedChefSource(SourcePeek):
    """Source protocol of ``TimelinePage`` over ``FeedEngine.process_feed``.

    ``paging = 'cook'`` is neither 'id' nor 'link': TimelinePage then does
    not trim the list (the dropped tail could not be fetched again by an id)
    and refreshes by since_id, which this source does not read. A refresh
    (no ``max_id``) cooks the first page again; an older page cooks from the
    scope cursor of the last result, and is an empty batch once the engine
    reports no more."""

    paginated = True
    paging = 'cook'
    # What a peek (feedchefpeek) cooks, and how many audit pages are kept.
    peek_count = COOK_COUNT
    peek_hide = staticmethod(viewer_hides)
    audit_keep = AUDIT_PAGES

    def ensure_preload(self):
        """Start loading the follow list, once for each engine. A page
        restored from the cache starts none (the follow list is the most
        expensive part of a cook): it is started by the first cook, older
        page or peek the page asks of the source."""
        engine = self.engine
        if self._preloaded is engine:
            return
        self._preloaded = engine
        start = getattr(engine, 'init_preload', None)
        if start is not None:
            start()

    def __init__(self, engine, recipe):
        self.engine = engine
        self._preloaded = None
        self.recipe = recipe
        # Called with the stage name as the engine finishes a stage; set by
        # the page with a weak method, so the source never holds the page.
        self.stage_listener = None
        self._cursor = None
        self._has_more = False
        self._active = None
        # The last batch was empty after MAX_EMPTY_HOPS hops and the
        # scope still has older posts: not the end, only a pause.
        self.stalled = False
        # Posts per person shown so far in this cook session (first page
        # and every older one): "Limit Posts per Person" caps the whole
        # session, and a refresh starts it again.
        self._author_counts = {}
        self._instance_counts = {}
        # Why the last cook failed: 'follow-list' or None.
        self.error_kind = None
        self._cook_id = ''
        self._page_index = -1
        # The audit records of the pages shown (newest last) and the last
        # one; the engine builds them, the source only keeps them.
        self.last_audit = None
        self._audits = []
        # The posts of the shown pages that wear the Hot badge (the ids of
        # the timeline's entries), and the heat step the last page fell back
        # to, until the page has said so once in this cook session.
        self.fire_ids = set()
        self._heat_fallback = None
        self._heat_said = False
        # An A/B arm's page is not the reader's recipe: never cache it as
        # the recipe's own list.
        self._last_variant = None
        # The A/B optimizer's two hooks, set by the page with weak
        # methods: ``planner()`` is asked what a refresh cooks (an
        # ``optimizer.Plan``, or None for the recipe as it is) and
        # ``variant_listener(tag, record)`` hears of a tagged page that was
        # shown. A load-more and a peek never ask, and cook the recipe the
        # session's first page was cooked from.
        self.planner = None
        self.variant_listener = None
        self._session_recipe = None
        # The time window's background fetch (``feedchef.window``), started
        # after the session's first page: the generation it runs under,
        # whether it is out, and the listener the page sets (with a weak
        # method) for each emission it cooks.
        self.window_listener = None
        # Called when a window fetch ends (done or failed): its final paging
        # is state a save has to write (the post cache's ``schedule``).
        self.window_end_listener = None
        self._window_token = None
        self._window_running = False
        # Counts the cook sessions' starts (every fetch, older pages
        # included) and closes: a window emission carries the value it was
        # made under and ``commit_window`` refuses one that is not current.
        self.window_epoch = 0
        # An emission was handed to the listener and has not landed yet
        # (the reader is scrolled down): the fetch's final paging waits
        # for it, so the cursor never runs ahead of the list.
        self._window_held = False
        # The final facts of the last window fetch that ran for this
        # session (tests and diagnostics; the Kitchen Report reads the
        # per-record ``window`` field of the audit instead).
        self.window_facts = None
        self._peek_init()

    def snapshot_state(self):
        """The cook session a restored list has to continue from."""
        return {
            'cursor': self._cursor,
            'has_more': bool(self._has_more),
            'stalled': bool(self.stalled),
            'author_counts': dict(self._author_counts),
            'instance_counts': dict(self._instance_counts),
            'cook_id': self._cook_id,
            'page_index': self._page_index,
            'fire_ids': sorted(str(sid) for sid in self.fire_ids),
            'audits': self._audits[-self.audit_keep:],
            'last_audit': self.last_audit,
            'scores': [[sid, score, relevance]
                       for sid, score, relevance in self.scores.entries()],
            'shown': sorted(self.shown),
            'merged_peek_ids': sorted(self.merged_peek_ids),
        }

    @property
    def cacheable(self):
        """Whether the list shown is the recipe's own cook: false after an
        A/B arm's page, which is not the reader's recipe."""
        return not self._last_variant

    def restore_state(self, state):
        """Take the list's paging and explanation state from a cache hit.
        No request is started here: the page fills the model itself.
        Everything is read and checked before anything is set, so a
        damaged snapshot raises and leaves the source as it was."""
        state = state if isinstance(state, dict) else {}
        cursor = state.get('cursor')
        author_counts = dict(state.get('author_counts') or {})
        instance_counts = dict(state.get('instance_counts') or {})
        page_index = int(state.get('page_index') or 0)
        fire_ids = set(state.get('fire_ids') or ())
        audits = list(state.get('audits') or ())
        shown = set(state.get('shown') or ())
        merged = set(state.get('merged_peek_ids') or ())
        scores = ScoreCache(keep=shown.__contains__)
        scores.restore(state.get('scores'))
        self._cursor = cursor
        self._has_more = bool(state.get('has_more'))
        self.stalled = bool(state.get('stalled'))
        self._author_counts = author_counts
        self._instance_counts = instance_counts
        self._cook_id = str(state.get('cook_id') or '')
        self._page_index = page_index
        self.fire_ids = fire_ids
        self._audits = audits
        self.last_audit = state.get('last_audit')
        self.shown = shown
        self.scores = scores
        self.merged_peek_ids = merged
        self._session_recipe = self.recipe
        self.error_kind = None
        self._heat_fallback = None
        # A restored page has already had its one heat explanation.
        self._heat_said = True
        self._rev += 1

    def audit_for(self, status_id):
        """The audit entry of a post of the shown pages, with the page's
        record around it: ``(entry, record)``, or None when there is
        none (a post that is not from this cook, or an engine without an
        audit)."""
        wanted = str(status_id or '')
        for record in reversed(self._audits):
            for entry in record.get('posts') or []:
                if entry.get('id') == wanted:
                    return entry, record
        return None

    def cook_audits(self):
        """The audit records of the pages the last cook showed, oldest
        first (a refresh starts the list again)."""
        return list(self._audits)

    def heat_fallback(self):
        """(step asked for, step used) when the page just shown stepped
        down, and this cook session has not said so yet (it is said once,
        not on every page); else None."""
        found, self._heat_fallback = self._heat_fallback, None
        if found is None or self._heat_said:
            return None
        self._heat_said = True
        return found

    @property
    def cursor(self):
        """The scope's own cursor: where the next older cook starts."""
        return self._cursor

    @property
    def has_more(self):
        """Whether the scope has older posts below the cursor."""
        return bool(self._has_more)

    def active_tag(self):
        """The variant tag of the cook in flight, or None (no cook, or the
        reader's own recipe)."""
        cook = self._active
        return cook.tag if cook is not None and not cook.done else None

    @property
    def busy(self):
        """A cook, a peek or a window fetch is out: another would
        supersede it."""
        return (self._active is not None or self._peek_token is not None
                or self._window_running)

    def fetch(self, params, callback, cancellable=None):
        task = Gio.Task.new(None, cancellable, callback, None)
        older = 'max_id' in params
        if cancellable is not None and cancellable.is_cancelled():
            task.return_error_if_cancelled()
            return
        if older and not (self._has_more and self._cursor):
            task.return_value(_batch([]))
            return
        self.ensure_preload()
        if older:
            recipe, tag = self._session_recipe or self.recipe, None
        else:
            plan = self.planner() if self.planner is not None else None
            recipe, tag = (self.recipe, None) if plan is None \
                else (plan.recipe, plan.tag)
        # A refresh starts from nothing but changes nothing here until its
        # page lands (_on_done): one that fails or is cancelled leaves the
        # session as it was, and the older pages go on from its cursor.
        cook = _Cook(
            task, cancellable, older,
            dict(self._author_counts) if older else {},
            self._cook_id if older else uuid.uuid4().hex[:12],
            self._page_index + 1 if older else 0,
            dict(self._instance_counts) if older else {}, recipe, tag)
        # A cook this one supersedes, whose request nobody cancelled, is
        # answered now: a Gio.Task left unanswered is never finished.
        previous, self._active = self._active, cook
        if previous is not None and not previous.done:
            self._abort(previous)
        if cancellable is not None:
            cook.handler = cancellable.connect(partial(self._cancelled, cook))
        self.error_kind = None
        # A peek in flight is cancelled by this cook (one engine, one
        # worker); a refresh also ends the session the held one belongs to.
        self._peek_token = None
        if not older:
            self._peek_forget()
        # A new cook supersedes the window fetch: its emissions never
        # land (the engine stops it; the token here drops a late one).
        # Clear running too: a variant-arm cook (or any cook that does
        # not start a new window) would otherwise leave busy True
        # forever, and peeks would be refused for the rest of the page.
        self._window_token = None
        self._window_running = False
        self._window_held = False
        self.window_epoch += 1
        self._start(cook, self._cursor if older else None, 0)

    def finish(self, result):
        """The statuses of the page, in kitchen order. Raises GLib.Error
        when the cook failed or was cancelled."""
        _ok, items = result.propagate_value()
        return items

    def close(self):
        """Stop the cook in flight; a task still open answers CANCELLED
        (a Gio.Task must be answered).

        That answer is dropped silently only when the page's request scope
        has already cancelled or superseded the request, which cancels the
        task through its cancellable first and leaves nothing open here.
        The page therefore ends its generation before it calls this
        (``_close_paging_scope()`` on dispose, ``_scope.begin()`` when
        it cooks another recipe); otherwise the reader would be shown an
        error page for something they did."""
        self._peek_token = None
        self._peek_drop()
        # Whatever cooks next is another cook: not the old one's recipe.
        self._session_recipe = None
        # The window fetch dies with the engine's cancel below; its
        # emissions must not land on a closed page.
        self._window_token = None
        self._window_running = False
        self._window_held = False
        self.window_epoch += 1
        cook, self._active = self._active, None
        self.engine.cancel()
        if cook is not None and not cook.done:
            self._abort(cook)

    def _abort(self, cook):
        self._settle(cook)
        cook.task.return_error(GLib.Error(
            'Cancelled', 'g-io-error-quark', int(Gio.IOErrorEnum.CANCELLED)))

    def _start(self, cook, max_id, hops):
        self.engine.process_feed(
            cook.recipe, max_id=max_id, count=COOK_COUNT,
            on_stage=partial(self._on_stage, cook),
            on_done=partial(self._on_done, cook, hops),
            on_error=partial(self._on_error, cook),
            author_counts=dict(cook.counts), hide=viewer_hides,
            cook_id=cook.cook_id, page_index=cook.page_index, hop=hops,
            instance_counts=dict(cook.servers),
            # Only a cook of the A/B optimizer says which arm it is.
            **({'variant': cook.tag} if cook.tag else {}))

    def _settle(self, cook):
        cook.done = True
        if cook.handler and cook.cancellable is not None:
            cook.cancellable.disconnect(cook.handler)
            cook.handler = 0

    def _cancelled(self, cook):
        if cook.done:
            return
        cook.done = True
        # This runs inside the cancellable's "cancelled" emission, where
        # disconnecting a handler deadlocks: let go of it from an idle.
        handler, cook.handler = cook.handler, 0
        if handler and cook.cancellable is not None:
            GLib.idle_add(_disconnect, cook.cancellable, handler)
        if self._active is cook:
            self._active = None
            self.engine.cancel()
        cook.task.return_error_if_cancelled()

    def _on_stage(self, cook, stage, _items):
        if cook.done or cook is not self._active:
            return
        if self.stage_listener is not None:
            self.stage_listener(stage)

    def _on_done(self, cook, hops, result):
        if cook.done or cook is not self._active:
            return
        cursor = result.scope_oldest_id
        has_more = bool(result.has_more and cursor)
        # Only a page that is shown counts: a cook that was cancelled
        # never gets here, so a retry does not count its posts twice.
        cook.counts = dict(result.author_counts or {})
        cook.servers = dict(getattr(result, 'instance_counts', None) or {})
        if not result.items and has_more and hops < MAX_EMPTY_HOPS:
            self._start(cook, cursor, hops + 1)
            return
        # The session is replaced as one: a refresh that failed on a later
        # hop never reaches here, and keeps the old cursor and counts.
        self._cursor = cursor
        self._has_more = has_more
        self._author_counts = cook.counts
        self._instance_counts = cook.servers
        self._keep_audit(cook, result)
        if not cook.older:
            self._maybe_start_window(cook, result)
        if cook.tag and not cook.older and self.variant_listener is not None:
            self.variant_listener(cook.tag,
                                  getattr(result.logger, 'record', None))
        self.stalled = bool(not result.items and has_more)
        self._settle(cook)
        self._active = None
        cook.task.return_value(_batch(list(result.items)))

    # The time window

    def _maybe_start_window(self, cook, result):
        """Start the time-window backfill after the session's first page
        (Moshidon ``INITIAL_FAST`` + ``timeWindowHours != null``): the
        fast path showed the newest page of the scope, and further pages
        are fetched and cooked as emissions (``feedchef.window``). No
        window on the recipe means no backfill — older posts come from
        scroll pagination. An experiment's arm does not backfill: its
        arms are compared page for page."""
        recipe = cook.recipe
        if (cook.tag is not None
                or not recipe.pantry.time_window_hours
                or self._cursor is None):
            return
        has_more = bool(result.has_more and self._cursor)
        # Token before submit: a sync ui_idle (tests) or a fast first
        # page must not land before the guard is armed, or every
        # emission is dropped and has_more stays the fast path's
        # (False when that page was short) — the reader then cannot
        # page on below the window.
        token = self._window_token = object()
        self._window_running = True
        generation = self.engine.start_window(
            recipe, cursor=self._cursor, count=COOK_COUNT,
            cook_id=cook.cook_id, page_index=cook.page_index,
            has_more=has_more,
            hide=viewer_hides,
            on_page=partial(self._on_window_page, token),
            on_error=partial(self._on_window_error, token),
            on_done=partial(self._on_window_done, token),
            **{name: list(getattr(result, name, None) or [])
               for name in ('scope_items', 'hashtag_posts',
                            'more_like_this')})
        if generation is None and self._window_token is token:
            self._window_token = None
            self._window_running = False

    def _on_window_page(self, token, result, page_index):
        """A page of the window fetch, cooked over everything so far. The
        listener decides whether it lands now or is held behind the new-posts
        pill, so nothing is committed here: the paging state moves with the
        list (``commit_window``). With no listener there is no list to wait
        for, and it commits at once."""
        if token is not self._window_token:
            return
        listener = self.window_listener
        if listener is None:
            self.commit_window(self.window_epoch, result, page_index)
            return
        self._window_held = True
        listener(self.window_epoch, result, page_index)

    def commit_window(self, epoch, result, page_index):
        """Make a window emission the session's paging state, as its items
        land in the list. False (and nothing changed) when a later cook
        or a close has made it stale."""
        if epoch != self.window_epoch:
            return False
        self._window_held = False
        self._cursor = result.scope_oldest_id
        self._has_more = bool(result.has_more and result.scope_oldest_id)
        self._author_counts = dict(result.author_counts or {})
        self._instance_counts = dict(
            getattr(result, 'instance_counts', None) or {})
        self._page_index = page_index
        self._absorb_result(result)
        # The fetch's final paging outranks an emission that was held past
        # its end.
        facts = self.window_facts
        if facts is not None and facts.cursor:
            self._cursor = facts.cursor
            self._has_more = bool(facts.has_more and self._cursor)
        # The list grows in the kitchen's order: not a pause.
        self.stalled = False
        return True

    def _on_window_error(self, token, error):
        if token is not self._window_token:
            return
        # NFR-2: the window degrades silently. The posts it fetched are
        # what the reader has; the decision log of the last emission
        # says why it stopped.
        self._window_running = False
        _log.debug('feedchef: the time window fetch failed: %s', error)
        self._window_ended()

    def _window_ended(self):
        if self.window_end_listener is not None:
            self.window_end_listener()

    def _on_window_done(self, token, facts, _cancelled):
        if token is not self._window_token:
            return
        self._window_running = False
        self.window_facts = facts
        # Always apply the fetch's final paging, even when a race or a
        # cancel dropped the last emission: hit_cutoff / max_pages leave
        # older posts below the window, and a short fast path alone
        # would have left has_more False. While an emission is held the
        # list has not got that far: ``commit_window`` applies the facts
        # when it lands.
        if not self._window_held:
            if facts.cursor:
                self._cursor = facts.cursor
            self._has_more = bool(facts.has_more and self._cursor)
        self._window_ended()

    def _keep_audit(self, cook, result):
        """Remember the record of the page about to be shown; a refresh
        forgets the pages of the cook it replaces."""
        self._cook_id = cook.cook_id
        self._last_variant = cook.tag
        self._page_index = cook.page_index
        if not cook.older:
            self._session_recipe = cook.recipe
            self._audits = []
            self.fire_ids = set()
            self._heat_said = False
            self.scores.clear()
            self.shown.clear()
            self._peek_serial = 0
            self.merged_peek_ids.clear()
            self.window_facts = None
        self._absorb_result(result)

    def _absorb_result(self, result):
        """The shown-page bookkeeping a cook page and a window emission
        share: the caches of scores and shown posts, the Hot badges, the
        heat step the page fell back to, the audit record, and the peek
        held against the counts the page replaced."""
        self.cache_page(result)
        self.fire_ids.update(
            (result.kitchen_meta.get('fire') or {}).get('ids') or ())
        self._heat_fallback = next(
            ((row['requested'], row['used'])
             for row in result.kitchen_meta.get('heat_steps') or ()
             if row['used'] != row['requested']), None)
        record = getattr(result.logger, 'record', None)
        if record is not None:
            self.last_audit = record
            self._audits = (self._audits + [record])[-AUDIT_PAGES:]
        # The counts moved: a peek made against the old ones is stale.
        self._rev += 1
        self._peek_drop()
        if self.peek_listener is not None:
            self.peek_listener(None)

    def _on_error(self, cook, error):
        if cook.done or cook is not self._active:
            return
        self._settle(cook)
        self._active = None
        if isinstance(error, ScopeFetchError):
            error = GLib.Error(
                _('The posts of this recipe did not load in time. Try '
                  'again.'),
                'g-io-error-quark', int(Gio.IOErrorEnum.TIMED_OUT))
        elif isinstance(error, FollowListError):
            self.error_kind = 'follow-list'
            error = GLib.Error(
                _('Your list of follows could not be loaded, so nothing is '
                  'shown rather than posts from people you do not follow.'),
                'g-io-error-quark', int(Gio.IOErrorEnum.FAILED))
        elif not isinstance(error, GLib.Error):
            error = GLib.Error(str(error) or 'Could not cook this recipe',
                               'g-io-error-quark',
                               int(Gio.IOErrorEnum.FAILED))
        cook.task.return_error(error)
