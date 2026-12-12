#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The quick post shortcut's GlobalShortcuts session, against a stub bus.

The Activated signal reaches the application's ``quick-post`` action with
the portal's activation token (an empty string when the portal sent
none), and falls back to ``compose`` where that action is missing; a
signal for another session or another shortcut does nothing; and
ConfigureShortcuts is called on the session's handle, with the token
only when there is one.

Needs no display and no session bus: the bus is a stub that records
calls, and the application is a plain ``Gio.Application`` registered
without an id, so it never touches D-Bus."""

import os
import sys

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

import gi

gi.require_version('Gio', '2.0')

from gi.repository import Gio, GLib

from src import portals

failures = 0


def check(name, condition, detail=None):
    global failures
    if condition:
        print('ok - %s' % name)
    else:
        failures += 1
        print('FAIL - %s%s' % (name, '' if detail is None else ': %r'
                                % (detail,)))


class StubBus:
    def __init__(self):
        self.calls = []
        self.handlers = {}
        self._next = 1

    def signal_subscribe(self, _sender, _iface, member, _path, _arg0,
                         _flags, callback):
        self.handlers[member] = callback
        self._next += 1
        return self._next

    def signal_unsubscribe(self, _sid):
        pass

    def call(self, _name, _path, iface, method, params, *_rest):
        self.calls.append((iface, method, params.unpack()))


HANDLE = '/org/freedesktop/portal/desktop/session/1_1/babble'

app = Gio.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
app.register(None)
quick_posts = []
composes = []
quick_post = Gio.SimpleAction.new(portals.QUICK_POST_ACTION,
                                  GLib.VariantType.new('s'))
quick_post.connect('activate',
                   lambda _a, param: quick_posts.append(param.get_string()))
app.add_action(quick_post)
compose = Gio.SimpleAction.new('compose', None)
compose.connect('activate', lambda _a, _p: composes.append(True))
app.add_action(compose)

bus = StubBus()
session = portals._ShortcutSession(bus, HANDLE, lambda: None)
activated = bus.handlers['Activated']


def fire(handle, shortcut, options=None):
    if options is None:
        params = GLib.Variant('(ost)', (handle, shortcut, 0))
    else:
        params = GLib.Variant('(osta{sv})', (handle, shortcut, 0, options))
    activated(None, None, None, None, 'Activated', params)


fire(HANDLE, portals.QUICK_POST_SHORTCUT,
     {'activation_token': GLib.Variant('s', 'token-1')})
check('the activation token reaches the quick-post action',
      quick_posts == ['token-1'], quick_posts)

fire(HANDLE, portals.QUICK_POST_SHORTCUT, {})
check('without a token the action gets an empty string',
      quick_posts[-1:] == [''], quick_posts)

fire(HANDLE, portals.QUICK_POST_SHORTCUT)
check('a signal without options still opens the composer',
      quick_posts[-1:] == [''] and len(quick_posts) == 3, quick_posts)

fire('/other/session', portals.QUICK_POST_SHORTCUT, {})
fire(HANDLE, 'another-shortcut', {})
check('another session or shortcut does nothing',
      len(quick_posts) == 3 and not composes, quick_posts)

app.remove_action(portals.QUICK_POST_ACTION)
fire(HANDLE, portals.QUICK_POST_SHORTCUT,
     {'activation_token': GLib.Variant('s', 'token-2')})
check('without quick-post the compose action is used',
      composes == [True], composes)

session.configure('token-3')
iface, method, args = bus.calls[-1]
check('ConfigureShortcuts is called on the GlobalShortcuts portal',
      (iface, method) == (portals.SHORTCUTS, 'ConfigureShortcuts'),
      (iface, method))
check('ConfigureShortcuts names the session and passes the token',
      args == (HANDLE, '', {'activation_token': 'token-3'}), args)

session.configure('')
check('without a token ConfigureShortcuts sends no options',
      bus.calls[-1][2] == (HANDLE, '', {}), bus.calls[-1])

check('ConfigureShortcuts needs version 2 of the portal',
      portals.SHORTCUTS_CONFIGURE_VERSION == 2)

sys.exit(1 if failures else 0)
