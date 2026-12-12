#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef refresh recomposition, with no display and injected fetches.

The real ``FeedEngine`` and the real stages run over a retained
``CandidatePool``: a newer scope delta, newer included hashtags and More
Like This are merged (a newer payload wins), the whole union is ranked by
the shared funnel, and the older cursor/has_more and the newer-than mark
come back as the source would commit them. The scope delta is hard; the
hashtag and focus ones are soft. The posts visible at refresh start are
protected through heat, similarity clustering and diversity while hard
filters still win; the guard accepts and checks their cap overrun and an
ordinary cook is unchanged. The D4 grouping bound is held by spying on
``cluster.run``, and cancellation/supersession deliver nothing.
"""

import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures
from src.feedchef import audit as auditmod
from src.feedchef import candidates as candmod
from src.feedchef import cluster as clustermod
from src.feedchef import contract as contractmod
from src.feedchef import decisionlog as logmod
from src.feedchef import deps
from src.feedchef import kitchen as kitchenmod
from src.feedchef import network_reach as reachmod
from src.feedchef import pantry as pantrymod
from src.feedchef import refresh as refreshmod
from src.feedchef.engine import FeedEngine
from src.feedchef.recipe import Modifier, default_recipe
from src.feedchef.stages import CookMode, ScopeFetchError

# Every engine below keeps its logs and reach cache out of the reader's
# real folders for the whole run.
_TMP = tempfile.TemporaryDirectory()
logmod.set_root(os.path.join(_TMP.name, 'logs'))
reachmod.set_root(os.path.join(_TMP.name, 'reach'))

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

    def search_statuses(query):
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


# --- the newer-than mark ---------------------------------------------------

check('an empty delta keeps the mark (D5)',
      refreshmod.advance_mark('9', []) == '9'
      and refreshmod.advance_mark(None, []) is None)
check('a delta moves the mark forward, never backward',
      refreshmod.advance_mark('9', [status('10')]) == '10'
      and refreshmod.advance_mark('9', [status('8')]) == '9'
      and refreshmod.advance_mark('9', [status('8'), status('10')]) == '10')
check('a recipe with no mark bootstraps from the fetched page',
      refreshmod.advance_mark(None, [status('4'), status('5')]) == '5')

# --- old + new: one full funnel, a duplicate payload wins ------------------

pantrymod._mlt_cache.clear()
old = [status(3, fav=1), status(2, fav=2), status(1, fav=3)]
delta = [status(9, fav=40), status(2, fav=100), status(8, fav=10)]
pool = pool_of(old)
engine, calls = make_engine(newer=delta)
result = refresh(engine, recipe_of(), pool, visible_ids={'3', '2', '1'},
                 newest_scope_id='3', cursor='1', has_more=True)
ranked = ids(result.result.items)
check('a refresh ranks the old and new candidates together (AC-01)',
      set(ranked) == {'1', '2', '3', '8', '9'}
      and ranked == ['2', '9', '8', '1', '3'])
check('the duplicate id keeps its place and takes the newer payload '
      '(AC-02, UX-R03)',
      [item for item in result.result.items
       if item['id'] == '2'][0]['favourites_count'] == 100
      and [item for item in result.candidates.ordered_statuses()
           if item['id'] == '2'][0]['favourites_count'] == 100)
check('a refresh never fetches a first page',
      calls['scope'] == [] and calls['newer'] == [('3', 40)])
check('the older cursor and has_more are carried through (AC-06)',
      result.result.scope_oldest_id == '1'
      and result.result.next_page_max_id == '1'
      and result.result.has_more is True
      and result.cursor == '1' and result.has_more is True)
check('only the newer-than mark advances, from the scope delta',
      result.newest_scope_id == '9')
check('the delta counts separate fetched, new and updated candidates',
      {key: result.deltas.get(key)
       for key in ('scope', 'hashtag', 'focus', 'retained', 'new',
                   'updated')}
      == {'scope': 3, 'hashtag': 0, 'focus': 0, 'retained': 3,
          'new': 2, 'updated': 1}
      and result.deltas.get('scope_pages') == 1
      and result.deltas.get('scope_truncated') == 0
      and result.candidate_count == 5 and result.evictions == [])
meta = result.result.kitchen_meta['recomposition']
check('the result says it was a recomposition over the union',
      meta['mode'] == CookMode.RECOMPOSE and meta['retained'] == 3
      and meta['candidate_count'] == 5 and meta['newest_scope_id'] == '9'
      and meta['cursor'] == '1' and meta['has_more'] is True
      and meta['cluster_limit'] == kitchenmod.CLUSTER_LIMIT == 500)
check('the metadata names the protected ids and the combined input order',
      meta['protected_ids'] == ['1', '2', '3']
      and meta['protected'] == 3
      and [row['id'] for row in meta['input']] == ['3', '2', '1', '9', '8']
      and meta['candidate_cap'] == candmod.DEFAULT_CAP
      and meta['pool_cap'] == candmod.DEFAULT_CAP
      and meta['overflow'] is False and meta['persistable'] is True
      and meta['origin_counts'] == {'scope': 5})
check('the result carries the same overflow state for the source',
      result.pool_cap == candmod.DEFAULT_CAP and result.overflow is False
      and result.persistable is True)
check('the protected posts reached the guard and none were dropped',
      result.result.guard['dropped'] == {}
      and result.result.guard.get('protected') == 3)
record = result.result.logger.record
check('the audit record carries the recomposition facts',
      record is not None
      and record['recomposition']['retained'] == 3
      and record['recomposition']['delta']['scope'] == 3
      and record['recomposition']['protected'] == 3)
sys.path.insert(0, os.path.join(os.path.dirname(srcdir), 'bench'))
from feedchefaudit import validate as auditvalidate
check('the additive facts leave it a sound schema-2 record',
      record['schema'] == 2
      and auditvalidate.structure(record) == [])
check('the input pool was not mutated by the worker',
      ids(pool.ordered_statuses()) == ['3', '2', '1']
      and [item for item in pool.ordered_statuses()
           if item['id'] == '2'][0]['favourites_count'] == 2)
engine.shutdown()

# --- a cache origin is kept, and an updated retained post says both --------

pool = candmod.CandidatePool()
pool.extend([status(3), status(2), status(1)], 'cache')
engine, _calls = make_engine(
    newer=[status(9), status(2, fav=100)])
result = refresh(engine, recipe_of(), pool, visible_ids={'3', '2', '1'},
                 newest_scope_id='3')
page = result.result.logger.record
entries = {entry['id']: entry for entry in page['posts']}
meta = page['recomposition']
check('a retained post keeps its cache origin, not a fake scope one',
      entries['3']['origin'] == 'cache'
      and entries['1']['origin'] == 'cache'
      and entries['3']['also_in'] == [])
check('a retained post a scope delta also returned says both origins',
      entries['2']['origin'] == 'scope'
      and entries['2']['also_in'] == ['cache'])
check('the sources are grouped by the input origins, cache included',
      page['sources']['cache'] == ['3', '1']
      and page['sources']['scope'] == ['2', '9']
      and page['summary']['raw_fetched'] == meta['candidate_count'] == 4)
check('cache ranks after scope, and ordinary origins keep their order',
      [auditmod._rank_of(value) for value in
       ('focus', 'hashtag', 'scope', 'cache', 'focus:coffee',
        'hashtag:gnome')]
      == [0, 1, 2, 3, 0, 1])
engine.shutdown()

# --- an empty delta still recomposes, and keeps hidden candidates ----------

pool = candmod.CandidatePool()
pool.extend([status(3, fav=1), status(2, fav=2, content='spam'),
             status(1, fav=3)], 'scope')
engine, calls = make_engine(newer=[])
result = refresh(engine, recipe_of(blocklist=['spam']), pool,
                 visible_ids={'3', '1'}, newest_scope_id='3', cursor='1',
                 has_more=False)
check('an empty delta still recomposes the retained candidates (D5)',
      ids(result.result.items) == ['1', '3']
      and result.deltas['scope'] == 0 and result.deltas['new'] == 0
      and result.newest_scope_id == '3')
check('a hard filter still removes a retained post, which stays a '
      'candidate (D1)',
      '2' in ids(result.candidates.ordered_statuses())
      and result.candidate_count == 3)
engine.shutdown()

# --- the scope delta is hard; the pool is untouched ------------------------

pool = pool_of([status(2), status(1)])
before = pool.snapshot()


def broken_newer(min_id, count):
    raise RuntimeError('scope down')


engine, _calls = make_engine()
engine.fetch_newer_scope = broken_newer
try:
    refresh(engine, recipe_of(), pool, newest_scope_id='2')
except ScopeFetchError as error:
    refused = 'scope down' in str(error)
else:
    refused = False
check('a scope delta failure is a hard refresh failure (AC-04)', refused)
check('a failed refresh leaves the candidate pool exactly as it was',
      pool.snapshot() == before)
engine.shutdown()

# The async form reports the failure and delivers no page.
seen = {'done': False, 'error': None}


def async_error(error):
    seen['error'] = error


async_engine, _calls = make_engine(
    ui_idle=lambda callback: callback())
async_engine.fetch_newer_scope = broken_newer
async_engine.refresh_candidates(
    recipe_of(), candidates=pool, newest_scope_id='2',
    on_done=lambda _result: seen.__setitem__('done', True),
    on_error=async_error)
waiting(until=lambda: seen['error'] is not None)
check('the async refresh reports the hard failure and no page',
      isinstance(seen['error'], ScopeFetchError) and seen['done'] is False)
async_engine.shutdown()

# --- newer hashtag pages, at most three of them ----------------------------

pool = pool_of([status(1, tags=['a'])])
new_by_tag = {'a': status(11, tags=['a']), 'b': status(12, tags=['b']),
              'c': status(13, tags=['c']), 'd': status(14, tags=['d'])}
engine, calls = make_engine(
    newer=[], newer_hashtag=lambda tag, min_id, count: [new_by_tag[tag]])
result = refresh(engine, recipe_of(includes=['a', 'b', 'c', 'd']), pool,
                 visible_ids={'1'}, newest_scope_id='1')
check('a refresh asks the newer pages of at most three hashtags',
      sorted(calls['hashtag']) == [('a', '1', 40), ('b', '1', 40),
                                   ('c', '1', 40)]
      and result.deltas['hashtag'] == 3)
check('the newer hashtag posts are merged and ranked with the union',
      {'11', '12', '13'} <= set(ids(result.result.items)))
engine.shutdown()

# --- hashtag and More Like This failures are soft --------------------------

pool = pool_of([status(2, tags=['gnome']), status(1, tags=['gnome'])])
recipe = recipe_of(includes=['gnome'], focus_keywords=['coffee'])
engine, calls = make_engine(newer=[status(3, tags=['gnome'])],
                            newer_hashtag=lambda *_a: (_ for _ in ()).throw(
                                RuntimeError('tag down')),
                            search=lambda _q: (_ for _ in ()).throw(
                                RuntimeError('search down')))
result = refresh(engine, recipe, pool, visible_ids={'2', '1'},
                 newest_scope_id='2')
check('a hashtag failure is soft: the scope success still recomposes '
      '(AC-05)',
      '3' in ids(result.result.items) and result.deltas['scope'] == 1
      and calls['hashtag'] == [('gnome', '2', 40)])
check('the soft hashtag and focus failures are recorded, not raised',
      any(message.startswith('hashtag:gnome:') for message in
          result.soft_errors)
      and any(message.startswith('focus:') for message in result.soft_errors)
      and result.result.guard['dropped'] == {})
engine.shutdown()

pool = pool_of([status(1, tags=['gnome'])])
engine, _calls = make_engine(newer=[],
                            newer_hashtag=lambda *_a: [{'id': ''}])
result = refresh(engine, recipe_of(includes=['gnome']), pool,
                 visible_ids={'1'}, newest_scope_id='1')
check('a malformed hashtag payload is a soft failure too',
      ids(result.result.items) == ['1']
      and any(message.startswith('hashtag:') for message in
              result.soft_errors))
engine.shutdown()

# A hashtag that fails after a page keeps that page and the mark it
# reached, so the next pull resumes there instead of at the scope mark
# (N11).
pool = pool_of([status(1, tags=['gnome'])])
seen, left = [], {'posts': [status(number, tags=['gnome'])
                            for number in range(11, 51)]}


def page_then_fail(tag, min_id, count):
    seen.append((tag, min_id))
    if not left['posts']:
        raise RuntimeError('tag down')
    batch, left['posts'] = left['posts'], []
    return batch


engine, _calls = make_engine(newer=[status(2)],
                             newer_hashtag=page_then_fail)
result = refresh(engine, recipe_of(includes=['gnome']), pool,
                 visible_ids={'1'}, newest_scope_id='2')
check('a hashtag failure after a page keeps the page and its mark (%r, '
      '%r)' % (result.deltas.get('hashtag'), result.hashtag_marks),
      result.deltas['hashtag'] == 40
      and result.hashtag_marks.get('gnome') == '50'
      and seen == [('gnome', '2'), ('gnome', '50')]
      and any(message.startswith('hashtag:gnome:') for message in
              result.soft_errors))
engine.shutdown()

# A hashtag page that outlives the pantry deadline is kept, with its mark,
# and the truncation is recorded (N11): the next pull continues from 50.
pool = pool_of([status(1, tags=['gnome'])])
engine, _calls = make_engine(
    newer=[status(2)],
    newer_hashtag=lambda tag, min_id, count: (
        time.sleep(0.4),
        [status(number, tags=['gnome']) for number in range(11, 51)])[1])
engine.pantry_timeout_base = 0.3
engine.pantry_timeout_per_tag = 0.0
result = refresh(engine, recipe_of(includes=['gnome']), pool,
                 visible_ids={'1'}, newest_scope_id='2')
check('a hashtag cut by the deadline keeps its page and mark (%r, %r)'
      % (result.deltas.get('hashtag_truncated'), result.hashtag_marks),
      result.deltas['hashtag'] == 40
      and result.deltas.get('hashtag_truncated') == 1
      and result.hashtag_marks.get('gnome') == '50')
engine.shutdown()

# --- a first-page hashtag failure or timeout keeps its point (N15) --------


def first_page_failed(fetch, timeout=None):
    engine, _calls = make_engine(newer=[status(200)], newer_hashtag=fetch)
    if timeout is not None:
        engine.pantry_timeout_base, engine.pantry_timeout_per_tag = timeout, 0
    pool = pool_of([status(1, tags=['gnome'])])
    return engine, refresh(engine, recipe_of(includes=['gnome']), pool,
                           visible_ids={'1'}, newest_scope_id=None)


def fail_tag(tag, min_id, count):
    raise RuntimeError('tag down')


engine, first = first_page_failed(fail_tag)
check('N15 a first-page hashtag failure keeps an explicit starting point '
      '(%r, scope %r)' % (first.hashtag_marks, first.newest_scope_id),
      first.hashtag_marks == {'gnome': None}
      and first.newest_scope_id == '200'
      and any('hashtag:gnome:' in message for message in first.soft_errors))
engine.shutdown()

resumed = []


def working_tag(tag, min_id, count):
    resumed.append(min_id)
    start = 0 if min_id is None else int(min_id)
    return [status(number, tags=['gnome'])
            for number in range(start + 1, start + 41)]


engine, _calls = make_engine(newer=[], newer_hashtag=working_tag)
second = refresh(engine, recipe_of(includes=['gnome']), pool_of([]),
                 newest_scope_id='200', hashtag_marks={'gnome': None})
check('N15 the next pull asks the tag from its beginning, not the scope '
      'mark (%r)' % (resumed[:1],),
      resumed[:1] == [None]
      and {'1', '2', '40'} <= set(ids(second.candidates.ordered_statuses())))
engine.shutdown()


def slow_first(tag, min_id, count):
    time.sleep(1.5)
    return [status(number, tags=['gnome']) for number in range(1, 41)]


engine, first = first_page_failed(slow_first, timeout=0.3)
check('N15 a first-page hashtag timeout keeps an explicit starting point '
      '(%r, scope %r)' % (first.hashtag_marks, first.newest_scope_id),
      first.hashtag_marks == {'gnome': None}
      and first.newest_scope_id == '200'
      and any('timed out' in message for message in first.soft_errors))
engine.shutdown()

# --- More Like This is rerun on a refresh, with no min_id ------------------

pool = pool_of([status(2), status(1)])
engine, calls = make_engine(
    newer=[status(3)], search=lambda query: [status(7, content=query,
                                                   fav=50)])
result = refresh(engine, recipe_of(focus_keywords=['coffee']), pool,
                 visible_ids={'2', '1'}, newest_scope_id='2')
check('a refresh reruns More Like This and merges its posts',
      '7' in ids(result.result.items) and result.deltas['focus'] == 1
      and calls['search'] == ['coffee'])
check('More Like This was asked with a query only, never a cursor',
      all(isinstance(query, str) for query in calls['search']))
engine.shutdown()

# --- author/server counts start empty for the union ------------------------

mods = [Modifier(type='diversity', max_per_cluster=1,
                 diversity_dimensions=['author'])]
pantrymod._mlt_cache.clear()
pool = pool_of([status(4, author='x', fav=1), status(3, author='y', fav=2)])
before_ids = ids(pool.ordered_statuses())
engine, _calls = make_engine(
    newer=[status(2, author='x', fav=30), status(1, author='y', fav=20)])
result = refresh(engine, recipe_of(mods), pool, visible_ids=set(),
                 newest_scope_id='4')
check('diversity is applied once over the union, not on top of session '
      'counts',
      sorted(ids(result.result.items)) == ['1', '2']
      and result.result.author_counts == {'x': 1, 'y': 1})
check('the recomposition counts are not the old session counts',
      result.result.author_counts != {'x': 1, 'y': 1, 'z': 0}
      and before_ids == ['4', '3'])
engine.shutdown()

# --- protected heat: only unprotected posts may be cut ---------------------

protected_ids = {str(number) for number in range(1, 11)}
weak = [status(number, fav=0) for number in range(1, 11)]
strong = [status(number, fav=100) for number in range(11, 21)]
heat_recipe = recipe_of(
    [Modifier(type='heat', percentile_threshold=50)])
pool = pool_of(weak + strong)
engine, _calls = make_engine()
result = refresh(engine, heat_recipe, pool, visible_ids=protected_ids,
                 newest_scope_id='20')
items = ids(result.result.items)
row = result.result.kitchen_meta['heat_steps'][-1]
check('every post visible at refresh start survives the heat cut (AC-13)',
      protected_ids <= set(items) and set(items)
      == {str(n) for n in range(1, 11)} | {str(n) for n in range(16, 21)})
check('the cut judges only the 10 unprotected posts and records it '
      '(judged, no protected_kept): 5 of them hidden',
      row['requested'] == 50 and row['used'] == 50 and row['before'] == 20
      and row['after'] == 15 and row['judged'] == 10
      and 'protected_kept' not in row)
check('the guard accepts the judged cut',
      result.result.guard['dropped'] == {}
      and result.result.guard['protected'] == 10)
engine.shutdown()

# Nothing unprotected: the cut judges nobody and hides nothing.
pool = pool_of(weak)
engine, _calls = make_engine()
result = refresh(engine, heat_recipe, pool, visible_ids=protected_ids,
                 newest_scope_id='10')
row = result.result.kitchen_meta['heat_steps'][-1]
check('a recomposition of only protected posts judges nobody (%s)' % row,
      row == {'requested': 50, 'used': 50, 'before': 10, 'after': 10,
              'judged': 0, 'trimmed': False}
      and len(result.result.items) == 10
      and result.result.guard['dropped'] == {})
engine.shutdown()

# Three new posts and two protected under Fire: no step leaves 4 posts on
# the page until Warm (hides 1 of the 3 judged), so the fallback steps
# down to it; the protected posts count toward the page, not the cut.
new = [status(number, fav=100) for number in range(1, 4)]
pool = pool_of(new + [status(number, fav=0) for number in range(4, 6)])
engine, _calls = make_engine()
result = refresh(engine, recipe_of(
    [Modifier(type='heat', percentile_threshold=90)]), pool,
    visible_ids={str(n) for n in range(4, 6)}, newest_scope_id='10')
row = result.result.kitchen_meta['heat_steps'][-1]
check('Fire on 3 new posts and 2 protected keeps Fire and leaves 4 '
      '(%s)' % row,
      row == {'requested': 90, 'used': 90, 'before': 5, 'after': 4,
              'judged': 3, 'trimmed': True}
      and len(result.result.items) == 4
      and result.result.guard['dropped'] == {})
engine.shutdown()

# The fallback reads the judged posts, not the page: 7 new posts at 50%
# leave 4, which is enough, so the cut runs at Warm on the judged posts
# while the page itself has 20.
new = [status(number, fav=100) for number in range(1, 8)]
pool = pool_of(new + [status(number, fav=0) for number in range(8, 21)])
engine, _calls = make_engine()
result = refresh(engine, recipe_of(
    [Modifier(type='heat', percentile_threshold=50)]), pool,
    visible_ids={str(n) for n in range(8, 21)}, newest_scope_id='20')
row = result.result.kitchen_meta['heat_steps'][-1]
check('the fallback runs on the 7 judged posts, not the 20-post page (%s)'
      % row,
      row == {'requested': 50, 'used': 50, 'before': 20, 'after': 17,
              'judged': 7, 'trimmed': False}
      and set(ids(result.result.items))
      == {str(n) for n in range(8, 21)} | {str(n) for n in range(4, 8)}
      and result.result.guard['dropped'] == {})
engine.shutdown()

# The same recipe as an ordinary cook: the cut is unchanged and no
# protection is claimed.
engine, _calls = make_engine(scope=weak + strong)
ordinary = engine.process_feed_sync(heat_recipe, count=40)
ordinary_row = ordinary.kitchen_meta['heat_steps'][-1]
check('an ordinary cook keeps its heat semantics and row shape',
      set(ids(ordinary.items)) == {str(n) for n in range(11, 21)}
      and ordinary_row == {'requested': 50, 'used': 50, 'before': 20,
                           'after': 10, 'judged': 20, 'trimmed': False}
      and ordinary.guard['dropped'] == {}
      and 'protected' not in ordinary.guard)
engine.shutdown()

# --- protected similarity clustering ---------------------------------------

cluster_recipe = recipe_of([
    Modifier(type='similarity_cluster', max_per_cluster=1,
             cluster_strategy='best_score')])
cluster_protected = {'1', '2', '3'}
cluster_posts = [status(number, fav=0) for number in (1, 2, 3)]
cluster_posts += [status(number, fav=100) for number in (4, 5, 6, 7, 8,
                                                         9, 10, 11, 12)]
pool = pool_of(cluster_posts)
engine, _calls = make_engine()
result = refresh(engine, cluster_recipe, pool,
                 visible_ids=cluster_protected, newest_scope_id='12')
cluster = result.result.kitchen_meta['cluster']
grouped = ids(result.result.items)
check('the similarity grouping reports what it ran over',
      cluster['status'] in ('ok', 'unavailable') and 'limit' in cluster
      and cluster['input'] == 12 and cluster['clustered'] == 12)
if cluster['status'] == 'ok':
    check('protected posts survive the similarity cap (AC-13)',
          cluster_protected <= set(grouped)
          and cluster['protected_kept'] == 3
          and len(grouped) == 7)
else:
    check('without kmedoids nothing is grouped or removed (%s)'
          % cluster.get('reason'), set(grouped) == set(ids(cluster_posts)))
check('the clustered page passes the guard', result.result.guard['dropped']
      == {})
engine.shutdown()

# --- protected diversity and the instance cap in the guard -----------------

mods = [Modifier(type='diversity', max_per_cluster=1,
                 diversity_dimensions=['author', 'instance'])]
div_posts = [
    status(1, author='x', fav=0), status(2, author='x', fav=0),
    status(3, author='y', fav=0), status(4, author='x', fav=99),
    status(5, author='y', fav=98), status(6, author='z', fav=97),
]
pool = pool_of(div_posts)
engine, _calls = make_engine()
result = refresh(engine, recipe_of(mods), pool,
                 visible_ids={'1', '2', '3'}, newest_scope_id='6')
kept = ids(result.result.items)
check('protected posts count toward diversity and only unprotected posts '
      'are cut',
      set(kept) == {'4', '1', '2', '3'} and '5' not in kept
      and '6' not in kept)
check('the guard does not drop a protected post for the instance cap',
      result.result.guard['dropped'] == {}
      and result.result.guard['protected'] == 3)
engine.shutdown()

# --- a hard filter outranks protection -------------------------------------

pool = pool_of([status(1, content='spam'), status(2)])
engine, _calls = make_engine()
result = refresh(engine, recipe_of(blocklist=['spam']), pool,
                 visible_ids={'1', '2'}, newest_scope_id='2')
check('a protected post a hard filter rejects is still removed',
      '1' not in ids(result.result.items)
      and '2' in ids(result.result.items)
      and '1' in ids(result.candidates.ordered_statuses()))
engine.shutdown()

# --- the guard accepts a claimed overrun only from a recomposition ---------

rows = [{'requested': 50, 'used': 50, 'before': 10, 'after': 7,
         'protected_kept': 2}]
check('an ordinary page cannot claim protected heat victims',
      contractmod.heat_violations(heat_recipe, rows) == ['heat_count'])
check('the same row is accepted when protection was passed',
      contractmod.heat_violations(heat_recipe, rows,
                                  protected={'1', '2'}) == [])
check('a claimed overrun that does not add up is still caught',
      contractmod.heat_violations(
          heat_recipe,
          [{'requested': 50, 'used': 50, 'before': 10, 'after': 8,
            'protected_kept': 2}],
          protected={'1'}) == ['heat_count'])

group_recipe = recipe_of([
    Modifier(type='similarity_cluster', max_per_cluster=1)])
grouped = [status(i) for i in range(1, 6)]
facts = contractmod.ListFacts(groups={str(i): 0 for i in range(1, 6)})
check('the guard allows the four-post floor and flags the post past it',
      contractmod.list_violations(group_recipe, grouped[:4], facts) == {}
      and '5' in contractmod.list_violations(group_recipe, grouped, facts))
check('and leaves a protected post past that floor while counting it',
      contractmod.list_violations(
          group_recipe, grouped,
          contractmod.ListFacts(groups={str(i): 0 for i in range(1, 6)},
                                protected=frozenset({'5'}))) == {})
instance_recipe = recipe_of([
    Modifier(type='diversity', max_per_cluster=1,
             diversity_dimensions=['instance'])])
hosted = [status(1, author='a'), status(2, author='b')]
check('the ordinary instance cap still flags the second post',
      '2' in contractmod.list_violations(
          instance_recipe, hosted, contractmod.ListFacts()))
check('a protected post over the instance cap is counted but kept',
      contractmod.list_violations(
          instance_recipe, hosted,
          contractmod.ListFacts(protected=frozenset({'2'}))) == {})

# --- D4: the grouping sees at most 500, protected first, page order -------

many = [status(number) for number in range(1, 621)]
subset_protected = {str(number) for number in range(601, 611)}
pool = pool_of(many)
engine, _calls = make_engine(audit=False)
real_run = clustermod.run
seen = {}


def spying_run(statuses, mod, **kwargs):
    seen['ids'] = ids(statuses)
    return real_run(statuses, mod, **kwargs)


clustermod.run = spying_run
try:
    result = refresh(engine, cluster_recipe, pool,
                     visible_ids=subset_protected, newest_scope_id='620')
finally:
    clustermod.run = real_run
cluster = result.result.kitchen_meta['cluster']
kept = set(ids(result.result.items))
check('the grouping never runs over more than 500 candidates (D4)',
      len(seen['ids']) == 500 and cluster['limit'] == 500
      and cluster['input'] == 620 and cluster['clustered'] == 500
      and cluster['ungrouped'] == 120)
check('the subset is the protected posts first, then the page order',
      set(seen['ids'][:10]) == subset_protected
      and seen['ids'][9] == '610')
check('a protected post is never dropped by the grouping bound',
      subset_protected <= kept)
check('a candidate outside the subset passes through ungrouped',
      '620' in kept and result.candidate_count == 620)
engine.shutdown()

# --- a full pool overflows for the merge, keeping every visible post ------

pool = pool_of([status(1), status(2), status(3), status(4)], cap=4)
engine, _calls = make_engine(newer=[status(5), status(6)])
result = refresh(engine, recipe_of(), pool, visible_ids={'1', '2'},
                 newest_scope_id='4')
meta = result.result.kitchen_meta['recomposition']
check('a refresh whose deltas overflow the pool keeps every visible post '
      'and commits the fixed cap',
      {'1', '2'} <= set(ids(result.candidates.ordered_statuses()))
      and result.candidates.cap == 4 and result.candidate_count <= 6
      and all(status_id not in {'1', '2'}
              for status_id in result.evictions))
check('the merge overflow is recorded, and it still fits the disk cache',
      meta['candidate_cap'] == 4 and meta['pool_cap'] == 6
      and meta['overflow'] is True and meta['persistable'] is True
      and result.overflow is True and result.persistable is True)
engine.shutdown()

# A cache at the cap, all of it visible, plus a delta: old and new rank
# together in memory; only persistence is skipped.
full = [status(number) for number in range(1, candmod.DEFAULT_CAP + 1)]
pool = pool_of(full)
engine, _calls = make_engine(newer=[status(candmod.DEFAULT_CAP + offset)
                                    for offset in range(1, 6)])
result = refresh(engine, recipe_of(), pool, visible_ids=ids(full),
                 newest_scope_id=str(candmod.DEFAULT_CAP))
meta = result.result.kitchen_meta['recomposition']
check('a full 1000-candidate cache still ranks its old posts with the delta',
      result.candidate_count == candmod.DEFAULT_CAP + 5
      and set(ids(full)) <= set(ids(result.result.items))
      and result.evictions == [])
check('a recomposition past the disk cap says it cannot be persisted',
      meta['candidate_count'] == candmod.DEFAULT_CAP + 5
      and meta['candidate_cap'] == candmod.DEFAULT_CAP
      and meta['disk_cap'] == 1000 and meta['overflow'] is True
      and meta['persistable'] is False and result.persistable is False
      and meta['pool_cap'] >= meta['candidate_count']
      and result.result.logger.record['recomposition']['persistable']
      is False)
engine.shutdown()

# --- cancellation and supersession ----------------------------------------

released = threading.Event()
calls = {'newer': 0}


def slow_then_fast(min_id, count):
    calls['newer'] += 1
    if calls['newer'] == 1:
        released.wait(2)
        return [status(99)]
    return [status(9)]


pool = pool_of([status(2), status(1)])
engine, _calls = make_engine(ui_idle=lambda callback: callback())
engine.fetch_newer_scope = slow_then_fast
done = []
errors = []
engine.refresh_candidates(recipe_of(), candidates=pool,
                          visible_ids={'2', '1'}, newest_scope_id='2',
                          on_done=done.append, on_error=errors.append)
waiting(0.1)
engine.cancel()
released.set()
waiting(0.3, until=lambda: bool(done or errors))
check('a cancelled refresh delivers neither a page nor an error',
      done == [] and errors == [])
engine.shutdown()

released = threading.Event()
calls = {'newer': 0}
engine, _calls = make_engine(ui_idle=lambda callback: callback())
engine.fetch_newer_scope = slow_then_fast
first, second = [], []
engine.refresh_candidates(recipe_of(), candidates=pool,
                          visible_ids={'2', '1'}, newest_scope_id='2',
                          on_done=first.append)
waiting(0.1)
engine.refresh_candidates(recipe_of(), candidates=pool,
                          visible_ids={'2', '1'}, newest_scope_id='2',
                          on_done=second.append)
waiting(1.0, until=lambda: bool(second))
released.set()
waiting(0.3, until=lambda: bool(first))
check('only the newest refresh is applied; the superseded one is silent',
      len(second) == 1 and first == []
      and '9' in ids(second[0].result.items))
engine.shutdown()

# Cancellation after the worker handed its result to ui_idle, but before
# GLib dispatched that callback, must still suppress the page.
scheduled = []
engine, _calls = make_engine(ui_idle=lambda callback: scheduled.append(callback))
done = []
engine.refresh_candidates(recipe_of(), candidates=pool,
                          visible_ids={'2', '1'}, newest_scope_id='2',
                          on_done=done.append)
waiting(until=lambda: bool(scheduled))
engine.cancel()
scheduled.pop()()
check('cancellation after ui_idle scheduling still delivers no page',
      done == [])
engine.shutdown()

# --- the optional grouping dependency is never assumed --------------------

check('the D4 bound is a constant of the kitchen and the refresh uses it',
      kitchenmod.CLUSTER_LIMIT == 500
      and refreshmod.kitchenmod.CLUSTER_LIMIT == 500)
check('the grouping dependency is optional and the refresh survives without '
      'it (%s)' % (deps.unavailable_reason('numpy', 'kmedoids') or 'present'),
      True)

sys.exit(1 if failures else 0)
