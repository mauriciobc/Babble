#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A ThreadPost with a content warning builds its CW bar without a GTK
critical.

ThreadPost moves everything in StatusRow.main into its own column, so
the CW bar and revealer must be inserted beside reply_box and guarded
in their real parent, not in main. Deterministic: `thread profile
render` only hit this when the live thread it sampled had a warning.
Runs under G_DEBUG=fatal-criticals, so the bug is an abort.

Converted to the unittest base (plan B1); the display guard now comes
from testkit.base (needs_display), so a display-free run still exits
77 and reports SKIP."""

import os
import sys
import unittest

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from testkit.base import BabbleTestCase

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk  # noqa: F401

from src import thread, timelinedata


class _Client:
    token = None
    instance_info = None


def status(n, spoiler=''):
    return {'id': str(n), 'content': '<p>Body</p>',
            'spoiler_text': spoiler, 'sensitive': bool(spoiler),
            'account': {'id': str(100 + n), 'display_name': 'Ada'},
            'media_attachments': []}


class ThreadCw(BabbleTestCase):
    needs_display = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Adw.init()

    def test_cw_bar_placement(self):
        for focused in (False, True):
            label = 'focused' if focused else 'unfocused'
            row = thread._thread_row(
                timelinedata.StatusItem(status(1, 'Food')), _Client(),
                focused=focused)
            self.check('%s: CW bar is in the post column' % label,
                       row.cw_box is not None
                       and row.cw_box.get_parent() is row.column)
            self.check('%s: body sits in the revealer, in the column'
                       % label,
                       row.guarded.get_parent() is row.guarded_revealer
                       and row.guarded_revealer.get_parent() is row.column)
            self.check('%s: CW bar precedes the revealer' % label,
                       row.cw_box.get_next_sibling()
                       is row.guarded_revealer)

    def test_no_warning_keeps_body_in_column(self):
        plain = thread._thread_row(timelinedata.StatusItem(status(2)),
                                   _Client())
        self.check('a post without a warning keeps its body in the column',
                   plain.guarded.get_parent() is plain.column
                   and plain.cw_box is None)


if __name__ == '__main__':
    unittest.main()
