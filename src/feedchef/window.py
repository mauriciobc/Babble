# SPDX-License-Identifier: GPL-3.0-or-later
"""The time window's backfill (PRD §5.4.1, the Babble port).

A recipe with ``pantry.time_window_hours`` (1 to 12) opens on one page
of its scope — the fast path, a normal cook — and then reaches further
back in the background: pages of the scope timeline, each followed by
an emission that cooks everything fetched so far (the fast path's
hashtags and More Like This posts included) through the whole pipeline,
so the list the reader sees grows in the kitchen's order. Without a
window the backfill does not run (Moshidon ``FeedEngineImpl``: background
full-window only when ``timeWindowHours != null``).

The loop stops by the PRD's stop conditions: an empty page, the cutoff
(the last entry of a page is older than the window), the page cap
(``max(5, min(100, hours × 10))``), a page timeout or a fetch error —
the last two keep the posts collected so far. A new cook (a refresh, a
page of older posts, or ``engine.cancel()``) stops it; its next
emission never lands.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

from . import stages
from .pantry import scope_cursor
from .recipe import FeedRecipe
from .stages import _Judge
from .textutil import parse_created_at

log = logging.getLogger('babble.feedchef')


# How often a page fetch looks at the cancel event, in seconds.
CANCEL_SLICE = 0.25


class _Cancelled(Exception):
    """The fetch was cancelled while a page was out."""


@dataclass
class WindowFacts:
    """What the window fetch did (the decision log's pantry fields and
    the audit record's ``window``)."""

    hours: int | None = None
    complete: bool = False            # completed_by_cutoff (never inferred)
    stopped_reason: str | None = None
    pages_fetched: int = 0
    oldest_post_timestamp: str | None = None
    # Where the reader pages on from after the window (not in as_dict:
    # the decision log's pantry already carries has_more; the source
    # applies these when the fetch ends, including when a late emission
    # was dropped).
    cursor: str | None = None
    has_more: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            'time_window_hours': self.hours,
            'cache_window_complete': self.complete,
            'cache_window_stopped_reason': self.stopped_reason,
            'cache_window_pages_fetched': self.pages_fetched,
            'cache_window_oldest_post_timestamp':
                self.oldest_post_timestamp,
        }


def page_cap(hours: int) -> int:
    """The PRD's cap of window pages: ``max(5, min(100, hours × 10))``."""
    return max(5, min(100, hours * 10))


def entry_created_at(status: dict[str, Any]) -> datetime | None:
    """The date of the timeline entry: the wrapper's. A boost is the new
    event of the reader's timeline, whatever the age of the post it
    shows; the window's cutoff is read by it (PRD §5.4.1)."""
    return parse_created_at(str(status.get('created_at') or ''))


class WindowFetcher:
    """One background window fetch: pages of the scope, an emission cook
    after each, one worker thread for all of it."""

    def __init__(self, engine: Any, recipe: FeedRecipe,
                 cancel: Any) -> None:
        self.engine = engine
        self.recipe = recipe
        self.cancel = cancel
        # The posts of the scope the window has fetched so far, in fetch
        # order (the kitchen orders; the merge dedups).
        self.scope_posts: list[dict[str, Any]] = []
        # Whether the last page fetched was full: the has_more the
        # emissions carry (the reader pages on from the window's end).
        self.has_more = False
        self.facts = WindowFacts(hours=recipe.pantry.time_window_hours)
        # The fast path's non-scope posts, cooked again with every
        # emission.
        self.hashtag_posts: list[dict[str, Any]] = []
        self.more_like_this: list[dict[str, Any]] = []

    def run(self, *, cursor: str | None, count: int, cook_id: str,
            page_index: int, hide: Callable[..., bool],
            on_page: Callable[[Any, int], None], on_error: Callable[[Exception],
                                                               None],
            on_done: Callable[[WindowFacts, bool], None]) -> None:
        """Fetch the window, cooking an emission after every page.
        Runs on the engine's window worker; never raises."""
        try:
            self._run(cursor=cursor, count=count, cook_id=cook_id,
                      page_index=page_index, hide=hide,
                      on_page=on_page, on_error=on_error, on_done=on_done)
        except Exception as error:
            log.exception('feedchef: the time window fetch failed')
            self.facts.stopped_reason = 'error'
            if self.facts.cursor is None:
                self._publish_paging(cursor)
            self.engine.ui_idle(lambda err=error: on_error(err))
            self.engine.ui_idle(lambda: on_done(self.facts,
                                                self.cancel.is_set()))

    def _run(self, *, cursor, count, cook_id, page_index, hide,
             on_page, on_error, on_done) -> None:
        engine = self.engine
        cancel = self.cancel
        hours = self.recipe.pantry.time_window_hours or 0
        cutoff = engine.clock() - timedelta(hours=hours)
        cap = page_cap(hours)
        judge = _Judge()
        while True:
            if cancel.is_set():
                self.facts.stopped_reason = 'cancelled'
                break
            try:
                page = self._fetch_page(cursor, count)
            except _Cancelled:
                self.facts.stopped_reason = 'cancelled'
                break
            except FuturesTimeout:
                log.warning('feedchef: window page timed out')
                self.facts.stopped_reason = 'timeout'
                engine.ui_idle(lambda: on_error(
                    TimeoutError('the window page timed out')))
                break
            except Exception as error:
                log.warning('feedchef: window page failed: %s', error)
                self.facts.stopped_reason = 'error'
                engine.ui_idle(lambda err=error: on_error(err))
                break
            if not page:
                # The scope has nothing older than the cursor: the reader
                # is at the end, not paused for the window.
                self.has_more = False
                self.facts.stopped_reason = 'empty_page'
                break
            self.has_more = len(page) >= count
            self.scope_posts.extend(page)
            self.facts.pages_fetched += 1
            self.facts.oldest_post_timestamp = (
                str(page[-1].get('created_at') or '') or None)
            cursor = scope_cursor(page)
            self.facts.cursor = cursor
            # The stop is known before the emission is cooked, so the
            # emission that lands carries the final facts of the page
            # that ended the fetch (an empty page stops without one; the
            # facts go out through ``on_done``).
            oldest = entry_created_at(page[-1]) if cutoff is not None else None
            if (cutoff is not None and oldest is not None
                    and oldest <= cutoff):
                self.facts.stopped_reason = 'hit_cutoff'
                self.facts.complete = True
                # A time stop is not the end of the timeline: the reader
                # must be able to page on below the window.
                self.has_more = True
            elif self.facts.pages_fetched >= cap:
                self.facts.stopped_reason = 'max_pages'
                self.has_more = True
            try:
                self._emit(count=count, cook_id=cook_id, cursor_in=cursor,
                           page_index=page_index + self.facts.pages_fetched,
                           judge=judge, hide=hide, on_page=on_page)
            except InterruptedError:
                if not cancel.is_set():
                    raise
                self.facts.stopped_reason = 'cancelled'
                break
            if self.facts.stopped_reason:
                break
            # Pace the pages (Catch Up's pause between pages): a window of
            # up to 100 pages must not hammer the server. The wait ends
            # at once when the fetch is cancelled.
            if cancel.wait(engine.page_pause):
                self.facts.stopped_reason = 'cancelled'
                break
        self._publish_paging(cursor)
        engine.ui_idle(lambda: on_done(self.facts, cancel.is_set()))

    def _publish_paging(self, cursor: str | None) -> None:
        """Final cursor / has_more for the source after the fetch ends.

        *cursor* is the running page cursor (oldest id of the last scope
        page fetched), not ``scope_cursor`` of the whole accumulated
        set: under real snowflake ids those match, and this is what the
        next ``max_id`` must be."""
        self.facts.cursor = cursor
        self.facts.has_more = bool(self.has_more and cursor)

    def _fetch_page(self, cursor: str | None, count: int):
        """One page of the scope, with its own budget (a fetch that
        outlives it cannot be cancelled; its thread ends on its own,
        bounded by the bridge's own wait)."""
        engine = self.engine
        pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix='feedchef-window')
        try:
            future = pool.submit(engine.fetch_scope, cursor, count)
            deadline = time.monotonic() + engine.window_page_timeout
            while True:
                # Short slices, so a cancel is heard within one of them
                # instead of after the whole page budget.
                if self.cancel.is_set():
                    future.cancel()
                    raise _Cancelled()
                left = deadline - time.monotonic()
                if left <= 0:
                    raise FuturesTimeout()
                try:
                    return future.result(timeout=min(CANCEL_SLICE, left))
                except FuturesTimeout:
                    continue
        finally:
            pool.shutdown(wait=False)

    def _emit(self, *, count, cook_id, cursor_in, page_index, judge,
              hide, on_page) -> None:
        """One emission: the whole pipeline over everything fetched.

        Cap baselines start empty. The emission re-cooks the fast path's
        posts plus everything the window fetched; carrying the fast
        path's author/server counts would double-count those posts and
        the diversity cap would drop already-visible ones."""
        engine = self.engine
        ctx = stages.begin(
            engine, self.recipe, max_id=cursor_in, count=count,
            on_stage=None, cancel=self.cancel,
            author_counts={}, hide=hide, cook_id=cook_id,
            page_index=page_index, hop=0,
            instance_counts={}, peek=False,
            exclude=None, variant=None)
        if ctx.audit.enabled:
            ctx.audit.window = dict(self.facts.as_dict())
        judge, native = stages.ready(ctx, judge)
        trends = stages.start_trends(ctx)
        pantry = stages.preset_pantry(
            ctx, self.scope_posts, hashtag_posts=self.hashtag_posts,
            more_like_this=self.more_like_this, has_more=self.has_more)
        after_diet, decisions, diet_started = stages.diet(
            ctx, pantry, judge, native)
        after_reach, reach_stats = stages.reach(ctx, after_diet)
        after_reach = stages.viewer_hide(ctx, after_reach)
        stages.diet_report(ctx, pantry, after_reach, reach_stats, decisions,
                           diet_started)
        ordered, score_map, kitchen_meta, kitchen_started = stages.kitchen(
            ctx, after_reach, judge, trends)
        ordered, guard_stats = stages.guard(
            ctx, pantry, ordered, score_map, kitchen_meta, judge, native)
        stages.kitchen_report(ctx, after_reach, ordered, kitchen_meta,
                              kitchen_started)
        counts, instances = stages.caps(ctx, ordered)
        # The decision log's pantry facts are the window's own (the
        # emission fetched nothing): the whole fetch is its pantry.
        # Set them before ``finish`` persists the log: otherwise the
        # pantry fields on disk are the fast path's, changed only in
        # memory afterwards.
        ctx.logger.set_pantry(
            fetched_count=pantry.fetched_count,
            deduplicated_count=pantry.deduplicated_count,
            hashtag_filtered_count=pantry.deduplicated_count,
            duration_ms=int((time.time() - ctx.started) * 1000),
            pantry_timed_out=pantry.timed_out,
            pantry_has_more=pantry.has_more,
            **self.facts.as_dict())
        stages.finish(ctx, pantry, ordered, score_map, counts, instances)
        # Imported here, not at the top: the engine imports this module.
        from .engine import FeedResult
        result = FeedResult(
            items=ordered,
            next_page_max_id=None,
            has_more=pantry.has_more,
            score_map=score_map,
            # The running page cursor, not the pantry's min over the
            # whole accumulated set (same under snowflake ids; the next
            # max_id must be the last page's).
            scope_oldest_id=cursor_in,
            kitchen_meta=kitchen_meta,
            logger=ctx.logger,
            guard=guard_stats,
            author_counts=counts,
            instance_counts=instances,
        )
        engine.ui_idle(lambda: on_page(result, page_index))
