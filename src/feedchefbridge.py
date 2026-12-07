# SPDX-License-Identifier: GPL-3.0-or-later
"""Main-thread API adapters that build a FeedEngine for a Babble session."""

from __future__ import annotations

import threading
import time

from gi.repository import Gio, GLib

from . import appsettings
from .api import accounts as api_accounts
from .api import core as api_core
from .api import search as api_search
from .api import tags as api_tags
from .api import timelines as api_timelines
from .api import trends as api_trends
from .feedchef.engine import FeedEngine
from .feedchef.kitchen import ServerTrendContext


_SLICE = 0.1


def _wait(start, finish, client, timeout=60, cancelled=None):
    """Run a Gio.Task start/finish pair and wait.

    On the main thread, pump the default context (tests / sync callers).
    On a worker, schedule the start with ``idle_add`` and wait on an Event
    so the UI thread alone iterates the default MainContext.

    *start* is given a ``Gio.Cancellable`` as ``cancellable=``; *cancelled*
    is a zero-argument callable asked in short slices, so a page close or
    quit ends the wait at once even when the transport never answers. A
    kickoff that raises ends the wait with that error instead of leaving it
    to the deadline (finding F6a, #167).
    """
    box = {'done': False, 'value': None, 'error': None, 'abandoned': False,
           'ran': False}
    done = threading.Event()
    cancellable = Gio.Cancellable()

    def callback(_source, result, *_user_data):
        try:
            box['value'] = finish(client, result)
        except Exception as error:
            box['error'] = error
        box['done'] = True
        done.set()

    def kickoff():
        box['ran'] = True
        if box['abandoned']:
            return GLib.SOURCE_REMOVE
        # A start that raises (a path segment the API layer refuses) must
        # end the wait with that error, not leave it to the deadline.
        try:
            start(client, callback=callback, cancellable=cancellable)
        except Exception as error:
            box['error'] = error
            box['done'] = True
            done.set()
        return GLib.SOURCE_REMOVE

    main = threading.current_thread() is threading.main_thread()
    if main:
        kickoff()
        context = GLib.MainContext.default()
        expired = []
        # A real deadline: iteration(True) blocks while nothing is pending,
        # so counting iterations is no time limit.
        guard = GLib.timeout_add(int(timeout * 1000),
                                 lambda: expired.append(True) or False)
        while not box['done'] and not expired:
            if cancelled is not None and cancelled():
                expired.append(True)
                break
            context.iteration(True)
        if not expired:
            GLib.source_remove(guard)
        else:
            cancellable.cancel()
    else:
        source_id = GLib.idle_add(kickoff)
        end = time.monotonic() + timeout
        while not done.wait(_SLICE):
            if cancelled is not None and cancelled():
                _abandon(box, cancellable, source_id)
                raise InterruptedError('cancelled')
            if time.monotonic() >= end:
                _abandon(box, cancellable, source_id)
                raise TimeoutError('feedchef API wait timed out')
    if not box['done']:
        raise TimeoutError('feedchef API wait timed out')
    if box['error'] is not None:
        raise box['error']
    return box['value']


def _abandon(box, cancellable, source_id):
    """Give up a wait from a worker: the kickoff does not start if it has
    not (its source goes), and a request that did start is cancelled on
    the main loop, where its Gio.Task lives."""
    box['abandoned'] = True
    if not box['ran']:
        source = GLib.MainContext.default().find_source_by_id(source_id)
        if source is not None:
            source.destroy()

    def cancel():
        cancellable.cancel()
        return GLib.SOURCE_REMOVE

    GLib.idle_add(cancel)


def _params(max_id, count, min_id=None):
    """The paging params of one timeline read.

    *max_id* asks for an older page, *min_id* for posts newer than it (a
    refresh delta), and the API takes one direction at a time: asking
    for both is a caller's bug, not a request to send.
    """
    if min_id is not None and max_id is not None:
        raise ValueError('min_id and max_id are mutually exclusive')
    params = {'limit': str(count)}
    if max_id:
        params['max_id'] = max_id
    if min_id:
        params['min_id'] = min_id
    return params


def _call(fn, finish, client, *args, cancelled=None, timeout=60, **kwargs):
    """``_wait`` for the api accessor *fn*, with its arguments after the
    client; *cancelled* and *timeout* end the wait early (see ``_wait``)."""
    def start(c, callback=None, cancellable=None):
        return fn(c, *args, callback=callback, cancellable=cancellable,
                  **kwargs)

    return _wait(start, finish, client, timeout=timeout, cancelled=cancelled)


def _as_list(data):
    return data if isinstance(data, list) else []


def fetch_scope_for(client, scope, list_id, max_id, count, min_id=None,
                    cancelled=None, timeout=60):
    """One page of the recipe's scope.

    *min_id* is the refresh delta: the posts newer than the last scope
    high-water mark. *max_id* is the older-page cursor; the two are never
    sent together (``_params`` refuses it).
    """
    params = _params(max_id, count, min_id)
    if scope == 'list' and list_id:
        data = _call(api_timelines.list_async, api_timelines.list_finish,
                     client, list_id, params=params, cancelled=cancelled,
                     timeout=timeout)
    elif scope in ('local', 'federated'):
        if scope == 'local':
            params['local'] = 'true'
        data = _call(api_timelines.public_async, api_timelines.public_finish,
                     client, params=params, cancelled=cancelled,
                     timeout=timeout)
    else:
        data = _call(api_timelines.home_async, api_timelines.home_finish,
                     client, params=params, cancelled=cancelled,
                     timeout=timeout)
    return _as_list(data)


def app_version() -> str:
    """The version the launcher set on the package ("dev" when it did
    not: imported by a test or run from the source tree)."""
    from . import VERSION
    return 'dev' if VERSION in ('', '0.0.0') else str(VERSION)


def make_engine(client, account_key, account_id, recipe,
                audit=True) -> FeedEngine:
    """The engine of one view. *audit* False for a view nobody should be
    able to read the choices of later (the unsaved preview)."""
    scope = recipe.pantry.scope
    list_id = recipe.pantry.list_id
    # The engine is built below; the fetches close over this holder so they
    # can ask its thread-bound cancel and its shutdown flag.
    holder = []

    def current_cancel():
        """The cancel test of the fetch running on this thread (the
        engine's own when nothing is bound)."""
        engine = holder[0] if holder else None
        if engine is None:
            return None
        return engine.fetch_cancel().is_set

    def shutting_down():
        engine = holder[0] if holder else None
        return engine is not None and engine.shut_down.is_set()

    def fetch_scope(max_id, count):
        return fetch_scope_for(client, scope, list_id, max_id, count,
                               cancelled=current_cancel())

    def fetch_newer_scope(min_id, count):
        return fetch_scope_for(client, scope, list_id, None, count,
                               min_id=min_id, cancelled=current_cancel())

    def fetch_hashtag(tag, count):
        return _as_list(_call(
            api_timelines.tag_async, api_timelines.tag_finish, client, tag,
            params=_params(None, count), cancelled=current_cancel()))

    def fetch_newer_hashtag(tag, min_id, count):
        return _as_list(_call(
            api_timelines.tag_async, api_timelines.tag_finish, client, tag,
            params=_params(None, count, min_id),
            cancelled=current_cancel()))

    def search_statuses(query, timeout=None):
        """*timeout*: what is left of the pantry's budget."""
        def finish(c, result):
            payload = api_search.search_finish(c, result)
            if isinstance(payload, dict):
                return payload.get('statuses') or []
            return []

        return _call(api_search.search_async, finish, client, query,
                     type='statuses', limit=20,
                     cancelled=current_cancel(),
                     timeout=60 if timeout is None else max(0.05, timeout))

    def fetch_trends():
        tags, ids = {}, {}
        failures = 0
        for fn, finish, key, fold, out in (
                (api_tags.trending_async, api_core.finish, 'name',
                 str.lower, tags),
                (api_trends.statuses_async, api_trends.statuses_finish, 'id',
                 str, ids)):
            try:
                for item in _call(fn, finish, client,
                                  params={'limit': '20'},
                                  cancelled=shutting_down) or []:
                    value = fold(str((item or {}).get(key) or ''))
                    if value:
                        out[value] = 1.0
            except Exception:
                failures += 1
        if failures == 2:
            # Both endpoints failed: that is a failure, not "nothing is
            # trending". Raising lets the engine's trends path apply
            # its cooldown and the cook record a soft failure, instead
            # of caching an empty context as a successful fetch.
            raise RuntimeError('trends unavailable')
        # One endpoint failed: return what answered, flagged partial —
        # the engine uses it for this cook but does not cache it as a
        # success, and the cook records a trends soft failure.
        return ServerTrendContext(trending_hashtags=tags,
                                  trending_status_ids=set(ids),
                                  partial=bool(failures))

    def fetch_account_following(target_id, max_id):
        params = {'limit': '80'}
        if max_id:
            params['max_id'] = max_id

        def finish(c, result):
            # One decode: a Gio.Task result can be propagated only once, so
            # a second finish after a failed one would hit a consumed task.
            data, next_params, _prev = api_core.finish_paged(c, result)
            next_max = None
            if isinstance(next_params, dict):
                next_max = next_params.get('max_id')
            return data or [], next_max

        return _call(api_accounts.following_async, finish, client,
                     target_id, params=params,
                     cancelled=shutting_down)

    def fetch_following_page(max_id):
        return fetch_account_following(account_id, max_id)

    engine = FeedEngine(
        account_key=account_key,
        self_account_id=account_id,
        fetch_scope=fetch_scope,
        fetch_hashtag=fetch_hashtag,
        fetch_newer_scope=fetch_newer_scope,
        fetch_newer_hashtag=fetch_newer_hashtag,
        search_statuses=search_statuses,
        fetch_trends=fetch_trends,
        fetch_following_page=fetch_following_page,
        fetch_account_following=fetch_account_following,
        ui_idle=lambda cb: GLib.idle_add(cb),
        native_bluesky=lambda: appsettings.settings().get_boolean(
            'bluesky-native'),
        app_version=app_version(),
    )
    holder.append(engine)
    engine.audit = audit
    # A view with no audit leaves no decision log either.
    engine.persist_log = audit
    return engine
