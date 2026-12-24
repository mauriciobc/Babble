# SPDX-License-Identifier: GPL-3.0-or-later
"""Returns the memory of large freed blocks, decoded pictures above all, to
the system.

glibc raises its mmap threshold every time a large block is freed, so soon
every picture lives on a heap. The decode workers free them in any order,
and the holes stay with the process. A fixed threshold maps each large
block on its own, and freeing it gives it back at once. See MEMORY-LEAKS.md,
section 4.4, and PERFORMANCE.md for the figures.
"""

import ctypes
import os

import gi

gi.require_version('Gsk', '4.0')

from gi.repository import Gsk

LARGE_BLOCK = 256 * 1024
# glibc's own default for the free space a heap may keep at its end. It
# grows along with the mmap threshold.
KEPT = 128 * 1024
# From <malloc.h>.
_M_TRIM_THRESHOLD = -1
_M_MMAP_THRESHOLD = -3


def return_large_blocks(window):
    """Fix the threshold for the whole process, once *window* is realized.

    Not when it draws with cairo: that allocates a buffer the size of the
    window for each frame, and mapping it every time costs a third more
    processor time. Whether it was done."""
    if isinstance(window.get_renderer(), Gsk.CairoRenderer) \
            or 'MALLOC_MMAP_THRESHOLD_' in os.environ:
        return False
    try:
        libc = ctypes.CDLL(None)
        mallopt, trim = libc.mallopt, libc.malloc_trim
    except (OSError, AttributeError):
        # Not glibc: nothing to tune.
        return False
    # Both have grown since the start, and a large block is only mapped when
    # no free space fits it: put both back and drop that space.
    done = mallopt(_M_MMAP_THRESHOLD, LARGE_BLOCK) \
        and mallopt(_M_TRIM_THRESHOLD, KEPT)
    trim(0)
    return bool(done)
