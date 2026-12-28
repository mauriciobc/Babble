#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Every keyring call must reach the same store.

In a Flatpak with the secret portal, libsecret's ``password_*`` calls use
an encrypted file while ``Secret.Service`` still talks to the session bus:
a login written through one is missing from the other. This selects the
file store the way libsecret's own tests do, with no session bus to fall
back on, so a call that bypasses it fails here. It never touches the real
keyring. Exits 77 (skip) when libsecret was built without the file store."""

import os
import sys
import tempfile
import threading
import time

# Never the user's real dconf.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
scratch = tempfile.mkdtemp(prefix='babble-keyring-')
os.environ['SECRET_BACKEND'] = 'file'
os.environ['SECRET_FILE_TEST_PATH'] = os.path.join(scratch, 'test.keyring')
os.environ['SECRET_FILE_TEST_PASSWORD'] = 'test'
os.environ['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=' + os.path.join(
    scratch, 'no-bus')

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))

import gi

gi.require_version('Secret', '1')

from gi.repository import Gio, GLib, Secret

from src import keyringstore

INSTANCE = 'babble-selftest.example'
main_thread = threading.get_ident()
failures = []


def check(name, condition):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s' % name)


def pump_until(condition, limit=10.0):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + limit
    while not condition() and time.monotonic() < deadline:
        if not context.iteration(False):
            time.sleep(0.002)
    return condition()


def answer(start):
    """What *start(callback)* calls back with, or None if it never does."""
    got = []
    start(lambda *args: got.append((args, threading.get_ident())))
    check('the answer waits for the main loop', not got)
    if not pump_until(lambda: got):
        return None
    check('and arrives on the main thread', got[0][1] == main_thread)
    return got[0][0]


def store(kind, value):
    return answer(lambda done: keyringstore.store_secret_async(
        INSTANCE, kind, value, done))


def load(kind):
    return answer(lambda done: keyringstore.load_secret_async(
        INSTANCE, kind, done))


def clear(kind):
    return answer(lambda done: keyringstore.clear_secret_async(
        INSTANCE, kind, done))


try:
    Secret.password_lookup_sync(keyringstore.SECRET_SCHEMA,
                                {'instance': INSTANCE, 'kind': 'probe'}, None)
except GLib.Error as error:
    print('SKIP - libsecret has no file store here: %s' % error.message)
    sys.exit(77)

check('a store reports no error', store('1', 'tökén') == (None,))
check('and the read finds it in the same store', load('1') == ('tökén', None))
check('storing again replaces it', store('1', 'second') == (None,)
      and load('1') == ('second', None))
check('another kind is another secret', load('2') == (None, None))
check('a clear reports no error', clear('1') == (None,))
check('and the secret is gone', load('1') == (None, None))
check('clearing an absent secret is not an error', clear('1') == (None,))

# Every operation stays off the main thread, and a failure reaches the
# caller as the error it was.
threads = []
boom = GLib.Error('locked', 'secret-error', 1)
names = ('password_store_sync', 'password_clear_sync')
real = {name: getattr(Secret, name) for name in names}


def refuse(*_args):
    threads.append(threading.get_ident())
    raise boom


for name in names:
    setattr(Secret, name, refuse)
try:
    refused = [store('1', 'x'), clear('1')]
finally:
    for name in names:
        setattr(Secret, name, real[name])
check('a refused store and clear hand back the error',
      all(r is not None and r[0] is not None and r[0].message == 'locked'
          for r in refused))
check('both ran on a worker thread',
      len(threads) == 2 and main_thread not in threads)

cancelled = Gio.Cancellable()
cancelled.cancel()
result = answer(lambda done: keyringstore.store_secret_async(
    INSTANCE, 'cancelled', 'x', done, cancelled))
check('a cancelled store reports it', result is not None
      and result[0] is not None
      and result[0].matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED))
check('and stores nothing', load('cancelled') == (None, None))

# A login writes its token and its client credentials together. Calls that
# overlap can deadlock libsecret 0.21.8's file store, and calls that wait
# for each other on GLib's own thread pool starve the store's file writes.
COUNT = 60
found = {}


def store_then_load(kind):
    def stored(error):
        if error is not None:
            found[kind] = error.message
            return
        keyringstore.load_secret_async(
            INSTANCE, kind,
            lambda value, error=None: found.update({kind: value}))
    keyringstore.store_secret_async(INSTANCE, kind, kind, stored)


kinds = ['many-%d' % index for index in range(COUNT)]
for kind in kinds:
    store_then_load(kind)
check('overlapping calls all answer',
      pump_until(lambda: len(found) == COUNT, limit=30.0))
check('and each finds the secret it just stored',
      found == {kind: kind for kind in kinds})

if failures:
    print('%d checks failed' % len(failures))
    sys.exit(1)
print('all keyring store checks passed')
