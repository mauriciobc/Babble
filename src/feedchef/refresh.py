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

from . import candidates as candmod
from . import kitchen as kitchenmod
from . import pantry as pantrymod
from . import pulse as pulsemod
from . import stages
from .audit import origin_labels
from .stages import CookMode, ScopeFetchError

log = logging.getLogger('babble.feedchef')

# WP2: a refresh asks the newer pages of at most the recipe's three
# included hashtags (the same bound the first page uses).
DELTA_HASHTAGS = 3

# A scope delta pages on from its newest fetched id until a short or empty
# page, the pantry deadline, or this many pages: the last two record a
# truncation so the next pull continues from where this one stopped
# (finding F5). 20 pages of the cook's page size cover a long gap; the
# deadline is the real bound. An included hashtag pages with the same cap
# and the same pager (finding N6).
SCOPE_PAGE_CAP = 20

# The post cache's bound, which this package may not read (finding N7: the
# engine package imports no ``postcache``): the source/persistence layer
# passes it in (``SourceRefresh.recompose``). A caller that has none gets
# the candidate cap, which `feedchef candidates` holds equal to
# ``postcache.MAX_POSTS`` for exactly this reason.
DISK_CAP_FALLBACK = candmod.DEFAULT_CAP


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
    # The exact ids counted as new while merging the deltas (N2). The
    # source recomputes ``new_shown`` from them after its journal replay,
    # so a new post a live delete removed is not announced; empty for a
    # result that did not carry the set (an older or fake one).
    new_ids: frozenset[str] = frozenset()
    # The per-included-hashtag resume mark this pull reached (N11): every
    # included tag, even when its point is None (the beginning, N15), and
    # the newest id it answered, monotonic. The source commits a copy only
    # when it accepts the pull; an empty map for an older fake.
    hashtag_marks: dict[str, str | None] = field(default_factory=dict)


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
                 ) -> tuple[int, int, set[str]]:
    """(new, updated, new_ids) in *batch* against *known*, updating it.

    *new_ids* is the exact set of ids counted as new, so the completion
    count can be the new posts the ranking actually shows (N2) instead of
    everything the fetches returned."""
    new = updated = 0
    new_ids: set[str] = set()
    for status in batch:
        status_id = str(status.get('id') or '')
        if status_id in known:
            updated += 1
        else:
            new += 1
            if status_id:
                new_ids.add(status_id)
            known.add(status_id)
    return new, updated, new_ids


def _bounded_pages(fetch, min_id: str | None, count: int,
                   cancel: threading.Event, deadline: float,
                   progress: dict[str, Any], *, cap: int | None = None,
                   soft: bool = False) -> list[dict[str, Any]]:
    """One cursor's newer posts, page by page, until it is current.

    Mastodon's ``min_id`` answers the page immediately above the cursor,
    oldest first, so a 100-post gap is three pages, not one. The loop
    advances the mark through every page fetched and stops on a short or
    empty page (the gap is closed), the pantry *deadline*, or *cap*; the
    last two set ``progress['truncated']`` and the caller keeps the newest
    fetched mark, so the next pull continues with no skip. Ids are
    deduplicated while counted (finding F5).

    *soft* keeps the pages fetched before a later failure and records it
    in ``progress['error']``: an included hashtag's later page is as soft
    as its fetch (N6). A first-page failure still raises, so a source that
    never answered is reported as failed rather than as empty.
    """
    cap = SCOPE_PAGE_CAP if cap is None else cap
    pages: list[dict[str, Any]] = []
    seen: set[str] = set()
    mark = min_id
    progress['pages'] = 0
    progress['truncated'] = 0
    progress['error'] = ''
    # The newest id fetched, i.e. where a resumed pull continues from: it
    # starts at the mark asked and only moves forward with a page (N11).
    progress['newest'] = min_id
    while True:
        if cancel.is_set():
            raise InterruptedError('cancelled')
        if progress['pages'] >= cap:
            progress['truncated'] = 1
            break
        if time.monotonic() >= deadline:
            progress['truncated'] = 1
            break
        try:
            page = list(fetch(mark) or [])
        except InterruptedError:
            if cancel.is_set():
                raise
            # The pantry's deadline ended the in-flight request: what was
            # fetched before it is the delta, and the mark stays there.
            progress['truncated'] = 1
            break
        except Exception as error:
            if not soft or not pages:
                raise
            progress['error'] = str(error)
            break
        progress['pages'] += 1
        for status in page:
            status_id = str(status.get('id') or '') \
                if isinstance(status, dict) else ''
            if status_id and status_id in seen:
                continue
            if status_id:
                seen.add(status_id)
            pages.append(status)
        newest = candmod.newest_scope_id(page)
        if not page or newest is None:
            break
        if mark is not None \
                and candmod.id_key(newest) <= candmod.id_key(mark):
            # A server that answered the same page again cannot make
            # progress; asking once more would loop forever.
            break
        mark = newest
        progress['newest'] = newest
        if len(page) < count:
            break
    return pages


def _scope_pages(engine, min_id: str | None, count: int,
                 cancel: threading.Event, deadline: float,
                 progress: dict[str, Any]) -> list[dict[str, Any]]:
    """The scope's newer posts, page by page, until it is current."""
    return _bounded_pages(
        lambda mark: engine.newer_scope(mark, count), min_id, count,
        cancel, deadline, progress, cap=SCOPE_PAGE_CAP)


def _hashtag_pages(engine, tag: str, min_id: str | None, count: int,
                   cancel: threading.Event, deadline: float,
                   progress: dict[str, Any]) -> list[dict[str, Any]]:
    """One included hashtag's newer posts, through the same bounded pager.

    A hashtag delta is soft: a failure after a page keeps the pages already
    fetched (finding N6), where the scope's failure is hard."""
    return _bounded_pages(
        lambda mark: engine.newer_hashtag(tag, mark, count), min_id, count,
        cancel, deadline, progress, cap=SCOPE_PAGE_CAP, soft=True)


def gather_deltas(engine, recipe, *, min_id: str | None, count: int,
                  cancel: threading.Event, logger,
                  hashtag_marks: dict[str, str | None] | None = None
                  ) -> tuple[list[dict[str, Any]], list[dict[str, Any]],
                             list[dict[str, Any]], list[str], dict[str, int],
                             dict[str, str | None]]:
    """The newer scope, hashtag and More Like This posts of one refresh.

    Returns ``(scope, hashtags, focus, soft_errors, progress, marks)``,
    where *progress* says how many scope and hashtag pages were fetched and
    whether a page cap or the deadline truncated the delta, and *marks* is
    the per-included-hashtag resume mark (N11). A tag starts from its own
    mark in *hashtag_marks*, falling back to the scope *min_id*; every
    included tag is in the result, even when its point is ``None`` (the
    beginning), so a first-page failure or timeout keeps it (N15). The
    pager moves a mark only forward, and a soft failure, deadline or page
    cap keeps the newest page it did fetch. A scope failure (including its deadline)
    raises ``ScopeFetchError``; a hashtag failure or deadline, before or
    after a page, is recorded in *soft_errors* and skipped. More Like This
    runs on this worker while the fetches run, inside the same budget, and
    its search failures are soft. Cancellation, by the event or by a
    stagger, raises.
    """
    tags = list(recipe.pantry.hashtags_include[:DELTA_HASHTAGS])
    soft: list[str] = []
    focus: list[dict[str, Any]] = []
    given = {str(tag): mark for tag, mark in (hashtag_marks or {}).items()}
    # An explicit starting point per tag, including "the beginning": a key
    # with None is not the same as no key (N15).
    marks: dict[str, str | None] = {
        tag: given.get(tag, min_id) for tag in tags}
    progress = {'pages': 0, 'truncated': 0, 'hashtag_pages': 0,
                'hashtag_truncated': 0}
    tag_progress = [{'pages': 0, 'truncated': 0, 'error': ''}
                    for _tag in tags]
    timeout = (engine.pantry_timeout_base
               + engine.pantry_timeout_per_tag * len(tags))
    # The budget covers the whole refresh pantry, including the searches
    # and every scope and hashtag page: starting it after More Like This
    # would let a slow search or a long gap exceed the declared deadline
    # before the wait below even begins.
    deadline = time.monotonic() + timeout

    def bound(fetch):
        def run(*args):
            # The cook's cancel or the pantry deadline, whichever comes
            # first: a hung page must not outlive the budget.
            engine.bind_cancel(pantrymod.CancelAfter(cancel, deadline))
            return fetch(*args)
        return run

    pool = ThreadPoolExecutor(
        max_workers=1 + len(tags), thread_name_prefix='feedchef-refresh')
    scope_future = pool.submit(
        bound(_scope_pages), engine, min_id, count, cancel, deadline,
        progress)
    tag_futures = [
        (tag, tag_state, pool.submit(
            bound(_hashtag_pages), engine, tag, marks[tag], count, cancel,
            deadline, tag_state))
        for tag, tag_state in zip(tags, tag_progress, strict=True)]
    pool.shutdown(wait=False)
    futures = [scope_future] + [future for _tag, _state, future
                                in tag_futures]

    # The pantry's remaining budget reaches the real bridge (which ends and
    # cancels its request at the deadline), while a fake that takes only a
    # query still works (N16).
    search = engine.search_statuses
    search_takes_timeout = search is not None and pantrymod.takes_timeout(
        search)

    def watched(query, timeout=None):
        try:
            if timeout is not None and search_takes_timeout:
                return search(query, timeout=timeout)
            return search(query)
        except Exception as error:
            soft.append('focus:%s' % error)
            logger.add_error('refresh:focus:%s' % error)
            raise

    try:
        if _focus_wanted(recipe) and engine.search_statuses is not None:
            expired: list[bool] = []
            focus = pantrymod.fetch_more_like_this(
                recipe,
                pantrymod.budgeted(watched, deadline, cancel,
                                   bind=pantrymod.cancel_binder(engine)),
                pause=engine.stagger(cancel),
                scope=engine.account_key, deadline=deadline,
                expired=expired)
            if expired:
                soft.append('focus:timed out')
                logger.add_error('refresh:focus: timed out')
        pending = set(futures)
        while pending and not cancel.is_set():
            left = deadline - time.monotonic()
            _done, pending = wait(pending, timeout=max(0.0, min(0.1, left)))
            if left <= 0:
                break
        if cancel.is_set():
            raise InterruptedError('cancelled')
        if pending:
            # The deadline cancelled the in-flight requests in their own
            # threads; give them one short slice to unwind and report what
            # they fetched, rather than declaring the page lost.
            _done, pending = wait(pending, timeout=0.3)
        if scope_future in pending:
            logger.add_error('refresh:scope: timed out')
            logger.persist()
            raise ScopeFetchError('the newer posts did not load in time')
        try:
            scope = list(scope_future.result() or [])
        except InterruptedError:
            raise
        except Exception as error:
            logger.add_error('refresh:scope:%s' % error)
            logger.persist()
            raise ScopeFetchError(
                'the newer posts did not load: %s' % error) from error
        hashtags: list[dict[str, Any]] = []
        for tag, tag_state, future in tag_futures:
            if future in pending:
                error = 'timed out'
                soft.append('hashtag:%s:%s' % (tag, error))
                logger.add_error('refresh:hashtag:%s:%s' % (tag, error))
            else:
                try:
                    hashtags.extend(future.result() or [])
                    if tag_state['error']:
                        # The page after the ones already fetched failed:
                        # keep them and say what stopped the tag (N6).
                        soft.append('hashtag:%s:%s'
                                    % (tag, tag_state['error']))
                        logger.add_error('refresh:hashtag:%s:%s'
                                         % (tag, tag_state['error']))
                except Exception as found:
                    error = str(found)
                    soft.append('hashtag:%s:%s' % (tag, error))
                    logger.add_error('refresh:hashtag:%s:%s' % (tag, error))
                    continue
            # The newest page this tag answered is where its next pull
            # resumes; it never moves backward, and a tag that answered
            # nothing keeps the mark it had (N11).
            newest = tag_state.get('newest')
            if newest is not None and (marks[tag] is None
                                       or candmod.id_key(newest)
                                       > candmod.id_key(marks[tag])):
                marks[tag] = str(newest)
        progress['hashtag_pages'] = sum(
            state['pages'] for state in tag_progress)
        progress['hashtag_truncated'] = sum(
            1 for state in tag_progress if state['truncated'])
        return (scope, hashtags, focus, soft, progress,
                {tag: marks[tag] for tag in tags})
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
                           disk_cap=None, committed_count=None,
                           committed_overflow=None,
                           committed_persistable=None) -> dict[str, Any]:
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
    disk_cap = (DISK_CAP_FALLBACK if disk_cap is None else int(disk_cap))
    # The ranked input and the committed pool are two different facts. The
    # input fields (``candidate_count``, ``overflow``, ``persistable``)
    # describe what the kitchen ranked; the committed ones describe the
    # pool the source keeps after trimming and what the cache may write.
    # A replay carries both from the record.
    committed = count if committed_count is None else int(committed_count)
    committed_over = (committed > candidate_cap
                      if committed_overflow is None
                      else bool(committed_overflow))
    committed_storable = (committed <= disk_cap
                          if committed_persistable is None
                          else bool(committed_persistable))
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
        'committed_candidate_count': committed,
        'committed_overflow': committed_over,
        'committed_persistable': committed_storable,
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
                cancel, before_finish=None, delta=None) -> stages.FeedResult:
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
        origins=origins, before_finish=before_finish, delta=delta)


def recompose(engine, recipe, candidates: candmod.CandidatePool, *,
              visible_ids: Any = (), newest_scope_id: str | None = None,
              cursor: str | None = None, has_more: bool = False,
              count: int = 80,
              hide: Callable[[dict[str, Any]], bool] | None = None,
              cook_id: str | None = None, page_index: int = 0,
              variant: dict[str, Any] | None = None,
              on_stage: Callable[[str, list[dict[str, Any]]], None]
              | None = None,
              cancel: threading.Event | None = None,
              disk_cap: int | None = None,
              hashtag_marks: dict[str, str | None] | None = None
              ) -> RefreshResult:
    """One recomposition, on the caller's thread (the engine worker).

    *candidates* is the pool the source holds; it is copied, never
    mutated, and the merged copy comes back in the result. *visible_ids*
    are the posts on screen when the refresh began: they are protected
    through the ranking cuts (D6), and are the visible half of the pool cap
    (D3). *newest_scope_id* is the mark the scope delta starts from and the
    one an empty delta keeps; *cursor* and *has_more* are the older paging
    state, returned unchanged. *disk_cap* is the post cache's bound,
    injected by the source/persistence layer (N7). *hashtag_marks* maps an
    included hashtag to where its last pull stopped (N11); each tag starts
    there instead of the scope mark, and the result carries the marks to
    commit. It is a copy: this call never changes the caller's map.

    *cancel* is observed before anything starts (finding N3: a refresh
    already cancelled issues no fetch, no search and no stage), between the
    fetches and before the kitchen; a cancelled refresh raises
    ``InterruptedError`` and returns no result.
    """
    cancel = cancel if cancel is not None else threading.Event()
    if cancel.is_set():
        # Before ``stages.begin``, the thread pool and More Like This: a
        # preset cancel must cost nothing at all (N3).
        raise InterruptedError('cancelled')
    disk_cap = (DISK_CAP_FALLBACK if disk_cap is None else int(disk_cap))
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
    scope, hashtags, focus, soft, progress, marks = gather_deltas(
        engine, recipe, min_id=newest_scope_id, count=count,
        cancel=cancel, logger=ctx.logger, hashtag_marks=hashtag_marks)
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
              'focus': len(focus), 'retained': len(retained),
              'scope_pages': int(progress.get('pages') or 0),
              'scope_truncated': int(progress.get('truncated') or 0),
              'hashtag_pages': int(progress.get('hashtag_pages') or 0),
              'hashtag_truncated': int(
                  progress.get('hashtag_truncated') or 0)}
    new = updated = 0
    new_ids: set[str] = set()
    scope_new: set[str] = set()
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
        added, changed, fresh = _batch_count(batch, known)
        new += added
        updated += changed
        new_ids.update(fresh)
        if origin == 'scope':
            scope_new.update(fresh)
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
        candidate_cap=min(candidates.cap, candmod.DEFAULT_CAP),
        pool_cap=working.cap, disk_cap=disk_cap)
    # The fixed committed cap (F1) lands before the audit record is built:
    # the union above was a temporary ranking input; hidden candidates the
    # page will not show are cut oldest-first, and the visible rows and the
    # ranked output are never cut. A pool whose protected rows alone are
    # past the cap keeps them in memory (visible overflow) and is not
    # persisted. The record therefore carries both the ranked-input facts
    # (``candidate_count``/``overflow``/``persistable``) and the committed
    # ones (``committed_*``), and can never say "not persistable" while the
    # snapshot is written.
    committed_cap = min(candidates.cap, candmod.DEFAULT_CAP)
    committed: dict[str, Any] = {}

    def before_finish(_ctx, ordered, _score_map):
        returned = frozenset(str(status.get('id') or '')
                             for status in ordered
                             if str(status.get('id') or ''))
        # The completion count is the new posts this ranking shows, never
        # the fetched candidates a filter removed (N2). Before ``finish``,
        # so the record's delta carries it; ``new`` stays as the fetched
        # count audit and benchmark history reads.
        new_shown = len(new_ids & returned)
        deltas['new_shown'] = new_shown
        if isinstance(metadata.get('delta'), dict):
            metadata['delta']['new_shown'] = new_shown
        evicted = working.trim(committed_cap, protected | returned)
        working.cap = committed_cap
        evictions.extend(evicted)
        metadata['evicted'] = len(evictions)
        metadata['evicted_ids'] = list(evictions)
        committed_count = len(working)
        committed['count'] = committed_count
        committed['overflow'] = committed_count > committed_cap
        committed['persistable'] = committed_count <= disk_cap
        metadata['committed_candidate_count'] = committed_count
        metadata['committed_overflow'] = committed['overflow']
        metadata['committed_persistable'] = committed['persistable']

    result = _rank_union(
        engine, recipe, statuses, origins=origins, metadata=metadata,
        count=count, hide=hide, cook_id=cook_id, page_index=page_index,
        variant=variant, on_stage=on_stage, cancel=cancel,
        before_finish=before_finish, delta=pulsemod.Delta(
            frozenset(new_ids), frozenset(scope_new),
            bool(deltas['scope_truncated'])))
    committed_count = committed.get('count', len(working))
    overflow = committed.get('overflow', committed_count > committed_cap)
    persistable = committed.get('persistable', committed_count <= disk_cap)
    deltas.setdefault('new_shown', len(
        new_ids & {str(status.get('id') or '') for status in result.items}))
    return RefreshResult(
        result=result, candidates=working, newest_scope_id=mark,
        deltas=deltas, candidate_count=committed_count,
        evictions=evictions, soft_errors=soft, protected=protected,
        cursor=cursor, has_more=bool(has_more), pool_cap=committed_cap,
        overflow=overflow, persistable=persistable,
        new_ids=frozenset(new_ids), hashtag_marks=dict(marks))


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
        disk_cap=record.get('disk_cap'),
        committed_count=record.get('committed_candidate_count'),
        committed_overflow=record.get('committed_overflow'),
        committed_persistable=record.get('committed_persistable'))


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
