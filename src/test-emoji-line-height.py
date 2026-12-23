#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A line with a custom emoji is as tall as one without, at every emoji
size the app draws and every text size, and the Large Line Height
preference reaches post bodies. Exits 77 (skip) without a display."""

import os
# Never the user's real dconf: a test that builds a window restores the
# real stored account.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys

os.environ.setdefault('GTK_A11Y', 'none')

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gdk, GLib, Gtk

if not os.environ.get('DISPLAY') \
        and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available for widget rendering')
    sys.exit(77)

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from src import emojianim, mediacache, textemoji

failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s%s' % (name, (': ' + detail) if detail else ''))


def settle(seconds=0.3):
    context = GLib.MainContext.default()
    deadline = GLib.get_monotonic_time() + int(seconds * 1000000)
    while GLib.get_monotonic_time() < deadline:
        if not context.iteration(False):
            GLib.usleep(2000)


Adw.init()
emojianim.EmojiImage.bind = lambda self, url: None
provider = Gtk.CssProvider()
provider.load_from_path(os.path.join(srcdir, 'style.css'))
Gtk.StyleContext.add_provider_for_display(
    Gdk.Display.get_default(), provider,
    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def line_heights(view, *window_classes):
    """Heights of a plain line, an emoji line and a plain line, and the
    height *view* asked for before it had a width."""
    view.set_segments([{'text': 'plain\nemoji :a: here\nplain',
                        'href': None}], {'a': 'x'})
    window = Gtk.Window(child=view, default_width=400, default_height=300)
    for name in window_classes:
        window.add_css_class(name)
    estimate = view.measure(Gtk.Orientation.VERTICAL, 400)[1]
    window.present()
    settle()
    heights = []
    for line in range(3):
        _found, start = view.get_buffer().get_iter_at_line(line)
        heights.append(view.get_line_yrange(start)[1])
    window.destroy()
    return heights, estimate


def post_body(size):
    body = mediacache.StatusBody()
    body.set_emoji_size(size)
    return body


for text in ('text-small', 'text-normal', 'text-large'):
    for size in (14, 15, 16, 18):
        heights, _estimate = line_heights(
            textemoji.InlineEmojiText(emoji_size=size), text)
        check('a %dpx emoji keeps its line height (%s)' % (size, text),
              len(set(heights)) == 1, repr(heights))
    for size, names in ((20, ()), (24, ('enlarge-emoji',))):
        heights, _estimate = line_heights(post_body(size), text, *names)
        check('a %dpx post emoji keeps its line height (%s)' % (size, text),
              len(set(heights)) == 1, repr(heights))

normal, _estimate = line_heights(post_body(20))
large, estimate = line_heights(post_body(20), 'large-line-height')
check('Large Line Height spaces out post bodies',
      large[0] > normal[0], '%r, %r' % (normal, large))
check('an emoji keeps the large line height too', len(set(large)) == 1,
      repr(large))
check('a new body is measured with the large line height',
      abs(estimate - sum(large)) <= 3, '%r, %r' % (estimate, large))

sys.exit(1 if failures else 0)
