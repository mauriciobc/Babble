# SPDX-License-Identifier: GPL-3.0-or-later

import collections
import logging
import os
import re
import sys
import threading
import urllib.parse

import gi

from .i18n import gettext as _

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import desktopnotify, portals
# Importing these two is what fills linkhandlers: pluginlinks registers its
# claimer and webcolumn its in-app opener at import. Link routing finds
# them there and imports neither, so the composition root names them here
# instead of leaving it to whatever window.py happens to import. Both were
# already imported at startup; WebKit stays lazy inside webcolumn.
from . import pluginlinks, webcolumn  # noqa: F401
from .statustext import is_web_link
from .weakconnect import connect_weak
from .window import BabbleWindow, ISSUES_URL, PROJECT_URL

# Links the desktop hands over by scheme: FEP-07d7 ``web+ap://`` object
# links, and the ``web+mastodon://`` intents Mastodon's web UI registers
# (``follow?uri=…`` and ``share?text=…``, as its IntentsController reads
# them). Each is turned into something opened inside the window; none of
# them is ever passed on to another handler.
WEB_SCHEMES = ('web+ap', 'web+mastodon')
# Links held before a session exists, and Feed Chef links waiting to be
# read: past this the oldest are dropped.
MAX_PENDING_LINKS = 8

# The longest Feed Chef link read. It is `feedchef.sharecodec.MAX_LINK_CHARS`
# spelled here, because asking the codec would import Feed Chef while it is
# off (a test holds the two equal).
FEEDCHEF_LINK_MAX = 16384

# A server name has a dot (``javascript``, ``localhost`` name no
# instance), or is a bracketed IPv6 literal.
_HOST = re.compile(r'[\w\-]+(?:\.[\w\-]+)+|\[[0-9A-Fa-f:.]+\]')
_ACCT = re.compile(r'@?([^@\s/\\:?#]+)@([\w.\-]+\.[\w\-]+)')


def _https_url(parts):
    """The https URL for the split *parts*: their host, path and query.
    None when there is no host, a ``user@`` part or a malformed port."""
    if '@' in parts.netloc or '\\' in parts.netloc:
        return None
    try:
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host or port == 0:
        return None
    host = '[%s]' % host if ':' in host else host
    if not _HOST.fullmatch(host):
        return None
    netloc = host + (':%d' % port if port is not None else '')
    url = urllib.parse.urlunsplit(
        ('https', netloc, parts.path or '/', parts.query, ''))
    return url if is_web_link(url) else None


def parse_web_uri(uri):
    """What a ``web+ap://`` or ``web+mastodon://`` *uri* asks for.

    ``('resolve', https_url)`` for an object to look up, ``('account',
    'user@host')`` for a profile, ``('share', text)`` for a new post;
    None for anything malformed or not understood."""
    try:
        parts = urllib.parse.urlsplit(uri or '')
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme == 'web+ap':
        # FEP-07d7: the object's https address, scheme swapped.
        url = _https_url(parts)
        return ('resolve', url) if url else None
    if scheme != 'web+mastodon':
        return None
    params = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
    action = parts.netloc.lower()
    if action == 'share':
        return ('share', params.get('text', [''])[0])
    if action != 'follow':
        return None
    target = params.get('uri', [''])[0].strip()
    if target[:5].lower() == 'acct:':
        target = target[5:]
    acct = _ACCT.fullmatch(target)
    if acct:
        return ('account', '%s@%s' % (acct.group(1), acct.group(2).lower()))
    if target[:8].lower() != 'https://':
        return None
    try:
        url = _https_url(urllib.parse.urlsplit(target))
    except ValueError:
        return None
    return ('resolve', url) if url else None


def open_web_target(win, target):
    """Open a :func:`parse_web_uri` *target* in the signed-in *win*."""
    from . import linkrouting, pagenav
    kind, value = target
    if kind == 'share':
        dialog = win.present_composer()
        if dialog is not None:
            dialog.view.prefill_text(value)
    elif kind == 'account':
        # The profile sheet looks the handle up, resolving it remotely.
        pagenav.open_profile(win, win.client, acct=value)
    else:
        # Asked for by name: resolved in the app whatever the
        # aggressive-resolving preference says.
        linkrouting.open_link(win, value, resolve=True)


def migrate_hide_feed_chef(settings):
    """Carry the old `hide-feed-chef` preference over: a reader who had
    hidden Feed Chef gets it turned off, and the old key is reset so this
    runs once. Only a value the user set counts (not the default)."""
    value = settings.get_user_value('hide-feed-chef')
    if value is None:
        return
    if value.get_boolean():
        settings.set_boolean('feed-chef-enabled', False)
    settings.reset('hide-feed-chef')


def migrate_hide_catch_up(settings):
    """Carry the old `hide-catch-up` preference over, as above: a
    reader who had hidden Catch Up gets it turned off, and the old
    key is reset so this runs once. Only a value the user set counts
    (not the default)."""
    value = settings.get_user_value('hide-catch-up')
    if value is None:
        return
    if value.get_boolean():
        settings.set_boolean('catch-up-enabled', False)
    settings.reset('hide-catch-up')


def _feedchef_data_present(data_root, state_root):
    """Whether recipes or history already exist on disk.

    Plain filesystem checks (the roots are the ``babble/feed-chef``
    data dir and the ``babble/feed_chef_logs`` state dir): asking
    Feed Chef itself would import it while it is meant to stay
    unloaded."""
    for root, suffix in ((data_root, '.json'), (state_root, None)):
        for _dirpath, _dirs, files in os.walk(root):
            if any(suffix is None or name.endswith(suffix)
                   for name in files):
                return True
    return False


def migrate_feedchef_default(settings, data_root=None, state_root=None):
    """Keep Feed Chef on for readers who already use it (decision 1).

    `feed-chef-enabled` now defaults to false (Docs/product-decisions.md),
    which would switch off everyone who never wrote the key. Anyone
    with recipes, history or a pinned recipe keeps the feature by
    writing `true` explicitly, once; an explicit choice is never
    overridden. The roots are injectable for tests."""
    if settings.get_user_value('feed-chef-enabled') is not None:
        return
    if settings.get_strv('favorite-feedchef-ids'):
        settings.set_boolean('feed-chef-enabled', True)
        return
    if data_root is None:
        data_root = os.path.join(GLib.get_user_data_dir(), 'babble',
                                 'feed-chef')
    if state_root is None:
        state_root = os.path.join(GLib.get_user_state_dir(), 'babble',
                                  'feed_chef_logs')
    if _feedchef_data_present(data_root, state_root):
        settings.set_boolean('feed-chef-enabled', True)


def _is_feedchef_link(uri):
    """True for ``babble://feedchef?...``. Plain GLib, so the check
    never imports Feed Chef, which may be turned off."""
    try:
        # The host is in the first characters of any link that has one;
        # a megabyte-long URI is never parsed whole here.
        parsed = GLib.Uri.parse(uri[:512], GLib.UriFlags.NONE)
    except GLib.Error:
        return False
    return (parsed.get_host() or '').lower() == 'feedchef'


class BabbleApplication(Adw.Application):
    def __init__(self, version):
        super().__init__(application_id='io.github.mauriciobc.Babble',
                         flags=Gio.ApplicationFlags.DEFAULT_FLAGS |
                         Gio.ApplicationFlags.HANDLES_OPEN,
                         resource_base_path='/io/github/mauriciobc/Babble')
        self.version = version
        self._search_provider = None
        # Links opened before a session exists (web+ap/web+mastodon targets
        # and Feed Chef recipes), as (kind, payload), and the (stack,
        # handler id) waiting for the shell to deliver them.
        self._after_sign_in = []
        self._after_sign_in_handler = None
        # Feed Chef links waiting to be read, oldest first, and whether
        # the one worker thread that reads them is running.
        self._link_lock = threading.Lock()
        self._link_jobs = collections.deque()
        self._link_busy = False
        # Started by D-Bus for a shell search there is no window to keep
        # the service alive between Shell's calls; linger for a while.
        self.set_inactivity_timeout(10000)
        # Buttons on desktop notifications activate these app actions.
        desktopnotify.install_app_actions(self)
        self.connect('open', self.on_open)
        self.create_action('quit', self._on_quit, ['<primary>q'])
        self.create_action('about', self.on_about_action)
        self.create_action('preferences', self.on_preferences_action,
                           ['<primary>comma'])
        # ``app.shortcuts`` and its Ctrl+? accelerator come from
        # AdwApplication, which builds them from the shortcuts-dialog.ui
        # resource; registering one here would replace it.
        self.create_action('plugins', self.on_plugins_action)
        self.create_action('help', self.on_help_action, ['F1'])
        self.create_action('increase-font-size',
                           lambda *a: self.step_text_size(1),
                           ['<primary>plus', '<primary>equal',
                            '<primary>KP_Add'])
        self.create_action('decrease-font-size',
                           lambda *a: self.step_text_size(-1),
                           ['<primary>minus', '<primary>KP_Subtract'])
        self.create_action('reset-font-size',
                           lambda *a: self.step_text_size(0),
                           ['<primary>0', '<primary>KP_0'])
        # No application accelerators: those match before the focused
        # widget, so Page Up/Down never reached a TextView (or the
        # composer). The window installs a local ShortcutController.
        self.create_action('scroll-page-down',
                           lambda *a: self.scroll_page(1))
        self.create_action('scroll-page-up',
                           lambda *a: self.scroll_page(-1))
        opener = Gio.SimpleAction.new('open-notifications',
                                      GLib.VariantType.new('s'))
        opener.connect('activate', self.on_open_notifications)
        self.add_action(opener)
        # The desktop file's jump-list entries: with DBusActivatable the
        # shell activates the app action named like the [Desktop Action].
        self.create_action('compose', self.on_compose_action)
        # The quick post shortcut (GlobalShortcuts portal), with the
        # activation token the portal hands over, '' when it sends none.
        self.create_action(portals.QUICK_POST_ACTION,
                           self.on_quick_post_action, parameter_type='s')
        self.create_action('show-notifications', self.on_open_notifications)
        open_uri = Gio.SimpleAction.new('open-uri', GLib.VariantType.new('s'))
        open_uri.connect('activate', self.on_open_uri)
        self.add_action(open_uri)
        self.set_accels_for_action('win.close-pane', ['<primary>w'])
        self.set_accels_for_action('win.compose', ['<primary>n'])
        self.set_accels_for_action('win.reload', ['<primary>r', 'F5'])
        self.set_accels_for_action('win.toggle-sidebar', ['F9'])
        # Escape is deliberately not here. As an application accelerator
        # it is matched ahead of the focused widget, so it swallowed the
        # Escape that closes a dialog, the one that dismisses the
        # mention list, and every other handler in the app, only to run
        # go_back() -- a no-op unless a page is stacked. Go Back is
        # documented as Alt+Left and stays that way.
        self.set_accels_for_action('win.back', ['<alt>Left'])
        self.set_accels_for_action('win.back-home', ['<alt>Home'])
        self.set_accels_for_action('win.search', ['<primary>f'])
        self.set_accels_for_action('win.palette', ['<primary>k'])
        self.set_accels_for_action('win.show-notifications',
                                   ['<primary><shift>n'])
        for number, tag in enumerate(
                ('home', 'notifications', 'conversations', 'search',
                 'favourites', 'bookmarks', 'hashtags', 'explore',
                 'local'), start=1):
            self.set_accels_for_action(
                "win.goto-place('%s')" % tag, ['<primary>%d' % number])

    def do_startup(self):
        Adw.Application.do_startup(self)
        # Bundled icons (sidebar, bell, compose) live in the gresource;
        # GTK only finds them once the icons tree is registered.
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()) \
            .add_resource_path('/io/github/mauriciobc/Babble/icons')
        # Starts the clock-format read, so it has answered by the time
        # the first timestamps are formatted.
        from . import statustext
        statustext.clock_format()
        from . import appsettings
        migrate_hide_feed_chef(appsettings.settings())
        migrate_feedchef_default(appsettings.settings())
        migrate_hide_catch_up(appsettings.settings())
        from . import pluginhost
        pluginhost.start_if_enabled()

    def do_activate(self):
        self.ensure_window().present()

    def ensure_window(self):
        """The one window callbacks are routed to.

        ``activate`` and ``open`` can both arrive for the same launch,
        and creating a window per dispatch would hand the redirect to a
        window nobody is looking at.
        """
        windows = self.get_windows()
        return windows[0] if windows else BabbleWindow(application=self)

    def _on_quit(self, *_args):
        from . import feedback
        feedback.flush_deferred()
        self.quit()

    def do_shutdown(self):
        # Plugins go first, while the pages they extend are still there.
        from . import pluginhost
        pluginhost.shutdown()
        for win in self.get_windows():
            if hasattr(win, 'streaming'):
                win.streaming.stop()
        # A playing GstPlay freed by interpreter teardown crashes.
        # Only if media was ever played: GStreamer is not imported just
        # to be shut down.
        engine = sys.modules.get(__package__ + '.mediaengine')
        if engine is not None:
            try:
                engine.shutdown_all()
            except Exception:
                logging.exception('media engine shutdown failed')
        Adw.Application.do_shutdown(self)

    def do_dbus_register(self, connection, object_path):
        if not Adw.Application.do_dbus_register(self, connection,
                                                object_path):
            return False
        # GNOME Shell's search provider lives on the application's own
        # bus name, exported as long as the name is held.
        from . import searchprovider
        self._search_provider = searchprovider.SearchProvider(self)
        self._search_provider.register(connection,
                                       searchprovider.OBJECT_PATH)
        return True

    def do_dbus_unregister(self, connection, object_path):
        if self._search_provider is not None:
            self._search_provider.unregister(connection)
            self._search_provider = None
        Adw.Application.do_dbus_unregister(self, connection, object_path)

    def on_open_notifications(self, _action, _param):
        win = self.ensure_window()
        win.present()
        win.show_page('notifications')

    def on_help_action(self, *args):
        win = self.props.active_window
        if win is not None:
            win.open_help()

    def step_text_size(self, direction):
        """Ctrl+plus/minus/0: move the text-size preference."""
        from . import appsettings
        settings = appsettings.settings()
        order = ('small', 'normal', 'large')
        current = order.index(settings.get_string('text-size'))
        index = 1 if direction == 0 else max(
            0, min(len(order) - 1, current + direction))
        settings.set_string('text-size', order[index])

    def scroll_page(self, direction):
        """Page Up/Down scroll the list the focus is not inside of."""
        win = self.props.active_window
        if win is None or isinstance(win.get_focus(), Gtk.Editable) \
                or isinstance(win.get_focus(), Gtk.TextView):
            return
        scrolled = self._find_scrolled(win.navigation_view.get_visible_page())
        if scrolled is None:
            return
        adjustment = scrolled.get_vadjustment()
        adjustment.set_value(adjustment.get_value() + direction
                             * adjustment.get_page_size() * 0.9)

    def _find_scrolled(self, widget):
        if isinstance(widget, Gtk.ScrolledWindow):
            return widget
        child = widget.get_first_child() if widget is not None else None
        while child is not None:
            found = self._find_scrolled(child)
            if found is not None:
                return found
            child = child.get_next_sibling()
        return None

    def on_open(self, _app, files, _n_files, _hint):
        win = self.ensure_window()
        win.present()
        delivered = set()
        paths = []
        for file in files:
            uri = file.get_uri()
            # A scheme handler can be entered more than once for the
            # same redirect (a retry from the browser, a spawned handler
            # racing a D-Bus Open); the window spends each code once
            # regardless, but a duplicate never reaches it either.
            if uri in delivered:
                continue
            delivered.add(uri)
            if file.has_uri_scheme('babble'):
                # Decided without importing Feed Chef, which may be off.
                if _is_feedchef_link(uri):
                    self._open_feedchef_uri(win, uri)
                else:
                    win.on_oauth_callback(uri)
            elif (GLib.Uri.peek_scheme(uri) or '') in WEB_SCHEMES:
                self.open_web_uri(win, uri)
            elif file.is_native() and file.get_path() is not None:
                # "Open With Babble" on an image or a video.
                paths.append(file.get_path())
        if paths:
            win.compose_with_files(paths)

    def _open_feedchef_uri(self, win, uri):
        """Import a Feed Chef recipe from ``babble://feedchef?recipe=``."""
        # The size first: an oversized link is refused whether or not
        # Feed Chef is on, and is never kept for a later Turn On.
        if len(uri) > FEEDCHEF_LINK_MAX:
            win.show_toast(_('Could not read that Feed Chef link'))
            return
        if not win.settings.get_boolean('feed-chef-enabled'):
            self._offer_feedchef(win, (uri,))
            return
        if win.client is None or win.account is None:
            self._queue_after_sign_in(win, ('feedchef', uri))
            return
        # Decoded off the UI thread: the link is untrusted input. One
        # worker reads the links in the order they came. The window is
        # held weakly, so a link read after it closed opens nothing.
        with self._link_lock:
            self._link_jobs.append((win.weak_ref(), uri))
            if len(self._link_jobs) > MAX_PENDING_LINKS:
                self._link_jobs.popleft()
                logging.getLogger(__name__).debug(
                    'links: more than %d waiting, dropped the oldest',
                    MAX_PENDING_LINKS)
            if self._link_busy:
                return
            self._link_busy = True
        threading.Thread(target=self._read_feedchef_links,
                         name='feedchef-link', daemon=True).start()

    def _read_feedchef_links(self):
        """Worker thread: parse each waiting link, oldest first, and hand
        the result to the main loop. Touches no widget, and whatever a
        link does to the parser, the reader still gets an answer (None)."""
        while True:
            with self._link_lock:
                if not self._link_jobs:
                    self._link_busy = False
                    return
                ref, uri = self._link_jobs.popleft()
            try:
                from .feedchef.sharecodec import try_parse_feedchef_uri
                recipe = try_parse_feedchef_uri(uri)
            except Exception:
                logging.getLogger(__name__).debug(
                    'feedchef: link could not be read', exc_info=True)
                recipe = None
            # Default priority, not idle: a busy timer or animation in
            # the main loop starves idle-priority callbacks, and the
            # reader is waiting for this answer.
            GLib.idle_add(self._finish_feedchef, ref, uri, recipe,
                          priority=GLib.PRIORITY_DEFAULT)

    def _finish_feedchef(self, ref, uri, recipe):
        """Main thread: the link was read; the world may have changed
        while the worker was at it, so decide again."""
        win = ref()
        # A destroyed window is gone from the application, whether or not
        # some wrapper still keeps the object alive.
        if win is None or win.in_destruction() \
                or win.get_application() is None:
            return GLib.SOURCE_REMOVE
        if not win.settings.get_boolean('feed-chef-enabled'):
            self._offer_feedchef(win, (uri,))
        elif recipe is None:
            win.show_toast(_('Could not read that Feed Chef link'))
        elif win.client is None or win.account is None:
            self._queue_after_sign_in(win, ('feedchef', uri))
        else:
            from .feedchefimport import present_import
            present_import(win, win.account, recipe)
        return GLib.SOURCE_REMOVE

    def _offer_feedchef(self, win, uris):
        """Feed Chef is off: say so, and offer to turn it on and open
        the links *uris* that were waiting."""
        toast = Adw.Toast(title=_('Feed Chef is turned off'),
                          button_label=_('Turn On'), use_markup=False)
        # The URIs only: the toast must not hold the window.
        connect_weak(toast, 'button-clicked', self._turn_on_feedchef,
                     tuple(uris))
        win.add_toast(toast)

    def _turn_on_feedchef(self, _toast, uris):
        win = self.ensure_window()
        win.settings.set_boolean('feed-chef-enabled', True)
        for uri in uris:
            self._open_feedchef_uri(win, uri)

    def open_web_uri(self, win, uri):
        """Route a ``web+ap://``/``web+mastodon://`` *uri* inside *win*;
        before a session exists it waits for the shell to come up."""
        target = parse_web_uri(uri)
        if target is None:
            return
        if win.client is not None and win.account is not None:
            open_web_target(win, target)
            return
        self._queue_after_sign_in(win, ('web', target))

    def _queue_after_sign_in(self, win, entry):
        """Keep *entry* until a session exists, then open it."""
        new = entry not in self._after_sign_in
        if new:
            self._after_sign_in.append(entry)
            if len(self._after_sign_in) > MAX_PENDING_LINKS:
                del self._after_sign_in[0]
                logging.getLogger(__name__).debug(
                    'links: more than %d waiting for a session, dropped '
                    'the oldest', MAX_PENDING_LINKS)
        stack = win.main_stack
        waiting = self._after_sign_in_handler
        if waiting is not None and waiting[0] is not stack:
            waiting[0].disconnect(waiting[1])
            waiting = None
        if waiting is None:
            self._after_sign_in_handler = (stack, connect_weak(
                stack, 'notify::visible-child-name', self._on_session_page))
        if new and stack.get_visible_child_name() == 'login':
            if entry[0] == 'feedchef':
                win.show_toast(_('Sign in to import this recipe'))
            else:
                # Translators: toast when a web+ap:// or web+mastodon://
                # link is opened before any account is signed in.
                win.show_toast(_('Sign in to open this link'))

    def _on_session_page(self, stack, _pspec):
        win = stack.get_root()
        if stack.get_visible_child_name() != 'shell' \
                or getattr(win, 'client', None) is None \
                or getattr(win, 'account', None) is None:
            return
        stack.disconnect(self._after_sign_in_handler[1])
        self._after_sign_in_handler = None
        pending, self._after_sign_in = self._after_sign_in, []
        links = []
        for kind, payload in pending:
            if kind == 'web':
                open_web_target(win, payload)
            else:
                links.append(payload)
        if links and not win.settings.get_boolean('feed-chef-enabled'):
            # Turned off while they waited: one offer opens them all.
            self._offer_feedchef(win, links)
        else:
            for uri in links:
                self._open_feedchef_uri(win, uri)

    def on_compose_action(self, *_args):
        win = self.ensure_window()
        win.present()
        win.compose_with_files()

    def on_quick_post_action(self, _action, param):
        """The quick post shortcut. The window takes the activation token
        before it is presented: a Wayland compositor gives focus to a
        window that shows one, and may refuse it to one that does not."""
        win = self.ensure_window()
        token = param.get_string()
        if token:
            win.set_startup_id(token)
        win.present()
        win.compose_with_files()

    def on_open_uri(self, _action, param):
        """Open a post, profile or hashtag link inside the window, the
        way a link clicked in a post is routed."""
        from . import linkrouting
        win = self.ensure_window()
        win.present()
        linkrouting.open_link(win, param.get_string())

    def on_about_action(self, *args):
        parent = self.props.active_window
        visible = parent.get_visible_dialog() if parent is not None else None
        # The About dialog is modal and single-purpose: activating
        # app.about again would stack a second one over the first.
        if isinstance(visible, Adw.AboutDialog):
            visible.present(parent)
            return
        about = Adw.AboutDialog(application_name='Babble',
                                application_icon='io.github.mauriciobc.Babble',
                                developer_name='Mauricio Castro',
                                developers=['Mauricio Castro'],
                                version=self.version,
                                copyright='© 2026 Mauricio Castro',
                                translator_credits=_('translator-credits'),
                                license_type=Gtk.License.GPL_3_0,
                                website=PROJECT_URL,
                                issue_url=ISSUES_URL)
        about.present(parent)

    def on_preferences_action(self, *args):
        win = self.props.active_window
        if win is None:
            return
        win.show_preferences()

    def on_plugins_action(self, *args):
        win = self.props.active_window
        if win is None:
            return
        from .pluginspage import present_plugins
        present_plugins(win)

    def create_action(self, name, callback, shortcuts=None,
                      parameter_type=None):
        action = Gio.SimpleAction.new(
            name, GLib.VariantType.new(parameter_type)
            if parameter_type else None)
        action.connect('activate', callback)
        self.add_action(action)
        if shortcuts:
            self.set_accels_for_action(f'app.{name}', shortcuts)


def main(version):
    app = BabbleApplication(version)
    return app.run(sys.argv)
