#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Large freed blocks go back to the system, except under cairo
(allocator.py). Needs no display."""

import ctypes
import os
import sys

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
os.environ['GSETTINGS_BACKEND'] = 'memory'
os.environ.pop('MALLOC_MMAP_THRESHOLD_', None)

import gi

gi.require_version('Gsk', '4.0')
from gi.repository import Gsk

from src import allocator

libc = ctypes.CDLL(None)
if not hasattr(libc, 'mallinfo2') or not hasattr(libc, 'mallopt'):
    print('SKIP - not glibc')
    sys.exit(77)


class Info(ctypes.Structure):
    _fields_ = [(name, ctypes.c_size_t) for name in (
        'arena', 'ordblks', 'smblks', 'hblks', 'hblkhd', 'usmblks',
        'fsmblks', 'uordblks', 'fordblks', 'keepcost')]


libc.mallinfo2.restype = Info
libc.malloc.restype = ctypes.c_void_p
libc.malloc.argtypes = [ctypes.c_size_t]
libc.free.argtypes = [ctypes.c_void_p]


class Window:
    def __init__(self, renderer):
        self.renderer = renderer

    def get_renderer(self):
        return self.renderer


failures = []


def check(name, condition, detail=''):
    print('%s - %s %s' % ('ok' if condition else 'FAIL', name,
                          '' if condition else detail))
    if not condition:
        failures.append(name)


def mapped():
    """Whether a picture-sized block gets a mapping of its own, after a
    larger one was freed."""
    libc.free(libc.malloc(8 << 20))
    before = libc.mallinfo2().hblkhd
    block = libc.malloc(900 * 1024)
    grown = libc.mallinfo2().hblkhd - before
    libc.free(block)
    return grown >= 900 * 1024


check('by default a freed block raises the threshold', not mapped())
check('cairo is left alone',
      allocator.return_large_blocks(Window(Gsk.CairoRenderer())) is False
      and not mapped())
os.environ['MALLOC_MMAP_THRESHOLD_'] = '1000000'
check('a threshold set by the user is left alone',
      allocator.return_large_blocks(Window(None)) is False and not mapped())
del os.environ['MALLOC_MMAP_THRESHOLD_']
check('otherwise large blocks are mapped, and stay so',
      allocator.return_large_blocks(Window(None)) is True
      and mapped() and mapped())

if failures:
    print('%d failure(s)' % len(failures))
    sys.exit(1)
print('all allocator checks passed')
