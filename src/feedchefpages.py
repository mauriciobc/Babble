# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef list and timeline UI (Adwaita)."""

import copy
from functools import partial

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, GLib, GObject, Gtk  # noqa: E402

from . import accounts, feedback, pagenav  # noqa: E402
from . import feedchefexplain  # noqa: E402
from .appsettings import settings as app_settings  # noqa: E402
from .feedchef import relax  # noqa: E402
from .feedchef.focus import decay_focus  # noqa: E402
from .feedchef.sentence import chef_line, list_subtitle  # noqa: E402
from .feedchefbridge import make_engine  # noqa: E402
from .feedchefcache import CacheController  # noqa: E402
from .feedchefbuilder import (FeedChefBuilderDialog,  # noqa: E402
                              storage_for)
from .feedchefexperiment import ExperimentController  # noqa: E402
from .feedcheffocus import FocusController  # noqa: E402
from .feedchefmodifiers import heat_label  # noqa: E402
from .feedchefpeek import PeekController  # noqa: E402
from .feedchefpreview import (CloseWhenFeedChefOff,  # noqa: E402
                              FeedChefPreviewDialog)
from .feedchefsource import FeedChefSource  # noqa: E402
from .i18n import gettext as _  # noqa: E402
from .pages import PagedPosts  # noqa: E402
from .rowdecor import Decoration  # noqa: E402
from .timelinepage import TimelinePage  # noqa: E402
from .uihelpers import icon_button  # noqa: E402
from .weakconnect import connect_weak, weak_method  # noqa: E402

ICON = 'babble-feed-chef-symbolic'
PINNED_KEY = 'favorite-feedchef-ids'
# The symbolic icons the Hot badge tries, in order; none: text only.
FIRE_ICONS = ('fire-symbolic', 'flame-symbolic', 'babble-trending-symbolic')


def _pin_entry(account, recipe_id):
    return '%s/%s' % (str(account.get('id') or ''), recipe_id)


def recipe_subtitle(recipe):
    """What the list shows under a recipe's name: its sentence ("Posts from
    Home about #linux #python, most engaging first") and its chef."""
    return list_subtitle(recipe, feedchefexplain.WORDS)


def recipe_stored(widget, account, recipe, skip=None):
    """Bring the places that show *recipe* up to date after it was saved
    or replaced by an import: the open recipe list reloads, a built
    timeline of it cooks the new version (its title follows a rename),
    and the sidebar is rebuilt when the recipe is pinned, since that is
    where its title is read. *skip* is the caller, which does its own."""
    window = pagenav.window_of(widget)
    navigation = getattr(window, 'navigation', None)
    if navigation is None:
        return
    listing = navigation.children.get('feed-chef')
    if listing is not None and listing is not skip:
        listing.reload()
    timeline = navigation.children.get('recipe:%s' % recipe.id)
    if isinstance(timeline, FeedChefTimelinePage) and timeline is not skip:
        timeline.use_recipe(recipe)
    if _pin_entry(account, recipe.id) in app_settings().get_strv(
            PINNED_KEY):
        host = getattr(window, 'sidebar_host', None)
        if host is not None:
            host.refresh()


def undo_relax(ref, anchor, storage, account, before, rule):
    """Turn the rule that Relax Filters switched off back on, in the recipe
    as it is stored now (anything else edited since stays), and cook it again
    if its page (weak reference *ref*) is still there. A recipe that was
    deleted meanwhile stays deleted and the reader is told; the page being
    gone is no reason to do nothing else. *anchor* is a widget to toast on."""
    current = storage.get_recipe_by_id(before.id)
    if current is None:
        feedback.show_toast(anchor, feedchefexplain.WORDS.gettext(
            'The recipe no longer exists, so nothing was restored'))
        return
    relax.restore(current, before, rule)
    try:
        storage.save_recipe(current)
    except Exception as error:
        feedback.report_error(anchor, feedchefexplain.WORDS.gettext(
            'Could not save the recipe'), error)
        return
    page = ref()
    if page is not None and not page._scope.closed:
        page.use_recipe(current)
    recipe_stored(anchor, account, current, skip=page)


def open_recipe(widget, client, account, recipe):
    """Push a recipe's timeline onto the window's navigation stack (so it
    has the back button); its navigation page, or None without a window. It
    is its own instance, not the cached place of a pinned sidebar entry (one
    widget cannot be a root place and a pushed page), freed on going back."""
    window = pagenav.window_of(widget)
    if window is None or getattr(window, 'navigation_view', None) is None:
        return None
    page = FeedChefTimelinePage(client, account, recipe, restore=True)
    page.watch_feed_chef_key()
    return pagenav.push_page(widget, recipe.meta.name, page,
                             tag='recipe-open:%s' % recipe.id)


class FeedChefTimelinePage(CloseWhenFeedChefOff, TimelinePage):
    """A recipe's timeline: a TimelinePage over a FeedChefSource.

    The cook's order is the kitchen's, so the list is never sorted by id
    and a refresh cooks again instead of inserting newer posts on top.

    What it keeps for itself: the cook, the empty page and the recipe. The
    peek (``peek``), the quality layer and experiments (``experiment``)
    and the focus (``focus_ctl``) are controllers it owns; the page forwards
    the hooks ``TimelinePage`` and the post menu call, and offers them the
    few accessors they need (``scope_closed``, ``is_loading``,
    ``polling``, ``viewport``, ``set_pill_count``, ``cook`` and
    ``switch_to``)."""

    __gtype_name__ = 'BabbleFeedChefTimelinePage'
    cache = experiment = engine = None

    def __init__(self, client, account, recipe, restore=False):
        engine = make_engine(client, accounts.account_key(account),
                             str(account.get('id') or ''), recipe)
        source = FeedChefSource(engine, recipe)
        if not restore:
            source.ensure_preload()
        # No boost carousel: grouping boosts would reorder the kitchen's
        # list.
        super().__init__(client, source=source, boosts_carousel=False,
                         autoload=False)
        self.account = account
        self.recipe = recipe
        self.engine = engine
        self.storage = storage_for(account)
        source.stage_listener = weak_method(self._on_stage)
        source.window_listener = weak_method(self._on_window_emission)

        # Packed at the end of the header by pagenav.make_nav_page.
        self.edit_button = icon_button('document-edit-symbolic',
                                       _('Edit Recipe'))
        connect_weak(self.edit_button, 'clicked', self._on_edit_clicked)
        self.report_button = icon_button('document-properties-symbolic',
                                         _('Kitchen Report'))
        connect_weak(self.report_button, 'clicked', self._on_report_clicked)
        self.header_widgets = [self.report_button, self.edit_button]

        self.loading_page.set_title(_('Cooking Your Timeline'))
        self.error_page.set_title(_('Could Not Load This Recipe'))
        self.empty_page.set_icon_name(ICON)
        self._build_empty_actions()
        self._sync_empty()
        self._reset_stage_hint()

        # The focus banner sits above the timeline's own stack.
        self.focus_ctl = FocusController(self)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        stack = self.get_child()
        self.set_child(None)
        stack.set_vexpand(True)
        column.append(self.focus_ctl.banner)
        self.experiment = ExperimentController(
            self, column, feedchefexplain.WORDS)
        column.append(stack)
        self.set_child(column)
        self.focus_ctl.update_ui()
        self.peek = PeekController(self)
        # The latest emission of the time window the reader has not taken
        # yet (they were scrolled down when it landed).
        self._window_pending = None
        # The post cache: a page opened with ``restore`` shows what the
        # reader last saw (read on a worker), and every page saves its
        # list while it is shown.
        self.cache = CacheController(self)
        if restore:
            self.cache.restore()
        else:
            self.ensure_loaded()

    def _finish(self, result):
        """The error page names a follow list that could not be loaded:
        a recipe limited to the people you follow cannot show anything
        without it."""
        try:
            statuses = TimelinePage._finish(self, result)
        except GLib.Error:
            self.cache.forget()
            self.error_page.set_title(
                _('Could Not Check Who You Follow')
                if self.source.error_kind == 'follow-list'
                else _('Could Not Load This Recipe'))
            raise
        self.error_page.set_title(_('Could Not Load This Recipe'))
        self.focus_ctl.update_ui()
        self._say_heat_fallback()
        self.experiment.after_cook()
        return statuses

    def _say_heat_fallback(self):
        """A page that had too few posts for the heat level steps down to a
        cooler one, and says which, once per cook session."""
        found = self.source.heat_fallback()
        if found is None:
            return
        # Translators: a toast; the first %s is the heat level the recipe
        # asks for, such as "Fire", and the second the cooler one the page
        # used instead, such as "Hot" (or "every post"), because the page
        # would have kept fewer than five posts.
        feedback.show_toast(self, _('Too few posts for %(asked)s. Showing '
                                    '%(used)s.') % {
            'asked': heat_label(found[0]), 'used': heat_label(found[1])})

    def row_decorations(self, status):
        """The chips a post wears on this page (see ``rowdecor``): "Popular"
        for a post above the page's 90th percentile of scores."""
        if str(status.get('id') or '') not in self.source.fire_ids:
            return ()
        theme = Gtk.IconTheme.get_for_display(self.get_display())
        icon = next((name for name in FIRE_ICONS if theme.has_icon(name)),
                    None)
        return (Decoration('fire', _('Popular'), icon,
                           _('Popular, among the most engaging posts')),)

    def _on_feed_chef_key(self, settings, key):
        """Feed Chef turned off: stop the work and leave the stack."""
        if settings.get_boolean(key):
            return
        self.close_requests()
        nav_page = self.get_ancestor(Adw.NavigationPage)
        window = pagenav.window_of(self)
        view = getattr(window, 'navigation_view', None)
        if nav_page is not None and view is not None:
            below = view.get_previous_page(nav_page)
            if below is not None:
                view.pop_to_page(below)

    def close_requests(self):
        """Stop the cook and its worker threads now, for a place the
        sidebar drops (Feed Chef turned off); a page held by a reference
        cycle would otherwise keep them until the next collection."""
        TimelinePage.close_requests(self)
        self._stop_work()

    def do_dispose(self):
        self._stop_work()
        TimelinePage.do_dispose(self)

    def _stop_work(self):
        self.set_auto_refresh_interval(0)
        for part in (self.cache, self.experiment):
            if part is not None:
                part.close()
        if self.engine is not None:
            # The scope first: it cancels the request this page is waiting
            # on, which the page's callback drops without a word. Closing
            # the source first would answer it, and a page being disposed
            # would show that as an error.
            self._close_paging_scope()
            self.source.close()
            self.engine.shutdown()

    # What the controllers ask of the page, and the hooks the toolkit calls

    @property
    def scope_closed(self):
        """Whether the page was closed: nothing it starts may answer."""
        return self._scope.closed

    def is_loading(self):
        """Whether a page of the list is on its way, first or older."""
        return bool(self.model.loading or self._loading_older
                    or self._older_pending
                    or (self.cache is not None and self.cache.restoring))

    @property
    def polling(self):
        """Whether the poll timer (the peek's tick) is armed."""
        return bool(self._auto_refresh_id)

    @property
    def viewport(self):
        """The scrolled window the list is shown in."""
        return self._scrolled

    def set_pill_count(self, count):
        self._pill_count = count

    def _on_auto_refresh(self):
        self.peek.on_auto_refresh()

    def _show_new_pill(self, count):
        self.peek.show_new_pill(count)

    @property
    def has_window_pending(self):
        return self._window_pending is not None

    def show_window_pill(self, count):
        # The pill of a held window emission counts emitted posts, not
        # peek posts worth seeing: reset the shared count and use the
        # base label/announcement.
        self._pill_count = 0
        TimelinePage._show_new_pill(self, count)

    def on_scroll_position(self, adjustment):
        if adjustment.get_value() <= 0.0 and self._window_pending is not None:
            self._apply_pending_window()
        TimelinePage.on_scroll_position(self, adjustment)

    def _on_new_pill_clicked(self, button):
        self._apply_pending_window()
        self.peek.insert_peeked()
        TimelinePage._on_new_pill_clicked(self, button)

    # The time window

    def _on_window_emission(self, items):
        """The recipe's time window fetched another page and cooked the
        list again over everything fetched so far (PRD §5.4.1). At the
        top of the list it lands at once; further down it is held behind
        the new-posts pill, so the reader keeps their place until they
        ask for it."""
        if not items or self._scope.closed:
            return
        if self._scrolled.get_vadjustment().get_value() > 24:
            self._window_pending = list(items)
            unseen = len(self.model.unseen(items))
            if unseen:
                self.show_window_pill(unseen)
            return
        self._apply_window_emission(items)

    def _apply_window_emission(self, items):
        """Put the emission in the list in the kitchen's order, keeping
        every StatusItem that is still there so the rows do not unbind
        between cooks (a clear + refill blinks the timeline)."""
        self._window_pending = None
        # Only rows the reader merged with Smart New Posts may survive an
        # emission that does not contain them: any other row it left out
        # was dropped by the cook and must not come back at the head.
        wanted_ids = {str(status.get('id') or '') for status in items}
        merged_ids = getattr(self.source, 'merged_peek_ids', ())
        extra = []
        for item in self.model:
            ids = {str(value) for value in item.ids()}
            if not (ids & wanted_ids) and ids & merged_ids:
                extra.append(item.raw)
        if extra:
            items = list(extra) + list(items)
        self.model.replace_ordered(items)
        if self.stack.get_visible_child_name() in ('empty', 'loading'):
            self.stack.set_visible_child_name('list')
        self._sync_empty()
        self.cache.schedule()

    def _apply_pending_window(self):
        """The emission the reader asked for with the pill, if one is
        held."""
        held, self._window_pending = self._window_pending, None
        if held is not None:
            self._apply_window_emission(held)

    # The empty page

    def _build_empty_actions(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                      halign=Gtk.Align.CENTER)
        self.more_button = Gtk.Button(label=_('Load Older Posts'),
                                      halign=Gtk.Align.CENTER)
        self.more_button.add_css_class('pill')
        self.more_button.add_css_class('suggested-action')
        connect_weak(self.more_button, 'clicked', self._on_load_older)
        box.append(self.more_button)
        # Relax Filters: one click turns off the rule that removed the most
        # posts (named on the button), with Undo.
        # A label that wraps: a rule's name can be long, and the button
        # must fit a narrow window and a large text size.
        self.relax_label = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.relax_button = Gtk.Button(halign=Gtk.Align.CENTER,
                                       child=self.relax_label)
        self.relax_button.add_css_class('pill')
        self.relax_button.add_css_class('suggested-action')
        self.relax_button.set_visible(False)
        connect_weak(self.relax_button, 'clicked', self._on_relax)
        self._relax_rule = None
        box.append(self.relax_button)
        self.empty_edit = Gtk.Button(label=_('Edit Recipe'),
                                     halign=Gtk.Align.CENTER)
        self.empty_edit.add_css_class('pill')
        connect_weak(self.empty_edit, 'clicked', self._on_edit_clicked)
        box.append(self.empty_edit)
        self.empty_page.set_child(box)

    def _sync_empty(self):
        """The empty page is final only when the scope has nothing older.
        After the source gave up hopping over empty batches, older posts
        may still match: say so and offer to keep going."""
        paused = bool(self.source.stalled) \
            and self.model.get_n_items() == 0
        self.more_button.set_visible(paused)
        records = self.source.cook_audits()
        rule = None if paused else relax.suggestion(self.recipe, records)
        self._relax_rule = rule
        self.relax_button.set_visible(rule is not None)
        if rule is not None:
            text = relax.label(rule, feedchefexplain.WORDS)
            self.relax_label.set_label(text)
            self.relax_button.update_property(
                [Gtk.AccessibleProperty.LABEL], [text])
        # One suggested action at a time: Edit Recipe is it when nothing
        # else is offered.
        if paused or rule is not None:
            self.empty_edit.remove_css_class('suggested-action')
        else:
            self.empty_edit.add_css_class('suggested-action')
        if paused:
            title, text = (_('No Matching Posts Yet'),
                           _('Older posts may still match this recipe'))
        elif rule is None and relax.source_is_empty(records):
            title, text = (_('No Matching Posts'),
                           _('The source has no posts yet'))
        else:
            title, text = (_('No Matching Posts'),
                           _('Try fewer filters or a wider scope'))
        self.empty_page.set_title(title)
        self.empty_page.set_description(text)

    def on_page_loaded(self, client, result):
        """A cook lands through ``load()``, not the refresh chain, so the
        pull spinner would otherwise spin forever (ReadingPosition only
        stops it in ``_chain_ended``)."""
        TimelinePage.on_page_loaded(self, client, result)
        if not self.model.loading:
            self._pull_done()

    def _finish_page_loaded(self, statuses, ticket=None, raw_oldest=None):
        try:
            TimelinePage._finish_page_loaded(
                self, statuses, ticket, raw_oldest)
            self._sync_empty()
            self.cache.schedule()
        finally:
            self._pull_done()

    def _loading_released(self):
        TimelinePage._loading_released(self)
        self._pull_done()

    def _finish_older_loaded(self, statuses, ticket=None, before=0,
                             raw_oldest=None):
        TimelinePage._finish_older_loaded(
            self, statuses, ticket, before=before, raw_oldest=raw_oldest)
        if self.source.stalled and self.model.exhausted:
            # An empty batch after several hops is a pause, not the end:
            # the next scroll to the bottom continues.
            self.model.exhausted = False
        self.cache.schedule()

    def _on_load_older(self, _button):
        """Cook on from the scope cursor when nothing is on screen yet
        (load_older needs a post to page from)."""
        cursor = self.source.cursor
        if cursor is None or self.model.loading or self._scope.closed:
            return
        self.model.loading = True
        self.stack.set_visible_child_name('loading')
        self._request({'limit': self.PAGE_SIZE, 'max_id': cursor},
                      self.on_page_loaded, on_drop=PagedPosts._drop_loading,
                      owns_loading=True)

    # Cooking

    def refresh(self):
        """The reader's refresh (the pull, the window's reload): a focus
        fades one step (see ``feedchef.focus``) and the recipe is saved
        with it, then the page is cooked again."""
        if self._scope.closed:
            return
        if self._fading():
            # The cook in flight is over before the focus it cooks changes
            # (the engine also works on a copy of the recipe).
            self._scope.begin()
            self.source.close()
        if decay_focus(self.recipe.kitchen):
            try:
                self.storage.save_recipe(self.recipe)
            except Exception as error:
                feedback.report_error(
                    self, _('Could not save the recipe'), error)
            self.focus_ctl.update_ui()
        self.cook()

    def _fading(self):
        """Whether a refresh now would fade the focus."""
        kitchen = self.recipe.kitchen
        return bool(kitchen.active_focus_keywords
                    or kitchen.active_focus_hashtags) \
            and isinstance(kitchen.focus_decay, (int, float)) \
            and kitchen.focus_decay < 1.0

    def cook(self):
        """Cook again: the list is replaced, in kitchen order."""
        if self._scope.closed:
            return
        self.cache.cooking()
        self.model.loading = False
        self._older_pending = False
        self._loading_older = False
        self._window_pending = None
        self._release_bottom()
        self.model.clear()
        self._reset_stage_hint()
        self.load()

    def _reset_stage_hint(self):
        self.loading_page.set_description(_('Gathering posts…'))

    def _on_stage(self, stage):
        hint = {'PANTRY': _('Applying your diet…'),
                'DIET': _('Seasoning…')}.get(stage)
        if hint:
            self.loading_page.set_description(hint)

    # More Like This

    def post_menu_entries(self, status):
        """The post menu's own entry (see StatusMenuButton._page_section)."""
        # Translators: post menu entries; the underscore marks the access
        # key (L and W), which no other entry of that menu uses.
        return [(_('More _Like This'), self.focus_ctl.more_like_this),
                (_('_Why This Post?'), self._why_this_post)]

    def _why_this_post(self, status):
        feedchefexplain.WhyThisPostDialog(
            self.source.audit_for(status.get('id'))).present(self)

    def _on_report_clicked(self, _button):
        feedchefexplain.KitchenReportDialog(
            self.source.cook_audits(),
            self.experiment.quality_context()).present(self)

    # Relax Filters

    def _on_relax(self, _button):
        """Turn off the rule that removed the most posts, save, cook again
        and offer Undo."""
        rule = self._relax_rule
        if rule is None or self._scope.closed:
            return
        before = copy.deepcopy(self.recipe)
        after = copy.deepcopy(self.recipe)
        relax.apply(after, rule)
        if not self.switch_to(after):
            return
        feedback.show_toast(
            self, relax.done(rule, feedchefexplain.WORDS),
            undo=partial(undo_relax, self.weak_ref(),
                         pagenav.window_of(self) or self, self.storage,
                         self.account, before, rule))

    def switch_to(self, recipe):
        """Store *recipe* and cook it; False (and the reader told) when it
        could not be stored."""
        if self.storage.get_recipe_by_id(recipe.id) is None:
            # Deleted since (in another window, or under an Undo toast):
            # saving would bring it back.
            feedback.show_toast(self, _('This recipe no longer exists'))
            return False
        try:
            self.storage.save_recipe(recipe)
        except Exception as error:
            feedback.report_error(self, _('Could not save the recipe'),
                                  error)
            return False
        self.use_recipe(recipe)
        recipe_stored(self, self.account, recipe, skip=self)
        return True

    # Editing the recipe

    def _on_edit_clicked(self, _button):
        dialog = FeedChefBuilderDialog(self.client, self.account, self.recipe)
        connect_weak(dialog, 'saved', self._on_recipe_saved)
        dialog.present(self)

    def _on_recipe_saved(self, dialog):
        self.use_recipe(dialog.recipe)
        recipe_stored(self, self.account, self.recipe, skip=self)
        feedback.show_toast(self, _('Recipe saved'))

    def use_recipe(self, recipe):
        """Cook *recipe* from now on: a new engine, the list replaced, the
        place title following a rename."""
        self.recipe = recipe
        if self._scope.closed:
            return
        # Supersede the cook in flight first: its cancelled task is then
        # dropped by the scope instead of being shown as an error.
        self._scope.begin()
        self.source.close()
        old = self.engine
        self.engine = make_engine(
            self.client, accounts.account_key(self.account),
            str(self.account.get('id') or ''), self.recipe)
        self.source.engine = self.engine
        self.source.ensure_preload()
        self.source.recipe = self.recipe
        old.shutdown()
        self.focus_ctl.update_ui()
        nav_page = self.get_ancestor(Adw.NavigationPage)
        if nav_page is not None:
            nav_page.set_title(recipe.meta.name)
        self.cook()


def present_import(parent, account, recipe):
    """Ask before a shared recipe is stored. A recipe with the same id is
    replaced, which is said, since the old one is lost; otherwise the
    recipe is added. Preview cooks the incoming recipe first (nothing is
    stored), and the question comes back after it.
    Returns the dialog."""
    existing = storage_for(account).get_recipe_by_id(recipe.id)
    chef = chef_line(recipe, feedchefexplain.WORDS)
    if existing is not None:
        heading = _('Replace Recipe?')
        body = _('This replaces your recipe “%s”.') % existing.meta.name
        action, label = 'replace', _('_Replace')
        appearance = Adw.ResponseAppearance.DESTRUCTIVE
    else:
        heading = _('Import Recipe?')
        body = _('Import “%s” into this account?') % recipe.meta.name
        action, label = 'import', _('_Import')
        appearance = Adw.ResponseAppearance.SUGGESTED
    if chef:
        body = '%s\n%s' % (body, chef)

    dialog = Adw.AlertDialog(heading=heading, body=body)
    dialog.add_response('cancel', _('_Cancel'))
    dialog.add_response('preview', _('_Preview'))
    dialog.add_response(action, label)
    dialog.set_response_appearance(action, appearance)
    dialog.set_default_response('cancel')
    dialog.set_close_response('cancel')

    flow = _ImportFlow(parent, account, recipe, action)
    connect_weak(dialog, 'response', flow.on_response)
    # The dialog keeps the flow; the flow never names the dialog, so no
    # cycle forms (the handler above holds the flow weakly).
    dialog._flow = flow
    dialog.present(parent)
    return dialog


class _ImportFlow(GObject.Object):
    """What the import question does with its answer. The dialog owns it
    (an attribute) and its handlers are weakly connected, as the leak
    rule asks; it holds the window weakly, never the dialog."""

    def __init__(self, parent, account, recipe, action):
        super().__init__()
        self._parent = parent.weak_ref()
        self.account = account
        self.recipe = recipe
        self.action = action

    def on_response(self, _dialog, answer):
        parent = self._parent()
        if parent is None or answer not in ('preview', self.action):
            return
        if answer == 'preview':
            _preview_import(parent, self.account, self.recipe)
            return
        try:
            storage_for(self.account).save_recipe(self.recipe)
        except Exception as error:
            feedback.report_error(parent, _('Could not save the recipe'),
                                  error)
            return
        recipe_stored(parent, self.account, self.recipe)
        feedback.show_toast(parent, _('Recipe imported'))

    def on_preview_closed(self, _preview):
        parent = self._parent()
        if parent is not None and app_settings().get_boolean(
                'feed-chef-enabled'):
            present_import(parent, self.account, self.recipe)


def _preview_import(parent, account, recipe):
    """Cook the incoming recipe in the preview (a copy: nothing is stored,
    and the preview leaves no audit record or decision log), then ask again
    if the reader closed it and Feed Chef is still on."""
    client = pagenav.client_of(parent)
    if client is None:
        present_import(parent, account, recipe)
        return
    preview = FeedChefPreviewDialog(client, account, copy.deepcopy(recipe))
    flow = _ImportFlow(parent, account, recipe, '')
    connect_weak(preview, 'closed', flow.on_preview_closed)
    preview._flow = flow
    preview.present(parent)
