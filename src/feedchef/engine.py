# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed engine orchestrator — one instance per view (no account singleton)."""

from __future__ import annotations

import copy
import logging
import threading
import time
import uuid
from concurrent.futures import CancelledError, ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable

from . import candidates as candmod
from . import kitchen as kitchenmod
from . import network_reach as reachmod
from . import pantry as pantrymod
from . import refresh as refreshmod
from . import stages
from . import window as windowmod
from .recipe import FeedRecipe
from .stages import CookArgs, FeedResult
from .stages import ScopeFetchError  # the page imports it here

log = logging.getLogger('babble.feedchef')

def _main_idle(cb):
    """Default delivery: the main context, never this thread. Workers
    that drop their callbacks must not finalize their GObjects here."""
    from gi.repository import GLib
    GLib.idle_add(cb)


StageCallback = Callable[[str, list[dict[str, Any]]], None]
DoneCallback = Callable[['FeedResult'], None]
ErrorCallback = Callable[[BaseException], None]


class FeedEngine:
    """Per-view engine. ``fetch_scope(max_id, count)`` etc. injected by UI.

    The newer-than fetches (``fetch_newer_scope(min_id, count)`` and
    ``fetch_newer_hashtag(tag, min_id, count)``) are the refresh deltas;
    they are optional so a view (and every older test fake) that only
    knows the first/older path still works. ``newer_scope`` and
    ``newer_hashtag`` are what the recomposition worker calls.
    """

    # Java fetchPantry: 30 s plus 10 s per hashtag fetch. Attributes so a
    # test can lower them.
    pantry_timeout_base = 30.0
    pantry_timeout_per_tag = 10.0
    # "Only People I Follow" waits this long for the follow list to load
    # before the cook fails with ``FollowListError``.
    reach_wait_timeout = 20.0
    # Java staggers the searches of More Like This by this long (an
    # attribute so a test or a replay can turn it off), to stay under the
    # servers' rate limit for search.
    search_stagger_ms = 450
    # The budget of one page of the time window (PRD FR-5.2). An
    # attribute so a test can lower it.
    window_page_timeout = 30.0
    # The pause between the pages of the time window, in seconds: Catch
    # Up's FETCH_PAUSE_SECONDS. An attribute so a test can turn it off.
    page_pause = 1.0
    # The whole time window's budget, fetch and cooking together: the
    # per-page budget bounds one page, but 100 pages of a slow server
    # (plus a recook of the accumulated set after each) is an unbounded
    # background job without a total. Ten minutes reaches the page cap
    # of a healthy server many times over; past it the window stops
    # with the posts it has, like a page timeout does.
    window_total_timeout = 600.0

    def __init__(
        self,
        *,
        account_key: str,
        self_account_id: str,
        fetch_scope: Callable[[str | None, int], list[dict[str, Any]]],
        fetch_hashtag: Callable[[str, int], list[dict[str, Any]]] | None = None,
        fetch_newer_scope: Callable[[str | None, int],
                                    list[dict[str, Any]]] | None = None,
        fetch_newer_hashtag: Callable[[str, str | None, int],
                                      list[dict[str, Any]]] | None = None,
        search_statuses: Callable[[str], list[dict[str, Any]]] | None = None,
        fetch_trends: Callable[[], kitchenmod.ServerTrendContext] | None = None,
        fetch_following_page: Callable[[str | None],
                                      tuple[list[dict], str | None]] | None = None,
        fetch_account_following: Callable[
            [str, str | None], tuple[list[dict], str | None]] | None = None,
        ui_idle: Callable[[Callable[[], None]], None] | None = None,
        native_bluesky: Callable[[], bool] | None = None,
        app_version: str = 'dev',
    ):
        self.account_key = account_key
        # The audit: every page writes a schema-2 record (audit.py) beside
        # its decision log. ``audit = False`` turns it off; ``clock`` is the
        # one reading of the time per page (a test or a replay injects it).
        self.audit = True
        # Whether each page also writes its decision log (False for a view
        # nobody may read the choices of later: see ``feedchefbridge``).
        self.persist_log = True
        self.app_version = app_version
        self.clock = lambda: datetime.now(timezone.utc)
        # Whether the native Bluesky setting is on, asked once per cook
        # (it decides what the minimum length counts, see ``quoteline``).
        self.native_bluesky = native_bluesky or (lambda: False)
        self.self_account_id = self_account_id
        self.fetch_scope = fetch_scope
        self.fetch_hashtag = fetch_hashtag
        self.fetch_newer_scope = fetch_newer_scope
        self.fetch_newer_hashtag = fetch_newer_hashtag
        self.search_statuses = search_statuses
        self.fetch_trends = fetch_trends
        self.fetch_following_page = fetch_following_page
        # The following of any account, for the breadth-first walk above
        # degree one (None: only the viewer's list is fetched).
        self.fetch_account_following = fetch_account_following
        self.ui_idle = ui_idle or _main_idle
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix='feedchef-engine')
        self.trends_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix='feedchef-trends')
        self._reach_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix='feedchef-reach')
        self.window_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix='feedchef-window')
        self._current = None
        self._preload_future = None
        # The deepest graph the preload was asked for (a later recipe may
        # deepen it; a running shallower load is not restarted).
        self._preload_degrees = 0
        self._preload_lock = threading.Lock()
        # The depth of the walk queued last, and of the running walk it was
        # queued behind (0: none); a deeper walk reuses the viewer's list
        # of a degree-1 one.
        self._preload_walk_depth = 0
        self._preload_behind = 0
        self._cancel = threading.Event()
        # Set by ``shutdown()``: work shared by every cook (the trends, the
        # follow list) stops on it, not on one cook's cancel.
        self.shut_down = threading.Event()
        # The cancel of the fetch a worker thread is making, bound when the
        # fetch starts (see ``bind_cancel``): a later cook swaps the
        # engine's event, and a fetch must still end on its own cook's.
        self._local = threading.local()
        # The background fetch of the recipe's time window: the one
        # fetcher running now. A new one replaces it, and every
        # ``cancel()`` stops it.
        self._window: windowmod.WindowFetcher | None = None
        self._trend_cache: tuple[float, kitchenmod.ServerTrendContext] | None = None
        # The in-flight trends fetch, shared by every cook that asks
        # while it runs (the trends worker is one thread: a cook every
        # few seconds must not queue a fetch apiece behind a slow one),
        # and when a fetch last failed (failures are cached briefly, or
        # every cook retries a down server on that same worker).
        self._trends_future = None
        self._trends_lock = threading.Lock()
        self._trend_failure_until = 0.0
        self._trend_partial = None
        self.reach = reachmod.NetworkReachCalculator(
            account_key, self_account_id)

    def init_preload(self, max_degrees: int = 1) -> None:
        """Start loading the follow graph, at least to *max_degrees*."""
        self._ensure_preload(max_degrees)

    def _ensure_preload(self, max_degrees: int = 1) -> bool:
        """Start loading the follow graph unless a load at least this deep
        is running; False when there is nothing to load it with."""
        if self.fetch_following_page is None:
            return False
        wanted = max(1, int(max_degrees or 1))
        future = self._preload_future
        if future is not None and not future.done() \
                and self._preload_degrees >= wanted:
            return True

        with self._preload_lock:
            # The check above ran without the lock: another caller may have
            # queued a walk this deep since.
            future = self._preload_future
            if future is not None and not future.done() \
                    and self._preload_degrees >= wanted:
                return True
            # Before the worker starts, so a cook that asks right away sees
            # a load in progress and not the failure of the last one.
            self.reach.mark_loading()
            self._preload_degrees = max(wanted, self._preload_degrees)
            # The walk ahead: one not yet started is replaced by this one
            # (cancelled, so one walk runs, at the deeper depth); one
            # running is left alone. *behind* is the depth of the running
            # walk this one queues behind (0: none).
            ahead = self._preload_future
            behind = 0
            if ahead is not None and not ahead.done():
                behind = (self._preload_behind if ahead.cancel()
                          else self._preload_walk_depth)
            self._preload_behind = behind
            depth = self._preload_degrees
            self._preload_walk_depth = depth

            def work():
                known = None
                # Only a degree-1 walk's list is reused: its ``truncated``
                # says nothing but whether the viewer's own list was cut. A
                # deeper walk's also carries its BFS truncation.
                if behind == 1:
                    snap = self.reach.cache_snapshot()
                    if snap.following_ids is not None and not snap.stale \
                            and snap.status == 'ready':
                        known = snap
                reachmod.preload_following(
                    self.reach, self.fetch_following_page,
                    fetch_account_following=self.fetch_account_following,
                    max_degrees=depth, cancel=self.shut_down,
                    known_following=None if known is None
                    else (known.following_ids, known.truncated))

            self._preload_future = self._reach_executor.submit(work)
        return True

    def await_follow_list(self, cancel: threading.Event,
                          max_degrees: int = 1) -> reachmod.ReachCache:
        """The follow list, waiting for the preload (bounded, cancellable).
        Raises ``FollowListError`` when it cannot be had: "Only People I
        Follow" never lets strangers through instead.

        *max_degrees* is the recipe's depth: it starts the load when none
        ran, and deepens it in the background when a shallower one did
        (the known list answers at once)."""
        snap = self.reach.cache_snapshot()
        wanted = max(1, int(max_degrees or 1))
        deadline = time.monotonic() + self.reach_wait_timeout
        # A walk already out when the page arrives is waited for, but only
        # when it is deeper than the graph known: a stale disk list answers
        # at once (its own rule), and waiting for a walk that cannot add
        # anything would break it.
        known_depth = max((snap.degrees or {}).values(), default=0)
        running = self._preload_future is not None \
            and not self._preload_future.done() \
            and self._preload_degrees > known_depth
        if snap.following_ids is None \
                and snap.status in ('unknown', 'failed'):
            # A failed load is retried (the page's Try Again), whatever the
            # depth asked before.
            if not self._ensure_preload(wanted):
                raise reachmod.FollowListError(
                    'no way to load the follow list')
        elif self._preload_degrees < wanted:
            # A shallower load runs (or a known list came from disk): queue
            # the deeper walk behind it.
            self._ensure_preload(wanted)
        waiting = snap.following_ids is None or running
        cache = self.reach.wait_usable(
            cancel, max(0.0, deadline - time.monotonic()))
        if waiting:
            # The list is known, but the deeper walk may still be running:
            # give it what is left of the budget, so this page already
            # judges the recipe's depth instead of only the next one.
            self._await_preload(cancel, max(0.0, deadline - time.monotonic()))
        return cache

    def _await_preload(self, cancel: threading.Event,
                       timeout: float) -> None:
        """Wait (bounded, cancellable) for the last queued preload to end,
        best effort: a graph not loaded in time is used as far as it goes."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            # Read each round: a walk not yet started is cancelled and
            # replaced by a deeper one, and the replacement is the one
            # to wait for.
            future = self._preload_future
            if future is None or future.done() and not future.cancelled():
                return
            # Shut down: a queued walk was cancelled with the executor and
            # nothing replaces it. Likewise a cancelled walk that is still
            # the current one has no replacement coming.
            if self.shut_down.is_set():
                return
            if future.cancelled():
                # A replacement is set under the lock together with the
                # cancel, so once the lock is ours a future that is still
                # the current one is final.
                with self._preload_lock:
                    if future is self._preload_future:
                        return
            if cancel.is_set():
                raise InterruptedError('cancelled')
            left = deadline - time.monotonic()
            if left <= 0:
                return
            if future.cancelled():
                time.sleep(min(0.005, left))
                continue
            try:
                future.result(timeout=min(0.1, left))
            except TimeoutError:
                continue
            except CancelledError:
                continue
            except Exception:  # the walk reports its own failures
                return

    def bind_cancel(self, event: threading.Event) -> None:
        """Make *event* the cancel of the fetches this thread makes from now
        on: the cook's own, taken when the cook starts it, not read from
        the engine when the fetch gets going (a later cook has swapped it
        by then)."""
        self._local.cancel = event

    def fetch_cancel(self) -> threading.Event:
        """The cancel of the fetch this thread is making: the one bound to
        it, else the engine's current."""
        return getattr(self._local, 'cancel', None) or self._cancel

    def cancel(self, *, window: bool = True) -> None:
        """Stop the cook or refresh in flight. With *window* False the
        time window's background fetch is left running: a refresh keeps a
        filling window (finding F8), a new cook and a close stop it."""
        self._cancel.set()
        current = self._current
        if current is not None:
            current.cancel()
        if window:
            running = self._window
            if running is not None:
                running.cancel.set()

    def cancel_window(self) -> None:
        """Stop the background fetch of the time window, if one runs."""
        window, self._window = self._window, None
        if window is not None:
            window.cancel.set()

    def shutdown(self) -> None:
        self.shut_down.set()
        self.cancel()
        # The engine's own worker keeps what is queued: a cook there sees
        # the cancel set above and leaves at once, but work handed to
        # ``run_background`` (a log removed, a sidecar written) must still
        # happen.
        self._executor.shutdown(wait=False, cancel_futures=False)
        for executor in (self.trends_executor, self._reach_executor,
                         self.window_executor):
            executor.shutdown(wait=False, cancel_futures=True)

    def process_feed(
        self,
        recipe: FeedRecipe,
        *,
        max_id: str | None = None,
        count: int = 80,
        on_stage: StageCallback | None = None,
        on_done: DoneCallback | None = None,
        on_error: ErrorCallback | None = None,
        author_counts: dict[str, int] | None = None,
        hide: Callable[[dict[str, Any]], bool] | None = None,
        cook_id: str | None = None,
        page_index: int = 0,
        hop: int = 0,
        instance_counts: dict[str, int] | None = None,
        peek: bool = False,
        exclude: frozenset[str] | set[str] | None = None,
        variant: dict[str, Any] | None = None,
    ):
        """Cook one page on the engine worker. *variant* is what the A/B
        optimizer says of this cook (see ``optimizer.cook_tag``): recorded,
        never read. *peek* makes it the page
        Smart New Posts looks at (audit outcome 'peek', never shown by
        itself); *exclude* are the ids already on screen, dropped from the
        sources before anything else so they use no one's slot of the
        cap.

        A peek does not supersede anything: it is a poll of what the page
        shows, not a reader's request, and it must not cut the time
        window's background fetch short (it never runs while a cook or a
        window fetch is out — the source refuses one)."""
        if not peek:
            self.cancel()
        # The cook works on a copy taken now: the caller may change its
        # recipe (a focus that fades on refresh) while the cook runs, and
        # the page and its audit record must say what was cooked.
        recipe = copy.deepcopy(recipe)
        self._cancel = threading.Event()
        cancel = self._cancel
        generation = uuid.uuid4().hex
        args = CookArgs(
            max_id=max_id, count=count, author_counts=author_counts,
            hide=hide, cook_id=cook_id, page_index=page_index, hop=hop,
            instance_counts=instance_counts, peek=peek, exclude=exclude,
            variant=variant)

        def run():
            if cancel.is_set():
                # Cancelled while it waited for the worker: nothing to cook.
                return
            try:
                result = self._process_sync(
                    recipe, args, on_stage=on_stage, cancel=cancel)
                if cancel.is_set():
                    # Its page is never shown: the record, already
                    # written, says so. A peek nobody saw leaves no log.
                    if result.logger is not None:
                        if peek:
                            result.logger.discard()
                        else:
                            result.logger.mark_cancelled()
                    return
                if on_done:
                    self.ui_idle(lambda: None if cancel.is_set()
                                 else on_done(result))
            except Exception as error:
                if cancel.is_set():
                    return
                log.exception('feedchef: process_feed failed')
                if on_error:
                    err = error
                    # Cancelled between here and the main loop: not shown.
                    self.ui_idle(lambda err=err: None if cancel.is_set()
                                 else on_error(err))

        self._current = self._executor.submit(run)
        return generation

    def process_feed_sync(
        self,
        recipe: FeedRecipe,
        *,
        max_id: str | None = None,
        count: int = 80,
        author_counts: dict[str, int] | None = None,
        hide: Callable[[dict[str, Any]], bool] | None = None,
        cook_id: str | None = None,
        page_index: int = 0,
        hop: int = 0,
        instance_counts: dict[str, int] | None = None,
        variant: dict[str, Any] | None = None,
    ) -> FeedResult:
        return self._process_sync(
            copy.deepcopy(recipe),
            CookArgs(max_id=max_id, count=count, author_counts=author_counts,
                     hide=hide, cook_id=cook_id, page_index=page_index,
                     hop=hop, instance_counts=instance_counts,
                     variant=variant),
            on_stage=None, cancel=threading.Event())

    def refresh_candidates(
        self,
        recipe: FeedRecipe,
        *,
        candidates: candmod.CandidatePool,
        visible_ids=(),
        newest_scope_id: str | None = None,
        cursor: str | None = None,
        has_more: bool = False,
        count: int = 80,
        hide: Callable[[dict[str, Any]], bool] | None = None,
        cook_id: str | None = None,
        page_index: int = 0,
        variant: dict[str, Any] | None = None,
        on_stage: StageCallback | None = None,
        on_done: Callable[['refreshmod.RefreshResult'], None] | None = None,
        on_error: ErrorCallback | None = None,
        disk_cap: int | None = None,
        hashtag_marks: dict[str, str | None] | None = None,
    ) -> str:
        """Recompose on the engine worker: the retained candidates plus
        the newer deltas, ranked by the shared funnel.

        *candidates* is the source's ``CandidatePool`` (never mutated: the
        merged copy comes back in the result), *visible_ids* the posts on
        screen when the refresh began (protected through the ranking cuts,
        D6), *newest_scope_id* the mark the scope delta starts from,
        *cursor*/*has_more* the older paging state the result carries
        unchanged. A refresh supersedes the cook before it but keeps a
        filling time window (its emissions are reconciled with the result);
        a superseded or cancelled refresh delivers nothing and commits
        nothing.

        Returns the generation, as ``process_feed`` does. The result is
        delivered through ``ui_idle``; ``refresh_candidates_sync`` is the
        same path without the callbacks, for a test or a replay.

        *disk_cap* is the post cache's bound, which this package may not
        read (the engine package imports no ``postcache``, finding N7): the
        source passes it in. A caller with none gets the candidate cap (see
        ``refresh.DISK_CAP_FALLBACK``). *hashtag_marks* is the source's
        per-included-hashtag resume state (N11), passed through and never
        remembered here: the engine holds no source state."""
        # Take the recipe snapshot before the worker can start, exactly as
        # ``process_feed`` does: the caller may edit or fade focus while
        # this refresh is queued behind the current cook.
        recipe = copy.deepcopy(recipe)
        # A refresh supersedes the cook before it but keeps a filling time
        # window: its emissions are reconciled with the result (finding
        # F8, WP2's journal).
        self.cancel(window=False)
        self._cancel = threading.Event()
        cancel = self._cancel
        generation = uuid.uuid4().hex

        def run():
            # Cancelled while it waited for the worker: nothing to fetch,
            # no search and no stage (finding N3), exactly as the cook's
            # own guard above.
            if cancel.is_set():
                return
            try:
                result = refreshmod.recompose(
                    self, recipe, candidates, visible_ids=visible_ids,
                    newest_scope_id=newest_scope_id, cursor=cursor,
                    has_more=has_more, count=count, hide=hide,
                    cook_id=cook_id, page_index=page_index, variant=variant,
                    on_stage=on_stage, cancel=cancel, disk_cap=disk_cap,
                    hashtag_marks=hashtag_marks)
                if cancel.is_set():
                    # Never shown: the record, already written, says so.
                    if result.result.logger is not None:
                        result.result.logger.mark_cancelled()
                    return
                if on_done:
                    def deliver():
                        # Cancellation can land after ui_idle accepted the
                        # callback but before GLib dispatches it. The page
                        # was never shown, so neither the model nor the
                        # audit may treat it as a finished refresh.
                        if cancel.is_set():
                            if result.result.logger is not None:
                                result.result.logger.mark_cancelled()
                            return
                        on_done(result)
                    self.ui_idle(deliver)
            except Exception as error:
                if cancel.is_set():
                    return
                log.exception('feedchef: refresh_candidates failed')
                if on_error:
                    err = error

                    def deliver_error():
                        if not cancel.is_set():
                            on_error(err)
                    self.ui_idle(deliver_error)

        self._current = self._executor.submit(run)
        return generation

    def refresh_candidates_sync(
        self,
        recipe: FeedRecipe,
        *,
        candidates: candmod.CandidatePool,
        visible_ids=(),
        newest_scope_id: str | None = None,
        cursor: str | None = None,
        has_more: bool = False,
        count: int = 80,
        hide: Callable[[dict[str, Any]], bool] | None = None,
        cook_id: str | None = None,
        page_index: int = 0,
        variant: dict[str, Any] | None = None,
        disk_cap: int | None = None,
        hashtag_marks: dict[str, str | None] | None = None,
    ) -> 'refreshmod.RefreshResult':
        """``refresh_candidates`` on the calling thread. Used by tests and
        a replay; a failure raises instead of reaching ``on_error``."""
        return refreshmod.recompose(
            self, recipe, candidates, visible_ids=visible_ids,
            newest_scope_id=newest_scope_id, cursor=cursor,
            has_more=has_more, count=count, hide=hide, cook_id=cook_id,
            page_index=page_index, variant=variant,
            cancel=threading.Event(), disk_cap=disk_cap,
            hashtag_marks=hashtag_marks)

    def run_background(self, work: Callable[[], None]) -> None:
        """Run *work* on the engine worker, after the cook it may be
        queued behind: file writes the page must not do on the main
        thread. Nothing it raises reaches the caller."""
        def guarded():
            try:
                work()
            except Exception:
                log.debug('feedchef: background work failed', exc_info=True)
        try:
            self._executor.submit(guarded)
        except RuntimeError:
            # Shut down: the work (a file removed or written) still must
            # happen, so a short-lived thread does it.
            threading.Thread(target=guarded, daemon=True).start()

    def trends_future(self, recipe: FeedRecipe):
        """The shared in-flight trends job (see ``_trends_future``):
        the future of the fetch already running, or a new one. Callers
        wait on it with their own timeout and use empty trends when it
        does not answer; the job itself is never duplicated, so a slow
        trends fetch cannot accumulate a queue of later cooks' fetches
        behind it on the one trends worker."""
        # Locked: a cook on the engine worker and a window emission on
        # the window worker can ask at the same moment.
        with self._trends_lock:
            future = self._trends_future
            if future is not None and not future.done():
                return future
            self._trends_future = future = self.trends_executor.submit(
                self.server_trends, recipe)
            return future

    def server_trends(self, recipe: FeedRecipe
                       ) -> kitchenmod.ServerTrendContext:
        """Run on the trends worker only — call ``fetch_trends`` directly.

        Never nest ``submit``+``result`` on ``trends_executor`` (that
        deadlocks the single worker and was Java's failure mode).
        """
        wants = any(mod.type == 'trending'
                    for mod in recipe.kitchen.modifiers)
        if not wants or self.fetch_trends is None:
            return kitchenmod.EMPTY_TRENDS
        now = time.time()
        if self._trend_cache and now - self._trend_cache[0] < 300:
            return self._trend_cache[1]
        if now < self._trend_failure_until:
            # A failed fetch is retried after a minute, not by every
            # cook: the trends worker is one thread and a down server
            # would otherwise keep it (and the cooks queued on it) busy
            # doing nothing. A partial answer from the failed attempt
            # is still served meanwhile (flagged, so cooks record it) —
            # but only for the success-cache TTL: a partial answer has
            # a half-life like any other trends data, and an hours-old
            # hashtag half must not keep being served as current.
            if self._trend_partial is not None:
                stamp, partial = self._trend_partial
                if now - stamp < 300:
                    return partial
                self._trend_partial = None
            return kitchenmod.EMPTY_TRENDS
        try:
            context = self.fetch_trends()
        except Exception as error:
            log.warning('feedchef: trends fetch failed: %s', error)
            self._trend_failure_until = time.time() + 60
            # Both endpoints are down now: any stored partial is dead
            # data from a healthier moment, not a current answer.
            self._trend_partial = None
            return kitchenmod.EMPTY_TRENDS
        if getattr(context, 'partial', False):
            # One endpoint answered: use it (and serve it through the
            # cooldown), but do not cache it as a success for five
            # minutes — retry after the short failure cooldown, and
            # let each cook record the partial failure.
            self._trend_partial = (now, context)
            self._trend_failure_until = time.time() + 60
            return context
        self._trend_partial = None
        self._trend_cache = (now, context)
        return context

    def newer_scope(self, min_id: str | None,
                    count: int) -> list[dict[str, Any]]:
        """One page of scope posts newer than *min_id* (the refresh
        delta), through the injected ``fetch_newer_scope``.

        *min_id* None fetches the newest page with no cursor, which is
        the safe bootstrap for a recipe with no high-water mark yet.

        A scope delta is a hard failure for a refresh: without a way to
        ask, this raises rather than reporting an empty delta, which
        would look like "nothing new" and hide the missing request."""
        if self.fetch_newer_scope is None:
            raise ScopeFetchError('no way to fetch newer scope posts')
        return self.fetch_newer_scope(min_id, count)

    def newer_hashtag(self, tag: str, min_id: str | None,
                      count: int) -> list[dict[str, Any]]:
        """One page of *tag* posts newer than *min_id*, through the
        injected ``fetch_newer_hashtag``.

        A hashtag delta is soft: a view or fake with no newer-than
        fetch answers nothing, and the refresh goes on without it."""
        if self.fetch_newer_hashtag is None:
            return []
        return self.fetch_newer_hashtag(tag, min_id, count)

    def _process_sync(
        self,
        recipe: FeedRecipe,
        args: CookArgs,
        *,
        on_stage: StageCallback | None,
        cancel: threading.Event,
    ) -> FeedResult:
        """One page. *peek* and *exclude* are those of ``process_feed``.
        *instance_counts* is the same as *author_counts* for
        the servers of the posts. *author_counts*: posts per person already shown by
        the earlier pages of the cook session ("Limit Posts per Person"
        is a cap on the whole session). The engine never changes it; the
        counts for the next page come back in ``FeedResult.author_counts``
        and the caller keeps them only for a page it showed. *hide* tells
        the posts the viewer's own filters hide: they are dropped before
        the kitchen, so they use no one's slot of the cap and no place in
        the heat percentile.

        A page is never truncated: the scope's cursor has already moved
        past every post it returned, so a post cut here would be skipped
        for good. Page one may hold more than *count* posts (hashtag and
        More Like This posts come on top of the scope's page).

        A scope that failed or timed out raises (the page offers Try
        Again): an empty page with no more to come would end the paging
        while older posts exist."""
        ctx = stages.begin(self, recipe, args, on_stage=on_stage,
                           cancel=cancel)
        trends = stages.start_trends(ctx)
        pantry = stages.gather(ctx)
        judge, native, follow = stages.ready(ctx)
        # next_page_max_id mirrors Java FeedResult (oldest merged); UI should
        # prefer scope_oldest_id (Babble deviation).
        return stages.cook(
            ctx, pantry, judge, native, trends, follow=follow,
            next_page_max_id=pantrymod.oldest_id(pantry.items),
            scope_oldest_id=pantry.scope_oldest_id,
            scope_items=list(pantry.scope_items),
            hashtag_posts=list(pantry.hashtag_posts),
            more_like_this=list(pantry.more_like_this),
        )

    def start_window(self, recipe: FeedRecipe, *, cursor: str | None,
                     count: int, cook_id: str, page_index: int,
                     scope_items: list[dict[str, Any]],
                     hashtag_posts: list[dict[str, Any]],
                     more_like_this: list[dict[str, Any]],
                     has_more: bool = False,
                     hide: Callable[[dict[str, Any]], bool] | None,
                     on_page: Callable[[FeedResult, int], None],
                     on_error: Callable[[Exception], None],
                     on_done: Callable[[windowmod.WindowFacts, bool],
                                       None]) -> str | None:
        """Fetch further scope pages in the background (PRD §5.4.1):
        each followed by an emission cook over everything fetched so
        far, delivered through *on_page*. Runs on its own executor; a
        new fetch replaces the one before, a new reader cook's
        ``cancel()`` and ``cancel_window()`` stop the running one, and a
        refresh leaves it filling. Returns a generation, or None when the
        recipe has no time window, the
        scope has no cursor to continue from, or there is no way to
        fetch the scope.

        Matches Moshidon ``FeedEngineImpl``: the background full-window
        path runs only when ``pantry.time_window_hours`` is set (1–12).

        The recipe is copied now, as ``process_feed`` does: a focus that
        fades on refresh must not mutate an emission mid-pipeline.
        Cap baselines start empty inside each emission (the emission
        re-cooks the fast path's posts; carrying those counts would
        double-count them).
        The fast path's paging is carried in via *has_more*, so a first
        page that fails cannot end paging for the reader.
        """
        hours = recipe.pantry.time_window_hours
        if self.fetch_scope is None or not hours or not cursor:
            return None
        self.cancel_window()
        cancel = threading.Event()
        fetcher = windowmod.WindowFetcher(
            self, copy.deepcopy(recipe), cancel)
        fetcher.has_more = bool(has_more)
        fetcher.scope_posts = list(scope_items or [])
        fetcher.hashtag_posts = list(hashtag_posts or [])
        fetcher.more_like_this = list(more_like_this or [])
        self._window = fetcher
        generation = uuid.uuid4().hex

        def run():
            try:
                fetcher.run(
                    CookArgs(max_id=cursor, count=count, cook_id=cook_id,
                             page_index=page_index, hide=hide,
                             author_counts={}, instance_counts={},
                             # An emission re-cooks everything fetched so
                             # far: without the recomposition's bound the
                             # similarity grouping would run unbounded
                             # over thousands of posts, once per page.
                             cluster_limit=kitchenmod.CLUSTER_LIMIT),
                    on_page=on_page, on_error=on_error, on_done=on_done)
            finally:
                if self._window is fetcher:
                    self._window = None

        self.window_executor.submit(run)
        return generation

    def stagger(self, cancel: threading.Event) -> Callable[[], None]:
        """The pause between two searches of More Like This: it ends the
        moment the cook is cancelled, and raises ``pantry.Cancelled`` then,
        so a cancelled cook does not go on to the next search."""
        def pause():
            if self.search_stagger_ms > 0 and cancel.wait(
                    self.search_stagger_ms / 1000.0):
                raise pantrymod.Cancelled('cancelled')
        return pause
