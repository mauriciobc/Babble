# SPDX-License-Identifier: GPL-3.0-or-later
"""What the reader did with the posts each arm of an experiment showed: the
exposures of a cook (new posts only, protected ones left out by wrapper id),
the first-shown credit, and the journal's actions within a window (no
widgets, standard library only; every function is pure). ``optimizer`` turns
these numbers into a verdict."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, NamedTuple

# The numbers below are starting values to tune with real data, not
# measurements.
# A reader action counts when it comes within this many seconds of the cook
# that first showed the post.
ACTION_WINDOW_S = 30 * 60
# A cook shows fewer new posts than this: it spends a trial, adds nothing.
MIN_NEW_POSTS = 5

# -- the reader's actions ----------------------------------------------------

# The journal's actions (decisionlog) that say a reader valued a post.
READER_ACTIONS = ('favourite', 'bookmark', 'reblog')
ARMS = ('A', 'B')
# What a cook is to the experiment (``sample_of``): not a trial (spends
# nothing), a trial that showed too few new posts (spends one, adds no
# exposure), a trial whose new posts are exposures.
NOT_TRIAL, THIN, COUNTED = 'not_trial', 'thin', 'counted'
KINDS = (THIN, COUNTED)
_SHOWN_STATUS = ('ok', 'shown')


class Sample(NamedTuple):
    """What one cook gives the experiment. *exposed* are the content ids of
    its new posts (empty unless COUNTED); *at* is the cook's time in epoch
    seconds, or None when the record has none."""
    kind: str
    arm: str | None = None
    cook_id: str = ''
    at: float | None = None
    exposed: tuple[str, ...] = ()


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value)


def record_time(record: dict[str, Any]) -> float | None:
    """The cook's time of an audit record (its ``clock.now_utc``, the engine
    clock the cook ran on), as epoch seconds, or None."""
    value = (record.get('clock') or {}).get('now_utc')
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _exposures(record: dict[str, Any]) -> tuple[str, ...]:
    """The content ids of the posts a cook showed that were new to the
    reader: shown (a rank, not removed) and whose *wrapper* id is not one
    of the refresh's protected ids (a protected boost has a content id that
    is not its wrapper id). No protected ids: every post is new."""
    protected = {str(value) for value in
                 (record.get('recomposition') or {}).get('protected_ids')
                 or ()}
    found: dict[str, None] = {}
    for entry in record.get('posts') or ():
        if not _shown(entry):
            continue
        wrapper = str(entry.get('id') or '')
        if wrapper in protected:
            continue
        content = str(entry.get('cid') or wrapper)
        if content:
            found[content] = None
    return tuple(found)


def _shown(entry: dict[str, Any]) -> bool:
    """A post the cook showed: it has a rank (the audit gives -1 to what
    was not selected) and was not removed."""
    rank = entry.get('rank')
    return isinstance(rank, int) and not isinstance(rank, bool) \
        and rank >= 0 and entry.get('removal') is None


def _shown_any(record: dict[str, Any]) -> bool:
    return any(_shown(entry) for entry in record.get('posts') or ())


def _sample(record: dict[str, Any]) -> Sample:
    """The sample of one audit record carrying a variant tag (see
    ``sample_of``)."""
    tag = record.get('variant')
    arm = tag.get('id') if isinstance(tag, dict) else None
    if arm not in ARMS or record.get('page_index') != 0 \
            or record.get('hop') \
            or (record.get('outcome') or {}).get('status') \
            not in _SHOWN_STATUS or not _shown_any(record):
        return Sample(NOT_TRIAL)
    cook_id = str(record.get('cook_id') or '')
    at = record_time(record)
    exposed = _exposures(record)
    if len(exposed) < MIN_NEW_POSTS:
        return Sample(THIN, arm, cook_id, at)
    return Sample(COUNTED, arm, cook_id, at, exposed)


def sample_of(records, tag: dict[str, Any] | None) -> Sample:
    """What a refresh cook gives the experiment, from its audit records:
    the first page (page 0, hop 0, shown) that carries *tag* as its variant.
    ``NOT_TRIAL`` for a peek, a load-more, a cancelled or failed page,
    another cook's page, a page that shows nothing, or no *tag*;
    ``THIN`` when it showed fewer than ``MIN_NEW_POSTS`` new posts;
    else ``COUNTED``."""
    if not tag:
        return Sample(NOT_TRIAL)
    for record in records:
        if record.get('variant') == tag:
            return _sample(record)
    return Sample(NOT_TRIAL)


def _credit(actions, samples) -> dict[str, dict[str, Any]]:
    """The per-arm numbers of *samples* (in cook order) and the journal
    *actions*: exposures credited to the arm of the first sample that showed
    the post (a post both arms showed counts for neither). ``actions`` counts
    posts that received at least one of ``READER_ACTIONS`` within
    ``ACTION_WINDOW_S`` after that sample's time, so a favourite and a boost
    on the same post are one success and ``actions`` never exceeds
    ``exposed``."""
    first: dict[str, tuple[str, float | None]] = {}
    both: set[str] = set()
    for sample in samples:
        for post in sample.exposed:
            if post not in first:
                first[post] = (sample.arm, sample.at)
            elif first[post][0] != sample.arm:
                both.add(post)
    found = {arm: {'exposed': 0, 'actions': 0} for arm in ARMS}
    for post, (arm, _at) in first.items():
        if post not in both:
            found[arm]['exposed'] += 1
    seen: set[str] = set()
    for entry in sorted((a for a in actions or ()
                         if _number(a.get('epoch'))),
                        key=lambda a: a['epoch']):
        post, kind = str(entry.get('post_id') or ''), entry.get('action')
        if kind not in READER_ACTIONS or post in both or post not in first \
                or post in seen:
            continue
        arm, at = first[post]
        if at is None or not 0 <= entry['epoch'] - at <= ACTION_WINDOW_S:
            continue
        seen.add(post)
        found[arm]['actions'] += 1
    for stats in found.values():
        stats['rate'] = round(stats['actions'] / stats['exposed'], 4) \
            if stats['exposed'] else 0.0
    return found


def arm_rates(actions, records) -> dict[str, dict[str, Any]]:
    """``{'A': {'exposed', 'actions', 'rate'}, 'B': ...}``: posts the reader
    reacted to (one per exposed post: a favourite, bookmark or boost in the
    journal, ``decisionlog.read_actions``), credited to the arm of the first
    trial cook of *records* (audit records in cook order) that exposed the
    post. Records that are not trials add nothing. The Kitchen Report
    (slice 2) is its consumer: it shows the same numbers a verdict records,
    from the audit logs and the journal."""
    return _credit(actions, [sample for sample in map(_sample, records or ())
                             if sample.kind != NOT_TRIAL])
