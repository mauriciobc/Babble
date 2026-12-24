#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The BlurHash decoder (blurhash.py). No display."""

import math
import os
# Never the user's real dconf (see the settings isolation rule).
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))

from src import blurhash

failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s %s' % (name, detail))


def encode83(value, length):
    return ''.join(blurhash.ALPHABET[value // 83 ** (length - 1 - i) % 83]
                   for i in range(length))


SIZE = blurhash.SIZE
# One component: the whole picture is the average colour.
flat = encode83(0, 1) + encode83(0, 1) + encode83(0x336699, 4)
pixels = blurhash.decode(flat)
check('a one-component hash is a flat colour',
      pixels == bytes((0x33, 0x66, 0x99)) * (SIZE * SIZE),
      pixels and pixels[:6])

# Two horizontal components: the decode matches the formula at each corner.
quant, value = 20, 18 * 361 + 9 * 19 + 9
two = encode83(1, 1) + encode83(quant, 1) + encode83(0x808080, 4) \
    + encode83(value, 2)
pixels = blurhash.decode(two)


def expected(x):
    base = ((128 / 255 + 0.055) / 1.055) ** 2.4
    red = base + (quant + 1) / 166 * math.cos(math.pi * x / SIZE)
    red = min(max(red, 0), 1)
    return int((1.055 * red ** (1 / 2.4) - 0.055) * 255 + 0.5)


check('a second component shades the picture as the formula says',
      pixels is not None and len(pixels) == SIZE * SIZE * 3
      and pixels[0] == expected(0)
      and pixels[(SIZE - 1) * 3] == expected(SIZE - 1)
      and pixels[0] > pixels[(SIZE - 1) * 3], pixels and pixels[:3])
check('the other channels stay at the average',
      pixels[1] == pixels[2] == 128)

real = 'LEHV6nWB2yk8pyo0adR*.7kCMdnj'
check('a published hash decodes',
      len(blurhash.decode(real) or b'') == SIZE * SIZE * 3)
check('decodes are cached', blurhash.decode(real) is blurhash.decode(real))

BAD = [None, 5, b'LEHV6nWB2yk8', '', 'abc', real[:-1], real + '00',
       'é' * 28, ' ' * 28, '~' * 28, 'L' * 100000,
       encode83(83 - 1, 1) + '0' * 200,
       encode83(0, 1) + '0' + '~~~~',
       encode83(1, 1) + '0' + '0000' + '~~']
problems = []
for text in BAD:
    try:
        if blurhash.decode(text) is not None:
            problems.append(repr(text)[:40])
    except Exception as error:
        problems.append(repr(error))
check('anything else decodes to None', not problems, problems)
check('the cache is bounded',
      blurhash._decode.cache_info().maxsize == 128)

if failures:
    print('%d failure(s)' % len(failures))
    sys.exit(1)
print('all blurhash checks passed')
