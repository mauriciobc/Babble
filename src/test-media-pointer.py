#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A real pointer on a slide of a post's carousel that only peeks into
view: the first click reaches what it lands on, because a press never
scrolls the strip (mediatiles.py). The window's focus stays visible after
the keyboard was used, so that case is the one tried.

The pointer and the keys are injected through mutter's RemoteDesktop
interface. Exits 77 without a display or without that interface."""

import os
import sys

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
builddir = os.environ.get('BABBLE_BUILDDIR') or os.path.join(
    os.path.dirname(os.path.abspath(srcdir)), 'build')
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))

os.environ.setdefault('GSETTINGS_SCHEMA_DIR', os.path.join(builddir, 'data'))
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

if not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - needs a headless mutter')
    sys.exit(77)

REMOTE = 'org.gnome.Mutter.RemoteDesktop'
SESSION = REMOTE + '.Session'
bus = Gio.bus_get_sync(Gio.BusType.SESSION)


def call(path, interface, method, parameters):
    return bus.call_sync(REMOTE, path, interface, method, parameters, None,
                         Gio.DBusCallFlags.NONE, 5000, None)


try:
    session = call('/org/gnome/Mutter/RemoteDesktop', REMOTE,
                   'CreateSession', None).unpack()[0]
    call(session, SESSION, 'Start', None)
except GLib.Error as error:
    print('SKIP - no remote desktop interface: %s' % error.message)
    sys.exit(77)

resource = Gio.Resource.load(os.path.join(builddir, 'src', 'babble.gresource'))
resource._register()

from src import mediacache, mediatiles
from src.mediabox import MediaBox

failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s %s' % (name, detail))


def settle(seconds=0.3):
    context = GLib.MainContext.default()
    end = GLib.get_monotonic_time() + int(seconds * 1000000)
    while GLib.get_monotonic_time() < end:
        if not context.iteration(False):
            GLib.usleep(2000)


def inject(method, signature, *values):
    call(session, SESSION, method, GLib.Variant(signature, values))
    settle(0.08)


def point_at(x, y):
    inject('NotifyPointerMotionRelative', '(dd)', -5000.0, -5000.0)
    inject('NotifyPointerMotionRelative', '(dd)', float(x), float(y))


def click():
    inject('NotifyPointerButton', '(ib)', 0x110, True)
    inject('NotifyPointerButton', '(ib)', 0x110, False)
    settle(0.4)


def tab():
    inject('NotifyKeyboardKeysym', '(ub)', Gdk.KEY_Tab, True)
    inject('NotifyKeyboardKeysym', '(ub)', Gdk.KEY_Tab, False)


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


Adw.init()
style = Gtk.CssProvider()
style.load_from_resource('/io/github/mauriciobc/Babble/style.css')
Gtk.StyleContext.add_provider_for_display(
    Gdk.Display.get_default(), style,
    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
Gtk.Settings.get_default().set_property('gtk-enable-animations', False)
mediacache._TextureCache.load = classmethod(
    lambda cls, url, picture, cover=None: None)

ATTACHMENTS = [{'id': str(n), 'type': 'image',
                'url': 'https://example.social/%d.png' % n,
                'description': 'Picture %d' % n,
                'meta': {'original': {'width': 800, 'height': 600}}}
               for n in range(1, 6)]

for target in ('ALT button', 'button in the tile', 'tile'):
    box = MediaBox()
    box.set_media(ATTACHMENTS, False, {})
    opened, pressed = [], []
    box._open = opened.append
    before = Gtk.Button(label='before')
    column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    column.append(before)
    column.append(Adw.Clamp(maximum_size=600, tightening_threshold=600,
                            unit=Adw.LengthUnit.PX, child=box))
    window = Gtk.Window(child=column)
    window.fullscreen()
    window.present()
    settle(1.0)
    strip = box.get_first_child().get_first_child()
    tile = strip.tiles[1]
    alt = next(w for w in walk(tile)
               if isinstance(w, mediatiles.AltButton))
    # Stands for the pause button a playing GIF puts in its tile.
    button = Gtk.Button(label='Pause', halign=Gtk.Align.START,
                        valign=Gtk.Align.START)
    button.connect('clicked', lambda _button, hits: hits.append(True),
                   pressed)
    tile.add_overlay(button)
    settle()
    before.grab_focus()
    tab()
    tab()
    strip.show_slide(0, False)
    before.grab_focus()
    settle()
    check('%s: the keyboard was used' % target, window.get_focus_visible())
    widget = {'ALT button': alt, 'button in the tile': button,
              'tile': tile}[target]
    bounds = widget.compute_bounds(window)[1]
    # The tile's left edge is all that shows of it.
    x = bounds.get_x() + (40 if target == 'tile'
                          else bounds.get_width() / 2)
    point_at(x, bounds.get_y() + bounds.get_height() / 2)
    click()
    popover = alt.get_popover()
    reached = {'ALT button': popover is not None and popover.get_visible(),
               'button in the tile': bool(pressed),
               'tile': opened == [1]}[target]
    check('%s: the first click on a peeking slide reaches it' % target,
          reached, (opened, pressed, strip.strip.offset))
    check('%s: the press did not scroll the strip' % target,
          strip.strip.offset == 0, strip.strip.offset)
    if popover is not None:
        popover.popdown()
        settle()
    window.destroy()
    settle()

call(session, SESSION, 'Stop', None)
if failures:
    print('%d failure(s)' % len(failures))
    sys.exit(1)
print('all media pointer checks passed')
