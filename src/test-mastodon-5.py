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
check('marker: merge never goes backwards',
      readingposition.merge_positions('50', '40') == '50'
      and readingposition.merge_positions('40', '50') == '50'
      and readingposition.merge_positions(None, '9') == '9')
check('marker: seed only on cold cache',
      readingposition.should_seed_from_marker(None, '50')
      and not readingposition.should_seed_from_marker('10', '50')
      and not readingposition.should_seed_from_marker(None, 'abc'))

# OAuth prompt=create
client.client_id = 'cid'
url = client.get_authorize_url(prompt='create')
check('oauth: prompt=create in authorize URL', 'prompt=create' in url, url)
check('oauth: no prompt by default',
      'prompt=' not in client.get_authorize_url())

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
