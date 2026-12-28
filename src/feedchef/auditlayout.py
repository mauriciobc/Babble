# SPDX-License-Identifier: GPL-3.0-or-later
"""The layout primitives of an audit report, split from its wording.

``auditreport`` builds sections and rows of plain text; this module owns the
shape (``Row``/``Section``), the locale-aware number formatting and the
renderer the command line and dialogs share. The split keeps the wording
module under the file-size rule without changing a caller's output.
"""

from __future__ import annotations

import locale
from typing import Any, Callable, NamedTuple

from .words import Words


class Row(NamedTuple):
    title: str
    subtitle: str = ''
    value: str = ''


class Section(NamedTuple):
    title: str
    rows: list


def number(value: Any, digits: int = 1) -> str:
    """*value* with the reader's decimal separator."""
    try:
        return locale.format_string('%.*f', (digits, float(value)),
                                    grouping=True)
    except (TypeError, ValueError):
        return ''


def whole(value: Any) -> str:
    try:
        return locale.format_string('%d', int(value), grouping=True)
    except (TypeError, ValueError):
        return ''


def _factor(value: Any, words: Words) -> str:
    """A multiplier that never rounds a small factor down to zero."""
    _ = words.gettext
    try:
        number_ = float(value)
    except (TypeError, ValueError):
        return ''
    if number_ == 0:
        shown = '0'
    elif abs(number_) < 0.001:
        # Translators: a multiplier too small to write out, for example
        # "× less than 0.001".
        return _('× less than 0.001')
    elif abs(number_) < 0.1:
        shown = locale.format_string('%.2g', number_)
    else:
        shown = locale.format_string('%.3g', number_)
    # Translators: a multiplier, for example "× 1.3"; %s is the number.
    return _('× %s') % shown


def render(sections: list[Section], out: Callable[[str], None],
           indent: str = '  ') -> None:
    """Lay *sections* out as lines (the command line's version of the
    dialogs): a heading, then a row each as ``title  subtitle  value``."""
    for section in sections:
        out('%s:' % section.title)
        for row in section.rows:
            parts = [row.title]
            if row.subtitle:
                parts.append('(%s)' % row.subtitle)
            if row.value:
                parts.append(row.value)
            out(indent + '  '.join(parts))
