# SPDX-License-Identifier: GPL-3.0-or-later
"""A refresh of a recipe's page, in place (see ``feedchefpeek``).

``RefreshController`` is what ``FeedChefTimelinePage`` adds for the
reader's refresh (the pull, the window's reload), a controller the page owns
and which holds it weakly. A refresh asks the source for a peek of
page one with the head of the list and merges what comes back into the
first rows; the page is cooked again only when there is nothing to merge
into. Everything the peek has to say about a refresh (a result, a failure, a
drop) reaches the controller through one channel, ``on_event``, which the
source calls.
"""

import logging

from gi.repository import GLib

from . import feedback
from .feedchef.focus import decay_focus
from .feedchefcontroller import PageController, guarded
from .feedchefmerge import PeekRequest
from .i18n import gettext as _
from .weakconnect import weak_method

_log = logging.getLogger('babble.feedchef')


class RefreshController(PageController):
    """What a refresh needs of its page is a short list. Accessors the page
    names for it: ``scope_closed``, ``is_loading()``, ``cancel_cook()``,
    ``showing_error``, ``load_started``, ``begin_pull()``, ``end_pull()``,
    ``at_top()``, ``hide_pill()``, ``show_arrived_pill()``,
    ``has_window_pending``, ``set_pill_count()``, ``cook()`` and
    ``refresh()``. Public collaborators it reads, which is a reach it
    keeps on purpose: ``client`` (rate limit), ``model`` (rows, unseen),
    ``source`` (the peek), ``peek`` (the head, the merge), ``recipe``,
    ``storage`` and ``focus_ctl`` (the focus that fades), ``experiment``
    (whether a trial is running).

    The state of a refresh: whether one is out (the pull spinner stays),
    whether one was asked for while a load was out (it runs when the load
    lands), and whether it was asked again once because the list changed
    under it."""

    def __init__(self, page):
        super().__init__(page)
        self.pending = False
        self.queued = False
        self.retried = False
        # What the source calls with the outcome of a refresh's peek.
        self._deliver = weak_method(self.on_event)

    @guarded
    def refresh(self):
        """The reader's refresh (the pull, the window's reload). The list
        stays: a peek fetches page one, and the new posts are merged into
        the first rows, ranked with them on one fresh rescoring (see
        ``feedchefpeek``); at the top at once, further down behind the pill.
        A focus fades one step (see ``feedchef.focus``) and the recipe is
        saved with it, once the refresh is going ahead. The page is cooked
        again only when there is nothing to merge into (an empty list, the
        error page), an experiment is running (each refresh is a trial), or
        page one does not reach back to a post on screen. Every refresh is
        the reader's (the pull, the reload action): the timer's peek is
        ``PeekController``'s and says nothing when it fails."""
        page = self.owner
        if page.scope_closed or self.pending:
            return
        if page.client.rate_limited():
            self.ended()
            feedback.show_toast(page, _('Try again later'))
            return
        if self.must_cook():
            self.fade_focus(close=True)
            page.cook()
            return
        if page.is_loading() or not page.source.can_peek(self.request()):
            # A cook or an older page is out: one refresh when it lands.
            self.queued = True
            return
        self.retried = False
        self.fade_focus(close=False)
        self.start()

    @guarded
    def must_cook(self):
        """Whether a refresh has nothing to merge into."""
        page = self.owner
        return (page.model.get_n_items() == 0
                or page.showing_error
                or not page.source.has_session
                or page.experiment.running())

    @guarded
    def fade_focus(self, close):
        page = self.owner
        if close and self.fading():
            # The cook in flight is over before the focus it cooks changes
            # (the engine also works on a copy of the recipe).
            page.cancel_cook()
        if decay_focus(page.recipe.kitchen):
            try:
                page.storage.save_recipe(page.recipe)
            except Exception as error:
                feedback.report_error(
                    page, _('Could not save the recipe'), error)
            page.focus_ctl.update_ui()

    @guarded
    def fading(self):
        """Whether a refresh now would fade the focus."""
        kitchen = self.owner.recipe.kitchen
        return bool(kitchen.active_focus_keywords
                    or kitchen.active_focus_hashtags) \
            and isinstance(kitchen.focus_decay, (int, float)) \
            and kitchen.focus_decay < 1.0

    @guarded
    def start(self):
        """Peek at page one with the head of the list; the answer comes to
        ``on_event``."""
        page = self.owner
        self.pending = page.source.peek(
            page.peek.shown_ids(page), self.request())
        return self.pending

    @guarded
    def request(self):
        """The peek a refresh asks for: the head of the list rescored with
        the new posts on fresh counts, urgent (it supersedes the timer's
        peek and does not wait for the time window) and one that a window
        emission re-bases rather than spoils."""
        page = self.owner
        return PeekRequest(
            head=page.peek.head_of(page), fetch_counts=True,
            owner=self._deliver, urgent=True, survives_window=True)

    @guarded
    def ended(self):
        self.pending = False
        self.owner.end_pull()

    @guarded
    def settled(self):
        """The refresh has its answer (merged, held behind the pill, or
        nothing to merge): the pull spinner may go."""
        self.ended()

    @guarded
    def retry(self):
        """The list changed under the refresh: ask again, once. A refresh
        the list changed under twice says it could not be done, rather
        than ending without a word."""
        page = self.owner
        if self.retried or page.scope_closed or not self.start():
            self.ended()
            if not page.scope_closed:
                feedback.show_toast(page, _('Could not refresh this recipe'))
            return
        self.retried = True

    @guarded
    def after_pill(self, result):
        """The reader took the posts a refresh held behind the pill (see
        ``PeekController.insert_peeked`` for the answers): when the list
        changed under them, the refresh is asked again."""
        if result == 'retry':
            self.retried = False
            self.retry()
        elif result == 'refused':
            feedback.show_toast(self.owner, _('Could not refresh this recipe'))

    @guarded
    def sync_pill(self):
        """A time window emission changed the list under a refresh held
        behind the pill: the pill counts the posts still unseen, and goes
        when none is left."""
        page = self.owner
        held = page.source.peeked
        if held is None or held.request.owner is None \
                or page.has_window_pending:
            return
        fresh = page.model.unseen(held.items)
        if fresh:
            page.set_pill_count(0)
            page.show_arrived_pill(len(fresh))
        else:
            page.source.refuse_peek()
            page.hide_pill()

    @guarded
    def gap(self):
        """Page one holds no post that is on screen, so posts between may
        be missing: cook again, the one case a refresh still rebuilds."""
        self.pending = False
        self.owner.cook()

    @guarded
    def on_event(self, kind, value):
        """What the refresh's peek ended with: 'held' (its result, merged or
        held behind the pill at once), 'error', or 'dropped' (the list moved
        under it, or it came to nothing)."""
        page = self.owner
        if kind == 'held':
            self.on_result(value)
            return
        if kind == 'dropped' and value == 'superseded':
            # An older page took the engine, which dropped the peek: the
            # refresh waits for that page, and goes on when it lands.
            if self.pending:
                self.pending = False
                self.queued = True
            return
        self.ended()
        if kind == 'error':
            _log.info('feedchef: refresh failed: %s', value)
            feedback.show_toast(page, _('Could not refresh this recipe'))

    def on_result(self, held):
        """What a refresh found. With no post of the page on screen the
        page may not reach back to it (a gap): the list is cooked again.
        Otherwise at the top of the list the new posts are merged at once,
        ranked with the ones on screen; further down they wait behind the
        pill, counting every new post, and the reader keeps their place.
        A rerank that brings nothing new is applied only at the top."""
        page = self.owner
        source = page.source
        if held.gap and page.model.get_n_items():
            source.refuse_peek()
            self.gap()
            return
        fresh = page.model.unseen(held.items)
        if page.at_top():
            page.hide_pill()
            answer = page.peek.insert_peeked(allow_rerank=True)
            if answer == 'retry':
                self.retry()
                return
            if answer == 'refused':
                self.ended()
                feedback.show_toast(page, _('Could not refresh this recipe'))
                return
        elif fresh:
            if not page.has_window_pending:
                # The base pill: posts that arrived, not posts worth
                # seeing, since the reader asked.
                page.set_pill_count(0)
                page.show_arrived_pill(len(fresh))
        else:
            source.refuse_peek()
        self.settled()

    @guarded
    def pull(self):
        """A pull at the top: refresh, with the spinner until the merge
        has its answer (the list is not loading meanwhile)."""
        page = self.owner
        if page.model.loading or not page.load_started \
                or self.pending:
            return
        page.begin_pull()
        page.refresh()
        if not (page.model.loading or self.pending or self.queued):
            page.end_pull()

    @guarded
    def run_queued(self):
        queued, self.queued = self.queued, False
        if queued and not self.owner.scope_closed:
            self.owner.refresh()
        return GLib.SOURCE_REMOVE

    @guarded
    def load_ended(self):
        """A cook or an older page landed: run the refresh asked for
        meanwhile, once the page is idle."""
        if self.queued:
            GLib.idle_add(weak_method(self.run_queued))
