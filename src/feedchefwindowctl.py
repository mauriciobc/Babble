# SPDX-License-Identifier: GPL-3.0-or-later
"""The time window's emissions on a recipe's page (PRD §5.4.1).

The recipe's time window fetches further pages in the background and cooks
the list again over everything fetched so far. ``WindowController`` is what
``FeedChefTimelinePage`` adds for them (a controller the page owns, holding
it weakly): at the top of the list an emission lands at once; further down
it is held behind the new-posts pill, so the reader keeps their place until
they ask for it.
"""

from .feedchefcontroller import PageController, guarded
from .timelinepage import TimelinePage

# How far from the top the reader still counts as at the top.
TOP_SLACK = 24


class WindowController(PageController):
    """The held emission and what lands it."""

    def __init__(self, page):
        super().__init__(page)
        # The latest emission the reader has not taken yet (they were
        # scrolled down when it landed).
        self.pending = None

    @guarded
    def invalidate(self):
        """A refresh started: the emission it was going to land belongs to
        the list being replaced, so it is dropped with its pill. Its paging
        was never committed (``drop_window``), so nothing is skipped."""
        self.pending = None
        page = self.owner
        page.source.drop_window()
        page.set_pill_count(0)
        page.new_posts_revealer.set_reveal_child(False)

    @guarded
    def on_emission(self, epoch, result, page_index):
        """The window cooked the list again over everything fetched so
        far. Its paging state is the source's to commit, and it does so
        only when the emission lands (``apply``): a held one has changed
        nothing yet, so the list, the cursor and the saved snapshot stay
        in step (finding F4b, #170)."""
        page = self.owner
        items = list(result.items)
        if page.scope_closed:
            return
        if not items:
            # Nothing to show, but the fetch did move on.
            page.source.commit_window(epoch, result, page_index)
            return
        if page.viewport.get_vadjustment().get_value() > TOP_SLACK:
            self.pending = (epoch, result, page_index)
            page.source.hold_window(epoch)
            unseen = len(page.model.unseen(items))
            if unseen:
                # The pill of a held window emission counts emitted posts,
                # not peek posts worth seeing: reset the shared count and
                # use the base label/announcement.
                page.set_pill_count(0)
                TimelinePage._show_new_pill(page, unseen)
            return
        self.apply(epoch, result, page_index)

    @guarded
    def apply(self, epoch, result, page_index):
        """Put the emission in the list in the kitchen's order, keeping
        every StatusItem that is still there so the rows do not unbind
        between cooks (a clear + refill blinks the timeline). One that a
        later cook or a close has made stale is dropped."""
        page = self.owner
        self.pending = None
        if not page.source.commit_window(epoch, result, page_index):
            return
        items = list(result.items)
        # Only rows the reader merged with Smart New Posts may survive an
        # emission that does not contain them: any other row it left out
        # was dropped by the cook and must not come back at the head.
        wanted_ids = {str(status.get('id') or '') for status in items}
        merged_ids = getattr(page.source, 'merged_peek_ids', ())
        extra = []
        for item in page.model:
            ids = {str(value) for value in item.ids()}
            if not (ids & wanted_ids) and ids & merged_ids:
                extra.append(item.raw)
        if extra:
            items = list(extra) + list(items)
        page.model.replace_ordered(items)
        if page.stack.get_visible_child_name() in ('empty', 'loading'):
            page.stack.set_visible_child_name('list')
        page.note_visible()
        page._sync_empty()
        page.cache.schedule()

    @guarded
    def live(self):
        """Whether a held emission is still to be had. One a later cook or
        a close made stale is forgotten here, with its pill, so it cannot
        keep a peek from the pill."""
        held = self.pending
        if held is None:
            return False
        page = self.owner
        if held[0] == page.source.window_epoch:
            return True
        self.pending = None
        page.set_pill_count(0)
        page.new_posts_revealer.set_reveal_child(False)
        return False

    @guarded
    def apply_pending(self):
        """The emission the reader asked for (the pill, the top of the
        list), if one is held."""
        if not self.live():
            return
        held, self.pending = self.pending, None
        if held is not None:
            self.apply(*held)
