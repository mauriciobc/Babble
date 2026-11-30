# SPDX-License-Identifier: GPL-3.0-or-later
"""The source's half of a Feed Chef refresh: candidates and the request.

A refresh keeps the posts the reader already had and ranks them again with
what is newer (D1/D5). ``FeedChefSource`` owns the paging and the cook
session; this module owns the rest of that request, so both stay readable
and under the file-size limit:

* ``viewer_hides`` and ``COOK_COUNT``, the constants a cook and a refresh
  share;
* ``SourceRefresh``, the mixin ``FeedChefSource`` inherits: the candidate
  pool (``CandidatePool``) with the write hooks a streamed insert, edit and
  delete use, the newer-than high-water mark, the snapshot/restore of that
  state, and ``recompose()``, which runs ``FeedEngine.refresh_candidates``
  and commits its result only while the request is still current;
* ``_Cook``, the per-request record both a page and a refresh use.

Two transactions keep the reviewed defects out:

* **The committed cap.** A refresh may rank a temporary union larger than
  ``candidates.DEFAULT_CAP``, but it commits the fixed cap: after ranking,
  hidden candidates the page will not show are trimmed oldest-first, the
  posts visible when the refresh began and the rows it returns are never
  cut, and a pool whose protected rows alone exceed the cap stays in memory
  and skips disk persistence (``snapshot_candidate_state`` says so).

* **The journal.** Stream inserts, edits and deletes and the time window's
  emissions are numbered as they land. A refresh replays the suffix at
  commit, so a live change always wins over the snapshot the worker ranked;
  its bounds and gap rule live in ``feedchefrefreshjournal``.
It lives outside ``src/feedchef/`` because it imports PyGObject: the engine
package is display-free at load time (finding F10).
"""

from __future__ import annotations

import datetime
import logging
import uuid
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from gi.repository import Gio, GLib, GObject

from . import filterrules
from . import postcache
from .entities import lift
from .feedchef import candidates as candmod
from .feedchef.stages import CookMode
from .feedchefrefreshjournal import (
    Journal, added_rows, canonical, canonical_items, drop_family,
    edited as _edited, is_new, keep, marks_from_snapshot, precedence,
    reconcile, record_edit, refused, replay_edit, replay_state,
    shows as _shows, shown_after_replay)

_log = logging.getLogger('babble.feedchef')

# Posts asked of the engine for one page.
COOK_COUNT = 40

# How many mutations the journal keeps: a refresh lasts seconds, and the
# oldest entries are only needed by a refresh that started that long ago.
# This bounds only the prefix no open refresh needs: every entry after an
# open refresh's sequence is kept however many land (finding N4).
JOURNAL_LIMIT = 512

# A hard bound for the whole journal, 0 for none. If a deployment ever
# imposes one, an exceeded journal refuses the refresh visibly instead of
# dropping a live change: see ``SourceRefresh._journal_add``.
JOURNAL_HARD_LIMIT = 0

# A refresh after a restored list starts the backfill it never had. This
# keeps a burst of refreshes from restarting it again and again.
WINDOW_RESTART_GUARD_S = 5.0


def _batch(items):
    """A Python list as a task value: a plain list cannot go through
    ``Gio.Task.return_value``, a PYOBJECT GValue can."""
    return GObject.Value(GObject.TYPE_PYOBJECT, items)


def viewer_hides(status, now=None):
    """Whether the viewer's own filters hide *status* in this timeline.

    The filter context is the one TimelinePage gives a source that has no
    path (``timelinepage.filter_context_for``): the home one. Only the
    action 'hide' counts; a 'warn' or 'blur' post stays in the page, which
    shows it collapsed or covered with a Show Anyway button. Called by the
    engine before the kitchen, so a hidden post uses no one's slot of
    "Limit Posts per Person". *now* is the page's one clock reading, which
    the engine passes (``takes_now``)."""
    rule = filterrules.strongest(
        status, filterrules.HOME,
        now or datetime.datetime.now(datetime.timezone.utc))
    return rule is not None and rule[0] == filterrules.HIDE


viewer_hides.takes_now = True


@dataclass(slots=True, eq=False)
class _Cook:
    """One ``fetch()`` or ``recompose()``: its task, and whether it is open.

    ``counts``/``servers`` are the person and server counts the next hop
    starts from (none for a refresh); ``cook_id`` is the session (a refresh
    starts one), ``recipe``/``tag`` what it cooks and the variant the audit
    records. ``mode`` is the ``CookMode``; ``visible_ids`` are the wrapper
    ids on screen when a recomposition began (D6's protected set), and
    ``journal_seq`` the mutation sequence it started from."""

    task: object
    cancellable: object
    mode: str
    counts: dict
    cook_id: str = ''
    page_index: int = 0
    servers: dict = field(default_factory=dict)
    recipe: object = None
    tag: object = None
    visible_ids: tuple = ()
    journal_seq: int = 0
    handler: int = 0
    done: bool = False


@dataclass(slots=True)
class _WindowEmission:
    """A window page handed to the list but not committed yet."""

    epoch: int
    result: Any
    page_index: int


def _wrapper_ids(statuses):
    """The wrapper ids of *statuses* as text, ignoring entries without one."""
    found = set()
    for status in statuses or ():
        value = status.get('id') if isinstance(status, dict) else None
        if not isinstance(value, bool) and isinstance(value, (str, int)) \
                and str(value):
            found.add(str(value))
    return found


def _candidate_entries(visible_statuses, hidden):
    """The pool a cache hit restores: the visible posts as ``cache`` origin,
    then the snapshot's hidden candidates, a visible id winning a duplicate
    (plan §8.1). A repeated visible id keeps its first entry.

    Each status is lifted exactly once here, so the restored row and its
    candidate are the same object downstream (finding F3): a favourite made
    on the row is the pool's payload, and the next refresh cannot revert it.
    Returns ``(entries, visible_count)``; the pool validates every entry."""
    entries, seen = [], set()
    for status in visible_statuses or ():
        if not isinstance(status, dict) or not str(status.get('id') or ''):
            raise candmod.CandidateError(
                'a visible post in the snapshot needs a status and an id')
        status = lift(status)
        wrapper = str(status['id'])
        if wrapper not in seen:
            entries.append({'status': status, 'origins': ['cache']})
            seen.add(wrapper)
    visible_count = len(entries)
    for entry in hidden:
        status = entry.get('status') if isinstance(entry, dict) else None
        if isinstance(status, dict):
            entry = dict(entry, status=lift(status))
        wrapper = str(status.get('id') or '') if status else ''
        if not wrapper or wrapper not in seen:
            entries.append(entry)
    return entries, visible_count


def _fit_candidates(entries, visible_count, cap):
    """Cut *entries* to *cap*, hidden candidates first and oldest first: a
    restore applies the normal cap but never drops a visible post for it.
    Visible posts alone past the cap are left to fail the pool's restore."""
    overflow = len(entries) - cap
    if overflow <= 0:
        return entries
    hidden = list(enumerate(entries[visible_count:]))
    if len(hidden) <= overflow:
        return entries[:visible_count]

    def key(item):
        status = item[1].get('status') if isinstance(item[1], dict) else None
        return candmod.id_key(status.get('id') if status else None)

    dropped = {index for index, _entry in sorted(hidden, key=key)[:overflow]}
    return entries[:visible_count] + [
        entry for index, entry in hidden if index not in dropped]


class SourceRefresh:
    """The candidate pool and the recomposition request of a source.

    ``FeedChefSource`` inherits this: it reads ``candidates``,
    ``newest_scope_id`` and ``visible_ids``, and the hooks below keep the
    pool honest while a page is shown. Every method expects the source's
    paging state (``_cursor``, ``_has_more``, the counts, the scores and the
    task bookkeeping) to exist, which ``FeedChefSource`` owns.
    """

    def _refresh_init(self):
        # Every raw post a fetch returned, visible or not (D1): a refresh
        # ranks this pool again with what arrived since. Main-thread state;
        # a worker is handed a copy.
        self.candidates = candmod.CandidatePool()
        # The newest wrapper id of a scope fetch. A first page sets it from
        # its raw scope items, and only a later successful scope delta moves
        # it; a version-1 restore leaves it unknown so the first refresh
        # bootstraps with the newest page.
        self.newest_scope_id = None
        # The wrapper ids on screen (the page tells us): the last the pool
        # evicts (D3) and the ones a snapshot leaves out of
        # hidden_candidates (the cache's ``posts`` hold them).
        self.visible_ids = set()
        # What the last accepted recomposition fetched and showed: the
        # completion message is its ``new_shown`` (``new`` is the fetched
        # count), never a visible-set diff (F15, N2).
        self.last_deltas = {}
        # The live changes a refresh replays over its snapshot (F4a), and
        # the record of a refusal a lost change forced (N4).
        self.journal = Journal()
        self.last_reconciliation_error = None
        # Where each included hashtag's last accepted pull stopped (N11);
        # a None value is an explicit "the beginning" (N15).
        self.hashtag_marks: dict[str, str | None] = {}
        # The window transaction (#170): an emission commits its paging only
        # when its rows land, and a refresh never invalidates the fetch.
        self.window_epoch = 0
        self._window_staged = None
        self._window_held = False
        self._window_dropped = False
        self._window_late_facts = None
        self._last_window_start = 0.0

    # Snapshot and restore

    def snapshot_candidate_state(self, visible_ids=None, *,
                                 include_hidden=True) -> dict[str, Any]:
        """The candidate part of ``FeedChefSource.snapshot_state``.

        *visible_ids* are the wrapper ids on screen; without it the source
        uses the last set it was told, falling back to every id it showed
        (a candidate already in the snapshot's ``posts`` is not written
        twice, plan §8.1). ``candidate_count`` and ``overflow`` say whether
        the pool is past ``postcache.MAX_POSTS``: a refresh keeps old
        visible posts past it on purpose, so the cache controller must skip
        persistence while ``overflow`` is true, never cut the pool.

        *include_hidden* False leaves the hidden half out: a cache flush
        takes the scalars only and lets its worker build the candidates."""
        if visible_ids is None:
            visible_ids = self.visible_ids or self.shown
        count = len(self.candidates)
        state = {
            'newest_scope_id': self.newest_scope_id,
            # Each included hashtag's resume mark, even an explicit None.
            'hashtag_marks': dict(self.hashtag_marks),
            'candidate_count': count,
            'overflow': count > postcache.MAX_POSTS,
        }
        if include_hidden:
            state['hidden_candidates'] = self.candidates.hidden_snapshot(
                visible_ids)
        return state

    def snapshot_candidates_for_cache(self, visible_ids=None):
        """The cache write's main-thread capture: ``(state, revision,
        entries)`` taken in one go. *state* is the scalar paging and count,
        *entries* the hidden candidates as ``(status, origins)``
        references, and *revision* the pool generation they belong to; the
        worker encodes exactly that generation, so a mutation cannot mix a
        newer count with an older payload (finding F9)."""
        if visible_ids is None:
            visible_ids = self.visible_ids or self.shown
        state = self.snapshot_state(visible_ids, include_hidden=False)
        revision, entries = self.candidates.capture_hidden(visible_ids)
        return state, revision, entries

    def restore_candidate_state(self, state, visible_statuses=None):
        """Validate and set the candidate part of a cache hit.

        *visible_statuses* are the snapshot's ``posts``: the pool is rebuilt
        from them plus ``hidden_candidates``, a visible id winning a
        duplicate. The normal cap applies on restore (a refresh's in-memory
        overflow is never written): hidden candidates are dropped
        oldest-first to fit it, and visible posts alone past it are refused.
        A version-1 snapshot has neither hidden candidates nor a mark: its
        visible posts seed the pool and the first refresh bootstraps
        (plan §8.2). Everything is checked before anything is set."""
        state = state if isinstance(state, dict) else {}
        newest = state.get('newest_scope_id')
        if newest is not None and (
                isinstance(newest, bool)
                or not isinstance(newest, (str, int))
                or not str(newest)):
            raise candmod.CandidateError(
                'a damaged newest scope id in the snapshot')
        hidden = state.get('hidden_candidates') or ()
        if not isinstance(hidden, (list, tuple)):
            raise candmod.CandidateError(
                'hidden candidates in the snapshot must be a list')
        marks = marks_from_snapshot(state.get('hashtag_marks'))
        entries, visible_count = _candidate_entries(
            visible_statuses, hidden)
        cap = min(self.candidates.cap, candmod.DEFAULT_CAP)
        pool = candmod.CandidatePool(cap=cap)
        pool.restore(_fit_candidates(entries, visible_count, cap))
        self.candidates = pool
        self.newest_scope_id = None if newest is None else str(newest)
        self.visible_ids = _wrapper_ids(visible_statuses)
        self.hashtag_marks = marks

    # The journal's numbering and bounds live in feedchefrefreshjournal.

    @property
    def _journal(self):
        """The live changes kept, oldest first (``Journal.entries``)."""
        return self.journal.entries

    @property
    def _journal_seq(self):
        """The last live-change sequence number handed out."""
        return self.journal.seq

    def _journal_floor(self):
        """The sequence an open recomposition started from, or None."""
        cook = self._active
        if cook is None or cook.done or cook.mode != CookMode.RECOMPOSE:
            return None
        return cook.journal_seq

    def _journal_add(self, op, payload=None, **extra):
        """Number and keep one live change for a refresh in flight."""
        was_past = self.journal.overflow
        self.journal.add(op, payload, floor=self._journal_floor(),
                         limit=JOURNAL_LIMIT, hard_limit=JOURNAL_HARD_LIMIT,
                         **extra)
        if self.journal.overflow and not was_past:
            _log.warning('feedchef: the live-change journal is past its hard '
                         'bound (%d entries); the next refresh is refused '
                         'rather than losing a change',
                         len(self.journal.entries))

    def _journal_since(self, seq):
        return self.journal.since(seq)

    def _journal_compact(self, seq):
        """Drop what the commit replayed: no other refresh is open, or this
        cook would have been superseded instead of committing."""
        self.journal.compact(seq)

    def _replay(self, entry, items, state, protected):
        """Apply one live change over the pool and rows; delete/edit win
        over a later stale window/peek copy (``_precedence``)."""
        pool = self.candidates
        if entry.op == 'delete':
            target = str(entry.payload or '')
            state['deleted'].add(target)
            removed = drop_family(pool, target)
            state['removed'].update(removed)
            state['applied'].difference_update(removed | {target})
            # A delete outranks an edit of its removed family.
            state['edits'].pop(target, None)
            state['edited'].pop(target, None)
            for status_id in removed:
                state['edits'].pop(status_id, None)
                state['edited'].pop(status_id, None)
            items[:] = [status for status in items
                        if not _shows(status, target)]
            return
        if entry.op in ('insert', 'peek'):
            added = list(entry.items or ())
            present = {str(status.get('id') or '') for status in items}
            keep_ids = protected | _wrapper_ids(added)
            applied = []
            for status in added:
                fresh = precedence(status, state)
                if fresh is None:
                    continue
                try:
                    keep(pool, fresh, 'stream', keep_ids)
                except candmod.CandidateError:
                    continue
                record_edit(status, state)
                applied.append(fresh)
            # An edited post is not "inserted", but a stream copy of it
            # still belongs in the list.
            new = added_rows(applied, present)
            state['inserted'].update(_wrapper_ids(
                status for status in applied
                if is_new(status, present, state)))
            state['applied'].update(_wrapper_ids(applied))
            items[:0] = new
            return
        if entry.op == 'edit':
            replay_edit(pool, items, state, entry.payload, protected,
                        partial(keep, pool, origin='stream'))
            return
        if entry.op == 'window':
            present = {str(status.get('id') or '') for status in items}
            keep_ids = protected | _wrapper_ids(entry.items)
            applied = []
            for status in entry.items or ():
                fresh = precedence(status, state)
                if fresh is None:
                    continue
                try:
                    keep(pool, fresh, 'window', keep_ids)
                except candmod.CandidateError:
                    continue
                record_edit(status, state)
                applied.append(fresh)
            # A stale window copy of an edited post still becomes a row;
            # only its reconciliation bucket stays "edited".
            new = added_rows(applied, present)
            state['inserted'].update(_wrapper_ids(
                status for status in applied
                if is_new(status, present, state)))
            state['applied'].update(_wrapper_ids(applied))
            items.extend(new)
            self._author_counts = dict(entry.counts or {})
            self._instance_counts = dict(entry.servers or {})
            if entry.cursor and (
                    self._cursor is None
                    or candmod.id_key(entry.cursor)
                    < candmod.id_key(self._cursor)):
                self._cursor = entry.cursor
            self._has_more = bool(entry.has_more and self._cursor)

    def _visible_protect(self):
        return set(self.visible_ids)

    def _note_reconciliation(self, logger, metadata, reconciliation):
        """Put the additive ``reconciliation`` delta on the accepted record
        (and rewrite its file with it), so a stream/window change that
        landed after the worker ranked the snapshot is not silent."""
        if not reconcile(metadata, getattr(logger, 'record', None),
                         reconciliation):
            return
        writer = getattr(logger, 'writer', None)
        if writer is None:
            return
        # The record as it is now, off the main thread: the file a reader
        # exports carries the reconciliation too.
        self._background(writer())

    # The request

    def recompose(self, callback, cancellable=None, visible_ids=()):
        """Refresh in place: fetch what is newer and rank the retained
        candidates with it (the pull, Ctrl+R/F5, a stale cached list).

        *visible_ids* are the wrapper ids on screen when the refresh began:
        the kitchen protects them through its ranking cuts (D6), and the
        pool evicts them last (D3). *callback* receives the Gio.Task, as
        ``fetch`` does; ``finish(task)`` is the statuses to apply with
        ``TimelineModel.replace_ordered()`` (never a clear).

        The source commits the merged pool, the newer-than mark, the counts,
        the audits and the session when the result lands, and only then; a
        failed, cancelled or superseded refresh leaves all of it as it was.
        The pool is copied here, on the main thread: the worker never reads
        the one the page may still change.

        A filling time window is *not* cancelled (finding F8): its token and
        running flag stay, and its emissions that land during the refresh
        are replayed by the journal. Only an emission already held behind
        the pill is dropped, so its paging was never committed."""
        task = Gio.Task.new(None, cancellable, callback, None)
        if cancellable is not None and cancellable.is_cancelled():
            task.return_error_if_cancelled()
            return None
        refresh = getattr(self.engine, 'refresh_candidates', None)
        if refresh is None:
            # An engine with no newer-than path cannot recompose; say so
            # rather than pretend the retained list is current. The page
            # never shows this: it falls back to a first-page cook.
            task.return_error(GLib.Error(
                'this engine cannot refresh in place',
                'g-io-error-quark', int(Gio.IOErrorEnum.NOT_SUPPORTED)))
            return None
        self.ensure_preload()
        plan = self.planner() if self.planner is not None else None
        recipe, tag = (self.recipe, None) if plan is None \
            else (plan.recipe, plan.tag)
        visible = tuple(sorted(
            str(value) for value in visible_ids or () if value))
        cook = _Cook(
            task, cancellable, CookMode.RECOMPOSE, {}, uuid.uuid4().hex[:12],
            0, {}, recipe, tag, visible, self._journal_seq)
        # One engine, one worker: the recomposition supersedes the cook,
        # the peek and the window fetch before it.
        previous, self._active = self._active, cook
        if previous is not None and not previous.done:
            self._abort(previous)
        if cancellable is not None:
            cook.handler = cancellable.connect(partial(self._cancelled, cook))
        self.error_kind = None
        self._peek_token = None
        self._peek_forget()
        # The emission was held behind the pill and its paging never moved;
        # the running window itself keeps going.
        self.drop_window()
        # The worker gets its own copy: the candidate pool is main-thread
        # state and the reader may keep scrolling while the refresh runs.
        # The copy is never smaller than what it holds: a refresh may have
        # left the pool past its cap, all of it visible and all of it to
        # rank again (the engine sizes its working pool so none of it is
        # evicted during the merge).
        retained = candmod.CandidatePool(
            cap=max(self.candidates.cap, len(self.candidates)))
        retained.restore(self.candidates.snapshot())
        try:
            refresh(
                recipe, candidates=retained, visible_ids=cook.visible_ids,
                newest_scope_id=self.newest_scope_id,
                cursor=self._cursor, has_more=bool(self._has_more),
                count=COOK_COUNT, hide=viewer_hides,
                cook_id=cook.cook_id, page_index=0,
                on_stage=partial(self._on_stage, cook),
                on_done=partial(self._on_recomposed, cook),
                on_error=partial(self._on_error, cook),
                disk_cap=postcache.MAX_POSTS,
                hashtag_marks=dict(self.hashtag_marks),
                **({'variant': tag} if tag else {}))
        except Exception as error:
            self._on_error(cook, error)
        return cook

    def _refuse_recomposed(self, cook, refresh_result, reason):
        """Refuse a result the live changes cannot be reconciled with: the
        pool and rows stay and the task answers with an error (N4)."""
        result = refresh_result.result
        refused(getattr(result.logger, 'record', None), reason)
        result.logger.mark_cancelled()
        self.last_reconciliation_error = reason
        self.journal.overflow = False
        self._settle(cook)
        self._active = None
        cook.task.return_error(GLib.Error(
            reason, 'g-io-error-quark', int(Gio.IOErrorEnum.FAILED)))

    def _on_recomposed(self, cook, refresh_result):
        """A recomposition landed: commit it, or drop it when it is no
        longer the request the source is waiting for.

        Everything below is one transaction: the candidate pool, the
        newer-than mark, the older cursor and ``has_more`` (carried through
        unchanged), the counts, the audit records, scores and Hot badges,
        and the session recipe all come from the full result. The journal's
        suffix is replayed first, so a stream edit/delete/insert that landed
        while the worker ranked the snapshot is not lost, and the committed
        pool is then trimmed to the fixed cap without cutting a visible or
        returned row."""
        if cook.done or cook is not self._active:
            return
        if cook.cancellable is not None and cook.cancellable.is_cancelled():
            self._settle(cook)
            self._active = None
            cook.task.return_error_if_cancelled()
            return
        # A journal past its hard bound, or one that lost a sequence:
        # refuse, keep the pool/list and ask for a retry (N4).
        if self.journal.overflow:
            self._refuse_recomposed(
                cook, refresh_result,
                'a refresh cannot reconcile: too many live changes came in '
                'at once, so please try again')
            return
        if not self.journal.covers(cook.journal_seq):
            self._refuse_recomposed(
                cook, refresh_result,
                'a refresh cannot reconcile: a live change was lost, so '
                'please try again')
            return
        result = refresh_result.result
        self.candidates = refresh_result.candidates
        self.newest_scope_id = refresh_result.newest_scope_id
        self._cursor = refresh_result.cursor
        self._has_more = bool(refresh_result.has_more)
        self._author_counts = dict(result.author_counts or {})
        self._instance_counts = dict(
            getattr(result, 'instance_counts', None) or {})
        self._cook_id = cook.cook_id
        self._page_index = 0
        self._last_variant = cook.tag
        self._session_recipe = cook.recipe
        # A recomposition is one session over the union: the audits, the
        # scores and the Hot badges of the pages before it do not describe
        # the list it produces.
        self._audits = []
        self.fire_ids = set()
        self._heat_said = False
        self.scores.clear()
        self.shown.clear()
        self._peek_serial = 0
        self.merged_peek_ids.clear()
        items = list(result.items)
        # Everything the refresh already showed or is about to show is
        # protected through the replay and the one final trim: a hidden
        # candidate the worker returned must not be evicted while a live
        # insert/window row is added (finding: shown row lost from pool).
        protected = set(cook.visible_ids) | set(self.visible_ids) \
            | _wrapper_ids(items)
        state = replay_state()
        for entry in self._journal_since(cook.journal_seq):
            self._replay(entry, items, state, protected)
        reconciliation = {
            'deleted': sorted(state['deleted']),
            'edited': sorted(state['edited']),
            'inserted': sorted(state['inserted'] - state['deleted']
                               - state['removed'] - set(state['edited'])),
            'removed': sorted(state['removed'])}
        protected |= _wrapper_ids(items) | state['applied']
        committed_cap = min(self.candidates.cap, candmod.DEFAULT_CAP)
        evicted = self.candidates.trim(committed_cap, protected)
        self.candidates.cap = committed_cap
        # Each returned row takes the pool's own payload for its wrapper id
        # (N5): the row a later page builds and its candidate are one object.
        items = canonical_items(self.candidates, items, self.visible_ids)
        result.items = items
        # The completion count is what the committed rows show (N2).
        shown_after_replay(result.kitchen_meta.get('recomposition'),
                           refresh_result.deltas, refresh_result.new_ids,
                           items)
        self.last_deltas = dict(refresh_result.deltas or {})
        self.hashtag_marks = dict(refresh_result.hashtag_marks or {})
        # The post cache's snapshot reads this count; the result's own
        # metadata keeps describing the ranked input, and the committed
        # facts are stated beside it.
        refresh_result.candidate_count = len(self.candidates)
        refresh_result.evictions = list(
            getattr(refresh_result, 'evictions', ()) or ()) + evicted
        refresh_result.overflow = len(self.candidates) > committed_cap
        refresh_result.persistable = (
            len(self.candidates) <= postcache.MAX_POSTS)
        refresh_result.pool_cap = committed_cap
        metadata = result.kitchen_meta.get('recomposition')
        if isinstance(metadata, dict):
            metadata['committed_candidate_count'] = len(self.candidates)
            metadata['committed_overflow'] = refresh_result.overflow
            metadata['committed_persistable'] = refresh_result.persistable
            metadata['evicted'] = len(refresh_result.evictions)
            metadata['evicted_ids'] = list(refresh_result.evictions)
        if any(reconciliation.values()):
            self._note_reconciliation(result.logger, metadata, reconciliation)
        self._absorb_result(result, ingest=False)
        self.stalled = bool(not items and self._has_more)
        # This refresh reconciled; an earlier refusal is replaced history.
        self.last_reconciliation_error = None
        self.journal.overflow = False
        # Every entry up to the current sequence was just replayed (the
        # callback runs on the main thread, so nothing can have landed
        # between); keeping them would replay them again on the next
        # refresh.
        self._journal_compact(self._journal_seq)
        if cook.tag and self.variant_listener is not None:
            self.variant_listener(cook.tag,
                                  getattr(result.logger, 'record', None))
        # A restored list (or one whose window ended) gets the backfill
        # it never had; a live one is left alone.
        self._maybe_start_window(cook, result)
        self._settle(cook)
        self._active = None
        cook.task.return_value(_batch(items))

    # Streams and cook pages keep the pool honest

    def remember_candidate(self, status, origin='stream'):
        """Keep a post that arrived outside a cook (a streamed insert) as a
        candidate, so a later refresh still ranks it."""
        if not isinstance(status, dict):
            return
        # The page inserts the row before it tells us, so the incoming id is
        # protected here: at visible-only overflow the one candidate that
        # would otherwise be evicted is the row about to be shown (the same
        # invariant as an older page and a peek merge).
        status_id = str(status.get('id') or '')
        protect = set(self.visible_ids)
        if status_id:
            protect.add(status_id)
        cap = min(self.candidates.cap, candmod.DEFAULT_CAP)
        # Lift the cap so the upsert itself never reaches its visible
        # fallback; the trim then removes only unprotected candidates.
        self.candidates.cap = len(self.candidates) + 1
        try:
            self.candidates.upsert(status, origin)
        except candmod.CandidateError:
            _log.debug('feedchef: a streamed post is not a candidate')
            return
        finally:
            self.candidates.cap = cap
        self.candidates.trim(cap, protect)
        self._journal_add('insert', items=[status])

    def update_candidate(self, status):
        """Take the newer payload of an edited post into the pool.

        A candidate is keyed by its wrapper id, so an edit of a post that
        arrived as a boost updates the wrapper's ``reblog`` and never adds
        the post as a candidate of its own. Returns whether one changed."""
        if not isinstance(status, dict):
            return False
        status_id = str(status.get('id') or '')
        if not status_id:
            return False
        changed = False
        cap = self._overflow_cap()
        try:
            for candidate in list(self.candidates.ordered_statuses()):
                found = _edited(candidate, status_id, status)
                if found is None:
                    continue
                self.candidates.upsert(
                    found, 'stream', visible_ids=self.visible_ids)
                changed = True
        finally:
            self.candidates.cap = cap
        # A refresh in flight may have fetched the post with a stale
        # payload even though no candidate matched here, so its replay must
        # see the edit (N17).
        if changed or self._journal_floor() is not None:
            self._journal_add('edit', status)
        return changed

    def candidate_payloads(self, status_id):
        """The pool's payloads that show *status_id*, by wrapper id (N5);
        each is installed in the pool so a row and its candidate are one
        object (see ``feedchefrefreshjournal.canonical``)."""
        return canonical(self.candidates, status_id, self.visible_ids)

    def forget_candidate(self, status_id):
        """Drop a deleted post from the pool: the wrapper itself and any
        boost candidate that showed it, and journal it even when the pool
        held nothing (a refresh may have fetched it: N4). Returns whether
        one was removed."""
        target = str(status_id or '')
        if not target:
            return False
        removed = self.candidates.discard(target)
        for candidate in list(self.candidates.ordered_statuses()):
            inner = candidate.get('reblog') or {}
            if str(inner.get('id') or '') == target:
                removed = self.candidates.discard(candidate.get('id')) \
                    or removed
        self._journal_add('delete', target)
        return removed

    def _ingest_candidates(self, result):
        """Keep every raw post the page's sources returned (D1).

        The cap is lifted while the batch is added, so every row enters
        before anything is cut; the trim then evicts hidden candidates
        oldest-first, never the visible or shown rows. Protected rows alone
        past the cap stay in memory (visible-only overflow)."""
        batches = [(getattr(result, name, None), origin)
                   for name, origin in (('scope_items', 'scope'),
                                        ('hashtag_posts', 'hashtag'),
                                        ('more_like_this', 'focus'))]
        extra = sum(len(batch or ()) for batch, _origin in batches)
        cap = min(self.candidates.cap, candmod.DEFAULT_CAP)
        self.candidates.cap = len(self.candidates) + max(1, extra)
        try:
            for batch, origin in batches:
                if not batch:
                    continue
                try:
                    self.candidates.extend(batch, origin)
                except candmod.CandidateError:
                    _log.debug('feedchef: a %s post is not a candidate',
                               origin)
            protected = set(self.visible_ids) | _wrapper_ids(
                getattr(result, 'items', None))
            self.candidates.trim(cap, protected)
        finally:
            self.candidates.cap = cap

    def _overflow_cap(self, extra=1):
        """The cap to restore after a lifted ingest; a visible post is never
        cut for the disk cache, and the next recomposition commits the fixed
        ``candidates.DEFAULT_CAP``."""
        cap = self.candidates.cap
        if len(self.candidates) <= cap:
            return cap
        self.candidates.cap = len(self.candidates) + max(1, extra)
        return cap

    # The peak journal for a merged Smart New Posts peek

    def journal_peek(self, items):
        """Record a merged peek as live inserts a refresh can replay."""
        self._journal_add('peek', items=list(items))
