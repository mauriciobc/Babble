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
from functools import partial
from itertools import islice
from typing import Any

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw  # noqa: E402

from . import appsettings, feedback, sysstate  # noqa: E402
from .feedchefcontroller import PageController, guarded  # noqa: E402
from .feedchef import kitchen as kitchenmod  # noqa: E402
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
    # A refresh in place (the reader asked): the rescoring pass over the
    # posts on screen and these ones, ``(scores, relevance or None, fire
    # ids)``, the fresh counts of the posts on screen by id, how many posts
    # of the scope's page were already on screen, and the heat step the
    # page fell back to. None / empty for a peek of the timer's older kind.
    rescored: Any = None
    fresh_counts: dict = field(default_factory=dict)
    overlap: int = 0
    gap: bool = False
    manual: bool = False
    fallback: Any = None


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
        # The ids the reader has put on top with Smart New Posts (kept in
        # the cache's snapshot; a window emission never removes a row).
        self.merged_peek_ids: set[str] = set()
        # Called with the PeekResult when one is held, None when the held
        # one is gone; set by the page with a weak method.
        self.peek_listener = None
        # Called with ('error', error) or ('dropped', 'stale' | 'empty')
        # when a manual peek (a refresh in place) ends with nothing held;
        # set by the page with a weak method.
        self.refresh_listener = None
        # Whether the peek in flight is a refresh the reader asked for.
        self._peek_manual = False

    def cache_page(self, result):
        """Remember the final score of every post a page shows."""
        self._remember(
            result.items, result.score_map,
            (result.kitchen_meta or {}).get('relevance_scores') or {})

    def _remember(self, items, scores, relevance):
        for status in items:
            sid = str(status.get('id') or '')
            self.shown.add(sid)
            if sid in scores:
                self.scores.put(sid, scores[sid], relevance.get(sid))

    def recount(self, rows):
        """After the rows on screen changed under the cook session (a time
        window emission kept a post the cook left out), the session counts
        are those of the rows: what "Limit Posts per Person" caps the next
        page against. Only a recipe that caps has counts to keep."""
        capped = [mod for mod in self.session_recipe.kitchen.modifiers
                  if mod.type == 'diversity']
        if not capped:
            return
        self._author_counts = kitchenmod.tally_authors(rows)
        if any(kitchenmod.diversity_dimensions(mod)[1] for mod in capped):
            self._instance_counts = kitchenmod.tally_instances(rows)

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

    @property
    def session_recipe(self):
        """The recipe the page on screen was cooked from (an experiment's
        arm, not necessarily the reader's), and never a variant tag."""
        return getattr(self, '_session_recipe', None) or self.recipe

    @property
    def has_session(self):
        """Whether a cook of this session shows (a refresh can merge into
        it, a peek has something to look at)."""
        return bool(self._cook_id)

    def can_peek(self, manual=False):
        """Whether a peek would start now: a cook of this session shows
        (there is something to peek at) and nothing supersedable is out
        (see ``peek``)."""
        if not self.has_session:
            return False
        return self._active is None if manual else not self.busy

    def peek(self, shown_ids, *, head=None, manual=False):
        """Cook page one again on the engine worker, leaving out
        *shown_ids*, and rescore *head* (the raw posts on screen that a
        merge may reorder) with the new posts in one pass. False when
        there is nothing to peek at yet or a cook is out.

        A *manual* peek is a refresh the reader asked for: it fetches the
        fresh counts of *head*, supersedes a timer peek in flight, and,
        since a peek never cancels the time window, does not wait for it.
        It is refused only while a cook or an older page is out."""
        if not self.can_peek(manual):
            return False
        self.ensure_preload()
        if self._peek_token is not None:
            # A peek is still out (the timer's, which this one supersedes):
            # its worker is told to stop, not left busy with it.
            stop = getattr(self.engine, 'cancel_peek', None)
            if stop is not None:
                stop()
        token = self._peek_token = object()
        self._peek_manual = manual
        self._peek_serial += 1
        extra = {} if head is None else {
            'head': list(head), 'fetch_counts': bool(manual)}
        self.engine.process_feed(
            self.session_recipe, count=self.peek_count,
            on_done=partial(self._on_peek_done, token, self._rev, manual),
            on_error=partial(self._on_peek_error, token, manual),
            author_counts=dict(self._author_counts), hide=self.peek_hide,
            cook_id=self._cook_id,
            page_index=PEEK_PAGE_BASE + self._peek_serial,
            instance_counts=dict(self._instance_counts),
            peek=True, exclude=frozenset(shown_ids), **extra)
        return True

    def _peek_superseded(self):
        """A cook or an older page took the engine: a peek in flight is
        gone (the engine drops it), and a refresh the reader asked for is
        told so, since nobody else will."""
        manual, self._peek_manual = self._peek_manual, False
        out = self._peek_token is not None
        self._peek_token = None
        if out and manual:
            self._refresh_event('dropped', 'superseded')

    def _refresh_event(self, kind, value):
        if self.refresh_listener is not None:
            self.refresh_listener(kind, value)

    def _on_peek_error(self, token, manual, error):
        if token is self._peek_token:
            self._peek_token = None
            self._peek_manual = False
            _log.debug('feedchef: a peek failed: %s', error)
            if manual:
                self._refresh_event('error', error)

    def _on_peek_done(self, token, rev, manual, result):
        if token is not self._peek_token:
            self._discard(result.logger)
            return
        self._peek_token = None
        self._peek_manual = False
        rerank = manual and result.rescored is not None
        if rev != self._rev or not (result.items or rerank):
            # The session moved on, or there is nothing new: what was
            # held is not worth the reader's attention any more either.
            self._discard(result.logger)
            self._peek_forget()
            if manual:
                self._refresh_event(
                    'dropped', 'stale' if rev != self._rev else 'empty')
            return
        self._peek_drop()
        meta = result.kitchen_meta or {}
        self.peeked = PeekResult(
            items=list(result.items), scores=dict(result.score_map),
            relevance=dict(meta.get('relevance_scores') or {}),
            counts=dict(result.author_counts or {}),
            servers=dict(getattr(result, 'instance_counts', None) or {}),
            fire_ids=set((meta.get('fire') or {}).get('ids') or ()),
            logger=result.logger, rev=rev,
            order=[str(s.get('id') or '') for s in result.items],
            rescored=getattr(result, 'rescored', None),
            fresh_counts=dict(getattr(result, 'fresh_counts', None) or {}),
            overlap=int(getattr(result, 'overlap', 0) or 0),
            gap=bool(getattr(result, 'gap', False)), manual=manual,
            fallback=_fallback_of(meta))
        if manual:
            self._refresh_event('held', self.peeked)
        elif self.peek_listener is not None:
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

    def commit_merge(self, held, merge):
        """The reader has the peek's posts: its counts are the cook
        session's now, its scores are cached, its page is a page of the
        cook (outcome 'shown') and its file says so. *merge* None: a
        rerank that put no post in (a refresh with nothing new): the
        session is kept, and the peek's page, never shown, leaves no
        record."""
        self.peeked = None
        self._rev += 1
        if merge is None:
            self._discard(held.logger)
            return
        self.merged_peek_ids.update(merge.get('inserted') or ())
        self._author_counts = dict(held.counts)
        self._instance_counts = dict(held.servers)
        if held.rescored is None:
            self.fire_ids.update(held.fire_ids)
            self._remember(held.items, held.scores, held.relevance)
        else:
            # The page rescored with the posts on screen: those scores,
            # not the peek's own, are the ones the list is ordered by.
            scores, relevance, _fire = held.rescored
            self._remember(held.items, scores, relevance or {})
        if held.fallback is not None:
            self._heat_fallback = held.fallback
        logger = held.logger
        if logger is not None and logger.record is not None \
                and logger.mark_shown(merge, write=False):
            self._audits = (self._audits + [logger.record])[
                -self.audit_keep:]
            # Copies made here: the worker never sees the record change.
            self._background(logger.writer())


def _fallback_of(meta):
    """(step asked for, step used) when the peek's page stepped down."""
    return next(((row['requested'], row['used'])
                 for row in meta.get('heat_steps') or ()
                 if row['used'] != row['requested']), None)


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
        held = page.source.peeked
        if page.scope_closed or not enabled or page.is_loading() \
                or (held is not None and held.manual) \
                or paused_by(page) \
                or (client is not None and client.rate_limited()):
            return
        page.source.peek(self.shown_ids(page), head=self.head_of(page))

    @staticmethod
    def shown_ids(page):
        return set().union(*(item.ids() for item in page.model))

    @staticmethod
    def head_of(page):
        """The raw posts a merge may reorder: the first rows of the list."""
        return [item.raw for item in islice(
            page.model, smartmerge.RERANK_WINDOW_SIZE)]

    @guarded
    def visible_scores(self, scores=None):
        """Scores of the posts on screen that have one: from *scores*
        (a fresh rescoring) when given, else the cache's (the top rows
        when the list has not been laid out)."""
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
        found = [(scores.get(_id_of(item)) if scores is not None
                  else cache.get(_id_of(item))) for item in seen]
        return [score for score in found if score is not None]

    @guarded
    def on_peek_result(self, held):
        """A peek landed (or the held one is gone); a refresh the reader
        asked for goes to ``feedchefrefresh`` instead. The pill is shown only when a
        new post scores above the viewport's mean plus one standard
        deviation (on the same fresh scores the merge will use); otherwise
        the result waits silently. A peek with nothing the list would take
        is dropped."""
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
        now = held.rescored[0] if held.rescored is not None else None
        scores = held.scores if now is None else now
        worth = smartmerge.worth_interrupting(
            self.visible_scores(now), [scores.get(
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
        ``RERANK_WINDOW_SIZE`` posts again by the scores of one rescoring
        pass (the posts on screen and the new ones together, on counts
        fetched afresh when the server gave them), announcing only the
        spans that changed. The merge is worked out and checked first, on
        a trial cache: one that breaks a promise of the list, or whose
        window has a post with no score, is refused and nothing on screen
        changes (not the counts, the cache or the badges either). 'merged',
        'refused', or 'retry' when a post on screen was not part of the
        rescoring (the list changed under the peek): ask again."""
        page = self.owner
        source = page.source
        held = source.take_peek()
        if held is None:
            return 'refused'
        model, cache = page.model, source.scores
        recipe = source.session_recipe
        fresh = model.unseen(held.items)
        rows = list(model)
        current = [item.raw for item in rows]
        head = rows[:smartmerge.RERANK_WINDOW_SIZE]
        rescored = held.rescored
        trial = self._trial_cache(held, head, fresh, cache)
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
        rerank_only = not fresh and held.manual and rescored is not None
        if not (fresh or rerank_only) or broken or not model.plain(fresh):
            _log.warning('feedchef: merge refused (%s)',
                         ', '.join(broken) or 'nothing new, or grouped')
            source.refuse_peek()
            return 'refused'
        # Sound: now the page takes what the rescoring said.
        for sid, score, relevance in trial.entries():
            cache.put(sid, score, relevance)
        if rescored is not None:
            self._apply_rescored(page, held, head, rescored[2])
        rank = {sid: i for i, sid in enumerate(after)}
        model.merge_head(
            fresh, lambda items: sorted(
                items, key=lambda item: rank.get(_id_of(item), len(rank))),
            smartmerge.RERANK_WINDOW_SIZE)
        if rerank_only:
            # Nothing was put in, so the peek's page was never shown: no
            # merge record (a record of an empty merge is a violation).
            _log.info('feedchef: refresh reranked the top %d posts; no new '
                      'post', len(head))
            source.commit_merge(held, None)
        else:
            source.commit_merge(held, smartmerge.merge_record(
                recipe, inserted=inserted, after=after, statuses=statuses,
                cache=trial))
        if held.manual:
            page.cache.refreshed()
        # The merged list is what the reader has now: remember it.
        page.cache.schedule()
        page.say_heat_fallback()
        return 'merged'

    @staticmethod
    def _trial_cache(held, head, fresh, cache):
        """The scores the merge will be ordered and checked by, on a cache
        of their own (the page's is touched only once the merge is sound):
        the rescored value of each post on screen and each new post, or the
        cache's and the peek's own when there was no rescoring. None when a
        post on screen was not part of the rescoring."""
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
        scores, relevance, _fire = held.rescored
        if any(sid not in scores for sid in wanted[:len(head)]):
            return None
        for sid in wanted:
            if sid in scores:
                trial.put(sid, scores[sid], (relevance or {}).get(sid))
        return trial

    @staticmethod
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
