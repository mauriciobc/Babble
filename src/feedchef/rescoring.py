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
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from . import kitchen as kitchenmod
from . import sentiment as sentimentmod
from .textutil import content_of

if TYPE_CHECKING:
    from .stages import FeedResult

log = logging.getLogger('babble.feedchef')

# DEFAULT_STATUSES_LIMIT of Mastodon's api/base_controller.rb: more ids in
# one GET /statuses raise a validation error.
CHUNK = 20
# The whole counts fetch, in seconds (it ends sooner when cancelled).
FETCH_BUDGET = 10.0
COUNT_KEYS = ('favourites_count', 'reblogs_count', 'replies_count',
              'favourited', 'reblogged', 'bookmarked')
_MEMO_LIMIT = 2000


@dataclass(frozen=True)
class RescoreResult:
    """One rescoring pass over the posts on screen and the new ones: the
    score of each post by the id of its timeline entry, the relevance to the
    recipe's focus (None: no focus, or none left), and the ids of the posts
    that wear the Popular badge."""

    scores: dict[str, float]
    relevance: dict[str, float] | None
    fire_ids: list[str]


def shown_id(status: dict[str, Any]) -> str:
    """The id of the post the reader sees (the boosted post for a boost)."""
    return str(content_of(status).get('id') or '')


def counts_of(status: dict[str, Any]) -> dict[str, Any]:
    return {key: status[key] for key in COUNT_KEYS if key in status}


def fetch_counts(fetch: Callable[[list[str], threading.Event, float],
                                 list[dict[str, Any]]],
                 ids: list[str], cancel: threading.Event,
                 budget: float = FETCH_BUDGET) -> dict[str, dict[str, Any]]:
    """The counts of each post of *ids*, by id, in chunks of ``CHUNK``, one
    chunk after the other on the calling thread (the engine's worker):
    ``fetch(chunk, cancel, left)``, where *left* is what remains of the
    *budget*, and a request that is still out when *cancel* is set or the
    time is up is cancelled by the fetcher. A chunk that fails is left out
    (its posts keep the counts they had), and so is an id the server hid.
    No chunk starts once *cancel* is set or the budget is spent."""
    found: dict[str, dict[str, Any]] = {}
    deadline = time.monotonic() + budget
    for at in range(0, len(ids), CHUNK):
        left = deadline - time.monotonic()
        if cancel.is_set() or left <= 0:
            log.info('feedchef: counts fetch stopped after %d post(s)',
                     len(found))
            break
        try:
            for status in fetch(ids[at:at + CHUNK], cancel, left) or []:
                if isinstance(status, dict) and status.get('id') is not None:
                    found[str(status['id'])] = counts_of(status)
        except Exception as error:
            log.warning('feedchef: counts fetch failed: %s', error)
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
    result.rescored = RescoreResult(*kitchenmod.rescore(
        posts, recipe, server=server,
        sentiment_by_id=engine.sentiments.of(recipe, posts),
        now=engine.clock()))
    result.fresh_counts = fresh
