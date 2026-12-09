# SPDX-License-Identifier: GPL-3.0-or-later
"""Command palette (Ctrl+K): jump to a place, run an action, or search.

Local actions (window ``win.*`` actions) are filtered as you type, and
after a short debounce the query also goes to ``GET /api/v2/search``
with ``resolve=true``, so a pasted remote handle or URL lands in the
same list. Activating a row runs it and closes the palette.
"""

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import GLib, Gtk

from . import feedback, pagenav
from .api import search as api_search
from .i18n import gettext as _
from .weakconnect import connect_weak

SEARCH_DELAY_MS = 300

# (label, action name, string parameter or None, keywords)
ACTIONS = (
    (_('Go to Home'), 'win.goto-place', 'home', 'timeline home feed'),
    (_('Go to Notifications'), 'win.goto-place', 'notifications',
     'notifications mentions alerts bell'),
    (_('Go to Conversations'), 'win.goto-place', 'conversations',
     'conversations direct messages inbox'),
    (_('Go to Bookmarks'), 'win.goto-place', 'bookmarks', 'bookmarks saved'),
    (_('Go to Favorites'), 'win.goto-place', 'favourites',
     'favourites favorites liked'),
    (_('Go to Explore'), 'win.goto-place', 'explore',
     'explore trending discovery'),
    (_('Go to Local Timeline'), 'win.goto-place', 'local',
     'local timeline instance'),
    (_('Compose a Post'), 'win.compose', None, 'compose new post write'),
    (_('Reload'), 'win.reload', None, 'reload refresh'),
    (_('Go Back'), 'win.back', None, 'back previous'),
    (_('Go Home'), 'win.back-home', None, 'home top'),
    (_('Toggle Sidebar'), 'win.toggle-sidebar', None, 'sidebar hide show'),
    (_('Search'), 'win.search', None, 'search find'),
    (_('Announcements'), 'win.announcements', None, 'announcements instance'),
    (_('Draft Posts'), 'win.drafts', None, 'drafts'),
    (_('Scheduled Posts'), 'win.scheduled', None, 'scheduled'),
    (_('Collections'), 'win.collections', None, 'collections'),
    (_('Follow Requests'), 'win.follow-requests', None, 'follow requests'),
    (_('Mutes and Blocks'), 'win.mutes-blocks', None, 'mutes blocks'),
)


def matching_actions(query):
    """Actions whose label or keywords contain *query* (case-insensitive,
    every word). An empty query matches all."""
    words = (query or '').lower().split()
    if not words:
        return list(ACTIONS)
    out = []
    for action in ACTIONS:
        haystack = (action[0] + ' ' + action[3]).lower()
        if all(word in haystack for word in words):
            out.append(action)
    return out


class CommandPalette(feedback.ToastDialog):
    """The Ctrl+K dialog: an entry over a result list."""

    def __init__(self, window):
        super().__init__(_('Command Palette'), 520, 480)
        self._window_ref = window.weak_ref()
        self._search_source = 0
        self._search_token = 0

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                      margin_top=12, margin_bottom=12, margin_start=12,
                      margin_end=12)
        self.entry = Gtk.SearchEntry(placeholder_text=_('Type a command '
                                                        'or search…'))
        connect_weak(self.entry, 'search-changed', self._on_query_changed)
        box.append(self.entry)
        scrolled = Gtk.ScrolledWindow(vexpand=True)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.add_css_class('boxed-list')
        connect_weak(self.list, 'row-activated', self._on_row_activated)
        scrolled.set_child(self.list)
        box.append(scrolled)
        self.set_content(box)
        self._refill([])

    def present(self, parent=None):
        super().present(parent or self._window_ref())
        self.entry.grab_focus()

    def _window(self):
        return self._window_ref()

    def _client(self):
        window = self._window()
        return getattr(window, 'client', None) if window is not None else None

    def _on_query_changed(self, _entry):
        query = self.entry.get_text()
        self._refill([])
        if self._search_source:
            GLib.source_remove(self._search_source)
            self._search_source = 0
        if query.strip() and self._client() is not None:
            self._search_source = GLib.timeout_add(
                SEARCH_DELAY_MS, self._run_server_search, query)

    def _run_server_search(self, query):
        self._search_source = 0
        self._search_token += 1
        token = self._search_token
        client = self._client()
        if client is None:
            return GLib.SOURCE_REMOVE
        weak = self.weak_ref()

        def done(_client, result, _data=None):
            dialog = weak()
            if dialog is None or token != dialog._search_token:
                return
            try:
                payload = api_search.search_finish(client, result)
            except GLib.Error as error:
                dialog.error(_('Search failed'), error)
                return
            dialog._refill(payload or {})

        try:
            api_search.search_async(client, query, callback=done,
                                    resolve='true', limit=10)
        except Exception:
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_REMOVE

    def _refill(self, payload):
        while (row := self.list.get_first_child()) is not None:
            self.list.remove(row)
        for label, name, param, _keywords in matching_actions(
                self.entry.get_text()):
            self._add_row(label, ('action', name, param))
        for account in payload.get('accounts') or []:
            acct = account.get('acct') or account.get('username') or ''
            name = account.get('display_name') or acct
            self._add_row('%s (@%s)' % (name, acct), ('account', account))
        for status in payload.get('statuses') or []:
            author = (status.get('account') or {}).get('acct') or ''
            text = feedback_plain_text(status)
            self._add_row('@%s: %s' % (author, text), ('status', status))
        for tag in payload.get('hashtags') or []:
            self._add_row('#%s' % (tag.get('name') or ''),
                          ('hashtag', tag.get('name') or ''))

    def _add_row(self, label, payload):
        row = Gtk.ListBoxRow()
        row._palette_payload = payload
        row.set_child(Gtk.Label(label=label, xalign=0.0, wrap=True,
                                ellipsize=2))
        self.list.append(row)

    def _on_row_activated(self, _list, row):
        payload = getattr(row, '_palette_payload', None)
        window = self._window()
        if payload is None or window is None:
            return
        self.close()
        kind = payload[0]
        client = self._client()
        if kind == 'action':
            _kind, name, param = payload
            variant = GLib.Variant('s', param) if param is not None else None
            window.activate_action(name, variant)
        elif kind == 'account' and client is not None:
            pagenav.open_profile(self, client, payload[1])
        elif kind == 'status' and client is not None:
            pagenav.open_status(self, client, payload[1])
        elif kind == 'hashtag' and payload[1] and client is not None:
            from .hashtags import push_hashtag
            push_hashtag(self, client, payload[1])


def feedback_plain_text(status):
    """Short plain excerpt of a status for a palette row."""
    from .statustext import parse_content
    text = ' '.join(' '.join(str(seg.get('text', '')).split())
                    for seg in parse_content(status.get('content') or '')
                    if isinstance(seg, dict))
    return ' '.join(text.split())[:80]


def open_palette(window):
    """Present a fresh palette over *window* (Ctrl+K)."""
    palette = CommandPalette(window)
    palette.present(window)
    return palette
