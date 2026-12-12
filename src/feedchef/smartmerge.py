# SPDX-License-Identifier: GPL-3.0-or-later
"""Smart New Posts, the part with no widget (Java section 12).

A recipe's page peeks at page one again every few minutes. The peek is a
cook like any other, so every promise already holds for its posts; what is
decided here is whether it is worth interrupting the reader, how the posts
are merged into the top of the list, and whether that merge kept the
promises of the list as a whole. Nothing in this module imports GTK, so the
page, the guard and ``bench/feedchefaudit`` ask the same functions.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Callable

from . import heat as heatmod
from . import kitchen as kitchenmod
from . import relevance as relevancemod
from .recipe import FeedRecipe, Modifier, is_number, is_whole

# Java AlgorithmicTimelineFragment.SCORE_CACHE_SIZE / RERANK_WINDOW_SIZE.
SCORE_CACHE_SIZE = 100
RERANK_WINDOW_SIZE = 50
# Persisted score rows. A snapshot without this marker is the old scale
# (a decayed score, cooked at another clock) and is not loaded. Reverting
# this change ignores the five-field rows, because the previous reader
# keeps only rows of three.
SCORE_MODEL = 2
# Age-free quality must beat this percentile of the posts on screen.
INTERRUPT_PERCENTILE = 90
# Seconds between two peeks of an open recipe page.
PEEK_INTERVAL_S = 300
# A peek's page_index, so its record never shares a (cook, page, hop) with
# a page of the cook: the evaluator reads two logs of one key as one page.
PEEK_PAGE_BASE = 1000

# The promises of the merged top of the list. A merge that breaks one is
# refused (nothing is inserted) and the peek is dropped.
# merge_unscored: a post of the window has no cached score, so its place
# cannot be judged; merge_shape (record only): the order, the window, the
# keys or the size of a recorded merge cannot be what the recipe made;
# merge_empty (record only): a shown peek that inserted nothing.
# The others: merge_duplicate, merge_foreign, merge_members, merge_window,
# merge_tail and merge_order.


class ScoreCache:
    """Age-free quality of each shown post, by id: an LRU of
    ``SCORE_CACHE_SIZE`` entries. Beside it: the content's created time
    (epoch seconds, or none), the relevance to a focus, and the fade the
    recipe used (minutes, or none). The faded score is never stored. Every
    comparison asks :meth:`scores` for one shared clock.

    *keep* says which ids must never be evicted (the posts still in the
    list): the LRU applies only to ids no longer shown, and the cache may
    grow past its size while the list holds more than that.

    A row is ``(id, quality, created, relevance, decay)``. A legacy row of
    three fields ``(id, quality, relevance)`` is still read: no date and
    no fade, so the stored number is the whole score. Any other length is
    an unknown shape and is left out."""

    def __init__(self, size: int = SCORE_CACHE_SIZE,
                 keep: Callable[[str], bool] | None = None):
        self.size = size
        self.keep = keep
        # sid → (quality, created or None, relevance or None, decay or None)
        self._rows: OrderedDict[str, tuple] = OrderedDict()

    def put(self, sid: str, quality: float,
            created: float | None = None,
            relevance: float | None = None,
            decay: float | None = None) -> None:
        self._rows[sid] = (quality, created, relevance, decay)
        self._rows.move_to_end(sid)
        if len(self._rows) <= self.size:
            return
        for old in list(self._rows):
            if len(self._rows) <= self.size:
                break
            if self.keep is not None and self.keep(old):
                continue
            del self._rows[old]

    def get(self, sid: str, default: float | None = None) -> float | None:
        """The age-free quality of *sid*, which makes it the most
        recently used. This is not the faded score."""
        row = self._rows.get(sid)
        if row is None:
            return default
        self._rows.move_to_end(sid)
        return row[0]

    def scores(self, now=None) -> dict[str, float]:
        """``{id: quality × F}`` at one *now* for every cached post.
        Does not touch the LRU. A post with no date, or a recipe that
        does not fade, keeps its quality (F = 1)."""
        moment = _moment(now)
        return {sid: quality * _fade(created, decay, moment)
                for sid, (quality, created, _relevance, decay)
                in self._rows.items()}

    def entries(self):
        """``[(id, quality, created, relevance, decay)]`` in LRU order,
        for a cache snapshot."""
        return [(sid, quality, created, relevance, decay)
                for sid, (quality, created, relevance, decay)
                in self._rows.items()]

    def restore(self, entries):
        """Take back the entries written by :meth:`entries`.

        Five-field rows are the current model. Three-field rows are the
        legacy shape and come back with no date and no fade. Anything
        else is dropped. Checked whole before anything changes: a damaged
        row leaves the cache as it was, and raises."""
        rows = [_stored_row(row) for row in entries or ()
                if isinstance(row, (list, tuple)) and len(row) in (3, 5)]
        self.clear()
        for sid, quality, created, relevance, decay in rows:
            self.put(sid, quality, created, relevance, decay)

    def relevance(self, sid: str) -> float | None:
        row = self._rows.get(sid)
        return None if row is None else row[2]

    def created(self, sid: str) -> float | None:
        row = self._rows.get(sid)
        return None if row is None else row[1]

    def decay(self, sid: str) -> float | None:
        row = self._rows.get(sid)
        return None if row is None else row[3]

    def clear(self) -> None:
        self._rows.clear()

    def ids(self) -> list[str]:
        return list(self._rows)

    def __contains__(self, sid: object) -> bool:
        return sid in self._rows

    def __len__(self) -> int:
        return len(self._rows)


def _finite(value) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError('a score must be a finite number')
    return number


def _relevance(value) -> float | None:
    """None, or a finite number (a bool, text or NaN is a damaged row)."""
    return _optional_number(value, 'a relevance must be a number or None')


def _optional_number(value, label: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(label)
    return _finite(value)


def _stored_row(row):
    """One snapshot row as ``(id, quality, created, relevance, decay)``."""
    sid = str(row[0])
    quality = _finite(row[1])
    if len(row) == 3:
        return sid, quality, None, _relevance(row[2]), None
    return (sid, quality,
            _optional_number(row[2], 'a created time must be a number or None'),
            _relevance(row[3]),
            _optional_number(row[4], 'a fade must be a number or None'))


def _moment(now) -> datetime:
    """One clock reading. *now* may be a datetime, an epoch, or None
    (then the clock is read once, here)."""
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        if now.tzinfo is None:
            return now.replace(tzinfo=timezone.utc)
        return now
    return datetime.fromtimestamp(float(now), timezone.utc)


def _fade(created, decay, now: datetime) -> float:
    """Freshness at *now*. No date, or no fade on the recipe: 1."""
    if created is None or decay is None:
        return 1.0
    status = {'created_at': datetime.fromtimestamp(
        float(created), timezone.utc)}
    factor = kitchenmod.freshness_factor(
        status, Modifier(type='freshness', decay_minutes=decay), now)
    if factor is None:
        return 1.0
    return factor


def fresh_decay(recipe) -> float | None:
    """Minutes of the recipe's first fade-out, or None when freshness is
    off (a cached quality is then the whole score)."""
    kitchen = getattr(recipe, 'kitchen', None)
    for mod in getattr(kitchen, 'modifiers', ()) or ():
        if getattr(mod, 'type', None) != 'freshness':
            continue
        try:
            number = float(mod.decay_minutes or 360)
        except (TypeError, ValueError, OverflowError):
            return None
        if math.isfinite(number) and number > 0:
            return number
        return None
    return None


def threshold(visible_q: list[float]) -> float:
    """The 90th percentile of the age-free quality of the posts on screen,
    by the same linear interpolation the Popular badge uses. With none
    known it is 0.0."""
    if not visible_q:
        return 0.0
    return heatmod.percentile(visible_q, INTERRUPT_PERCENTILE)


def worth_interrupting(visible_q: list[float],
                       new_q: list[float]) -> bool:
    """Whether at least one new post is strictly above the threshold.
    *visible_q* and *new_q* are age-free (no freshness). With no visible
    post that has a quality there is nothing to compare with, and the
    answer is no. When every visible quality is equal, nothing that is
    not strictly greater clears the bar."""
    if not visible_q:
        return False
    limit = threshold(visible_q)
    return any(quality > limit for quality in new_q)


def _sid(status: dict[str, Any]) -> str:
    return str(status.get('id') or '')


def order_kind(recipe: FeedRecipe, statuses: list[dict[str, Any]],
               cache: ScoreCache) -> str:
    """What the window is ordered by: 'relevance' (a recipe with a focus
    whose every post has its relevance cached), 'chronological' or
    'score'."""
    if relevancemod.focus_keywords(recipe.kitchen) and statuses and all(
            cache.relevance(_sid(s)) is not None for s in statuses):
        return 'relevance'
    return _base_order(recipe)


def _base_order(recipe: FeedRecipe) -> str:
    return ('chronological' if recipe.kitchen.base_sort == 'chronological'
            else 'score')


def order_window(recipe: FeedRecipe, statuses: list[dict[str, Any]],
                 cache: ScoreCache, now=None) -> list[dict[str, Any]]:
    """*statuses* in the recipe's order rule. A score order fades every
    cached post at the same *now* (one clock for the whole window). The
    kitchen's own tie rules apply (newer first, then the larger id). A
    post with no cached quality counts as 0.0, as in Java."""
    kind = order_kind(recipe, statuses, cache)
    if kind == 'relevance':
        values = {_sid(s): cache.relevance(_sid(s)) for s in statuses}
        return kitchenmod.order_statuses(statuses, values, 'score')
    if kind == 'chronological':
        return kitchenmod.order_statuses(statuses, {}, 'chronological')
    table = cache.scores(now)
    values = {_sid(s): table.get(_sid(s), 0.0) for s in statuses}
    return kitchenmod.order_statuses(statuses, values, 'score')


def merge_head(recipe: FeedRecipe, current: list[dict[str, Any]],
               new: list[dict[str, Any]], cache: ScoreCache,
               window: int = RERANK_WINDOW_SIZE,
               now=None) -> list[dict[str, Any]]:
    """The list after the new posts are put on top and only its first
    *window* posts are ordered again; what lies beyond keeps its order.
    *now* is the one clock the window is faded at."""
    moment = _moment(now)
    merged = list(new) + list(current)
    return (order_window(recipe, merged[:window], cache, moment)
            + merged[window:])


def merge_violations(recipe: FeedRecipe, *, before: list[str],
                     inserted: list[str], after: list[str],
                     peek_order: list[str],
                     statuses: dict[str, dict[str, Any]],
                     cache: ScoreCache,
                     window: int = RERANK_WINDOW_SIZE,
                     now=None) -> list[str]:
    """The promises of the merged list that are broken (see
    the merge promises above); empty when the merge is sound. *before* and
    *after* are the ids of the list in order, *inserted* those put on top,
    *peek_order* the ids the recorded peek page selected."""
    found: list[str] = []
    add = found.append

    if len(set(after)) != len(after) or len(set(inserted)) != len(inserted) \
            or set(inserted) & set(before):
        add('merge_duplicate')
    if any(sid not in cache for sid in after[:window]):
        add('merge_unscored')
    if not set(inserted) <= set(peek_order):
        add('merge_foreign')
    if set(after) != set(before) | set(inserted):
        add('merge_members')
    merged = list(inserted) + list(before)
    if set(after[:window]) != set(merged[:window]):
        add('merge_window')
    if after[window:] != merged[window:]:
        add('merge_tail')
    head = after[:window]
    if all(sid in statuses for sid in head):
        expected = [_sid(s) for s in order_window(
            recipe, [statuses[sid] for sid in head], cache, now)]
        if head != expected:
            add('merge_order')
    return list(dict.fromkeys(found))


def merge_record(recipe: FeedRecipe, *, inserted: list[str],
                 after: list[str], statuses: dict[str, dict[str, Any]],
                 cache: ScoreCache,
                 window: int = RERANK_WINDOW_SIZE,
                 now=None) -> dict[str, Any]:
    """What the audit record keeps of a merge: the ids put on top, the
    window after it and the value each of its posts was ordered by (the
    relevance, the score at *now*, or nothing for a chronological order)."""
    moment = _moment(now)
    head = after[:window]
    kind = order_kind(recipe, [statuses[sid] for sid in head if sid in
                               statuses], cache)
    table = cache.scores(moment)
    lookup = {'relevance': cache.relevance,
              'score': lambda sid: table.get(sid, 0.0)}.get(kind)
    keys = [lookup(sid) for sid in head] if lookup else []
    return {'window': window, 'size': len(after),
            'inserted': list(inserted), 'head': head, 'order': kind,
            'keys': keys}


def allowed_orders(recipe: FeedRecipe) -> set[str]:
    """The orders a merge of this recipe's window can have been made by:
    the recipe's base order, and the relevance too with a focus."""
    found = {_base_order(recipe)}
    if relevancemod.focus_keywords(recipe.kitchen):
        found.add('relevance')
    return found


def record_violations(merge: Any, order: list[str],
                      recipe: FeedRecipe | None = None,
                      created: dict[str, Any] | None = None) -> list[str]:
    """The promises a recorded merge (``merge_record``) breaks, judged from
    the record alone: *order* is the ``outputs.order`` of the peek page it
    names, *recipe* the snapshot's (when given, the recorded order must be
    one the recipe can make). The full order rule (ties included) is
    checked live, where the posts are at hand; here a head ordered by a
    number must not rise, and a window is exactly the first
    ``RERANK_WINDOW_SIZE`` posts of a list of the recorded size. *created*
    maps a post id to the datetime the record holds for it (the page's own
    posts only): a chronological head must not rise in it."""
    found: list[str] = []
    add = found.append

    if not isinstance(merge, dict):
        return ['merge_shape']
    head = merge.get('head')
    inserted = merge.get('inserted')
    keys = merge.get('keys')
    window = merge.get('window')
    size = merge.get('size')
    if not (isinstance(head, list) and isinstance(inserted, list)
            and isinstance(keys, list)):
        return ['merge_shape']
    if not inserted:
        add('merge_empty')
    if len(set(head)) != len(head) or len(set(inserted)) != len(inserted):
        add('merge_duplicate')
    if not set(inserted) <= set(order):
        add('merge_foreign')
    if window != RERANK_WINDOW_SIZE or isinstance(window, bool):
        add('merge_shape')
    if not is_whole(size) or size < len(set(inserted)) \
            or len(head) != min(RERANK_WINDOW_SIZE, size):
        add('merge_shape')
    elif size <= RERANK_WINDOW_SIZE and not set(inserted) <= set(head):
        add('merge_members')
    kind = merge.get('order')
    if kind not in ('score', 'relevance', 'chronological') or (
            recipe is not None and kind not in allowed_orders(recipe)):
        add('merge_shape')
    numbers = [k for k in keys if is_number(k) and math.isfinite(k)]
    if kind in ('score', 'relevance'):
        if len(numbers) != len(keys) or len(keys) != len(head):
            add('merge_shape')
        elif any(later > earlier
                 for earlier, later in zip(keys, keys[1:], strict=False)):
            add('merge_order')
    elif keys:
        add('merge_shape')
    if kind == 'chronological' and created:
        # Newest first, judged on the posts whose date the record holds
        # (the page's own; older posts of the list are not in it).
        dates = [created[sid] for sid in head
                 if isinstance(sid, str) and created.get(sid) is not None]
        if any(later > earlier
               for earlier, later in zip(dates, dates[1:], strict=False)):
            add('merge_order')
    return list(dict.fromkeys(found))
