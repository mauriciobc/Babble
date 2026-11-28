# SPDX-License-Identifier: GPL-3.0-or-later
"""The rescoring step of a refresh in place (no widget, no GTK).

A recipe page that stays on screen keeps the score of each post in a cache,
and those scores drift: the clock moves freshness, a new post changes the
heat of a tag and the TF-IDF of the page, and the counts of a post grow. A
refresh therefore asks the engine, besides the new page, for one rescoring
pass over the posts on screen and the new ones together
(``kitchen.rescore``), on counts fetched afresh when the server can give
them in one request (``GET /statuses?id[]=``, 20 ids at most).
"""

from __future__ import annotations

import copy
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any, Callable

from . import kitchen as kitchenmod
from . import sentiment as sentimentmod
from .stages import FeedResult
from .textutil import content_of

log = logging.getLogger('babble.feedchef')

# DEFAULT_STATUSES_LIMIT of Mastodon's api/base_controller.rb: more ids in
# one GET /statuses raise a validation error.
CHUNK = 20
# The whole counts fetch, in seconds (it ends sooner when cancelled).
FETCH_BUDGET = 10.0
COUNT_KEYS = ('favourites_count', 'reblogs_count', 'replies_count',
              'favourited', 'reblogged', 'bookmarked')
_MEMO_LIMIT = 2000


def shown_id(status: dict[str, Any]) -> str:
    """The id of the post the reader sees (the boosted post for a boost)."""
    return str(content_of(status).get('id') or '')


def counts_of(status: dict[str, Any]) -> dict[str, Any]:
    return {key: status[key] for key in COUNT_KEYS if key in status}


def fetch_counts(fetch: Callable[[list[str], threading.Event],
                                 list[dict[str, Any]]],
                 ids: list[str], cancel: threading.Event,
                 budget: float = FETCH_BUDGET) -> dict[str, dict[str, Any]]:
    """The counts of each post of *ids*, by id, in chunks of ``CHUNK``,
    fetched together on a pool of this run: ``fetch(chunk, stop)``, where
    *stop* is set when the run is over (done, cancelled, or out of budget)
    so a request still out is cancelled with it. A chunk that fails, or does
    not answer in time, is left out (its posts keep the counts they had),
    and so is an id the server hid. Bounded and cancellable: it returns at
    once with what it has when *cancel* is set."""
    chunks = [ids[at:at + CHUNK] for at in range(0, len(ids), CHUNK)]
    if not chunks:
        return {}
    stop = threading.Event()
    pool = ThreadPoolExecutor(max_workers=min(3, len(chunks)),
                              thread_name_prefix='feedchef-counts')
    futures = [pool.submit(fetch, chunk, stop) for chunk in chunks]
    pool.shutdown(wait=False)
    deadline = time.monotonic() + budget
    pending = set(futures)
    try:
        while pending and not cancel.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                break
            _done, pending = wait(pending, timeout=min(0.1, left))
    finally:
        # Whatever is still out is of no use now: its request goes.
        stop.set()
    found: dict[str, dict[str, Any]] = {}
    for future in futures:
        if future in pending or future.cancelled():
            future.cancel()
            continue
        try:
            for status in future.result() or []:
                if isinstance(status, dict) and status.get('id') is not None:
                    found[str(status['id'])] = counts_of(status)
        except Exception as error:
            log.warning('feedchef: counts fetch failed: %s', error)
    if pending:
        log.info('feedchef: counts fetch: %d chunk(s) did not answer',
                 len(pending))
    return found


def with_counts(head: list[dict[str, Any]],
                fresh: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Copies of the *head* posts carrying the fresh counts (into the
    boosted post for a boost); a post with none is passed on as it is."""
    patched = []
    for status in head:
        counts = fresh.get(shown_id(status))
        if not counts:
            patched.append(status)
            continue
        copied = copy.copy(status)
        if isinstance(copied.get('reblog'), dict):
            copied['reblog'] = dict(copied['reblog'])
        content_of(copied).update(counts)
        patched.append(copied)
    return patched


class Sentiments:
    """The sentiment of each post, judged once: keyed by the id and the
    edit time of the post the reader sees (an edit may change its text)."""

    def __init__(self):
        self._memo: dict[tuple[str, Any], float | None] = {}

    def of(self, recipe, posts) -> dict[str, float]:
        if not sentimentmod.recipe_needs_sentiment(recipe):
            return {}
        if len(self._memo) > _MEMO_LIMIT:
            self._memo.clear()
        found = {}
        for status in posts:
            sid = str(status.get('id') or '')
            key = (shown_id(status) or sid,
                   content_of(status).get('edited_at'))
            if key not in self._memo:
                self._memo[key] = sentimentmod.score_status(status)
            score = self._memo[key]
            if sid and score is not None:
                found[sid] = score
        return found


def rescore_head(engine, recipe, result: FeedResult,
                 head: list[dict[str, Any]], fetch_wanted: bool,
                 cancel: threading.Event) -> None:
    """Fill ``result.rescored`` and ``result.fresh_counts``: one rescoring
    pass over the *head* (the posts on screen) and the peek's new posts.
    Runs on the engine worker, after the peek's own cook; the audit record
    of the peek is the cook's, this pass observes nothing."""
    fresh: dict[str, dict[str, Any]] = {}
    fetch = getattr(engine, 'fetch_statuses', None)
    if fetch_wanted and fetch is not None and head:
        ids = list(dict.fromkeys(
            sid for sid in (shown_id(status) for status in head) if sid))
        fresh = fetch_counts(fetch, ids, cancel)
    if cancel.is_set():
        return
    posts = with_counts(head, fresh) + list(result.items)
    server = kitchenmod.EMPTY_TRENDS
    if kitchenmod.has_trending(recipe) and engine.fetch_trends is not None:
        try:
            server = engine.trends_executor.submit(
                engine.server_trends, recipe).result(5)
        except Exception:
            server = None
        if server is None or server is kitchenmod.EMPTY_TRENDS:
            # Trending scores read the server's trends: without them the
            # head would be scored on another scale than the cook that
            # put it on screen. The merge uses the peek's own scores.
            log.debug('feedchef: rescore skipped, trends unavailable')
            return
    result.rescored = kitchenmod.rescore(
        posts, recipe, server=server,
        sentiment_by_id=engine.sentiments.of(recipe, posts),
        now=engine.clock())
    result.fresh_counts = fresh
