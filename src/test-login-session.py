#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A login against a running session: a token the server revoked is
reported once, a login added on top of a session replaces it whole, and
the composer reopens while it is still closing. The server is a local
one, so the requests are the real client's. Exits 77 (skip) without a
display."""

import os
# Never the user's real dconf: a test that builds a window restores the
# real stored account.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys
import time
import urllib.parse

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Soup', '3.0')

from gi.repository import Adw, GLib, Gio, Gtk, Soup

if not os.environ.get('DISPLAY') \
        and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available')
    sys.exit(77)

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
builddir = os.environ.get('BABBLE_BUILDDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

bundle = os.path.join(builddir, 'src', 'babble.gresource')
if not os.path.exists(bundle):
    print('SKIP - no compiled babble.gresource; run meson compile first')
    sys.exit(77)
Adw.init()
Gio.Resource.load(bundle)._register()

from src import accounts, clientoauth, mastodon
from src.window import BabbleWindow

failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s :: %s' % (name, detail))


def until(ready, seconds=10):
    deadline = time.monotonic() + seconds
    context = GLib.MainContext.default()
    while not ready() and time.monotonic() < deadline:
        context.iteration(False)
        time.sleep(0.001)
    return bool(ready())


def settle(seconds=0.3):
    until(lambda: False, seconds)


# --- the server ----------------------------------------------------------

#: Bearer token -> account id; a token not here is answered 401.
live_tokens = {}
#: (method, path, bearer token, form) of every request.
requests = []
#: Paths refused with a 401 whatever the token.
refused = set()


def answer(_server, msg, path, _query):
    header = msg.get_request_headers().get_one('Authorization') or ''
    token = header.removeprefix('Bearer ')
    body = msg.get_request_body().flatten().get_data() or b''
    requests.append((msg.get_method(), path, token,
                     dict(urllib.parse.parse_qsl(body.decode()))))
    status, reply = 200, '[]'
    if path in refused or (token and token not in live_tokens):
        status, reply = 401, '{"error": "The access token is invalid"}'
    elif path.endswith('/verify_credentials'):
        reply = '{"id": "%s", "acct": "user%s"}' % (
            live_tokens[token], live_tokens[token])
    elif path == '/api/v1/apps':
        reply = '{"client_id": "new-app", "client_secret": "new-secret"}'
    elif path == '/oauth/token':
        reply = '{"access_token": "token-new"}'
    elif path.startswith(('/api/v2/instance', '/api/v1/instance', '/oauth/',
                          '/api/v1/notifications/unread_count')):
        reply = '{}'
    msg.set_status(status, None)
    msg.set_response('application/json', Soup.MemoryUse.COPY, reply.encode())


server = Soup.Server()
server.add_handler(None, answer)
server.listen_local(0, Soup.ServerListenOptions.IPV4_ONLY)
HOST = 'http://127.0.0.1:%d' % server.get_uris()[0].get_port()
INSTANCE = 'https://example.test'

# The client only speaks HTTPS to a named server; its messages are sent to
# the local one instead.
_build_message = mastodon.MastodonClient._build_message


def to_local(self, *args, **kwargs):
    message = _build_message(self, *args, **kwargs)
    message.set_uri(GLib.Uri.parse(
        message.get_uri().to_string().replace(INSTANCE, HOST),
        GLib.UriFlags.ENCODED))
    return message


mastodon.MastodonClient._build_message = to_local

# The keyring is a dict: (instance, kind) -> secret.
keyring = {}


def store_secret(instance, kind, secret, callback=None, cancellable=None):
    keyring[instance, kind] = secret
    if callback is not None:
        callback(None)


clientoauth.store_secret_async = store_secret
clientoauth.load_secret_async = lambda instance, kind, callback, \
    cancellable=None: callback(keyring.get((instance, kind)), None)

window = BabbleWindow(application=None)
window.set_default_size(900, 800)
opened = []
window.open_url = opened.append
window.streaming._connect = lambda: None


def sign_in(account_id):
    """A running session for *account_id* with a live token."""
    token = 'token-%s' % account_id
    live_tokens[token] = account_id
    keyring[INSTANCE, account_id] = token
    account = {'id': account_id, 'acct': 'user' + account_id,
               'instance': INSTANCE}
    window.store_account(account)
    window.switch_account(accounts.account_key(account))
    until(lambda: window.client is not None and window.client.token == token)
    settle()


def redirect():
    """The browser's answer to the authorization opened last."""
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(opened[-1]).query)
    # A code is good for one exchange, so each state gets its own.
    state = query['state'][0]
    return query['redirect_uri'][0] + '?code=%s&state=%s' % (state, state)


def finish_login(account_id):
    """The browser approves the authorization opened last."""
    live_tokens['token-new'] = account_id
    old = window.client
    window._oauth_callback(redirect(), window.auth.loopback_uri)
    return until(lambda: window.client is not old)


# --- a 401 ---------------------------------------------------------------

sign_in('1')
window.present()
until(window.get_mapped)
check('a live login shows no banner', not window.login_banner.get_revealed())

refused.add('/api/v1/bookmarks')
window.client.request_async('GET', '/bookmarks', callback=lambda *_a: None)
settle()
check('one refused endpoint is not a dead login',
      not window.login_banner.get_revealed()
      and any(r[1] == '/api/v1/bookmarks' for r in requests))
refused.clear()

del live_tokens['token-1']
window.client.request_async('GET', '/bookmarks', callback=lambda *_a: None)
check('a token revoked mid-session is reported',
      until(window.login_banner.get_revealed))
asked = len(requests)
window.client.request_async('GET', '/bookmarks', callback=lambda *_a: None)
settle()
check('and asked about only once', len(requests) == asked + 1,
      requests[asked:])
check('the account stays stored',
      [a['id'] for a in accounts.read_accounts(window.settings)] == ['1'])

window.login_banner.emit('button-clicked')
until(lambda: opened)
check('logging in again goes through the login page of that server',
      window.main_stack.get_visible_child_name() == 'login'
      and window.instance_entry.get_text() == 'example.test'
      and window.login_back_button.get_visible())
check('the only account of a server is not asked for by name',
      'prompt=' not in opened[-1], opened)
check('the login completes', finish_login('1'))
settle()
check('and the banner is gone', not window.login_banner.get_revealed()
      and window.main_stack.get_visible_child_name() == 'shell'
      and len(accounts.read_accounts(window.settings)) == 1)

# --- a second account on top of the session -------------------------------

sign_in('1')
window.show_page('bookmarks')
settle()
first = window.client
first_page = window.navigation.children['bookmarks']
window.streaming.connected = True
window.begin_add_account()
window.instance_entry.set_text('example.test')
opened.clear()
window.on_login_clicked(None)
until(lambda: opened)
check('a second account on one server asks who is logging in',
      'prompt=login' in opened[-1], opened)
check('the second login completes', finish_login('2'))
settle()
check('the session is the second account',
      window.account['id'] == '2' and window.client is not first)
check('no page of the first account is left',
      first_page not in window.navigation.children.values()
      and all(page.client is window.client
              for page in window.navigation.children.values()))
check('the live stream follows the second account',
      window.streaming._client is window.client)
check('the outcome is still toasted and the flow is idle',
      not window.auth.waiting
      and len(accounts.read_accounts(window.settings)) == 2)

# --- an account that is already stored logs in again -----------------------

keyring[INSTANCE, clientoauth.CLIENT_CREDENTIALS_KIND + '2'] = \
    '{"client_id": "app-2", "client_secret": "secret-2"}'
# The server gives each login a token of its own.
replaced_token = window.client.token = 'token-old'
keyring[INSTANCE, '2'] = replaced_token
window.begin_add_account()
window.instance_entry.set_text('example.test')
opened.clear()
requests.clear()
window.on_login_clicked(None)
until(lambda: opened)
check('the same account logs in again', finish_login('2'))
settle()
check('the login it had is revoked with its own application',
      window.client.token != replaced_token
      and [r[3] for r in requests if r[1] == '/oauth/revoke']
      == [{'client_id': 'app-2', 'client_secret': 'secret-2',
           'token': replaced_token}],
      [r for r in requests if 'oauth' in r[1]])

# --- a moderation token replaces the login's ------------------------------

sign_in('1')
granted = []
opened.clear()
requests.clear()
keyring[INSTANCE, clientoauth.CLIENT_CREDENTIALS_KIND + '1'] = \
    '{"client_id": "old-app", "client_secret": "old-secret"}'
window.authorize_admin(granted.append)
until(lambda: opened)
check('with two accounts on the server it asks which one moderates',
      'prompt=login' in opened[-1], opened)
live_tokens['token-new'] = '1'
window._oauth_callback(redirect(), window.auth.loopback_uri)
until(lambda: granted)
settle()
check('moderation is granted', granted == [True]
      and window.client.token == 'token-new')
check('the token it replaced is revoked with its own application',
      [r[3] for r in requests if r[1] == '/oauth/revoke']
      == [{'client_id': 'old-app', 'client_secret': 'old-secret',
           'token': 'token-1'}],
      [r for r in requests if 'oauth' in r[1]])

# --- every page fits the narrowest window ----------------------------------

window.set_default_size(360, 640)
for layout, narrowest in ((':close', 360),
                          ('icon:minimize,maximize,close', 434)):
    window.get_settings().props.gtk_decoration_layout = layout
    settle(0.3)
    clipped = []
    for place in ('home', 'notifications', 'explore', 'search', 'bookmarks'):
        window.show_page(place)
        settle(0.3)
        needs = window.get_content().measure(Gtk.Orientation.HORIZONTAL,
                                             -1)[0]
        if needs > window.get_width():
            clipped.append((place, needs, window.get_width()))
    check('no page is clipped with the title buttons %s' % layout,
          window.get_width() == narrowest and not clipped,
          (window.get_width(), clipped))

# --- the composer reopens while it closes ----------------------------------

window.get_settings().props.gtk_enable_animations = True
dialog = window.present_composer()
until(dialog.get_mapped)
settle(0.6)
dialog.close()
settle(0.05)
check('the composer is still on its way out', dialog.get_parent() is not None)
again = window.present_composer()
settle(1)
check('New Post while it closes shows it again',
      again.get_mapped() and window.get_visible_dialog() is again)

window._teardown_session()
window.destroy()
server.disconnect()
if failures:
    print('%d failure(s): %s' % (len(failures), ', '.join(failures)))
    sys.exit(1)
print('all login session checks passed')
