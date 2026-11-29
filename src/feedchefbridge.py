# SPDX-License-Identifier: GPL-3.0-or-later
"""Main-thread API adapters that build a FeedEngine for a Babble session."""

from __future__ import annotations

import threading

from gi.repository import Gio, GLib

from . import appsettings
from .capabilities import MULTIPLE_STATUSES_API_VERSION
from .api import accounts as api_accounts
from .api import core as api_core
from .api import search as api_search
from .api import statuses as api_statuses
from .api import tags as api_tags
from .api import timelines as api_timelines
from .api import trends as api_trends
from .feedchef.engine import FeedEngine
from .feedchef.kitchen import ServerTrendContext


def _wait(start, finish, client, timeout=60, stop=None, cancellable=None):
    """Run a Gio.Task start/finish pair and wait.

    On the main thread, pump the default context (tests / sync callers).
    On a worker, schedule the start with ``idle_add`` and wait on an Event
    so the UI thread alone iterates the default MainContext. *stop* (an
    Event, worker only): when it is set, or the wait times out, the request
    is cancelled through *cancellable* instead of lingering.
    """
    box = {'done': False, 'value': None, 'error': None}
    done = threading.Event()

    def callback(_source, result, *_user_data):
        try:
            box['value'] = finish(client, result)
        except Exception as error:
            box['error'] = error
        box['done'] = True
        done.set()

    def kickoff():
        start(client, callback=callback)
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
            context.iteration(True)
        if not expired:
            GLib.source_remove(guard)
    else:
        GLib.idle_add(kickoff)
        if stop is None:
            finished = done.wait(timeout)
        else:
            waited = 0.0
            while not (finished := done.wait(0.1)):
                waited += 0.1
                if stop.is_set() or waited >= timeout:
                    break
        if not finished:
            if cancellable is not None:
                cancellable.cancel()
            raise TimeoutError('feedchef API wait timed out')
    if not box['done']:
        raise TimeoutError('feedchef API wait timed out')
    if box['error'] is not None:
        raise box['error']
    return box['value']


def _params(max_id, count):
    params = {'limit': str(count)}
    if max_id:
        params['max_id'] = max_id
    return params


def _call(fn, finish, client, *args, stop=None, timeout=60, **kwargs):
    """``_wait`` for the api accessor *fn*, with its arguments after the
    client. With *stop* (an Event) the request carries a Gio.Cancellable
    that the event, or the timeout, cancels."""
    cancellable = Gio.Cancellable() if stop is not None else None
    if cancellable is not None:
        kwargs['cancellable'] = cancellable
    return _wait(lambda c, callback=None: fn(c, *args, callback=callback,
                                             **kwargs), finish, client,
                 timeout=timeout, stop=stop, cancellable=cancellable)


def _as_list(data):
    return data if isinstance(data, list) else []


def fetch_scope_for(client, scope, list_id, max_id, count):
    params = _params(max_id, count)
    if scope == 'list' and list_id:
        data = _call(api_timelines.list_async, api_timelines.list_finish,
                     client, list_id, params=params)
    elif scope in ('local', 'federated'):
        if scope == 'local':
            params['local'] = 'true'
        data = _call(api_timelines.public_async, api_timelines.public_finish,
                     client, params=params)
    else:
        data = _call(api_timelines.home_async, api_timelines.home_finish,
                     client, params=params)
    return _as_list(data)


def counts_supported(client) -> bool:
    """Whether the server answers ``GET /statuses?id[]=`` (asked when the
    counts are wanted, not when the engine is built: the instance document
    may arrive after the page)."""
    return client.is_supported(MULTIPLE_STATUSES_API_VERSION,
                               when_unknown=False)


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

    def fetch_scope(max_id, count):
        return fetch_scope_for(client, scope, list_id, max_id, count)

    def fetch_hashtag(tag, count):
        return _as_list(_call(
            api_timelines.tag_async, api_timelines.tag_finish, client, tag,
            params=_params(None, count)))

    def search_statuses(query):
        def finish(c, result):
            payload = api_search.search_finish(c, result)
            if isinstance(payload, dict):
                return payload.get('statuses') or []
            return []

        return _call(api_search.search_async, finish, client, query,
                     type='statuses', limit=20)

    def fetch_trends():
        tags, ids = {}, {}
        for fn, finish, key, fold, out in (
                (api_tags.trending_async, api_core.finish, 'name',
                 str.lower, tags),
                (api_trends.statuses_async, api_trends.statuses_finish, 'id',
                 str, ids)):
            try:
                for item in _call(fn, finish, client,
                                  params={'limit': '20'}) or []:
                    value = fold(str((item or {}).get(key) or ''))
                    if value:
                        out[value] = 1.0
            except Exception:
                pass
        return ServerTrendContext(trending_hashtags=tags,
                                  trending_status_ids=set(ids))

    def fetch_following_page(max_id):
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
                     account_id, params=params)

    def fetch_statuses(ids, stop, timeout):
        """The statuses with these ids, one request: cancelled when *stop*
        is set or *timeout* seconds pass."""
        if not counts_supported(client):
            return []
        return _as_list(_call(
            api_statuses.multiple_async, api_statuses.multiple_finish,
            client, list(ids), stop=stop, timeout=timeout))

    engine = FeedEngine(
        account_key=account_key,
        self_account_id=account_id,
        fetch_scope=fetch_scope,
        fetch_hashtag=fetch_hashtag,
        search_statuses=search_statuses,
        fetch_trends=fetch_trends,
        fetch_following_page=fetch_following_page,
        ui_idle=lambda cb: GLib.idle_add(cb),
        native_bluesky=lambda: appsettings.settings().get_boolean(
            'bluesky-native'),
        app_version=app_version(),
        # The counts of the posts on screen, for a refresh in place; it
        # asks the server's version when it is called (none: no counts).
        fetch_statuses=fetch_statuses,
    )
    engine.audit = audit
    # A view with no audit leaves no decision log either.
    engine.persist_log = audit
    return engine
