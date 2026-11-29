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

A refresh may keep more candidates in memory than the disk cache's cap: a
post the reader can see is never evicted for the disk (maintainer,
2026-11-29), and ``snapshot_candidate_state`` tells the cache controller to
skip persistence while that overflow holds.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from gi.repository import Gio, GLib, GObject

from .. import filterrules
from .. import postcache
from . import candidates as candmod
from .stages import CookMode

_log = logging.getLogger('babble.feedchef')

# Posts asked of the engine for one page.
COOK_COUNT = 40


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
    ids on screen when a recomposition began (D6's protected set)."""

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
    handler: int = 0
    done: bool = False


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
    (plan §8.1). A repeated visible id keeps its first entry. Returns
    ``(entries, visible_count)``; the pool validates every entry."""
    entries, seen = [], set()
    for status in visible_statuses or ():
        if not isinstance(status, dict) or not str(status.get('id') or ''):
            raise candmod.CandidateError(
                'a visible post in the snapshot needs a status and an id')
        wrapper = str(status['id'])
        if wrapper not in seen:
            entries.append({'status': status, 'origins': ['cache']})
            seen.add(wrapper)
    visible_count = len(entries)
    for entry in hidden:
        status = entry.get('status') if isinstance(entry, dict) else None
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

    # Snapshot and restore

    def snapshot_candidate_state(self, visible_ids=None) -> dict[str, Any]:
        """The candidate part of ``FeedChefSource.snapshot_state``.

        *visible_ids* are the wrapper ids on screen; without it the source
        uses the last set it was told, falling back to every id it showed
        (a candidate already in the snapshot's ``posts`` is not written
        twice, plan §8.1). ``candidate_count`` and ``overflow`` say whether
        the pool is past ``postcache.MAX_POSTS``: a refresh keeps old
        visible posts past it on purpose, so the cache controller must skip
        persistence while ``overflow`` is true, never cut the pool."""
        if visible_ids is None:
            visible_ids = self.visible_ids or self.shown
        count = len(self.candidates)
        return {
            'newest_scope_id': self.newest_scope_id,
            'hidden_candidates': self.candidates.hidden_snapshot(visible_ids),
            'candidate_count': count,
            'overflow': count > postcache.MAX_POSTS,
        }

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
        entries, visible_count = _candidate_entries(
            visible_statuses, hidden)
        cap = min(self.candidates.cap, candmod.DEFAULT_CAP)
        pool = candmod.CandidatePool(cap=cap)
        pool.restore(_fit_candidates(entries, visible_count, cap))
        self.candidates = pool
        self.newest_scope_id = None if newest is None else str(newest)
        self.visible_ids = _wrapper_ids(visible_statuses)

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
        the one the page may still change."""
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
            0, {}, recipe, tag, visible)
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
        self._window_token = None
        self._window_running = False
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
                **({'variant': tag} if tag else {}))
        except Exception as error:
            self._on_error(cook, error)
        return cook

    def _on_recomposed(self, cook, refresh_result):
        """A recomposition landed: commit it, or drop it when it is no
        longer the request the source is waiting for.

        Everything below is one transaction: the candidate pool, the
        newer-than mark, the older cursor and ``has_more`` (carried through
        unchanged), the counts, the audit records, scores and Hot badges,
        and the session recipe all come from the full result. A refresh
        that failed, was cancelled, or was superseded never reaches here
        with a current cook, so none of it is touched."""
        if cook.done or cook is not self._active:
            return
        if cook.cancellable is not None and cook.cancellable.is_cancelled():
            self._settle(cook)
            self._active = None
            cook.task.return_error_if_cancelled()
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
        self.window_facts = None
        self._absorb_result(result, ingest=False)
        self.stalled = bool(not result.items and self._has_more)
        if cook.tag and self.variant_listener is not None:
            self.variant_listener(cook.tag,
                                  getattr(result.logger, 'record', None))
        self._settle(cook)
        self._active = None
        cook.task.return_value(_batch(list(result.items)))

    # Streams and cook pages keep the pool honest

    def remember_candidate(self, status, origin='stream'):
        """Keep a post that arrived outside a cook (a streamed insert) as a
        candidate, so a later refresh still ranks it."""
        if not isinstance(status, dict):
            return
        cap = self._overflow_cap()
        try:
            self.candidates.upsert(status, origin,
                                   visible_ids=self.visible_ids)
        except candmod.CandidateError:
            _log.debug('feedchef: a streamed post is not a candidate')
        finally:
            self.candidates.cap = cap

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
            for candidate in self.candidates.ordered_statuses():
                wrapper = str(candidate.get('id') or '')
                if wrapper == status_id:
                    self.candidates.upsert(
                        status, 'stream', visible_ids=self.visible_ids)
                    changed = True
                    continue
                inner = candidate.get('reblog') or {}
                if str(inner.get('id') or '') != status_id \
                        or status.get('reblog'):
                    continue
                updated = dict(candidate, reblog=dict(inner, **status))
                self.candidates.upsert(
                    updated, 'stream', visible_ids=self.visible_ids)
                changed = True
        finally:
            self.candidates.cap = cap
        return changed

    def forget_candidate(self, status_id):
        """Drop a deleted post from the pool: the wrapper itself and any
        boost candidate that showed it. Returns whether one was removed."""
        target = str(status_id or '')
        if not target:
            return False
        removed = self.candidates.discard(target)
        for candidate in self.candidates.ordered_statuses():
            inner = candidate.get('reblog') or {}
            if str(inner.get('id') or '') == target:
                removed = self.candidates.discard(candidate.get('id')) \
                    or removed
        return removed

    def _ingest_candidates(self, result):
        """Keep every raw post the page's sources returned (D1), whatever
        the diet, the kitchen or the guard then did with it. A malformed
        payload is dropped: the shown page is not worth an error."""
        batches = [(getattr(result, name, None), origin)
                   for name, origin in (('scope_items', 'scope'),
                                        ('hashtag_posts', 'hashtag'),
                                        ('more_like_this', 'focus'))]
        extra = sum(len(batch or ()) for batch, _origin in batches)
        cap = self._overflow_cap(extra)
        try:
            for batch, origin in batches:
                if not batch:
                    continue
                try:
                    self.candidates.extend(
                        batch, origin, visible_ids=self.visible_ids)
                except candmod.CandidateError:
                    _log.debug('feedchef: a %s post is not a candidate',
                               origin)
        finally:
            self.candidates.cap = cap

    def _overflow_cap(self, extra=1):
        """The cap to restore after an ingest, having lifted it so an
        already over-cap pool takes *extra* more candidates without evicting
        a visible post.

        A refresh may keep more candidates than the pool's cap on purpose:
        the posts the reader can see are never cut for the disk cache
        (maintainer, 2026-11-29). The lift is local to the mutation; the
        pool's own cap (which the next recomposition sets from the engine's
        working pool) is left as it was."""
        cap = self.candidates.cap
        if len(self.candidates) <= cap:
            return cap
        self.candidates.cap = len(self.candidates) + max(1, extra)
        return cap
