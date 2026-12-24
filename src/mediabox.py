# SPDX-License-Identifier: GPL-3.0-or-later


import re

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Soup', '3.0')
gi.require_version('GdkPixbuf', '2.0')
gi.require_version('Graphene', '1.0')

from .i18n import gettext as _, ngettext

from gi.repository import (Adw, Gdk, Gtk, Pango)

from . import linkrouting, uihelpers
from .weakconnect import connect_weak, weak_method
from .statustext import (parse_content,
                         shorten_url_text, split_url, url_host)

"""Link previews, the boost carousel and a post's media.

The poll widget lives in :mod:`pollbox`; this module owns the attachment
surface a status row draws.
"""
from . import medialayout, mediatiles
from .timelinebase import decodable_attachment_url, _flag, COLUMN_WIDTH
from .mediacache import _TextureCache, _display_scale, AvatarCache
from .mediainline import GifvTile
from .mediaopen import processing_badge
from .stripscroll import Strip
from .timelinedata import StatusItem


CARD_THUMB_W = 200
CARD_THUMB_H = 96
BOOST_CARD_WIDTH = 272
BOOST_CARD_SPACING = 8


def snap_carousel_offset(value, step, maximum):
    """Scroll offset snapped to the nearest card column."""
    if step <= 0:
        return max(0.0, min(value, maximum))
    snapped = round(value / step) * step
    return max(0.0, min(snapped, maximum))


def status_picture(width, height, *, alternative_text=None,
                   presentation=False, fit=None, kind=Gtk.Picture,
                   hexpand=False):
    """A preview tile: cover unless *fit* says otherwise, shrinkable,
    ``status-media darkenable``. *kind* is ``BlurredPicture`` when a
    server filter should hide the pixels."""
    kwargs = {}
    if presentation:
        kwargs['accessible_role'] = Gtk.AccessibleRole.PRESENTATION
    if alternative_text is not None:
        kwargs['alternative_text'] = alternative_text
    picture = kind(**kwargs)
    picture.set_content_fit(Gtk.ContentFit.COVER if fit is None else fit)
    picture.set_can_shrink(True)
    picture.set_size_request(width, height)
    if hexpand:
        picture.set_hexpand(True)
    picture.add_css_class('status-media')
    picture.add_css_class('darkenable')
    return picture


# What a card keeps of the column on the two sides of its media: 12 of
# margin and 17 of padding each, see style.css.
_CARD_INSET = 58


def _media_width():
    """The widest a post's media gets, in pixels: the column grows with
    the text size."""
    return int(Adw.length_unit_to_px(Adw.LengthUnit.SP, COLUMN_WIDTH,
                                     None)) - _CARD_INSET


def _clean(attachment):
    """*attachment*, with a text field that is no text dropped and what
    cannot be encoded replaced: the server's JSON is not trusted."""
    cleaned = dict(attachment)
    for key in ('type', 'url', 'preview_url', 'remote_url', 'description'):
        value = cleaned.get(key)
        if value is not None:
            cleaned[key] = value.encode('utf-8', 'replace').decode() \
                if isinstance(value, str) else None
    return cleaned


def _rewatch(watch, item, callback):
    """One ``changed`` handler on *item*.

    Drops the previous item's handler when a recycled row binds a
    different item. Returns the ``(item, handler)`` pair to store.
    """
    if watch is not None and watch[0] is not item:
        watched, handler = watch
        watched.disconnect(handler)
        watch = None
    if watch is None:
        watch = (item, connect_weak(item, 'changed', callback))
    return watch


_PEERTUBE_PATH = re.compile(
    r'^/(?:videos/(?:watch|embed)/[^/]+|w/(?:p/)?[^/]+)/?$')
_IFRAME_SRC = re.compile(r'<iframe[^>]*?\ssrc\s*=\s*["\']([^"\']+)', re.I)


def is_peertube_card(card):
    """True for a video preview card of a PeerTube instance.

    PeerTube has no marker in the card, only its URL shapes: the page is
    ``/w/<id>`` or ``/videos/watch/<id>`` and the embed in the card's
    ``html`` is ``/videos/embed/<id>``. A ``video`` card is required, so a
    ``/w/…`` article elsewhere (Wikipedia's ``/w/index.php``) is not."""
    if not isinstance(card, dict) or card.get('type') != 'video':
        return False
    urls = [card.get('url') or '']
    urls += _IFRAME_SRC.findall(card.get('html') or '')
    return any(_PEERTUBE_PATH.match(split_url(url).path)
               for url in urls if split_url(url))


class CardPreview(Gtk.Button):
    """Link/quote preview card built from status.card, Phanpy-style:
    portrait-cropped thumbnail on the LEFT (~40% of the card), text block
    (title / description / muted domain) on the right."""

    def __init__(self, card):
        super().__init__(halign=Gtk.Align.FILL)
        self.add_css_class('card')
        self.add_css_class('status-card')
        self._href = card.get('url') or card.get('uri') or ''
        title = Gtk.Label(label=card.get('title') or '', xalign=0.0,
                          wrap=True, lines=2,
                          ellipsize=Pango.EllipsizeMode.END,
                          wrap_mode=Pango.WrapMode.WORD_CHAR)
        title.add_css_class('heading')
        description = Gtk.Label(label=card.get('description') or '',
                                xalign=0.0, wrap=True, lines=2,
                                ellipsize=Pango.EllipsizeMode.END,
                                wrap_mode=Pango.WrapMode.WORD_CHAR)
        description.add_css_class('caption')
        description.add_css_class('dimmed')
        parts = split_url(self._href)
        info = Gtk.Label(label=url_host(parts) if parts else '', xalign=0.0,
                         ellipsize=Pango.EllipsizeMode.END)
        info.add_css_class('caption')
        info.add_css_class('dimmed')
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2,
                       hexpand=True, valign=Gtk.Align.CENTER)
        text.append(title)
        text.append(description)
        text.append(info)
        content = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER,
                          margin_top=8, margin_bottom=8, margin_start=8,
                          margin_end=8)
        if card.get('image'):
            # Square at minimum, CARD_THUMB_W wide when there is room.
            image = status_picture(CARD_THUMB_H, CARD_THUMB_H,
                                   presentation=True)
            _TextureCache.load(card['image'], image,
                               (CARD_THUMB_W, CARD_THUMB_W))
            thumb = Adw.Clamp(maximum_size=CARD_THUMB_W,
                              tightening_threshold=CARD_THUMB_W,
                              child=image)
            thumb.set_valign(Gtk.Align.CENTER)
            content.append(thumb)
        content.append(text)
        self.set_child(content)
        self._peertube = is_peertube_card(card)
        if self._href:
            connect_weak(self, 'clicked', self._on_clicked)
            gesture = Gtk.GestureClick(button=3)
            connect_weak(gesture, 'pressed', self._on_secondary_pressed)
            self.add_controller(gesture)
        else:
            self.set_sensitive(False)

    def _on_clicked(self, _button):
        if self._peertube:
            # A PeerTube video plays on its own site, in the browser:
            # not in the web column, and not as a fediverse post.
            linkrouting.launch_external(self, self._href)
        else:
            # Through open_link, like a link in the post text: tracking
            # stripped, posts and profiles opened in the app, and the
            # web column when it is on.
            linkrouting.open_link(self, self._href)

    def _on_secondary_pressed(self, _gesture, _n_press, _x, _y):
        """Right-click a link card: read the article, don't open it."""
        if self._peertube:
            return
        from . import reader
        reader.open_reader(self, self._href)


class _SlotPicture(Gtk.Picture):
    """A picture that asks for no size of its own, for an overlay slot of
    fixed size: a container takes its request mode from all its
    children, overlays included, and a plain picture is height-for-width.
    """

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE


class _BoostCard(Gtk.Button):
    """One numbered boost in the carousel; opens the boosted post.

    Every part of a card has a constant size, so GTK measures a card once
    and never at a width: no text wraps by measurement, and a thumbnail
    that arrives later does not change what the card asks for. Building
    and laying out a page of these was the largest single cost of the
    card-population idles (Docs/performance-profiling.md).

    Registered, and held by the carousel that shows it: a card only GTK
    holds can have its wrapper dropped and rebuilt (losing status and
    client), and one left in cyclic garbage used to be disposed by a
    worker thread's collection, off the main thread.
    """

    __gtype_name__ = 'BabbleBoostCard'

    def __init__(self, number, status, client):
        super().__init__(width_request=BOOST_CARD_WIDTH)
        self.add_css_class('card')
        self.add_css_class('boost-card')
        self.status = status
        self.client = client
        account = status['account']
        author = account.get('display_name') or account.get('acct', '')
        media = [a for a in status.get('media_attachments', [])
                 if a.get('type') in ('image', 'gifv')]
        if media:
            self.add_css_class('has-media')
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                      margin_top=8, margin_bottom=8, margin_start=8,
                      margin_end=8)
        self.set_child(box)

        header = Gtk.Box(spacing=6)
        self._badge = Gtk.Label(valign=Gtk.Align.CENTER)
        self._badge.add_css_class('boost-num')
        self._badge.add_css_class('caption-heading')
        self._badge.add_css_class('numeric')
        header.append(self._badge)
        avatar = Adw.Avatar(size=24, show_initials=True, text=author or '?')
        AvatarCache.load(avatar, account)
        header.append(avatar)
        # One character of natural width: the card's width is its own,
        # not its author's name.
        name = Gtk.Label(label=author, xalign=0.0, hexpand=True,
                         max_width_chars=1,
                         ellipsize=Pango.EllipsizeMode.END)
        name.add_css_class('caption-heading')
        header.append(name)
        box.append(header)

        texts = []
        for segment in parse_content(status.get('content', '')):
            if segment['text'] == '\n':
                continue
            texts.append(shorten_url_text(segment['text'])
                         if segment['href'] else segment['text'])
            if len(texts) >= 3:
                break
        summary = ' '.join(texts) or '…'
        # An inscription, not a wrapping label: three lines measured from
        # font metrics, where a label wraps its text at every width it is
        # asked about. An inscription costs more to build (it makes its
        # Pango layout up front), so the one-line name stays a label.
        label = Gtk.Inscription(
            text=summary, xalign=0.0, yalign=0.0, min_chars=0,
            min_lines=1, nat_lines=3, wrap_mode=Pango.WrapMode.WORD_CHAR,
            text_overflow=Gtk.InscriptionOverflow.ELLIPSIZE_END)
        box.append(label)
        self._author = author
        self._summary = summary
        self.set_number(number)

        if media:
            picture = status_picture(-1, 96, presentation=True,
                                     kind=_SlotPicture)
            url = decodable_attachment_url(media[0])
            if url:
                _TextureCache.load(url, picture, (BOOST_CARD_WIDTH, 96))
            # Over a fixed slot rather than measured: a picture is sized
            # height-for-width and asks again when its texture lands.
            slot = Gtk.Overlay(child=Gtk.Box(height_request=96))
            slot.add_overlay(picture)
            box.append(slot)
        connect_weak(self, 'clicked', self._on_clicked)

    def set_number(self, number):
        self._badge.set_label(str(number))
        self.update_property([Gtk.AccessibleProperty.LABEL],
                             ['%d. %s: %s' % (number, self._author,
                                              self._summary)])

    def _on_clicked(self, _button):
        view = getattr(self.get_root(), 'navigation_view', None)
        if view is not None:
            from .thread import push_thread
            push_thread(view, self.client, StatusItem(self.status))


class BoostCarousel(Gtk.Box):
    """Phanpy-style boosts section: a horizontally scrolling strip of
    numbered boost cards with previous and next buttons."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class('boosts-carousel')

        header = Gtk.Box(spacing=6)
        self.title = Gtk.Label(xalign=0.0, hexpand=True)
        self.title.add_css_class('heading')
        header.append(self.title)
        self.prev = self._arrow('go-previous-symbolic',
                                _('Show Previous Boosts'), -1)
        self.next = self._arrow('go-next-symbolic',
                                _('Show Next Boosts'), 1)
        header.append(self.prev)
        header.append(self.next)
        self.append(header)

        self.cards_box = Gtk.Box(spacing=BOOST_CARD_SPACING)
        self.scroll = Strip(weak_method(self._snap), weak_method(self._step))
        self.scroll.set_child(self.cards_box)
        adjustment = self.scroll.get_hadjustment()
        connect_weak(adjustment, 'changed', self._update_arrows)
        connect_weak(adjustment, 'value-changed', self._update_arrows)
        self.append(self.scroll)

    def _arrow(self, icon_name, tooltip, direction):
        button = Gtk.Button(icon_name=icon_name)
        button.add_css_class('flat')
        button.add_css_class('circular')
        uihelpers.set_accessible_label(button, tooltip)
        connect_weak(button, 'clicked', self._page_by, direction)
        return button

    def set_boosts(self, statuses, client=None):
        # Cards are kept for posts still in the strip and only renumbered:
        # a new boost shifts every number but changes no other card.
        current = {}
        child = self.cards_box.get_first_child()
        while child is not None:
            current[id(child.status)] = child
            child = child.get_next_sibling()
        cards = []
        seen = set()
        for status in statuses:
            key = status.get('id')
            if key in seen:
                continue
            seen.add(key)
            card = current.pop(id(status), None)
            if card is None or card.client is not client:
                card = _BoostCard(len(seen), status, client)
            else:
                card.set_number(len(seen))
            cards.append(card)
        for stale in current.values():
            self.cards_box.remove(stale)
        previous = None
        for card in cards:
            if card.get_parent() is None:
                self.cards_box.insert_child_after(card, previous)
            else:
                self.cards_box.reorder_child_after(card, previous)
            previous = card
        # The carousel holds its cards: their wrappers must live as long
        # as the widgets (see _BoostCard).
        self._cards = cards
        self.set_visible(bool(seen))
        self.title.set_text(
            ngettext('%d Boost', '%d Boosts', len(seen)) % len(seen))
        self._update_arrows()

    def _card_step(self):
        card = self.cards_box.get_first_child()
        if card is not None and card.get_width() > 0:
            return card.get_width() + self.cards_box.get_spacing()
        return BOOST_CARD_WIDTH + self.cards_box.get_spacing()

    def _snap(self, offset, maximum):
        return snap_carousel_offset(offset, self._card_step(), maximum)

    def _step(self, offset, direction, _maximum):
        step = self._card_step()
        return (round(offset / step) + direction) * step

    def _page_by(self, _button, direction):
        self.scroll.move_by(direction)

    def _update_arrows(self, *_args):
        adjustment = self.scroll.get_hadjustment()
        self.prev.set_sensitive(adjustment.get_value() > 0.5)
        self.next.set_sensitive(
            adjustment.get_value()
            < adjustment.get_upper() - adjustment.get_page_size() - 0.5)


def _media_badge(text, halign):
    badge = Gtk.Label(label=text, halign=halign, valign=Gtk.Align.END,
                      margin_bottom=6, margin_start=6, margin_end=6,
                      accessible_role=Gtk.AccessibleRole.PRESENTATION)
    badge.add_css_class('osd')
    badge.add_css_class('caption-heading')
    badge.add_css_class('media-badge')
    return badge


MEDIA_KINDS = {'image': _('Image'), 'video': _('Video'),
               'gifv': _('Animated Image'), 'audio': _('Audio')}


class BlurredPicture(Gtk.Picture):
    """A Gtk.Picture blurred at snapshot time: server filters set to
    'blur' reveal the shape of the media without its content, while
    the filter badge above it names what matched."""

    def __init__(self, **kwargs):
        super().__init__(accessible_role=Gtk.AccessibleRole.IMG,
                         **kwargs)

    def do_snapshot(self, snapshot):
        snapshot.push_blur(10.0)
        Gtk.Picture.do_snapshot(self, snapshot)
        snapshot.pop()


class MediaBox(Gtk.Box):
    """The attachments of a post. Images, videos and animated GIFs keep
    their own shapes: one alone, two in a row, more in a carousel
    (:mod:`mediatiles`), with ALT and GIF badges. Clicking a tile opens
    the media viewer at that attachment. Sensitive media stays covered
    until the reader reveals it (or ``show-sensitive-media`` is on);
    ``ui`` keeps that choice, and the carousel's slide, across row
    recycling. Audio and unknown attachments are listed as rows."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class('status-media-box')
        self._attachments = []
        self._status_url = None
        self._shown = None
        self._ui = None
        self._strip = None
        self._pictures = []
        self._bleed = (0, 0)
        connect_weak(self, 'map', self._on_map)

    def _on_map(self, _widget):
        self._retry_failed()

    def _retry_failed(self):
        for picture in self._pictures:
            picture.retry()

    def set_bleed(self, start, end):
        """How far a carousel may reach past this box on each side."""
        self._bleed = (start, end)
        if self._strip is not None:
            self._strip.set_bleed(start, end)

    def set_media(self, attachments, sensitive, ui=None, blur=False,
                  status_url=None):
        self._status_url = status_url
        attachments = [_clean(a) for a in attachments or []
                       if isinstance(a, dict)]
        shown = (attachments, bool(sensitive), bool(blur),
                 _flag('letterbox-media'), _flag('show-sensitive-media'))
        # A favourite or a new count binds the row again: the same media
        # keeps its widgets, loaded files and slide.
        if ui is not None and ui is self._ui and shown == self._shown:
            self._retry_failed()
            return
        # Recorded once built: a failure must not freeze half a box.
        built_for, self._shown, self._ui = ui, None, None
        uihelpers.clear_children(self)
        self._strip = None
        self._pictures = []
        ui = ui if ui is not None else {}
        self._attachments = attachments
        if not self._attachments:
            self.set_visible(False)
            self._shown, self._ui = shown, built_for
            return
        self.set_visible(True)
        visual = [(i, a) for i, a in enumerate(self._attachments)
                  if a.get('type') in ('image', 'video', 'gifv')]
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        if sensitive:
            covered = Gtk.Revealer(
                transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
                child=content)
            uihelpers.unclip_when_open(covered)
            self.append(covered)
        else:
            self.append(content)
        if visual:
            content.append(self._build_media(visual, blur, ui))
        for index, attachment in enumerate(self._attachments):
            if attachment.get('type') not in ('image', 'video', 'gifv'):
                content.append(self._file_row(index, attachment))
        if sensitive and not _flag('show-sensitive-media') \
                and not ui.get('media_revealed'):
            uihelpers.reveal(covered, False)
            reveal = Gtk.Button(label=_('Show Sensitive Content'),
                                halign=Gtk.Align.START)
            connect_weak(reveal, 'clicked', self._toggle_sensitive,
                         covered, ui)
            self.append(reveal)
        elif sensitive:
            uihelpers.reveal(covered, True)
            hide = Gtk.Button(label=_('Hide Sensitive Content'),
                              halign=Gtk.Align.START)
            hide.add_css_class('flat')
            connect_weak(hide, 'clicked', self._toggle_sensitive,
                         covered, ui)
            self.append(hide)
        self._shown, self._ui = shown, built_for

    def _build_media(self, visual, blur, ui):
        whole = _flag('letterbox-media')
        fit = Gtk.ContentFit.CONTAIN if whole else Gtk.ContentFit.COVER
        ratios = [medialayout.ratio_of(a) for _i, a in visual]
        # Decode for the widest column, so a resize decodes nothing again.
        boxes = medialayout.decode_boxes(ratios, _media_width(), whole)
        tiles = [self._build_tile(index, attachment, box, fit, blur, ui)
                 for (index, attachment), box in zip(visual, boxes, strict=True)]
        self._pictures = [tile.get_child() for tile in tiles]
        if len(tiles) == 1:
            return mediatiles.SingleMedia(tiles[0], ratios[0], whole)
        self._strip = mediatiles.MediaStrip(tiles, ratios, ui, self._bleed,
                                            whole)
        return self._strip

    def _build_tile(self, index, attachment, box, fit, blur, ui):
        kind = attachment.get('type')
        description = attachment.get('description')
        caption = description or MEDIA_KINDS.get(kind, _('Image'))
        picture_class = mediatiles.BlurredMediaPicture if blur \
            else mediatiles.MediaPicture
        picture = picture_class(
            focus=medialayout.focus_of(attachment),
            blurhash_text=attachment.get('blurhash'),
            alternative_text=caption, content_fit=fit, can_shrink=True)
        picture.add_css_class('status-media')
        picture.add_css_class('darkenable')
        # Focusable like Catch Up's tile in tiles_render.py: a bare
        # Overlay with only GestureClick is unreachable from the keyboard.
        if kind == 'gifv' and not blur:
            # Plays inline while it is the most visible one in view.
            overlay = GifvTile(
                attachment, ui, picture, focusable=True,
                accessible_role=Gtk.AccessibleRole.BUTTON)
        else:
            overlay = Gtk.Overlay(
                focusable=True,
                accessible_role=Gtk.AccessibleRole.BUTTON)
        overlay.add_css_class('media-tile')
        overlay.update_property(
            [Gtk.AccessibleProperty.LABEL], [caption])
        overlay.set_child(picture)
        if description:
            overlay.add_overlay(mediatiles.AltButton(description))
        if kind == 'gifv':
            overlay.add_overlay(_media_badge('GIF', Gtk.Align.END))
        elif kind == 'video':
            play = Gtk.Image(
                icon_name='media-playback-start-symbolic',
                pixel_size=24, halign=Gtk.Align.CENTER,
                valign=Gtk.Align.CENTER,
                accessible_role=Gtk.AccessibleRole.PRESENTATION)
            play.add_css_class('osd')
            overlay.add_overlay(play)
        click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
        connect_weak(click, 'released', self._on_tile_clicked, index)
        overlay.add_controller(click)
        keys = Gtk.EventControllerKey()
        connect_weak(keys, 'key-pressed', self._on_tile_key, index)
        overlay.add_controller(keys)
        if not blur:
            # Dragging a tile out drops the attachment; a blurred one
            # stays put until the reader chooses to see it.
            drag = Gtk.DragSource(actions=Gdk.DragAction.COPY)
            connect_weak(drag, 'prepare', self._on_tile_drag_prepare,
                         index)
            overlay.add_controller(drag)
        overlay.set_cursor_from_name('pointer')
        url = medialayout.tile_url(
            attachment, box, _display_scale(),
            decodable_attachment_url(attachment),
            cover=fit == Gtk.ContentFit.COVER)
        picture.set_source(url, box)
        if not url:
            # Still being processed by the server: no picture yet. Say so
            # rather than leave a blank tile; a click opens the viewer,
            # which explains or loads the original.
            overlay.add_overlay(processing_badge())
        return overlay

    def _file_row(self, index, attachment):
        kind = attachment.get('type')
        icon = 'audio-x-generic-symbolic' if kind == 'audio' \
            else 'text-x-generic-symbolic'
        title = attachment.get('description') \
            or MEDIA_KINDS.get(kind, _('Attachment'))
        button = Gtk.Button()
        button.add_css_class('flat')
        line = Gtk.Box(spacing=8)
        line.append(Gtk.Image(icon_name=icon,
                              accessible_role=Gtk.AccessibleRole.PRESENTATION))
        label = Gtk.Label(label=title, xalign=0.0, hexpand=True,
                          ellipsize=Pango.EllipsizeMode.END)
        line.append(label)
        button.set_child(line)
        connect_weak(button, 'clicked', self._on_file_clicked, index)
        return button

    def _on_file_clicked(self, _button, index):
        self._open(index)

    def _on_tile_clicked(self, gesture, _n_press, _x, _y, index):
        # Claim the click: otherwise the ListView's single-click
        # activation opens the thread of the containing row too.
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._open(index)

    def _on_tile_key(self, controller, keyval, _keycode, _state, index):
        # A key from the ALT or pause button inside the tile is theirs.
        if controller is not None and controller.get_widget() is not None \
                and not controller.get_widget().is_focus():
            return False
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            self._open(index)
            return True
        return False

    def _on_tile_drag_prepare(self, source, _x, _y, index):
        if index >= len(self._attachments):
            return None
        attachment = self._attachments[index]
        url = attachment.get('url') or attachment.get('remote_url')
        # The tile shows its texture from _TextureCache once decoded.
        texture = source.get_widget().get_child().get_paintable()
        if not isinstance(texture, Gdk.Texture):
            texture = None
        from .mediaexport import media_provider, set_drag_texture
        if texture is not None:
            set_drag_texture(source, texture)
        # A video's tile is its preview frame, not the attachment.
        return media_provider(
            url, texture if attachment.get('type') == 'image' else None)

    def _open(self, index):
        from .mediaviewer import present_media
        present_media(self, self._attachments, index,
                      status_url=self._status_url)

    def _toggle_sensitive(self, button, covered, ui):
        revealed = not covered.get_reveal_child()
        ui['media_revealed'] = revealed
        uihelpers.reveal(covered, revealed, animate=True)
        if revealed:
            button.set_label(_('Hide Sensitive Content'))
            button.add_css_class('flat')
        else:
            button.set_label(_('Show Sensitive Content'))
            button.remove_css_class('flat')


# Settings, locale and status helpers
