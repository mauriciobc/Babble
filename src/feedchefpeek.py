# SPDX-License-Identifier: GPL-3.0-or-later
"""Smart New Posts on a recipe's timeline (Java section 12).

Two halves, one for each side of the page:

* ``PeekSession`` is what ``FeedChefSource`` owns, as ``source.peek_session``:
  the cache of scores, the peek (a cook of page one on the engine worker,
  with the person and server counts of the whole cook session, so the caps
  keep holding across the merged list) and the bookkeeping that keeps a
  held peek honest.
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
import weakref
from dataclasses import dataclass, field
from functools import partial
from typing import Any

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw  # noqa: E402

from . import appsettings, feedback, sysstate  # noqa: E402
from .feedchefcontroller import PageController, guarded  # noqa: E402
from .feedchef import smartmerge  # noqa: E402
from .feedchef.smartmerge import (PEEK_INTERVAL_S,  # noqa: E402
                                  PEEK_PAGE_BASE, ScoreCache)
from .i18n import ngettext  # noqa: E402
from .statusrun import StatusRunRow  # noqa: E402
from .weakconnect import connect_weak, weak_method  # noqa: E402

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


class PeekSession:
    """The peek state of one ``FeedChefSource``: what the source owns as
    ``source.peek_session``. It holds the source weakly (the source holds
    it), and reaches the source only through the accessors the source names
    for it (``engine``, ``cooking``, ``cook_id``, ``session_recipe``,
    ``author_counts()``, ``instance_counts()``, ``adopt_merge()``,
    ``keep_audit()``)."""

    def __init__(self, source):
        self._source = weakref.ref(source)
        # The ids of the posts in the list: their scores are never evicted
        # (the LRU only forgets posts no longer shown).
        self.shown = set()
        self.scores = ScoreCache(keep=self.shown.__contains__)
        # Bumped whenever the counts of the cook session change; a peek
        # made against another revision no longer fits the list.
        self._rev = 0
        self._token = None
        self._serial = 0
        self.peeked = None
        # Called with the PeekResult when one is held, None when the held
        # one is gone; set by the page with a weak method.
        self.listener = None

    @property
    def busy(self):
        """A cook or a peek is out: another would supersede it."""
        source = self._source()
        return (source is not None and source.cooking) \
            or self._token is not None

    def cache_page(self, result):
        """Remember the final score of every post a page shows."""
        relevance = (result.kitchen_meta or {}).get('relevance_scores') or {}
        for status in result.items:
            sid = str(status.get('id') or '')
            self.shown.add(sid)
            if sid in result.score_map:
                self.scores.put(sid, result.score_map[sid],
                                relevance.get(sid))

    def reset(self):
        """A new cook session starts: nothing is shown or scored yet."""
        self.scores.clear()
        self.shown.clear()
        self._serial = 0

    def bump(self):
        """The counts of the cook session moved: a peek made against the
        old ones is stale, and what is held goes."""
        self._rev += 1
        self.drop()
        if self.listener is not None:
            self.listener(None)

    def supersede(self):
        """A cook is starting, or the source is closing: a peek in flight
        is no longer wanted (one engine, one worker)."""
        self._token = None

    def forget(self, notify=True):
        """Drop what is held and what is out; its log is deleted."""
        self._token = None
        self.drop()
        if notify and self.listener is not None:
            self.listener(None)

    def drop(self):
        held, self.peeked = self.peeked, None
        if held is not None:
            self._discard(held.logger)

    def _background(self, work):
        """Run *work* off the main thread: on the engine's worker, or, when
        the engine is gone, on a short-lived thread (never skipped)."""
        source = self._source()
        engine = source.engine if source is not None else None
        run = getattr(engine, 'run_background', None)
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
        source = self._source()
        if source is None or self.busy or not source.cook_id:
            return False
        token = self._token = object()
        self._serial += 1
        # The recipe the page on screen was cooked from (an experiment's
        # arm, not necessarily the reader's), and never a variant tag.
        source.engine.process_feed(
            source.session_recipe,
            count=source.peek_count,
            on_done=partial(self._on_peek_done, token, self._rev),
            on_error=partial(self._on_peek_error, token),
            author_counts=source.author_counts(), hide=source.peek_hide,
            cook_id=source.cook_id,
            page_index=PEEK_PAGE_BASE + self._serial,
            instance_counts=source.instance_counts(),
            peek=True, exclude=frozenset(shown_ids))
        return True

    def _on_peek_error(self, token, error):
        if token is self._token:
            self._token = None
            _log.debug('feedchef: a peek failed: %s', error)

    def _on_peek_done(self, token, rev, result):
        if token is not self._token:
            self._discard(result.logger)
            return
        self._token = None
        if rev != self._rev or not result.items:
            # The session moved on, or there is nothing new: what was
            # held is not worth the reader's attention any more either.
            self._discard(result.logger)
            self.drop()
            if self.listener is not None:
                self.listener(None)
            return
        self.drop()
        relevance = (result.kitchen_meta or {}).get('relevance_scores') or {}
        self.peeked = PeekResult(
            items=list(result.items), scores=dict(result.score_map),
            relevance=dict(relevance),
            counts=dict(result.author_counts or {}),
            servers=dict(getattr(result, 'instance_counts', None) or {}),
            fire_ids=set((result.kitchen_meta.get('fire') or {}).get(
                'ids') or ()),
            logger=result.logger, rev=rev,
            order=[str(s.get('id') or '') for s in result.items])
        if self.listener is not None:
            self.listener(self.peeked)

    def take_peek(self):
        """The held peek, if it still fits the list; it stays held until
        ``commit_merge`` (a merge that is refused leaves it for
        ``refuse_peek``)."""
        held = self.peeked
        if held is not None and held.rev != self._rev:
            self.forget()
            return None
        return held

    def refuse_peek(self):
        self.forget()

    def commit_merge(self, held, merge):
        """The reader has the peek's posts: its counts are the cook
        session's now, its scores are cached, its page is a page of the
        cook (outcome 'shown') and its file says so."""
        self.peeked = None
        self._rev += 1
        self._source().adopt_merge(held.counts, held.servers, held.fire_ids)
        for status in held.items:
            sid = str(status.get('id') or '')
            self.shown.add(sid)
            if sid in held.scores:
                self.scores.put(sid, held.scores[sid],
                                held.relevance.get(sid))
        logger = held.logger
        if logger is not None and logger.record is not None \
                and logger.mark_shown(merge, write=False):
            self._source().keep_audit(logger.record)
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


class PeekController(PageController):
    """The peeking half of ``FeedChefTimelinePage``, as a controller: it
    reads the page only through the page's public attributes (``source``,
    ``model``, ``recipe``, the pill) and the narrow accessors the page
    names for it (``scope_closed``, ``is_loading``, ``polling``,
    ``viewport``, ``set_pill_count``)."""

    def __init__(self, page):
        super().__init__(page)
        self._view = None
        page.source.peek_session.listener = weak_method(self.on_peek_result)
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
        page.source.peek_session.peek(self._shown_ids(page))

    @staticmethod
    def _shown_ids(page):
        ids = set()
        for position in range(page.model.get_n_items()):
            ids |= page.model.get_item(position).ids()
        return ids

    @guarded
    def visible_scores(self):
        """Cached scores of the posts on screen that have one (the top
        rows when the list has not been laid out)."""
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
            seen = [page.model.get_item(position) for position in range(
                min(UNLAID_ROWS, page.model.get_n_items()))]
        cache = page.source.peek_session.scores
        scores = [cache.get(_id_of(item)) for item in seen]
        return [score for score in scores if score is not None]

    @guarded
    def on_peek_result(self, held):
        """A peek landed (or the held one is gone): the pill is shown
        only when a new post scores above the viewport's mean plus one
        standard deviation; otherwise the result waits silently. A peek
        with nothing the list would take is dropped."""
        page = self.owner
        page.set_pill_count(0)
        if held is None:
            page.new_posts_revealer.set_reveal_child(False)
            return
        fresh = page.model.unseen(held.items)
        if not fresh:
            page.source.peek_session.refuse_peek()
            return
        worth = smartmerge.worth_interrupting(
            self.visible_scores(), [held.scores.get(
                str(s.get('id') or ''), 0.0) for s in fresh])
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
    def insert_peeked(self):
        """Put the held peek's posts on top and order the first
        ``RERANK_WINDOW_SIZE`` posts again by cached score, announcing only
        the spans that changed. A merge that breaks a promise of the list,
        or whose window has a post with no score, is refused."""
        page = self.owner
        held = page.source.peek_session.take_peek()
        if held is None:
            return
        model, recipe = page.model, page.recipe
        cache = page.source.peek_session.scores
        fresh = model.unseen(held.items)
        for status in fresh:
            sid = str(status.get('id') or '')
            if sid in held.scores:
                cache.put(sid, held.scores[sid], held.relevance.get(sid))
        current = [model.get_item(i).raw
                   for i in range(model.get_n_items())]
        proposed = smartmerge.merge_head(recipe, current, fresh, cache)
        before = [str(s.get('id')) for s in current]
        after = [str(s.get('id')) for s in proposed]
        inserted = [str(s.get('id')) for s in fresh]
        statuses = {str(s.get('id')): s for s in [*current, *fresh]}
        broken = smartmerge.merge_violations(
            recipe, before=before, inserted=inserted, after=after,
            peek_order=held.order, statuses=statuses, cache=cache)
        if not fresh or broken or not model.plain(fresh):
            _log.warning('feedchef: merge refused (%s)',
                         ', '.join(broken) or 'nothing new, or grouped')
            page.source.peek_session.refuse_peek()
            return
        rank = {sid: i for i, sid in enumerate(after)}
        model.merge_head(
            fresh, lambda items: sorted(
                items, key=lambda item: rank.get(_id_of(item), len(rank))),
            smartmerge.RERANK_WINDOW_SIZE)
        page.source.peek_session.commit_merge(held, smartmerge.merge_record(
            recipe, inserted=inserted, after=after, statuses=statuses,
            cache=cache))
