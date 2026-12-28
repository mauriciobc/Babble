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


def _code_spans(text):
    """Paired backtick spans on one line: ``(open, close)`` indexes."""
    spans = []
    index = 0
    length = len(text)
    while index < length:
        if text[index] == '`':
            end = text.find('`', index + 1)
            line_end = text.find('\n', index + 1)
            if end != -1 and (line_end == -1 or end < line_end) \
                    and end > index + 1:
                spans.append((index, end))
                index = end + 1
                continue
        index += 1
    return spans


def _protected(pos, spans):
    return any(start <= pos <= end for start, end in spans)


def _delimiter_runs(text, spans):
    """Runs of emphasis markers, with whether they can open or close."""
    runs = []
    index = 0
    line = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == '\n':
            line += 1
            index += 1
            continue
        if char not in '*~' or _protected(index, spans):
            index += 1
            continue
        end = index + 1
        while end < length and text[end] == char:
            end += 1
        count = end - index
        if char == '*' or count == 2:
            before = text[index - 1] if index > 0 else ''
            after = text[end] if end < length else ''
            runs.append({
                'char': char, 'start': index, 'end': end,
                'count': count, 'line': line,
                'can_open': bool(after) and not after.isspace(),
                'can_close': bool(before) and not before.isspace(),
            })
        index = end
    return runs


def _run_style(char, need):
    if char == '~':
        return {'strike'}
    if need == 1:
        return {'italic'}
    if need == 2:
        return {'bold'}
    return {'bold', 'italic'}


def _emphasis_parts(text, spans):
    runs = _delimiter_runs(text, spans)
    stack = []
    markup = []
    styled = []
    for run in runs:
        remaining = run['count']
        used = 0
        matched = False
        if run['can_close']:
            while stack and stack[-1]['char'] == run['char'] \
                    and stack[-1]['line'] == run['line'] \
                    and stack[-1]['need'] <= remaining:
                opener = stack.pop()
                need = opener['need']
                styled.append(
                    (opener['end'], run['start'] + used,
                     _run_style(opener['char'], need)))
                markup.append((opener['start'], opener['end']))
                used += need
                remaining -= need
                matched = True
        if used:
            markup.append((run['start'], run['start'] + used))
        if matched:
            continue
        if not run['can_open']:
            continue
        need = run['count']
        if run['char'] == '~':
            if need != 2:
                continue
        elif need > 3:
            continue
        stack.append(dict(run, need=need))
    return markup, styled


def _markdown_parts(text, styles):
    """Split *text* into ``(text, styles)`` runs.

    Follows Elk's inline replacements: ``***`` bold-italic, ``**`` bold,
    ``*`` italic, ``~~`` strike and backtick code. A marker must touch
    the text it wraps, so globs, ``**kwargs`` and arithmetic stay
    literal. A closing run may carry extra stars (``**bold***``,
    ``*italic**``); they stay literal after the styled text.
    """
    if not any(char in text for char in '*~`'):
        return [(text, set(styles))]
    spans = _code_spans(text)
    markup, styled = _emphasis_parts(text, spans)
    for start, end in spans:
        markup.append((start, start + 1))
        markup.append((end, end + 1))
        styled.append((start + 1, end, {'code'}))
    if not styled:
        return [(text, set(styles))]
    points = {0, len(text)}
    for start, end in markup:
        points.add(start)
        points.add(end)
    for start, end, _run_styles in styled:
        points.add(start)
        points.add(end)
    points = sorted(point for point in points if 0 <= point <= len(text))
    parts = []
    for start, end in zip(points, points[1:], strict=False):
        if start == end or any(lo <= start < hi for lo, hi in markup):
            continue
        active = set(styles)
        for lo, hi, run_styles in styled:
            if lo <= start and end <= hi:
                active |= run_styles
        if parts and parts[-1][1] == active:
            parts[-1] = (parts[-1][0] + text[start:end], active)
        else:
            parts.append((text[start:end], active))
    return parts
