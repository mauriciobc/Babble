# SPDX-License-Identifier: GPL-3.0-or-later

"""The widgets that draw the images of a post.

:class:`MediaPicture` draws one image: cropped on its focal point, over
its BlurHash while it loads, fading in when it arrives. :class:`AltButton`
shows the description. :class:`SingleMedia` and :class:`MediaStrip` give
the tiles the sizes :mod:`medialayout` plans; they are height-for-width,
so a row's height never depends on whether a file has arrived.

A tile is any widget whose ``get_child()`` is a :class:`MediaPicture`.
What a tile does when activated is its builder's business
(:mod:`mediabox`).
"""

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Graphene', '1.0')
gi.require_version('Gsk', '4.0')

from .i18n import gettext as _

from gi.repository import (Adw, Gdk, GLib, GObject, Graphene, Gsk, Gtk,
                           Pango)

from . import blurhash, medialayout, uihelpers
from .mediacache import _BrokenImage, _TextureCache
from .stripscroll import Strip, reduced_motion
from .timelinebase import COLUMN_WIDTH
from .weakconnect import connect_weak, weak_method

FADE_MS = 200
# The narrowest a row of images asks to be.
MIN_WIDTH = 100
ARROW_SIZE = 34
ARROW_MARGIN = 6
DESCRIPTION_WIDTH = 340
DESCRIPTION_HEIGHT = 240
# The key of the row's ``ui`` that holds the slide at rest.
SLIDE_KEY = 'media_slide'


def _placeholder(text):
    pixels = blurhash.decode(text)
    if pixels is None:
        return None
    return Gdk.MemoryTexture.new(
        blurhash.SIZE, blurhash.SIZE, Gdk.MemoryFormat.R8G8B8,
        GLib.Bytes.new(pixels), blurhash.SIZE * 3)


class MediaPicture(Gtk.Picture):
    """A picture that covers its box around a focal point and shows a
    placeholder until there is something to draw."""

    __gtype_name__ = 'BabbleMediaPicture'
    BLUR = 0.0

    def __init__(self, focus=(0.0, 0.0), blurhash_text=None, **kwargs):
        super().__init__(overflow=Gtk.Overflow.HIDDEN, **kwargs)
        self.focus = focus
        self.opacity_in = 1.0
        # Decoded when first drawn: most pictures are cached or out of view.
        self._hash = blurhash_text
        self._placeholder = None
        self._source = None
        self._asked = False
        self._awaiting = False
        self._fade = None
        connect_weak(self, 'notify::paintable', self._on_paintable)

    @property
    def placeholder(self):
        """The BlurHash as a texture, or None."""
        if self._hash is not None:
            self._placeholder = _placeholder(self._hash)
            self._hash = None
        return self._placeholder

    def set_source(self, url, box):
        """What :meth:`load` will ask for."""
        self._source = (url, box) if url else None

    def load(self):
        """Ask for the file, once."""
        if self._source is None or self._asked:
            return
        self._asked = True
        url, box = self._source
        _TextureCache.load(url, self, box)
        # A cached texture is set before load() returns: no fade for it.
        self._awaiting = self.get_paintable() is None

    def retry(self):
        """Ask again for a file that failed to load."""
        if not self.has_css_class('broken-image') \
                or self.get_paintable() is not _BrokenImage.get():
            return
        self.remove_css_class('broken-image')
        self.set_paintable(None)
        self._asked = False
        self.load()

    def _on_paintable(self, _picture, _pspec):
        if not self._awaiting \
                or not isinstance(self.get_paintable(), Gdk.Texture):
            return
        self._awaiting = False
        if reduced_motion(self):
            return
        self.opacity_in = 0.0
        # Skips to the end by itself when animations are off.
        self._fade = Adw.TimedAnimation(
            widget=self, value_from=0.0, value_to=1.0, duration=FADE_MS,
            target=Adw.CallbackAnimationTarget.new(
                weak_method(self._apply_fade)))
        self._fade.play()

    def _apply_fade(self, value):
        self.opacity_in = value
        self.queue_draw()

    def do_snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        bounds = Graphene.Rect().init(0, 0, width, height)
        snapshot.push_clip(bounds)
        if self.BLUR:
            snapshot.push_blur(self.BLUR)
        paintable = self.get_paintable()
        if paintable is None or self.opacity_in < 1:
            self._snapshot_placeholder(snapshot, bounds)
        if paintable is not None:
            faded = self.opacity_in < 1
            if faded:
                snapshot.push_opacity(self.opacity_in)
            self._snapshot_image(snapshot, paintable, width, height)
            if faded:
                snapshot.pop()
        if self.BLUR:
            snapshot.pop()
        snapshot.pop()

    def _snapshot_placeholder(self, snapshot, bounds):
        if self.placeholder is not None:
            snapshot.append_scaled_texture(
                self.placeholder, Gsk.ScalingFilter.LINEAR, bounds)
            return
        color = self.get_color()
        tint = Gdk.RGBA()
        tint.red, tint.green, tint.blue = color.red, color.green, color.blue
        tint.alpha = color.alpha * 0.08
        snapshot.append_color(tint, bounds)

    def _snapshot_image(self, snapshot, paintable, width, height):
        content = (paintable.get_intrinsic_width(),
                   paintable.get_intrinsic_height())
        # The broken-image glyph and a letterboxed picture draw as any
        # Gtk.Picture does.
        if self.has_css_class('broken-image') or min(content) <= 0 \
                or self.get_content_fit() != Gtk.ContentFit.COVER:
            Gtk.Picture.do_snapshot(self, snapshot)
            return
        x, y, drawn_width, drawn_height = medialayout.crop(
            content, (width, height), self.focus)
        snapshot.save()
        snapshot.translate(Graphene.Point().init(x, y))
        paintable.snapshot(snapshot, drawn_width, drawn_height)
        snapshot.restore()


class BlurredMediaPicture(MediaPicture):
    """A :class:`MediaPicture` under a server filter set to 'blur'."""

    __gtype_name__ = 'BabbleBlurredMediaPicture'
    BLUR = 10.0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, accessible_role=Gtk.AccessibleRole.IMG,
                         **kwargs)


class AltButton(Gtk.MenuButton):
    """The ALT button of a tile: its popover holds the whole description,
    built when first opened and dropped once closed."""

    __gtype_name__ = 'BabbleAltButton'

    def __init__(self, description):
        # A child rather than a label: a labelled menu button draws an
        # arrow beside it.
        # Translators: a small button on a picture that has a description
        # (alternative text). Keep it as short as an abbreviation.
        text = _('ALT')
        super().__init__(child=Gtk.Label(label=text),
                         halign=Gtk.Align.START, valign=Gtk.Align.END,
                         margin_start=6, margin_end=6, margin_bottom=6)
        self.add_css_class('osd')
        self.add_css_class('media-alt')
        self.description = description
        uihelpers.set_accessible_label(self, _('Show or Hide Description'))
        # The keyboard lands on the button inside.
        self.get_first_child().update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('Show or Hide Description')])
        self.set_create_popup_func(weak_method(self._create_popup))

    def _create_popup(self, *_args):
        if self.get_popover() is not None:
            return
        label = Gtk.Label(label=self.description, wrap=True, xalign=0.0,
                          wrap_mode=Pango.WrapMode.WORD_CHAR,
                          selectable=True)
        clamp = Adw.Clamp(maximum_size=DESCRIPTION_WIDTH,
                          tightening_threshold=DESCRIPTION_WIDTH,
                          unit=Adw.LengthUnit.PX,
                          child=label)
        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_width=True, propagate_natural_height=True,
            max_content_height=DESCRIPTION_HEIGHT, child=clamp)
        popover = Gtk.Popover(child=scrolled)
        connect_weak(popover, 'closed', self._on_closed)
        self.set_popover(popover)
        GLib.idle_add(weak_method(self._unselect))

    def _unselect(self):
        # A selectable label selects all of itself when focus lands on it.
        popover = self.get_popover()
        if popover is not None:
            popover.get_child().get_child().get_child().get_child() \
                .select_region(0, 0)
        return GLib.SOURCE_REMOVE

    def _on_closed(self, _popover):
        GLib.idle_add(weak_method(self._drop_popup))

    def _drop_popup(self):
        popover = self.get_popover()
        if popover is not None and not popover.get_visible():
            self.set_popover(None)
        return GLib.SOURCE_REMOVE


class _PlanLayout(Gtk.LayoutManager):
    """Height for width, from :func:`medialayout.plan`."""

    def __init__(self, ratios, whole=False):
        super().__init__()
        self.ratios = ratios
        self.whole = whole
        self._plans = {}

    def plan(self, width):
        found = self._plans.get(width)
        if found is None:
            if len(self._plans) > 8:
                self._plans.clear()
            found = self._plans[width] = medialayout.plan(
                self.ratios, width, self.whole)
        return found

    def do_get_request_mode(self, _widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, widget, orientation, for_size):
        child = widget.get_first_child()
        while child is not None:
            child.measure(orientation, -1)
            child = child.get_next_sibling()
        natural = self.plan(COLUMN_WIDTH).width
        if orientation == Gtk.Orientation.HORIZONTAL:
            return MIN_WIDTH, natural, -1, -1
        if for_size < 0:
            return self.plan(MIN_WIDTH).height, self.plan(natural).height, \
                -1, -1
        height = self.plan(for_size).height
        return height, height, -1, -1


def _place(child, x, y, width, height):
    child.measure(Gtk.Orientation.HORIZONTAL, -1)
    child.allocate(width, height, -1,
                   Gsk.Transform().translate(Graphene.Point().init(x, y)))


class _SingleLayout(_PlanLayout):
    def do_allocate(self, widget, width, _height, _baseline):
        box_width, box_height = self.plan(width).boxes[0]
        _place(widget.get_first_child(), (width - box_width) // 2, 0,
               box_width, box_height)


class SingleMedia(Gtk.Box):
    """One image at its own shape, centred when narrower than the post."""

    __gtype_name__ = 'BabbleSingleMedia'

    def __init__(self, tile, ratio, whole=False):
        super().__init__()
        self.set_layout_manager(_SingleLayout([ratio], whole))
        self.append(tile)
        tile.get_child().load()


class _SlideRow(Gtk.Box, Gtk.Scrollable):
    """The slides inside a strip. It scrolls itself (no viewport): what it
    covers follows from the allocation, with no size measured in between
    that could be out of date."""

    __gtype_name__ = 'BabbleSlideRow'

    hscroll_policy = GObject.Property(
        type=Gtk.ScrollablePolicy, default=Gtk.ScrollablePolicy.MINIMUM)
    vscroll_policy = GObject.Property(
        type=Gtk.ScrollablePolicy, default=Gtk.ScrollablePolicy.MINIMUM)

    def __init__(self):
        super().__init__(overflow=Gtk.Overflow.HIDDEN)
        self.set_layout_manager(_SlideLayout())
        self._hadjustment = None
        self._vadjustment = None
        self._handler = 0
        # Set by the strip's layout before it allocates the strip.
        self.boxes = ()
        # The images' own ratios when each is shown whole, else empty: the
        # tile is then the image, so its corners and buttons are too.
        self.whole = ()
        self.pads = (0, 0)
        # The slide at rest, and where each one rests.
        self.index = 0
        self.points = []
        self.laid = None
        self.configuring = False

    @GObject.Property(type=Gtk.Adjustment)
    def hadjustment(self):
        return self._hadjustment

    @hadjustment.setter
    def hadjustment(self, adjustment):
        if self._handler:
            self._hadjustment.disconnect(self._handler)
            self._handler = 0
        self._hadjustment = adjustment
        if adjustment is not None:
            self._handler = connect_weak(
                adjustment, 'value-changed', self._on_value_changed)

    @GObject.Property(type=Gtk.Adjustment)
    def vadjustment(self):
        return self._vadjustment

    @vadjustment.setter
    def vadjustment(self, adjustment):
        self._vadjustment = adjustment

    def _on_value_changed(self, _adjustment):
        if not self.configuring:
            self.queue_allocate()

    def do_snapshot(self, snapshot):
        # A slide out of sight is not drawn, so it decodes no placeholder.
        for child in self.slides():
            found, bounds = child.compute_bounds(self)
            if found and bounds.get_x() < self.get_width() \
                    and bounds.get_x() + bounds.get_width() > 0:
                self.snapshot_child(child, snapshot)

    def slides(self):
        child = self.get_first_child()
        while child is not None:
            yield child
            child = child.get_next_sibling()


class _SlideLayout(Gtk.LayoutManager):
    def do_get_request_mode(self, _widget):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(self, widget, orientation, _for_size):
        # The strip's owner decides the size; a scrollable asks for none.
        for child in widget.slides():
            child.measure(orientation, -1)
        return 0, 0, -1, -1

    def do_allocate(self, widget, width, height, _baseline):
        if not widget.boxes:
            return
        start, end = widget.pads
        total = start + end + sum(w for w, _h in widget.boxes) \
            + medialayout.GAP * (len(widget.boxes) - 1)
        # Two tall images may not fill the column: centred, as one is.
        spare = max(0, width - total) // 2
        total = max(total, width)
        mirrored = widget.get_direction() == Gtk.TextDirection.RTL
        adjustment = widget.props.hadjustment
        maximum = total - width
        if widget.laid != (total, width, mirrored):
            # A new size: keep the slide at rest where it was.
            widget.points = medialayout.slide_offsets(
                len(widget.boxes), widget.boxes[0][0], width, start, end)
            widget.laid = (total, width, mirrored)
            offset = widget.points[min(widget.index,
                                       len(widget.points) - 1)]
            value = maximum - offset if mirrored else offset
        else:
            value = min(adjustment.get_value(), maximum)
        widget.configuring = True
        adjustment.configure(value, 0, total, width * 0.1, width * 0.9,
                             width)
        widget.configuring = False
        value = adjustment.get_value()
        position = start + spare
        for index, (child, box) in enumerate(
                zip(widget.slides(), widget.boxes, strict=True)):
            x = total - position - box[0] if mirrored else position
            left, top, tile_width, tile_height = medialayout.whole_box(
                widget.whole[index], box) if widget.whole else (0, 0, *box)
            _place(child, x - value + left, top, tile_width, tile_height)
            position += box[0] + medialayout.GAP


class _StripLayout(_PlanLayout):
    def do_allocate(self, widget, width, height, _baseline):
        planned = self.plan(width)
        rtl = widget.get_direction() == Gtk.TextDirection.RTL
        scrolls = planned.kind == medialayout.CAROUSEL
        start, end = widget.bleed if scrolls else (0, 0)
        left, right = (end, start) if rtl else (start, end)
        widget.row.boxes = planned.boxes
        widget.row.pads = (start, end)
        widget.strip.measure(Gtk.Orientation.HORIZONTAL, -1)
        _place(widget.strip, -left, 0, width + left + right, planned.height)
        offset, maximum = widget.strip.offset, widget.strip.maximum
        # Centred to the pixel: Tab orders siblings by their centres, and an
        # arrow half a pixel higher than the strip would come before it.
        size = ARROW_SIZE + (planned.height - ARROW_SIZE) % 2
        y = (planned.height - size) // 2
        root = widget.get_root()
        focused = root.get_focus() if root is not None else None
        for arrow, shown, at_start in (
                (widget.previous, offset > 0.5, True),
                (widget.next, offset < maximum - 0.5, False)):
            if not shown and focused is arrow:
                # Not from inside an allocation.
                GLib.idle_add(weak_method(widget.hand_focus))
            arrow.set_child_visible(shown)
            if shown:
                x = -left + ARROW_MARGIN if at_start != rtl \
                    else width + right - ARROW_MARGIN - size
                _place(arrow, x, y, size, size)


class MediaStrip(Gtk.Box):
    """Two images in a row, or a carousel of them when there are more (or
    two would be too small). Slides load as they come near the view. The
    slide at rest is kept in *ui*."""

    __gtype_name__ = 'BabbleMediaStrip'

    def __init__(self, tiles, ratios, ui, bleed=(0, 0), whole=False):
        super().__init__()
        self.set_layout_manager(_StripLayout(ratios))
        self.ui = ui
        self.bleed = bleed
        self.tiles = tiles
        self._load_source = 0
        self.row = _SlideRow()
        self.row.whole = tuple(ratios) if whole else ()
        self.row.index = max(0, min(ui.get(SLIDE_KEY, 0), len(tiles) - 1))
        for position, tile in enumerate(tiles):
            self.row.append(tile)
            focus = Gtk.EventControllerFocus()
            connect_weak(focus, 'enter', self._on_focus, position)
            tile.add_controller(focus)
        self.strip = Strip(weak_method(self._snap), weak_method(self._step),
                           touch=True, mirrored=True)
        self.strip.set_child(self.row)
        # Its slides and arrows are the stops; it has no name of its own.
        self.strip.set_focusable(False)
        # Whether the reader moved the strip: until then only the slides
        # in view are loaded.
        self._engaged = False
        # Whether a button or a finger has just gone down on the strip.
        self._pressing = False
        events = Gtk.EventControllerLegacy()
        events.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        connect_weak(events, 'event', self._on_event)
        self.add_controller(events)
        self.append(self.strip)
        self.previous = self._arrow('go-previous-symbolic',
                                    _('Previous Attachment'), -1)
        self.next = self._arrow('go-next-symbolic', _('Next Attachment'), 1)
        adjustment = self.strip.get_hadjustment()
        connect_weak(adjustment, 'value-changed', self._on_moved)
        connect_weak(adjustment, 'changed', self._on_resized)
        # The slide at rest and its neighbours; a pair is both.
        for position in range(self.row.index - 1, self.row.index + 2):
            if 0 <= position < len(tiles):
                tiles[position].get_child().load()

    def _arrow(self, icon_name, name, direction):
        button = Gtk.Button(icon_name=icon_name)
        button.add_css_class('osd')
        button.add_css_class('circular')
        button.add_css_class('media-arrow')
        uihelpers.set_accessible_label(button, name)
        connect_weak(button, 'clicked', self._on_arrow, direction)
        button.set_child_visible(False)
        self.append(button)
        return button

    def hand_focus(self):
        """Hand the focus of an arrow that is going away to the slide
        shown."""
        if self.get_root() is not None:
            self.tiles[self.row.index].grab_focus()

    def set_bleed(self, start, end):
        """How far the carousel may reach past its column on each side."""
        self.bleed = (start, end)
        self.queue_allocate()

    def _nearest(self, offset):
        points = self.row.points
        if not points:
            return 0
        return min(range(len(points)), key=lambda i: abs(points[i] - offset))

    def _snap(self, offset, _maximum):
        points = self.row.points
        return points[self._nearest(offset)] if points else 0.0

    def _step(self, offset, direction, maximum):
        if direction > 0:
            return next((p for p in self.row.points if p > offset + 0.5),
                        maximum)
        return next((p for p in reversed(self.row.points)
                     if p < offset - 0.5), 0.0)

    def show_slide(self, position, animate=True):
        if 0 <= position < len(self.row.points):
            self.strip.move_to(self.row.points[position], animate)

    def _on_arrow(self, _button, direction):
        self.strip.move_by(direction)

    def _on_event(self, controller, _event):
        # The signal's own argument arrives as None in PyGObject.
        event = controller.get_current_event()
        if event is not None and event.get_event_type() in (
                Gdk.EventType.BUTTON_PRESS, Gdk.EventType.TOUCH_BEGIN):
            self._pressing = True
            # The press is over, focus and all, before an idle runs.
            GLib.idle_add(weak_method(self._pressed))
        return False

    def _pressed(self):
        self._pressing = False
        return GLib.SOURCE_REMOVE

    def _on_focus(self, _controller, position):
        # Only focus moved by the keyboard scrolls. A press focuses what
        # it lands on: moving the strip then would take it from under
        # the pointer before the release. The window's focus stays
        # visible through a click, so the press is watched too.
        root = self.get_root()
        if self._pressing or root is None or not root.get_focus_visible():
            return
        found, bounds = self.tiles[position].compute_bounds(self.strip)
        if found and (bounds.get_x() < -0.5 or bounds.get_x()
                      + bounds.get_width() > self.strip.get_width() + 0.5):
            self.show_slide(position)

    def _on_moved(self, _adjustment):
        if self.row.configuring:
            self._on_resized(_adjustment)
            return
        self.row.index = self.ui[SLIDE_KEY] = self._nearest(
            self.strip.heading)
        self._engaged = True
        # An arrow with nowhere left to go is hidden; the focus it held
        # stays in the post.
        offset = self.strip.offset
        focused = None if self.get_root() is None \
            else self.get_root().get_focus()
        if (focused is self.previous and offset <= 0.5) \
                or (focused is self.next
                    and offset >= self.strip.maximum - 0.5):
            self.tiles[self.row.index].grab_focus()
        self.queue_allocate()
        self._load_soon()

    def _on_resized(self, _adjustment):
        # Emitted during allocation: load after it.
        self._load_soon()

    def _load_soon(self):
        if not self._load_source:
            self._load_source = GLib.idle_add(
                weak_method(self._load_visible))

    def _load_visible(self):
        self._load_source = 0
        width = self.strip.get_width()
        if width <= 0:
            return GLib.SOURCE_REMOVE
        seen = []
        for position, tile in enumerate(self.tiles):
            found, bounds = tile.compute_bounds(self.strip)
            if found and bounds.get_x() < width \
                    and bounds.get_x() + bounds.get_width() > 0:
                seen.append(position)
        if seen:
            margin = 1 if self._engaged else 0
            for tile in self.tiles[max(seen[0] - margin, 0):
                                   seen[-1] + 1 + margin]:
                tile.get_child().load()
        return GLib.SOURCE_REMOVE
