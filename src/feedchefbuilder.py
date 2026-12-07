# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef recipe builder: an Adw.Dialog that edits a copy of a recipe."""

import copy

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from . import accounts, appsettings, pages
from .api import lists as api_lists
from .feedback import ToastDialog
from .feedchef import deps
from .feedchef.icons import ICONS, icon_name
from .feedchef.storage import FeedRecipeStorage
from .feedchefbuilderlive import LiveSummary
from .feedchefmodes import Modes
from .feedchefmodifiers import modifier_editors
from .feedchefmodifiers import spin_row as _spin
from .feedchefpreview import (CloseWhenFeedChefOff,
                              FeedChefPreviewDialog)
from .feedchefshare import FeedChefShareDialog
from .i18n import gettext as _
from .uihelpers import set_accessible_label
from .weakconnect import connect_weak

SCOPES = ('home', 'local', 'federated', 'list')
ORDERS = ('score', 'chronological')


def scope_label(scope):
    """The reader's name for a pantry scope."""
    return {'home': _('Home'), 'local': _('Local'),
            'federated': _('Federated'), 'list': _('List')}.get(scope, scope)


def icon_label(enum):
    """The reader's name for a recipe icon; empty for an unknown one."""
    return {
        'PIZZA': _('Food'), 'HEART': _('Heart'), 'STAR': _('Star'),
        'PEOPLE': _('People'), 'NEWS': _('News'), 'IMAGE': _('Images'),
        'MUSIC': _('Music'), 'GAMES': _('Games'), 'TAG': _('Hashtag'),
        'PIN': _('Pin'), 'WEATHER': _('Weather'), 'LEAVES': _('Nature'),
        'SPORT': _('Sports'), 'TRAIN': _('Travel'), 'LAUGH': _('Humor'),
        'SHIELD': _('Safety'), 'IMPORTANT': _('Important'),
        'CODE': _('Code'), 'MICROPHONE': _('Audio'), 'BOOK': _('Books'),
    }.get(enum, '')


def current_icon_label(enum):
    """The label for what a recipe's icon shows: the chef hat stands in
    for a name that is not in the table."""
    return icon_label(str(enum or '').strip().upper()) or _('Chef Hat')


def storage_for(account):
    return FeedRecipeStorage(accounts.account_key(account))


def _words(text, strip_hash=False):
    parts = [part.lower() for part in text.split() if part.strip()]
    return [part.lstrip('#') for part in parts] if strip_hash else parts


class FeedChefBuilderDialog(CloseWhenFeedChefOff, ToastDialog):
    """Edits a copy of a recipe. Cancel drops the copy; Save stores it,
    emits ``saved`` and closes. A new recipe is not stored before Save."""

    __gtype_name__ = 'BabbleFeedChefBuilderDialog'
    __gsignals__ = {'saved': (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, client, account, recipe, is_new=False):
        super().__init__(
            _('New Recipe') if is_new else _('Edit Recipe'),
            width=520, height=720, title_buttons=False)
        self.client = client
        self.account = account
        self.storage = storage_for(account)
        self.recipe = copy.deepcopy(recipe)
        self._is_new = is_new
        self._lists = None
        self._lists_loading = False
        self._initial_list_id = (str(recipe.pantry.list_id)
                                 if recipe.pantry.list_id else None)
        # The "Discard Changes?" alert while it is on screen.
        self.discard_alert = None
        self._syncing = False
        self._icon = recipe.meta.icon
        self.save_button = self.add_header_buttons(
            _('_Cancel'), _('_Save'), self._on_save,
            css='suggested-action')
        page = self.page
        recipe = self.recipe
        self.summary = LiveSummary(self, page)
        self._build_recipe_group(page, recipe)
        self._build_pantry_group(page, recipe)
        self._build_diet_group(page, recipe)
        self.modes = Modes(self, page)
        self._build_kitchen_group(page, recipe)
        actions = Adw.PreferencesGroup()
        # An action row, not a button row: its subtitle carries the live
        # count ("12 of 40 posts match").
        self.preview_row = Adw.ActionRow(
            title=_('_Preview Recipe'), use_underline=True, activatable=True)
        self.preview_row.add_prefix(Gtk.Image.new_from_icon_name(
            'view-reveal-symbolic'))
        self.preview_row.add_suffix(Gtk.Image.new_from_icon_name(
            'go-next-symbolic'))
        connect_weak(self.preview_row, 'activated', self._on_preview)
        actions.add(self.preview_row)
        row = Adw.ButtonRow(title=_('S_hare Recipe'),
                            use_underline=True,
                            start_icon_name='send-to-symbolic')
        connect_weak(row, 'activated', self._on_share)
        actions.add(row)
        page.add(actions)
        self._sync_scope()
        self.watch_feed_chef_key()
        self._sync_subtitles()
        self.modes.sync(force=True)
        self.submit_on_enter(self.save_button, self.name_row, self.include,
                             self.exclude, self.blocklist)
        self._apply_tier()
        # Taken after the widgets hold the recipe's values: the baseline
        # that "unsaved changes" is measured against.
        self._initial = self._state()
        self._watch()
        self._sync_save()
        self.summary.start()
        connect_weak(self, 'close-attempt', self._on_close_attempt)

    def _apply_tier(self):
        """Show or hide the advanced controls for the tier switch.

        Simple tier: name, icon, Posts From (+ List when the scope is a
        list), Include Hashtags, the follow filter, Style (mode +
        slider), Order, the heat expander, Preview/Share. Advanced-only:
        Exclude Hashtags, First Load Window, the whole Diet group and
        every modifier expander but heat. Hidden widgets keep their
        values, so _collect()/_state() are untouched by the tier.
        """
        advanced = self.advanced_row.get_active()
        rows = [self.exclude, self.window, self._diet_group]
        rows += [editor.row for editor in self.editors
                 if editor.kind != 'heat']
        for row in rows:
            row.set_visible(advanced)

    def _on_tier_changed(self, *_args):
        appsettings.settings().set_boolean(
            'feedchef-builder-advanced', self.advanced_row.get_active())
        self._apply_tier()

    def _build_recipe_group(self, page, recipe):
        group = Adw.PreferencesGroup()
        # The tier switch: simple shows the everyday settings, advanced
        # every one. Persisted per user (not per recipe), and toggling
        # it is never an edit (it is not in _state()).
        self.advanced_row = Adw.SwitchRow(
            title=_('Advanced Settings'),
            subtitle=_('Show every recipe setting'))
        self.advanced_row.set_active(appsettings.settings().get_boolean(
            'feedchef-builder-advanced'))
        connect_weak(self.advanced_row, 'notify::active',
                     self._on_tier_changed)
        group.add(self.advanced_row)
        self.name_row = Adw.EntryRow(title=_('Name'))
        self.name_row.set_text(recipe.meta.name)
        group.add(self.name_row)
        group.add(self._build_icon_row())
        page.add(group)

    def _build_icon_row(self):
        """The recipe's icon: shown as the row's prefix, chosen from the
        table of icons in a popover."""
        row = Adw.ActionRow(title=_('Icon'),
                            subtitle=current_icon_label(self._icon))
        self.icon_row = row
        # Decorative: the row's subtitle says what is chosen.
        self.icon_image = Gtk.Image(
            icon_name=icon_name(self._icon),
            accessible_role=Gtk.AccessibleRole.PRESENTATION)
        row.add_prefix(self.icon_image)
        actions = Gio.SimpleActionGroup()
        choose = Gio.SimpleAction.new_stateful(
            'choose', GLib.VariantType.new('s'),
            GLib.Variant.new_string(self._icon.strip().upper()))
        connect_weak(choose, 'activate', self._on_icon_chosen)
        actions.add_action(choose)
        self.insert_action_group('icon', actions)
        grid = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
            min_children_per_line=4, max_children_per_line=6,
            margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
        for enum, icon in ICONS:
            button = Gtk.ToggleButton(
                icon_name=icon, tooltip_text=icon_label(enum),
                action_name='icon.choose',
                action_target=GLib.Variant.new_string(enum))
            button.add_css_class('flat')
            set_accessible_label(button, icon_label(enum))
            grid.append(button)
        self.icon_grid = grid
        self.icon_menu = Gtk.MenuButton(
            icon_name='pan-down-symbolic', valign=Gtk.Align.CENTER,
            popover=Gtk.Popover(child=grid))
        self.icon_menu.add_css_class('flat')
        set_accessible_label(self.icon_menu, _('Choose Icon'))
        row.add_suffix(self.icon_menu)
        row.set_activatable_widget(self.icon_menu)
        return row

    def _on_icon_chosen(self, action, parameter):
        self._icon = parameter.get_string()
        action.set_state(parameter)
        self.icon_image.set_from_icon_name(icon_name(self._icon))
        self.icon_row.set_subtitle(current_icon_label(self._icon))
        self.icon_menu.popdown()
        self._on_edited()

    def _build_pantry_group(self, page, recipe):
        pantry = recipe.pantry
        group = Adw.PreferencesGroup(
            title=_('Pantry'),
            description=_('Where posts come from. Separate hashtags with '
                          'spaces. With included hashtags, only posts with '
                          'at least one of them show; a post with an '
                          'excluded hashtag never does.'))
        self.scope = Adw.ComboRow(
            title=_('Posts From'),
            model=Gtk.StringList.new([scope_label(s) for s in SCOPES]))
        self.scope.set_selected(
            SCOPES.index(pantry.scope) if pantry.scope in SCOPES else 0)
        connect_weak(self.scope, 'notify::selected', self._on_scope_changed)
        group.add(self.scope)
        self.list_row = Adw.ComboRow(title=_('List'))
        group.add(self.list_row)
        self.include = Adw.EntryRow(title=_('Include Hashtags'))
        self.include.set_text(' '.join(pantry.hashtags_include))
        group.add(self.include)
        self.exclude = Adw.EntryRow(title=_('Exclude Hashtags'))
        self.exclude.set_text(' '.join(pantry.hashtags_exclude))
        group.add(self.exclude)
        reach_cfg = pantry.network_reach
        reach_title = _('Only People I Follow')
        if reach_cfg.enabled and reach_cfg.include_unknown:
            # An imported recipe can carry include_unknown, which
            # switches this filter off entirely (strangers are let in
            # on purpose); the switch below starts off for it. Say so,
            # here where the reader can act on it: saving with the
            # switch on clears it (see _apply).
            reach_subtitle = _(
                'This recipe also lets through people you do not '
                'follow. Turn this on to only follow people. Plus '
                'your own posts; boosts are judged by the original '
                'author.')
        elif reach_cfg.enabled and reach_cfg.max_degrees == 0:
            reach_title = _('Only My Own Posts')
            reach_subtitle = _('Boosts are judged by the original '
                               'author.')
        elif reach_cfg.enabled and isinstance(reach_cfg.max_degrees, int) \
                and reach_cfg.max_degrees >= 2:
            reach_subtitle = _(
                'Plus people they follow, and your own posts. Boosts '
                'are judged by the original author.')
        else:
            reach_subtitle = _('Plus your own posts. Boosts are judged '
                               'by the original author.')
        self.reach = Adw.SwitchRow(
            title=reach_title,
            subtitle=reach_subtitle)
        # The switch reads on only when the filter actually filters
        # (enabled, a degree, no include_unknown): an imported recipe
        # with enabled=True but max_degrees=None has the filter off,
        # and an untoggled save must not leave the switch claiming
        # otherwise (the same reading contract.reach_kind uses).
        self.reach.set_active(
            bool(reach_cfg.enabled and reach_cfg.max_degrees is not None
                 and not reach_cfg.include_unknown))
        self._reach_initial = self.reach.get_active()
        group.add(self.reach)
        self.window = _spin(
            _('First Load Window'),
            _('Hours the first load reaches back, cooking older posts '
              'in the background; 0 turns that off'),
            float(pantry.time_window_hours or 0), 0, 12, 1)
        group.add(self.window)
        page.add(group)

    def _build_diet_group(self, page, recipe):
        hard = recipe.diet.hard_filters
        group = Adw.PreferencesGroup(
            title=_('Diet'),
            description=_('Separate words with spaces. Whole words only, '
                          'in the post and its content warning, ignoring '
                          'case.'))
        self.blocklist = Adw.EntryRow(title=_('Blocked Words'))
        self.blocklist.set_text(' '.join(recipe.diet.keyword_blocklist))
        # What the field showed when the dialog opened: while it still
        # shows that, the recipe's own entries stand (an imported entry of
        # several words would be split into words by re-reading it).
        self._blocklist_text = self.blocklist.get_text()
        group.add(self.blocklist)
        # The hard filters: (row, the field of the recipe it sets).
        self._hard_rows = []
        for attr, field, title, subtitle in (
                ('media', 'must_have_media',
                 _('Only Posts With Media'), None),
                ('alt', 'must_have_alt_text',
                 _('Require Alt Text on Media'),
                 _('Posts without media still show')),
                ('sensitive', 'no_sensitive_media',
                 _('Hide Posts Marked Sensitive'),
                 _('Hides posts flagged as sensitive, often those with '
                   'a content warning')),
                ('positive', 'positive_only', _('Only Positive Posts'),
                 _('Hides English and Portuguese posts that read as '
                   'negative'))):
            row = Adw.SwitchRow(title=title, subtitle=subtitle)
            row.set_active(getattr(hard, field))
            group.add(row)
            setattr(self, attr, row)
            self._hard_rows.append((row, field))
        self.min_length = _spin(
            _('Minimum Length'),
            _('In characters of text, links counted in full; 0 turns '
              'it off'),
            float(hard.min_content_length or 0), 0, 5000, 10)
        group.add(self.min_length)
        self._diet_group = group
        page.add(group)

    def _build_kitchen_group(self, page, recipe):
        group = Adw.PreferencesGroup(
            title=_('Kitchen'),
            description=_('How posts are ordered and balanced'))
        self.order = Adw.ComboRow(
            title=_('Order'),
            model=Gtk.StringList.new(
                [_('Most engaging'), _('Newest first')]))
        self.order.set_selected(
            1 if recipe.kitchen.base_sort == 'chronological' else 0)
        group.add(self.order)
        self.editors = modifier_editors()
        # Grouping needs two optional packages; whether they are there is
        # asked without importing them (this runs on the main thread).
        missing = deps.unavailable_reason('numpy', 'kmedoids')
        for editor in self.editors:
            if missing and editor.kind == 'similarity_cluster':
                editor.block(missing)
            editor.load(recipe)
            group.add(editor.row)
        page.add(group)

    # Lists

    def _on_scope_changed(self, _row, _pspec):
        self._sync_scope()
        self._on_edited()

    def _selected_scope(self):
        return SCOPES[self.scope.get_selected()]

    def _sync_scope(self):
        is_list = self._selected_scope() == 'list'
        self.list_row.set_visible(is_list)
        if is_list and self._lists is None and not self._lists_loading:
            self._load_lists()
        elif is_list:
            self._show_lists()

    def _load_lists(self):
        self._lists_loading = True
        self.list_row.set_model(Gtk.StringList.new([_('Loading…')]))
        self.list_row.set_sensitive(False)
        self._sync_save()
        client = self.client
        pages.call_api(
            self, client,
            lambda cb: api_lists.index_async(client, callback=cb),
            self._lists_loaded, _('Could not load lists'),
            finish=self._finish_lists)

    def _finish_lists(self, client, result):
        try:
            return api_lists.index_finish(client, result)
        except GLib.Error:
            self._lists_loading = False
            self.list_row.set_model(Gtk.StringList.new([]))
            raise

    def _lists_loaded(self, data):
        self._lists_loading = False
        self._lists = [item for item in data or [] if item.get('id')]
        clean = self.get_can_close()
        self._syncing = True
        try:
            self._show_lists()
        finally:
            self._syncing = False
        if clean:
            # The row's own choice of its first item is not an edit.
            self._initial = self._state()
        self._on_edited()

    def _show_lists(self):
        lists = self._lists or []
        # An empty combo row reads as broken: say why there is nothing to
        # pick, and that Save waits for a list.
        self.list_row.set_model(Gtk.StringList.new(
            [str(item.get('title') or '') for item in lists]
            or [_('No lists')]))
        self.list_row.set_sensitive(bool(lists))
        if not lists:
            self.list_row.set_subtitle(_('Create a list first'))
            self.list_row.set_selected(0)
            return
        self.list_row.set_subtitle('')
        # A combo row always shows an item once it has some, so a recipe
        # without a list (or whose list is gone) shows the first one: what
        # the reader sees is what Save stores.
        ids = [str(item['id']) for item in lists]
        if self._initial_list_id in ids:
            self.list_row.set_selected(ids.index(self._initial_list_id))

    def _selected_list_id(self):
        """The list the recipe would use, or None. Until the account's
        lists arrive the recipe's own list stands, so that opening the
        dialog is not an edit."""
        if self._lists is None:
            return self._initial_list_id
        selected = self.list_row.get_selected()
        if selected >= len(self._lists):
            # Nothing chosen (Gtk.INVALID_LIST_POSITION is past the end).
            return None
        return str(self._lists[selected]['id'])

    # Unsaved changes

    def _state(self):
        """Everything the reader can edit, comparable with ``==``."""
        return (
            self.name_row.get_text().strip(), self._selected_scope(),
            self._selected_list_id(),
            _words(self.include.get_text(), True),
            _words(self.exclude.get_text(), True),
            self.reach.get_active(), self.window.get_value(),
            _words(self.blocklist.get_text()),
            *(row.get_active() for row, _field in self._hard_rows),
            self.min_length.get_value(), self._icon,
            self.order.get_selected(),
            tuple(editor.state() for editor in self.editors))

    def _watch(self):
        extras = [x for editor in self.editors for x in editor.extras]
        for widgets, signal in (
                ((self.name_row, self.include, self.exclude, self.blocklist),
                 'changed'),
                ([self.reach]
                 + [row for row, _field in self._hard_rows]
                 + [x.widget for x in extras if x.prop == 'active'],
                 'notify::active'),
                ([self.list_row, self.order]
                 + [x.widget for x in extras if x.prop == 'selected'],
                 'notify::selected'),
                ([self.min_length, self.window]
                 + [e.spin for e in self.editors], 'notify::value'),
                ([e.row for e in self.editors], 'notify::enable-expansion')):
            for widget in widgets:
                connect_weak(widget, signal, self._on_edited)

    def _sync_subtitles(self):
        for editor in self.editors:
            editor.sync_subtitle()

    def _on_edited(self, *_args):
        # Before the early return: the subtitles follow a list load too.
        self._sync_subtitles()
        if self._syncing:
            return
        self._sync_save()
        self.summary.changed()
        if not self.modes.syncing:
            self.modes.sync()
        # With can-close off, closing asks first (close-attempt).
        self.set_can_close(self._state() == self._initial)

    def _sync_save(self):
        """Save waits for a list while the scope is List."""
        ready = (self._selected_scope() != 'list'
                 or bool(self._selected_list_id()))
        self.save_button.set_sensitive(ready)
        self.preview_row.set_sensitive(ready)

    def _on_cancel(self, _button):
        # Through close(), so that unsaved edits are asked about.
        self.close()

    def _on_close_attempt(self, _dialog):
        if self.discard_alert is not None:
            return
        alert = Adw.AlertDialog(
            heading=_('Discard Changes?'),
            body=_('Your changes to this recipe will be lost.'))
        alert.add_response('keep', _('_Keep Editing'))
        alert.add_response('discard', _('_Discard'))
        alert.set_response_appearance('discard',
                                      Adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_default_response('keep')
        alert.set_close_response('keep')
        connect_weak(alert, 'response', self._on_discard_response)
        self.discard_alert = alert
        alert.present(self)

    def _on_discard_response(self, _alert, response):
        self.discard_alert = None
        if response == 'discard':
            self.force_close()

    # What the Style and summary controllers ask of the builder

    def has_countable_scope(self):
        """Whether the recipe's source can be counted (a list needs one
        chosen)."""
        return self._selected_scope() != 'list' \
            or bool(self._selected_list_id())

    def current_recipe(self):
        """The recipe the controls describe now (what Save would store)."""
        return self._collect()

    def controls_edited(self):
        """The controls were set from code: the builder follows them as it
        follows the reader's edits."""
        self._on_edited()

    # Collecting

    def _collect(self):
        recipe = self.recipe
        recipe.meta.name = self.name_row.get_text().strip() or _(
            'Untitled Recipe')
        recipe.meta.icon = self._icon
        pantry = recipe.pantry
        pantry.scope = self._selected_scope()
        # Only a list chosen from the loaded ones replaces the recipe's own.
        list_id = self._lists is not None and self._selected_list_id()
        if pantry.scope == 'list' and list_id:
            pantry.list_id = list_id
        pantry.hashtags_include = _words(self.include.get_text(), True)
        pantry.hashtags_exclude = _words(self.exclude.get_text(), True)
        window = int(self.window.get_value())
        pantry.time_window_hours = window if 1 <= window <= 12 else None
        reach = self.reach.get_active()
        # The stored recipe always matches the switch the reader sees:
        # an imported enabled=True with max_degrees=None (filter off)
        # saved with the switch off stores enabled=False, and saving
        # with it on gives it degree 1 and clears include_unknown (the
        # subtitle above disclosed both). A deeper imported degree
        # (>= 2) is kept, and disclosed there.
        pantry.network_reach.enabled = reach
        if reach:
            if pantry.network_reach.max_degrees is None:
                pantry.network_reach.max_degrees = 1
            pantry.network_reach.include_unknown = False
        if self.blocklist.get_text() != self._blocklist_text:
            recipe.diet.keyword_blocklist = _words(self.blocklist.get_text())
        hard = recipe.diet.hard_filters
        for row, field in self._hard_rows:
            setattr(hard, field, row.get_active())
        hard.min_content_length = int(self.min_length.get_value())
        recipe.kitchen.base_sort = ORDERS[self.order.get_selected()]
        for editor in self.editors:
            editor.apply(recipe)
        return recipe

    def _on_save(self, _button):
        recipe = self._collect()
        try:
            # An edit never brings back a recipe deleted meanwhile.
            if self._is_new:
                self.storage.save_recipe(recipe)
            elif not self.storage.update_recipe(recipe):
                self.toast(_('This recipe no longer exists'))
                return
        except Exception as error:
            self.error(_('Could not save the recipe'), error)
            return
        self.emit('saved')
        self.force_close()

    def _on_preview(self, _row):
        """Cook what is on screen, saved or not: a copy goes to the
        preview, so it cannot change the recipe being edited."""
        recipe = copy.deepcopy(self._collect())
        FeedChefPreviewDialog(self.client, self.account,
                              recipe).present(self)

    def _on_share(self, _row):
        """Share Recipe: the link, Copy Link and the QR code of what is on
        screen, saved or not."""
        FeedChefShareDialog(copy.deepcopy(self._collect()),
                            self.account).present(self)
