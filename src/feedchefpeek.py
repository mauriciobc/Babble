# SPDX-License-Identifier: GPL-3.0-or-later
"""Smart New Posts on a recipe's timeline (Java section 12).

Two halves, one for each side of the page:

* ``SourcePeek`` is what ``FeedChefSource`` adds: the cache of scores, the
  peek (a cook of page one on the engine worker, with the person and server
  counts of the whole cook session, so the caps keep holding across the
  merged list) and the bookkeeping that keeps a held peek honest.
* ``PeekController`` is what ``FeedChefTimelinePage`` adds (a controller the
  page owns, not a mixin): a timer that exists only
  while a recipe page is on screen with Feed Chef on, the pill, and the
  merge into the top of the list.

The decisions (when the pill is worth showing, how the window is ordered,
what the merge must keep) are in ``feedchef.smartmerge``, which has no
widget. A peek costs one request to the recipe's scope every
``PEEK_INTERVAL_S`` seconds for each open recipe page, and none while the
window is hidden, the system saves power or the connection is metered.
"""

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from itertools import islice
from typing import Any

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw

from . import appsettings, feedback, sysstate
from .feedchefcontroller import PageController, guarded
from .feedchef import candidates as candmod
from .feedchef import smartmerge
from .feedchefrefreshjournal import canonical_items
from .feedchef.smartmerge import (PEEK_INTERVAL_S,
                                  PEEK_PAGE_BASE, ScoreCache)
from .i18n import ngettext
from .statusrun import StatusRunRow
from .weakconnect import connect_weak, weak_method

_log = logging.getLogger(__name__)

# Rows read for the viewport statistics when the list has not been laid out
# yet (no row reports being on screen): the top of the list.
UNLAID_ROWS = 5


@dataclass
class PeekResult:
    """What a peek found, held until the reader asks for it or it goes
    stale."""

    items: list
    scores: dict
    relevance: dict
    counts: dict
    servers: dict
    fire_ids: set
    logger: Any
    rev: int
    order: list = field(default_factory=list)
    # Age-free quality (E·T·sent) and the content's created epoch. Empty
    # quality means the cook only published a final score: that number is
    # kept as-is and is not faded a second time.
    quality: dict = field(default_factory=dict)
    created: dict = field(default_factory=dict)


class SourcePeek:
    """The peeking half of ``FeedChefSource`` (a mixin)."""

    def _peek_init(self):
        # The ids of the posts in the list: their scores are never evicted
        # (the LRU only forgets posts no longer shown).
        self.shown = set()
        self.scores = ScoreCache(keep=self.shown.__contains__)
        # Bumped whenever the counts of the cook session change; a peek
        # made against another revision no longer fits the list.
        self._rev = 0
        self._peek_token = None
        self._peek_serial = 0
        self.peeked = None
        # The ids the reader has put on top with Smart New Posts: a
        # window emission may keep those rows, but no other row it left
        # out (one the cook deliberately dropped) may be brought back.
        self.merged_peek_ids: set[str] = set()
        # Called with the PeekResult when one is held, None when the held
        # one is gone; set by the page with a weak method.
        self.peek_listener = None

    def cache_page(self, result):
        """Remember the age-free quality of every post a page shows."""
        meta = result.kitchen_meta or {}
        self._remember(
            result.items, result.score_map,
            meta.get('relevance_scores') or {},
            meta.get('quality') or {}, meta.get('created') or {})

    def _remember(self, items, scores, relevance, quality=None,
                  created=None):
        quality = quality or {}
        created = created or {}
        decay = smartmerge.fresh_decay(
            getattr(self, '_session_recipe', None) or self.recipe)
        for status in items:
            sid = str(status.get('id') or '')
            self.shown.add(sid)
            if sid in quality:
                self.scores.put(sid, quality[sid], created.get(sid),
                                relevance.get(sid), decay)
            elif sid in scores:
                # No age-free quality was published: the number is already
                # the final score, so it must not be faded again.
                self.scores.put(sid, scores[sid], None, relevance.get(sid))

    def _peek_forget(self, notify=True):
        """Drop what is held and what is out; its log is deleted."""
        self._peek_token = None
        self._peek_drop()
        if notify and self.peek_listener is not None:
            self.peek_listener(None)

    def _peek_drop(self):
        held, self.peeked = self.peeked, None
        if held is not None:
            self._discard(held.logger)

    def invalidate_peek(self):
        """Drop what is held and what is out: a recomposition replaces the
        list they were measured against."""
        self._peek_forget()

    def _background(self, work):
        """Run *work* off the main thread: on the engine's worker, or, when
        the engine is gone, on a short-lived thread (never skipped)."""
        run = getattr(self.engine, 'run_background', None)
        try:
            if run is None:
                raise RuntimeError('no worker')
            run(work)
        except RuntimeError:
            threading.Thread(target=work, daemon=True).start()

    def _discard(self, logger):
        if logger is not None:
            self._background(logger.discard)

    def peek(self, shown_ids):
        """Cook page one again on the engine worker, leaving out
        *shown_ids*. False when there is nothing to peek at yet or a
        cook is out."""
        if self.busy or not self._cook_id:
            return False
        self.ensure_preload()
        token = self._peek_token = object()
        self._peek_serial += 1
        # The recipe the page on screen was cooked from (an experiment's
        # arm, not necessarily the reader's), and never a variant tag.
        self.engine.process_feed(
            getattr(self, '_session_recipe', None) or self.recipe,
            count=self.peek_count,
            on_done=partial(self._on_peek_done, token, self._rev),
            on_error=partial(self._on_peek_error, token),
            author_counts=dict(self._author_counts), hide=self.peek_hide,
            cook_id=self._cook_id,
            page_index=PEEK_PAGE_BASE + self._peek_serial,
            instance_counts=dict(self._instance_counts),
            peek=True, exclude=frozenset(shown_ids))
        return True

    def _on_peek_error(self, token, error):
        if token is self._peek_token:
            self._peek_token = None
            _log.debug('feedchef: a peek failed: %s', error)

    def _on_peek_done(self, token, rev, result):
        if token is not self._peek_token:
            self._discard(result.logger)
            return
        self._peek_token = None
        if rev != self._rev or not result.items:
            # The session moved on, or there is nothing new: what was
            # held is not worth the reader's attention any more either.
            self._discard(result.logger)
            self._peek_forget()
            return
        self._peek_drop()
        meta = result.kitchen_meta or {}
        relevance = meta.get('relevance_scores') or {}
        self.peeked = PeekResult(
            items=list(result.items), scores=dict(result.score_map),
            relevance=dict(relevance),
            counts=dict(result.author_counts or {}),
            servers=dict(getattr(result, 'instance_counts', None) or {}),
            fire_ids=set((meta.get('fire') or {}).get('ids') or ()),
            logger=result.logger, rev=rev,
            order=[str(s.get('id') or '') for s in result.items],
            quality=dict(meta.get('quality') or {}),
            created=dict(meta.get('created') or {}))
        if self.peek_listener is not None:
            self.peek_listener(self.peeked)

    def take_peek(self):
        """The held peek, if it still fits the list; it stays held until
        ``commit_merge`` (a merge that is refused leaves it for
        ``refuse_peek``)."""
        held = self.peeked
        if held is not None and held.rev != self._rev:
            self._peek_forget()
            return None
        return held

    def refuse_peek(self):
        self._peek_forget()

    def canonical_peek(self, held):
        """Ingest the peek's posts now and take the pool's objects back
        (N13): the rows the page inserts from them and their candidates are
        the same objects, before any viewer state is made on a row."""
        if held is None or not held.items:
            return held
        cap = min(self.candidates.cap, candmod.DEFAULT_CAP)
        self.candidates.cap = len(self.candidates) + len(held.items)
        try:
            self.candidates.extend(held.items, 'peek')
        except candmod.CandidateError:
            _log.debug('feedchef: a peeked post is not a candidate')
        finally:
            self.candidates.cap = cap
        held.items = canonical_items(self.candidates, held.items,
                                     self.visible_ids)
        return held

    def commit_merge(self, held, merge):
        """The reader has the peek's posts: its counts are the cook
        session's now, its scores are cached, its rows are candidates
        (finding F2b: a merged row must enter the pool before a refresh can
        evict or forget it), its page is a page of the cook (outcome
        'shown') and its file says so."""
        self.peeked = None
        inserted = {str(value) for value in merge.get('inserted') or ()}
        self.merged_peek_ids.update(inserted)
        self._rev += 1
        self._author_counts = dict(held.counts)
        self._instance_counts = dict(held.servers)
        self.fire_ids.update(held.fire_ids)
        if held.items:
            # Lifted for the ingest, so every inserted row enters before
            # anything is cut; then hidden candidates are trimmed back to
            # the fixed cap, never the inserted rows or the visible ones
            # (finding F2b, the same bound as an older page).
            cap = min(self.candidates.cap, candmod.DEFAULT_CAP)
            self.candidates.cap = len(self.candidates) + len(held.items)
            try:
                self.candidates.extend(held.items, 'peek')
            except candmod.CandidateError:
                _log.debug('feedchef: a peeked post is not a candidate')
            finally:
                self.candidates.cap = cap
            protect = set(self.visible_ids) | inserted | {
                str(status.get('id') or '') for status in held.items}
            self.candidates.trim(cap, protect)
            self.journal_peek(held.items)
        self._remember(held.items, held.scores, held.relevance,
                       held.quality, held.created)
        logger = held.logger
        if logger is not None and logger.record is not None \
                and logger.mark_shown(merge, write=False):
            self._audits = (self._audits + [logger.record])[
                -self.audit_keep:]
            # Copies made here: the worker never sees the record change.
            self._background(logger.writer())


def paused_by(widget):
    """Why a peek must wait, or '': 'hidden' (the page is not on screen
    or its window is hidden), 'covered' (another page of its navigation
    view is the visible one), 'power-saver' or 'metered'."""
    root = widget.get_root()
    if not widget.get_mapped() or (
            root is not None and hasattr(root, 'get_visible')
            and not root.get_visible()):
        return 'hidden'
    nav_page = widget.get_ancestor(Adw.NavigationPage)
    view = (nav_page.get_ancestor(Adw.NavigationView)
            if nav_page is not None else None)
    if view is not None and view.get_visible_page() is not nav_page:
        return 'covered'
    monitor = sysstate.monitor()
    if monitor.get_property('power-saver'):
        return 'power-saver'
    if monitor.get_property('metered'):
        return 'metered'
    return ''


def _visible_rows(widget):
    """Every row shell (``StatusRunRow``) under *widget*, on screen or
    not; the caller keeps the ones that are mapped and inside the
    viewport."""
    found = []
    stack = [widget.get_first_child()]
    while stack:
        node = stack.pop()
        while node is not None:
            if isinstance(node, StatusRunRow):
                found.append(node)
            else:
                stack.append(node.get_first_child())
            node = node.get_next_sibling()
    return found


def _id_of(item):
    return str((getattr(item, 'raw', None) or {}).get('id'))


def _peek_quality(held, status) -> float:
    """Age-free quality of a peeked post. A cook that only published a
    final score contributes that number (it is not faded again)."""
    sid = str(status.get('id') or '')
    if sid in held.quality:
        return held.quality[sid]
    return held.scores.get(sid, 0.0)


class PeekController(PageController):
    """The peeking half of ``FeedChefTimelinePage``, as a controller: it
    reads the page only through the page's public attributes (``source``,
    ``model``, ``recipe``, the pill) and the narrow accessors the page
    names for it (``scope_closed``, ``is_loading``, ``polling``,
    ``viewport``, ``set_pill_count``)."""

    def __init__(self, page):
        super().__init__(page)
        self._view = None
        page.source.peek_listener = weak_method(self.on_peek_result)
        connect_weak(page, 'map', self.sync)
        connect_weak(page, 'unmap', self.sync)
        monitor = sysstate.monitor()
        connect_weak(monitor, 'notify::power-saver', self.sync)
        connect_weak(monitor, 'notify::metered', self.sync)
        connect_weak(appsettings.settings(), 'changed::feed-chef-enabled',
                     self.sync)

    def _watch_view(self, page):
        """Follow which page of the navigation view is the visible one:
        a page pushed over this one covers it, and a covered page does
        not peek."""
        nav_page = page.get_ancestor(Adw.NavigationPage)
        view = (nav_page.get_ancestor(Adw.NavigationView)
                if nav_page is not None else None)
        if view is None or (self._view is not None
                            and self._view() is view):
            return
        self._view = view.weak_ref()
        connect_weak(view, 'notify::visible-page', self.sync)

    @guarded
    def sync(self, *_args):
        """The peek timer exists only while this recipe page is the one
        on screen, Feed Chef is on and nothing asks the page to wait; it
        is the poll timer of ``TimelinePage``, which ``on_auto_refresh``
        turns into a peek."""
        page = self.owner
        self._watch_view(page)
        wanted = (not page.scope_closed and not paused_by(page)
                  and appsettings.settings().get_boolean(
                      'feed-chef-enabled'))
        interval = PEEK_INTERVAL_S if wanted else 0
        if interval and page.polling:
            return
        page.set_auto_refresh_interval(interval)

    @guarded
    def on_auto_refresh(self):
        """A tick: peek at page one, unless the page is busy."""
        page = self.owner
        client = getattr(page, 'client', None)
        enabled = appsettings.settings().get_boolean('feed-chef-enabled')
        if page.scope_closed or not enabled or page.is_loading() \
                or paused_by(page) \
                or (client is not None and client.rate_limited()):
            return
        page.source.peek(self._shown_ids(page))

    @staticmethod
    def _shown_ids(page):
        return set().union(*(item.ids() for item in page.model))

    @guarded
    def visible_quality(self):
        """Age-free quality of the posts on screen that have one (the top
        rows when the list has not been laid out). Freshness is not part
        of the comparison: a new post is newer by construction."""
        page = self.owner
        scrolled = page.viewport
        height = scrolled.get_height()
        seen = []
        for row in _visible_rows(page.list_view):
            run = getattr(row, '_run', None)
            if run is None or not row.get_mapped():
                continue
            ok, bounds = row.compute_bounds(scrolled)
            if ok and bounds.get_y() < height \
                    and bounds.get_y() + bounds.get_height() > 0:
                seen.extend(run.items)
        if not seen:
            seen = list(islice(page.model, UNLAID_ROWS))
        cache = page.source.scores
        scores = [cache.get(_id_of(item)) for item in seen]
        return [score for score in scores if score is not None]

    @guarded
    def on_peek_result(self, held):
        """A peek landed (or the held one is gone): the pill is shown
        only when a new post's age-free quality is strictly above the
        90th percentile of the posts on screen; otherwise the result
        waits silently. A peek with nothing the list would take is
        dropped."""
        page = self.owner
        if getattr(page, 'has_window_pending', False):
            # A held window emission owns the pill; a peek result must
            # not reset or relabel it (nor hide its posts).
            return
        page.set_pill_count(0)
        if held is None:
            page.new_posts_revealer.set_reveal_child(False)
            return
        fresh = page.model.unseen(held.items)
        if not fresh:
            page.source.refuse_peek()
            return
        worth = smartmerge.worth_interrupting(
            self.visible_quality(),
            [_peek_quality(held, status) for status in fresh])
        if worth:
            self.show_new_pill(len(fresh))
        else:
            page.new_posts_revealer.set_reveal_child(False)

    @guarded
    def show_new_pill(self, count):
        """The pill of a peek, with its own label (the base pill counts
        posts that arrived, not posts worth seeing), announced as it
        reads."""
        page = self.owner
        page.set_pill_count(count)
        # Translators: the label of the pill on a recipe's timeline when
        # new posts that score well arrived; %d is how many.
        label = ngettext('%d New Post Worth Seeing',
                         '%d New Posts Worth Seeing', count) % count
        page.new_pill.set_label(label)
        page.new_posts_revealer.set_reveal_child(True)
        feedback.announce(page, label)

    @guarded
    def invalidate(self):
        """A refresh started: a held peek belongs to the list it replaces,
        and the pill that announced it goes with it."""
        page = self.owner
        page.source.invalidate_peek()
        page.set_pill_count(0)
        page.new_posts_revealer.set_reveal_child(False)

    @guarded
    def insert_peeked(self):
        """Put the held peek's posts on top and order the first
        ``RERANK_WINDOW_SIZE`` posts again by cached score, announcing only
        the spans that changed. A merge that breaks a promise of the list,
        or whose window has a post with no score, is refused."""
        page = self.owner
        held = page.source.take_peek()
        if held is None:
            return
        model, recipe, cache = page.model, page.recipe, page.source.scores
        fresh = model.unseen(held.items)
        # One clock for the put, the order, the check and the record.
        now = datetime.now(timezone.utc)
        decay = smartmerge.fresh_decay(recipe)
        for status in fresh:
            sid = str(status.get('id') or '')
            if sid in held.quality:
                cache.put(sid, held.quality[sid], held.created.get(sid),
                          held.relevance.get(sid), decay)
            elif sid in held.scores:
                cache.put(sid, held.scores[sid], None,
                          held.relevance.get(sid))
        current = [item.raw for item in model]
        proposed = smartmerge.merge_head(
            recipe, current, fresh, cache, now=now)
        before = [str(s.get('id')) for s in current]
        after = [str(s.get('id')) for s in proposed]
        inserted = [str(s.get('id')) for s in fresh]
        statuses = {str(s.get('id')): s for s in [*current, *fresh]}
        broken = smartmerge.merge_violations(
            recipe, before=before, inserted=inserted, after=after,
            peek_order=held.order, statuses=statuses, cache=cache, now=now)
        if not fresh or broken or not model.plain(fresh):
            _log.warning('feedchef: merge refused (%s)',
                         ', '.join(broken) or 'nothing new, or grouped')
            page.source.refuse_peek()
            return
        # The accepted merge's rows are the pool's own payloads (N13), so
        # engaging or translating one is the pool's and survives a refresh.
        held = page.source.canonical_peek(held)
        canonical = {str(s.get('id') or ''): s for s in held.items}
        fresh = [canonical.get(str(s.get('id') or ''), s) for s in fresh]
        rank = {sid: i for i, sid in enumerate(after)}
        model.merge_head(
            fresh, lambda items: sorted(
                items, key=lambda item: rank.get(_id_of(item), len(rank))),
            smartmerge.RERANK_WINDOW_SIZE)
        page.source.commit_merge(held, smartmerge.merge_record(
            recipe, inserted=inserted, after=after, statuses=statuses,
            cache=cache, now=now))
        page.note_visible()
        # The merged list is what the reader has now: remember it.
        page.cache.schedule()
