# SPDX-License-Identifier: GPL-3.0-or-later
"""The pure half of a refresh's live-mutation journal.

``feedchefrefreshsource`` numbers a stream insert/edit/delete and each
window emission as it lands, and replays the suffix over a refresh result
at commit. This module holds the rules that replay needs and nothing that
needs the source: a delete is authoritative for the whole transaction, a
live edit outranks a stale window/peek copy, and a replayed row is added
without the interim pool cut (the single final trim is the only cap cut).
No GTK, no request: it is imported by the root source module only.
"""

from __future__ import annotations

from typing import Any


def shows(status: Any, status_id: str) -> bool:
    """Whether *status* is *status_id*, as the wrapper or the boosted post."""
    if str(status.get('id') or '') == status_id:
        return True
    return str((status.get('reblog') or {}).get('id') or '') == status_id


def edited(status: Any, target: str, payload: Any) -> dict | None:
    """The payload of *status* after *target*'s edit, or None when it is not
    the post. A wrapper (a boost) takes the edit in its ``reblog``."""
    if str(status.get('id') or '') == target:
        return payload
    inner = status.get('reblog') or {}
    if str(inner.get('id') or '') != target or payload.get('reblog'):
        return None
    return dict(status, reblog=dict(inner, **payload))


def replay_state() -> dict[str, Any]:
    """The buckets of one refresh transaction."""
    return {'deleted': set(), 'edited': {}, 'inserted': set(),
            'removed': set(), 'applied': set()}


def is_new(status: Any, present: set[str], state: dict) -> bool:
    """Whether *status* is a new row; deleted/edited win, so the
    reconciliation buckets are mutually exclusive."""
    sid = str(status.get('id') or '')
    return (bool(sid) and sid not in present
            and sid not in state['deleted']
            and sid not in state['removed']
            and sid not in state['edited'])


def keep(pool, status: Any, origin: str, protect) -> None:
    """Add/replace a replayed row with no interim evict: the final trim is
    the only cap cut of the transaction."""
    cap = pool.cap
    pool.cap = len(pool) + 1
    try:
        pool.upsert(status, origin, visible_ids=protect)
    finally:
        pool.cap = cap


def drop_family(pool, target: str) -> set[str]:
    """Delete *target* and every boost wrapper that showed it, as
    ``forget_candidate`` does; returns every id removed, so the record can
    derive the committed count from its input."""
    removed = set()
    if pool.discard(target):
        removed.add(target)
    for status in list(pool.ordered_statuses()):
        inner = status.get('reblog') or {}
        if str(inner.get('id') or '') == target:
            wrapper = str(status.get('id') or '')
            if wrapper and pool.discard(wrapper):
                removed.add(wrapper)
    return removed


def precedence(status: Any, state: dict) -> dict | None:
    """*status* with the transaction's live changes applied.

    A delete is authoritative for the whole refresh transaction; a live
    edit outranks a stale fetched copy. None means tombstoned."""
    sid = str(status.get('id') or '')
    inner = status.get('reblog') or {}
    inner_id = str(inner.get('id') or '')
    if sid in state['deleted'] or (inner_id and inner_id
                                   in state['deleted']):
        return None
    if sid in state['edited']:
        return state['edited'][sid]
    if inner_id and inner_id in state['edited']:
        return dict(status, reblog=dict(inner, **state['edited'][inner_id]))
    return status
