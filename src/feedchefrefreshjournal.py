# SPDX-License-Identifier: GPL-3.0-or-later
"""The pure half of a refresh's live-mutation journal.

``feedchefrefreshsource`` numbers a stream insert/edit/delete and each
window emission as it lands, and replays the suffix over a refresh result
at commit. This module holds the rules that replay needs and nothing that
needs the source: a delete is authoritative for the whole transaction, a
live edit outranks a stale window/peek copy, a replayed row is added
without the interim pool cut (the single final trim is the only cap cut),
a bounded journal never trims what an open refresh still needs, and a
journal with a gap cannot be committed. No GTK, no request: it is imported
by the root source module only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .entities import lift
from .feedchef.candidates import CandidateError


@dataclass
class Mutation:
    """One live change the journal replays over a refresh result."""
    seq: int
    op: str
    payload: Any = None
    items: list = field(default_factory=list)
    cursor: str | None = None
    has_more: bool = False
    counts: dict = field(default_factory=dict)
    servers: dict = field(default_factory=dict)


@dataclass
class Journal:
    """The numbered live changes of one source.

    ``entries`` is the list the source (and its tests) read, ``seq`` the
    last number handed out. ``add`` bounds only the prefix no open refresh
    needs (its *floor*): everything after it is replayed at that refresh's
    commit, so a burst cannot drop a delete or an edit (finding N4).
    ``overflow`` is set when a caller's hard bound was passed and nothing
    was dropped: the refresh is then refused visibly.
    """

    entries: list = field(default_factory=list)
    seq: int = 0
    overflow: bool = False

    def add(self, op: str, payload: Any = None, *, floor: int | None = None,
            limit: int = 512, hard_limit: int = 0, **extra) -> Mutation:
        self.seq += 1
        entry = Mutation(self.seq, op, payload, **extra)
        self.entries.append(entry)
        self.entries, passed = trimmed(self.entries, floor, limit,
                                       hard_limit)
        self.overflow = self.overflow or passed
        return entry

    def since(self, seq: int) -> list:
        return [entry for entry in self.entries if entry.seq > seq]

    def compact(self, seq: int) -> None:
        self.entries = [entry for entry in self.entries if entry.seq > seq]

    def covers(self, since: int) -> bool:
        return covers(self.entries, since, self.seq)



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


def marks_from_snapshot(value: Any) -> dict[str, str | None]:
    """The hashtag resume marks of a cache snapshot, validated (N22).

    An absent field is an empty map: a snapshot from before the marks
    existed restores as before. Each tag is a non-empty string and each mark
    is ``None`` (the beginning) or a non-empty id; anything else raises
    ``CandidateError``, before the source has changed anything.
    """
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise CandidateError('hashtag marks in the snapshot must be an object')
    marks: dict[str, str | None] = {}
    for tag, mark in value.items():
        if not isinstance(tag, str) or not tag:
            raise CandidateError('a damaged hashtag mark in the snapshot')
        if mark is None:
            marks[tag] = None
        elif isinstance(mark, (str, int)) and not isinstance(mark, bool) \
                and str(mark):
            marks[tag] = str(mark)
        else:
            raise CandidateError('a damaged hashtag mark in the snapshot')
    return marks


def replay_edit(pool, items: list, state: dict, payload: Any,
                protected: Any, keep_fn) -> bool:
    """Apply *payload*, an edited post, to every row and pool entry that
    shows it. Returns whether it touched the transaction.

    Every journaled edit is remembered in ``state['edits']`` so a later
    stale window/peek copy still loses to it (N17). Only an edit that
    touched a fetched row or pool entry enters ``state['edited']``, the
    reconciliation: an edit of a post the refresh never fetched is not
    history. A delete still outranks it."""
    target = str(payload.get('id') or '')
    if target in state['deleted']:
        return False
    state['edits'][target] = payload
    applied = False
    for position, status in enumerate(items):
        found = edited(status, target, payload)
        if found is not None:
            items[position] = found
            applied = True
    for status in list(pool.ordered_statuses()):
        found = edited(status, target, payload)
        if found is not None:
            try:
                keep_fn(found, protect=protected | {target})
                applied = True
            except CandidateError:
                pass
    if applied or target in state['edited']:
        state['edited'][target] = payload
    return applied


def replay_state() -> dict[str, Any]:
    """The buckets of one refresh transaction. ``edits`` remembers every
    journaled edit for precedence; ``edited`` is the reconciliation, the
    subset that touched a row or pool entry."""
    return {'deleted': set(), 'edits': {}, 'edited': {}, 'inserted': set(),
            'removed': set(), 'applied': set()}


def trimmed(journal: list, floor: int | None, limit: int,
            hard_limit: int = 0) -> tuple[list, bool]:
    """*journal* after dropping the oldest entries no open refresh needs.

    An entry with a sequence above the open refresh's start (*floor*) is
    replayed at its commit, so it may never be trimmed (finding N4); only
    the prefix at or below *floor* is bounded by *limit*. *hard_limit* is
    0 for no bound: a deployment that imposes one gets ``(journal, True)``
    and keeps every entry, so the refresh is refused visibly instead of a
    live change being dropped silently. Entries are in sequence order,
    which ``_journal_add`` keeps.
    """
    keep = 0 if floor is None else sum(
        1 for entry in journal if entry.seq > floor)
    excess = len(journal) - max(limit, keep)
    if excess > 0:
        journal = journal[excess:]
    return journal, bool(hard_limit) and len(journal) > hard_limit


def _installed(pool, entry: Any, visible_ids: Any) -> Any:
    """The payload of *entry*, lifted and installed in *pool*, so the
    caller's object and the pool's candidate are the same (N5)."""
    status = entry.get('status') or {}
    lifted = lift(status)
    if lifted is not status:
        for origin in entry.get('origins') or ():
            pool.upsert(lifted, origin, visible_ids=visible_ids)
    return lifted


def canonical(pool, status_id: Any, visible_ids: Any = ()) -> dict:
    """The pool's payloads that show *status_id*, by wrapper id (N5).

    Each is lifted and installed in the pool, so a row the page binds to
    one and its candidate are the same object: an engagement or a
    translation made on the row is the pool's, and the next refresh ranks
    what the row shows. The pool's cap is lifted so the install never
    evicts.
    """
    target = str(status_id or '')
    if not target:
        return {}
    entries = [entry for entry in pool.snapshot()
               if shows(entry.get('status') or {}, target)]
    found = {}
    cap = pool.cap
    pool.cap = len(pool) + len(entries)
    try:
        for entry in entries:
            status = entry.get('status') or {}
            found[str(status.get('id') or '')] = _installed(
                pool, entry, visible_ids)
    finally:
        pool.cap = cap
    return found


def canonical_wrappers(pool, wrapper_ids: Any,
                       visible_ids: Any = ()) -> dict:
    """The pool's payload for each id in *wrapper_ids*, lifted and
    installed, so a row and its candidate are the same object (N13). An id
    the pool does not hold is absent; nothing is evicted (the cap is
    lifted for the install)."""
    entries = {str((entry.get('status') or {}).get('id') or ''): entry
               for entry in pool.snapshot()}
    found = {}
    cap = pool.cap
    pool.cap = len(pool) + len(entries)
    try:
        for wrapper in wrapper_ids:
            entry = entries.get(str(wrapper))
            if entry is not None:
                found[str(wrapper)] = _installed(pool, entry, visible_ids)
    finally:
        pool.cap = cap
    return found


def canonical_items(pool, items: Any, visible_ids: Any = ()) -> list:
    """*items* with each replaced by the pool's payload for its wrapper id.

    A committed or shown row and its candidate are then the same object
    (N5, N13), the identity a restored list has, so viewer state made on a
    row is the pool's. An item the pool does not hold is kept as it is.
    """
    found = canonical_wrappers(
        pool, [str(status.get('id') or '') for status in items], visible_ids)
    return [found.get(str(status.get('id') or ''), status)
            for status in items]


def refused(record: Any, reason: str) -> None:
    """Mark the worker's record with the reconciliation it was refused for.

    The caller then marks it cancelled: the page was never shown, and the
    record must say both why and that it is not a finished refresh.
    """
    if not isinstance(record, dict):
        return
    record['reconciliation_error'] = reason
    meta = record.get('recomposition')
    if isinstance(meta, dict):
        meta['reconciliation_error'] = reason


def reconcile(metadata: Any, record: Any, reconciliation: Any) -> bool:
    """Put a commit's reconciliation on *metadata* and the record.

    The buckets are sorted and deduplicated, the record gets the same
    reconciliation at the top and inside its recomposition, and the
    recomposition's committed facts and delta are refreshed from
    *metadata* (so the record's ``new_shown`` is the one after the
    replay). Returns whether a record is there to be rewritten.
    """
    delta = {key: sorted(set(values))
             for key, values in (reconciliation or {}).items()}
    if isinstance(metadata, dict):
        metadata['reconciliation'] = delta
    if not isinstance(record, dict):
        return False
    record['reconciliation'] = delta
    rec_meta = record.get('recomposition')
    if isinstance(rec_meta, dict):
        rec_meta['reconciliation'] = delta
        if isinstance(metadata, dict):
            if isinstance(metadata.get('delta'), dict):
                rec_meta['delta'] = dict(metadata['delta'])
            for key in ('committed_candidate_count', 'committed_overflow',
                        'committed_persistable', 'evicted', 'evicted_ids'):
                if key in metadata:
                    rec_meta[key] = metadata[key]
    return True


def shown_after_replay(metadata: Any, deltas: Any, new_ids: Any,
                       items: Any) -> None:
    """Put the committed shown-new count on *deltas* and *metadata* (N2).

    The worker counts the new posts its ranking shows; the journal replay
    can then delete one (a stream delete of a just-fetched post), so the
    announcement and the record are corrected here, after the replay and
    before the record is rewritten. ``delta['new']`` stays the fetched
    count. A result with no ``new_ids`` (an older or fake one) is left as
    it is.
    """
    found = set(new_ids or ())
    if not found:
        return
    shown = {str(status.get('id') or '') for status in items
             if isinstance(status, dict)}
    count = len(found & shown)
    if isinstance(deltas, dict):
        deltas['new_shown'] = count
    if isinstance(metadata, dict) and isinstance(metadata.get('delta'), dict):
        metadata['delta']['new_shown'] = count


def covers(journal: list, since: int, seq: int) -> bool:
    """Whether *journal* still holds every sequence after *since*.

    A refresh replays the suffix of its start; one missing number would
    commit an unreconciled snapshot, so the source refuses the result
    (finding N4). 'No changes' (``since == seq``) always covers.
    """
    found = [entry.seq for entry in journal if entry.seq > since]
    return found == list(range(since + 1, seq + 1))


def is_new(status: Any, present: set[str], state: dict) -> bool:
    """Whether *status* is a new row; deleted/edited win, so the
    reconciliation buckets are mutually exclusive."""
    sid = str(status.get('id') or '')
    return (bool(sid) and sid not in present
            and sid not in state['deleted']
            and sid not in state['removed']
            and sid not in state['edited'])


def added_rows(statuses: Any, present: Any) -> list:
    """*statuses* to append to the rows: each with an id not in *present*
    and not already added. An edited post is not "inserted" for the
    reconciliation, but a later stream/window copy of it still becomes a
    row (N17)."""
    found, seen = [], set(present)
    for status in statuses:
        sid = str(status.get('id') or '')
        if sid and sid not in seen:
            seen.add(sid)
            found.append(status)
    return found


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
    edit outranks a stale fetched copy. ``state['edits']`` holds every
    journaled edit, including one that touched nothing yet, so a later
    window/peek copy still loses to it. None means tombstoned."""
    sid = str(status.get('id') or '')
    inner = status.get('reblog') or {}
    inner_id = str(inner.get('id') or '')
    if sid in state['deleted'] or (inner_id and inner_id
                                   in state['deleted']):
        return None
    if sid in state['edits']:
        return state['edits'][sid]
    if inner_id and inner_id in state['edits']:
        return dict(status, reblog=dict(inner, **state['edits'][inner_id]))
    return status


def record_edit(status: Any, state: dict) -> None:
    """Record the edit ``precedence`` applied to *status* as history.

    Called only for a window/peek/insert row whose stale payload the live
    edit overrode: the edit then touched a fetched row, so the
    reconciliation names it (N17). An edit remembered only for precedence
    stays out of ``state['edited']``."""
    sid = str(status.get('id') or '')
    inner_id = str((status.get('reblog') or {}).get('id') or '')
    if sid in state['edits']:
        state['edited'][sid] = state['edits'][sid]
    elif inner_id in state['edits']:
        state['edited'][inner_id] = state['edits'][inner_id]
