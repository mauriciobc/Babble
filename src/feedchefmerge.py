# SPDX-License-Identifier: GPL-3.0-or-later
"""The merge of a held peek into the top of a recipe's list.

``merge_held`` is what ``PeekController.insert_peeked`` does and what a
refresh does with its result: the merge is worked out and checked first, on
a trial cache of the scores it will order by, and only a sound one is
applied (the counts on screen, the cache, the Popular badges, the rows).
It reaches the page only through ``model``, ``source``, ``cache`` and
``say_heat_fallback``; the decisions (the order, the promises) are in
``feedchef.smartmerge``, which has no widget.
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Callable

from .feedchef import smartmerge
from .feedchef.rescoring import RescoreResult

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PeekRequest:
    """What asks for a peek, and what it wants of it. The timer asks for
    nothing special (a plain request, whose result ``PeekController``
    shows as a pill); a refresh the reader asked for brings its own:

    * *head*: the raw posts on screen that a merge may reorder, rescored
      with the new ones in one pass (None: no rescoring);
    * *fetch_counts*: ask the server for the fresh counts of *head*;
    * *owner*: ``owner(kind, value)`` is told what came of it ('held' with
      the ``PeekResult``, 'error', 'dropped'); None: the timer's listener;
    * *urgent*: it supersedes a peek in flight and does not wait for the
      time window (it waits for a cook or an older page);
    * *survives_window*: a time window emission re-bases it (it is merged
      against the list as it is then) instead of making it stale."""

    head: list | None = None
    fetch_counts: bool = False
    owner: Callable | None = None
    urgent: bool = False
    survives_window: bool = False


@dataclass
class PeekResult:
    """What a peek found, held until the reader asks for it or it goes
    stale. *rescored* is the engine's rescoring pass over the head and
    these posts (None when it could not rescore: no head, or trends it
    needed were down); *fresh_counts* the counts of the posts on screen by
    id; *overlap* how many posts of page one were already on screen and
    *gap* whether it leaves a hole before the list; *fallback* the heat step
    the page fell back to; *request* what asked for it."""

    items: list
    scores: dict
    relevance: dict
    counts: dict
    servers: dict
    fire_ids: set
    logger: Any
    rev: int
    order: list = field(default_factory=list)
    rescored: RescoreResult | None = None
    fresh_counts: dict = field(default_factory=dict)
    overlap: int = 0
    gap: bool = False
    fallback: Any = None
    request: PeekRequest = field(default_factory=PeekRequest)


def id_of(item):
    return str((getattr(item, 'raw', None) or {}).get('id'))


def merge_held(page, *, allow_rerank=False):
    """Put the held peek's posts on top and order the first
    ``RERANK_WINDOW_SIZE`` posts again by the scores of one rescoring
    pass (the posts on screen and the new ones together, on counts
    fetched afresh when the server gave them), announcing only the
    spans that changed. The merge is worked out and checked first, on
    a trial cache: one that breaks a promise of the list, or whose
    window has a post with no score, is refused and nothing on screen
    changes (not the counts, the cache or the badges either). 'merged',
    'refused' (it would break a promise), 'nothing' (no post to put in)
    or 'retry' when a post on screen was not part of the
    rescoring (the list changed under the peek): ask again. With
    *allow_rerank* a peek with nothing new still reorders the head by its
    rescoring (a refresh whose posts were all seen)."""
    source = page.source
    held = source.take_peek()
    if held is None:
        return 'nothing'
    model, cache = page.model, source.scores
    recipe = source.session_recipe
    fresh = model.unseen(held.items)
    rows = list(model)
    current = [item.raw for item in rows]
    head = rows[:smartmerge.RERANK_WINDOW_SIZE]
    rescored = held.rescored
    trial = _trial_cache(held, head, fresh, cache)
    if trial is None:
        _log.warning('feedchef: merge refused (a post on screen '
                     'was not rescored)')
        source.refuse_peek()
        return 'retry'
    proposed = smartmerge.merge_head(recipe, current, fresh, trial)
    before = [str(s.get('id')) for s in current]
    after = [str(s.get('id')) for s in proposed]
    inserted = [str(s.get('id')) for s in fresh]
    statuses = {str(s.get('id')): s for s in [*current, *fresh]}
    broken = smartmerge.merge_violations(
        recipe, before=before, inserted=inserted, after=after,
        peek_order=held.order, statuses=statuses, cache=trial)
    rerank_only = not fresh and allow_rerank and rescored is not None
    if broken or not model.plain(fresh):
        _log.warning('feedchef: merge refused (%s)',
                     ', '.join(broken) or 'grouped')
        source.refuse_peek()
        return 'refused'
    if not (fresh or rerank_only):
        _log.info('feedchef: merge: nothing new')
        source.refuse_peek()
        return 'nothing'
    # Sound: now the page takes what the rescoring said.
    for sid, score, relevance in trial.entries():
        cache.put(sid, score, relevance)
    if rescored is not None:
        _apply_rescored(page, held, head, rescored.fire_ids)
    rank = {sid: i for i, sid in enumerate(after)}
    model.merge_head(
        fresh, lambda items: sorted(
            items, key=lambda item: rank.get(id_of(item), len(rank))),
        smartmerge.RERANK_WINDOW_SIZE)
    if rerank_only:
        # Nothing was put in, so the peek's page was never shown: no
        # merge record (a record of an empty merge is a violation).
        _log.info('feedchef: refresh reranked the top %d posts; no new '
                  'post', len(head))
        source.commit_merge(held, None, [item.raw for item in model])
    else:
        source.commit_merge(held, smartmerge.merge_record(
            recipe, inserted=inserted, after=after, statuses=statuses,
            cache=trial), [item.raw for item in model])
    page.cache.refreshed()
    # The merged list is what the reader has now: remember it.
    page.cache.schedule()
    page.say_heat_fallback()
    return 'merged'


def _trial_cache(held, head, fresh, cache):
    """The scores the merge will be ordered and checked by, on a cache
    of their own (the page's is touched only once the merge is sound):
    the rescored value of each post on screen and each new post, or the
    cache's and the peek's own when there was no rescoring. None when a
    post on screen has no score at all."""
    wanted = [str(item.raw.get('id')) for item in head]
    wanted += [str(status.get('id') or '') for status in fresh]
    trial = smartmerge.ScoreCache(size=len(wanted) + 1)
    if held.rescored is None:
        for sid in wanted[:len(head)]:
            score = cache.get(sid)
            if score is not None:
                trial.put(sid, score, cache.relevance(sid))
        for sid in wanted[len(head):]:
            if sid in held.scores:
                trial.put(sid, held.scores[sid],
                          held.relevance.get(sid))
        return trial
    scores, relevance = held.rescored.scores, held.rescored.relevance
    for sid in wanted:
        if sid in scores:
            trial.put(sid, scores[sid], (relevance or {}).get(sid))
    for sid in wanted[:len(head)]:
        if sid not in scores:
            # A post that came in after the rescoring (a time window's
            # emission): the score its own cook gave it, or nothing.
            score = cache.get(sid)
            if score is None:
                return None
            trial.put(sid, score, cache.relevance(sid))
    return trial


def _apply_rescored(page, held, head, fire):
    """What one rescoring pass says besides the scores, taken into the
    page once the merge is sound: the counts on screen (in place, no
    row rebuilt) and the Popular badges of the head."""
    source = page.source
    for item in head:
        counts = held.fresh_counts.get(item.status_id)
        update = getattr(item, 'update_counts', None)
        if counts and update is not None:
            update(counts)
    head_ids = {str(item.raw.get('id')) for item in head}
    before = source.fire_ids & head_ids
    source.fire_ids = (source.fire_ids - head_ids) | set(fire)
    for item in head:
        sid = str(item.raw.get('id'))
        if (sid in before) != (sid in source.fire_ids):
            item.emit('changed')
