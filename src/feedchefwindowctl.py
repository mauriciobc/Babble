# SPDX-License-Identifier: GPL-3.0-or-later
"""The time window's emissions on a recipe's page (PRD §5.4.1).

The recipe's time window fetches further pages in the background and cooks
the list again over everything fetched so far. ``WindowController`` is what
``FeedChefTimelinePage`` adds for them (a controller the page owns, holding
it weakly): at the top of the list an emission lands at once; further down
it is held behind the new-posts pill, so the reader keeps their place until
they ask for it. An emission never removes a post the reader has seen: see
``ordered_with_seen`` for where each one goes.
"""

from .feedchef.textutil import content_of
from .feedchefcontroller import PageController, guarded

# How far from the top the reader still counts as at the top.
TOP_SLACK = 24


def _key(status):
    """The post a row shows (a boost counts as the boosted post)."""
    return str(content_of(status).get('id') or status.get('id') or '')


def ordered_with_seen(rows, emitted):
    """The posts of *emitted* in their order, with every post of *rows*
    (the list on screen, as statuses) kept: one that *emitted* leaves out
    follows the row above it (the nearest row that *emitted* has, or the
    top of the list when none is above it). A post of *emitted* that is
    on screen takes its emitted rank, one that is new goes in at its
    emitted rank. Nothing is dropped and nothing doubled."""
    wanted = {}
    for status in emitted:
        wanted.setdefault(_key(status), status)
    after: dict[str | None, list] = {}
    anchor = None
    for row in rows:
        key = _key(row)
        if key in wanted:
            anchor = key
        else:
            after.setdefault(anchor, []).append(row)
    merged = list(after.get(None, ()))
    for key, status in wanted.items():
        merged.append(status)
        merged.extend(after.get(key, ()))
    return merged


class WindowController(PageController):
    """The held emission and what lands it."""

    def __init__(self, page):
        super().__init__(page)
        # The latest emission the reader has not taken yet (they were
        # scrolled down when it landed).
        self.pending = None

    @guarded
    def on_emission(self, items):
        """The window cooked the list again over everything fetched so
        far."""
        page = self.owner
        if page.scope_closed:
            return
        if not items:
            # The cook of everything fetched so far kept nothing: there is
            # nothing to add, and no post on screen is taken away. An
            # earlier emission still held behind the pill is superseded by
            # it (the pill goes), and the empty page is judged again.
            if self.pending is not None:
                self.pending = None
                page.hide_pill()
            page._sync_empty()
            return
        if page.viewport.get_vadjustment().get_value() > TOP_SLACK:
            self.pending = list(items)
            unseen = len(page.model.unseen(items))
            if unseen:
                # The pill of a held window emission counts emitted posts,
                # not peek posts worth seeing: reset the shared count and
                # use the base label/announcement.
                page.show_arrived_pill(unseen)
            return
        self.apply(items)

    @guarded
    def apply(self, items):
        """Put the emission in the list: the posts it ranks in its order,
        and the posts the reader has already seen where they were. No row
        is ever removed by it, only added or moved (a seen post that the
        cook now leaves out may still be what the reader is looking at);
        every StatusItem still there is kept so the rows do not unbind
        between cooks (a clear + refill blinks the timeline). A seen post
        the emission leaves out stays right after the row above it; a post
        not seen yet goes in at its emitted rank. The counts of the cook
        session are then those of the rows on screen."""
        page = self.owner
        self.pending = None
        page.model.replace_ordered(ordered_with_seen(
            [item.raw for item in page.model], items))
        page.source.recount([item.raw for item in page.model])
        if page.stack.get_visible_child_name() in ('empty', 'loading'):
            page.stack.set_visible_child_name('list')
        page._sync_empty()
        page.cache.schedule()
        # A refresh held behind the pill counts the posts still unseen.
        page.refresh_ctl.sync_pill()

    @guarded
    def apply_pending(self):
        """The emission the reader asked for (the pill, the top of the
        list), if one is held."""
        held, self.pending = self.pending, None
        if held is not None:
            self.apply(held)
