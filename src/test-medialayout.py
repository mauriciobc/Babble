#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The sizes of the images inside a post (medialayout.py). No display."""

import math
import os
# Never the user's real dconf (see the settings isolation rule).
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))

from src import medialayout as ml

failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s %s' % (name, detail))


def media(width=None, height=None, **meta):
    if width is not None:
        meta['original'] = {'width': width, 'height': height}
    return {'type': 'image', 'meta': meta}


# Ratios and focus
check('the original size gives the ratio',
      ml.ratio_of(media(300, 600)) == 0.5)
check('aspect stands in for the size',
      ml.ratio_of(media(original={'aspect': 1.5})) == 1.5)
check('the small copy stands in for the original',
      ml.ratio_of(media(small={'width': 400, 'height': 100})) == 4.0)
check('an unknown size is 16:9', ml.ratio_of({}) == 16 / 9)
check('focus is read and clamped',
      ml.focus_of(media(focus={'x': -0.5, 'y': 3})) == (-0.5, 1.0))
check('no focus is the middle', ml.focus_of({}) == (0.0, 0.0))

# One image
one = ml.plan([1.5], 660)
check('a landscape fills the column', one.boxes == ((660, 440),), one)
one = ml.plan([9 / 16], 660)
check('a portrait is whole and 510 high', one.boxes == ((287, 510),), one)
one = ml.plan([4.0], 600)
check('a panorama is whole', one.boxes == ((600, 150),), one)
one = ml.plan([8.0], 600)
check('an extreme one is clamped to 5:1', one.boxes == ((600, 120),), one)
one = ml.plan([0.05], 600)
check('... and to 1:5', one.boxes == ((102, 510),), one)
one = ml.plan([1.0], 320)
check('a square at 320', one.boxes == ((320, 320),), one)

# Two
for width in (320, 600, 660):
    pair = ml.plan([9 / 16, 9 / 16], width)
    (a, h), (b, h2) = pair.boxes
    check('two portraits sit side by side at %d' % width,
          pair.kind == ml.PAIR and h == h2 and a + b + ml.GAP == pair.width
          and pair.width <= width and h <= 510, pair)
    check('... at the height that fits their ratios at %d' % width,
          abs(h - min(510, (width - ml.GAP) / (18 / 16))) <= 1, pair)
pair = ml.plan([4 / 3, 1.0], 600)
check('a pair keeps each ratio',
      abs(pair.boxes[0][0] / pair.height - 4 / 3) < 0.02
      and abs(pair.boxes[1][0] / pair.height - 1.0) < 0.02
      and pair.width == 600, pair)
check('two landscapes in a narrow column use the carousel',
      ml.plan([16 / 9, 16 / 9], 320).kind == ml.CAROUSEL)
for ratio, name in ((16 / 9, '16:9'), (3 / 2, '3:2')):
    pair = ml.plan([ratio, ratio], 602)
    check('two %s pictures sit side by side at full column width' % name,
          pair.kind == ml.PAIR and pair.width == 602 and pair.height >= 150,
          pair)
boxes = ml.decode_boxes([16 / 9, 16 / 9], 602)
narrowest = next(w for w in range(200, 602)
                 if ml.plan([16 / 9, 16 / 9], w).kind == ml.PAIR)
slide = ml.plan([16 / 9, 16 / 9], narrowest - 1).boxes[0]
check('a pair is decoded large enough for the slide it becomes',
      slide[0] <= boxes[0][0] + 2 and slide[1] <= boxes[0][1] + 2,
      (boxes, slide))
check('one image, or three, are decoded as planned',
      ml.decode_boxes([1.5], 602) == ml.plan([1.5], 602).boxes
      and ml.decode_boxes([1.5] * 3, 602) == ml.plan([1.5] * 3, 602).boxes)

# Three or more
for width in (320, 600, 660):
    for count in (3, 4, 7):
        row = ml.plan([1.5] + [0.5] * (count - 1), width)
        box = row.boxes[0]
        check('%d images at %d: equal slides, none dropped' % (count, width),
              row.kind == ml.CAROUSEL and len(row.boxes) == count
              and set(row.boxes) == {box} and row.height == box[1]
              and box[0] <= math.ceil(0.8 * width)
              and abs(box[0] / box[1] - 20 / 17) < 0.02, row)
check('a tall first image gives 2:3 slides',
      abs(ml.plan([0.1] * 3, 660).boxes[0][0]
          / ml.plan([0.1] * 3, 660).boxes[0][1] - 2 / 3) < 0.01)

# Focus crop: the focal point stays inside the box.
for focus in ((0, 0), (1, 1), (-1, -1), (0.8, -0.3), (-0.6, 0.9)):
    for content, box in (((1000, 500), (200, 200)), ((500, 1500), (300, 200))):
        x, y, width, height = ml.crop(content, box, focus)
        px = x + (focus[0] + 1) / 2 * width
        py = y + (1 - focus[1]) / 2 * height
        check('focus %r stays in view (%r in %r)' % (focus, content, box),
              -0.01 <= px <= box[0] + 0.01 and -0.01 <= py <= box[1] + 0.01
              and x <= 0 <= x + width - box[0] + 0.01
              and y <= 0 <= y + height - box[1] + 0.01, (px, py))
check('a centred crop is centred',
      ml.crop((1000, 500), (200, 200), (0, 0))[:2] == (-100.0, 0.0))
check('y points up: a focus above the middle shows the top',
      ml.crop((100, 400), (100, 100), (0, 1))[1] == 0)

# Source choice
item = {'type': 'image', 'preview_url': 'small', 'meta': {
    'small': {'width': 640, 'height': 360}}}
check('the small copy when it covers the box',
      ml.tile_url(item, (320, 180), 2, 'big') == 'small')
check('the original when it does not',
      ml.tile_url(item, (321, 180), 2, 'big') == 'big')
check('a video keeps its still',
      ml.tile_url(dict(item, type='video'), (10, 10), 1, 'still') == 'still')

# Offsets
offsets = ml.slide_offsets(4, 500, 700, 21, 21)
total = 42 + 4 * 500 + 3 * ml.GAP
check('offsets clamp at both ends and centre in between',
      offsets[0] == 0 and offsets[-1] == total - 700
      and offsets[1] == 21 + 505 - 100, offsets)

# Hostile metadata
BAD = [None, True, False, float('nan'), float('inf'), -5, 0, 'wide', [], {},
       10 ** 400, 1e308, 5e-324]
hostile = [None, 5, 'x', [], {'meta': None}, {'meta': 'x'},
           {'meta': {'original': 5, 'small': [], 'focus': 'x'}}]
for first in BAD:
    for second in BAD:
        hostile.append({'type': 'image', 'preview_url': 'p', 'meta': {
            'original': {'width': first, 'height': second,
                         'aspect': first},
            'small': {'width': first, 'height': second},
            'focus': {'x': first, 'y': second}}})
problem = ''
try:
    for attachment in hostile:
        ratio = ml.ratio_of(attachment)
        focus = ml.focus_of(attachment)
        ml.tile_url(attachment, (100, 100), 2, 'full')
        for count in (1, 2, 3, 7):
            for width in (0, 1, 320, 660, 10 ** 6):
                got = ml.plan([ratio] * count, width)
                assert got.height >= 1 and got.height <= 510, (got, attachment)
                assert all(1 <= w <= 510 * 5 and 1 <= h <= 510
                           for w, h in got.boxes), (got, attachment)
        assert all(-1 <= v <= 1 for v in focus), attachment
except Exception as error:
    problem = repr(error)
check('hostile metadata never raises nor gives an empty or huge box',
      not problem, problem)
check('a boolean is not a size', ml.ratio_of(media(True, True)) == 16 / 9)
check('no attachments, no box', ml.plan([], 600).boxes == ())

if failures:
    print('%d failure(s)' % len(failures))
    sys.exit(1)
print('all media layout checks passed')
