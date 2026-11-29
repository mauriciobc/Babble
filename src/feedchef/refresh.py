# SPDX-License-Identifier: GPL-3.0-or-later
"""A refresh: fetch the newer deltas and recompose every retained candidate.

The reader's refresh keeps what they already have and ranks it again with
what arrived since (D1/D5). This module is the request between the source
and the stages: it gathers the newer-than scope page, the newer pages of up
to three included hashtags, and the More Like This searches again, merges
them into a copy of the candidate pool (a newer payload wins, UX-R03), and
runs the shared funnel over the union through ``stages.recompose``.

The semantics the source relies on:

* a scope delta is hard (a refresh without its newest page would silently
  claim to be current), a hashtag or More Like This delta is soft (the
  successful sources are recomposed and the failure is recorded);
* an empty delta still recomposes (D5), but it does not move the
  newer-than mark;
* the older scope cursor and ``has_more`` are carried through unchanged
  (AC-06): only the newer-than mark advances, and only from a successful
  scope delta, even when the kitchen later removes every returned post;
* the posts visible when the refresh began are protected through heat,
  similarity clustering and diversity (D6), and the similarity grouping
  sees at most ``kitchen.CLUSTER_LIMIT`` posts (D4);
* author and server counts start empty: the whole union is one session
  (a refresh is not a continuation of the pages before it).

No GTK, no request loop: ``FeedEngine`` runs this on its worker and the
source commits the returned pool and mark only when the result is current.
"""

from __future__ import annotations

import copy
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import postcache
from . import candidates as candmod
from . import kitchen as kitchenmod
from . import pantry as pantrymod
from . import stages
from .audit import origin_labels
from .stages import CookMode, ScopeFetchError

log = logging.getLogger('babble.feedchef')

# WP2: a refresh asks the newer pages of at most the recipe's three
# included hashtags (the same bound the first page uses).
DELTA_HASHTAGS = 3


@dataclass
class RefreshResult:
    """One accepted recomposition, ready for the source to commit.

    *result* is the page the kitchen produced (the same ``FeedResult`` a
    cook returns), *candidates* the merged pool the source should keep,
    *newest_scope_id* the mark to store for the next delta, and *deltas*
    the counts (``scope``, ``hashtag`` and ``focus`` fetched, ``new`` and
    ``updated`` candidates after deduplication). *evictions* names the
    candidates the pool cap removed, in the order removed. *soft_errors*
    are the hashtag/More Like This failures the refresh survived.
    """

    result: stages.FeedResult
    candidates: candmod.CandidatePool
    newest_scope_id: str | None
    deltas: dict[str, int] = field(default_factory=dict)
    candidate_count: int = 0
    evictions: list[str] = field(default_factory=list)
    soft_errors: list[str] = field(default_factory=list)
    protected: frozenset[str] = frozenset()
    cursor: str | None = None
    has_more: bool = False
    mode: str = CookMode.RECOMPOSE
    # The merge may exceed the pool's cap (all retained posts stay); the
    # source skips disk persistence while the union is past the cache's
    # bound. Both facts are also in ``recomposition`` metadata.
    pool_cap: int = 0
    overflow: bool = False
    persistable: bool = True


def advance_mark(current: str | None,
                 delta: Any) -> str | None:
    """The newer-than mark after a successful scope delta.

    An empty delta keeps *current* (D5: nothing newer arrived, so the next
    refresh must still ask from the same place), and a delta can only move
    the mark forward even if a server answers with older ids."""
    newest = candmod.newest_scope_id(delta)
    if newest is None:
        return current
    if current is None or candmod.id_key(newest) > candmod.id_key(current):
        return newest
    return current


def _visible_ids(values: Any) -> tuple[str, ...]:
    """The visible ids as a deterministic tuple, ignoring what is not one."""
    if values is None:
        return ()
    if isinstance(values, str):
        values = (values,)
    found = {str(value) for value in values if value is not None and value}
    return tuple(sorted(found))


def _focus_wanted(recipe) -> bool:
    kitchen = recipe.kitchen
    return bool(kitchen.active_focus_hashtags
                or kitchen.active_focus_keywords)


def _batch_count(batch: list[dict[str, Any]], known: set[str]
                 ) -> tuple[int, int]:
    """(new, updated) candidates in *batch* against *known*, updating it."""
    new = updated = 0
    for status in batch:
        status_id = str(status.get('id') or '')
        if status_id in known:
            updated += 1
        else:
            new += 1
            known.add(status_id)
    return new, updated


def gather_deltas(engine, recipe, *, min_id: str | None, count: int,
                  cancel: threading.Event, logger
                  ) -> tuple[list[dict[str, Any]], list[dict[str, Any]],
                             list[dict[str, Any]], list[str]]:
    """The newer scope, hashtag and More Like This posts of one refresh.

    Returns ``(scope, hashtags, focus, soft_errors)``. A scope failure
    (including its deadline) raises ``ScopeFetchError``; a hashtag failure
    or deadline is recorded in *soft_errors* and skipped. More Like This
    runs on this worker while the fetches run, as the first page does, and
    its search failures are soft (``pantry`` catches them; the wrapper here
    records them). Cancellation, by the event or by a stagger, raises.
    """
    tags = list(recipe.pantry.hashtags_include[:DELTA_HASHTAGS])
    pool = ThreadPoolExecutor(
        max_workers=1 + len(tags), thread_name_prefix='feedchef-refresh')
    scope_future = pool.submit(engine.newer_scope, min_id, count)
    tag_futures = [
        (tag, pool.submit(engine.newer_hashtag, tag, min_id, count))
        for tag in tags]
    pool.shutdown(wait=False)
    futures = [scope_future] + [future for _tag, future in tag_futures]
    soft: list[str] = []
    focus: list[dict[str, Any]] = []

    def watched(query):
        try:
            return engine.search_statuses(query)
        except Exception as error:
            soft.append('focus:%s' % error)
            logger.add_error('refresh:focus:%s' % error)
            raise

    timeout = (engine.pantry_timeout_base
               + engine.pantry_timeout_per_tag * len(tags))
    # The budget covers the whole refresh pantry, including the searches;
    # starting it only after More Like This would let a slow search exceed
    # the declared deadline before the wait below even begins.
    deadline = time.monotonic() + timeout
    try:
        if _focus_wanted(recipe) and engine.search_statuses is not None:
            focus = pantrymod.fetch_more_like_this(
                recipe, watched, pause=engine.stagger(cancel))
        if time.monotonic() >= deadline:
            logger.add_error('refresh:pantry:timed out')
            logger.persist()
            raise ScopeFetchError('the newer posts did not load in time')
        pending = set(futures)
        while pending and not cancel.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                break
            _done, pending = wait(pending, timeout=min(0.1, left))
        if cancel.is_set():
            raise InterruptedError('cancelled')
        if scope_future in pending:
            logger.add_error('refresh:scope:timed out')
            logger.persist()
            raise ScopeFetchError('the newer posts did not load in time')
        try:
            scope = list(scope_future.result() or [])
        except Exception as error:
            logger.add_error('refresh:scope:%s' % error)
            logger.persist()
            raise ScopeFetchError(
                'the newer posts did not load: %s' % error) from error
        hashtags: list[dict[str, Any]] = []
        for tag, future in tag_futures:
            if future in pending:
                error = 'timed out'
            else:
                try:
                    hashtags.extend(future.result() or [])
                    continue
                except Exception as found:
                    error = str(found)
            soft.append('hashtag:%s:%s' % (tag, error))
            logger.add_error('refresh:hashtag:%s:%s' % (tag, error))
        return scope, hashtags, focus, soft
    finally:
        for future in futures:
            if not future.done():
                future.cancel()


def _pool_origins(pool: candmod.CandidatePool) -> dict[str, list[str]]:
    """The provenance of every candidate in *pool*: wrapper id -> origins.

    ``CandidatePool.snapshot()`` is the one public view of its origins, and
    it already sorts them, so the record is deterministic without copying
    the payloads."""
    found = {}
    for entry in pool.snapshot():
        status = entry.get('status') or {}
        sid = str(status.get('id') or '')
        if sid:
            found[sid] = list(entry.get('origins') or ())
    return found


def recomposition_metadata(statuses, origins, *, retained=0, deltas=None,
                           previous_scope_id=None, newest_scope_id=None,
                           protected_ids=(), cursor=None, has_more=False,
                           evictions=(), soft_errors=(), cluster_limit=None,
                           candidate_cap=None, pool_cap=None,
                           disk_cap=None) -> dict[str, Any]:
    """The additive top-level facts of one recomposition.

    Stable fields (the combined input order and origins, the candidate
    and protected counts, cursor, ``has_more``, the D4 bound, and whether
    the pool overflowed or can be persisted) are derived from *statuses*
    and *origins*, so a replay can recompute them from the recorded input.
    Historical fields (*retained*, *deltas*, *previous_scope_id*,
    *newest_scope_id*, *evictions*, *soft_errors* and the pool caps) are
    the result of this refresh; a replay carries them over instead of
    rerunning the deltas.

    *candidate_cap* is the source pool's cap at refresh start (what
    ``overflow`` is measured against), *pool_cap* the possibly larger cap
    this merge needed, and *disk_cap* the post cache's bound (what
    ``persistable`` is measured against): a recomposition past it ranks
    in memory but is not persisted.
    """
    protected = frozenset(
        str(value) for value in protected_ids or ()
        if value is not None and str(value))
    rows = []
    counts: dict[str, int] = {}
    for status in statuses:
        sid = str(status.get('id') or '')
        labels = origin_labels((origins or {}).get(sid))
        if not labels:
            labels = ['scope']
        rows.append({'id': sid, 'origins': labels})
        for label in labels:
            counts[label] = counts.get(label, 0) + 1
    protected_count = sum(
        1 for status in statuses
        if str(status.get('id') or '') in protected)
    evicted = [str(value) for value in evictions or ()
               if value is not None and str(value)]
    count = len(statuses)
    candidate_cap = count if candidate_cap is None else int(candidate_cap)
    pool_cap = count if pool_cap is None else int(pool_cap)
    disk_cap = postcache.MAX_POSTS if disk_cap is None else int(disk_cap)
    metadata = {
        'mode': CookMode.RECOMPOSE,
        'retained': int(retained),
        'delta': {str(key): int(value)
                  for key, value in (deltas or {}).items()},
        'candidate_count': count,
        'candidate_cap': candidate_cap,
        'pool_cap': pool_cap,
        'disk_cap': disk_cap,
        'overflow': count > candidate_cap,
        'persistable': count <= disk_cap,
        'previous_scope_id': previous_scope_id,
        'newest_scope_id': newest_scope_id,
        'protected': protected_count,
        'protected_ids': sorted(protected),
        'cursor': cursor,
        'has_more': bool(has_more),
        'cluster_limit': (kitchenmod.CLUSTER_LIMIT
                          if cluster_limit is None else int(cluster_limit)),
        'evicted': len(evicted),
        'evicted_ids': evicted,
        'soft_errors': sorted(str(value) for value in soft_errors or ()),
        'input': rows,
        'origin_counts': {key: counts[key] for key in sorted(counts)},
    }
    return metadata


def _rank_union(engine, recipe, statuses, *, origins, metadata, count,
                hide, cook_id, page_index, variant, on_stage,
                cancel) -> stages.FeedResult:
    """Run the shared stages over a union whose provenance is *origins*.

    Both a live refresh and a replay use this tail; neither fetches here.
    The request facts the ranking reads (protected ids, the D4 grouping
    bound, the carried cursor) come from *metadata*."""
    protected = frozenset(str(value)
                          for value in metadata.get('protected_ids') or ()
                          if value is not None and str(value))
    cluster_limit = metadata.get('cluster_limit')
    args = stages.CookArgs(
        max_id=None, count=count, author_counts={}, hide=hide,
        cook_id=cook_id, page_index=page_index, hop=0, instance_counts={},
        peek=False, mode=CookMode.RECOMPOSE, protected=protected,
        cluster_limit=(kitchenmod.CLUSTER_LIMIT if cluster_limit is None
                       else int(cluster_limit)),
        variant=variant)
    ctx = stages.begin(engine, recipe, args, on_stage=on_stage,
                       cancel=cancel)
    return stages.recompose(
        ctx, list(statuses), cursor=metadata.get('cursor'),
        has_more=bool(metadata.get('has_more')), recomposition=metadata,
        origins=origins)


def recompose(engine, recipe, candidates: candmod.CandidatePool, *,
              visible_ids: Any = (), newest_scope_id: str | None = None,
              cursor: str | None = None, has_more: bool = False,
              count: int = 80,
              hide: Callable[[dict[str, Any]], bool] | None = None,
              cook_id: str | None = None, page_index: int = 0,
              variant: dict[str, Any] | None = None,
              on_stage: Callable[[str, list[dict[str, Any]]], None]
              | None = None,
              cancel: threading.Event | None = None) -> RefreshResult:
    """One recomposition, on the caller's thread (the engine worker).

    *candidates* is the pool the source holds; it is copied, never
    mutated, and the merged copy comes back in the result. *visible_ids*
    are the posts on screen when the refresh began: they are protected
    through the ranking cuts (D6), and are the visible half of the pool cap
    (D3). *newest_scope_id* is the mark the scope delta starts from and the
    one an empty delta keeps; *cursor* and *has_more* are the older paging
    state, returned unchanged.

    *cancel* is observed between the fetches and before the kitchen; a
    cancelled refresh raises ``InterruptedError`` and returns no result.
    """
    cancel = cancel if cancel is not None else threading.Event()
    recipe = copy.deepcopy(recipe)
    visible = _visible_ids(visible_ids)
    protected = frozenset(visible)
    retained = candidates.ordered_statuses()
    retained_ids = {str(status.get('id') or '') for status in retained}

    # A full cache whose posts are all visible must still rank the union:
    # the merged copy may exceed the source's cap for this refresh, but the
    # merge itself may never evict one of the retained (or protected) posts.
    # The exact bound is known once the deltas arrive.
    working = candmod.CandidatePool(
        cap=max(candidates.cap, len(retained), len(visible)))
    working.restore(candidates.snapshot())

    args = stages.CookArgs(
        max_id=None, count=count, author_counts={}, hide=hide,
        cook_id=cook_id, page_index=page_index, hop=0, instance_counts={},
        peek=False, mode=CookMode.RECOMPOSE, protected=protected,
        cluster_limit=kitchenmod.CLUSTER_LIMIT, variant=variant)
    ctx = stages.begin(engine, recipe, args, on_stage=on_stage,
                       cancel=cancel)
    # A failed or cancelled refresh raises here and leaves the source
    # untouched: only the pool copy above was ever written to.
    scope, hashtags, focus, soft = gather_deltas(
        engine, recipe, min_id=newest_scope_id, count=count,
        cancel=cancel, logger=ctx.logger)
    if cancel.is_set():
        raise InterruptedError('cancelled')
    # At least every retained candidate plus every delta post (an upper
    # bound: a duplicate adds no entry), and at least the visible count:
    # the merge can then never reach the cap and evict a visible post.
    working.cap = max(
        working.cap,
        len(retained) + len(scope) + len(hashtags) + len(focus),
        len(visible))
    known = set(retained_ids)
    deltas = {'scope': len(scope), 'hashtag': len(hashtags),
              'focus': len(focus), 'retained': len(retained)}
    new = updated = 0
    evictions: list[str] = []

    def merge(batch, origin, soft_origin=False):
        nonlocal new, updated
        try:
            evicted = working.extend(batch, origin, visible_ids=visible)
        except candmod.CandidateError as error:
            # A malformed scope payload is a hard refresh failure; a
            # malformed hashtag or focus one is soft, like its fetch.
            if not soft_origin:
                raise
            soft.append('%s:%s' % (origin, error))
            ctx.logger.add_error('refresh:%s:%s' % (origin, error))
            return
        added, changed = _batch_count(batch, known)
        new += added
        updated += changed
        evictions.extend(evicted)

    merge(scope, 'scope')
    merge(hashtags, 'hashtag', soft_origin=True)
    merge(focus, 'focus', soft_origin=True)
    deltas['new'] = new
    deltas['updated'] = updated
    mark = advance_mark(newest_scope_id, scope)
    statuses = working.ordered_statuses()
    origins = _pool_origins(working)
    metadata = recomposition_metadata(
        statuses, origins, retained=len(retained), deltas=deltas,
        previous_scope_id=newest_scope_id, newest_scope_id=mark,
        protected_ids=protected, cursor=cursor, has_more=has_more,
        evictions=evictions, soft_errors=soft,
        cluster_limit=kitchenmod.CLUSTER_LIMIT,
        candidate_cap=candidates.cap, pool_cap=working.cap,
        disk_cap=postcache.MAX_POSTS)
    result = _rank_union(
        engine, recipe, statuses, origins=origins, metadata=metadata,
        count=count, hide=hide, cook_id=cook_id, page_index=page_index,
        variant=variant, on_stage=on_stage, cancel=cancel)
    return RefreshResult(
        result=result, candidates=working, newest_scope_id=mark,
        deltas=deltas, candidate_count=len(working), evictions=evictions,
        soft_errors=soft, protected=protected, cursor=cursor,
        has_more=bool(has_more), pool_cap=working.cap,
        overflow=metadata['overflow'],
        persistable=metadata['persistable'])


def recorded_metadata(statuses, origins, record: dict[str, Any]) -> dict:
    """The metadata a replay writes for a recorded recomposition.

    The stable fields are recomputed from the recorded combined input
    (*statuses* in its order, *origins*); the historical ones (what this
    refresh's fetches returned) are carried over, because a replay does
    not rerun the deltas. A record missing a field gets a safe default,
    never a traceback; validation refuses a record that matters."""
    return recomposition_metadata(
        statuses, origins,
        retained=record.get('retained') or 0,
        deltas=record.get('delta') or {},
        previous_scope_id=record.get('previous_scope_id'),
        newest_scope_id=record.get('newest_scope_id'),
        protected_ids=record.get('protected_ids') or (),
        cursor=record.get('cursor'),
        has_more=record.get('has_more', False),
        evictions=record.get('evicted_ids') or (),
        soft_errors=record.get('soft_errors') or (),
        cluster_limit=record.get('cluster_limit'),
        candidate_cap=record.get('candidate_cap'),
        pool_cap=record.get('pool_cap'),
        disk_cap=record.get('disk_cap'))


def recompose_recorded(engine, recipe, statuses, *, origins, metadata,
                       count: int = 80,
                       hide: Callable[[dict[str, Any]], bool] | None = None,
                       cook_id: str | None = None, page_index: int = 0,
                       variant: dict[str, Any] | None = None,
                       on_stage: Callable[
                           [str, list[dict[str, Any]]], None] | None = None,
                       cancel: threading.Event | None = None
                       ) -> stages.FeedResult:
    """Rank a recorded combined input through the shared stages.

    This is the replay entry point: it fetches nothing and never touches
    the candidate pool, so it cannot invent a first page or rerun a delta.
    *origins* and *metadata* come from the record (see
    :func:`recorded_metadata`), which is why the protected set, the older
    cursor and the D4 bound survive the replay unchanged."""
    cancel = cancel if cancel is not None else threading.Event()
    return _rank_union(
        engine, copy.deepcopy(recipe), statuses, origins=origins,
        metadata=metadata, count=count, hide=hide, cook_id=cook_id,
        page_index=page_index, variant=variant, on_stage=on_stage,
        cancel=cancel)
