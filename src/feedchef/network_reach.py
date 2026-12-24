# SPDX-License-Identifier: GPL-3.0-or-later
"""Degree-bounded following reach (mashdon NetworkReachCalculator).

``max_degrees is None`` disables the filter; 0 keeps only the viewer's own
posts. The preload starts from the viewer's following list and walks the
follow graph breadth-first up to ``max_degrees``, one bounded page at a
time, keeping each account's degree in a graph persisted beside the follow
list. A graph that hit a page cap is flagged ``truncated``: an account it
did not reach is unknown (degree -1), and the filter treats unknown as not
allowed unless ``include_unknown`` switched it off.

Babble deviation from Java: the filter **fails closed**. Java let everyone
in while the follow list was loading or empty. Here the content author of
a post (the boosted account for a boost) must be within the degrees or be
the viewer, and while the list is not known the engine waits for it
(``wait_usable``) and, if it cannot be loaded, the cook fails with
``FollowListError`` instead of showing strangers. A follow list that loaded
and is empty is a valid answer: only the viewer's own posts show.

The list is cached on disk per account. A cache is read on first use (the
cook or preload worker, never the engine's constructor) and is *stale*
until this session's preload replaces it: it answers the first read at
once and may miss a follow made since it was written, or keep an
unfollowed account, until the refresh lands. The preload runs when a
timeline opens, so the cache is never older than the last time one did.
"""

from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from .. import privatefiles
from . import contract
from .recipe import FeedRecipe, NetworkReachConfig, uses_connection

log = logging.getLogger('babble.feedchef')

# 250 x 80 accounts: above every follow limit Mastodon servers set by
# default (7,500), so the cap is not a practical truncation; if it is hit
# the list is flagged ``truncated`` and logged.
MAX_PAGES = 250
PAGE_LIMIT = 80
# The breadth-first walk above degree one: one page of each account's
# following list, and this many requests in all for one preload. A graph
# larger than that is sampled, never walked whole; what was not reached is
# unknown and flagged ``truncated``.
BFS_PAGES_PER_ACCOUNT = 1
BFS_PAGE_BUDGET = 40
_root = None
_lock = privatefiles.KeyedLocks()


class FollowListError(Exception):
    """The list of people the viewer follows is not known and could not
    be loaded, so "Only People I Follow" cannot be applied."""


def set_root(path: str | None) -> None:
    global _root
    _root = path


def _dir() -> str:
    return privatefiles.xdg_dir('cache', 'babble', 'feed-chef-reach',
                                root=_root)


def _path(account_key: str) -> str:
    return os.path.join(_dir(), privatefiles.safe_name(account_key)
                        + '.json')


def needs_follow_list(config: NetworkReachConfig) -> bool:
    """Whether applying the filter needs the follow list."""
    return contract.reach_kind(config) == 'follows'


def reads_follow_graph(recipe: FeedRecipe) -> bool:
    """Whether a cook of *recipe* reads the follow graph at all: the reach
    filter, or the flat "Connections" bonus."""
    return (needs_follow_list(recipe.pantry.network_reach)
            or uses_connection(recipe))


def graph_depth(recipe: FeedRecipe) -> int:
    """How deep a cook of *recipe* needs the graph: the reach filter's
    ``max_degrees``, or 1 for Connections alone (it reads first-degree
    follows only; an imported depth is not walked for it)."""
    if not needs_follow_list(recipe.pantry.network_reach):
        return 1
    return max(1, int(recipe.pantry.network_reach.max_degrees or 1))


@dataclass
class ReachCache:
    # unknown: nothing yet | loading | ready: a list is known (it may be
    # empty or stale) | failed: no list and the last load failed.
    status: str = 'unknown'
    following_ids: set[str] | None = None
    # account id -> degree: 0 the viewer, 1 a follow, 2+ through the graph.
    # None when no graph is known; every following id is in it as 1.
    degrees: dict[str, int] | None = None
    self_id: str = ''
    stale: bool = False
    error: str = ''
    truncated: bool = False
    # How deep the walk that built this graph went (0: no graph). A graph
    # shallower than a recipe's depth is a partial answer for it.
    depth: int = 0


def stored_depth(value: Any, degrees: dict[str, int] | None) -> int:
    """The depth of a graph: the stored one when it is a whole number, else
    the deepest degree it holds (a file from before the depth was kept)."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    return max((degrees or {}).values(), default=0)


def read_degrees(value: Any, following: set[str],
                 self_id: str) -> dict[str, int]:
    """The degree of each account from a stored map (or None), made
    consistent with the viewer's following list: the viewer is 0, every
    following is 1, and a stored degree of 1 or more for another account is
    kept. Anything malformed is left out, never raised (a cache is text on
    disk)."""
    found: dict[str, int] = {}
    if self_id:
        found[self_id] = 0
    if isinstance(value, dict):
        for key, degree in value.items():
            if isinstance(degree, bool) or not isinstance(degree, int) \
                    or degree < 1:
                continue
            sid = str(key or '')
            # The viewer is degree zero whatever a damaged cache says.
            if sid and sid != self_id:
                found[sid] = degree
    for sid in following:
        found[sid] = 1
    return found


class NetworkReachCalculator:
    def __init__(self, account_key: str, self_account_id: str):
        self.account_key = account_key
        self.self_account_id = str(self_account_id or '')
        self._cache = ReachCache(self_id=self.self_account_id)
        self._lock = _lock(account_key)
        self._changed = threading.Condition(self._lock)
        # The persisted graph is read on first use, never here: the
        # engine is built on the main thread, and a recipe that reads no
        # graph (no reach filter, no Connections) must not pay for it.
        self._loaded = False
        self._load_lock = threading.Lock()

    def _ensure_loaded(self) -> None:
        """Read the persisted graph once, on the thread that first needs
        it (a cook or the preload worker), so opening a page does no
        disk I/O for a recipe that reads no graph."""
        if self._loaded:
            return
        with self._load_lock:
            if self._loaded:
                return
            with self._lock:
                # A walk that already answered is newer than the disk:
                # never replace it, and do not read at all.
                if self._cache.following_ids is not None:
                    self._loaded = True
                    return
            self._load_disk()
            self._loaded = True

    def _load_disk(self) -> None:
        path = _path(self.account_key)
        if not os.path.isfile(path):
            return
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                raw = json.load(handle)
            ids = {str(item) for item in raw.get('following_ids') or []}
            degrees = read_degrees(raw.get('degrees'), ids,
                                   self.self_account_id)
            with self._lock:
                if self._cache.following_ids is not None:
                    # A concurrent walk finished first; its list is newer
                    # than the file this read started from.
                    return
                self._cache = ReachCache(
                    status='ready', following_ids=ids, degrees=degrees,
                    stale=True, self_id=self.self_account_id,
                    truncated=bool(raw.get('truncated')),
                    depth=stored_depth(raw.get('depth'), degrees))
        except (OSError, ValueError, TypeError, AttributeError) as error:
            log.error('feedchef: reach cache read failed: %s', error)

    def _save_disk(self, ids: set[str], degrees: dict[str, int],
                   truncated: bool, keep_deeper: bool = False,
                   depth: int = 1) -> None:
        """Write the graph.

        *keep_deeper* is for a walk that read only the first degree (every
        engine of an account writes this file): it must not overwrite the
        degree-2 graph another recipe saved, so entries it did not reach
        keep their deeper degree. A walk that did go deeper replaces the
        graph: someone who left the extended network is then dropped, which
        a merge for ever would prevent."""
        merged = dict(degrees)
        if keep_deeper:
            try:
                with open(_path(self.account_key), 'r',
                          encoding='utf-8') as handle:
                    raw = json.load(handle)
                old = read_degrees(raw.get('degrees'), set(),
                                   self.self_account_id)
                old_truncated = bool(raw.get('truncated'))
                old_depth = stored_depth(raw.get('depth'), old)
            except (OSError, ValueError, TypeError, AttributeError):
                old, old_truncated, old_depth = {}, False, 0
            kept = False
            for sid, degree in old.items():
                if degree > 1 and sid not in merged:
                    merged[sid] = degree
                    kept = True
            # The kept deeper entries come from a walk that may have been
            # sampled: the file must not call the merged graph complete.
            if kept:
                truncated = truncated or old_truncated
                depth = max(depth, old_depth)
        privatefiles.private_dir(_dir())
        privatefiles.atomic_write_text(
            _path(self.account_key),
            json.dumps({'following_ids': sorted(ids),
                        'degrees': {sid: int(merged[sid])
                                    for sid in sorted(merged)},
                        'truncated': bool(truncated),
                        'depth': int(depth),
                        'updated_at': time.time()}))

    def cache_snapshot(self) -> ReachCache:
        self._ensure_loaded()
        with self._lock:
            cache = self._cache
            return ReachCache(
                status=cache.status,
                following_ids=(None if cache.following_ids is None
                               else set(cache.following_ids)),
                degrees=(None if cache.degrees is None
                         else dict(cache.degrees)),
                self_id=cache.self_id, stale=cache.stale,
                error=cache.error, truncated=cache.truncated,
                depth=cache.depth)

    def mark_loading(self) -> None:
        """A refresh starts. A list already known (from disk) stays
        usable meanwhile; with none, cooks wait."""
        with self._changed:
            self._cache.error = ''
            if self._cache.following_ids is None:
                self._cache.status = 'loading'
            self._changed.notify_all()

    def set_following(self, ids: set[str], truncated: bool = False,
                      degrees: dict[str, int] | None = None,
                      keep_deeper: bool = False,
                      depth: int | None = None) -> None:
        """A loaded list (and graph): what the preload found. *degrees* is
        None for a degree-1 list (read as the viewer 0, each follow 1);
        *keep_deeper* keeps the persisted degrees this walk did not reach
        (a degree-1 walk only, see ``_save_disk``); *depth* is how deep the
        walk went (None: the deepest degree in the graph, at least 1)."""
        ids = {str(item) for item in ids}
        graph = read_degrees(degrees, ids, self.self_account_id)
        depth = max(1, depth or max(graph.values(), default=1))
        with self._changed:
            self._cache.following_ids = set(ids)
            self._cache.degrees = graph
            self._cache.status = 'ready'
            self._cache.stale = False
            self._cache.error = ''
            self._cache.truncated = truncated
            self._cache.depth = depth
            self._changed.notify_all()
        self._save_disk(ids, graph, truncated, keep_deeper=keep_deeper,
                        depth=depth)

    def set_failed(self, error: str) -> None:
        """The load failed. A stale list from disk stays in use; with no
        list, cooks fail instead of guessing."""
        with self._changed:
            self._cache.error = error
            if self._cache.following_ids is None:
                self._cache.status = 'failed'
            self._changed.notify_all()

    def wait_usable(self, cancel: threading.Event,
                    timeout: float) -> ReachCache:
        """Block until a follow list is known. Raises FollowListError when
        the load failed or *timeout* seconds passed, InterruptedError when
        *cancel* is set."""
        self._ensure_loaded()
        deadline = time.monotonic() + timeout
        with self._changed:
            while True:
                cache = self._cache
                if cache.following_ids is not None:
                    return self.cache_snapshot()
                if cache.status == 'failed':
                    raise FollowListError(
                        cache.error or 'the follow list failed to load')
                if cancel.is_set():
                    raise InterruptedError('cancelled')
                left = deadline - time.monotonic()
                if left <= 0:
                    raise FollowListError(
                        'the follow list did not load in time')
                self._changed.wait(min(0.1, left))

    def apply_filter(
        self,
        statuses: list[dict[str, Any]],
        config: NetworkReachConfig,
        snapshot: ReachCache | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """The posts the reach filter lets through. *snapshot* is the page's
        one reading of the cache (None: read it now), so every stage of the
        page judges the same graph."""
        snap = snapshot if snapshot is not None else self.cache_snapshot()
        stats = {
            'cache_status': snap.status,
            'cache_size': len(snap.following_ids or ()),
            'stale': snap.stale,
            'truncated': snap.truncated,
            'fallback': None,
        }
        kind = contract.reach_kind(config)
        if kind is None:
            return statuses, stats
        if kind == 'follows' and snap.following_ids is None:
            raise FollowListError('the follow list is not known')
        kept = [status for status in statuses
                if contract.reach_allows(
                    config, contract.author_id(status), snap.following_ids,
                    self.self_account_id, snap.degrees)]
        return kept, stats


FollowingPageFn = Callable[[str | None], tuple[list[dict], str | None]]
AccountFollowingFn = Callable[[str, str | None],
                              tuple[list[dict], str | None]]


def _ids_of(accounts) -> set[str]:
    found = set()
    for account in accounts or ():
        if isinstance(account, dict) and account.get('id') is not None:
            found.add(str(account['id']))
    return found


def _viewer_pages(fetch_page: FollowingPageFn) -> tuple[set[str], bool]:
    """The viewer's whole following list (cap MAX_PAGES x 80), and
    whether the cap cut it. ``fetch_page(max_id)``."""
    all_ids: set[str] = set()
    max_id = None
    truncated = False
    for index in range(MAX_PAGES):
        accounts, next_max = fetch_page(max_id)
        if not accounts:
            break
        all_ids |= _ids_of(accounts)
        if not next_max or next_max == max_id:
            break
        max_id = next_max
        truncated = index == MAX_PAGES - 1
    return all_ids, truncated


def _account_pages(fetch, account_id: str, cap: int
                   ) -> tuple[set[str], int, bool]:
    """One account's following list, at most *cap* pages:
    ``(ids, pages, complete)``. ``fetch(account_id, max_id)``."""
    found: set[str] = set()
    max_id = None
    pages = 0
    while pages < cap:
        accounts, next_max = fetch(account_id, max_id)
        pages += 1
        found |= _ids_of(accounts)
        if not accounts or not next_max or next_max == max_id:
            return found, pages, True
        max_id = next_max
    return found, pages, False


class _Stopped(Exception):
    """The walk was cancelled: nothing it found is kept."""


def _read_level(fetch, frontier, per, budget, stopped):
    """The following of each account of *frontier*, until *budget* requests
    are spent: ``(ids, requests, complete)``."""
    spent = 0
    complete = True
    following: list[str] = []
    for account in frontier:
        if spent >= budget:
            return following, spent, False
        if stopped():
            raise _Stopped
        try:
            found, used, whole = _account_pages(fetch, account, per)
        except Exception as error:
            if stopped():
                raise _Stopped from None
            log.warning('feedchef: following of %s failed: %s',
                        account, error)
            spent += 1
            complete = False
            continue
        if stopped():
            raise _Stopped
        spent += used
        complete = complete and whole
        following.extend(found)
    return following, spent, complete


def _walk_deeper(degrees, first, wanted, *, fetch, per, budget, rng, stopped):
    """Add to *degrees* the accounts *first* leads to, down to degree
    *wanted*; whether the walk read all of them."""
    whole = True
    frontier = first
    for depth in range(2, wanted + 1):
        # Sorted first so a seeded rng gives the same order whatever
        # the set iteration order was.
        frontier = sorted(frontier)
        rng.shuffle(frontier)
        found, spent, complete = _read_level(fetch, frontier, per, budget,
                                             stopped)
        budget -= spent
        whole = whole and complete
        frontier = [sid for sid in dict.fromkeys(found)
                    if sid not in degrees]
        degrees.update(dict.fromkeys(frontier, depth))
        if not frontier:
            break
        if budget <= 0:
            # The requested depth was reached (nothing deeper was
            # asked): complete. Otherwise the next level is missing.
            return whole and depth == wanted
    return whole


def preload_following(
    calculator: NetworkReachCalculator,
    fetch_page: FollowingPageFn,
    *,
    fetch_account_following: AccountFollowingFn | None = None,
    max_degrees: int = 1,
    pages_per_account: int = BFS_PAGES_PER_ACCOUNT,
    page_budget: int = BFS_PAGE_BUDGET,
    cancel: Any = None,
    rng: random.Random | None = None,
    known_following: tuple[set[str], bool] | None = None,
) -> None:
    """Load the follow graph up to *max_degrees* and store it.

    ``fetch_page(max_id)`` pages the viewer's own following (cap
    MAX_PAGES x 80); ``fetch_account_following(account_id, max_id)`` pages
    anyone's, for the breadth-first walk above degree one. A failed page of
    the viewer's list fails the whole load: a partial list would hide
    followed people and be saved as if it were complete. A failed page of a
    later account only makes the graph incomplete (flagged ``truncated``):
    it is a sample, not a promise. Each account is read for at most
    *pages_per_account* pages and the whole walk spends at most
    *page_budget* requests.

    *cancel* (an event, checked between requests) stops the walk at
    shutdown: nothing is written then, so a partial graph never replaces the
    one a previous session persisted.

    A graph larger than the budget is sampled: each level's accounts are
    taken in an order drawn from *rng* (a fresh ``random.Random()`` when
    None; a test passes a seeded one), so successive walks reach different
    accounts instead of always the first ones in id order.

    *known_following* is ``(ids, truncated)`` of the viewer's list a walk
    just loaded: this walk starts from it instead of fetching the list
    again (a deeper walk queued behind a shallower one).
    """
    def stopped():
        return cancel is not None and cancel.is_set()

    calculator.mark_loading()
    try:
        if known_following is not None:
            all_ids, truncated = set(known_following[0]), known_following[1]
        else:
            all_ids, truncated = _viewer_pages(fetch_page)
    except Exception as error:
        if stopped():
            return
        log.error('feedchef: following page failed: %s', error)
        calculator.set_failed(str(error) or error.__class__.__name__)
        return
    if stopped():
        return
    degrees = read_degrees(None, all_ids, calculator.self_account_id)
    wanted = max(1, int(max_degrees or 1))
    # The depth actually walked: a breadth-first walk that could not run
    # (no way to fetch an account's following) read the first degree only.
    # A viewer who follows nobody has a whole (empty) graph at any depth.
    walked = wanted if (fetch_account_following is not None
                        or not all_ids) else 1
    if fetch_account_following is not None and wanted > 1 and all_ids:
        try:
            whole = _walk_deeper(
                degrees, all_ids, wanted, fetch=fetch_account_following,
                per=max(1, int(pages_per_account)),
                budget=max(0, int(page_budget)),
                rng=rng if rng is not None else random.Random(),
                stopped=stopped)
        except _Stopped:
            return
        truncated = truncated or not whole
    if stopped():
        return
    if truncated:
        log.warning('feedchef: follow graph truncated: %d accounts, up to '
                    'degree %d', len(degrees), wanted)
    # A first-degree walk keeps the deeper graph on disk; a deeper one is
    # authoritative and replaces it.
    calculator.set_following(all_ids, truncated=truncated, degrees=degrees,
                             keep_deeper=walked <= 1, depth=walked)


def apply_network_reach(
    statuses: list[dict[str, Any]],
    recipe: FeedRecipe,
    calculator: NetworkReachCalculator | None,
    snapshot: ReachCache | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    reach = recipe.pantry.network_reach
    if calculator is None or contract.reach_kind(reach) is None:
        return statuses, {'cache_status': 'skipped', 'stale': False,
                          'fallback': None}
    return calculator.apply_filter(statuses, reach, snapshot)
