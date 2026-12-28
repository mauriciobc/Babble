# SPDX-License-Identifier: GPL-3.0-or-later

"""Decode a BlurHash (https://blurha.sh) into a few RGB pixels.

No GTK here. The string comes from a remote server: anything that is not
a well-formed hash decodes to None.
"""

import functools
import math

ALPHABET = ('0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
            '#$%*+,-.:;=?@[]^_{|}~')
_VALUES = {char: index for index, char in enumerate(ALPHABET)}

# Small: the picture is stretched over the tile, the hash holds no detail
# that a larger decode would show, and it decodes on the main thread.
SIZE = 16
_MAX_LENGTH = 4 + 2 * 9 * 9


def _decode83(text):
    value = 0
    for char in text:
        value = value * 83 + _VALUES[char]
    return value


def _linear(value):
    value /= 255
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


def _srgb(value):
    value = min(max(value, 0.0), 1.0)
    if value <= 0.0031308:
        return int(value * 12.92 * 255 + 0.5)
    return int((1.055 * value ** (1 / 2.4) - 0.055) * 255 + 0.5)


def _components(text):
    """``(columns, rows, colours)`` of *text*, or None."""
    if not 6 <= len(text) <= _MAX_LENGTH \
            or any(char not in _VALUES for char in text):
        return None
    flag = _decode83(text[0])
    rows, columns = flag // 9 + 1, flag % 9 + 1
    if rows > 9 or len(text) != 4 + 2 * columns * rows:
        return None
    scale = (_decode83(text[1]) + 1) / 166
    average = _decode83(text[2:6])
    if average > 0xFFFFFF:
        return None
    colours = [tuple(_linear(average >> shift & 255) for shift in (16, 8, 0))]
    for start in range(6, len(text), 2):
        value = _decode83(text[start:start + 2])
        if value >= 19 ** 3:
            return None
        parts = (value // 361, value // 19 % 19, value % 19)
        colours.append(tuple(
            math.copysign(((part - 9) / 9) ** 2, part - 9) * scale
            for part in parts))
    return columns, rows, colours


def _basis(count, size):
    return [[math.cos(math.pi * x * i / size) for i in range(count)]
            for x in range(size)]


@functools.lru_cache(maxsize=128)
def _decode(text):
    parsed = _components(text)
    if parsed is None:
        return None
    columns, rows, colours = parsed
    across = _basis(columns, SIZE)
    down = _basis(rows, SIZE)
    pixels = bytearray()
    for y in range(SIZE):
        # Sum the vertical terms once per line, then only the horizontal
        # ones per pixel.
        line = [[sum(down[y][j] * colours[j * columns + i][channel]
                     for j in range(rows)) for channel in range(3)]
                for i in range(columns)]
        for x in range(SIZE):
            for channel in range(3):
                pixels.append(_srgb(sum(
                    across[x][i] * line[i][channel]
                    for i in range(columns))))
    return bytes(pixels)


def decode(text):
    """``SIZE * SIZE`` RGB pixels for *text*, or None when it is not a
    valid hash."""
    if not isinstance(text, str) or len(text) > _MAX_LENGTH:
        return None
    return _decode(text)
