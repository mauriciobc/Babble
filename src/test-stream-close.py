#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""``close_requests`` closes the timeline's stream scope too (plan A2).

``PagedPosts.close_requests`` closes the paging scope. The Home reply
filter's stream lookup runs under ``TimelinePage._stream_scope``; a page
dropped while that lookup is in flight (navigation teardown calls
``close_requests`` before dispose) must refuse its answer as well.
Needs a display (it builds a TimelinePage)."""

import os
import sys
import unittest

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from testkit.base import BabbleTestCase

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw

from src import timelinepage


class _Source:
    paginated = True
    paging = 'id'

    def fetch(self, _params, _callback, cancellable=None):
        pass

    def finish(self, result):
        return result


class StreamClose(BabbleTestCase):
    needs_display = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Adw.init()

    def test_close_requests_closes_both_scopes(self):
        page = timelinepage.TimelinePage(None, source=_Source(),
                                         autoload=False)
        ticket = page._stream_scope.begin()
        self.check('the stream ticket starts wanted', ticket.wanted())
        page.close_requests()
        self.check('close_requests closes the stream scope',
                   page._stream_scope.closed)
        self.check('the stream ticket is no longer wanted',
                   not ticket.wanted())
        self.check('close_requests closes the paging scope',
                   page._scope.closed)
        page.close_requests()
        self.check('close_requests is safe to call twice',
                   page._stream_scope.closed and page._scope.closed)


if __name__ == '__main__':
    unittest.main()
