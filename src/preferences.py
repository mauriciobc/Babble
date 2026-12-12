# SPDX-License-Identifier: GPL-3.0-or-later

"""Preferences dialog (Tuba parity) and the live application of the
appearance settings.

Every row writes straight to GSettings; the window listens for the
changes and applies them without a restart (``apply_style``).
"""

import urllib.parse

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from .i18n import gettext as _

from gi.repository import Adw, GLib, GObject, Gio, Gtk

from . import feedback, portals, webcolumn
from .weakconnect import connect_weak, weak_method
from .api import accounts as api_accounts
from .capabilities import (NOTIFICATION_POLICY_API_VERSION,
                           QUOTES_API_VERSION)
from .notificationcopy import DESKTOP_NOTIFICATION_TYPES
from .entities import (QUOTE_POLICIES as QUOTE_POLICY_CODES,
                       VISIBILITIES as VISIBILITY_CODES)


COLOR_SCHEMES = (
    ('system', _('System'), Adw.ColorScheme.DEFAULT),
    ('light', _('Light'), Adw.ColorScheme.FORCE_LIGHT),
    ('dark', _('Dark'), Adw.ColorScheme.FORCE_DARK),
)

# Languages Babble ships a translation for (po/LINGUAS) plus English,
# each named in its own language. '' follows the system.
INTERFACE_LANGUAGES = (
    ('en', 'English'),
    ('de', 'Deutsch'),
    ('es', 'Español'),
    ('fr', 'Français'),
    ('pt_BR', 'Português (Brasil)'),
)

TEXT_SIZES = (('small', _('Small')), ('normal', _('Normal')),
              ('large', _('Large')))

AUTO_REFRESH_CHOICES = (
    ('0', _('Off')), ('30', _('Every 30 seconds')),
    ('60', _('Every minute')), ('300', _('Every 5 minutes')))

MEDIA_VIEWER_MODES = (
    ('box', _('Box')),
    ('fullscreen', _('Window')))

REMOTE_MEDIA_CHOICES = (
    ('ask', _('Ask Each Time')),
    ('load', _('Always Load')),
    ('never', _('Never Load')))

# Translators: the choices of "Load Media Automatically": a streamed video,
# audio or animated GIF loads at once, loads unless the connection is
# metered (data-limited), or waits for a click.
MEDIA_AUTOLOAD_CHOICES = (
    # Translators: load media automatically, in every case
    ('always', _('Always')),
    ('unmetered', _('Not on Metered Connections')),
    # Translators: never load media automatically
    ('never', _('Never')))

# Labels are this page's; the codes belong to the entity, shared with
# the composer's visibility menu.
_QUOTE_LABELS = {
    'public': _('Everyone'),
    'followers': _('Followers'),
    'nobody': _('Only me'),
}
QUOTE_POLICIES = tuple(
    (code, _QUOTE_LABELS[code]) for code in QUOTE_POLICY_CODES)

_VISIBILITY_LABELS = {
    'public': _('Public'),
    'unlisted': _('Unlisted'),
    'private': _('Followers only'),
    'direct': _('Direct'),
}
VISIBILITIES = tuple(
    (code, _VISIBILITY_LABELS[code]) for code in VISIBILITY_CODES)

# Native names of the languages Mastodon servers commonly offer.
LANGUAGES = (
    ('ar', 'العربية'), ('bg', 'Български'), ('bn', 'বাংলা'),
    ('ca', 'Català'), ('cs', 'Čeština'), ('cy', 'Cymraeg'),
    ('da', 'Dansk'), ('de', 'Deutsch'), ('el', 'Ελληνικά'),
    ('en', 'English'), ('eo', 'Esperanto'), ('es', 'Español'),
    ('et', 'Eesti'), ('eu', 'Euskara'), ('fa', 'فارسی'),
    ('fi', 'Suomi'), ('fr', 'Français'), ('ga', 'Gaeilge'),
    ('gl', 'Galego'), ('he', 'עברית'), ('hi', 'हिन्दी'),
    ('hr', 'Hrvatski'), ('hu', 'Magyar'), ('hy', 'Հայերեն'),
    ('id', 'Bahasa Indonesia'), ('is', 'Íslenska'), ('it', 'Italiano'),
    ('ja', '日本語'), ('ka', 'ქართული'), ('ko', '한국어'),
    ('lt', 'Lietuvių'), ('lv', 'Latviešu'), ('ms', 'Bahasa Melayu'),
    ('nb', 'Norsk bokmål'), ('nl', 'Nederlands'), ('nn', 'Norsk nynorsk'),
    ('pl', 'Polski'), ('pt', 'Português'), ('ro', 'Română'),
    ('ru', 'Русский'), ('sk', 'Slovenčina'), ('sl', 'Slovenščina'),
    ('sq', 'Shqip'), ('sr', 'Српски'), ('sv', 'Svenska'),
    ('ta', 'தமிழ்'), ('th', 'ไทย'), ('tr', 'Türkçe'),
    ('uk', 'Українська'), ('vi', 'Tiếng Việt'), ('zh', '中文'),
)

# Notification types announced on the desktop; the order is the order
# of the rows. Labels live in notificationcopy.py.
NOTIFICATION_TYPES = DESKTOP_NOTIFICATION_TYPES

# CSS classes the window carries for the appearance toggles.
STYLE_CLASSES = {
    'larger-line-height': 'large-line-height',
    'enlarge-custom-emojis': 'enlarge-emoji',
    'scale-emoji-hover': 'scale-emoji-hover',
}
STYLE_KEYS = ('color-scheme', 'text-size', 'darken-images-on-dark-mode',
              *STYLE_CLASSES)


# Live appearance

def apply_color_scheme(settings):
    scheme = dict((nick, value) for nick, _l, value in COLOR_SCHEMES)[
        settings.get_string('color-scheme')]
    Adw.StyleManager.get_default().set_color_scheme(scheme)


def apply_style(window, settings):
    """Sync the window's CSS classes and the colour scheme with the
    settings: ``text-small``/``text-large``, ``large-line-height``,
    ``enlarge-emoji``, ``scale-emoji-hover`` and ``darken-media`` (the
    dark style with the darken toggle on)."""
    apply_color_scheme(settings)
    for name in ('text-small', 'text-large'):
        window.remove_css_class(name)
    size = settings.get_string('text-size')
    if size != 'normal':
        window.add_css_class('text-%s' % size)
    for key, css_class in STYLE_CLASSES.items():
        if settings.get_boolean(key):
            window.add_css_class(css_class)
        else:
            window.remove_css_class(css_class)
    darken = settings.get_boolean('darken-images-on-dark-mode') \
        and Adw.StyleManager.get_default().get_dark()
    if darken:
        window.add_css_class('darken-media')
    else:
        window.remove_css_class('darken-media')


# Server-side posting defaults

def sync_posting_defaults(window, key, settings):
    """Mirror a changed posting default to the account's server
    preferences (PATCH /api/v1/accounts/update_credentials), the way
    Tuba does. Only called for changes the user makes."""
    client = window.client
    if client is None or not client.token:
        return
    form = {}
    if key == 'default-visibility':
        value = settings.get_string(key)
        if value not in ('public', 'unlisted', 'private'):
            return   # 'direct' is not a server default
        form['source[privacy]'] = value
    elif key == 'default-language':
        value = settings.get_string(key)
        if not value:
            return
        form['source[language]'] = value
    elif key == 'default-sensitive':
        form['source[sensitive]'] = 'true' if settings.get_boolean(key) \
            else 'false'
    elif key == 'default-quote-policy':
        if not client.is_supported(QUOTES_API_VERSION):
            return   # no such preference before Mastodon 4.5.0
        form['source[quote_policy]'] = settings.get_string(key)
    else:
        return

    def done(_client, result, _data=None):
        try:
            api_accounts.update_credentials_finish(client, result)
        except GLib.Error as error:
            feedback.report_error(window, _('Could not update the server preferences'),
                               error)

    api_accounts.update_credentials_async(client, form, callback=done)


# Dialog

class PreferencesDialog(Adw.PreferencesDialog):
    """Preferences of the app and, when signed in, of the account."""

    __gtype_name__ = 'BabblePreferencesDialog'

    def __init__(self, window):
        # Six pages of settings: searchable, so a row can be found by its
        # name instead of hunted for down the list.
        super().__init__(title=_('Preferences'), search_enabled=True)
        self.window = window
        self.settings = window.settings
        self.add(self._appearance_page())
        self.add(self._reading_page())
        self.add(self._home_page())
        self.add(self._timelines_page())
        if window.client is not None:
            self.add(self._posting_page())
        self.add(self._notifications_page())

    # Row builders

    def _switch(self, group, key, title, subtitle=None, invert=False):
        row = Adw.SwitchRow(title=title, subtitle=subtitle or '',
                            use_underline=True)
        self.settings.bind(
            key, row, 'active',
            Gio.SettingsBindFlags.INVERT_BOOLEAN if invert
            else Gio.SettingsBindFlags.DEFAULT)
        group.add(row)
        return row

    def _combo_enum(self, group, key, title, choices, subtitle=None,
                    sync=False):
        """ComboRow over an enum GSettings key; *choices* is
        (nick, label)… in schema order (0-based).

        ``settings.bind`` cannot attach an enum key to ``selected``
        (GIO treats the key as type ``s``), and PyGObject's
        ``bind_with_mapping`` does not marshal the ``GValue`` out-param,
        so the index is synced with ``get_enum`` / ``set_enum``.
        """
        row = Adw.ComboRow(
            title=title, subtitle=subtitle or '', use_underline=True,
            model=Gtk.StringList.new([choice[1] for choice in choices]))
        row.set_selected(self.settings.get_enum(key))
        connect_weak(row, 'notify::selected', self._on_enum_selected,
                           key, sync)
        connect_weak(self.settings, 'changed::' + key,
                           self._on_enum_setting_changed, row)
        group.add(row)
        return row

    def _on_enum_selected(self, row, _pspec, key, sync):
        index = row.get_selected()
        if index != self.settings.get_enum(key):
            self.settings.set_enum(key, index)
            if sync:
                self._sync(key)

    def _on_enum_setting_changed(self, settings, key, row):
        row.set_selected(settings.get_enum(key))

    def _toggle_enum(self, group, key, title, choices, subtitle=None):
        """Row with a toggle group for an enum key of two short choices;
        *choices* is (nick, label)… in schema order. A combo row is for
        three or more."""
        row = Adw.ActionRow(title=title, subtitle=subtitle or '',
                            use_underline=True)
        toggles = Adw.ToggleGroup(valign=Gtk.Align.CENTER)
        for nick, label in choices:
            toggles.add(Adw.Toggle(name=nick, label=label))
        row.add_suffix(toggles)
        row.set_activatable_widget(toggles)
        nicks = [choice[0] for choice in choices]
        toggles.set_active_name(nicks[self.settings.get_enum(key)])
        connect_weak(toggles, 'notify::active-name',
                           self._on_toggle_selected, key, nicks)
        connect_weak(self.settings, 'changed::' + key,
                           self._on_toggle_setting_changed, toggles, nicks)
        group.add(row)
        return row

    def _on_toggle_selected(self, toggles, _pspec, key, nicks):
        index = nicks.index(toggles.get_active_name())
        if index != self.settings.get_enum(key):
            self.settings.set_enum(key, index)

    def _on_toggle_setting_changed(self, settings, key, toggles, nicks):
        toggles.set_active_name(nicks[settings.get_enum(key)])

    def _combo_string(self, group, key, title, choices, subtitle=None):
        """ComboRow over a plain string key; *choices* is (nick, label)…
        Used when the value set is open-ended (e.g. interface language)."""
        nicks = [choice[0] for choice in choices]
        row = Adw.ComboRow(
            title=title, subtitle=subtitle or '', use_underline=True,
            model=Gtk.StringList.new([choice[1] for choice in choices]))
        current = self.settings.get_string(key)
        row.set_selected(nicks.index(current) if current in nicks else 0)

        connect_weak(row, 'notify::selected', self._on_combo_selected,
                           key, nicks)
        # Follow outside changes (e.g. dconf-editor).
        connect_weak(self.settings, 'changed::' + key,
                           self._on_combo_setting_changed, row, nicks)
        group.add(row)
        return row

    def _on_combo_selected(self, row, _pspec, key, nicks):
        value = nicks[row.get_selected()]
        if value != self.settings.get_string(key):
            self.settings.set_string(key, value)

    def _on_combo_setting_changed(self, settings, key, row, nicks):
        if settings.get_string(key) in nicks:
            row.set_selected(nicks.index(settings.get_string(key)))

    # Pages

    def _appearance_page(self):
        page = Adw.PreferencesPage(
            title=_('Appearance'),
            icon_name='preferences-desktop-appearance-symbolic',
            name='appearance')

        appearance = Adw.PreferencesGroup()
        row = self._combo_string(
            appearance, 'interface-language', _('_Language'),
            [('', _('System language'))] + list(INTERFACE_LANGUAGES),
            subtitle=_('Takes effect the next time Babble starts'))
        connect_weak(row, 'notify::selected',
                           self._on_interface_language_selected)
        self._combo_enum(appearance, 'color-scheme', _('_Color Scheme'),
                         [(n, label) for n, label, _v in COLOR_SCHEMES])
        self._combo_enum(
            appearance, 'text-size', _('_Text Size'), TEXT_SIZES,
            subtitle=_('Set the text size used in the interface'))
        self._switch(appearance, 'larger-line-height', _('Large Line _Height'),
                     _('Increase the line height in posts'))
        self._switch(appearance, 'dim-trivial-notifications',
                     _('Dimmed Trivial _Notifications'),
                     _('Notifications like favorites and boosts will be less visible'))
        self._switch(appearance, 'translucent-sidebar',
                     _('T_ranslucent Sidebar'),
                     _('Blur the desktop behind the sidebar. '
                       'Needs a compositor that supports background blur'))
        page.add(appearance)

        images = Adw.PreferencesGroup(title=_('Images and Emojis'))
        self._switch(images, 'darken-images-on-dark-mode',
                     _('Darkened _Images in Dark Mode'))
        self._switch(images, 'enlarge-custom-emojis',
                     _('Large Custom _Emojis'))
        self._switch(images, 'scale-emoji-hover',
                     _('Custom Emoji _Zoom on Hover'),
                     _('Slightly increases the size of custom emojis '
                       'when you hover over them'))
        page.add(images)
        return page

    def _reading_page(self):
        page = Adw.PreferencesPage(
            title=_('Reading'), icon_name='view-paged-symbolic',
            name='reading')

        posts = Adw.PreferencesGroup(title=_('Posts'))
        self._switch(posts, 'collapse-long-posts',
                     _('Collapsed _Long Posts'))
        self._switch(posts, 'show-spoilers', _('S_poilers'),
                     _('Reveal posts with a content warning'))
        self._switch(posts, 'show-preview-cards',
                     _('Link Preview _Cards'))
        self._switch(posts, 'bluesky-native', _('Blues_ky Posts'),
                     _('Bluesky links open in Babble, which contacts '
                       'Bluesky’s servers'))
        self._switch(posts, 'show-interaction-counters',
                     _('_Interaction Counters'),
                     _('Reply, boost and favorite counts on post actions'))
        self._switch(posts, 'show-action-bar',
                     _('Post _Actions on Timelines'),
                     _('Actions stay available in each post’s menu'))
        page.add(posts)

        media = Adw.PreferencesGroup(title=_('Media'))
        self._switch(media, 'letterbox-media', _('Letterboxed _Media'),
                     _('Scale down and letterbox media to fill the '
                       'image containers instead of cropping them'))
        self._toggle_enum(
            media, 'media-viewer-mode', _('Photo _Viewer'),
            MEDIA_VIEWER_MODES,
            subtitle=_('How a photo opens in the viewer: as a box over '
                       'the window, or filling it'))
        self._combo_enum(
            media, 'remote-media', _('Media From _Other Servers'),
            REMOTE_MEDIA_CHOICES,
            subtitle=_('Loading media your server has no copy of lets the '
                       'author’s server see your IP address'))
        self._switch(media, 'show-sensitive-media', _('_Sensitive Media'),
                     _('Reveal sensitive media instead of hiding it '
                       'behind a warning'))
        self._switch(media, 'autoplay-animated-media',
                     _('Autoplay Animated Me_dia'),
                     _('Play animated GIFs by themselves. Reduced motion '
                       'and power saving always stop them'))
        self._switch(media, 'inline-animated-media',
                     _('Play A_nimated GIFs in Timelines'),
                     _('Plays one at a time. Uses more memory'))
        self._combo_enum(
            media, 'media-autoload', _('Load Media Automaticall_y'),
            MEDIA_AUTOLOAD_CHOICES,
            subtitle=_('For video, audio and animated GIFs. Images always '
                       'load'))
        page.add(media)

        page.add(self._links_group())
        if self.window.client is not None:
            page.add(self._filters_group())
        return page

    def _home_page(self):
        page = Adw.PreferencesPage(
            title=_('Home'), icon_name='go-home-symbolic', name='home')

        home = Adw.PreferencesGroup(title=_('Home Timeline'))
        self._switch(home, 'hide-replies-non-follows',
                     _('Hidden Replies From Non-_Follows'),
                     _('On the home timeline, hide posts that are replies '
                       'from accounts you do not follow'))
        self._switch(home, 'hide-boosts-home', _('Hidden Boosts on _Home'),
                     _('On the home timeline, show only posts and replies '
                       'by the people you follow, without their boosts'))
        self._switch(home, 'hide-direct-home',
                     _('Hide Direct _Messages on Home'),
                     _('Do not show direct messages in the home timeline'))
        self._switch(home, 'hide-quotes-home',
                     _('Hide _Quote Posts on Home'),
                     _('Do not show quote posts in the home timeline'))
        self._switch(home, 'hide-all-replies-home',
                     _('Hide _All Replies on Home'),
                     _('Do not show any replies in the home timeline'))
        self._switch(home, 'resume-reading-position',
                     _('Remembered _Reading Position'),
                     _('Reopen the home timeline at the post you were '
                       'reading, with a button for newer posts'))
        self._switch(home, 'sync-home-reading-position',
                     _('Sync Reading _Position'),
                     _('Also store the home position on the server, '
                       'so another device can resume there. Off by '
                       'default; a local position is never moved '
                       'backwards'))
        page.add(home)
        return page

    def _links_group(self):
        links = Adw.PreferencesGroup(title=_('Links'))
        self._switch(links, 'strip-tracking',
                     _('_Tracking Parameter Removal'),
                     _('This option can lead to broken links when enabled'))
        self._switch(links, 'aggressive-resolving',
                     _('R_emote Links in Babble'),
                     _('Open links to posts and profiles on other '
                       'servers inside the app'))
        if webcolumn.available():
            web = self._switch(links, 'open-links-in-app',
                               _('_Web Links Beside the Timeline'),
                               _('Show other links in a column instead of '
                                 'the browser. Pages keep no cookies once '
                                 'Babble closes'))
            script = self._switch(links, 'web-javascript',
                                  _('_JavaScript on Web Pages'),
                                  _('Many sites do not work without it'))
            web.bind_property('active', script, 'sensitive',
                              GObject.BindingFlags.SYNC_CREATE)
        self._switch(links, 'offer-copied-links',
                     _('Copied Link S_uggestions'),
                     _('Check the clipboard for post and profile links '
                       'when Babble is focused'))
        return links

    def _reminders_group(self):
        reminders = Adw.PreferencesGroup(title=_('Boosts and Reminders'))
        self._switch(reminders, 'advanced-boost-dialog',
                     _('Advanced Boost _Dialog'),
                     _('Change boost visibility, quote and confirm boosting'))
        self._switch(reminders, 'reply-to-old-post-reminder',
                     _('Old Post Reply _Warning'))
        self._switch(reminders, 'copy-private-link-reminder',
                     _('Private Post Lin_k Warning'))
        self._switch(reminders, 'boost-alt-text-reminder',
                     _('Missing Alt Text _Boost Warning'))
        return reminders

    def _background_group(self):
        background = Adw.PreferencesGroup(title=_('Background'))
        row = self._switch(background, 'work-in-background',
                           _('Background _Mode'),
                           _('Keep running after the window is '
                             'closed to deliver notifications'))
        connect_weak(row, 'notify::active', self._on_background_toggled)
        self._shortcut_row = self._switch(
            background, 'global-shortcut', _('_Quick Post Shortcut'),
            _('Open the composer from anywhere with a system-wide '
              'shortcut, which can be changed in the system settings'))
        # Shown only once the GlobalShortcuts portal is known to exist.
        self._shortcut_row.set_visible(False)
        # The system's screen for changing it needs version 2 of the
        # portal, and a bound shortcut to change.
        self._shortcut_button = Adw.ButtonRow(
            title=_('_Change Shortcut…'), use_underline=True, visible=False)
        self.settings.bind('global-shortcut', self._shortcut_button,
                           'sensitive', Gio.SettingsBindFlags.GET)
        connect_weak(self._shortcut_button, 'activated',
                     self._on_change_shortcut)
        background.add(self._shortcut_button)
        portals.portal_version(portals.SHORTCUTS,
                               weak_method(self._on_shortcut_portal))
        return background

    def _filters_group(self):
        group = Adw.PreferencesGroup(
            title=_('Filters'),
            description=_('Hide or warn about posts that match keywords, '
                          'on every device you use'))
        row = Adw.ActionRow(title=_('Mana_ge Filters'), use_underline=True,
                            subtitle=_('Create, edit and delete filters'),
                            activatable=True)
        row.add_suffix(Gtk.Image(
            icon_name='go-next-symbolic',
            accessible_role=Gtk.AccessibleRole.PRESENTATION))
        connect_weak(row, 'activated', self._on_filters_activated)
        group.add(row)
        return group

    def _on_interface_language_selected(self, _row, _pspec):
        self.add_toast(Adw.Toast(
            title=_('Restart Babble to use the new language')))

    def _on_background_toggled(self, row, _pspec):
        if row.get_active():
            self.window.request_background()

    def _on_shortcut_portal(self, version):
        self._shortcut_row.set_visible(version > 0)
        self._shortcut_button.set_visible(
            version >= portals.SHORTCUTS_CONFIGURE_VERSION)

    def _on_change_shortcut(self, _row):
        if not self.window.configure_global_shortcut():
            self.add_toast(Adw.Toast(
                title=_('The shortcut is still being set up')))

    def _timelines_page(self):
        page = Adw.PreferencesPage(title=_('Timelines'),
                                   icon_name='view-list-symbolic',
                                   name='timelines')
        live = Adw.PreferencesGroup(title=_('Live Updates'))
        stream = self._switch(live, 'live-updates', _('Li_ve Timelines'),
                              _('Receive new posts and notifications in real time'))
        public = self._switch(
            live, 'public-live-updates', _('Live _Public Timelines'),
            _('This will increase memory usage when browsing high traffic timelines'))
        stream.bind_property('active', public, 'sensitive',
                             GObject.BindingFlags.SYNC_CREATE)
        refresh = Adw.PreferencesGroup(
            title=_('Refresh'),
            description=_('Used while live updates are off or unavailable'))
        self._combo_string(refresh, 'auto-refresh', _('_Automatic Refresh'),
                           AUTO_REFRESH_CHOICES)
        sidebar = Adw.PreferencesGroup(
            title=_('Sidebar'),
            description=_('Choose which timelines the sidebar offers'))
        self._switch(sidebar, 'catch-up-enabled', _('_Catch Up'),
                     _('Summarize what you missed in your home timeline'))
        # No mnemonic: `_F` would clash with Federated Timeline on this page.
        # Translators: the subtitle of the Feed Chef switch; "restart" is
        # the app, not the computer
        self._switch(sidebar, 'feed-chef-enabled', _('Feed Chef'),
                     _('Recipe timelines; uses more memory and network. '
                       'Turning it off closes its pages now and frees the '
                       'rest after a restart'))
        self._switch(sidebar, 'hide-trending', _('_Explore'),
                     _('Show posts trending on your server'), invert=True)
        self._switch(sidebar, 'hide-local', _('_Local Timeline'),
                     _('Show posts from your server'), invert=True)
        self._switch(sidebar, 'hide-federated', _('_Federated Timeline'),
                     _('Show posts from all known servers'), invert=True)
        from .windowplaces import SHOW_RESTRICTED_KEY
        self._restricted_row = self._switch(
            sidebar, SHOW_RESTRICTED_KEY, _('Disabled _Timelines'),
            _('Your server has turned these timelines off, but this '
              'account may still read them'))
        self._restricted_row.set_visible(self._restricted_feeds_available())
        page.add(live)
        page.add(refresh)
        page.add(sidebar)

        boosts = Adw.PreferencesGroup(title=_('Boosts'))
        self._switch(boosts, 'boosts-carousel', _('_Boosts Carousel'),
                     _('When a page of posts is mostly boosts, fold them '
                       'into a horizontal carousel instead of one row each. '
                       'Applies to timelines opened afterwards'))
        self._switch(boosts, 'dedupe-boosts', _('Si_ngle Boost per Post'),
                     _('Show only the first boost of a post that several '
                       'people boosted. Applies to timelines opened '
                       'afterwards'))
        page.add(boosts)
        return page

    def _restricted_feeds_available(self):
        """Whether the server closed a public timeline this account may
        still read, the only case the opt-in above applies to."""
        from .streaming import FEED_RESTRICTED, public_feed_access
        client = getattr(self.window, 'client', None)
        if client is None:
            return False
        access = public_feed_access(client, self.window.account)
        return FEED_RESTRICTED in access.values()

    def _posting_page(self):
        page = Adw.PreferencesPage(title=_('Posting'),
                                   icon_name='document-edit-symbolic',
                                   name='posting')
        group = Adw.PreferencesGroup(
            title=_('Defaults for New Posts'),
            description=_('Changes are also saved to your server preferences'))
        self._combo_enum(group, 'default-visibility',
                         _('Default _Visibility'), VISIBILITIES,
                         sync=True)
        # Quote posts are Mastodon 4.5.0: older servers ignore
        # source[quote_policy], so the row would read as saved and do
        # nothing. A server that says nothing is told no
        # (when_unknown=False); the row is a visible promise.
        self.quote_policy_row = None
        if self.window.client.is_supported(QUOTES_API_VERSION):
            self.quote_policy_row = self._combo_enum(
                group, 'default-quote-policy',
                _('Default _Quote Policy'), QUOTE_POLICIES,
                # There is no per-post quote policy in the API:
                # the only place it is set is the account's own
                # source preferences, which is where this is
                # sent. Say so, rather than letting the row
                # read as a Babble-side switch.
                subtitle=_('Saved to your server preferences, so it '
                            'applies to every new post'),
                sync=True)
        self._language_row(group)
        row = self._switch(group, 'default-sensitive',
                           _('Media Marked _Sensitive'))
        connect_weak(row, 'notify::active', self._on_sensitive_toggled)

        instance = (self.window.account or {}).get('instance', '')
        server = Adw.PreferencesGroup()
        server_row = Adw.ActionRow(
            title=_('Server _Preferences'), use_underline=True,
            subtitle=urllib.parse.urlsplit(instance).netloc or instance,
            activatable=True)
        server_row.add_suffix(Gtk.Image(
            icon_name='adw-external-link-symbolic',
            accessible_role=Gtk.AccessibleRole.PRESENTATION))
        connect_weak(server_row, 'activated',
                           self._on_server_activated, instance)
        server.add(server_row)
        page.add(group)
        page.add(self._reminders_group())
        page.add(server)
        return page

    def _on_sensitive_toggled(self, _row, _pspec):
        self._sync('default-sensitive')

    def _on_server_activated(self, _row, instance):
        uri = '%s/settings/preferences' % instance

        def launched(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error as error:
                # Without a callback the refusal is silent, and the row
                # looks like it did nothing. The wording is the one
                # window.open_url already uses, so it is one string.
                feedback.report_error(self, _('Could not open the web browser'),
                                   error)

        launcher = Gtk.UriLauncher.new(uri)
        launcher.launch(self.window, None, launched)

    def _language_row(self, group):
        codes = [''] + [code for code, _n in LANGUAGES]
        labels = [_('System language')] + [name for _c, name in LANGUAGES]
        row = Adw.ComboRow(title=_('Default _Language'), use_underline=True,
                           model=Gtk.StringList.new(labels))
        current = self.settings.get_string('default-language')
        row.set_selected(codes.index(current) if current in codes else 0)

        connect_weak(row, 'notify::selected',
                           self._on_language_selected, codes)
        group.add(row)

    def _on_language_selected(self, row, _pspec, codes):
        value = codes[row.get_selected()]
        if value != self.settings.get_string('default-language'):
            self.settings.set_string('default-language', value)
            self._sync('default-language')

    def _sync(self, key):
        sync_posting_defaults(self.window, key, self.settings)

    def _notifications_page(self):
        page = Adw.PreferencesPage(title=_('Notifications'),
                                   icon_name='preferences-system-notifications-symbolic',
                                   name='notifications')
        desktop = Adw.PreferencesGroup(
            title=_('Desktop Notifications'),
            description=_('Announced while the window is not focused'))
        for kind, title, subtitle in NOTIFICATION_TYPES:
            row = Adw.SwitchRow(title=title, subtitle=subtitle or '')
            row.set_active(kind in self.settings.get_strv(
                'desktop-notification-types'))
            connect_weak(row, 'notify::active', self._on_type_toggled,
                               kind)
            desktop.add(row)
        self._switch(
            desktop, 'group-desktop-notifications', _('Grouped _Notifications'),
            _('Combine notifications of the same type and post into one'))
        page.add(desktop)

        self.policy_row = None
        # Notification filtering is Mastodon 4.3.0. An unproven server
        # keeps the row (when_unknown=True): the dialog says plainly that
        # the server cannot filter, and this page can be built before
        # the instance document has arrived.
        if self.window.client is not None and self.window.client.is_supported(
                NOTIFICATION_POLICY_API_VERSION, when_unknown=True):
            server = Adw.PreferencesGroup(title=_('Server'))
            self.policy_row = policy = Adw.ActionRow(
                title=_('Notification _Filtering'), use_underline=True,
                subtitle=_('Choose whose notifications reach you'),
                activatable=True)
            policy.add_suffix(Gtk.Image(
                icon_name='go-next-symbolic',
                accessible_role=Gtk.AccessibleRole.PRESENTATION))
            connect_weak(policy, 'activated', self._on_policy_activated)
            server.add(policy)
            page.add(server)
        page.add(self._background_group())
        return page

    def _on_type_toggled(self, row, _pspec, kind):
        enabled = list(self.settings.get_strv('desktop-notification-types'))
        if row.get_active() and kind not in enabled:
            enabled.append(kind)
        elif not row.get_active() and kind in enabled:
            enabled.remove(kind)
        self.settings.set_strv('desktop-notification-types', enabled)

    def _on_policy_activated(self, _row):
        from .notificationpolicy import present_notification_policy
        present_notification_policy(self, self.window.client)

    def _on_filters_activated(self, _row):
        from .filters import present_filters
        present_filters(self, self.window.client)


def present_preferences(window):
    """The preferences dialog for *window*, reusing the open one.

    ``app.preferences`` can be activated while the dialog is already up.
    A second instance would be a second window over the first, with two
    views writing the same settings, so the visible one is raised
    instead."""
    visible = window.get_visible_dialog()
    if isinstance(visible, PreferencesDialog):
        visible.present(window)
        return visible
    dialog = PreferencesDialog(window)
    dialog.present(window)
    return dialog
