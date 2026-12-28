#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A custom emoji magnified under the pointer is painted whole: the text
view around it does not clip it to the view's bounds. A single line too
long for its width still clips, so it stays off its neighbours.

The magnified state is forced with CSS and read back from the rendered
pixels. Exits 77 (skip) without a display."""

import os
# Never the user's real dconf: a test that builds a window restores the
# real stored account.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys

os.environ.setdefault('GTK_A11Y', 'none')

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gdk, GLib, Graphene, Gtk

if not os.environ.get('DISPLAY') \
        and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available for widget rendering')
    sys.exit(77)

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from src import emojianim, textemoji

failures = []

SIZE = 20
SCALE = 1.75
MARGIN = 40
WIDTH, HEIGHT = 400, 200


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
# The emoji is the red box the CSS paints; nothing is fetched.
emojianim.EmojiImage.bind = lambda self, url: None
provider = Gtk.CssProvider()
provider.load_from_string(
    '.custom-emoji { background: #ff0000; transform: scale(%s); }' % SCALE)
Gtk.StyleContext.add_provider_for_display(
    Gdk.Display.get_default(), provider,
    Gtk.STYLE_PROVIDER_PRIORITY_USER)


def painted(text, window_width=WIDTH, **kwargs):
    """The view showing *text*, how many pixels its width falls short of
    its text, and the (width, height) its emoji paints."""
    view = textemoji.InlineEmojiText(emoji_size=SIZE, **kwargs)
    view.set_segments([{'text': text, 'href': None}], {'a': 'x'})
    # The margins are inside the snapshot, which clips to its widget.
    holder = Gtk.Box(margin_top=MARGIN, margin_start=MARGIN,
                     halign=Gtk.Align.START, valign=Gtk.Align.START)
    holder.append(view)
    root = Gtk.Box()
    root.append(holder)
    window = Gtk.Window(child=root, default_height=HEIGHT,
                        default_width=window_width)
    window.present()
    settle()
    snapshot = Gtk.Snapshot()
    Gtk.WidgetPaintable.new(root).snapshot(
        snapshot, root.get_width(), root.get_height())
    texture = window.get_renderer().render_texture(
        snapshot.to_node(), Graphene.Rect().init(0, 0, WIDTH, HEIGHT))
    downloader = Gdk.TextureDownloader.new(texture)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
    data, stride = downloader.download_bytes()
    data = data.get_data()
    red = [(x, y) for y in range(HEIGHT) for x in range(WIDTH)
           if data[y * stride + x * 4] > 200
           and data[y * stride + x * 4 + 1] < 60
           and data[y * stride + x * 4 + 3] > 200]
    short = view.measure(Gtk.Orientation.HORIZONTAL, -1)[1] \
        - view.get_width()
    window.destroy()
    if not red:
        return view, short, (0, 0)
    xs, ys = zip(*red, strict=True)
    return view, short, (max(xs) - min(xs) + 1,
                         max(ys) - min(ys) + 1)


# Antialiased edges fall under the colour threshold, hence the slack.
WHOLE = SIZE * SCALE - 2

view, short, size = painted(':a: hello')
check('a body paints its magnified emoji whole', min(size) >= WHOLE,
      repr(size))

view, short, size = painted(':a: hello', single_line=True)
check('a single line that fits paints it whole', min(size) >= WHOLE,
      repr(size))

view, short, size = painted(':a: a display name far too long for its width',
                            window_width=200, single_line=True)
check('the long line is squeezed', short > 0, str(short))
check('a squeezed single line still clips to its bounds',
      view.get_overflow() == Gtk.Overflow.HIDDEN and 0 < max(size) < WHOLE,
      repr(size))

sys.exit(1 if failures else 0)
