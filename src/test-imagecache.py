# SPDX-License-Identifier: GPL-3.0-or-later
"""The image fetcher's request lifecycle, including the cancel paths.

The behaviour pinned here is a bug that was permanent and invisible.
``_TextureCache.load`` cancels whatever request a picture had in flight
every time that picture is rebound, which a scrolling timeline does
constantly. If the cancellation landed while the worker was decoding,
``mediacache._decode_async`` dropped its callback -- so neither the
success nor the failure path ran, and the URL's key stayed in
``Fetcher._inflight`` for the life of the process.

Every later request for that image then queued a waiter behind a request
that would never answer:

  * the image never appeared again, with no error and nothing logged;
  * no second request was ever made, so it could not recover either;
  * and the waiter list grew with each rebind.

The tests below drive that window deliberately. Decoding is injected, so
a decode can be made slow enough to cancel *inside* rather than racing it,
and it can drop its callback on cancellation exactly as the real one
does -- which is the condition the fetcher has to survive without being
told.

Run directly::

    python3 src/test-imagecache.py

Prints ok - / FAIL - lines and exits non-zero if any failed.
"""

import http.server
import os
# Never the user's real dconf: a test that builds a window restores the
# real stored account.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import gi

gi.require_version('Soup', '3.0')
from gi.repository import Gio, GLib

from src import imagecache

FAILURES = []
PIXEL = b'\x89PNG\r\n\x1a\nnot-really-a-png-but-bytes-are-bytes'


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        print('FAIL - %s%s' % (name, (': ' + detail) if detail else ''))
        FAILURES.append(name)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    served = 0
    missing = set()
    agents = set()

    def log_message(self, *_args):
        pass

    def do_GET(self):
        Handler.served += 1
        Handler.agents.add(self.headers.get('User-Agent') or '')
        if self.path == '/oversize-length':
            body = b'x' * 128
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            # The header alone is enough to reject this response.
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == '/oversize-unknown':
            body = b'x' * 128
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            self.wfile.write(('%x\r\n' % len(body)).encode() + body
                             + b'\r\n0\r\n\r\n')
            return
        if self.path.lstrip('/') in Handler.missing:
            body = b'{"error": "no such thing"}'
            self.send_response(404)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'image/png')
        self.send_header('Content-Length', str(len(PIXEL)))
        self.end_headers()
        self.wfile.write(PIXEL)


def pump(seconds):
    ctx = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not ctx.iteration(False):
            time.sleep(0.002)


def wait_for(predicate, limit=10.0):
    ctx = GLib.MainContext.default()
    end = time.monotonic() + limit
    while time.monotonic() < end and not predicate():
        if not ctx.iteration(False):
            time.sleep(0.002)
    return predicate()


def threaded(worker):
    """A decoder shaped like ``mediacache._decode_async``: it runs on a
    worker thread and delivers its callback on the main context.

    Both halves matter. Without the worker the decode would run inside
    ``_on_loaded``, blocking the main loop, and a cancellation could never
    land *during* it -- the very window these tests exist to hit. Without
    the hop back to the main loop, ``_finish`` would touch the store and
    call waiters off the main thread.
    """
    def decode(data, key, cancellable, done):
        def run():
            def deliver(texture, reason):
                GLib.idle_add(lambda: (done(texture, reason),
                                        GLib.SOURCE_REMOVE)[1])
            worker(data, key, cancellable, deliver)
        threading.Thread(target=run, daemon=True).start()
    return decode


def main():
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = 'http://127.0.0.1:%d/' % server.server_address[1]
    failures = []

    def make(decode, limit=8, max_bytes=None):
        options = {'max_response_bytes': max_bytes} if max_bytes else {}
        return imagecache.Fetcher(
            imagecache.Store(limit), decode,
            on_failure=lambda key, reason: failures.append((key, reason)),
            **options)

    store = imagecache.Store(8, lambda key, value: value,
                             lambda: 10)
    for key, weight in (('a', 4), ('b', 4), ('c', 4)):
        store.put(key, weight)
    check('a budget drops the least recently used past it',
          list(store.keys()) == ['b', 'c'], str(list(store.keys())))
    store.get('b')
    store.put('d', 4)
    check('... in the order of use', list(store.keys()) == ['b', 'd'])
    store.put('e', 99)
    check('... and keeps the newest whatever it weighs',
          list(store.keys()) == ['e'])
    store.clear()
    store.put('f', 8)
    check('a cleared store starts its total again',
          list(store.keys()) == ['f'])

    # --- 1. a cancel during the decode must not strand the key ---------
    entered = threading.Event()
    release = threading.Event()

    def slow_worker(data, key, cancellable, done):
        """Slow, and it drops the callback when cancelled -- the condition
        the fetcher has to survive without being told."""
        entered.set()
        release.wait(10)
        if cancellable is not None and cancellable.is_cancelled():
            return
        done('texture-for-%s' % key, None)

    slow_decode = threaded(slow_worker)
    fetcher = make(slow_decode)
    url = base + 'img/1.png'
    got = []
    cancellable = Gio.Cancellable.new()
    fetcher.fetch(url, lambda t, r: got.append((t, r)),
                  cancellable=cancellable)

    check('the decode started', wait_for(entered.is_set))
    # Wikimedia answers 403 to a request that names no client.
    check('an image request names Babble',
          Handler.agents and all(agent.startswith('Babble/')
                                 for agent in Handler.agents), Handler.agents)
    cancellable.cancel()                  # a rebind, mid-decode
    release.set()
    pump(0.6)

    check('a cancelled decode leaves nothing in flight',
          len(fetcher.inflight()) == 0,
          'still holding %d' % len(fetcher.inflight()))
    check('a cancelled waiter is not called back', got == [])

    # The real test: the image must still be fetchable afterwards.
    Handler.served = 0
    again = []
    fetcher.fetch(url, lambda t, r: again.append((t, r)))
    check('the same image is fetchable again after a cancel',
          wait_for(lambda: bool(again)), 'it stayed unfetchable')
    check('the retry made a real request', Handler.served >= 1,
          'served=%d' % Handler.served)

    # --- 2. one waiter's cancel must not disturb the others -----------
    entered.clear()
    release.clear()
    fetcher = make(slow_decode)
    served_before = Handler.served
    got_a, got_b = [], []
    cancel_a = Gio.Cancellable.new()
    cancel_b = Gio.Cancellable.new()
    fetcher.fetch(base + 'img/2.png', lambda t, r: got_a.append((t, r)),
                  cancellable=cancel_a)
    fetcher.fetch(base + 'img/2.png', lambda t, r: got_b.append((t, r)),
                  cancellable=cancel_b)
    check('both waiters coalesced onto one request', wait_for(entered.is_set))
    served_at_join = Handler.served
    check('the second waiter did not start a second request',
          served_at_join == served_before + 1,
          'served %d -> %d, expected exactly one more'
          % (served_before, served_at_join))
    cancel_a.cancel()
    release.set()
    pump(0.8)

    check('a cancelled waiter is dropped', got_a == [])
    check('the other waiter still gets its texture',
          bool(got_b) and got_b[0][0] is not None,
          'got_b=%r' % (got_b,))
    check('the surviving waiter was not made to re-fetch',
          Handler.served == served_at_join,
          'served=%d, was %d' % (Handler.served, served_at_join))
    check('nothing stranded after a partial cancel',
          len(fetcher.inflight()) == 0)

    # --- 3. a failure is reported once and is not cached -------------
    instant_decode = threaded(
        lambda data, key, cancellable, done: done(None, 'decode refused it'))

    failures.clear()
    fetcher = make(instant_decode)
    got = []
    Handler.missing = {'img/3.png'}
    fetcher.fetch(base + 'img/3.png', lambda t, r: got.append((t, r)))
    fetcher.fetch(base + 'img/3.png', lambda t, r: got.append((t, r)))
    pump(0.5)
    check('a failed fetch tells every waiter', len(got) == 2, 'got=%r' % got)
    check('a failure is reported once, not once per waiter',
          len(failures) == 1, 'failures=%r' % failures)
    check('a failure is not cached', len(fetcher.store) == 0)
    check('a failure leaves nothing in flight', len(fetcher.inflight()) == 0)

    # A cancellation must not be logged as a broken image.
    failures.clear()
    entered.clear()
    release.clear()
    fetcher = make(slow_decode)
    cancellable = Gio.Cancellable.new()
    fetcher.fetch(base + 'img/4.png', lambda t, r: None,
                  cancellable=cancellable)
    wait_for(entered.is_set)
    cancellable.cancel()
    release.set()
    pump(0.6)
    check('a cancellation is not logged as a media failure', failures == [],
          'failures=%r' % failures)

    # --- 4. an already-cancelled waiter is not queued ------------------
    fetcher = make(instant_decode)
    got = []
    dead = Gio.Cancellable.new()
    dead.cancel()
    fetcher.fetch(base + 'img/5.png', lambda t, r: got.append((t, r)),
                  cancellable=dead)
    pump(0.5)
    check('nothing in flight for an already-cancelled waiter',
          len(fetcher.inflight()) == 0, 'inflight=%d'
          % len(fetcher.inflight()))

    # --- 5. response bodies are bounded while streaming -------------
    decoded = []
    never_decode = threaded(
        lambda data, key, cancellable, done:
        (decoded.append(data.get_size()), done('unexpected', None)))
    for path in ('oversize-length', 'oversize-unknown'):
        failures.clear()
        fetcher = make(never_decode, max_bytes=32)
        result = []
        fetcher.fetch(base + path,
                      lambda texture, reason, result=result:
                      result.append((texture, reason))
                      )
        check('%s response is rejected before decoding' % path,
              wait_for(lambda result=result: bool(result))
              and result[0][0] is None
              and 'exceeds 32 bytes' in result[0][1],
              repr(result))
        check('%s leaves no request in flight' % path,
              len(fetcher.inflight()) == 0)
    check('oversized bodies never reach the decoder', decoded == [],
          repr(decoded))

    # --- 6. the store serves a later row without a request ------------

    good_decode = threaded(
        lambda data, key, cancellable, done: done('texture-for-%s' % key,
                                                  None))

    fetcher = make(good_decode)
    first = []
    Handler.served = 0
    fetcher.fetch(base + 'img/6.png', lambda t, r: first.append((t, r)))
    pump(0.4)
    second = []
    fetcher.fetch(base + 'img/6.png', lambda t, r: second.append((t, r)))
    pump(0.2)
    check('the first fetch delivered', bool(first) and first[0][0])
    check('a cached image is served without a request',
          bool(second) and second[0][0] and Handler.served == 1,
          'served=%d' % Handler.served)

    # --- 7. get_message only builds Soup for http(s) ------------------
    msg = imagecache.get_message('GET', 'https://example.test/img.png')
    check('get_message accepts https', msg is not None)
    check('get_message refuses file://',
          imagecache.get_message('GET', 'file:///etc/passwd') is None)
    check('get_message refuses javascript:',
          imagecache.get_message('GET', 'javascript:alert(1)') is None)
    check('get_message refuses ftp://',
          imagecache.get_message('GET', 'ftp://example.test/img.png') is None)
    check('get_message refuses data:',
          imagecache.get_message(
              'GET', 'data:image/png;base64,AAAA') is None)
    check('get_message refuses a malformed https URL',
          imagecache.get_message('GET', 'https://[oops') is None)

    server.shutdown()
    if FAILURES:
        print('\n%d failure(s): %s' % (len(FAILURES), ', '.join(FAILURES)))
        return 1
    print('\nall imagecache tests passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
