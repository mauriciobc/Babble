# SPDX-License-Identifier: GPL-3.0-or-later

"""Inline Markdown in status text: the pre-pass that turns fenced blocks
and backtick code into ``<code>`` elements, and the split of a text run
into styled pieces (``**bold**``, ``*italic*``, ``~~strike~~``, code).

Split out of :mod:`statustext`, which calls both from
:func:`statustext.parse_content`. It follows Elk's inline replacements,
with one difference: a ``*`` or ``~~`` marker has to touch the text it
wraps, so globs, ``**kwargs`` and arithmetic stay literal. Plain Python
and the standard library only; no display needed.
"""

import html as html_module
import re
from html.parser import HTMLParser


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
