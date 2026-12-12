#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The command palette: search scoping, submission, and how activating a
result navigates. Exits 77 (skip) without a display."""

import os
# Never the user's real dconf.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk

if not os.environ.get('DISPLAY') \
        and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available for widget rendering')
    sys.exit(77)

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok -', name)
    else:
        failures.append(name)
        print('FAIL -', name, detail)


Adw.init()

from src.palette import CommandPalette, status_excerpt
from src.api import search as api_search
from src import pagenav

# The palette sends no search on every typing pause with resolve: the
# debounced read is local-only, Enter is what asks the server to resolve.
_sends = []
_real_send = api_search.core.send


def _capture_send(client, endpoint, **kwargs):
    _sends.append(kwargs)


api_search.core.send = _capture_send


class StubWindow(Gtk.Window):
    def __init__(self):
        super().__init__()
        self.client = object()  # any non-None holder


window = StubWindow()
palette = CommandPalette(window)

# Partial typing debounces a local search without resolve.
palette.entry.set_text('alice')
palette._on_query_changed(palette.entry)
palette._start_search('alice', False)
check('palette: typing search does not ask the server to resolve',
      len(_sends) == 1 and 'resolve' not in _sends[0]['params'],
      repr(_sends))

# Explicit submission (Enter) resolves, once, and drops the pending
# debounced read.
_before = len(_sends)
palette._on_submit(palette.entry)
check('palette: submitting resolves the query',
      len(_sends) == _before + 1
      and _sends[-1]['params'].get('resolve') == 'true'
      and _sends[-1]['params'].get('q') == 'alice', repr(_sends))
check('palette: submission cancels the pending debounce',
      palette._search_source == 0)

# Closing cancels the pending debounce and the request scope: no late
# search after close.
palette._on_query_changed(palette.entry)
check('palette: typing schedules one debounced search',
      palette._search_source != 0)
palette._on_closed()
check('palette: close cancels the pending debounce',
      palette._search_source == 0)
check('palette: close closes the request scope', palette._scope.closed)
_count = len(_sends)
palette._start_search('late', False)
check('palette: no search sent after close', len(_sends) == _count)

# An empty entry submits nothing.
_count = len(_sends)
palette.entry.set_text('   ')
palette._on_submit(palette.entry)
check('palette: blank submission sends nothing', len(_sends) == _count)

api_search.core.send = _real_send

# Activating a result navigates through the live window, not through the
# dialog that is about to close: the dialog must not be what the
# navigation helper resolves the toplevel from.
_nav_calls = []
_real_open_profile = pagenav.open_profile
pagenav.open_profile = lambda widget, client, account: _nav_calls.append(
    (widget, client, account))
try:
    palette.present(window)
    row = Gtk.ListBoxRow()
    row._palette_payload = ('account', {'acct': 'alice', 'id': '1'})
    palette._on_row_activated(palette.list, row)
finally:
    pagenav.open_profile = _real_open_profile
check('palette: activation navigates from the window',
      len(_nav_calls) == 1 and _nav_calls[0][0] is window
      and _nav_calls[0][2] == {'acct': 'alice', 'id': '1'},
      repr(_nav_calls))

# The excerpt shows readable post text, not segment dicts.
_excerpt = status_excerpt(
    {'content': '<p>Hello <a href="https://x.test/u">world</a> again</p>'})
check('palette: status excerpt is plain text',
      _excerpt == 'Hello world again', repr(_excerpt))

# One home action only: the palette lists no duplicate of win.back-home.
import src.palette as palette_module
check('palette: no duplicate Go Home action',
      not any(a[1] == 'win.back-home' for a in palette_module.ACTIONS)
      and any(a[1] == 'win.goto-place' and a[2] == 'home'
              for a in palette_module.ACTIONS))

sys.exit(1 if failures else 0)
