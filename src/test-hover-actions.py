#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The rail of post actions beside the post under the pointer: it comes
to the post, keeps clear of its text, follows to the next one, stays
while the pointer is on it and leaves with it. It is not built while the
posts show their own buttons, stays away when the gutter is too narrow,
and does not keep a closed timeline alive. Exits 77 without a display."""

import gc
import os
# Never the user's real dconf.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))

from src.testkit.base import require_display

require_display()

from gi.repository import Adw, GLib, Gtk

from src import appsettings, hoveractions, timelinepage
from src.statusrow import StatusRow

Adw.init()
failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s: %s' % (name, detail))


def wait(condition, timeout=5.0):
    """Run the main loop until *condition* holds; whether it did."""
    context = GLib.MainContext.default()
    end = GLib.get_monotonic_time() + int(timeout * 1e6)
    while not condition():
        if GLib.get_monotonic_time() > end:
            return False
        if not context.iteration(False):
            GLib.usleep(1000)
    return True


def status(number):
    return {'id': '%05d' % number, 'content': '<p>A short post.</p>',
            'account': {'acct': 'user%d' % number, 'id': str(number)},
            'created_at': '2026-01-01T00:00:00.000Z'}


class Client:
    token = 'token'

    def rate_limited(self):
        return False


def widgets(root, kind):
    child = root.get_first_child()
    while child is not None:
        if isinstance(child, kind):
            yield child
        yield from widgets(child, kind)
        child = child.get_next_sibling()


def bounds(widget):
    return widget.compute_bounds(page.overlay)[1]


def middle(widget):
    box = bounds(widget)
    return (box.get_x() + box.get_width() / 2,
            box.get_y() + box.get_height() / 2)


def rows():
    found = [row for row in widgets(page.list_view, StatusRow)
             if row.get_mapped() and row.item is not None]
    return sorted(found, key=lambda row: bounds(row).get_y())


def menu_has_actions(row):
    """Whether *row*'s menu, opened now, has the action buttons."""
    row._overflow.prepare()
    model = row._overflow.get_menu_model()
    hint = model.get_item_attribute_value(0, 'display-hint', None)
    return hint is not None and hint.get_string() == 'horizontal-buttons'


def settled():
    """The rail is shown and its glide has ended."""
    return rail.has_css_class('shown') and rail._glide is None


def beside(row):
    """The rail is level with *row* and right of its text."""
    box, block = bounds(rail), bounds(row)
    centre = box.get_y() + box.get_height() / 2
    level = abs(centre - (block.get_y() + block.get_height() / 2)) <= 2 \
        or box.get_y() <= hoveractions.GAP + 1
    text_end = block.get_x() + block.get_width() \
        - hoveractions.BLOCK_PADDING
    return level and box.get_x() >= text_end


settings = appsettings.settings()
settings.set_boolean('show-action-bar', False)
page = timelinepage.TimelinePage(Client(), autoload=False)
page.model.append_old([status(number) for number in range(40, 0, -1)])
page.stack.set_visible_child_name('list')
window = Adw.Window(content=page, default_width=1000, default_height=900)
window.present()
wait(lambda: len(rows()) > 4 and bounds(rows()[3]).get_y() > 0)
rail = next(widgets(page.overlay, hoveractions.HoverActions))

settings.set_boolean('show-action-bar', True)
rail._on_motion(None, *middle(rows()[2]))
wait(lambda: False, 0.4)
check('no rail is built while posts show their own buttons',
      rail._bar is None and not rail.get_visible())
settings.set_boolean('show-action-bar', False)

first, second = rows()[2], rows()[3]
x, y = middle(first)
rail._on_motion(None, x + 1, y)
check('the rail comes to the post under the pointer',
      wait(settled) and rail._bar.item is first.item)
check('the menu leaves out the actions the rail shows, on that post only',
      not menu_has_actions(first) and menu_has_actions(second))
check('it is level with the post and clear of its text',
      wait(lambda: beside(first), 1), (bounds(rail), bounds(first)))
check('its buttons show icons only, with the count left to the label',
      not rail._bar.reply_button.get_child().get_label())

rail._on_motion(None, *middle(second))
check('it follows to the next post',
      wait(lambda: rail._bar.item is second.item)
      and wait(lambda: settled() and beside(second)),
      (bounds(rail), bounds(second)))
check('only the post it belongs to stays lifted',
      second.has_css_class('lifted') and not first.has_css_class('lifted'))

rail._on_motion(None, *middle(rail))
wait(lambda: False, 0.5)
check('it stays while the pointer is on it',
      rail.has_css_class('shown') and rail._bar.item is second.item)

gtk_settings = Gtk.Settings.get_default()
gtk_settings.set_property('gtk-interface-reduced-motion',
                          Gtk.ReducedMotion.REDUCE)
rail._on_motion(None, *middle(first))
wait(lambda: rail._bar.item is first.item)
check('with reduced motion it jumps to the next post',
      rail._glide is None and wait(lambda: beside(first), 1))
gtk_settings.reset_property('gtk-interface-reduced-motion')
rail._on_motion(None, *middle(second))
wait(lambda: rail._bar.item is second.item and settled())

rail._on_key(None)
check('a key puts the actions back in the menu', menu_has_actions(second))
x, y = middle(second)
rail._on_motion(None, x + 1, y)
wait(settled)
rail._on_leave(None)
check('it leaves with the pointer',
      wait(lambda: not rail.get_visible())
      and not second.has_css_class('lifted'))

rail._on_motion(None, *middle(first))
wait(settled)
page._scrolled.get_vadjustment().set_value(300)
check('it steps aside while the timeline scrolls',
      not rail.has_css_class('shown'))
check('and comes back to the post now under the pointer',
      wait(lambda: settled() and rail._bar.item is not first.item))

rail._on_leave(None)
wait(lambda: not rail.get_visible())
window.set_default_size(660, 900)
wait(lambda: page.overlay.get_width() <= 670)
wait(lambda: False, 0.4)
rail._on_motion(None, *middle(rows()[2]))
wait(lambda: False, 0.4)
check('it stays away when the gutter has no room for it',
      not rail.has_css_class('shown'), page.overlay.get_width())
check('and the menu keeps the actions there', menu_has_actions(rows()[2]))

gone = [page.weak_ref(), rail.weak_ref()]
window.set_content(None)
window.destroy()
# The window too: a closed one still referenced keeps its last content.
page = rail = first = second = window = None


def freed():
    gc.collect()
    return all(ref() is None for ref in gone)


check('a closed timeline and its rail are freed', wait(freed))

if failures:
    sys.exit('%d checks failed' % len(failures))
print('all hover action checks passed')
