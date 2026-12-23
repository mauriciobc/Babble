# SPDX-License-Identifier: GPL-3.0-or-later

"""The post actions as a vertical rail beside the post under the pointer.

With ``show-action-bar`` off a timeline's posts carry no buttons. This
one rail per timeline stands in for them: it rests in the gutter beside
the column, follows the pointer from post to post and leaves with it.
One floating widget rather than a hidden bar per row, so scrolling and
row recycling pay nothing for it, and it is built on the first hover.

It is a pointer shortcut only: keyboard, touch and windows too narrow
for a gutter use the post's menu, which holds the same actions whenever
the rail is not beside the post.
"""

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Graphene', '1.0')

from gi.repository import Adw, Gdk, GLib, Graphene, Gtk

from . import appsettings, mediapolicy, tileactions
from .statusrow import StatusRow
from .timelinedata import BoostCarouselItem
from .weakconnect import connect_weak, weak_method

# How long the pointer rests on a post before the rail comes to it, so
# crossing the timeline does not drag the rail along.
INTENT_MS = 90
# How long it stays after the pointer left, which is also the time there
# is to cross the gap between a post and the rail.
LINGER_MS = 260
# After the last scroll step; the rail is away while the posts move.
SCROLL_MS = 180
# The CSS fade (style.css), after which the rail is taken off the tree.
FADE_MS = 220
GAP = 8
# A block's own margin inside its list row, and its padding: the rail may
# lie on both, never on the text.
BLOCK_MARGIN = 12
BLOCK_PADDING = 17
EDGE = 4


class HoverActions(Adw.Bin):
    """The rail. Add it to the timeline's overlay with :meth:`attach`."""

    __gtype_name__ = 'BabbleHoverActions'

    def __init__(self, client):
        # Not focusable: it is gone as soon as the pointer is, so a
        # keyboard must not land in it.
        super().__init__(halign=Gtk.Align.END, valign=Gtk.Align.START,
                         visible=False, can_focus=False)
        self.add_css_class('hover-actions')
        self._client = client
        self._bar = None
        self._list = None
        self._row = None
        self._pointer = None
        self._intent = 0
        self._phase = 0
        self._glide = None

    def attach(self, overlay, list_view, adjustment):
        """Follow the pointer over *overlay*, which shows *list_view*
        scrolled by *adjustment*."""
        self._list = list_view.weak_ref()
        overlay.add_overlay(self)
        motion = Gtk.EventControllerMotion()
        connect_weak(motion, 'enter', self._on_motion)
        connect_weak(motion, 'motion', self._on_motion)
        connect_weak(motion, 'leave', self._on_leave)
        overlay.add_controller(motion)
        # Before the focused widget: a menu this key opens needs the
        # actions the rail would have.
        keys = Gtk.EventControllerKey(
            propagation_phase=Gtk.PropagationPhase.CAPTURE)
        connect_weak(keys, 'key-pressed', self._on_key)
        overlay.add_controller(keys)
        # 'changed' too: posts arriving above move the rows as well.
        connect_weak(adjustment, 'value-changed', self._on_scrolled)
        connect_weak(adjustment, 'changed', self._on_scrolled)

    # Pointer

    def _on_motion(self, _controller, x, y):
        if (x, y) == self._pointer:
            return
        self._pointer = (x, y)
        if not appsettings.settings().get_boolean('show-action-bar'):
            self._aim()

    def _on_leave(self, _controller):
        self._pointer = None
        self._after(LINGER_MS, self._leave)

    def _on_key(self, *_args):
        self._leave()
        return Gdk.EVENT_PROPAGATE

    def _on_scrolled(self, _adjustment):
        if self._row is None and self._pointer is None:
            return
        self._leave()
        if self._pointer is not None:
            self._after(SCROLL_MS, self._settle)

    def _settle(self):
        if not appsettings.settings().get_boolean('show-action-bar'):
            self._aim()

    def _aim(self):
        """Decide what the pointer's new place asks for."""
        if self._row is not None and self._near_rail():
            self._after(0, None)
            return
        row = self._row_at(*self._pointer)
        if row is None:
            self._after(LINGER_MS, self._leave)
        elif row is self._row:
            self._after(0, None)
        else:
            self._after(INTENT_MS, self._arrive)

    def _near_rail(self):
        found, box = self.compute_bounds(self.get_parent())
        if not found:
            return False
        x, y = self._pointer
        return box.inset(-2 * GAP, -GAP).contains_point(
            Graphene.Point().init(x, y))

    def _row_at(self, x, y):
        """The post at *x*, *y* of the overlay, if its actions are
        hidden and it can be acted on."""
        posts = self._list()
        if posts is None:
            return None
        found, point = self.get_parent().compute_point(
            posts, Graphene.Point().init(x, y))
        if not found or not posts.contains(point.x, point.y):
            return None
        widget = posts.pick(point.x, point.y, Gtk.PickFlags.DEFAULT)
        while widget is not None and not isinstance(widget, StatusRow):
            widget = widget.get_parent()
        if widget is None or widget.item is None \
                or isinstance(widget.item, BoostCarouselItem) \
                or not widget.main.get_visible():
            return None
        return widget

    # Coming and going

    def _after(self, delay, method):
        """Run *method* in *delay* ms instead of what was waiting."""
        if self._intent:
            GLib.source_remove(self._intent)
            self._intent = 0
        if method is not None:
            self._intent = GLib.timeout_add(
                delay, weak_method(self._run), method.__name__)

    def _run(self, name):
        self._intent = 0
        getattr(self, name)()
        return GLib.SOURCE_REMOVE

    def _arrive(self):
        row = self._row_at(*self._pointer) if self._pointer else None
        if row is None:
            self._leave()
            return
        if self._bar is None:
            self._bar = tileactions.tile_action_bar(
                None, button_classes=('flat', 'circular'),
                count_format=_no_count)
            self._bar.set_orientation(Gtk.Orientation.VERTICAL)
            self.set_child(self._bar)
        self._bar.bind(row.item, self._client)
        was_shown = self._row is not None
        self._mark(row)
        self.set_visible(True)
        top = self._place(row)
        if top is None:
            self._leave()
            return
        if was_shown:
            self._glide_to(top)
            return
        self._stop_glide()
        self.set_margin_top(top)
        # A frame later, so the fade has a hidden state to start from.
        self._set_phase(16, self._reveal)

    def _leave(self):
        self._after(0, None)
        if self._row is None:
            return
        self._mark(None)
        self._stop_glide()
        self.remove_css_class('shown')
        self._set_phase(FADE_MS, self._vanish)

    def _mark(self, row):
        """Keep the shown post lifted while the pointer is on the rail,
        and its menu without the actions the rail has."""
        if self._row is not None:
            self._row.remove_css_class('lifted')
            self._row.set_actions_beside(False)
        self._row = row
        if row is not None:
            row.add_css_class('lifted')
            row.set_actions_beside(True)

    def _set_phase(self, delay, method):
        if self._phase:
            GLib.source_remove(self._phase)
        self._phase = GLib.timeout_add(delay, weak_method(method))

    def _reveal(self):
        self._phase = 0
        if self._row is not None:
            self.add_css_class('shown')
        return GLib.SOURCE_REMOVE

    def _vanish(self):
        self._phase = 0
        if self._row is None:
            self.set_visible(False)
        return GLib.SOURCE_REMOVE

    # Place

    def _place(self, row):
        """Set the rail beside *row*'s block; the top it belongs at, or
        None when the gutter has no room for it."""
        overlay = self.get_parent()
        posts = self._list()
        if posts is None:
            return None
        found, column = posts.compute_bounds(overlay)
        there, block = row.compute_bounds(overlay)
        if not found or not there:
            return None
        # A widget's measure counts its margins, which are the rail's
        # current place.
        width = self.measure(Gtk.Orientation.HORIZONTAL, -1)[1] \
            - self.get_margin_end()
        height = self.measure(Gtk.Orientation.VERTICAL, -1)[1] \
            - self.get_margin_top()
        if self.get_direction() == Gtk.TextDirection.RTL:
            gutter = column.get_x()
        else:
            gutter = overlay.get_width() - column.get_x() \
                - column.get_width()
        room = gutter + BLOCK_MARGIN
        if width + EDGE > room + BLOCK_PADDING:
            return None
        self.set_margin_end(int(max(EDGE, room - GAP - width)))
        limit = overlay.get_height()
        top = max(block.get_y(), 0)
        bottom = min(block.get_y() + block.get_height(), limit)
        middle = (top + bottom - height) / 2
        return int(max(GAP, min(middle, limit - height - GAP)))

    def _glide_to(self, top):
        self._stop_glide()
        # Adw skips an animation when animations are off, but not for
        # reduced motion.
        if mediapolicy.read_state(self).reduced_motion:
            self.set_margin_top(top)
            return
        # A spring slightly under critical: it settles without a bounce
        # one would notice.
        self._glide = Adw.SpringAnimation(
            widget=self, value_from=self.get_margin_top(), value_to=top,
            spring_params=Adw.SpringParams.new(0.9, 1.0, 420.0),
            target=Adw.CallbackAnimationTarget.new(
                weak_method(self._on_glide)))
        # Dropped once done: a finished animation still holds the rail.
        connect_weak(self._glide, 'done', self._on_glide_done)
        self._glide.play()

    def _on_glide_done(self, animation):
        if animation is self._glide:
            self._glide = None

    def _on_glide(self, value, *_data):
        self.set_margin_top(max(0, round(value)))

    def _stop_glide(self):
        glide, self._glide = self._glide, None
        if glide is not None:
            glide.pause()


def _no_count(_count):
    # Icons only; the count stays in each button's accessible label.
    return ''
