#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The bridge's lifecycle: waits that end, and requests that go with them.

No display and no network. A cancelled worker wait ends within a slice and
never runs a kickoff that was still queued; a request already sent is
cancelled through its ``Gio.Cancellable`` on cancel or on timeout; a path
the API layer refuses fails the fetch at once, on the worker and on the
main thread; and a wait that blocks is cut by the pantry's search budget
and released by the engine's shutdown for the trends.

Split out of ``feedchef pipeline``, where these lifecycle regressions
shared a file with the diet, kitchen, pantry, storage and wire tests. Each
script holds one scenario now, and both stay under the 800-line limit.
"""

import os
import sys
import threading
import time

# Never the user's real dconf, data or state.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import bootstrap, check, failures  # noqa: E402

from gi.repository import GLib  # noqa: E402

from src import feedchefbridge  # noqa: E402
from src.feedchef import decisionlog, network_reach  # noqa: E402
from src.feedchef.recipe import (  # noqa: E402
    normalize_hashtags, recipe_from_dict,
)

# Every engine below logs: keep it out of the reader's real state folders,
# for the whole run. `bootstrap` points the XDG folders at a temporary
# tree; the explicit roots keep the logs and the reach data inside it even
# when the script is run by hand.
_TMP = bootstrap('babble-feedchef-bridge-', display=False)
decisionlog.set_root(os.path.join(_TMP, 'logs'))
network_reach.set_root(os.path.join(_TMP, 'reach'))


def echo_finish(client, result):
    return result


# --- a cancelled wait ends within a slice, and its request goes with it ---
# The main loop is not iterated until the worker has answered, so the
# kickoff is still queued when the cancel comes: it must never run.

started = []
seen_cancellables = []


def silent_start(client, callback=None, cancellable=None):
    started.append(client)
    seen_cancellables.append(cancellable)


def cancelled_wait(flag, outcome, timeout=30):
    began = time.monotonic()
    try:
        feedchefbridge._wait(silent_start, echo_finish, 'queued',
                             timeout=timeout, cancelled=flag.is_set)
    except Exception as error:
        outcome['error'] = error
    outcome['took'] = time.monotonic() - began


flag = threading.Event()
outcome = {}
waiter = threading.Thread(target=cancelled_wait, args=(flag, outcome))
waiter.start()
time.sleep(0.15)
flag.set()
waiter.join(2)
GLib.MainContext.default().iteration(False)
GLib.MainContext.default().iteration(False)
check('bridge: a cancel ends the worker wait within a slice (%.2fs)'
      % outcome.get('took', 99),
      isinstance(outcome.get('error'), InterruptedError)
      and outcome['took'] < 0.35)
check('bridge: the queued kickoff never runs after a cancel', not started)

# A request that did start is cancelled through its Gio.Cancellable, from
# the main loop, when the wait is cancelled or runs out.
for label in ('cancel', 'timeout'):
    started.clear()
    seen_cancellables.clear()
    flag = threading.Event()
    outcome = {}
    waiter = threading.Thread(
        target=cancelled_wait, args=(flag, outcome),
        kwargs={'timeout': 0.3} if label == 'timeout' else {})
    waiter.start()
    deadline = time.monotonic() + 2
    while not started and time.monotonic() < deadline:
        GLib.MainContext.default().iteration(False)
        time.sleep(0.01)
    if label == 'cancel':
        flag.set()
    waiter.join(2)
    for _ in range(5):
        GLib.MainContext.default().iteration(False)
    check('bridge: a %s cancels the request that was sent' % label,
          len(seen_cancellables) == 1
          and seen_cancellables[0].is_cancelled()
          and isinstance(outcome.get('error'), (
              InterruptedError, TimeoutError)))

# --- a path segment the API layer refuses fails the fetch at once ---
# The start raising used to be swallowed by the idle callback, and the
# worker waited out the whole deadline ("the posts did not load in time").


class NeverSent:
    def request_async(self, *_args, **_kwargs):
        raise AssertionError('a refused segment must not be sent')


refused_recipe = recipe_from_dict({
    'id': 'r', 'meta': {'name': 'x'},
    'pantry': {'scope': 'list', 'list_id': '..'}, 'diet': {}, 'kitchen': {}})
refused_engine = feedchefbridge.make_engine(
    NeverSent(), 'a#refused', '1', refused_recipe)
refused = {}


def refused_worker():
    began = time.monotonic()
    for name, call in (
            ('hashtag', lambda: refused_engine.fetch_hashtag('..', 5)),
            ('list', lambda: refused_engine.fetch_scope(None, 5))):
        try:
            call()
            refused[name] = (None, time.monotonic() - began)
        except Exception as error:
            refused[name] = (error, time.monotonic() - began)


refused_loop = GLib.MainLoop()
refused_thread = threading.Thread(target=refused_worker)
refused_thread.start()
GLib.timeout_add(50, lambda: (refused_thread.is_alive()
                              or refused_loop.quit()) and True)
GLib.timeout_add(8000, lambda: refused_loop.quit() or False)
refused_loop.run()
refused_thread.join(1)
for refused_name in ('hashtag', 'list'):
    refused_error, refused_secs = refused.get(refused_name, (None, 99))
    check('bridge: a refused %s segment fails fast with its own error '
          '(%r, %.1fs)' % (refused_name, refused_error, refused_secs),
          isinstance(refused_error, ValueError) and refused_secs < 5)
try:
    feedchefbridge._wait(
        lambda c, callback=None, cancellable=None: 1 / 0, echo_finish, 'c',
        timeout=5)
    check('bridge: a start that raises on the main thread raises', False)
except ZeroDivisionError:
    check('bridge: a start that raises on the main thread raises', True)

# --- waits that block are bounded: a search by the pantry's budget, the
# trends by the engine's shutdown ---


class Silent:
    """A client that takes every request and never answers."""

    def request_async(self, *_args, **_kwargs):
        return None


silent_engine = feedchefbridge.make_engine(
    Silent(), 'a#silent', '1', refused_recipe)
silent = {}


def run_on_worker(name, call):
    def work():
        began = time.monotonic()
        try:
            call()
            silent[name] = (None, time.monotonic() - began)
        except Exception as error:
            silent[name] = (error, time.monotonic() - began)
    # Daemon: when a blocked wait is *not* released (the regression this
    # block exists for), the check below must report the failure and the
    # script must exit 1, not hang at interpreter teardown on the worker.
    return threading.Thread(target=work, daemon=True)


def drive(threads, seconds=8):
    for thread in threads:
        thread.start()
    loop = GLib.MainLoop()
    GLib.timeout_add(50, lambda: (any(t.is_alive() for t in threads)
                                  or loop.quit()) and True)
    GLib.timeout_add(int(seconds * 1000), lambda: loop.quit() or False)
    loop.run()
    for thread in threads:
        thread.join(1)


# The shutdown is set after the trends wait started, as a quit would.
quitting_engine = feedchefbridge.make_engine(
    Silent(), 'a#quitting', '1', refused_recipe)
trend_wait = run_on_worker('trends', quitting_engine.fetch_trends)
timers = [threading.Timer(0.3, quitting_engine.shutdown)]
timers[0].start()
drive([run_on_worker('search', lambda: silent_engine.search_statuses(
    'tea', timeout=0.4)), trend_wait])
timers[0].join(1)
search_error, search_secs = silent.get('search', (None, 99))
check('bridge: a search is cut at the budget it is given (%r, %.2fs)'
      % (search_error, search_secs),
      isinstance(search_error, TimeoutError) and 0.3 < search_secs < 1.5)
check('bridge: shutting the engine down releases a blocked trends wait '
      '(%.2fs)' % silent.get('trends', (None, 99))[1],
      silent.get('trends', (None, 99))[1] < 2.0)

check('hashtags "." and ".." are dropped on import',
      normalize_hashtags(['#..', '.', ' Tea ', '']) == ['tea'])

sys.exit(1 if failures else 0)
