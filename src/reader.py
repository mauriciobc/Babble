# SPDX-License-Identifier: GPL-3.0-or-later
"""Reader mode: a distraction-free view of a linked article.

Extraction is stdlib-only: the page's ``<article>`` (or the longest run
of paragraphs) is reduced to text, scripts and chrome dropped. The
dialog keeps an "Open in Browser" button always visible.
"""

import html.parser
import urllib.parse

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Soup', '3.0')

from gi.repository import GLib, Gtk, Soup

from . import feedback
from .i18n import gettext as _
from .imagecache import HTTP_TIMEOUT_SECONDS
from .mastodon import user_agent
from .weakconnect import connect_weak

_SKIP_TAGS = {'script', 'style', 'noscript', 'nav', 'header', 'footer',
              'form', 'button', 'svg', 'aside'}
_BLOCK_TAGS = {'p', 'br', 'div', 'section', 'article', 'li', 'h1', 'h2',
               'h3', 'h4', 'blockquote', 'tr'}


class _TextExtractor(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ''
        self._in_title = False
        self._skip = 0
        self._article = 0
        self.article_parts = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1
        if tag == 'title':
            self._in_title = True
        if tag == 'article':
            self._article += 1
        if tag in _BLOCK_TAGS:
            self._emit('\n')

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and self._skip:
            self._skip -= 1
        if tag == 'title':
            self._in_title = False
        if tag == 'article' and self._article:
            self._article -= 1
        if tag in _BLOCK_TAGS:
            self._emit('\n')

    def _emit(self, text):
        if self._skip:
            return
        self.parts.append(text)
        if self._article:
            self.article_parts.append(text)

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        self._emit(data)


def extract_article(html_text):
    """``(title, text)`` read out of *html_text*: the article body when
    the page has one and it is substantial, else all paragraph text."""
    parser = _TextExtractor()
    try:
        parser.feed(html_text or '')
    except Exception:
        pass

    def clean(parts):
        lines = [' '.join(line.split()) for line in ''.join(parts).splitlines()]
        return '\n\n'.join(line for line in lines if line)

    article = clean(parser.article_parts)
    body = clean(parser.parts)
    text = article if len(article) >= 200 else body
    return ' '.join(parser.title.split()), text


class ReaderDialog(feedback.ToastDialog):
    """The extracted article, with Open in Browser always visible."""

    def __init__(self, url, title='', text=''):
        super().__init__(title or _('Reader'), 640, 720)
        self.url = url
        open_button = Gtk.Button(label=_('Open in _Browser'),
                                 use_underline=True)
        connect_weak(open_button, 'clicked', self._on_open_browser)
        self.header.pack_end(open_button)
        self._title = Gtk.Label(label=title, xalign=0.0, wrap=True)
        self._title.add_css_class('title-2')
        self._body = Gtk.Label(label=text, xalign=0.0, wrap=True,
                               valign=Gtk.Align.START)
        self._body.set_selectable(True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                      margin_top=18, margin_bottom=18, margin_start=18,
                      margin_end=18)
        box.append(self._title)
        box.append(self._body)
        scrolled = Gtk.ScrolledWindow(vexpand=True)
        scrolled.set_child(box)
        self.set_content(scrolled)
        self.set_content_size_request(640, 720)

    def set_article(self, title, text):
        if title:
            self._title.set_text(title)
            self.set_title(title)
        self._body.set_text(text or _('No readable text was found on '
                                      'this page.'))

    def _on_open_browser(self, _button):
        if self.url:
            from . import linkrouting
            linkrouting.launch_external(self, self.url)


def fetch_async(url, callback):
    """Fetch *url* and call ``callback(title, text, error)`` once."""
    session = Soup.Session(max_conns=2, user_agent=user_agent(),
                           timeout=HTTP_TIMEOUT_SECONDS)
    message = Soup.Message.new('GET', url)
    weak_session = session.weak_ref()

    def done(_sess, result):
        body = None
        error = None
        try:
            data = session.send_and_read_finish(result)
            body = data.get_data().decode('utf-8', 'replace')
        except GLib.Error as exc:
            error = exc
        if error is not None:
            callback('', '', error)
            return
        title, text = extract_article(body or '')
        callback(title, text, None)

    session.send_and_read_async(message, GLib.PRIORITY_DEFAULT, None, done)
    return weak_session


def open_reader(widget, url, title=''):
    """Open reader mode for *url* over *widget*'s window; the dialog
    fills in when the page arrives."""
    if not url or not urllib.parse.urlsplit(url).scheme:
        return None
    dialog = ReaderDialog(url, title, _('Loading…'))
    dialog.present(widget)

    def done(article_title, text, error):
        if error is not None:
            dialog.error(_('Could not load the article'), error)
            dialog.set_article(title, _('Sorry, this page could not be '
                                        'loaded for reader mode.'))
            return
        dialog.set_article(article_title or title, text)

    fetch_async(url, done)
    return dialog
