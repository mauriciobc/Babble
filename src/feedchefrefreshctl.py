# SPDX-License-Identifier: GPL-3.0-or-later
"""The refresh of a recipe timeline, as the reader meets it.

``FeedChefTimelinePage.refresh()`` hands the work to this controller, which
keeps the refresh's surface in one place (the page stays a page):

* one overlay spinner for every trigger (the pull, Ctrl+R/F5, a stale
  cached list), one spoken start, and the pill hidden for the duration;
* exactly one completion message: the new-posts announcement at the top, a
  toast when the reader is scrolled down, ``No new posts`` for an empty
  delta, or a ``Could not refresh this recipe`` toast with Try Again;
* a failure that keeps the list, the cursor, the candidates, the cache and
  the focus rather than showing the full error page;
* the focus fade as one transaction: the worker ranks with the faded recipe,
  and the page, its saved recipe and the banner take it only when the result
  is accepted.

The result is applied with ``TimelineModel.replace_ordered()`` in one model
change: a surviving row keeps its ``StatusItem`` and its view state.

Every request runs under the page's ``RequestScope``: a newer explicit
refresh supersedes the older one silently, and a page that is closed ends
its spinner and drops a fade it never accepted.
"""

import copy
from functools import partial

from gi.repository import GLib

from . import feedback
from .feedchef.focus import decay_focus
from .feedchefcontroller import PageController, guarded
from .feedchefwindowctl import TOP_SLACK
from .i18n import gettext as _, ngettext
from .pages import PagedPosts
from .weakconnect import weak_method


def _drop_recomposition(ticket, owner):
    """A recomposition's answer is no longer wanted: settle the page's
    loading flag, and end the spinner only when this ticket owned it (a
    superseded refresh leaves the newer one's spinner up, R17). The partial
    captures the ticket, never the page."""
    PagedPosts._drop_loading(owner)
    controller = getattr(owner, 'refresh_ctl', None)
    if controller is not None:
        controller.dropped(ticket)


class RefreshController(PageController):
    """The refresh surface of ``FeedChefTimelinePage`` (a controller the
    page owns, holding it weakly; see the module docstring)."""

    def __init__(self, page):
        super().__init__(page)
        # The faded focus, in memory until the result is accepted.
        self._pending_recipe = self._pending_before = None
        # The ticket that owns the spinner, and the recomposition in flight.
        self._recompose_ticket = self._spinner_ticket = None
        # True for the stale-cache recomposition: no announcement or toast
        # nobody asked for (finding F14).
        self._automatic = False

    # The request

    @guarded
    def refresh(self, automatic=False):
        """The reader's refresh: recompose the retained list with what is
        newer, fading the focus one step for the worker only. *automatic*
        is set by the stale-cache restore: the spinner still shows, the
        outcome is not announced."""
        page = self.owner
        if page._scope.closed:
            return
        self.abandon_pending()
        if getattr(page.engine, 'refresh_candidates', None) is None:
            # An engine with no newer-than path (an older fake, a replay)
            # cooks a first page; the fade is done in place, as it always
            # was, because there is no accepted recomposition to defer it
            # to. The real engine takes the transactional path below.
            if decay_focus(page.recipe.kitchen):
                page._scope.begin()
                page.source.close()
                self._save(page.recipe)
            page.cook()
            return
        faded = None
        if self._fading(page.recipe):
            faded = copy.deepcopy(page.recipe)
            if not decay_focus(faded.kitchen):
                faded = None
        self.recompose(faded, automatic=automatic)

    @staticmethod
    def _fading(recipe):
        """Whether a refresh now would fade the focus."""
        kitchen = recipe.kitchen
        return bool(kitchen.active_focus_keywords
                    or kitchen.active_focus_hashtags) \
            and isinstance(kitchen.focus_decay, (int, float)) \
            and kitchen.focus_decay < 1.0

    @guarded
    def recompose(self, faded=None, automatic=False):
        """Refresh in place (R1): the rows stay while the source fetches the
        newer delta and reranks the union; the result is applied with
        ``replace_ordered()``, never ``clear()``."""
        page = self.owner
        self._automatic = bool(automatic)
        if page._scope.closed:
            return
        if getattr(page.engine, 'refresh_candidates', None) is None:
            # An engine with no newer-than path (an older fake, a replay):
            # a first page is all it can cook, and the fade is its own
            # transaction (the old behaviour). The real engine has one.
            if faded is not None:
                page._scope.begin()
                page.source.close()
                self._commit_recipe_now(faded)
            page.cook()
            return
        page.cache.recomposing()
        page.peek.invalidate()
        page.window_ctl.invalidate()
        # Begin first: cancelling the refresh this one supersedes runs its
        # drop callback inside ``begin()``, which settles the old spinner
        # and fade. The new ticket, fade and spinner are set right after,
        # so the spinner stays up across the hand-over (R17).
        ticket = page._scope.begin()
        page._ticket = ticket
        page._ticket_owns_loading = True
        self._recompose_ticket = self._spinner_ticket = ticket
        if faded is not None:
            self._begin_pending(faded)
        page.model.loading = True
        page._older_pending = False
        page._loading_older = False
        page._release_bottom()
        page.note_visible()
        self._begin_ui()
        page.source.recompose(
            ticket.callback(page._on_recomposed,
                            on_drop=partial(_drop_recomposition, ticket)),
            ticket.cancellable, visible_ids=page.source.visible_ids)

    # The answer

    @guarded
    def landed(self, _client, result):
        """The source's recomposition landed (a wanted ticket only)."""
        page = self.owner
        try:
            statuses = page.source.finish(result)
        except GLib.Error as error:
            self.failed(error)
            return
        self._apply(statuses)

    def _apply(self, statuses):
        page = self.owner
        # The new posts the accepted refresh actually showed (N2): the
        # fetched-candidate count is the fallback for an older or fake
        # result that does not carry it. A retained hidden post that
        # resurfaces is a reorder, not a new post (finding F15).
        deltas = page.source.last_deltas or {}
        added = int(deltas.get('new_shown', deltas.get('new')) or 0)
        page.model.loading = False
        page.model.replace_ordered(statuses)
        page.model.exhausted = not bool(
            page.source.cursor and page.source.has_more)
        page.note_visible()
        page.stack.set_visible_child_name(
            'list' if page.model.get_n_items() else 'empty')
        page._sync_empty()
        self.commit_pending()
        page.focus_ctl.update_ui()
        page._say_heat_fallback()
        page.experiment.after_cook()
        page.cache.recomposed()
        self._end_ui()
        self._say_done(added)
        self._automatic = False

    def failed(self, error):
        """A refresh failed: rows and state stay (R14, R15). With a list the
        reader gets a toast and Try Again, unless it was the stale-cache
        recomposition nobody asked for: that says nothing (N19). With
        nothing on screen the error page is the honest state."""
        page = self.owner
        automatic = self._automatic
        page.model.loading = False
        self.abandon_pending()
        self._end_ui()
        self._automatic = False
        if page.model.get_n_items() == 0:
            page.error_page.set_title(_('Could not refresh this recipe'))
            page.error_page.set_description(error.message)
            page.stack.set_visible_child_name('error')
            return
        page.stack.set_visible_child_name('list')
        if automatic:
            return
        # Translators: the heading of a toast; the list is unchanged and
        # the toast carries Try Again.
        feedback.show_toast(page, _('Could not refresh this recipe'),
                            undo=weak_method(self.refresh),
                            undo_label=_('_Try Again'))

    @guarded
    def dropped(self, ticket):
        """The ticket was cancelled or superseded: only its own refresh is
        abandoned, and the newest spinner stays up (R17)."""
        if self._recompose_ticket is not ticket:
            return
        page = self.owner
        self._recompose_ticket = None
        self._automatic = False
        self.abandon_pending()
        if self._spinner_ticket is ticket:
            self._spinner_ticket = None
            page._pull_done()

    # What the reader sees

    @guarded
    def _begin_ui(self):
        """R2/R3/R5: one spinner, one start announcement, no pill."""
        page = self.owner
        page.refresh_spinner.start()
        page.refresh_revealer.set_reveal_child(True)
        page.set_pill_count(0)
        page.new_posts_revealer.set_reveal_child(False)
        if page.get_mapped() and not self._automatic:
            # Translators: spoken by screen readers when a recipe timeline
            # starts recomposing. No ellipsis, no period.
            feedback.announce(page, _('Refreshing posts'))

    def _end_ui(self):
        page = self.owner
        self._recompose_ticket = None
        self._spinner_ticket = None
        page.set_pill_count(0)
        page.new_posts_revealer.set_reveal_child(False)
        page._pull_done()

    def _say_done(self, added):
        """R11: exactly one completion message, and only one — and none for
        the stale-cache recomposition nobody asked for."""
        page = self.owner
        if self._automatic:
            return
        if not added:
            # Translators: a toast; the refresh found nothing newer.
            feedback.show_toast(page, _('No new posts'))
            return
        text = ngettext('%d new post', '%d new posts', added) % added
        if page.viewport.get_vadjustment().get_value() <= TOP_SLACK:
            feedback.announce(page, text)
        else:
            feedback.show_toast(page, text)

    # The faded focus is the worker's; the page commits it on success only.

    def _begin_pending(self, faded):
        page = self.owner
        self._pending_before = page.recipe
        self._pending_recipe = faded
        page.recipe = faded
        page.source.recipe = faded

    def commit_pending(self):
        """The accepted refresh's faded focus lands on the recipe as it is
        stored *now*: only the four focus fields are written, under the
        storage lock, and only while the recipe still exists (finding F7,
        #169). A concurrent rename or blocklist edit survives; a recipe
        deleted meanwhile stays deleted; a write that fails restores the
        page and its source from the committed recipe (UX-R07)."""
        pending = self._pending_recipe
        before = self._pending_before
        self._pending_recipe = self._pending_before = None
        if pending is None:
            return
        page = self.owner
        storage = getattr(page, 'storage', None)
        update = getattr(storage, 'update_recipe_focus', None)
        if update is None:
            self._save(pending)
            return
        kitchen = pending.kitchen
        try:
            current = update(
                pending.id,
                active_focus_strength=kitchen.active_focus_strength,
                active_focus_weights=kitchen.active_focus_weights,
                active_focus_keywords=kitchen.active_focus_keywords,
                active_focus_hashtags=kitchen.active_focus_hashtags)
        except Exception as error:
            # The fade never landed: the page and its source go back to the
            # committed recipe before the failure is shown.
            if before is not None:
                page.recipe = page.source.recipe = before
            page.focus_ctl.update_ui()
            feedback.report_error(page, _('Could not save the recipe'), error)
            return
        if current is None:
            # Deleted since: the committed recipe stays the page's, and the
            # reader is told through the existing path.
            if before is not None:
                page.recipe = page.source.recipe = before
            page.focus_ctl.update_ui()
            feedback.show_toast(page, _('This recipe no longer exists'))
            return
        page.recipe = page.source.recipe = current
        page.focus_ctl.update_ui()

    def abandon_pending(self):
        pending, self._pending_recipe = self._pending_recipe, None
        before, self._pending_before = self._pending_before, None
        if pending is None:
            return
        page = self._owner()
        if page is None:
            return
        if before is not None:
            page.recipe = before
            page.source.recipe = before
        page.focus_ctl.update_ui()

    def _commit_recipe_now(self, recipe):
        """The first-page fallback's fade: nothing to defer it to."""
        page = self.owner
        if not self._save(recipe):
            return
        page.recipe = page.source.recipe = recipe
        page.focus_ctl.update_ui()

    def _save(self, recipe):
        """Store *recipe* only while it exists: a stale refresh must not
        bring a deleted recipe back. True when it was written."""
        page = self.owner
        storage = getattr(page, 'storage', None)
        try:
            update = getattr(storage, 'update_recipe', None)
            if update is not None:
                kept = update(recipe)
            else:
                storage.save_recipe(recipe)
                kept = True
        except Exception as error:
            feedback.report_error(
                page, _('Could not save the recipe'), error)
            return False
        if not kept:
            feedback.show_toast(page, _('This recipe no longer exists'))
            return False
        page.focus_ctl.update_ui()
        return True

    def close(self):
        """The page is going away: end the spinner, drop a fade that was
        never accepted (storage keeps the committed recipe)."""
        self._pending_recipe = self._pending_before = None
        self._recompose_ticket = self._spinner_ticket = None
        page = self._owner()
        if page is not None:
            page.refresh_spinner.stop()
            page.refresh_revealer.set_reveal_child(False)
