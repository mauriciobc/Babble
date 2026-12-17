# SPDX-License-Identifier: GPL-3.0-or-later

"""Status text: HTML to safe segments, and the timestamps that go with
them.

Split out of ``timeline.py`` because none of this builds a widget: it is
plain text in, plain data out, and six modules need it (announcements,
conversations, reports, textemoji, the notifications row and the
timeline itself) without dragging in the row and the list view. The
dependencies are GLib, for ``DateTime`` -- so a post older than a year
is formatted in the reader's timezone -- and Gio, to read the desktop's
12/24-hour clock setting; neither needs a display, leaving the whole
module readable and testable headless.
"""

import datetime
import html as html_module
import locale
import re
import urllib.parse
from html.parser import HTMLParser

import gi

gi.require_version('GLib', '2.0')
gi.require_version('Gio', '2.0')

try:
    from .i18n import gettext as _
    from .portals import session_bus as _session_bus_async
except ImportError:  # loaded as a top-level module by the standalone tests
    from i18n import gettext as _
    from portals import session_bus as _session_bus_async

from gi.repository import Gio, GLib


_STYLE_KEYS = ('bold', 'italic', 'strike', 'code', 'code_block')
_STYLE_TAGS = {
    'b': 'bold', 'strong': 'bold',
    'i': 'italic', 'em': 'italic',
    'del': 'strike', 's': 'strike', 'strike': 'strike',
    'code': 'code',
}
_FENCE_OPEN_RE = re.compile(
    r'(?P<prefix>^|>|\n)(?P<fence>```|~~~)(?P<lang>[^\s<]*)(?=[<\s])')
_INLINE_CODE_RE = re.compile(r'`([^`\n]*)`')
_MAX_MARKDOWN_DEPTH = 12


class _FragmentText(HTMLParser):
    """Plain text of a fragment inside a fenced code block."""

    BLOCKS = {'p', 'div', 'blockquote', 'pre', 'li',
              'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._unprintable = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self._unprintable += 1
        elif not self._unprintable and (tag == 'br' or tag in self.BLOCKS):
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self._unprintable = max(0, self._unprintable - 1)

    def handle_data(self, data):
        if not self._unprintable:
            self.parts.append(data)


def _html_to_text(fragment):
    parser = _FragmentText()
    try:
        parser.feed(fragment)
        parser.close()
    except Exception:
        return html_module.unescape(fragment)
    return ''.join(parser.parts)


def _preprocess_code(html_text):
    """Elk's pre-pass: turn fenced blocks and inline code into code
    elements before the HTML parser sees them, so the markdown pass
    leaves their contents alone."""
    out = []
    pos = 0
    search = 0
    while True:
        match = _FENCE_OPEN_RE.search(html_text, search)
        if not match:
            break
        fence = match.group('fence')
        close = html_text.find(fence, match.end())
        if close == -1:
            search = match.end()
            continue
        raw = _html_to_text(html_text[match.end():close])
        code = html_module.escape(raw, quote=False).replace('`', '&#96;')
        out.append(html_text[pos:match.start()])
        out.append(match.group('prefix'))
        out.append('<pre><code>%s</code></pre>' % code)
        pos = close + len(fence)
        search = pos
    if not out:
        return html_text
    out.append(html_text[pos:])
    html_text = ''.join(out)

    def inline_code(match):
        raw = match.group(1)
        if not raw:
            return ''
        code = html_module.escape(_html_to_text(raw), quote=False)
        return '<code>%s</code>' % code

    return _INLINE_CODE_RE.sub(inline_code, html_text)


def _find_markdown_close(text, marker, start):
    """A closing marker on the same line, as JS ``.*?`` would find.

    For ``*`` and ``~`` markers the closer must touch the text it closes
    (no whitespace before it) and stand alone (not inside a longer run of
    the same character), so ``*.py and *.txt`` or ``f(*args, **kwargs)``
    stay literal."""
    line_end = text.find('\n', start)
    stop = line_end if line_end != -1 else len(text)
    if marker[0] == '`':
        return text.find(marker, start, stop)
    char = marker[0]
    pos = text.find(marker, start, stop)
    while pos != -1:
        before = text[pos - 1] if pos > 0 else ''
        after = text[pos + len(marker):pos + len(marker) + 1]
        if before and not before.isspace() and before != char \
                and after != char:
            return pos
        pos = text.find(marker, pos + 1, stop)
    return -1


def _opens_markdown(text, end):
    """An opening marker ending at *end* must touch the text it opens."""
    return end < len(text) and not text[end].isspace()


def _markdown_parts(text, styles, depth=0):
    """Split *text* into ``(text, styles)`` runs, following Elk's inline
    replacements: ``***`` bold-italic, ``**`` bold, ``*`` italic, ``~~``
    strike and backtick code. Unclosed markers stay literal."""
    if depth > _MAX_MARKDOWN_DEPTH \
            or not any(char in text for char in '*~`'):
        return [(text, styles)]
    out = []
    start = 0
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == '`':
            end = _find_markdown_close(text, '`', index + 1)
            if end > index + 1:
                if index > start:
                    out.append((text[start:index], styles))
                out.append((text[index + 1:end], styles | {'code'}))
                index = end + 1
                start = index
                continue
            index += 1
        elif char == '*':
            run = 1
            while index + run < length and text[index + run] == '*':
                run += 1
            width = 0
            if not _opens_markdown(text, index + run):
                index += run
                continue
            for size in (3, 2, 1):
                if run < size:
                    continue
                marker = '*' * size
                begin = index + size
                end = _find_markdown_close(text, marker, begin)
                if end > begin:
                    if index > start:
                        out.append((text[start:index], styles))
                    add = {'bold', 'italic'} if size == 3 \
                        else {'bold'} if size == 2 else {'italic'}
                    out.extend(_markdown_parts(
                        text[begin:end], styles | add, depth + 1))
                    index = end + size
                    start = index
                    width = size
                    break
            if width:
                continue
            index += run
        elif char == '~':
            if not text.startswith('~~', index):
                index += 1
                continue
            begin = index + 2
            end = _find_markdown_close(text, '~~', begin) \
                if _opens_markdown(text, begin) \
                and not text.startswith('~', begin) else -1
            if end > begin:
                if index > start:
                    out.append((text[start:index], styles))
                out.extend(_markdown_parts(
                    text[begin:end], styles | {'strike'}, depth + 1))
                index = end + 2
                start = index
                continue
            index += 2
        else:
            index += 1
    if start < length or not out:
        out.append((text[start:], styles))
    return [(piece, piece_styles) for piece, piece_styles in out if piece]


class _ContentParser(HTMLParser):
    """Turns status HTML into safe text/link segments.

    Paragraph boundaries become a plain ``'\n'`` segment, ``<br>`` (and
    list items) a ``'\n'`` segment flagged ``br`` so renderers can keep a
    line break distinct from a paragraph gap.

    The contents of ``<script>`` and ``<style>`` are dropped rather than
    rendered. Mastodon strips both when it ingests a post, so this only
    ever fires for a server that does not -- and without it their source
    would be read aloud as the author's words.
    """

    BLOCK_TAGS = {'p', 'div', 'blockquote', 'pre', 'h1', 'h2', 'h3', 'h4',
                  'h5', 'h6'}
    LINE_TAGS = {'br', 'li'}
    # Elements whose text is source, not prose.
    UNPRINTABLE_TAGS = {'script', 'style'}

    def __init__(self, drop_quote_inline=False):
        super().__init__(convert_charrefs=True)
        self._drop_quote = drop_quote_inline
        self._quote_depth = 0  # tags open inside a dropped quote-inline
        self._quote_tag = None
        self.segments = []
        self._href = None
        self._hashtag = False
        self._buffer = []
        self._unprintable = 0
        self._style_counts = dict.fromkeys(_STYLE_KEYS, 0)

    def handle_starttag(self, tag, attrs):
        if self._quote_depth:
            if tag == self._quote_tag:
                self._quote_depth += 1
            return
        if self._is_quote_inline(tag, attrs):
            self._flush()
            self._quote_tag = tag
            self._quote_depth = 1
            return
        if tag in self.UNPRINTABLE_TAGS:
            self._unprintable += 1
            return
        if self._unprintable:
            return
        if tag == 'a':
            self._flush()
            attrs = dict(attrs)
            self._href = attrs.get('href')
            # The class is the only signal that survives a server that
            # does not link tags through /tags/, and a status's ``tags``
            # payload is normalized (casefolded, transliterated), so it
            # cannot be matched against the href.
            self._hashtag = 'hashtag' in (attrs.get('class') or '').split()
        elif tag == 'pre':
            self._flush()
            self._style_counts['code_block'] += 1
            if self.segments:
                self.segments.append({'text': '\n', 'href': None})
        elif tag in _STYLE_TAGS:
            self._flush()
            self._style_counts[_STYLE_TAGS[tag]] += 1
        elif tag in self.BLOCK_TAGS:
            self._flush()
            if self.segments:
                self.segments.append({'text': '\n', 'href': None})
        elif tag in self.LINE_TAGS:
            self._flush()
            if tag == 'br' or self.segments:
                self.segments.append({'text': '\n', 'href': None,
                                      'br': True})

    def _is_quote_inline(self, tag, attrs):
        """The "RE: <link>" fallback a server appends to a quote: a span
        (Bridgy Fed) or a paragraph (Mastodon) of class ``quote-inline``."""
        return self._drop_quote and tag in ('span', 'p') \
            and 'quote-inline' in (dict(attrs).get('class') or '').split()

    def handle_startendtag(self, tag, attrs):
        if self._quote_depth or self._is_quote_inline(tag, attrs):
            return  # self-closing: nothing inside it to drop or to open
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if self._quote_depth:
            if tag == self._quote_tag:
                self._quote_depth -= 1
            return
        if tag in self.UNPRINTABLE_TAGS:
            self._unprintable = max(0, self._unprintable - 1)
            return
        if self._unprintable:
            return
        if tag == 'a':
            self._flush()
            self._href = None
            self._hashtag = False
        elif tag == 'pre':
            self._flush()
            self._style_counts['code_block'] = max(
                0, self._style_counts['code_block'] - 1)
        elif tag in _STYLE_TAGS:
            self._flush()
            self._style_counts[_STYLE_TAGS[tag]] = max(
                0, self._style_counts[_STYLE_TAGS[tag]] - 1)
        elif tag in self.BLOCK_TAGS or tag in self.LINE_TAGS:
            self._flush()

    def handle_data(self, data):
        if self._unprintable or self._quote_depth:
            return
        self._buffer.append(data)

    def _flush(self):
        text = ''.join(self._buffer)
        self._buffer = []
        if not text:
            return
        styles = {key for key in _STYLE_KEYS
                  if self._style_counts[key]}
        if 'code' in styles or 'code_block' in styles or self._href:
            # A link's text is an address or a name, not prose: a ``~~``
            # or ``*`` in a URL must not restyle or split the link.
            pieces = [(text, styles)]
        else:
            pieces = _markdown_parts(text, styles)
        for piece, piece_styles in pieces:
            if not piece:
                continue
            segment = {'text': piece, 'href': self._href}
            if self._hashtag:
                segment['hashtag'] = True
            for key in _STYLE_KEYS:
                if key in piece_styles:
                    segment[key] = True
            self.segments.append(segment)


def segments_text(segments, newline='\n', link_text=None):
    """Plain text of :func:`parse_content` segments.

    A space goes between two pieces only where the source had one
    (``sp_before`` / ``sp_after``), so styled words keep their place:
    ``**Note**: x`` reads ``Note: x`` and ``a**b**c`` reads ``abc``. A
    segment without the flags is spaced as before. Paragraph and line
    breaks become *newline*; *link_text*, when given, rewrites the text
    of a linked segment (for instance to shorten a URL)."""
    parts = []
    after_break = True
    space_after = False
    for segment in segments:
        text = segment.get('text') or ''
        if text == '\n':
            if parts:
                parts.append(newline)
            after_break = True
            continue
        if link_text is not None and segment.get('href'):
            text = link_text(text)
        if newline != '\n':
            # A one-line caller also wants a code block's lines joined.
            text = text.replace('\n', newline)
        if not after_break and parts[-1][-1:] \
                and not parts[-1][-1:].isspace() \
                and (segment.get('sp_before', True) or space_after):
            parts.append(' ')
        parts.append(text)
        after_break = False
        space_after = segment.get('sp_after', True)
    return ''.join(parts)


class _QuoteInlineParser(HTMLParser):
    """Finds the link of the "RE: <link>" line a server appends to a quote
    post: the element of class ``quote-inline`` and the first anchor
    inside it."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.url = None
        self._quote = None
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if self._quote is None:
            if 'quote-inline' in (attrs.get('class') or '').split():
                self._quote = tag
                self._depth = 1
            return
        if tag == self._quote:
            self._depth += 1
        elif tag == 'a' and self.url is None:
            self.url = attrs.get('href')

    def handle_endtag(self, tag):
        if self._quote is not None and tag == self._quote:
            self._depth -= 1
            if self._depth == 0:
                self._quote = None


def quote_inline_url(html_text):
    """The URL of the "RE: <link>" line a server appends to a quote post,
    or None.  A post bridged from Bluesky carries the post it quotes
    there, which is the only address of it a server may keep."""
    if not html_text or 'quote-inline' not in html_text:
        # The line is rare, and this keeps the timeline's rows from
        # parsing their content a second time.
        return None
    parser = _QuoteInlineParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        return None
    return parser.url


def parse_content(html_text, drop_quote_inline=False):
    """Convert status HTML to a list of segments.

    Text segments are ``{'text', 'href', 'sp_before', 'sp_after'}`` (the
    flags record whether the source had whitespace around the text, so
    punctuation after a link does not get a stray space). A segment
    rendered from an ``<a class="hashtag">`` also carries ``hashtag:
    True``. Formatting adds ``bold``, ``italic``, ``strike``, ``code``
    (inline) or ``code_block`` (preformatted, newlines kept). A line
    break is a ``'newline'`` segment flagged ``br`` and a paragraph
    break the same segment without the flag.

    *drop_quote_inline* skips ``<span class="quote-inline">``, the "RE:
    <link>" line a server appends to a quote post for clients that cannot
    show the quote; the caller asks for it when it shows the quote itself."""
    if not html_text:
        return []
    html_text = _preprocess_code(html_text)
    parser = _ContentParser(drop_quote_inline)
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        return [{'text': html_module.unescape(html_text), 'href': None}]
    # HTMLParser never flushes a trailing run of plain text that isn't
    # followed by a tag, which silently dropped tag-free payloads (e.g.
    # plain field values).
    parser._flush()
    segments = []
    pending_space = False
    for segment in parser.segments:
        if segment['text'] == '\n':
            pending_space = False
            if not segments:
                continue
            last = segments[-1]
            if not segment.get('br') and last['text'] == '\n' \
                    and not last.get('br'):
                continue
            segments.append(segment)
            continue
        if segment.get('code_block'):
            text = segment['text'].strip('\n')
            if not text:
                continue
            segments.append({'text': text, 'href': None,
                             'sp_before': False, 'sp_after': False,
                             'code_block': True})
            pending_space = False
            continue
        raw = segment['text'].replace('\n', ' ')
        text = raw.strip()
        if not text:
            if raw:
                pending_space = True
            continue
        sp_before = raw[0].isspace() or pending_space
        sp_after = raw[-1].isspace()
        pending_space = False
        same_style = all(
            bool(segments[-1].get(key)) == bool(segment.get(key))
            for key in _STYLE_KEYS) if segments else False
        if segments and segments[-1]['href'] == segment['href'] \
                and segments[-1]['href'] is not None \
                and segments[-1]['text'] != '\n' and same_style:
            segments[-1]['text'] += ' ' + text
            segments[-1]['sp_after'] = sp_after
            if segment.get('hashtag'):
                segments[-1]['hashtag'] = True
        else:
            entry = {'text': text, 'href': segment['href'],
                     'sp_before': sp_before, 'sp_after': sp_after}
            if segment.get('hashtag'):
                entry['hashtag'] = True
            for key in _STYLE_KEYS:
                if segment.get(key):
                    entry[key] = True
            segments.append(entry)
    while segments and segments[-1]['text'] == '\n':
        segments.pop()
    return segments


_INTERFACE_SCHEMA = 'org.gnome.desktop.interface'
_CLOCK_KEY = 'clock-format'
_PORTAL_NAME = 'org.freedesktop.portal.Desktop'
_PORTAL_PATH = '/org/freedesktop/portal/desktop'
_PORTAL_SETTINGS = 'org.freedesktop.portal.Settings'

_clock_format = None
# Set once the portal has announced the setting itself, so a slower
# answer to the initial read cannot overwrite the newer value.
_clock_live = False
# What keeps the clock setting live: the bus subscription to the
# portal's SettingChanged, and the GSettings object when it is the source.
_clock_subscription = None
_clock_settings = None


def _clock_value(value):
    return value if value in ('12h', '24h') else None


def _schema_source():
    return Gio.SettingsSchemaSource.get_default()


def _portal_read(bus, method):
    def done(_bus, result):
        global _clock_format
        try:
            reply = bus.call_finish(result)
        except GLib.Error as error:
            # ReadOne is Settings version 2; a version 1 portal only has
            # Read.
            if (method == 'ReadOne' and Gio.DBusError.get_remote_error(error)
                    == 'org.freedesktop.DBus.Error.UnknownMethod'):
                _portal_read(bus, 'Read')
            return
        # unpack() opens nested variants too, so the doubly wrapped value
        # the old Read returns comes out as the plain string ReadOne gives.
        value = _clock_value(reply.unpack()[0])
        if value and not _clock_live:
            _clock_format = value

    bus.call(
        _PORTAL_NAME, _PORTAL_PATH, _PORTAL_SETTINGS, method,
        GLib.Variant('(ss)', (_INTERFACE_SCHEMA, _CLOCK_KEY)),
        GLib.VariantType('(v)'), Gio.DBusCallFlags.NONE, -1, None, done)


def _on_portal_setting_changed(_bus, _sender, _path, _interface, _signal,
                               parameters):
    global _clock_format, _clock_live
    namespace, key, value = parameters.unpack()
    if namespace == _INTERFACE_SCHEMA and key == _CLOCK_KEY:
        _clock_live = True
        _clock_format = _clock_value(value) or '24h'


def _on_gsettings_changed(settings, key):
    global _clock_format
    _clock_format = _clock_value(settings.get_string(key)) or '24h'


def _read_gsettings():
    """The clock format from GSettings, None when the schema (or its
    key) is not installed -- Gio aborts on an unknown schema."""
    global _clock_settings
    source = _schema_source()
    schema = source.lookup(_INTERFACE_SCHEMA, True) if source else None
    if schema is None or not schema.has_key(_CLOCK_KEY):
        return None
    settings = Gio.Settings.new_full(schema, None, None)
    settings.connect('changed::' + _CLOCK_KEY, _on_gsettings_changed)
    _clock_settings = settings
    return _clock_value(settings.get_string(_CLOCK_KEY))


def _watch_portal(bus):
    global _clock_subscription
    if bus is None:
        return
    # Subscribed before the read, so a change in between is not lost.
    _clock_subscription = (bus, bus.signal_subscribe(
        _PORTAL_NAME, _PORTAL_SETTINGS, 'SettingChanged', _PORTAL_PATH,
        _INTERFACE_SCHEMA, Gio.DBusSignalFlags.NONE,
        _on_portal_setting_changed))
    _portal_read(bus, 'ReadOne')


def clock_format():
    """'12h' or '24h', the desktop's clock format.

    The first call answers at once from GSettings when the GNOME schema
    is installed, else '24h', and asks the Settings portal (which answers
    in and out of a sandbox) in the background; its answer and later
    changes update the cache, so the next time formatted follows the
    setting. Nothing here waits on the bus."""
    global _clock_format
    if _clock_format is None:
        _clock_format = _read_gsettings() or '24h'
        _session_bus_async(_watch_portal)
    return _clock_format


def format_time(moment, with_date=True):
    """*moment* -- a GLib.DateTime or an aware datetime -- in local time
    and the desktop's clock format: '9 Oct 2026, 14:30' or
    '9 Oct 2026, 2:30 PM', only the time without *with_date*. '' for
    None."""
    if moment is None:
        return ''
    if not isinstance(moment, GLib.DateTime):
        moment = GLib.DateTime.new_from_unix_utc(int(moment.timestamp()))
    local = moment.to_local()
    if clock_format() == '12h':
        if with_date:
            # Translators: date and 12-hour time, a GDateTime format
            # string, e.g. "9 Oct 2026, 2:47 PM"; see the
            # g_date_time_format() docs
            fmt = _('%-d %b %Y, %-I:%M %p')
        else:
            # Translators: 12-hour time, a GDateTime format string, e.g.
            # "2:47 PM"; see the g_date_time_format() docs
            fmt = _('%-I:%M %p')
    elif with_date:
        # Translators: a GDateTime format string, e.g. "9 Oct 2026, 10:47";
        # see the g_date_time_format() docs
        fmt = _('%-d %b %Y, %H:%M')
    else:
        # Translators: 24-hour time, a GDateTime format string, e.g.
        # "14:47"; see the g_date_time_format() docs
        fmt = _('%H:%M')
    formatted = local.format(fmt)
    if formatted is None:  # a broken translation
        formatted = local.format('%c' if with_date else '%X')
    return formatted or ''


def parse_time(value):
    """An aware ``datetime`` from an ISO-8601 string, or None.

    Mastodon sends UTC with a ``Z``; ``fromisoformat`` did not learn to
    read that until Python 3.11, so the suffix is normalised first. A
    result with no offset is taken as UTC, which is what every timestamp
    in the API is.

    The one reader of ISO-8601 in the app: timeline.py, statusviews.py,
    filters.py and the Catch-Up port each had their own, and two of them
    disagreed about whether a naive value was an error. The two exceptions
    are deliberate and say so where they are found: ``catchup.rank_text``
    keeps its own reader because its golden scores pin it to the original
    JavaScript, and ``catchup.digest.parse_time`` keeps the name as an
    alias because its own test calls it that way.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment


def relative_time(iso_timestamp):
    then = parse_time(iso_timestamp)
    if then is None:
        return ''
    delta = datetime.datetime.now(datetime.timezone.utc) - then
    seconds = int(delta.total_seconds())
    if seconds < 0:
        seconds = 0
    if seconds < 60:
        # Translators: compact age of a post in seconds, e.g. "42s"
        return _('%ds').replace('%d', str(seconds))
    minutes = seconds // 60
    if minutes < 60:
        # Translators: compact age of a post in minutes, e.g. "5m"
        return _('%dm').replace('%d', str(minutes))
    hours = minutes // 60
    if hours < 24:
        # Translators: compact age of a post in hours, e.g. "3h"
        return _('%dh').replace('%d', str(hours))
    days = hours // 24
    if days < 365:
        # Translators: compact age of a post in days, e.g. "12d"
        return _('%dd').replace('%d', str(days))
    moment = GLib.DateTime.new_from_unix_utc(int(then.timestamp()))
    # Translators: date of a post older than a year, a GDateTime format
    # string, e.g. "Oct 2025"; see the g_date_time_format() docs
    return moment.to_local().format(_('%b %Y'))


def compact_count(n):
    """An interaction count for a counter: '42', '999', '3.4K', '2.1M'.

    Below 1,000 the number with the locale's digit grouping. From 1,000
    up, one decimal with the locale's decimal separator, the decimal
    dropped when it is 0, and a suffix. A value that rounds up to 1,000
    of one unit moves to the next (999,950 is '1M', not '1000K'). None
    and negatives count as 0."""
    n = max(n or 0, 0)
    if n < 1000:
        return locale.format_string('%d', n, grouping=True)
    for size in (1000, 1000000, 1000000000):
        value = round(n / size, 1)
        if value < 1000 or size == 1000000000:
            break
    if value == int(value):
        number = locale.format_string('%d', int(value), grouping=True)
    else:
        number = locale.format_string('%.1f', value, grouping=True)
    if size == 1000:
        # Translators: compact count in thousands, e.g. "3.4K"; %s is the
        # number. Write it as "3.4 Tsd." in German, "3,4 mil" in Spanish
        # and "3,4 mil" in Brazilian Portuguese. Keep the %s.
        text = _('%sK')
    elif size == 1000000:
        # Translators: compact count in millions, e.g. "2.1M"; %s is the
        # number. German uses "Mio.", French "M" is fine, Portuguese
        # uses "mi". Keep the %s.
        text = _('%sM')
    else:
        # Translators: compact count in billions, e.g. "1.2B"; %s is the
        # number. German uses "Mrd.", French "Md", Portuguese "bi".
        # Keep the %s.
        text = _('%sB')
    # %-formatting, not str.replace: a translator who changes the
    # specifier then fails loudly here instead of rendering "3.4ds".
    return text % number


_C0_AND_SPACE = "".join(map(chr, range(0x21)))
_DROP_TAB_NEWLINE = {ord(c): None for c in '\t\n\r'}


def split_url(uri):
    """*uri* split the way a browser reads it, or None when malformed.

    Browsers treat a backslash as a slash in an http(s) URL, so
    ``https://evil.test\\@bank.test`` opens evil.test; ``urlsplit``
    alone would read ``evil.test\\`` as credentials and bank.test as the
    host. A malformed authority (an unmatched ``[``) makes ``urlsplit``
    raise; servers can send one, so it is None here instead."""
    # The WHATWG URL parser drops leading and trailing C0 controls and
    # spaces and every tab and newline before it looks at the scheme, so
    # the scheme test below has to see the same string a browser does.
    uri = (uri or '').strip(_C0_AND_SPACE).translate(_DROP_TAB_NEWLINE)
    if uri[:8].lower().startswith(('http:', 'https:')):
        uri = uri.replace('\\', '/')
    try:
        return urllib.parse.urlsplit(uri)
    except ValueError:
        return None


def url_host(parts):
    """The host (and port) a split URL opens, without any credentials."""
    return parts.netloc.rpartition('@')[2]


def is_web_link(uri):
    """Whether *uri* is an http(s) address.

    Used for in-app routing, cards and HTTP fetches. What
    :func:`textemoji.launch_uri` may hand to the system launcher is
    :func:`is_launchable_uri` (web plus ``mailto``)."""
    parts = split_url(uri)
    return parts is not None and parts.scheme in ('http', 'https') \
        and bool(url_host(parts))


def is_launchable_uri(uri):
    """URI that launch_uri may hand to Gtk.UriLauncher / the OpenURI portal.

    http(s) stay the web case. mailto is a desktop scheme the portal and
    the user's mail client own (Flatpak GTK portal guidance; Qt docs name
    mailto explicitly). file/javascript/data/smb stay out: untrusted HTML
    must not steer the host outside the sandbox, and OpenURI itself
    refuses file://.
    """
    if is_web_link(uri):
        return True
    parts = split_url(uri)
    return parts is not None and parts.scheme == 'mailto' and bool(parts.path)


def shorten_url_text(text):
    """Compact raw URLs for display, keeping the href target intact.

    Any ``user:password@`` is dropped, so the label always starts with
    the host the link goes to: ``https://bank.test.verify.example@evil.test``
    would otherwise read as the bank, and the truncation could cut the
    real host off entirely."""
    if text.lower().startswith(('http://', 'https://')):
        parsed = split_url(text)
        if parsed is None:
            return text
        label = url_host(parsed) + parsed.path.rstrip('/')
        if len(label) > 42:
            label = label[:39] + '…'
        return label
    return text


def is_hashtag(segment):
    return (segment['href'] is not None
            and '/tags/' in segment['href']
            or segment['text'].startswith('#'))


# The window a tag's usage is counted over, in days. The hashtag page and
# the composer's suggestions say it in words ("last 2 days"), so a change
# here has to change those strings too.
STATS_DAYS = 2


def history_totals(history, days=STATS_DAYS):
    """(posts, people) over the newest *days* entries of tag.history."""
    posts = people = 0
    for entry in (history or [])[:days]:
        posts += int(entry.get('uses') or 0)
        people += int(entry.get('accounts') or 0)
    return posts, people
