# SPDX-License-Identifier: GPL-3.0-or-later

"""Sizes of the images inside a post: ratios, focus, the box each tile
gets at a given width, which copy of an image to fetch and what part of
it to draw.

No GTK here. Everything read from an attachment comes from a remote
server, so every value is checked and anything unusable falls back to a
default: nothing raises, and no box is empty or unbounded.
"""

import math
from typing import NamedTuple

GAP = 5
MAX_HEIGHT = 510
DEFAULT_RATIO = 16 / 9
# Under this height a pair is too small to read and becomes a carousel.
MIN_PAIR_HEIGHT = 150
SINGLE_RATIOS = (3 / 4, 2.0)
PAIR_RATIOS = (9 / 16, 2.0)
SLIDE_RATIOS = (2 / 3, 20 / 17)
# How far a letterboxed image keeps its own shape: beyond this no room is
# left for the buttons on it.
WHOLE_RATIOS = (1 / 5, 5.0)
# Share of the column a slide takes at most: the next one stays in view.
SLIDE_SHARE = 0.8

SINGLE = 'single'
PAIR = 'pair'
CAROUSEL = 'carousel'


class Layout(NamedTuple):
    """The plan for the visual attachments of one post: *boxes* holds the
    ``(width, height)`` of each, *width* what the row or a slide strip
    covers of the column."""

    kind: str
    width: int
    height: int
    boxes: tuple


def _number(value):
    """*value* as a finite float, or None. A boolean is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def _dict(value):
    return value if isinstance(value, dict) else {}


def _meta(attachment):
    return _dict(_dict(attachment).get('meta'))


def _size(frame):
    """``(width, height)`` of a meta frame, or None."""
    width = _number(_dict(frame).get('width'))
    height = _number(_dict(frame).get('height'))
    if width is None or height is None or width <= 0 or height <= 0:
        return None
    return width, height


def _frame_ratio(frame):
    size = _size(frame)
    if size is not None:
        ratio = size[0] / size[1]
        if math.isfinite(ratio) and ratio > 0:
            return ratio
    ratio = _number(_dict(frame).get('aspect'))
    return ratio if ratio is not None and ratio > 0 else None


def ratio_of(attachment):
    """Width over height: the original's, else the small copy's, else
    16:9."""
    meta = _meta(attachment)
    return _frame_ratio(meta.get('original')) \
        or _frame_ratio(meta.get('small')) or DEFAULT_RATIO


def focus_of(attachment):
    """The focal point ``(x, y)``, each in -1..1 with y pointing up."""
    focus = _dict(_meta(attachment).get('focus'))
    x, y = _number(focus.get('x')), _number(focus.get('y'))
    if x is None or y is None:
        return 0.0, 0.0
    return _clamp(x, (-1.0, 1.0)), _clamp(y, (-1.0, 1.0))


def _clamp(value, bounds):
    return min(max(value, bounds[0]), bounds[1])


def _px(value):
    return max(1, round(value))


def _slide(ratio, width):
    """``(width, height)`` of a carousel slide for a column of *width*."""
    ratio = _clamp(ratio, SLIDE_RATIOS)
    height = _px(min(SLIDE_SHARE * width, MAX_HEIGHT * ratio) / ratio)
    return _px(height * ratio), height


def whole_box(ratio, box):
    """``(x, y, width, height)`` of an uncropped image inside *box*."""
    ratio = _clamp(ratio, WHOLE_RATIOS)
    width = _px(min(box[0], box[1] * ratio))
    height = min(box[1], _px(width / ratio))
    return (box[0] - width) // 2, (box[1] - height) // 2, width, height


def plan(ratios, width, whole=False):
    """The :class:`Layout` of images with *ratios* in a column *width*
    pixels wide. With *whole* nothing is cropped: one image gets a box of
    its own shape; see :func:`whole_box` for the others."""
    width = max(1, int(width))
    count = len(ratios)
    if count == 1:
        ratio = _clamp(ratios[0], WHOLE_RATIOS if whole else SINGLE_RATIOS)
        used = _px(min(width, MAX_HEIGHT * ratio))
        height = _px(used / ratio)
        return Layout(SINGLE, used, height, ((used, height),))
    if count == 2:
        first, second = (_clamp(r, PAIR_RATIOS) for r in ratios)
        exact = max(width - GAP, 2) / (first + second)
        if exact >= MIN_PAIR_HEIGHT or _slide(ratios[0], width)[1] <= exact:
            height = _px(min(exact, MAX_HEIGHT))
            total = width if exact <= MAX_HEIGHT \
                else _px(MAX_HEIGHT * (first + second)) + GAP
            left = _px(exact * first if exact <= MAX_HEIGHT
                       else MAX_HEIGHT * first)
            right = max(1, total - GAP - left)
            return Layout(PAIR, left + GAP + right, height,
                          ((left, height), (right, height)))
    if not count:
        return Layout(SINGLE, 0, 0, ())
    box = _slide(ratios[0], width)
    return Layout(CAROUSEL, width, box[1], (box,) * count)


def decode_boxes(ratios, width, whole=False):
    """The largest box each image fills in a column up to *width* wide:
    what to decode for. A pair also has to cover the slide it becomes
    just before it is too narrow to stay side by side."""
    boxes = plan(ratios, width, whole).boxes
    if len(ratios) != 2:
        return boxes
    first, second = (_clamp(r, PAIR_RATIOS) for r in ratios)
    narrowest = _px(MIN_PAIR_HEIGHT * (first + second)) + GAP
    if narrowest >= width:
        return boxes
    slide = _slide(ratios[0], narrowest)
    return tuple((max(box[0], slide[0]), max(box[1], slide[1]))
                 for box in boxes)


def tile_url(attachment, box, scale, fallback, cover=True):
    """What to fetch for an image tile of *box* logical pixels on a
    display of *scale*: the server's small copy when it is large enough,
    else *fallback*. With *cover* the image must fill the box in both
    directions, else only fit it."""
    data = _dict(attachment)
    preview = data.get('preview_url')
    size = _size(_meta(attachment).get('small'))
    if data.get('type') != 'image' or not preview or size is None:
        return fallback
    across = size[0] >= box[0] * scale
    down = size[1] >= box[1] * scale
    enough = (across and down) if cover else (across or down)
    return preview if enough else fallback


def crop(content, box, focus):
    """Where to draw an image of *content* size so that it covers *box*
    with the focal point as near the middle as the edges allow: ``(x, y,
    width, height)`` in the box's coordinates."""
    content_width, content_height = content
    width, height = box
    if content_width <= 0 or content_height <= 0:
        return 0.0, 0.0, float(width), float(height)
    scale = max(width / content_width, height / content_height)
    drawn = content_width * scale, content_height * scale
    point = (focus[0] + 1) / 2, (1 - focus[1]) / 2
    x = _clamp(width / 2 - point[0] * drawn[0], (min(width - drawn[0], 0), 0))
    y = _clamp(height / 2 - point[1] * drawn[1],
               (min(height - drawn[1], 0), 0))
    return x, y, drawn[0], drawn[1]


def slide_offsets(count, slide_width, view, start_pad, end_pad):
    """Scroll offsets, measured from the start edge, that centre each of
    *count* slides in a view of *view* pixels, clamped at both ends."""
    total = start_pad + count * slide_width + (count - 1) * GAP + end_pad
    maximum = max(0, total - view)
    return [_clamp(start_pad + index * (slide_width + GAP)
                   - (view - slide_width) / 2, (0, maximum))
            for index in range(count)]
