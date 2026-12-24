# SPDX-License-Identifier: GPL-3.0-or-later

"""A horizontal strip that moves between resting places.

:class:`Strip` is the scrolled window under the boost carousel and under
the images of a post with several. Its owner says where the strip may
rest; the strip animates there and settles after a swipe. Offsets are
measured from the start edge, so a mirrored strip reads the same in a
right-to-left layout.
"""

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk

from .weakconnect import connect_weak, weak_method

SCROLL_MS = 250


def reduced_motion(widget):
    """Whether *widget*'s display asks for reduced motion. Animations
    that are off altogether are libadwaita's own business."""
    settings = Gtk.Settings.get_for_display(widget.get_display())
    return settings.get_property('gtk-interface-reduced-motion') \
        == Gtk.ReducedMotion.REDUCE


class Strip(Gtk.ScrolledWindow):
    """A scrolled window that scrolls sideways only.

    ``snap(offset, maximum)`` gives the resting place for *offset*, and
    ``step(offset, direction, maximum)`` the offset one step before or
    after it. Both must be weak (``weakconnect.weak_method``) or hold
    nothing of the owner. With *touch* a finger can drag the strip; with
    *mirrored* offsets start at the right in a right-to-left layout.
    """

    __gtype_name__ = 'BabbleStrip'

    def __init__(self, snap, step, touch=False, mirrored=False):
        # No kinetic scrolling: a deceleration would carry the strip past
        # the resting place it then has to come back to.
        super().__init__(hscrollbar_policy=Gtk.PolicyType.EXTERNAL,
                         vscrollbar_policy=Gtk.PolicyType.NEVER,
                         kinetic_scrolling=False)
        self._snap = snap
        self._step = step
        self._mirrored = mirrored
        self._animation = None
        self._target = None
        self._drag_from = 0.0
        controller = Gtk.EventControllerScroll.new(
            Gtk.EventControllerScrollFlags.HORIZONTAL)
        connect_weak(controller, 'scroll-end', self._on_scroll_end)
        self.add_controller(controller)
        if touch:
            drag = Gtk.GestureDrag(touch_only=True)
            drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            connect_weak(drag, 'drag-begin', self._on_drag_begin)
            connect_weak(drag, 'drag-update', self._on_drag_update)
            connect_weak(drag, 'drag-end', self._on_drag_end)
            self.add_controller(drag)

    @property
    def mirrored(self):
        return self._mirrored \
            and self.get_direction() == Gtk.TextDirection.RTL

    @property
    def maximum(self):
        adjustment = self.get_hadjustment()
        return max(0.0, adjustment.get_upper() - adjustment.get_page_size())

    @property
    def offset(self):
        value = self.get_hadjustment().get_value()
        return self.maximum - value if self.mirrored else value

    @property
    def heading(self):
        """Where a running animation ends, else where the strip is: what
        the next step counts from, so quick presses add up."""
        return self.offset if self._target is None else self._target

    @property
    def moving(self):
        return self._animation is not None

    def place(self, offset):
        """Put the strip at *offset* at once, dropping any animation."""
        self._stop()
        self._apply(offset)

    def move_to(self, offset, animate=True):
        offset = self._snap(offset, self.maximum)
        # A running animation is dropped where it stands, so a press made
        # during one carries on from the current position instead of
        # jumping to the end of the old move.
        self._stop()
        current = self.offset
        if not animate or abs(offset - current) < 0.5 \
                or reduced_motion(self):
            self._apply(offset)
            return
        self._target = offset
        animation = Adw.TimedAnimation(
            widget=self, value_from=current, value_to=offset,
            duration=SCROLL_MS, easing=Adw.Easing.EASE_OUT_CUBIC,
            target=Adw.CallbackAnimationTarget.new(
                weak_method(self._apply)))
        connect_weak(animation, 'done', self._on_done)
        self._animation = animation
        animation.play()

    def move_by(self, direction):
        self.move_to(self._step(self.heading, direction, self.maximum))

    def _stop(self):
        animation, self._animation = self._animation, None
        self._target = None
        if animation is not None:
            animation.pause()

    def _apply(self, offset):
        if self.mirrored:
            offset = self.maximum - offset
        self.get_hadjustment().set_value(offset)

    def _on_done(self, _animation):
        self._animation = None
        self._target = None

    def _on_scroll_end(self, _controller):
        if not self.moving:
            self.move_to(self.offset)

    def _on_drag_begin(self, _gesture, _x, _y):
        self._stop()
        self._drag_from = self.get_hadjustment().get_value()

    def _on_drag_update(self, gesture, offset_x, offset_y):
        # A vertical drag is the page's, and so is any drag over a strip
        # with nowhere to go: give it up before moving.
        if gesture.get_sequence_state(gesture.get_current_sequence()) \
                != Gtk.EventSequenceState.CLAIMED:
            if not gesture.get_widget().drag_check_threshold(
                    0, 0, int(offset_x), int(offset_y)):
                return
            if abs(offset_y) >= abs(offset_x) or not self.maximum:
                gesture.set_state(Gtk.EventSequenceState.DENIED)
                return
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.get_hadjustment().set_value(self._drag_from - offset_x)

    def _on_drag_end(self, gesture, offset_x, _offset_y):
        if abs(offset_x) < 1:
            # A tap may have stopped an animation between two places.
            self.move_to(self.offset)
            return
        # Towards the side the finger pulled from, so a short swipe still
        # turns to the next resting place.
        forward = (offset_x < 0) != self.mirrored
        start = self.maximum - self._drag_from if self.mirrored \
            else self._drag_from
        if abs(self.offset - start) > 8:
            target = self._snap(self.offset, self.maximum)
            if (target - start) * (1 if forward else -1) <= 0.5:
                target = self._step(start, 1 if forward else -1,
                                    self.maximum)
            self.move_to(target)
        else:
            self.move_to(start)
