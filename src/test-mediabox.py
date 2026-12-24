#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The attachments of a post in a presented window (mediabox.py,
mediatiles.py, stripscroll.py): reachable without a pointer, sized as
planned at every width, loading only what is in view, keeping their place
across rebinds.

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
gi.require_version('Graphene', '1.0')

from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk

if not os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available for widget rendering')
    sys.exit(77)

resource = Gio.Resource.load(os.path.join(builddir, 'src', 'babble.gresource'))
resource._register()

from src import appsettings, medialayout, mediacache, mediatiles
from src.mediabox import MediaBox

failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s %s' % (name, detail))


Adw.init()
Gtk.init()
style = Gtk.CssProvider()
style.load_from_resource('/io/github/mauriciobc/Babble/style.css')
Gtk.StyleContext.add_provider_for_display(
    Gdk.Display.get_default(), style,
    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
settings = Gtk.Settings.get_default()
settings.set_property('gtk-enable-animations', False)


def settle(seconds=0.3):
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


def tiles_of(box):
    return [w for w in walk(box) if w.has_css_class('media-tile')]


def alt_of(tile):
    return next((w for w in walk(tile)
                 if isinstance(w, mediatiles.AltButton)), None)


# The network: every load is recorded, and answered at once only when the
# file is "cached".
requested = []
cached = {}
failing = set()


def fake_load(cls, url, picture, cover=None):
    requested.append(url)
    if url in failing:
        # As the network does: after the call has returned.
        GLib.idle_add(lambda: mediacache._show_broken(picture))
    elif url in cached:
        picture.set_paintable(cached[url])


mediacache._TextureCache.load = classmethod(fake_load)


def texture(width=8, height=6, data=None):
    data = data or bytes([90, 120, 200]) * (width * height)
    return Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8,
                                 GLib.Bytes.new(data), width * 3)


def media(number, width=800, height=600, description=True, **extra):
    data = {'id': str(number), 'type': 'image',
            'url': 'https://example.social/%d.png' % number,
            'description': 'Picture %d' % number if description else None,
            'meta': {'original': {'width': width, 'height': height}}}
    data.update(extra)
    return data


def numbers():
    return sorted(int(url.rsplit('/', 1)[1].split('.')[0])
                  for url in requested)


class Host:
    """A window holding a MediaBox in a column exactly *width* wide."""

    def __init__(self, attachments, width=600, ui=None, bleed=(0, 0),
                 sensitive=False, rtl=False, window=None):
        if rtl:
            Gtk.Widget.set_default_direction(Gtk.TextDirection.RTL)
        self.box = MediaBox()
        self.opened = []
        self.box._open = self.opened.append
        self.box.set_bleed(*bleed)
        self.ui = {} if ui is None else ui
        self.box.set_media(attachments, sensitive, self.ui)
        self.clamp = Adw.Clamp(maximum_size=width, tightening_threshold=width,
                               unit=Adw.LengthUnit.PX, child=self.box,
                               valign=Gtk.Align.START)
        self.window = Gtk.Window(default_width=window or width + 100,
                                 default_height=800)
        self.window.set_child(Gtk.ScrolledWindow(
            child=self.clamp, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.window.present()
        settle()

    @property
    def strip(self):
        return next((w for w in walk(self.box)
                     if isinstance(w, mediatiles.MediaStrip)), None)

    @property
    def tiles(self):
        return tiles_of(self.box)

    def bounds(self, widget):
        return widget.compute_bounds(self.box)[1]

    def centre(self, position):
        bounds = self.bounds(self.tiles[position])
        return bounds.get_x() + bounds.get_width() / 2

    def sizes(self):
        return [(t.get_width(), t.get_height()) for t in self.tiles]

    def close(self):
        self.window.destroy()
        Gtk.Widget.set_default_direction(Gtk.TextDirection.LTR)


# --- Keyboard and names -------------------------------------------------

host = Host([media(1, description=False)])
tile = host.tiles[0]
check('the image tile is focusable', tile.get_focusable())
check('the image tile is a button for assistive tech',
      tile.get_accessible_role() == Gtk.AccessibleRole.BUTTON)
check('the image tile has a key controller',
      any(isinstance(c, Gtk.EventControllerKey)
          for c in list(tile.observe_controllers())))
# Activate the key path the same way EventControllerKey would.
host.box._on_tile_key(None, Gdk.KEY_Return, 0, 0, 0)
check('Return on the tile opens the attachment', host.opened == [0])
check('no description, no ALT button', alt_of(tile) is None)
host.close()

# --- Sizes ----------------------------------------------------------------

SHAPES = {1: [(720, 1280)], 2: [(720, 1280), (900, 900)],
          3: [(1200, 800), (720, 1280), (900, 900)],
          4: [(720, 1280)] * 4,
          7: [(1600, 400), (900, 900), (720, 1280), (1200, 800),
              (900, 900), (720, 1280), (1200, 800)]}
for width in (320, 600, 660):
    for count, shapes in [*SHAPES.items(), (2, [(720, 1280)] * 2)]:
        host = Host([media(10 + i, *shape)
                     for i, shape in enumerate(shapes)], width,
                    bleed=(21, 21))
        planned = medialayout.plan([w / h for w, h in shapes], width)
        name = '%d images at %d' % (count, width)
        check('%s: every one is drawn, at the planned size' % name,
              host.box.get_width() == width
              and host.sizes() == list(planned.boxes)
              and host.box.get_height() == planned.height,
              (host.box.get_width(), host.box.get_height(), host.sizes(),
               planned))
        lefts = [round(host.bounds(t).get_x()) for t in host.tiles]
        ends = [x + t.get_width()
                for x, t in zip(lefts, host.tiles, strict=True)]
        check('%s: one centred row, with no hole' % name,
              lefts[0] == (width - planned.width) // 2
              and all(b - a == medialayout.GAP
                      for a, b in zip(ends[:-1], lefts[1:], strict=True))
              and len({round(host.bounds(t).get_y())
                       for t in host.tiles}) == 1, (lefts, ends))
        check('%s: the row does not ask for a wide window' % name,
              host.box.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
              <= mediatiles.MIN_WIDTH,
              host.box.measure(Gtk.Orientation.HORIZONTAL, -1))
        host.close()

# --- Loading moves nothing ------------------------------------------------

for count in (1, 2, 4):
    host = Host([media(30 + i, 720, 1280,
                       blurhash='LEHV6nWB2yk8pyo0adR*.7kCMdnj')
                 for i in range(count)], 600)
    pictures = [t.get_child() for t in host.tiles]
    before = (host.box.get_height(), host.sizes())
    check('%d loading: the BlurHash stands in' % count,
          all(p.get_paintable() is None and p.placeholder is not None
              for p in pictures))
    for picture in pictures:
        picture.set_paintable(texture(1600, 200))
    settle()
    check('%d loaded: the row is as tall as before' % count,
          (host.box.get_height(), host.sizes()) == before,
          (before, host.box.get_height(), host.sizes()))
    host.close()

host = Host([media(33, blurhash='not a hash')])
check('a bad BlurHash leaves the neutral tint',
      host.tiles[0].get_child().placeholder is None)
host.close()

# --- The BlurHash is decoded only when it is drawn -------------------------

decoded = []
real_decode = mediatiles.blurhash.decode
mediatiles.blurhash.decode = lambda text: (decoded.append(text),
                                           real_decode(text))[1]
HASH = 'LEHV6nWB2yk8pyo0adR*.7kCMdnj'


def redraw(host):
    for _frame in range(3):
        for picture in (t.get_child() for t in host.tiles):
            picture.queue_draw()
        settle(0.1)


url = 'https://example.social/34.png'
cached[url] = texture()
host = Host([media(34, blurhash=HASH)])
redraw(host)
check('a cached picture never decodes its BlurHash', decoded == [], decoded)
host.close()
del cached[url]
host = Host([media(35, blurhash='not a hash')])
redraw(host)
check('a bad BlurHash is parsed once, not at every frame',
      decoded == ['not a hash'], decoded)
host.close()
del decoded[:]
host = Host([media(120 + i, blurhash=HASH) for i in range(7)])
redraw(host)
check('slides out of view decode nothing', len(decoded) == 2, len(decoded))
host.close()
mediatiles.blurhash.decode = real_decode

# --- A file that failed is asked for again ----------------------------------


def broken(host):
    return [t.get_child().has_css_class('broken-image') for t in host.tiles]


def rebind(host, attachments):
    host.box.set_media([dict(a) for a in attachments], False, host.ui)
    settle(0.2)


attachments = [media(130), media(131),
               media(132, url=None, preview_url=None)]
url = attachments[0]['url']
failing.add(url)
del requested[:]
host = Host(attachments)
widgets = host.tiles
check('the failed picture shows as broken',
      broken(host) == [True, False, False] and requested.count(url) == 1,
      (broken(host), requested))
for event in range(2, 4):
    rebind(host, attachments)
    check('a rebind asks once more for a file that keeps failing (%d)'
          % event, requested.count(url) == event, requested)
settle(0.5)
check('... and nothing asks by itself', requested.count(url) == 3, requested)
host.box.set_visible(False)
settle(0.2)
host.box.set_visible(True)
settle(0.2)
check('mapping the box again asks once', requested.count(url) == 4,
      requested)
failing.clear()
cached[url] = texture()
rebind(host, attachments)
check('the rebind after the server recovers shows the picture',
      broken(host) == [False, False, False]
      and host.tiles[0].get_child().get_paintable() is cached[url]
      and host.tiles == widgets, broken(host))
rebind(host, attachments)
check('a loaded picture is not asked for again',
      requested.count(url) == 5
      and requested.count(attachments[1]['url']) == 1
      and None not in requested, requested)
host.close()
del cached[url]

# --- The fade -------------------------------------------------------------

settings.set_property('gtk-enable-animations', True)
host = Host([media(40)])
picture = host.tiles[0].get_child()
picture.set_paintable(texture())
check('a picture that arrives later fades in', picture.opacity_in < 1,
      picture.opacity_in)
settle(0.6)
check('... to the full picture', picture.opacity_in == 1, picture.opacity_in)
host.close()
url = 'https://example.social/40.png'
cached[url] = texture()
host = Host([media(40)])
check('a cached picture does not fade',
      host.tiles[0].get_child().opacity_in == 1)
host.close()
del cached[url]
settings.set_property('gtk-interface-reduced-motion',
                      Gtk.ReducedMotion.REDUCE)
host = Host([media(40)])
host.tiles[0].get_child().set_paintable(texture())
check('with reduced motion it does not fade',
      host.tiles[0].get_child().opacity_in == 1)
host.close()
settings.set_property('gtk-interface-reduced-motion',
                      Gtk.ReducedMotion.NO_PREFERENCE)
settings.set_property('gtk-enable-animations', False)

# --- The focal point stays in view ----------------------------------------


def marked(width, height, across):
    """Blue, with a red square centred on the fraction *across*."""
    data = bytearray([0, 0, 255]) * (width * height)
    left, top = int(across * width) - 10, height // 2 - 10
    for y in range(top, top + 20):
        for x in range(left, left + 20):
            data[(y * width + x) * 3:(y * width + x) * 3 + 3] = (255, 0, 0)
    return texture(width, height, bytes(data))


def red_pixels(widget, window):
    width, height = widget.get_width(), widget.get_height()
    snapshot = Gtk.Snapshot()
    Gtk.WidgetPaintable.new(widget).snapshot(snapshot, width, height)
    drawn = window.get_renderer().render_texture(
        snapshot.to_node(), Graphene.Rect().init(0, 0, width, height))
    downloader = Gdk.TextureDownloader.new(drawn)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
    data, stride = downloader.download_bytes()
    data = data.get_data()
    return sum(1 for y in range(drawn.get_height())
               for x in range(drawn.get_width())
               if data[y * stride + x * 4] > 200
               and data[y * stride + x * 4 + 2] < 60)


# A 4:1 image in a 2:1 box loses half its width; the mark is near an end.
url = 'https://example.social/50.png'
cached[url] = marked(400, 100, 0.925)
for x, seen in ((0.85, True), (0.0, False)):
    attachment = media(50, 400, 100, description=False)
    attachment['meta']['focus'] = {'x': x, 'y': 0}
    host = Host([attachment], 320)
    settle()
    count = red_pixels(host.tiles[0].get_child(), host.window)
    check('focus x=%s: the marked point is %s'
          % (x, 'drawn' if seen else 'cropped away'), bool(count) == seen,
          count)
    host.close()
del cached[url]

# --- The source -----------------------------------------------------------

preview = 'https://example.social/61s.png'
del requested[:]
host = Host([media(60, preview_url=preview)])
check('without the small size the original is asked for',
      requested == ['https://example.social/60.png'], requested)
host.close()
del requested[:]
attachment = media(61, preview_url=preview)
attachment['meta']['small'] = {'width': 4000, 'height': 3000}
host = Host([attachment])
check('a large enough small copy is asked for instead',
      requested == [preview], requested)
host.close()

# --- The carousel ---------------------------------------------------------

del requested[:]
attachments = [media(70 + i) for i in range(7)]
host = Host(attachments, 600, bleed=(21, 21))
strip = host.strip
check('only the slides in view have asked for a file',
      numbers() == [70, 71], requested)
check('the strip reaches 21 px past the column on each side',
      round(host.bounds(strip.strip).get_x()) == -21
      and strip.strip.get_width() == 642,
      (host.bounds(strip.strip).get_x(), strip.strip.get_width()))
check('at the start only the next arrow shows',
      not strip.previous.get_child_visible()
      and strip.next.get_child_visible())
for arrow, text in ((strip.previous, 'Previous Attachment'),
                    (strip.next, 'Next Attachment')):
    check('%s has a tooltip and is at least 34 px' % text,
          arrow.get_tooltip_text() == text
          and arrow.measure(Gtk.Orientation.HORIZONTAL, -1)[0] >= 34
          and arrow.measure(Gtk.Orientation.VERTICAL, -1)[0] >= 34)
alt = alt_of(host.tiles[0])
check('the ALT button is named and at least 24 px high',
      alt.get_tooltip_text() == 'Show or Hide Description'
      and alt.get_height() >= 24, alt.get_height())

strip.next.emit('clicked')
settle()
check('next centres the second slide', abs(host.centre(1) - 300) <= 1,
      host.centre(1))
check('... both arrows show, and the slide is remembered',
      strip.previous.get_child_visible() and strip.next.get_child_visible()
      and host.ui['media_slide'] == 1, host.ui)
check('a slide loads as it comes near, once',
      73 in numbers() and 74 not in numbers()
      and len(requested) == len(set(requested)), requested)

widgets = host.tiles
offset = strip.strip.offset
host.box.set_media([dict(a) for a in attachments], False, host.ui)
settle()
check('the same media keeps its widgets and its slide',
      host.tiles == widgets and host.strip is strip
      and strip.strip.offset == offset)
host.box.set_media([media(1)], False, {})
settle()
host.box.set_media(attachments, False, host.ui)
settle()
check('a recycled box comes back to the slide of its post',
      host.strip is not strip and abs(host.centre(1) - 300) <= 1,
      host.centre(1))
strip = host.strip

host.clamp.set_maximum_size(500)
host.clamp.set_tightening_threshold(500)
settle()
check('a resize keeps the slide at rest',
      host.box.get_width() == 500 and abs(host.centre(1) - 250) <= 1,
      (host.box.get_width(), host.centre(1)))

host.window.set_focus_visible(True)
strip.previous.grab_focus()
strip.previous.emit('clicked')
settle()
check('an arrow that hides while focused hands focus to the slide shown',
      not strip.previous.get_child_visible()
      and host.window.get_focus() is host.tiles[0],
      host.window.get_focus())

def tab():
    """Tab once; what has the focus, by name."""
    host.window.child_focus(Gtk.DirectionType.TAB_FORWARD)
    settle(0.05)
    focused = host.window.get_focus()
    if focused is strip.next:
        return 'next'
    if focused is strip.previous:
        return 'previous'
    for position, tile in enumerate(host.tiles):
        if focused is tile:
            return position
        if focused is not None and focused.is_ancestor(alt_of(tile)):
            return 'alt%d' % position
    return focused


order = [tab() for _step in range(13)]
check('Tab goes through every slide and its ALT button',
      order == ['alt0', 1, 'alt1', 2, 'alt2', 3, 'alt3', 4, 'alt4', 5,
                'alt5', 6, 'alt6'], order)
last = host.bounds(host.tiles[6])
check('... and the focused slide was scrolled into view',
      last.get_x() >= -21
      and last.get_x() + last.get_width() <= host.box.get_width() + 21,
      (last.get_x(), last.get_width()))
# From the middle of the strip both arrows show: first and last stops.
strip.show_slide(3, False)
settle()
strip.previous.grab_focus()
order = [tab(), tab()]
check('the previous arrow comes before the slides', order == [0, 'alt0'],
      order)
strip.show_slide(0, False)
settle()
host.window.set_focus(None)
host.window.child_focus(Gtk.DirectionType.TAB_BACKWARD)
check('the next arrow comes after them',
      host.window.get_focus() is strip.next, host.window.get_focus())
host.window.set_focus(None)
strip.next.grab_focus()
strip.next.activate()
settle(0.6)
check('... and works from the keyboard', strip.strip.offset > 0,
      strip.strip.offset)

before = strip.strip.offset
handled = [c.emit('scroll', 0.0, 1.0)
           for c in list(strip.strip.observe_controllers())
           if isinstance(c, Gtk.EventControllerScroll)]
check('the strip leaves a vertical wheel to the page',
      handled and not any(handled) and strip.strip.offset == before,
      (handled, before, strip.strip.offset))

strip.show_slide(0, False)
settle()
strip.strip.get_hadjustment().set_value(300)
for controller in list(strip.strip.observe_controllers()):
    if isinstance(controller, Gtk.EventControllerScroll):
        controller.emit('scroll-end')
settle()
check('a swipe settles with a slide centred',
      abs(host.centre(1) - 250) <= 1, host.centre(1))
strip.strip.get_hadjustment().set_value(300)
for controller in list(strip.strip.observe_controllers()):
    if isinstance(controller, Gtk.GestureDrag):
        controller.emit('drag-begin', 10.0, 10.0)
        controller.emit('drag-end', 0.0, 0.0)
settle()
check('a tap that stops a move leaves no slide halfway',
      abs(host.centre(1) - 250) <= 1, host.centre(1))
host.close()

# Tab sorts by vertical centre first: the arrows must share the strip's,
# also when its height is odd.
for rtl in (False, True):
    host = Host([media(n) for n in range(1, 5)], width=590, rtl=rtl)
    strip = host.strip
    strip.show_slide(1, False)
    settle()
    check('the carousel has an odd height', strip.get_height() % 2 == 1,
          strip.get_height())
    strip.previous.grab_focus()
    check('Tab goes from the previous arrow to the first slide', tab() == 0,
          host.window.get_focus())
    host.close()

# --- The ALT popover ------------------------------------------------------

LONG = 'A long description.\n' * 80
host = Host([media(80) | {'description': LONG}], 600)
tile = host.tiles[0]
alt = alt_of(tile)
check('the popover is made on first use', alt.get_popover() is None)
check('the picture is described by the whole description',
      tile.get_child().get_alternative_text() == LONG)
alt.popup()
settle()
popover = alt.get_popover()
label = next(w for w in walk(popover) if isinstance(w, Gtk.Label))
check('it holds the description, selectable and not selected',
      popover.get_visible() and label.get_text() == LONG
      and label.get_selectable() and not label.get_selection_bounds()[0],
      label.get_selection_bounds())
settings.set_property('gtk-xft-dpi', 96 * 1024 * 3 // 2)
settle()
check('... still within 360 px with text at 150%', popover.get_width() <= 360,
      popover.get_width())
settings.reset_property('gtk-xft-dpi')
settle()
check('... within 360 px and its height limit',
      popover.get_width() <= 360
      and popover.get_height() <= mediatiles.DESCRIPTION_HEIGHT + 60,
      (popover.get_width(), popover.get_height()))
for controller in list(popover.observe_controllers()):
    if isinstance(controller, Gtk.EventControllerKey):
        controller.emit('key-pressed', Gdk.KEY_Escape, 0, 0)
settle()
check('Escape closes it and it is dropped',
      not popover.get_visible() and alt.get_popover() is None,
      (popover.get_visible(), alt.get_popover()))
check('the viewer did not open', host.opened == [])
host.window.set_focus_visible(True)
alt.grab_focus()
keys = next(c for c in list(tile.observe_controllers())
            if isinstance(c, Gtk.EventControllerKey))
check('a key from the ALT button does not open the viewer',
      not keys.emit('key-pressed', Gdk.KEY_Return, 0, 0)
      and host.opened == [])
tile.grab_focus()
check('the same key on the tile does',
      keys.emit('key-pressed', Gdk.KEY_Return, 0, 0) and host.opened == [0])
host.close()

# --- Pairs ----------------------------------------------------------------

host = Host([media(90), media(91)], 320, bleed=(21, 21))
check('two landscapes in a narrow column are a carousel',
      host.strip.next.get_child_visible()
      and host.strip.strip.get_width() == 362,
      host.strip.strip.get_width())
host.close()
del requested[:]
host = Host([media(92, 720, 1280), media(93, 720, 1280)], 320,
            bleed=(21, 21))
check('two portraits stay side by side, with no arrows, both loading',
      host.strip.strip.get_width() == 320
      and not host.strip.next.get_child_visible()
      and numbers() == [92, 93], (host.strip.strip.get_width(), requested))
host.close()

# --- Sensitive media bleeds once shown ------------------------------------

host = Host([media(95 + i) for i in range(3)], 600, bleed=(21, 21),
            sensitive=True, ui={'media_revealed': True})
revealer = next(w for w in walk(host.box) if isinstance(w, Gtk.Revealer))
check('revealed sensitive media is not clipped at the column',
      revealer.get_overflow() == Gtk.Overflow.VISIBLE)
host.close()
host = Host([media(95 + i) for i in range(3)], 600, sensitive=True)
revealer = next(w for w in walk(host.box) if isinstance(w, Gtk.Revealer))
check('covered sensitive media stays clipped',
      revealer.get_overflow() == Gtk.Overflow.HIDDEN)
host.close()

# --- Right to left --------------------------------------------------------

host = Host([media(100 + i) for i in range(4)], 600, rtl=True)
strip = host.strip
right = host.bounds(host.tiles[0]).get_x() + host.tiles[0].get_width()
check('right to left, the first slide starts at the right',
      round(right) == 600, right)
check('... and only next shows, on the left',
      not strip.previous.get_child_visible()
      and strip.next.get_child_visible()
      and host.bounds(strip.next).get_x() < 100,
      host.bounds(strip.next).get_x())
strip.next.emit('clicked')
settle()
check('next moves leftwards and centres the second slide',
      abs(host.centre(1) - 300) <= 1
      and host.bounds(strip.previous).get_x() > 500, host.centre(1))
host.close()

# --- Letterboxed ------------------------------------------------------------

appsettings.settings().set_boolean('letterbox-media', True)
host = Host([media(110, 1600, 400)], 600)
check('letterboxed media shows the whole image, at its own shape',
      host.tiles[0].get_child().get_content_fit() == Gtk.ContentFit.CONTAIN
      and host.sizes() == [(600, 150)], host.sizes())
host.close()
# The tile is the picture, so the rounded corners and ALT sit on it.
for shapes in ([(720, 1280)], [(1600, 400)], [(720, 1280), (1600, 900)],
               [(1200, 800), (720, 1280), (900, 900)]):
    host = Host([media(60 + i, *shape) for i, shape in enumerate(shapes)],
                600)
    check('letterboxed, %d: each tile has its picture\'s shape' % len(shapes),
          all(abs(w - h * shape[0] / shape[1]) <= 2
              for (w, h), shape in zip(host.sizes(), shapes, strict=True)),
          host.sizes())
    if len(shapes) == 1:
        check('letterboxed, one: no empty bar above or below',
              host.box.get_height() == host.tiles[0].get_height(),
              (host.box.get_height(), host.sizes()))
    host.close()
appsettings.settings().reset('letterbox-media')

# --- A resize into a pair -------------------------------------------------

host = Host([media(160, 1600, 900), media(161, 1600, 900)], 400, window=800)
strip = host.strip


def widen(width):
    host.clamp.set_maximum_size(width)
    host.clamp.set_tightening_threshold(width)
    settle()


host.window.set_focus_visible(True)
for name in ('next', 'previous'):
    widen(400)
    strip.show_slide(0 if name == 'next' else 1, False)
    settle()
    getattr(strip, name).grab_focus()
    widen(600)
    check('the focused %s arrow of a carousel that becomes a pair hands '
          'focus to a slide' % name,
          host.window.get_focus() in host.tiles
          and not strip.next.get_child_visible()
          and not strip.previous.get_child_visible(),
          host.window.get_focus())
check('the strip itself never takes focus',
      not strip.strip.get_focusable() and not strip.strip.grab_focus())
host.close()

# --- A run of posts by one author ------------------------------------------

from src.statusrun import StatusRun, StatusRunRow
from src.timelinedata import StatusItem

mediacache.AvatarCache.load = staticmethod(lambda avatar, account: None)


def post(number):
    return StatusItem({
        'id': str(number), 'created_at': '2026-12-20T10:00:00.000Z',
        'account': {'id': '1', 'acct': 'ana', 'username': 'ana',
                    'display_name': 'Ana', 'emojis': []},
        'content': '<p>A post.</p>', 'visibility': 'public',
        'media_attachments': [media(number * 10 + i) for i in range(3)],
        'emojis': [], 'mentions': [], 'tags': []})


def strips_of(widget):
    return [w for w in walk(widget)
            if isinstance(w, mediatiles.MediaStrip)]


def edges(widget, target):
    bounds = widget.compute_bounds(target)[1]
    return bounds.get_x(), bounds.get_x() + bounds.get_width()


def fills(strip, card, shell):
    return all(abs(a - b) <= 0.5 for a, b in
               zip(edges(strip.strip, shell), edges(card, shell),
                   strict=True))


items = [post(200), post(201), post(202)]
shell = StatusRunRow()
shell.bind(StatusRun(items), None)
window = Gtk.Window(default_width=700, default_height=900)
window.set_child(Gtk.ScrolledWindow(
    child=shell, hscrollbar_policy=Gtk.PolicyType.NEVER))
window.present()
settle(0.8)
strips = strips_of(shell.column)
check('every post of a run has its carousel to the edges of the card',
      len(strips) == 3 and all(fills(s, shell.column, shell)
                               for s in strips),
      [(edges(s.strip, shell), edges(shell.column, shell)) for s in strips])
check('... and clear of the rail',
      all(edges(s.strip, shell)[0] > edges(shell.rail, shell)[1]
          for s in strips))
for item, name in ((items[0], 'lead'), (items[2], 'continuation')):
    shell.bind(StatusRun([item]), None)
    settle(0.5)
    row = shell.rows[0]
    check('a %s post moved out of its run fills its own card' % name,
          fills(strips_of(row)[0], row, shell),
          (edges(strips_of(row)[0].strip, shell), edges(row, shell)))
    shell.bind(StatusRun(items), None)
    settle(0.5)
    check('... and the run card again when moved back',
          all(fills(s, shell.column, shell)
              for s in strips_of(shell.column)))
window.destroy()

if failures:
    print('%d failure(s)' % len(failures))
    sys.exit(1)
print('all mediabox checks passed')
