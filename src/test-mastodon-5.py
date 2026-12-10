#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Mastodon 5.0 adoption: reactions_allowed, collection limits, audience
labels, home marker sync helpers, home exclude params, OAuth
prompt=create, AccountState, plus palette filtering and reader
extraction. Exits 77 (skip) without a display."""

import os
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys

if not os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available for widget rendering')
    sys.exit(77)

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok -', name)
    else:
        failures.append(name)
        print('FAIL -', name, detail)


from gi.repository import Adw
Adw.init()

from src import readingposition
from src.api import timelines
from src.auth import account_state_message
from src.capabilities import (ANNOUNCEMENT_REACTIONS_API_VERSION,
                              HOME_EXCLUDE_API_VERSION,
                              SIGNUP_PROMPT_API_VERSION)
from src.mastodon import MastodonClient
from src.api import accounts as api_accounts
from src.api import core as api_core
from src.palette import matching_actions
from src.reader import extract_article
from src.timelinebase import audience_label

check('api constants are 12', ANNOUNCEMENT_REACTIONS_API_VERSION == 12
      and HOME_EXCLUDE_API_VERSION == 12
      and SIGNUP_PROMPT_API_VERSION == 12)

# Audience labels
check('audience: public', audience_label({'visibility': 'public'}) == 'Public')
check('audience: unlisted',
      audience_label({'visibility': 'unlisted'})
      == 'Public, hidden from search')
check('audience: followers',
      audience_label({'visibility': 'private'}) == 'to Followers')
check('audience: one mention',
      audience_label({'visibility': 'direct',
                      'mentions': [{'acct': 'alice'}]}) == 'to @alice')
check('audience: three mentions',
      audience_label({'visibility': 'direct', 'mentions': [
          {'acct': 'alice'}, {'acct': 'bob@x.social'}, {'acct': 'carol'}]})
      == 'to @alice and 2 others')
check('audience: no mentions falls back',
      audience_label({'visibility': 'direct', 'mentions': []})
      == 'to Mentioned People')

# Collection limits (official defaults 25/40/100)
client = MastodonClient('https://example.test')
check('collections: silent defaults',
      client.collection_limits() == {'max_items': 25,
                                     'max_name_length': 40,
                                     'max_description_length': 100})
client.instance_info = {'configuration': {'collections': {
    'max_items': 7, 'max_name_length': 9, 'max_description_length': 11}}}
check('collections: advertised honoured',
      client.collection_limits() == {'max_items': 7, 'max_name_length': 9,
                                     'max_description_length': 11})
client.instance_info = {'configuration': {'collections': {
    'max_items': 'many', 'max_name_length': 0}}}
check('collections: junk falls back',
      client.collection_limits()['max_items'] == 25
      and client.collection_limits()['max_name_length'] == 40)

# Home exclude params
check('exclude: none when nothing wanted',
      timelines.home_exclude_params() == {})
check('exclude: reblogs only',
      timelines.home_exclude_params(exclude_reblogs=True)
      == {'exclude_reblogs': 'true'})
check('exclude: all four spellings',
      timelines.home_exclude_params(True, True, True, True) == {
          'exclude_reblogs': 'true', 'exclude_replies': 'true',
          'exclude_quotes': 'true', 'exclude_direct': 'true'})

# Marker sync helpers
check('marker: payload reads home last_read_id',
      readingposition.marker_last_read_id(
          {'home': {'last_read_id': '42'}}) == '42')
check('marker: fallback key is read',
      readingposition.marker_last_read_id(
          {'home': {'last_read_status_id': '7'}}) == '7')
check('marker: seed only on cold cache',
      readingposition.should_seed_from_marker(None, '50')
      and not readingposition.should_seed_from_marker('10', '50')
      and not readingposition.should_seed_from_marker(None, 'abc'))

# Marker seed lifecycle against the memory-backed settings
from src import appsettings
_settings = appsettings.settings()
_settings.set_boolean('sync-home-reading-position', True)
check('marker: sync switch reads on',
      readingposition.sync_enabled(_settings))
_settings.set_boolean('sync-home-reading-position', False)
check('marker: sync switch reads off',
      not readingposition.sync_enabled(_settings))
_KEY = 'https://example.test#9'
readingposition.set_position(_settings, _KEY, None)


def _stub_page(asked=False):
    page = object.__new__(readingposition.ReadingPosition)
    page._resume_key = _KEY
    page._resume_anchor = None
    page._resume_pending = False
    page._first_page_asked = asked
    return page


_page = _stub_page()
_page._seed_home_marker({'home': {'last_read_id': '123'}})
check('marker: cold cache seeds from server',
      readingposition.get_position(_settings, _KEY) == '123'
      and _page._resume_anchor == '123')
readingposition.set_position(_settings, _KEY, None)
_stub_page(asked=True)._seed_home_marker({'home': {'last_read_id': '9'}})
check('marker: late reply after first page does not seed',
      readingposition.get_position(_settings, _KEY) is None)
readingposition.set_position(_settings, _KEY, '10')
_stub_page()._seed_home_marker({'home': {'last_read_id': '999'}})
check('marker: warm cache is never moved by a server reply',
      readingposition.get_position(_settings, _KEY) == '10')
readingposition.set_position(_settings, _KEY, None)
_settings.set_boolean('sync-home-reading-position', False)
class _MarkerPage:
    save_reading_position = readingposition.ReadingPosition.save_reading_position
    def top_visible_status_id(self):
        return None

    _write_home_marker = readingposition.ReadingPosition._write_home_marker
    def __init__(self):
        self._resume_key = _KEY
        self._resume_pending = False
        self._resumed = False
        self._save_source = 0
        self._sync_marker = True
        self.client = object()
        self._last_top = '5'
        self._scrolled = type(
            'Scroll', (), {'get_vadjustment': lambda _self: type(
                'Adjustment', (), {'get_value': lambda _self: 0.0})()})()


_marker_writes = []
_save_marker = readingposition.api_markers.save_async
readingposition.api_markers.save_async = (
    lambda client, timeline, status_id, **kwargs:
    _marker_writes.append((timeline, status_id)))
try:
    _at_top = _MarkerPage()
    _at_top.save_reading_position()
finally:
    readingposition.api_markers.save_async = _save_marker
check('marker: at-top save does not write stale last post',
      _marker_writes == [])

# Palette rows show post text, not segment dicts
from src.palette import status_excerpt
_excerpt = status_excerpt(
    {'content': '<p>Hello <a href="https://x.test/u">world</a> again</p>'})
check('palette: status excerpt is plain text',
      _excerpt == 'Hello world again', repr(_excerpt))

# OAuth prompt=create
client.client_id = 'cid'
url = client.get_authorize_url(prompt='create')
check('oauth: prompt=create in authorize URL', 'prompt=create' in url, url)
check('oauth: no prompt by default',
      'prompt=' not in client.get_authorize_url())

# Signup credentials must be fetchable before account approval/confirmation.
_verification_calls = []
_real_api_send = api_core.send


def _capture_verification_send(client, endpoint, **kwargs):
    _verification_calls.append(kwargs)


api_core.send = _capture_verification_send
try:
    api_accounts.verify_credentials_async(
        client, allow_nonfunctional=True)
    api_accounts.verify_credentials_async(client)
finally:
    api_core.send = _real_api_send
check('signup verification requests nonfunctional account state',
      _verification_calls[0]['params'] == {'allow_nonfunctional': 'true'}
      and _verification_calls[1]['params'] is None)

# AccountState (official CredentialAccount state shape)
check('state: absent is ordinary',
      account_state_message({'id': '1'}) is None)
check('state: active is ordinary',
      account_state_message({'state': {'functional': True,
                                       'confirmed': True,
                                       'approved': True}}) is None)
check('state: pending confirmation asks for email',
      'email' in account_state_message(
          {'state': {'functional': False, 'confirmed': False,
                     'approved': True,
                     'error_code': 'pending_confirmation'}}))
check('state: localized error wins',
      account_state_message({'state': {'functional': False,
                                       'error': 'Nope.'}}) == 'Nope.')
# The server sends state.functional only. ``account_state`` is not an
# Account key and ``allow_functional`` is the blog's misspelling of the
# verify_credentials request parameter, so neither may mark an account
# unusable.
check('state: an account_state key is not read',
      account_state_message(
          {'account_state': {'functional': False, 'error': 'Nope.'}})
      is None)
check('state: allow_functional is not a state key',
      account_state_message(
          {'state': {'allow_functional': False}}) is None)

# Palette filtering
check('palette: empty query lists actions', len(matching_actions('')) > 5)
check('palette: keyword match',
      any(a[1] == 'win.compose' for a in matching_actions('compose')))
check('palette: no match', matching_actions('zzzznope') == [])

# Reader extraction
title, text = extract_article(
    '<html><head><title>Hi</title></head><body>'
    '<nav>menu junk</nav><article><p>First para.</p>'
    '<script>evil()</script><p>Second para.</p></article>'
    '</body></html>')
check('reader: title', title == 'Hi', repr(title))
check('reader: article text kept, chrome dropped',
      'First para.' in text and 'Second para.' in text
      and 'menu junk' not in text and 'evil' not in text, repr(text))

if failures:
    print('%d failure(s)' % len(failures))
    sys.exit(1)
