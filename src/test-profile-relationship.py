#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later

import os
# Never the user's real dconf: a test that builds a window restores the
# real stored account, and one that finds no keyring entry forgets it.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))

from gi.repository import Gio, GLib  # noqa: E402

from src import feedback  # noqa: E402
from src.profile import ProfilePage, endorse_action_names  # noqa: E402

failures = []


def check(name, condition):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s' % name)


check('endorse modern', endorse_action_names(True, True) == ('endorse', 'pin'))
check('unendorse modern',
      endorse_action_names(False, True) == ('unendorse', 'unpin'))
check('endorse legacy', endorse_action_names(True, False) == ('pin', 'endorse'))
check('unendorse legacy',
      endorse_action_names(False, False) == ('unpin', 'unendorse'))


class _Client:
    def __init__(self, fail_codes):
        self.paths = []
        self.fail_codes = list(fail_codes)

    def is_supported(self, _version, when_unknown=False):
        return True

    def request_async(self, method, path, form=None, params=None,
                      callback=None, **_kwargs):
        self.paths.append((method, path))
        if callback is not None:
            callback(self, len(self.paths))

    def request_finish(self, result):
        code = self.fail_codes.pop(0) if self.fail_codes else 0
        if code:
            raise GLib.Error.new_literal(
                Gio.io_error_quark(), 'missing', code)
        return {'id': 'rel', 'endorsed': True}


class _Page:
    """Just enough of ProfilePage for the relationship requests."""

    def __init__(self, fail_codes):
        self.client = _Client(fail_codes)
        self.account = {'id': '9', 'acct': 'ada'}
        self.relationship = {}
        self.menu_button = None
        self._busy = False
        self.menu_updates = 0

    def get_root(self):
        return None

    def _acct(self):
        return 'ada'

    def _set_busy(self, busy):
        self._busy = busy

    def update_follow_button(self):
        pass

    def update_menu(self):
        self.menu_updates += 1

    def update_relationship_ui(self):
        pass

    def set_relationship(self, body):
        self.relationship = body

    def load_relationship(self):
        self.client.paths.append(('GET', '/accounts/relationships'))

    def _send_profile_action(self, *args, **kwargs):
        return ProfilePage._send_profile_action(self, *args, **kwargs)

    def _account_start(self, *args, **kwargs):
        return ProfilePage._account_start(self, *args, **kwargs)


toasts = []
feedback.show_toast = lambda *_args, **_kwargs: toasts.append(True)

page = _Page([404, 0])
ProfilePage.set_endorsed(page, True)
check('a 404 on endorse retries with pin',
      page.client.paths == [
          ('POST', '/accounts/9/endorse'),
          ('POST', '/accounts/9/pin')])
check('the retry applies the relationship and clears busy',
      page.relationship.get('endorsed') is True and page._busy is False
      and toasts)

page = _Page([0])
ProfilePage.send_relationship(
    page, 'mute', form={'notifications': 'false'},
    done='Muted %s', undo=('unmute', None, 'Undo'))
check('mute posts the operation',
      page.client.paths == [('POST', '/accounts/9/mute')])
check('a successful relationship replaces the one on the page',
      page.relationship.get('id') == 'rel' and page._busy is False)

page = _Page([500])
ProfilePage.set_endorsed(page, False)
check('a non-404 stops the endorse ladder',
      page.client.paths == [('POST', '/accounts/9/unendorse')]
      and page.relationship == {} and page._busy is False
      and page.menu_updates == 1)

# The regular-posts cursor is the oldest id as a number: a page that
# crosses a digit boundary must not take '100000001' for the oldest.
from src import profile as _profile  # noqa: E402
from src import profilefeed as _profilefeed  # noqa: E402
_real_finish = _profile.api_accounts.statuses_finish
_profile.api_accounts.statuses_finish = lambda client, result: [
    {'id': '100000001'}, {'id': '99999999'}]
try:
    _source = _profilefeed.AccountStatuses(None, '9')
    _source.finish(None)
finally:
    _profile.api_accounts.statuses_finish = _real_finish
check('oldest regular id compares numerically',
      _source.oldest_regular_id == '99999999')


class _GetClient:
    """Holds each relationships GET until the test answers it."""
    token = 'secret'
    instance_info = None

    def __init__(self):
        self.gets = []

    def is_supported(self, *_args, **_kwargs):
        return True

    def request_async(self, method, path, callback=None,
                      cancellable=None, **_kwargs):
        # Building a page sends many reads; only the relationship GETs
        # are kept, and none of the others is ever answered.
        if path.endswith('/relationships'):
            self.gets.append((callback, cancellable))

    def request_finish(self, result):
        if isinstance(result, GLib.Error):
            raise result
        return result


def answer(client, index, body):
    callback, _cancellable = client.gets[index]
    callback(client, body)


if os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY'):
    real_report = feedback.report_error
    errors = []
    feedback.report_error = lambda *args, **kwargs: errors.append(args)

    # (a) A write's answer arrives while the first GET is in flight: the
    # late GET must not revert it.
    client = _GetClient()
    live = ProfilePage(client, {'id': '9', 'acct': 'ada'}, viewer_id='1')
    # Building the page sends the first GET.
    check('the GET is sent with a cancellable',
          len(client.gets) == 1 and client.gets[0][1] is not None)
    live.set_relationship({'id': '9', 'following': True})
    check('a write answer cancels the GET in flight',
          client.gets[0][1].is_cancelled())
    check('a write answer makes the relationship known',
          live._relationship_known is True)
    answer(client, 0, [{'id': '9', 'following': False}])
    check('a late GET does not revert the write',
          live.relationship.get('following') is True)
    answer(client, 0, GLib.Error.new_literal(
        Gio.io_error_quark(), 'cancelled', Gio.IOErrorEnum.CANCELLED))
    check('a cancelled GET is silent and changes nothing',
          not errors and live._relationship_known is True)

    # A newer load supersedes an older one: only the last answer counts.
    live.load_relationship()
    live.load_relationship()
    check('a reload cancels the previous GET',
          client.gets[1][1].is_cancelled()
          and not client.gets[2][1].is_cancelled())
    answer(client, 1, [{'id': '9', 'following': False}])
    check('an older GET is dropped',
          live.relationship.get('following') is True)
    answer(client, 2, [{'id': '9', 'following': False, 'muting': True}])
    check('the newest GET is applied',
          live.relationship.get('muting') is True)
    live.close_requests()
    live.load_relationship()
    live.close_requests()
    check('closing the page cancels the GET in flight',
          client.gets[-1][1].is_cancelled())

    # (b) Mute before the first GET returns: the follow button must not
    # stay disabled as "unknown".
    client = _GetClient()
    live = ProfilePage(client, {'id': '9', 'acct': 'ada'}, viewer_id='1')
    live.update_relationship_ui()
    check('before any answer the follow button is insensitive',
          not live.follow_button.get_sensitive())
    live.set_relationship({'id': '9', 'muting': True})
    check('a mute before the GET returns enables the follow button',
          live.follow_button.get_sensitive())
    live.close_requests()

    # Domain block: the server's answer carries no relationship, so
    # applied() sets the flag locally and then fetches the real one. A GET
    # already in flight is older than that fetch and must be dropped.
    client = _GetClient()
    live = ProfilePage(client, {'id': '9', 'acct': 'ada'}, viewer_id='1')
    applies = []
    live._send_profile_action = \
        lambda _start, apply=None, **_kwargs: applies.append(apply)
    live.send_domain_block(True, 'example.org')
    before = len(client.gets)
    applies[0](None)
    check('the domain block reload cancels the older GET',
          client.gets[0][1].is_cancelled() and len(client.gets) == before + 1)
    answer(client, 0, [{'id': '9', 'following': True}])
    check('the older GET is dropped after a domain block',
          live.relationship.get('domain_blocking') is True
          and 'following' not in live.relationship)
    answer(client, before, [{'id': '9', 'domain_blocking': True,
                             'following': False}])
    check('the reload after a domain block is painted',
          live._relationship_known is True
          and live.relationship.get('following') is False
          and live.relationship.get('domain_blocking') is True
          and live._follow_mode == 'unblock-domain')
    live.close_requests()
    feedback.report_error = real_report
else:
    print('SKIP - the page-level relationship checks need a display')

if failures:
    print('%d failure(s)' % len(failures))
    sys.exit(1)
