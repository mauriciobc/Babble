# SPDX-License-Identifier: GPL-3.0-or-later
"""The posts, pools and recorded engines of ``test-feedchef-refresh.py``.

Every engine is the real ``FeedEngine`` over injected fetches that record
their calls. Needs no display. Test-only; never installed.
"""

import time
from datetime import datetime, timezone

from src.feedchef import candidates as candmod
from src.feedchef import pantry as pantrymod
from src.feedchef.engine import FeedEngine
from src.feedchef.recipe import default_recipe

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def status(sid, *, author='a1', fav=0, reblog=0, reply=0, content='post',
           tags=(), host='ex.test', sensitive=False, created=None):
    return {
        'id': str(sid),
        'created_at': created or NOW.isoformat(),
        'content': '<p>%s</p>' % content,
        'sensitive': sensitive,
        'favourites_count': fav,
        'reblogs_count': reblog,
        'replies_count': reply,
        'account': {'id': author,
                    'url': 'https://%s/@%s' % (host, author)},
        'tags': [{'name': tag} for tag in tags],
        'media_attachments': [],
    }


def ids(items):
    return [str(item.get('id') or '') for item in items]


def pool_of(statuses, cap=candmod.DEFAULT_CAP):
    pool = candmod.CandidatePool(cap=cap)
    pool.extend(statuses, 'scope')
    return pool


def recipe_of(modifiers=(), *, focus_keywords=None, focus_hashtags=None,
              includes=(), blocklist=(), audit=True):
    recipe = default_recipe()
    recipe.kitchen.modifiers = list(modifiers)
    recipe.kitchen.active_focus_keywords = focus_keywords
    recipe.kitchen.active_focus_hashtags = focus_hashtags
    recipe.pantry.hashtags_include = list(includes)
    recipe.diet.keyword_blocklist = list(blocklist)
    return recipe


def make_engine(*, newer=(), newer_hashtag=None, search=None, scope=(),
                ui_idle=None, audit=True):
    calls = {'scope': [], 'newer': [], 'hashtag': [], 'search': []}

    def fetch_scope(max_id, count):
        calls['scope'].append((max_id, count))
        return list(scope)

    def fetch_newer_scope(min_id, count):
        calls['newer'].append((min_id, count))
        return list(newer)

    def fetch_hashtag(tag, count):
        return []

    def fetch_newer_hashtag(tag, min_id, count):
        calls['hashtag'].append((tag, min_id, count))
        return list(newer_hashtag(tag, min_id, count)) \
            if callable(newer_hashtag) else []

    def search_statuses(query, timeout=None):
        calls['search'].append(query)
        return list(search(query)) if search is not None else []

    engine = FeedEngine(
        account_key='acct#refresh', self_account_id='me',
        fetch_scope=fetch_scope, fetch_hashtag=fetch_hashtag,
        fetch_newer_scope=fetch_newer_scope,
        fetch_newer_hashtag=fetch_newer_hashtag,
        search_statuses=search_statuses, ui_idle=ui_idle)
    engine.audit = audit
    engine.persist_log = audit
    return engine, calls


def refresh(engine, recipe, pool, **kwargs):
    pantrymod._mlt_cache.clear()
    return engine.refresh_candidates_sync(
        recipe, candidates=pool, count=kwargs.pop('count', 40), **kwargs)


def waiting(seconds=2.0, until=lambda: False):
    deadline = time.monotonic() + seconds
    while not until() and time.monotonic() < deadline:
        time.sleep(0.01)
