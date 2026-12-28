#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Attachments a server should not send (mediabox.py): a field of the
wrong type or one that cannot be encoded raises nothing, and a build that
fails does not leave half a box behind.

Exits 77 when no display is available."""

import os
import sys

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
builddir = os.environ.get('BABBLE_BUILDDIR') or os.path.join(
    os.path.dirname(os.path.abspath(srcdir)), 'build')
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

os.environ.setdefault('GSETTINGS_SCHEMA_DIR', os.path.join(builddir, 'data'))
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gio, GLib, Gtk

if not os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available for widget rendering')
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


def settle(seconds=0.1):
    context = GLib.MainContext.default()
    end = GLib.get_monotonic_time() + int(seconds * 1000000)
    while GLib.get_monotonic_time() < end:
        if not context.iteration(False):
            GLib.usleep(2000)


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


Adw.init()
mediacache._TextureCache.load = classmethod(
    lambda cls, url, picture, cover=None: None)


def media(number, **fields):
    return {'id': str(number), 'type': 'image',
            'url': 'https://example.social/%d.png' % number,
            'description': 'Picture %d' % number,
            'meta': {'original': {'width': 800, 'height': 600}}} | fields


def show(attachments):
    """Build, present and open the first description; the tile count."""
    box = MediaBox()
    box.set_media(attachments, False, {})
    window = Gtk.Window(default_width=600, default_height=600, child=box)
    window.present()
    settle()
    alt = next((w for w in walk(box)
                if isinstance(w, mediatiles.AltButton)), None)
    if alt is not None:
        alt.popup()
        settle()
        alt.popdown()
    window.destroy()


small = {'small': {'width': 9999, 'height': 9999}}
HOSTILE = [{'description': 12345}, {'description': ['a']},
           {'description': {'a': 1}}, {'description': True},
           {'description': 'a\udc80b'}, {'url': 7}, {'url': 'h\udc80'},
           {'preview_url': 7, 'meta': small},
           {'preview_url': ['a'], 'meta': small},
           {'type': ['image']}, {'remote_url': 7}]
for fields in HOSTILE:
    try:
        for count in (1, 3):
            show([media(i, **fields) for i in range(count)])
        problem = None
    except (TypeError, ValueError, AttributeError) as error:
        problem = repr(error)
    check('hostile %a raises nothing' % fields, problem is None, problem)

build = MediaBox._build_media


def fails(*_args):
    raise RuntimeError('no build')


box, ui = MediaBox(), {}
MediaBox._build_media = fails
try:
    box.set_media([media(1)], False, ui)
except RuntimeError:
    pass
MediaBox._build_media = build
box.set_media([media(1)], False, ui)
tiles = [w for w in walk(box) if w.has_css_class('media-tile')]
check('a build that failed is tried again, not left half done',
      len(tiles) == 1, len(tiles))

if failures:
    print('%d failure(s)' % len(failures))
    sys.exit(1)
print('all hostile media checks passed')
