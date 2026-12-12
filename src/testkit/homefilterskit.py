# SPDX-License-Identifier: GPL-3.0-or-later

"""The harness shared by the home-filters tests (plan B2 split).

The fake clients answer a Home timeline page synchronously; the
scenarios in ``test-home-filters.py`` (boosts, reply filter, stream
hold) and ``test-home-filters-refresh.py`` (cursor semantics, late
answers) drive real ``TimelinePage`` objects against them and compare
what the model shows. Test-only; never installed.
"""

import os

# Never the user's real dconf (settings isolation): importing this kit
# must not read the user's real settings through gi.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from src import appsettings, timelinepage


failures = []


def check(name, condition):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s' % name)


def status(number):
    return {'id': '%05d' % number, 'content': '<p>post %d</p>' % number,
            'account': {'acct': 'user%d' % number, 'id': str(number)},
            'created_at': '2026-01-01T00:00:00.000Z'}


def boost(number, of):
    wrapper = status(number)
    wrapper['reblog'] = status(of)
    return wrapper
def reply(number, author, parent=1):
    data = status(number)
    data['in_reply_to_id'] = '%05d' % parent
    data['account'] = {'acct': 'user%d' % author, 'id': str(author)}
    return data
class _Client:
    token = 'token'
    instance_info = None
    instance = 'https://example.org'

    def __init__(self, pages_, api_version=0):
        self.pages = list(pages_)
        self.params = []
        self.api_version = api_version

    def is_supported(self, minimum):
        return self.api_version >= minimum

    def rate_limited(self):
        return False

    def request_async(self, _method, _path, params=None, callback=None,
                      **_kw):
        if _path != '/timelines/home':
            return None
        self.params.append(dict(params or {}))
        callback(self, self.pages.pop(0) if self.pages else [])

    def request_finish(self, result):
        return result

    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None
def home_page(client, hide_boosts, hide_direct=False, hide_quotes=False,
              hide_replies=False):
    settings = appsettings.settings()
    settings.set_boolean('hide-boosts-home', hide_boosts)
    settings.set_boolean('hide-direct-home', hide_direct)
    settings.set_boolean('hide-quotes-home', hide_quotes)
    settings.set_boolean('hide-all-replies-home', hide_replies)
    page = timelinepage.TimelinePage(client, mode='home', autoload=False)
    page.ensure_loaded()
    return page
def ids(page):
    return [page.model.get_item(i).raw['id']
            for i in range(page.model.get_n_items())
            if hasattr(page.model.get_item(i), 'raw')]
