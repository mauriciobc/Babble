#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The transport side of a Feed Chef refresh.

No display and no network. One pull closes a 100-post ``min_id`` gap (and a
page cap records a truncation that the next pull continues without
skipping); a hanging local transport is given a ``Gio.Cancellable`` and
ends on cancel, at the pantry deadline, or at quit; a refused kickoff ends
the wait at once; and More Like This runs inside the pantry budget, is not
cached when cut, and its cache is account-scoped.
"""

import os
import subprocess
import sys
import tempfile
import threading
import time

# Never the user's real dconf, data or state.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures, pump_until  # noqa: E402

from gi.repository import GLib  # noqa: E402

from src import feedchefbridge, postcache  # noqa: E402
from src.feedchef import candidates as candmod  # noqa: E402
from src.feedchef import decisionlog, network_reach  # noqa: E402
from src.feedchef import pantry as pantrymod  # noqa: E402
from src.feedchef import refresh as refreshmod  # noqa: E402
from src.feedchef.engine import FeedEngine  # noqa: E402
from src.feedchef.recipe import default_recipe  # noqa: E402

_TMP = tempfile.TemporaryDirectory()
decisionlog.set_root(os.path.join(_TMP.name, 'logs'))
network_reach.set_root(os.path.join(_TMP.name, 'reach'))
postcache.set_root(os.path.join(_TMP.name, 'posts'))

NOW = '2026-01-01T00:00:00.000Z'


def post(number, *, content='post', author=None, fav=0):
    number = int(number)
    return {'id': str(number), 'created_at': NOW,
            'content': '<p>%s %d</p>' % (content, number),
            'sensitive': False, 'favourites_count': fav,
            'reblogs_count': 0, 'replies_count': 0, 'favourited': False,
            'reblogged': False, 'bookmarked': False, 'visibility': 'public',
            'account': {'id': author or 'a%d' % number,
                        'acct': author or 'a%d' % number,
                        'url': 'https://ex.test/@a%d' % number},
            'tags': [], 'media_attachments': []}


def text_id(status):
    return str(status.get('id') or '')


recipe = default_recipe('Transport')

# --- WP3: the quit child (before the checks: it only measures the exit) ----

if '--quit-child' in sys.argv:
    class NeverAnswers:
        instance = 'https://example.org'
        token = None
        instance_info = None

        def __init__(self):
            self.seen = []

        def rate_limited(self):
            return False

        def request_async(self, method, path, params=None, callback=None,
                          cancellable=None, **_kwargs):
            self.seen.append(1)            # never answers

        def request_finish(self, result):
            return result

    child_recipe = default_recipe('Quit')
    hung = NeverAnswers()
    feedchefbridge._wait.__defaults__ = (5,)
    child_engine = feedchefbridge.make_engine(
        hung, 'acct#quit', 'me', child_recipe, audit=False)
    child_pool = candmod.CandidatePool()
    child_pool.extend([post(1)], 'scope')
    child_engine.refresh_candidates(
        child_recipe, candidates=child_pool, visible_ids={'1'},
        newest_scope_id='1', count=40)
    pump_until(lambda: bool(hung.seen), seconds=5)
    child_engine.shutdown()
    sys.exit(0)



# --- WP3: one pull closes a long min_id gap -------------------------------


class GapClient:
    """Mastodon's min_id: the OLDEST page above the cursor, reversed."""

    instance = 'https://example.org'
    token = None
    instance_info = None

    def __init__(self, posts):
        self.posts = list(posts)
        self.calls = []

    def rate_limited(self):
        return False

    def request_async(self, method, path, params=None, callback=None,
                      cancellable=None, **_kwargs):
        self.calls.append(dict(params or {}))
        params = dict(params or {})
        limit = int(params.get('limit', 20))
        if 'min_id' in params:
            above = [status for status in self.posts
                     if int(status['id']) > int(params['min_id'])]
            page = above[:limit][::-1]
        else:
            page = self.posts[-limit:][::-1]
        callback(self, page)

    def request_finish(self, result):
        return result


def pull_async(engine, pool, **kwargs):
    """Run a refresh on the engine worker while the main loop turns: the
    bridge's fetches are scheduled on the default context."""
    out = {}

    def done(result):
        out.setdefault('r', result)

    def failed(error):
        out.setdefault('e', error)

    engine.refresh_candidates(recipe, candidates=pool, count=40,
                              on_done=done, on_error=failed, **kwargs)
    pump_until(lambda: bool(out), seconds=60)
    if 'e' in out:
        raise out['e']
    return out['r']


gap = GapClient([post(number) for number in range(101, 201)])
engine = feedchefbridge.make_engine(gap, 'acct#gap', 'me', recipe,
                                    audit=False)
pool = candmod.CandidatePool()
pool.extend([post(number) for number in range(1, 101)], 'scope')
pull = pull_async(
    engine, pool, visible_ids={str(number) for number in range(81, 101)},
    newest_scope_id='100', cursor='1', has_more=True)
shown = {int(text_id(status)) for status in pull.result.items}
check('one pull reaches the newest post of a 100-post gap (200 in: %s)'
      % (200 in shown), 200 in shown)
check('a 100-post gap is fully fetched in one pull (missing %d)'
      % len([number for number in range(101, 201) if number not in shown]),
      all(number in shown for number in range(101, 201)))
check('the newer-than mark is the newest of the gap (%r)'
      % pull.newest_scope_id, pull.newest_scope_id == '200')
check('the pull used several min_id pages (%d requests)'
      % len([call for call in gap.calls if 'min_id' in call]),
      len([call for call in gap.calls if 'min_id' in call]) >= 3)
engine.shutdown()

# A page cap stops the loop with the progress recorded, and the next pull
# continues from there without skipping.
SCOPE_CAP = getattr(refreshmod, 'SCOPE_PAGE_CAP', None)
if SCOPE_CAP is None:
    check('the refresh declares a scope page cap', False)
else:
    saved_cap = refreshmod.SCOPE_PAGE_CAP
    refreshmod.SCOPE_PAGE_CAP = 2
    gap = GapClient([post(number) for number in range(101, 201)])
    engine = feedchefbridge.make_engine(gap, 'acct#gap2', 'me', recipe,
                                        audit=False)
    pool = candmod.CandidatePool()
    pool.extend([post(number) for number in range(1, 101)], 'scope')
    first = pull_async(engine, pool, visible_ids={'100'},
                       newest_scope_id='100', cursor='1', has_more=True)
    check('a page-capped pull records its pages and truncation (%r)'
          % ({key: first.deltas.get(key) for key in
              ('scope_pages', 'scope_truncated')},),
          first.deltas.get('scope_pages') == 2
          and first.deltas.get('scope_truncated') == 1
          and first.newest_scope_id == '180')
    refreshmod.SCOPE_PAGE_CAP = saved_cap
    second = pull_async(
        engine, first.candidates, visible_ids={'100'},
        newest_scope_id=first.newest_scope_id, cursor='1', has_more=True)
    shown = {int(text_id(status)) for status in second.result.items}
    check('the continuation reaches 200 without skipping 181..200 (%s)'
          % sorted(number for number in range(100, 201)
                   if number not in shown)[:5],
          all(number in shown for number in range(101, 201)))
    engine.shutdown()


# --- WP3: a hanging transport takes a cancellable and ends on cancel ------


class Hung:
    instance = 'https://example.org'
    token = None
    instance_info = None

    def __init__(self):
        self.seen = []

    def rate_limited(self):
        return False

    def request_async(self, method, path, params=None, callback=None,
                      cancellable=None, **_kwargs):
        self.seen.append(cancellable)       # never answers

    def request_finish(self, result):
        return result


hung = Hung()
saved_defaults = feedchefbridge._wait.__defaults__
feedchefbridge._wait.__defaults__ = (3,)
try:
    engine = feedchefbridge.make_engine(hung, 'acct#hung', 'me', recipe,
                                        audit=False)
    pool = candmod.CandidatePool()
    pool.extend([post(1)], 'scope')
    engine.refresh_candidates(recipe, candidates=pool, visible_ids={'1'},
                              newest_scope_id='1', count=40)
    pump_until(lambda: bool(hung.seen), seconds=5)
    check('the scope request carries a Gio.Cancellable (%r)'
          % (hung.seen[0] if hung.seen else None,),
          bool(hung.seen) and hung.seen[0] is not None)
    cancelled_at = time.monotonic()
    engine.cancel()
    worker_gone = pump_until(
        lambda: not any('feedchef-refresh' in thread.name
                        for thread in threading.enumerate()),
        seconds=10)
    took = time.monotonic() - cancelled_at
    print('cancel: the refresh worker ended after %.2f s' % took)
    check('cancelling a refresh ends its hung fetch in under 1 s (%.2f s)'
          % took, worker_gone and took < 1.0)
    engine.shutdown()
finally:
    feedchefbridge._wait.__defaults__ = saved_defaults


# --- WP3: a hung scope page ends at the pantry deadline -------------------


hung_page = Hung()
engine = feedchefbridge.make_engine(hung_page, 'acct#deadline', 'me',
                                    recipe, audit=False)
engine.pantry_timeout_base = 0.5
engine.pantry_timeout_per_tag = 0.0
pool = candmod.CandidatePool()
pool.extend([post(1)], 'scope')
seen = {}
started = time.monotonic()
engine.refresh_candidates(recipe, candidates=pool, visible_ids={'1'},
                          newest_scope_id='1', count=40,
                          on_done=lambda result: seen.setdefault('r',
                                                                 result),
                          on_error=lambda error: seen.setdefault('e', error))
pump_until(lambda: bool(seen), seconds=10)
took = time.monotonic() - started
thread_gone = pump_until(
    lambda: not any('feedchef-refresh' in thread.name
                    for thread in threading.enumerate()), seconds=3)
print('deadline: a hung page ended the refresh after %.2f s' % took)
check('a hung scope page ends at the pantry deadline, and its request too '
      '(%.2f s, thread gone=%s)' % (took, thread_gone),
      'r' in seen and took < 1.0 and thread_gone)
check('a deadline-cut delta records its truncation (%r)'
      % (seen.get('r').deltas if seen.get('r') else None,),
      'r' in seen and seen['r'].deltas.get('scope_truncated') == 1)
engine.shutdown()


# --- WP3 (#167): a kickoff failure ends the wait, not the deadline --------


class Refused:
    instance = 'https://example.org'
    token = None
    instance_info = None

    def rate_limited(self):
        return False

    def request_async(self, method, path, params=None, callback=None,
                      cancellable=None, **_kwargs):
        raise ValueError('a path segment the API layer refuses')

    def request_finish(self, result):
        return result


feedchefbridge._wait.__defaults__ = (3,)
try:
    engine = feedchefbridge.make_engine(Refused(), 'acct#refused', 'me',
                                        recipe, audit=False)
    pool = candmod.CandidatePool()
    pool.extend([post(1)], 'scope')
    seen = {}
    started = time.monotonic()
    engine.refresh_candidates(recipe, candidates=pool, visible_ids={'1'},
                              newest_scope_id='1', count=40,
                              on_error=lambda error: seen.setdefault('e',
                                                                    error))
    pump_until(lambda: bool(seen), seconds=5)
    took = time.monotonic() - started
    print('kickoff: the refused request ended after %.2f s' % took)
    check('a refused request ends the wait at once (%.2f s, not the 3 s '
          'deadline)' % took, bool(seen) and took < 1.0)
    engine.shutdown()
finally:
    feedchefbridge._wait.__defaults__ = saved_defaults


# --- WP3: the process exits at once after engine.shutdown() ----------------

started = time.monotonic()
child = subprocess.run(
    [sys.executable, os.path.abspath(__file__), '--quit-child'],
    capture_output=True, text=True, timeout=60,
    env=dict(os.environ))
took = time.monotonic() - started
print('quit: the child process exited after %.2f s (rc=%d)'
      % (took, child.returncode))
check('engine.shutdown() lets the process exit in under 1.5 s (%.2f s)'
      % took, child.returncode == 0 and took < 1.5)


# --- WP3: More Like This runs inside the pantry budget ---------------------


def slow_search(query):
    time.sleep(3.0)
    return []


recipe_mlt = default_recipe('MLT')
recipe_mlt.kitchen.active_focus_keywords = ['coffee']
pantrymod._mlt_cache.clear()
engine = FeedEngine(account_key='acct#mlt', self_account_id='me',
                    fetch_scope=lambda max_id, count: [post(1)],
                    fetch_newer_scope=lambda min_id, count: [],
                    search_statuses=slow_search,
                    ui_idle=lambda callback: GLib.idle_add(callback))
engine.audit = False
engine.persist_log = False
engine.pantry_timeout_base = 0.5
engine.pantry_timeout_per_tag = 0.0
pool = candmod.CandidatePool()
pool.extend([post(1)], 'scope')
seen = {}
started = time.monotonic()
engine.refresh_candidates(recipe_mlt, candidates=pool, visible_ids={'1'},
                          newest_scope_id='1', count=40,
                          on_done=lambda result: seen.setdefault('r',
                                                                 result),
                          on_error=lambda error: seen.setdefault('e', error))
pump_until(lambda: bool(seen), seconds=10)
took = time.monotonic() - started
print('mlt: a 0.5 s pantry budget ended the refresh after %.2f s' % took)
check('a 0.5 s pantry budget ends the refresh in under 1 s (%.2f s)'
      % took, bool(seen) and took < 1.0)
check('a deadline-cut search leaves no cache entry for its account (%r)'
      % sorted(pantrymod._mlt_cache), pantrymod._mlt_cache == {})
engine.shutdown()

# A cut search is not cached, and the cache is account-scoped.
pantrymod._mlt_cache.clear()
calls = []


def fast_search(query):
    calls.append(query)
    return [post(9, content=query)]


try:
    pantrymod.fetch_more_like_this(recipe_mlt, fast_search, scope='acct#a')
    pantrymod.fetch_more_like_this(recipe_mlt, fast_search, scope='acct#b')
    scoped = True
except TypeError:
    scoped = False
check('the More Like This cache is account-scoped (searches %d)'
      % len(calls), scoped and len(calls) == 2
      and calls == ['coffee', 'coffee'])

pantrymod._mlt_cache.clear()
calls.clear()
expired = []
try:
    pantrymod.fetch_more_like_this(
        recipe_mlt, slow_search, scope='acct#a', deadline=time.monotonic(),
        expired=expired)
    pantrymod.fetch_more_like_this(recipe_mlt, fast_search, scope='acct#a')
    cut_supported = True
except TypeError:
    cut_supported = False
check('a cut More Like This answer is not cached (expired=%r, callers %d)'
      % (expired, len(calls)), cut_supported and expired
      and calls == ['coffee'])

# A search the bridge interrupted at the pantry deadline raises
# InterruptedError; it is a cut, not a completed empty answer, and must not
# poison the account's cache.
pantrymod._mlt_cache.clear()


def interrupted(query):
    raise InterruptedError('the pantry deadline ended the search')


pantrymod.fetch_more_like_this(recipe_mlt, interrupted, scope='acct#cut')
check('an interrupted search caches nothing (%r)'
      % sorted(pantrymod._mlt_cache), pantrymod._mlt_cache == {})

# A completed answer still caches, and the next cook reads it.
pantrymod._mlt_cache.clear()
calls.clear()
first = pantrymod.fetch_more_like_this(
    recipe_mlt, fast_search, scope='acct#done')
second = pantrymod.fetch_more_like_this(
    recipe_mlt, fast_search, scope='acct#done')
check('a completed More Like This answer is still cached (searches %d)'
      % len(calls), len(calls) == 1 and first == second
      and any(key.startswith('acct#done')
              for key in pantrymod._mlt_cache))


sys.exit(1 if failures else 0)
