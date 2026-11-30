# SPDX-License-Identifier: GPL-3.0-or-later
"""The candidates of one Feed Chef cook: every raw post a fetch returned.

A refresh keeps what the reader already had and ranks it together with the
new delta, so the source needs an ordered store of candidates that is not
the visible model (D1). This module is that store, with no widget and no
request: the engine is handed ``ordered_statuses()``, the source keeps the
pool, and the cache reads ``snapshot()`` and writes it back with
``restore()``.

The pool is ordered by insertion, not by id, so the kitchen receives the
posts in a deterministic, fetch-shaped order and applies its own ordering.
``upsert()`` keeps that position when a newer payload arrives for an id the
pool already has, and unions the origins (UX-R03).

A candidate is keyed by the wrapper status id, never by the boosted post's
own id: Mastodon pages by wrapper and a boost is a distinct timeline entry
(``pantry``'s rules deduplicate repeated boosts later).

D3 bounds the pool at ``DEFAULT_CAP`` candidates. A candidate the reader can
see is evicted after every hidden one, whatever their ids; within each group
the older id goes first, using the same numeric-aware ordering as pagination
(``timelinebase.id_key``, repeated here because this module must import
without GTK). Two ids the key sorts equally are evicted in insertion order.

The pool neither copies nor deep-copies a payload: the callers share raw
status dictionaries throughout the app, and a refresh over 1,000 candidates
must not pay for a copy on the main thread. A caller therefore must not
mutate a status after handing it over, and a snapshot is for encoding, not
for editing. The pool has no lock: the source owns it on the main thread,
and a worker is given a copy of what it needs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# D3: the pool keeps as many candidates as the post cache keeps posts.
DEFAULT_CAP = 1000


class CandidateError(ValueError):
    """A candidate, an origin or a pool snapshot is not usable."""


def id_key(value: Any) -> tuple[int, Any]:
    """Sort key for Mastodon ids, exactly ``timelinebase.id_key``.

    Ids are strings "cast from an integer, but not guaranteed to be a
    number", so a plain text comparison puts '99999999' after '100000001'.
    Numeric values sort numerically; anything else sorts after them as
    text."""
    try:
        return (0, int(value))
    except (TypeError, ValueError):
        return (1, str(value))


def _id_text(value: Any) -> str | None:
    """A candidate key from a scalar id: a non-empty string, or None.

    Booleans and floats are not ids (JSON can hold them, a Mastodon status
    cannot), so a damaged snapshot is refused rather than keyed by str()."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value)
    return text or None


def _status_id(status: Any) -> str:
    if not isinstance(status, dict):
        raise CandidateError('a candidate must be a status dictionary')
    status_id = _id_text(status.get('id'))
    if status_id is None:
        raise CandidateError('a candidate must have a non-empty id')
    return status_id


def _origin(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise CandidateError('an origin must be a non-empty string')
    return value


def _visible(ids: Any) -> frozenset[str]:
    """The visible ids as keys, ignoring anything that cannot be one."""
    if ids is None:
        return frozenset()
    if isinstance(ids, str):
        ids = (ids,)
    found = (_id_text(value) for value in ids)
    return frozenset(value for value in found if value is not None)


@dataclass(slots=True)
class _Entry:
    status: dict[str, Any]
    origins: set[str]


def _entry_snapshot(status: dict[str, Any],
                    origins: set[str]) -> dict[str, Any]:
    return {'status': status, 'origins': sorted(origins)}


class CandidatePool:
    """Ordered candidates of a cook, keyed by wrapper status id.

    Mutations return the ids they evicted (empty when nothing was), so a
    caller can record a bound that was reached (UX-R11). *visible_ids* is
    the set of candidates on screen: they are the last evicted. A caller
    that does not name them lets the pool treat every candidate as hidden.
    """

    def __init__(self, cap: int = DEFAULT_CAP) -> None:
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            raise CandidateError('the candidate cap must be a positive '
                                 'integer')
        self.cap = cap
        self._entries: dict[str, _Entry] = {}
        # O(1) token of the pool's mutations: the cache flush decision
        # compares it instead of walking every hidden payload (finding F9).
        # Every public mutation bumps it, a payload update included.
        self.revision = 0

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, status_id: object) -> bool:
        text = _id_text(status_id)
        return text is not None and text in self._entries

    def upsert(self, status: dict[str, Any], origin: str, *,
               visible_ids: Any = None) -> list[str]:
        """Add *status*, or replace the payload of the id it already has.

        The position and the existing origins are kept; *origin* is added
        to them. Returns the ids evicted to stay within the cap."""
        status_id = _status_id(status)
        origin = _origin(origin)
        entry = self._entries.get(status_id)
        if entry is None:
            self._entries[status_id] = _Entry(status, {origin})
        else:
            entry.status = status
            entry.origins.add(origin)
        self.revision += 1
        return self.evict(visible_ids)

    def extend(self, statuses: Any, origin: str, *,
               visible_ids: Any = None) -> list[str]:
        """Ingest a batch of statuses for *origin*, in the order given.

        A batch is validated before anything is stored: a status that is
        not a dictionary, or has no id, raises and leaves the pool as it
        was. A duplicate id inside the batch keeps its first position and
        the last payload, and the origin is unioned once. Returns the ids
        evicted to stay within the cap."""
        origin = _origin(origin)
        batch = [(_status_id(status), status) for status in statuses or ()]
        for status_id, status in batch:
            entry = self._entries.get(status_id)
            if entry is None:
                self._entries[status_id] = _Entry(status, {origin})
            else:
                entry.status = status
                entry.origins.add(origin)
        if batch:
            self.revision += 1
        return self.evict(visible_ids)

    def discard(self, status_id: Any) -> bool:
        """Remove the candidate with *status_id*; True when one was there."""
        text = _id_text(status_id)
        if text is None:
            return False
        found = self._entries.pop(text, None) is not None
        if found:
            self.revision += 1
        return found

    def ordered_statuses(self) -> list[dict[str, Any]]:
        """The raw payloads in insertion order, for the kitchen."""
        return [entry.status for entry in self._entries.values()]

    def hidden_statuses(self, visible_ids: Any) -> list[dict[str, Any]]:
        """The payloads whose wrapper id is not in *visible_ids*, in order.

        *visible_ids* names the entries of the visible model; a boost
        wrapper is visible when the wrapper's id is, never when its
        boosted post's id is."""
        visible = _visible(visible_ids)
        return [entry.status for status_id, entry in self._entries.items()
                if status_id not in visible]

    def evict(self, visible_ids: Any = None) -> list[str]:
        """Cut the pool back to the cap, hidden candidates first.

        Hidden candidates go oldest first, then visible ones oldest first;
        the returned ids are in the order they were removed. Two ids the
        key sorts equally keep their insertion order."""
        visible = _visible(visible_ids)
        overflow = len(self._entries) - self.cap
        if overflow <= 0:
            return []
        hidden = [status_id for status_id in self._entries
                  if status_id not in visible]
        shown = [status_id for status_id in self._entries
                 if status_id in visible]
        order = sorted(hidden, key=id_key) + sorted(shown, key=id_key)
        evicted = []
        for status_id in order[:overflow]:
            del self._entries[status_id]
            evicted.append(status_id)
        if evicted:
            self.revision += 1
        return evicted

    def trim(self, cap: int, protected_ids: Any = None) -> list[str]:
        """Cut the pool to *cap* without ever removing a protected id.

        *protected_ids* is a set of ids that must stay (the rows on screen
        and the rows the refresh returns). Unprotected ids are evicted
        oldest-first by the same numeric-aware key as pagination; when the
        protected ids alone are past *cap* the pool stays over it, which is
        the visible-only overflow the cache refuses to persist (D3). The
        returned ids are the ones removed, in removal order."""
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            raise CandidateError('the candidate cap must be a positive '
                                 'integer')
        protected = _visible(protected_ids)
        overflow = len(self._entries) - cap
        if overflow <= 0:
            return []
        unprotected = [status_id for status_id in self._entries
                       if status_id not in protected]
        order = sorted(unprotected, key=id_key)
        evicted = []
        for status_id in order[:overflow]:
            del self._entries[status_id]
            evicted.append(status_id)
        if evicted:
            self.revision += 1
        return evicted

    def snapshot(self) -> list[dict[str, Any]]:
        """The pool in order, ready for JSON.

        Each entry is ``{'status': raw status, 'origins': sorted list}``.
        The list and the origins lists are new; the status payload is the
        pool's own, as everywhere else (see the module docstring)."""
        return [_entry_snapshot(entry.status, entry.origins)
                for entry in self._entries.values()]

    def hidden_snapshot(self, visible_ids: Any) -> list[dict[str, Any]]:
        """The snapshot of the candidates not in *visible_ids*.

        This is what the cache stores: the visible posts already travel in
        its ``posts`` list, so writing them here too would duplicate the
        common case (plan §8.1). A restore combines these entries with the
        visible posts' entries and calls :meth:`restore`, which replaces the
        whole pool."""
        return [_entry_snapshot(status, set(origins))
                for status, origins in self.capture_hidden(visible_ids)[1]]

    def capture_hidden(self, visible_ids: Any):
        """The hidden candidates and the revision they belong to, captured
        together on one thread: ``(revision, [(status, origins tuple)])``.

        This is the coherence boundary of a cache write: the encoded
        snapshot names the revision its payloads came from, so a mutation
        that lands while the worker encodes cannot mix two generations (a
        newer count with an older payload). The status dicts are the pool's
        own, as everywhere else: a pool mutation replaces an entry, it does
        not edit one in place, so the captured tuple stays the generation it
        named (finding F9)."""
        visible = _visible(visible_ids)
        entries = [(entry.status, tuple(sorted(entry.origins)))
                   for status_id, entry in self._entries.items()
                   if status_id not in visible]
        return self.revision, entries

    def restore(self, entries: Any) -> None:
        """Replace the pool with a snapshot from ``snapshot()``.

        Everything is validated before anything changes: a damaged entry
        (not a dictionary, a status without a non-empty id, origins that
        are not strings, a duplicate id, or a snapshot past the cap)
        raises ``CandidateError`` and leaves the pool exactly as it was.
        An empty list is a valid empty pool."""
        if not isinstance(entries, (list, tuple)):
            raise CandidateError('a candidate snapshot must be a list')
        if len(entries) > self.cap:
            raise CandidateError('a candidate snapshot is past the cap')
        restored: dict[str, _Entry] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise CandidateError('a snapshot entry must be a dictionary')
            if 'status' not in entry or 'origins' not in entry:
                raise CandidateError(
                    "a snapshot entry needs 'status' and 'origins'")
            status = entry['status']
            status_id = _status_id(status)
            if status_id in restored:
                raise CandidateError(
                    'a candidate id appears twice in the snapshot')
            origins = entry['origins']
            if not isinstance(origins, (list, tuple)):
                raise CandidateError(
                    "a snapshot entry's origins must be a list")
            restored[status_id] = _Entry(status,
                                         {_origin(origin)
                                          for origin in origins})
        self._entries = restored
        self.revision += 1


def newest_scope_id(statuses: Any) -> str | None:
    """The newest wrapper id of a scope page, or None when it has none.

    This is the high-water mark a newer-than request starts from, so it
    uses pagination's ordering: numeric ids numerically, anything else
    after them. Statuses without an id are skipped, and the id is returned
    as the text a request takes."""
    newest = None
    for status in statuses or ():
        if not isinstance(status, dict):
            continue
        status_id = _id_text(status.get('id'))
        if status_id is None:
            continue
        if newest is None or id_key(status_id) > id_key(newest):
            newest = status_id
    return newest
