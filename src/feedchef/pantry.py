# SPDX-License-Identifier: GPL-3.0-or-later
"""Pantry fetch/merge — mashdon FeedEngineImpl.fetchPantry semantics."""

from __future__ import annotations

import inspect
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import contract
from .recipe import FeedRecipe, normalize_hashtags
from .textutil import content_of, status_created_at

log = logging.getLogger('babble.feedchef')


class Cancelled(InterruptedError):
    """The cook was cancelled while it waited between two searches. Only
    this stops a search sequence: any other ``InterruptedError`` (a search
    callback's own) is a failed search like any other."""


class CancelAfter:
    """A cancel test that is also true once the pantry's budget is spent.

    A fetch already inside the bridge waits in short slices on the event
    bound to its thread; binding this instead makes a hung request end at
    the deadline, not at the transport's own (much longer) timeout
    (finding F6a). ``is_set`` is all the bridge asks of it."""

    def __init__(self, cancel: Any, deadline: float | None) -> None:
        self.cancel = cancel
        self.deadline = deadline

    def is_set(self) -> bool:
        if self.cancel is not None and self.cancel.is_set():
            return True
        return self.deadline is not None \
            and time.monotonic() >= self.deadline

SearchFn = Callable[[str], list[dict[str, Any]]]


@dataclass
class PantryResult:
    items: list[dict[str, Any]] = field(default_factory=list)
    scope_items: list[dict[str, Any]] = field(default_factory=list)
    # The raw hashtag and More Like This lists the merge mixed in (the
    # time window's later emissions cook them again over everything the
    # window fetched; the fast path hands them on).
    hashtag_posts: list[dict[str, Any]] = field(default_factory=list)
    more_like_this: list[dict[str, Any]] = field(default_factory=list)
    scope_oldest_id: str | None = None
    has_more: bool = False
    timed_out: bool = False
    cancelled: bool = False
    fetched_count: int = 0
    deduplicated_count: int = 0


_mlt_cache: dict[str, tuple[float, list[dict[str, Any]],
                            dict[str, list[str]],
                            dict[str, list[dict[str, Any]]]]] = {}
# One engine per view is the architecture, so two cooks on two workers
# share this cache for real: every read/prune/write below takes this
# lock, or a prune racing another cook's insert loses entries (or
# raises KeyError deleting what the other cook already pruned).
_mlt_cache_lock = threading.Lock()
_MLT_TTL = 30.0


def _filter_tags(statuses: list[dict], tags: list[str], include: bool,
                 trace=None, bucket: str = '') -> list[dict]:
    """The posts that carry one of *tags* (*include*) or none of them."""
    if not tags:
        return statuses
    reason = ('pantry_missing_included_tag' if include
              else 'pantry_excluded_tag')
    kept = []
    for item in statuses:
        if any(contract.has_tag(item, tag) for tag in tags) == include:
            kept.append(item)
        elif trace is not None and item.get('id'):
            trace.drop(bucket, str(item['id']), reason)
    return kept


def oldest_id(statuses: list[dict[str, Any]]) -> str | None:
    if not statuses:
        return None
    best = None
    best_ts = None
    for status in statuses:
        created = status_created_at(status, content=True)
        sid = str(status.get('id') or '')
        if not sid:
            continue
        if best is None or (
                created is not None and (best_ts is None or created < best_ts)
                ) or (created is None and best_ts is None and sid < best):
            best = sid
            best_ts = created
    return best


def scope_cursor(statuses: list[dict[str, Any]]) -> str | None:
    """Paging cursor of a scope page: the smallest wrapper id.

    Mastodon pages by the id of the timeline entry (the wrapper of a
    boost), not by the created_at of the boosted post, so the cursor is
    taken from the wrapper ids. Digit ids compare as integers; for any
    other id the page is newest first, so the last one is the oldest.
    """
    ids = [str(status.get('id') or '') for status in statuses]
    ids = [sid for sid in ids if sid]
    if not ids:
        return None
    if all(sid.isdigit() for sid in ids):
        return min(ids, key=int)
    return ids[-1]


def scope_has_more(page: list[dict[str, Any]],
                   max_id: str | None = None) -> bool:
    """Whether the scope may have older posts below *page*.

    Only an empty page ends a timeline. A page shorter than the limit
    asked for is not the end: Mastodon drops what it cannot show after
    it picks the page (a deleted post, a boost undone, a post a filter
    hides), so a home page of 40 often comes back with 37. A page whose
    cursor did not move past *max_id* is the end too, so a server that
    answers the same page again cannot keep the reader paging on it."""
    cursor = scope_cursor(page)
    return cursor is not None and cursor != max_id


def _content_id(status: dict[str, Any]) -> str:
    """The post a wrapper shows: the boosted post's id, or the wrapper's
    own when it is not a boost or the boosted post has none."""
    sid = str(status.get('id') or '')
    return str(content_of(status).get('id') or sid)


def merge_pantry(
    *,
    more_like_this: list[dict[str, Any]],
    hashtag_posts: list[dict[str, Any]],
    scope_posts: list[dict[str, Any]],
    includes: list[str],
    excludes: list[str],
    origins=None,
) -> list[dict[str, Any]]:
    # *origins*: an optional ``audit.PantryTrace``, an out-map for the audit
    # (where each post came from, why it was dropped); never read here.
    # Included hashtags bind every source whose posts are not tagged by
    # construction: the scope and the More Like This search (a focus
    # narrows within the recipe, it does not escape it). A hashtag
    # timeline is the posts of one included tag, so it matches already;
    # the final contract guard asserts it.
    scope = _filter_tags(
        _filter_tags(scope_posts, excludes, False, origins, 'scope'),
        includes, True, origins, 'scope')
    tags = _filter_tags(hashtag_posts, excludes, False, origins, 'hashtag')
    mlt = _filter_tags(
        _filter_tags(more_like_this, excludes, False, origins, 'focus'),
        includes, True, origins, 'focus')
    # One post, however many boosts carried it. The walk is focus, then
    # hashtag, then scope. The same wrapper id twice is still a duplicate
    # (the first copy stands for the id). A different wrapper of the same
    # content loses to the one with the greater ``kitchen._id_key`` (the
    # newer id); an equal key keeps the earlier bucket. The winner stays
    # where it stood in this walk.
    from .kitchen import _id_key
    entries = []
    for name, bucket in (('focus', mlt), ('hashtag', tags),
                         ('scope', scope)):
        for status in bucket:
            sid = str(status.get('id') or '')
            if not sid:
                if origins is not None:
                    origins.no_id += 1
                continue
            entries.append((name, status, sid))
    best: dict[str, tuple] = {}
    for index, (_name, status, _sid) in enumerate(entries):
        cid = _content_id(status)
        key = _id_key(status)
        current = best.get(cid)
        if current is None or key > current[0]:
            best[cid] = (key, index)
    winner_at = {index for _key, index in best.values()}
    seen: set[str] = set()
    merged = []
    for index, (name, status, sid) in enumerate(entries):
        if sid in seen:
            if origins is not None:
                origins.duplicate(name, sid)
            continue
        seen.add(sid)
        if index not in winner_at:
            if origins is not None:
                origins.drop(name, sid, 'pantry_duplicate_content')
            continue
        merged.append(status)
        if origins is not None:
            origins.keep(name, sid)
    return merged


def takes_timeout(search: SearchFn) -> bool:
    """Whether *search* can be given what is left of a budget."""
    try:
        return 'timeout' in inspect.signature(search).parameters
    except (TypeError, ValueError):
        return False


def cancel_binder(engine: Any):
    """A binder that gives a search thread the asking transaction's own
    cancel (and the pantry deadline), as the scope and hashtag fetches get
    (N16): a superseded refresh then ends its transport request at once,
    not at the transport's own timeout."""
    return lambda deadline, cancel: engine.bind_cancel(
        CancelAfter(cancel, deadline))


def budgeted(search: SearchFn, deadline: float | None,
             cancel: Any, *, bind: Any = None) -> SearchFn:
    """*search* held to what is left of *deadline* (``time.monotonic()``).

    A search that takes a ``timeout`` (the bridge's does, and cancels its
    request) is given what is left of the budget; either way it runs on a
    helper thread that is waited for until the deadline: past it the wait
    raises ``TimeoutError`` and the helper is left to end on its own (it is
    a daemon, so it cannot hold the process at quit). A search that ignores
    its timeout therefore cannot hold a cook or a refresh past the budget
    (N16). *bind*, when given, is called on the helper thread before the
    search with ``(deadline, cancel)`` so the transport sees that
    transaction's cancel (``cancel_binder``). A *cancel* ends the wait with
    ``InterruptedError``. This is what puts More Like This inside the
    pantry's declared budget (finding F6b)."""
    takes = takes_timeout(search)

    def held(query):
        left = None if deadline is None else max(
            0.05, deadline - time.monotonic())
        box: dict[str, Any] = {}

        def work():
            try:
                if bind is not None:
                    bind(deadline, cancel)
                box['value'] = (search(query, timeout=left) if takes
                                else search(query))
            except BaseException as error:
                box['error'] = error

        helper = threading.Thread(target=work, daemon=True,
                                  name='feedchef-search')
        helper.start()
        if left is not None:
            end = time.monotonic() + left
            while helper.is_alive():
                if cancel is not None and cancel.is_set():
                    raise InterruptedError('cancelled')
                if time.monotonic() >= end:
                    raise TimeoutError('the search did not answer in time')
                helper.join(0.05)
        else:
            while helper.is_alive():
                if cancel is not None and cancel.is_set():
                    raise InterruptedError('cancelled')
                helper.join(0.05)
        if 'error' in box:
            raise box['error']
        return box['value']
    return held


def fetch_more_like_this(
    recipe: FeedRecipe,
    search: SearchFn,
    *,
    now: float | None = None,
    terms: dict[str, list[str]] | None = None,
    sequences: dict[str, list[dict[str, Any]]] | None = None,
    pause: Callable[[], None] | None = None,
    scope: str = '',
    deadline: float | None = None,
    expired: list[bool] | None = None,
    failed: list[bool] | None = None,
) -> list[dict[str, Any]]:
    # *scope*: whose search it is (the account key): the cache is shared by
    # the process, and one account's results are never another's (F6b).
    # *pause*: called between two searches (Java staggers them, to stay
    # under the servers' rate limit for search); it may raise
    # ``Cancelled`` to stop, which is not a failed search and is not
    # caught here. *terms*: an optional out-map, post id -> the focus terms it was
    # found by (for the audit); a cache hit fills it too. *sequences*
    # likewise: term -> the posts its search gave, in order.
    # *deadline*: no search is issued once it has passed; what was found by
    # then is returned, *expired* gets a True, and the partial answer is
    # not cached. *failed*: a search raised; *failed* gets a True (the
    # caller records it as a soft failure) and the partial answer is
    # likewise not cached.
    hashtags = normalize_hashtags(recipe.kitchen.active_focus_hashtags or [])
    keywords = [str(item).strip().lower()
                for item in (recipe.kitchen.active_focus_keywords or [])
                if str(item).strip()]
    if not hashtags and not keywords:
        return []
    key = scope + '\n' + '|'.join(hashtags) + '#' + '|'.join(keywords[:1])
    now = time.time() if now is None else now
    with _mlt_cache_lock:
        cached = _mlt_cache.get(key)
    if cached and now - cached[0] <= _MLT_TTL:
        _report_found(terms, sequences, cached[2], cached[3])
        return list(cached[1])
    collected, found_by, by_term, late, search_failed = _search_focus(
        hashtags, keywords, search, pause, deadline)
    if search_failed and failed is not None:
        failed.append(True)
    if late:
        # Cut short (deadline, cancel) or a search failed: what was
        # found stands, but the answer is never cached — a failure
        # cached for the TTL would suppress the focus for the next
        # cooks too, which is how one transient 5xx hid it for 30 s.
        # Only a deadline cut counts as expired (a timed-out pantry);
        # a failure is reported through *failed*, not as a timeout.
        if expired is not None and not search_failed:
            expired.append(True)
        _report_found(terms, sequences, found_by, by_term)
        return collected
    with _mlt_cache_lock:
        # Drop cache entries older than 60 s.
        for name in [name for name, (stamp, *_rest) in _mlt_cache.items()
                     if now - stamp > 60]:
            del _mlt_cache[name]
        _mlt_cache[key] = (now, collected, found_by, by_term)
    _report_found(terms, sequences, found_by, by_term)
    return collected


def _search_focus(hashtags, keywords, search, pause, deadline=None):
    """The searches of More Like This: (posts, term(s) each was found by,
    posts by term, whether the *deadline* cut it short, whether a search
    *failed*). A failed search gives up the rest of the sequence but
    keeps what earlier searches found; ``Cancelled`` from *pause* is not
    a failure and goes on up."""
    collected: list[dict[str, Any]] = []
    found_by: dict[str, list[str]] = {}
    by_term: dict[str, list[dict[str, Any]]] = {}
    try:
        queries = ([(tag, '#' + tag) for tag in hashtags[:3]] if hashtags
                   else [(keywords[0], keywords[0])])
        for position, (term, query) in enumerate(queries):
            if position and pause is not None:
                pause()
            if deadline is not None and time.monotonic() >= deadline:
                return collected, found_by, by_term, True, False
            found = search(query)[:20]
            collected.extend(found)
            by_term[term] = list(found)
            for status in found:
                names = found_by.setdefault(str(status.get('id') or ''), [])
                if term not in names:
                    names.append(term)
    except Cancelled:
        raise
    except InterruptedError as error:
        # A search the cook's cancel or the pantry deadline cut short: a
        # soft failure (the cook notices its own cancel at its next
        # checkpoint), not a warning. It is marked *late* so the empty (or
        # partial) answer is never cached: a cut is not a completed search,
        # and a 60 s cache entry of it would hide the focus from the next
        # cook (finding F6b).
        log.debug('feedchef: MLT search interrupted: %s', error)
        return collected, found_by, by_term, True, False
    except TimeoutError:
        # The pantry's budget ran out inside a search: what came before it
        # stays, and the cut is reported like one between searches.
        return collected, found_by, by_term, True, False
    except Exception as error:
        # A failed search gives up the rest of the sequence, not what
        # earlier searches already found: partial results stand, and
        # 'late' keeps the answer out of the cache (see the caller), so
        # the next cook retries the failed term instead of serving
        # this failure for the TTL.
        log.warning('feedchef: MLT search failed: %s', error)
        return collected, found_by, by_term, True, True
    return collected, found_by, by_term, False, False


def _report_found(terms, sequences, found_by, by_term) -> None:
    """Fill the audit's out-maps (copies: the cache keeps its own)."""
    if terms is not None:
        terms.update({sid: list(found) for sid, found in found_by.items()})
    if sequences is not None:
        sequences.update({term: list(found)
                          for term, found in by_term.items()})


def build_pantry(
    recipe: FeedRecipe,
    *,
    scope_posts: list[dict[str, Any]],
    hashtag_posts: list[dict[str, Any]] | None = None,
    more_like_this: list[dict[str, Any]] | None = None,
    max_id: str | None = None,
    count: int = 80,
    origins=None,
) -> PantryResult:
    includes = recipe.pantry.hashtags_include
    excludes = recipe.pantry.hashtags_exclude
    tags = hashtag_posts or []
    mlt = more_like_this or []
    if max_id is not None:
        tags = []
        mlt = []
    merged = merge_pantry(
        more_like_this=mlt,
        hashtag_posts=tags,
        scope_posts=scope_posts,
        includes=includes,
        excludes=excludes,
        origins=origins,
    )
    # Pagination follows the scope page (Babble cursor = scope's smallest
    # wrapper id).
    # Hashtag/MLT enrichment on page 1 must not hide further scope pages.
    # *count* is the limit the page was asked with; a page shorter than it
    # still has more below it (``scope_has_more``).
    return PantryResult(
        items=merged,
        scope_items=list(scope_posts),
        hashtag_posts=list(tags),
        more_like_this=list(mlt),
        scope_oldest_id=scope_cursor(scope_posts),
        has_more=scope_has_more(scope_posts, max_id),
        fetched_count=len(scope_posts) + len(tags) + len(mlt),
        deduplicated_count=len(merged),
    )
