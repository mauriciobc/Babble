# SPDX-License-Identifier: GPL-3.0-or-later
"""TimelinePage source over a Feed Chef cook.

TimelinePage asks a source for pages with ``fetch(params, callback,
cancellable)`` and decodes the answer with ``finish(result)``. A cook is
not an id-paged read: its older pages continue from the scope's own
cursor (``FeedResult.scope_oldest_id``), not from the oldest id on screen,
which a merged hashtag or More Like This post would pull too far back. The
source therefore ignores TimelinePage's cursor and keeps its own.

A refresh is not a first-page cook: ``recompose()`` sends the newer-than
deltas (through ``FeedEngine.refresh_candidates``) over a copy of the
retained candidate pool and ranks the union again. The source owns the
pool (``candidates``) and the newest scope high-water mark
(``newest_scope_id``); it commits either only when the result is still
current, so a failed or superseded refresh changes nothing. The page
applies the result with ``TimelineModel.replace_ordered()``, never
``clear()``.
"""

import logging
import time
import uuid
from functools import partial

from gi.repository import Gio, GLib

from .feedchef import candidates as candmod
from .feedchef import pulse as pulsemod
from .feedchef.engine import ScopeFetchError
from .feedchef.network_reach import (FollowListError, graph_depth,
                                    reads_follow_graph)
from .feedchefrefreshjournal import canonical_items
from .feedchefrefreshsource import (COOK_COUNT, WINDOW_RESTART_GUARD_S,
                                    SourceRefresh, _Cook, _WindowEmission,
                                    _batch, viewer_hides)
from .feedchef.smartmerge import SCORE_MODEL, ScoreCache
from .feedchef.stages import CookMode
from .feedchefpeek import SourcePeek
from .i18n import gettext as _

_log = logging.getLogger('babble.feedchef')

# A page the diet and the kitchen emptied is followed by the next older one
# rather than shown as the end, up to this many times in a row.
MAX_EMPTY_HOPS = 3

# The audit records of the last pages of a cook kept for Why This Post?.
AUDIT_PAGES = 10


class FeedChefSource(SourceRefresh, SourcePeek):
    """Source protocol of ``TimelinePage`` over ``FeedEngine.process_feed``.

    ``paging = 'cook'`` is neither 'id' nor 'link': TimelinePage then does
    not trim the list (the dropped tail could not be fetched again by an id)
    and refreshes by since_id, which this source does not read. A first
    page (no ``max_id``) is ``CookMode.FIRST``, an older one
    ``CookMode.OLDER`` from the scope cursor of the last result (an empty
    batch once the engine reports no more), and the reader's refresh is a
    ``CookMode.RECOMPOSE`` request (``recompose()``, from ``SourceRefresh``)
    rather than another first page.
    """

    paginated = True
    paging = 'cook'
    # What a peek (feedchefpeek) cooks, and how many audit pages are kept.
    peek_count = COOK_COUNT
    peek_hide = staticmethod(viewer_hides)
    audit_keep = AUDIT_PAGES

    def ensure_preload(self):
        """Start loading the follow graph, once for each engine, at the
        depth the recipe asks for (a shallower walk already running is
        deepened by the engine). A page restored from the cache starts none
        (the follow list is the most expensive part of a cook): it is
        started by the first cook, older page or peek the page asks of the
        source."""
        engine = self.engine
        # Nothing reads the graph (no reach filter, no Connections): the
        # walk would spend up to 40 requests against the rate limit for
        # nothing. Nothing is marked then, so a later call on this engine
        # with a recipe that does read it is not swallowed.
        if not reads_follow_graph(self.recipe):
            return
        wanted = graph_depth(self.recipe)
        if self._preloaded is engine and self._preload_depth >= wanted:
            return
        self._preloaded = engine
        self._preload_depth = wanted
        engine.init_preload(wanted)

    def __init__(self, engine, recipe):
        self.engine = engine
        self._preloaded = None
        self._preload_depth = 0
        self.recipe = recipe
        # Called with the stage name as the engine finishes a stage; set by
        # the page with a weak method, so the source never holds the page.
        self.stage_listener = None
        self._cursor = None
        self._has_more = False
        self._active = None
        # The candidate pool and the newest-than mark (SourceRefresh); every
        # raw post a fetch returned, visible or not (D1).
        self._refresh_init()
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
        # Whether the last window fetch reached its end (the cutoff or an
        # empty page) for the recipe identity ``_window_complete_key``
        # holds: a complete window is never started again for the same
        # recipe (E). A cancelled, failed or timed-out one is not complete
        # and still gets its backfill.
        self._window_complete = False
        self._window_complete_key = None
        # The final facts of the last window fetch that ran for this
        # session (tests and diagnostics; the Kitchen Report reads the
        # per-record ``window`` field of the audit instead).
        self.window_facts = None
        self._peek_init()

    def snapshot_state(self, visible_ids=None, *, include_hidden=True):
        """The cook session a restored list continues from, with its pool.

        The candidate keys (``newest_scope_id``, ``hidden_candidates``,
        ``candidate_count`` and ``overflow``) come from ``SourceRefresh``:
        the cache controller must skip persistence while ``overflow`` is
        true rather than cut old visible posts (maintainer, 2026-11-29).
        With *include_hidden* False the O(pool) half is left to the cache
        worker (finding F9)."""
        state = {
            'cursor': self._cursor,
            'has_more': bool(self._has_more),
            # Only an empty page ends the scope (``pantry.scope_has_more``);
            # a snapshot without this key may have stopped at a short one.
            'end_by': 'empty_page',
            'stalled': bool(self.stalled),
            'author_counts': dict(self._author_counts),
            'instance_counts': dict(self._instance_counts),
            'cook_id': self._cook_id,
            'page_index': self._page_index,
            'fire_ids': sorted(str(sid) for sid in self.fire_ids),
            'audits': self._audits[-self.audit_keep:],
            'last_audit': self.last_audit,
            'score_model': SCORE_MODEL,
            'scores': [list(row) for row in self.scores.entries()],
            'shown': sorted(self.shown),
            'merged_peek_ids': sorted(self.merged_peek_ids),
            # The time window the session's backfill completed for (E): a
            # restored list does not fetch past its cutoff again.
            'window_complete': bool(self._window_complete),
            'window_complete_key': list(self._window_complete_key)
            if self._window_complete_key is not None else None,
        }
        state.update(self.snapshot_candidate_state(
            visible_ids, include_hidden=include_hidden))
        return state

    @property
    def cacheable(self):
        """Whether the list shown is the recipe's own cook: false after an
        A/B arm's page, which is not the reader's recipe."""
        return not self._last_variant

    def restore_state(self, state, visible_statuses=None):
        """Take the list's paging, explanation and candidate state from a
        cache hit; nothing is requested and nothing is set before every part
        is checked, so a damaged snapshot raises and leaves the source as it
        was.

        *visible_statuses* are the snapshot's ``posts``: the pool is rebuilt
        from them plus ``hidden_candidates``, a visible id winning a
        duplicate. The normal cap applies on restore (a refresh's in-memory
        overflow is never written): hidden candidates are dropped
        oldest-first to fit it, and visible posts alone past it are refused.
        A version-1 snapshot has neither hidden candidates nor a mark: its
        visible posts seed the pool and the first refresh bootstraps
        (plan §8.2)."""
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
        # No marker: the rows are the old scale (a score already faded at
        # another clock). Drop them. The posts themselves still restore.
        # A marked snapshot loads five-field rows, and a three-field row
        # inside one (no date, no fade) as well.
        if state.get('score_model') == SCORE_MODEL:
            scores.restore(state.get('scores'))
        # The candidate part validates before anything is set (SourceRefresh).
        self.restore_candidate_state(state, visible_statuses)
        self._cursor = cursor
        # An older snapshot read a short page as the end: with a cursor,
        # its list asks once more, and an empty page settles it.
        self._has_more = bool(state.get('has_more')) or (
            cursor is not None and state.get('end_by') != 'empty_page')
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
        # The completed backfill the snapshot carries, if any (E): a key
        # that is not a (recipe id, hours) pair is ignored, and a
        # snapshot without the keys restores an unfinished window.
        self._window_complete = bool(state.get('window_complete'))
        key = state.get('window_complete_key')
        if (isinstance(key, (list, tuple)) and len(key) == 2
                and isinstance(key[0], str)
                and (key[1] is None
                     or (isinstance(key[1], (int, float))
                         and not isinstance(key[1], bool)))):
            self._window_complete_key = (key[0], key[1])
        else:
            self._window_complete = False
            self._window_complete_key = None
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
        """True when the page just shown had its heat cut trimmed to leave
        four posts, and this cook session has not said so yet (it is said
        once, not on every page); else None."""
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
        # A first page starts from nothing but changes nothing here until
        # its page lands (_on_done): one that fails or is cancelled leaves
        # the session as it was, and the older pages go on from its cursor.
        cook = _Cook(
            task, cancellable, CookMode.OLDER if older else CookMode.FIRST,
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
        self._window_staged = None
        self._window_held = False
        self._window_dropped = False
        self._window_late_facts = None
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
        # Whatever cooks next is another cook: not the old one's recipe,
        # and not the window fetch that ended for it (E).
        self._session_recipe = None
        self._window_complete = False
        self._window_complete_key = None
        # The window fetch dies with the engine's cancel below; its
        # emissions must not land on a closed page.
        self._window_token = None
        self._window_running = False
        self._window_staged = None
        self._window_held = False
        self._window_dropped = False
        self._window_late_facts = None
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
            mode=None if hops else cook.mode,
            # Only a cook of the A/B optimizer says which arm it is.
            **({'variant': cook.tag} if cook.tag else {}))

    def _settle(self, cook):
        cook.done = True
        if cook.handler and cook.cancellable is not None:
            cook.cancellable.disconnect(cook.handler)
            cook.handler = 0

    def _cancelled(self, cook):
        # The cancellable keeps every connected handler, so the one that
        # fired must be disconnected or it holds this source (and the
        # cook's partial) for as long as the task keeps it. It cannot be
        # done here: Gio.Cancellable emits ``cancelled`` under its own
        # lock, and disconnecting from inside that emission deadlocks. The
        # idle runs once the cancel has unwound, and ``_settle`` is
        # idempotent.
        if cook.done:
            return
        cook.done = True
        if self._active is cook:
            self._active = None
            # A refresh keeps the filling time window (F8, N14); only a
            # cook or a close ends it. A fake without the flag still works.
            try:
                self.engine.cancel(window=cook.mode != CookMode.RECOMPOSE)
            except TypeError:
                self.engine.cancel()
        cook.task.return_error_if_cancelled()
        GLib.idle_add(self._settle, cook)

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
        if cook.mode != CookMode.OLDER:
            self._maybe_start_window(cook, result)
        if cook.tag and cook.mode != CookMode.OLDER \
                and self.variant_listener is not None:
            self.variant_listener(cook.tag,
                                  getattr(result.logger, 'record', None))
        self.stalled = bool(not result.items and has_more)
        self._settle(cook)
        self._active = None
        cook.task.return_value(_batch(list(result.items)))

    # The time window

    def _window_key(self, recipe):
        """The identity a completed backfill is valid for: the recipe's
        own window. Its time window is what the fetch reads; the recipe
        id keeps two recipes apart."""
        return (str(getattr(recipe, 'id', '') or ''),
                recipe.pantry.time_window_hours)

    def _maybe_start_window(self, cook, result):
        """Start the time-window backfill after the session's first page
        (Moshidon ``INITIAL_FAST`` + ``timeWindowHours != null``): the
        fast path showed the newest page of the scope, and further pages
        are fetched and cooked as emissions (``feedchef.window``). No
        window on the recipe means no backfill — older posts come from
        scroll pagination. An experiment's arm does not backfill: its
        arms are compared page for page.

        A refresh over a restored list calls this too, so a window that
        never started — or one whose fetch was cut short (cancelled,
        failed, timed out) — has a backfill. A running fetch is never
        replaced, a burst of refreshes does not restart it again and
        again (finding F8), and one whose fetch reached its end for this
        recipe (the cutoff or an empty page) does not start again: the
        reader already has the whole window."""
        recipe = cook.recipe if cook.recipe is not None else self.recipe
        if (recipe is None or cook.tag is not None
                or not recipe.pantry.time_window_hours
                or self._cursor is None):
            return
        if self._window_running:
            return
        if getattr(self.engine, '_window', None) is not None:
            return
        now = time.monotonic()
        if now - self._last_window_start < WINDOW_RESTART_GUARD_S:
            return
        key = self._window_key(recipe)
        if self._window_complete:
            if self._window_complete_key == key:
                return
            # The recipe's window changed since the fetch ended: the
            # completion does not cover it, and the new window is fetched.
            self._window_complete = False
        self._last_window_start = now
        has_more = bool(result.has_more and self._cursor)
        # Token before submit: a sync ui_idle (tests) or a fast first
        # page must not land before the guard is armed, or every
        # emission is dropped and has_more stays the fast path's
        # (False when that page was short) — the reader then cannot
        # page on below the window.
        token = self._window_token = object()
        self._window_running = True
        # A fetch in flight is not the completed one: what it ends as
        # decides completion (``_on_window_done``).
        self._window_complete = False
        self._window_complete_key = key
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
        """A page of the window fetch, cooked over everything so far.

        Nothing is committed here: the listener (the page's
        ``WindowController``) applies the rows now or holds them behind the
        pill, and ``commit_window`` moves the cursor with them. With no
        listener there is no list to wait for, so it commits at once
        (finding F4b, #170)."""
        if token is not self._window_token:
            return
        staged = _WindowEmission(self.window_epoch, result, page_index)
        self._window_staged = staged
        listener = self.window_listener
        if listener is None:
            self.commit_window(staged.epoch, result, page_index)
            return
        listener(staged.epoch, result, page_index)

    def hold_window(self, epoch):
        """The list holds the emission behind the pill: its paging waits."""
        if epoch == self.window_epoch:
            self._window_held = True

    def drop_window(self):
        """Forget an emission the list will never show. Nothing was
        committed for it, so the cursor stays where the rows ended and
        the backfill is not complete (E): its pages are fetched again."""
        if self._window_staged is not None:
            self._window_dropped = True
            self._window_complete = False
        self._window_staged = None
        self._window_held = False
        self._window_late_facts = None

    def commit_window(self, epoch, result, page_index):
        """Make a window emission the session's paging state, as its items
        land in the list. False (and nothing changed) when a later cook or
        a close has made it stale."""
        if epoch != self.window_epoch:
            return False
        self._window_staged = None
        self._window_held = False
        self._window_dropped = False
        self._cursor = result.scope_oldest_id
        self._has_more = bool(result.has_more and result.scope_oldest_id)
        self._author_counts = dict(result.author_counts or {})
        self._instance_counts = dict(
            getattr(result, 'instance_counts', None) or {})
        self._page_index = page_index
        self._absorb_result(result)
        # The fetch's final paging outranks an emission that was held past
        # its end; with it, the fetch's own end completes the window (E).
        facts, self._window_late_facts = self._window_late_facts, None
        if facts is not None:
            if facts.cursor:
                self._cursor = facts.cursor
            self._has_more = bool(facts.has_more and self._cursor)
            self._window_complete = facts.stopped_reason \
                in ('hit_cutoff', 'empty_page')
        # The list grows in the kitchen's order: not a pause.
        self.stalled = False
        self._journal_add('window', items=list(result.items),
                          cursor=self._cursor, has_more=self._has_more,
                          counts=dict(self._author_counts),
                          servers=dict(self._instance_counts))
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
        # The fetch's own end decides whether the window is complete for
        # the recipe it ran for: the cutoff or an empty page is the whole
        # window read (E). A cancelled, failed or timed-out one is not,
        # and still gets its backfill. Complete means the terminal paging
        # actually landed in the source: while an emission is held (or
        # one was dropped) the cursor must not run ahead of the rows, or
        # paging on skips them (finding F4b) — a held one completes when
        # it commits (``commit_window``); a dropped one never read as
        # complete, and its pages are fetched again by the next backfill.
        clean_stop = (not _cancelled
                      and facts.stopped_reason
                      in ('hit_cutoff', 'empty_page'))
        if self._window_staged is not None:
            self._window_late_facts = facts
        elif self._window_dropped:
            _log.debug('feedchef: a window page was dropped; keeping the '
                       'committed cursor %r, the backfill is owed again',
                       self._cursor)
            self._window_dropped = False
            self._window_complete = False
        else:
            if facts.cursor:
                self._cursor = facts.cursor
            self._has_more = bool(facts.has_more and self._cursor)
            self._window_complete = clean_stop
        self._window_ended()

    def _keep_audit(self, cook, result):
        """Remember the record of the page about to be shown; a new cook
        session forgets the pages of the cook it replaces, its candidates
        and its older newer-than mark, and seeds both from this first
        page (its raw scope items are a successful scope fetch)."""
        self._cook_id = cook.cook_id
        self._last_variant = cook.tag
        self._page_index = cook.page_index
        if cook.mode != CookMode.OLDER:
            self._session_recipe = cook.recipe
            self._audits = []
            self.fire_ids = set()
            self._heat_said = False
            self.scores.clear()
            self.shown.clear()
            self._peek_serial = 0
            self.merged_peek_ids.clear()
            self.window_facts = None
            # A new cook session starts its window over: the backfill the
            # fetch it replaces completed was for that session (E). A
            # pull-to-refresh reaches ``_on_recomposed`` instead and
            # keeps the completion; a recipe edit arrives here as a
            # first page on a fresh engine.
            self._window_complete = False
            self._window_complete_key = None
            # A new cook session starts at the fixed cap: an in-memory
            # overflow from a refresh is never inherited (finding F1).
            self.candidates = candmod.CandidatePool(
                cap=candmod.DEFAULT_CAP)
            # A new session starts its hashtag marks over with its pool: a
            # mark from the pool it replaced would skip posts it dropped.
            self.hashtag_marks = {}
            # A first page is a successful scope fetch: the next refresh
            # asks from its newest entry instead of refetching the same
            # page. An older page and a window emission never move it,
            # and a version-1 restore leaves it unknown (bootstrap).
            self.newest_scope_id = candmod.newest_scope_id(
                result.scope_items)
        self._absorb_result(result)

    def _absorb_result(self, result, *, ingest=True):
        """The shown-page bookkeeping a cook page and a window emission
        share: the raw posts of the page's sources into the candidate pool
        (unless *ingest* is False: a recomposition brings its own merged
        pool), the caches of scores and shown posts, the Hot badges, the
        heat step the page fell back to, the audit record, and the peek
        held against the counts the page replaced."""
        if ingest:
            self._ingest_candidates(result)
        pulsemod.commit(self.engine, result)
        self._canonical_result(result)
        self.cache_page(result)
        self.fire_ids.update(
            (result.kitchen_meta.get('fire') or {}).get('ids') or ())
        self._heat_fallback = next(
            (True for row in result.kitchen_meta.get('heat_steps') or ()
             if row.get('trimmed')), None)
        record = getattr(result.logger, 'record', None)
        if record is not None:
            self.last_audit = record
            self._audits = (self._audits + [record])[-AUDIT_PAGES:]
        # The counts moved: a peek made against the old ones is stale.
        self._rev += 1
        self._peek_drop()
        if self.peek_listener is not None:
            self.peek_listener(None)

    def _canonical_result(self, result):
        """Every payload the page will show becomes the pool's own object
        (N13): viewer state made on a row is then the pool's, and the next
        refresh ranks exactly what the row shows."""
        names = ('items', 'scope_items', 'hashtag_posts', 'more_like_this')
        batches = [list(getattr(result, name, None) or ()) for name in names]
        flat = [status for batch in batches for status in batch]
        if not flat:
            return
        bound = canonical_items(self.candidates, flat, self.visible_ids)
        start = 0
        for name, batch in zip(names, batches, strict=True):
            setattr(result, name, bound[start:start + len(batch)])
            start += len(batch)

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
