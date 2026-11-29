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
        the list being replaced, so it is dropped with its pill."""
        self.pending = None
        page = self.owner
        page.set_pill_count(0)
        page.new_posts_revealer.set_reveal_child(False)

    @guarded
    def on_emission(self, items):
        """The window cooked the list again over everything fetched so
        far."""
        page = self.owner
        if not items or page.scope_closed:
            return
        if page.viewport.get_vadjustment().get_value() > TOP_SLACK:
            self.pending = list(items)
            unseen = len(page.model.unseen(items))
            if unseen:
                # The pill of a held window emission counts emitted posts,
                # not peek posts worth seeing: reset the shared count and
                # use the base label/announcement.
                page.set_pill_count(0)
                TimelinePage._show_new_pill(page, unseen)
            return
        self.apply(items)

    @guarded
    def apply(self, items):
        """Put the emission in the list in the kitchen's order, keeping
        every StatusItem that is still there so the rows do not unbind
        between cooks (a clear + refill blinks the timeline)."""
        page = self.owner
        self.pending = None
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
    def apply_pending(self):
        """The emission the reader asked for (the pill, the top of the
        list), if one is held."""
        held, self.pending = self.pending, None
        if held is not None:
            self.apply(held)
