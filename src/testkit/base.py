# SPDX-License-Identifier: GPL-3.0-or-later

"""The shared base for ``unittest``-style test scripts (plan B1).

A script sets the memory settings backend by importing this module
before ``gi`` (the line is here so a converted script carries it once,
not once per file -- ``settings isolation`` accepts this import in place
of the textual ``os.environ.setdefault`` line, and ``test harness
hygiene`` checks the import still comes before any ``gi`` import).

``needs_display`` keeps Meson's exit-77 skip contract: a class that
builds widgets sets it, ``setUpClass`` exits 77 without a display, and
the process still reports SKIP rather than a pass. A display-free class
leaves it False.

``check(label, condition)`` is the old scripts' helper as a method: it
prints the familiar ``ok -`` line and fails the test with the label as
the message. Prefer plain ``assert*`` calls in new methods; ``check``
exists so a conversion keeps its labels without rewording every line.

Run by hand exactly as before (``python3 src/test-x.py`` ->
``unittest.main()``), and by Meson one file at a time.
"""

import os

# Never the user's real dconf: a test that builds a window restores the
# real stored account, and one that finds no keyring entry forgets it.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

import sys
import unittest


def require_display() -> None:
    """Exit 77 (Meson SKIP) when neither X11 nor Wayland is available."""
    if not os.environ.get('DISPLAY') \
            and not os.environ.get('WAYLAND_DISPLAY'):
        print('SKIP - no display available')
        sys.exit(77)


class BabbleTestCase(unittest.TestCase):
    """A ``unittest.TestCase`` with the display guard and ``check``."""

    needs_display: bool = False

    @classmethod
    def setUpClass(cls) -> None:
        if cls.needs_display:
            require_display()

    def check(self, label: str, condition: bool) -> None:
        """Assert *condition*, reporting *label* either way."""
        if not condition:
            self.fail(label)
        print('ok - %s' % label)
