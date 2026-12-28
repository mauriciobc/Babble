# SPDX-License-Identifier: GPL-3.0-or-later

"""Shared custom-emoji text machinery.

Home of the InlineEmojiText renderer used for rendered status/profile
text: every segment flows through ONE wrapped Gtk.TextView where
::shortcode: occurrences become Gtk.Image child anchors loaded through
EmojiTextures, links stay clickable and the raw string survives as the
accessible label.  Originally written for the profile sheet; timeline
post bodies now reuse the same pipeline.

Shortcodes resolve in two layers: whatever the entity's own payload
declares, and the signed-in instance's whole custom-emoji set published
here by :mod:`emojichooser`.
"""

import re
from .i18n import gettext as _

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Soup', '3.0')

from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from . import emojianim, imagecache
from .weakconnect import connect_weak, weak_method

EMOJI_RE = re.compile(r':([A-Za-z0-9_+\-]+):')

# An instance can publish thousands of emoji; only a screenful is ever
# visible at once, so the decoded cache stays deliberately small.
EMOJI_TEXTURE_CACHE_SIZE = 128

# An instance publishes its whole custom-emoji set through
# ``GET /api/v1/custom_emojis``; emojichooser publishes it here once per
# session and every payload bank is layered on top of it (the Tuba
# ``InstanceAccount.instance_emojis`` layer).  Looked up through
# :func:`lookup_emoji` rather than merged into a fresh dict, because an
# instance can define thousands of emoji and a timeline rebinds a bank
# per row.
_instance_bank = {}


def set_instance_emoji_bank(bank):
    """Publish shortcode -> image URL for the signed-in instance."""
    global _instance_bank
    _instance_bank = bank if bank is not None else {}


def lookup_emoji(emojis, shortcode):
    """Image URL for *shortcode*: the payload bank first, so a remote
    post keeps the emoji its own instance drew, then the instance-wide
    bank.  ``None`` means no layer knows the code and it stays literal
    text."""
    return emojis.get(shortcode) or _instance_bank.get(shortcode)


def launch_uri(widget, uri):
    """Open *uri* via Gtk.UriLauncher (OpenURI portal on Flatpak).

    Every link that comes from a server ends here. Only URIs
    :func:`statustext.is_launchable_uri` accepts are handed over —
    http(s) and mailto — so federated HTML cannot steer the host to
    file/javascript/smb. ``can_launch`` is checked first so a missing
    mail client (or other handler) toasts instead of a silent portal
    "success", the same idea as ``window.help_available``."""
    from .statustext import is_launchable_uri
    root = widget.get_root()
    if not is_launchable_uri(uri):
        if hasattr(root, 'show_toast'):
            root.show_toast(_('Could not open link'))
        return
    launcher = Gtk.UriLauncher.new(uri)
    if not launcher.can_launch(root):
        if hasattr(root, 'show_toast'):
            root.show_toast(_('Could not open link'))
        return
    launcher.launch(root, None, _on_uri_launched, widget)


def _on_uri_launched(launcher, result, widget):
    try:
        launcher.launch_finish(result)
    except GLib.Error as error:
        root = widget.get_root()
        if not error.matches(Gtk.DialogError.quark(),
                             Gtk.DialogError.DISMISSED) \
                and hasattr(root, 'show_toast'):
            root.show_toast(_('Could not open link'))


def content_segments(raw_html):
    """parse_content is the shared converter; raw non-HTML payload now
    survives via the trailing-flush fix there."""
    from .statustext import parse_content
    return parse_content(raw_html or '')


def emoji_bank_from(emojis):
    """shortcode -> image URL from one Mastodon ``emojis`` array."""
    bank = {}
    for emoji in emojis or []:
        code = emoji.get('shortcode')
        url = emoji.get('static_url') or emoji.get('url')
        if code and url:
            bank[code] = url
            # The bank stays the static image; the original that moves
            # is looked up from it when the emoji is drawn.
            emojianim.register(emoji.get('static_url'), emoji.get('url'))
    return bank


def emoji_bank(account):
    """shortcode -> static image URL from a Mastodon `emojis` payload."""
    return emoji_bank_from((account or {}).get('emojis'))


def poll_emoji_bank(poll):
    """shortcode -> image URL declared by a poll's option titles."""
    return emoji_bank_from((poll or {}).get('emojis'))


def status_emoji_bank(status):
    """shortcode -> image URL for one status payload.

    Merges the account bank with the status's own `emojis` payload:
    the shortcodes as declared (including combined/dash-prefixed ones
    copied verbatim from the payload) are the only keys honoured — the
    renderer never guesses, so a shortcode neither the payload nor the
    instance declares stays literal text.  See :func:`lookup_emoji` for
    how the instance-wide bank joins in."""
    bank = emoji_bank(status.get('account') or {})
    bank.update(emoji_bank_from(status.get('emojis')))
    return bank


class EmojiTextures:
    """Async custom-emoji texture cache keyed by image URL.

    Bounded because an instance can define thousands of emoji and a long
    reading session would otherwise keep every one of them decoded. The
    fetch, the coalescing and the LRU are the shared imagecache's.
    """

    store = imagecache.Store(EMOJI_TEXTURE_CACHE_SIZE)
    fetcher = None

    @classmethod
    def _fetch(cls):
        if cls.fetcher is None:
            from .mediacache import _decode_async
            cls.fetcher = imagecache.Fetcher(
                cls.store,
                # An inline emoji is drawn at 14-24 px; the server's file
                # is usually that size already, so decode it whole rather
                # than scaling a header down to nothing.
                lambda data, key, cancellable, done: _decode_async(
                    data, None, cancellable,
                    lambda texture, error: done(texture,
                                                error and error.message)))
        return cls.fetcher

    @classmethod
    def bind(cls, image, url):
        """Load *url* into *image* through the shared decoded cache."""
        cls._fetch().fetch(
            url, lambda texture, _reason: None if texture is None
            else image.set_from_paintable(texture))


class InlineEmojiText(Gtk.TextView):
    """Rendered text/body copy with custom emoji images inline.

    All segments flow through ONE wrapped Gtk.TextView(:shortcode:
    occurrences are replaced by Gtk.Image child anchors), so links,
    spacing and wrapping behave like a label while images sit inside the
    line.  The raw string (shortcodes intact) is kept as the accessible
    label for screen readers.

    Links are underlined and accent-coloured.  A body that holds links
    is focusable: Tab and Shift+Tab step through its links, Return opens
    the selected one."""

    __gtype_name__ = 'BabbleInlineEmojiText'

    def __init__(self, emoji_size=16, shorten_links=False,
                 paragraph_gap=False, single_line=False, **kwargs):
        super().__init__(**kwargs)
        self._raw = ''
        self._emoji_size = emoji_size
        self._shorten_links = shorten_links
        self._paragraph_gap = paragraph_gap
        self._links = []
        self._link_tags = {}
        # href -> hashtag name, for the anchors parse_content flagged.
        self._link_hashtags = {}
        self._style_ids = []
        # Pango layout of the current text for do_measure's estimate.
        self._estimate_layout = None
        self._estimate_spaced = False
        # Width the height was last checked against in do_size_allocate.
        self._checked_width = 0
        # Height forced by the show more / less animation.
        self._height_override = None
        self.set_editable(False)
        # Nothing is ever typed here. A platform input-method module (IBus)
        # keeps a strong reference to its client text view, which is only
        # dropped in the view's dispose: the view could then never be
        # freed. The built-in simple context holds no such reference.
        self.set_property('im-module', 'gtk-im-context-simple')
        self.set_focusable(False)
        self.set_vexpand(False)
        if single_line:
            # Header lines (display name, boost byline): WORD_CHAR at zero
            # width stacks one glyph per row and blows up the card.
            self.set_wrap_mode(Gtk.WrapMode.NONE)
        else:
            self.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            # Gtk.TextView clips to its bounds, which cuts an emoji that
            # grows under the pointer (style.css) on the outer lines.
            self.set_overflow(Gtk.Overflow.VISIBLE)
        self.set_left_margin(0)
        self.set_right_margin(0)
        self.set_top_margin(0)
        self.set_bottom_margin(0)
        self.set_pixels_below_lines(0)
        self._buffer = Gtk.TextBuffer()
        self.set_buffer(self._buffer)
        self._style_tags = {
            'bold': self._buffer.create_tag(
                'markdown-bold', weight=Pango.Weight.BOLD),
            'italic': self._buffer.create_tag(
                'markdown-italic', style=Pango.Style.ITALIC),
            'strike': self._buffer.create_tag(
                'markdown-strike', strikethrough=True),
            'code': self._buffer.create_tag(
                'markdown-code', family='monospace'),
        }
        self.add_css_class('inline')
        self.add_css_class('inline-emoji-text')

        click = Gtk.GestureClick.new()
        click.set_button(1)
        connect_weak(click, 'released', self._on_link_clicked)
        self.add_controller(click)

        # Links get the hand pointer; everything else keeps the text
        # view's own cursor. That one is read on map, not here: setting
        # the input module above drops the cursor to the "none" GTK
        # hides the pointer with while typing, and only mapping gives
        # the view "text" again. Cached here, it made leaving a link
        # hide the mouse pointer over every body that has one.
        self._text_cursor = None
        self._over_link = False
        motion = Gtk.EventControllerMotion.new()
        connect_weak(motion, 'motion', self._on_motion)
        connect_weak(motion, 'leave', self._on_leave)
        self.add_controller(motion)

        keys = Gtk.EventControllerKey.new()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        connect_weak(keys, 'key-pressed', self._on_key_pressed)
        self.add_controller(keys)

        focus = Gtk.EventControllerFocus.new()
        connect_weak(focus, 'enter', self._on_focus_enter)
        self.add_controller(focus)

        # Weak even on self: a Gtk.TextView holds internal references to
        # itself, so PyGObject cannot collect a wrapper whose own
        # handlers point back at it.
        connect_weak(self, 'map', self._on_map)
        connect_weak(self, 'unmap', self._on_unmap)

    def set_emoji_size(self, size):
        """Pixel size of inline custom emojis for the next
        :meth:`set_segments`."""
        self._emoji_size = size

    def do_get_request_mode(self):
        # Gtk.TextView asks for a constant size, so containers never tell
        # it the width it is measured for; wrapped text needs it.
        if self.get_wrap_mode() == Gtk.WrapMode.NONE:
            return Gtk.SizeRequestMode.CONSTANT_SIZE
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        if self._height_override is not None \
                and orientation == Gtk.Orientation.VERTICAL:
            h = self._height_override
            return h, h, -1, -1
        if orientation == Gtk.Orientation.HORIZONTAL \
                and self.get_wrap_mode() == Gtk.WrapMode.NONE:
            # Gtk.TextView reports 0 as the natural width of unwrapped
            # text, so a header line (boost byline, display name) only
            # showed when it was given spare width to expand into. Ask
            # for the text's own width, inline emoji images included;
            # the minimum stays 0 so a long name can still be squeezed.
            layout = self._estimate()
            layout.set_width(-1)
            buf = self._buffer
            images = buf.get_slice(buf.get_start_iter(), buf.get_end_iter(),
                                   True).count('\ufffc')
            natural = layout.get_pixel_size()[0] \
                + images * self._emoji_size + self.get_left_margin() \
                + self.get_right_margin()
            return 0, natural, -1, -1
        if orientation != Gtk.Orientation.VERTICAL:
            minimum, natural, _b, _b = Gtk.TextView.do_measure(
                self, orientation, for_size)
            return minimum, natural, -1, -1
        if self.get_wrap_mode() == Gtk.WrapMode.NONE:
            # A single line is as tall as its text, whatever its emoji
            # reserve. The margins that drop an emoji into the descent
            # (style.css) make it measure smaller than the line, and the
            # first layout, taken before the view has a width, stood the
            # text on that and cut it off.
            text = self._estimate()
            text.set_width(-1)
            height = text.get_pixel_size()[1] + self.get_top_margin() \
                + self.get_bottom_margin()
            minimum, natural, _b, _b = Gtk.TextView.do_measure(
                self, orientation, for_size)
            return max(minimum, height), max(natural, height), -1, -1
        if self.get_width() > 0:
            minimum, natural, _b, _b = Gtk.TextView.do_measure(
                self, orientation, for_size)
            # Chained through PyGObject the baselines come back as 0;
            # Gtk.TextView itself reports none.
            return minimum, natural, -1, -1
        # Gtk.TextView ignores for_size and answers with its text wrapped
        # to its last allocated width: 1px before the first allocation,
        # i.e. one character per line. A fresh list row would then
        # measure tens of thousands of pixels tall, which blows up the
        # scrollable height and makes the list realize far more rows
        # than it shows. Until the view has a width, answer with the
        # height of its text wrapped to the width being asked about
        # (unwrapped when no width is given).
        layout = self._estimate()
        if for_size > 0:
            layout.set_width(max(1, for_size - self.get_left_margin()
                                 - self.get_right_margin()) * Pango.SCALE)
        else:
            layout.set_width(-1)
        height = layout.get_pixel_size()[1] + self.get_top_margin() \
            + self.get_bottom_margin()
        return height, height, -1, -1

    def do_size_allocate(self, width, height, baseline):
        Gtk.TextView.do_size_allocate(self, width, height, baseline)
        if self.get_wrap_mode() == Gtk.WrapMode.NONE:
            # A line squeezed below its text's width needs the clip to
            # stay off its neighbours; one that fits must not cut an
            # emoji growing under the pointer.
            natural = self.do_measure(Gtk.Orientation.HORIZONTAL, -1)[1]
            self.set_overflow(Gtk.Overflow.HIDDEN if natural > width
                              else Gtk.Overflow.VISIBLE)
            return
        if width == self._checked_width \
                or self._height_override is not None:
            return
        self._checked_width = width
        # The height this was allocated was measured at another width:
        # do_measure's plain-text estimate before the first allocation
        # (no inline images, no taller emoji lines), or the previous
        # width, which Gtk.TextView answers with whatever width it is
        # asked about. A list view measures its rows again; a plain box
        # (the thread view) keeps the stale height and clips the text.
        real = Gtk.TextView.do_measure(
            self, Gtk.Orientation.VERTICAL, width)[1]
        if real != height:
            # A resize queued during allocation is dropped; queue it for
            # the next frame.
            self.add_tick_callback(weak_method(self._requeue_resize))

    def _requeue_resize(self, _widget, _clock):
        self.queue_resize()
        return GLib.SOURCE_REMOVE

    def _estimate(self):
        """Pango layout of the plain text, for measuring before (or
        instead of) Gtk.TextView's own layout."""
        layout = self._estimate_layout
        root = self.get_root()
        spaced = root is not None and root.has_css_class('large-line-height')
        # The preference can change while the row is on screen.
        if layout is None or spaced != self._estimate_spaced:
            buf = self._buffer
            layout = self.create_pango_layout(
                buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True))
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
            if spaced:
                # The layout does not carry CSS line-height; without it
                # a new row measures short and the list then shifts.
                attrs = Pango.AttrList()
                attrs.insert(Pango.attr_line_height_new(1.4))
                layout.set_attributes(attrs)
            self._estimate_layout = layout
            self._estimate_spaced = spaced
        return layout

    def _context(self):
        """URL shortening. Imported lazily: statustext imports Gio,
        and this module is imported while gi versions are still being
        required."""
        from . import statustext
        return statustext

    def _on_map(self, _widget):
        # GTK sets the text cursor itself as the view maps; see __init__.
        self._text_cursor = self.get_cursor()
        manager = Adw.StyleManager.get_default()
        self._style_ids = [
            manager.connect('notify::dark', self._update_link_color),
            manager.connect('notify::accent-color',
                            self._update_link_color)]
        self._update_link_color()

    def _on_unmap(self, _widget):
        manager = Adw.StyleManager.get_default()
        for handler in self._style_ids:
            manager.disconnect(handler)
        self._style_ids = []

    def _update_link_color(self, *_args):
        manager = Adw.StyleManager.get_default()
        color = manager.get_accent_color().to_standalone_rgba(
            manager.get_dark())
        for tag in self._link_tags.values():
            tag.set_property('foreground-rgba', color)

    def _clear_run(self):
        # Drop the previous run's tags: create_tag adds them to the
        # buffer's tag table and nothing else removes them, so a recycled
        # timeline row would grow the table on every rebind.
        table = self._buffer.get_tag_table()
        for tag in self._link_tags.values():
            table.remove(tag)
        self._buffer.set_text('', -1)
        self._link_tags = {}
        self._link_hashtags = {}
        self._estimate_layout = None
        self._links = []

    def _link_tag(self, href):
        tag = self._link_tags.get(href)
        if tag is None:
            tag = self._buffer.create_tag(None,
                                          underline=Pango.Underline.SINGLE)
            tag.babble_href = href
            self._link_tags[href] = tag
        return tag

    def _put(self, text, tag=None, style_tags=()):
        """Append *text* under the link *tag* and *style_tags*."""
        buf = self._buffer
        start = buf.get_char_count()
        buf.insert(buf.get_end_iter(), text, -1)
        if tag is None and not style_tags:
            return
        end = buf.get_char_count()
        begin_it = buf.get_iter_at_offset(start)
        end_it = buf.get_iter_at_offset(end)
        if tag is not None:
            buf.apply_tag(tag, begin_it, end_it)
            self._links.append((start, end, tag.babble_href))
        for style_tag in style_tags:
            buf.apply_tag(style_tag, begin_it, end_it)

    def _put_emoji(self, url, shortcode):
        image = emojianim.EmojiImage(
            accessible_role=Gtk.AccessibleRole.PRESENTATION)
        image.set_pixel_size(self._emoji_size)
        image.add_css_class('custom-emoji')
        # The shortcode as a tooltip, like the reference frontend's
        # title attribute: a bare emoji image gives no other hint of
        # what it stands for.
        image.set_tooltip_text(':%s:' % shortcode)
        image.bind(url)
        anchor = self._buffer.create_child_anchor(self._buffer.get_end_iter())
        self.add_child_at_anchor(image, anchor)
        image.set_visible(True)

    def _put_with_emojis(self, text, emojis, tag, style_tags):
        """:meth:`_put`, with an image for each shortcode *emojis* has."""
        position = 0
        for match in EMOJI_RE.finditer(text):
            if match.start() > position:
                self._put(text[position:match.start()], tag, style_tags)
            url = lookup_emoji(emojis, match.group(1))
            if url:
                self._put_emoji(url, match.group(1))
            else:
                self._put(match.group(0), tag, style_tags)
            position = match.end()
        if position < len(text):
            self._put(text[position:], tag, style_tags)

    def _put_segment(self, segment, emojis):
        """Append one segment; the plain text it stands for."""
        text, href = segment['text'], segment['href']
        if segment.get('hashtag') and href:
            # A name cannot contain whitespace; take the first token
            # in case the same-href merge joined two anchors.
            name = text.strip().lstrip('#＃').split(None, 1)[0].strip()
            if name:
                self._link_hashtags[href] = name
        tag = self._link_tag(href) if href else None
        style_tags = [self._style_tags[key]
                      for key in ('bold', 'italic', 'strike')
                      if segment.get(key)]
        if segment.get('code') or segment.get('code_block'):
            style_tags.append(self._style_tags['code'])
            self._put(text, tag, style_tags)
            return text
        if self._shorten_links and href:
            text = self._context().shorten_url_text(text)
        self._put_with_emojis(text, emojis, tag, style_tags)
        return text

    def set_segments(self, segments, emojis=None):
        """Render *segments*; emojis maps shortcode -> image URL."""
        self._clear_run()
        plain = ''
        breaks = 0
        space_after = True
        for segment in segments:
            if segment['text'] == '\n':
                if segment.get('br'):
                    breaks += 1
                else:
                    breaks = max(breaks, 2 if self._paragraph_gap else 1)
                continue
            gap = ''
            if plain and breaks:
                gap = '\n' * breaks
            elif plain and plain[-1] not in '\n ' and (
                    segment.get('sp_before', True) or space_after):
                gap = ' '
            if gap:
                self._put(gap)
            breaks = 0
            space_after = segment.get('sp_after', True)
            plain += gap + self._put_segment(segment, emojis or {})

        self._raw = plain.strip()
        self.update_property([Gtk.AccessibleProperty.LABEL], [self._raw])
        self.set_focusable(bool(self._links))
        self.set_cursor_visible(bool(self._links))
        if self.get_mapped():
            self._update_link_color()

    def _href_at_offset(self, offset):
        for start, end, href in self._links:
            if start <= offset < end:
                return href
        return None

    def _href_at(self, x, y):
        wx, wy = self.window_to_buffer_coords(Gtk.TextWindowType.WIDGET,
                                              int(x), int(y))
        over_text, location = self.get_iter_at_location(wx, wy)
        if not over_text:
            return None
        return self._href_at_offset(location.get_offset())

    def _set_over_link(self, over):
        if over != self._over_link:
            self._over_link = over
            if over:
                self.set_cursor_from_name('pointer')
            else:
                self.set_cursor(self._text_cursor)

    def _on_motion(self, _controller, x, y):
        self._set_over_link(bool(self._links)
                            and self._href_at(x, y) is not None)

    def _on_leave(self, _controller):
        self._set_over_link(False)

    def _on_link_clicked(self, controller, n_press, x, y):
        href = self._href_at(x, y)
        if not href:
            return
        controller.set_state(Gtk.EventSequenceState.CLAIMED)
        self._open(href)

    def _open(self, href):
        """In-app routing (mentions, hashtags, fediverse links); set
        ``link_mentions`` to the status payload's ``mentions`` so they
        resolve exactly. Hashtags are already known from the rendered
        segments, so a normalized ``tags`` payload cannot misroute them."""
        from .linkrouting import open_link
        open_link(self, href, mentions=getattr(self, 'link_mentions', None),
                  tag=self._link_hashtags.get(href))

    def _caret_offset(self):
        return self._buffer.get_iter_at_mark(
            self._buffer.get_insert()).get_offset()

    def _select_link(self, index):
        start, end, _href = self._links[index]
        self._buffer.select_range(self._buffer.get_iter_at_offset(start),
                                  self._buffer.get_iter_at_offset(end))

    def _on_focus_enter(self, _controller):
        if self._links and self.has_visible_focus():
            self._select_link(0)

    def _on_key_pressed(self, _controller, keyval, _keycode, _state):
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter):
            href = self._href_at_offset(self._caret_offset())
            if href:
                self._open(href)
            return bool(href)
        if keyval not in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab):
            return False
        caret = self._caret_offset()
        if keyval == Gdk.KEY_Tab:
            targets = [i for i, link in enumerate(self._links)
                       if link[0] > caret]
            index = targets[0] if targets else None
        else:
            targets = [i for i, link in enumerate(self._links)
                       if link[0] < caret]
            index = targets[-1] if targets else None
        if index is None:
            return False
        self._select_link(index)
        return True
