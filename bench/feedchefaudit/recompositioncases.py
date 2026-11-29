# SPDX-License-Identifier: GPL-3.0-or-later
"""The audit self-test's recomposition cases: a refresh record keeps its
combined input, real origins, overflow state and protection; it replays
identically, and a tampered count, id, cursor, bound or missing input fails
validation. The positive cooks, the replay of an overflowing pool and the
tamper cases live together here so ``selfcases`` stays a readable module.
"""

import copy
import random

from feedchefaudit import evaluate as evalmod
from feedchefaudit import fuzz
from feedchefaudit import replay as replaymod
from feedchefaudit import validate as validatemod
from feedchefaudit.records import Loaded, LogError, expand, load
from src.feedchef import candidates as candmod
from src.feedchef import deps
from src.feedchef import kitchen as kitchenmod
from src.feedchef.engine import FeedEngine
from src.feedchef.recipe import Modifier, default_recipe


def _by_id(record):
    return {entry['id']: entry for entry in record['posts']}


def _copy(loaded, mutate):
    """A Loaded with a deep copy of the record, *mutate*d."""
    record = copy.deepcopy(loaded.record)
    mutate(record)
    return Loaded(loaded.path, {**loaded.payload, 'audit': record}, record,
                  loaded.sidecar)


def _recomposition_recipe():
    recipe = default_recipe('recomposition')
    recipe.kitchen.modifiers = []
    return recipe


def _recomposition_engine(newer):
    engine = FeedEngine(
        account_key='recomposition#1', self_account_id=fuzz.ME,
        fetch_scope=lambda max_id, count: [],
        fetch_newer_scope=lambda min_id, count: list(newer),
        fetch_newer_hashtag=lambda tag, min_id, count: [],
        search_statuses=lambda query: [],
        fetch_trends=lambda: kitchenmod.EMPTY_TRENDS,
        fetch_following_page=lambda max_id: ([], None))
    engine.clock = lambda: fuzz.NOW
    engine.search_stagger_ms = 0
    engine.init_preload()
    return engine


def _status(sid, *, fav=0, author='a1', content='post'):
    return {
        'id': str(sid), 'created_at': fuzz.NOW.isoformat(),
        'content': '<p>%s</p>' % content, 'sensitive': False,
        'favourites_count': fav, 'reblogs_count': 0, 'replies_count': 0,
        'account': {'id': author, 'url': 'https://ex.test/@%s' % author},
        'tags': [], 'media_attachments': []}


def _cook_pool(recipe, retained, folder, cook_id, *, delta=(),
               visible=None, cap=None):
    """Cook one recomposition over *retained* (a cache) and *delta*."""
    pool = candmod.CandidatePool(
        cap=candmod.DEFAULT_CAP if cap is None else cap)
    pool.extend(retained, 'cache')
    if visible is None:
        visible = {str(status.get('id') or '') for status in retained}
    cursor = str(retained[-1].get('id') or '')
    before = set(expand([folder]))
    engine = _recomposition_engine(delta)
    try:
        result = engine.refresh_candidates_sync(
            recipe, candidates=pool, visible_ids=visible,
            newest_scope_id=candmod.newest_scope_id(retained),
            cursor=cursor, has_more=True, count=40, cook_id=cook_id)
    finally:
        engine.shutdown()
        engine._reach_executor.shutdown(wait=True)
    after = set(expand([folder])) - before
    return result, load(after.pop())


def _cook_recomposition(seed, folder, *, cap=None):
    """A recomposition whose pool is a cache and whose delta touches one
    retained post. Returns (retained, delta, cursor, visible, result, log)."""
    rng = random.Random(seed)
    recipe = _recomposition_recipe()
    world = fuzz.World(rng, recipe)
    retained = list(world.pool[:6])
    newer = list(world.pool[6:9])
    update = copy.deepcopy(retained[0])
    update['favourites_count'] = int(
        update.get('favourites_count') or 0) + 10
    delta = [*newer, update]
    visible = {str(status.get('id') or '') for status in retained}
    result, loaded = _cook_pool(
        recipe, retained, folder, 'recomposition%d' % seed, delta=delta,
        visible=visible, cap=cap)
    cursor = str(retained[-1].get('id') or '')
    return retained, delta, cursor, visible, result, loaded


def _tamper_recomposition(change):
    def mutate(record):
        change(record['recomposition'], record)
    return mutate


def _replay_not_identical(loaded):
    try:
        return replaymod.replay(loaded).status != 'identical'
    except LogError:
        return True


def recomposition_cases(checks, folder):
    """A refresh record keeps its combined input, real origins, overflow
    state and protection; it replays identically, and a tampered count, id,
    cursor, bound or missing input fails validation."""
    retained, delta, cursor, visible, result, loaded = _cook_recomposition(
        77, folder)
    record = loaded.record
    meta = record['recomposition']
    entries = _by_id(record)
    retained_ids = {str(status.get('id') or '') for status in retained}
    delta_ids = {str(status.get('id') or '') for status in delta}
    input_ids = [row['id'] for row in meta['input']]
    checks('a recomposition records its combined input in rank order',
          meta['mode'] == 'recompose'
          and input_ids == [str(status.get('id') or '')
                            for status in
                            result.candidates.ordered_statuses()])
    checks('the protected ids, counts, cursor and bound are recorded',
          meta['protected_ids'] == sorted(visible)
          and meta['protected'] == len(visible)
          and meta['retained'] == len(retained)
          and meta['candidate_count'] == len(input_ids)
          and meta['cursor'] == cursor and meta['has_more'] is True
          and meta['cluster_limit'] == kitchenmod.CLUSTER_LIMIT
          and meta['candidate_cap'] == candmod.DEFAULT_CAP
          and meta['pool_cap'] >= meta['candidate_count']
          and meta['overflow'] is False and meta['persistable'] is True)
    checks('a retained post is from the cache, a new one from the scope, and '
          'an updated retained post says both',
          entries[str(retained[1]['id'])]['origin'] == 'cache'
          and entries[str(delta[0]['id'])]['origin'] == 'scope'
          and entries[str(retained[0]['id'])]['origin'] == 'scope'
          and entries[str(retained[0]['id'])]['also_in'] == ['cache'])
    expected_cache = retained_ids - delta_ids
    checks('the sources group the input by origin, cache included',
          set(record['sources']['cache']) == expected_cache
          and set(record['sources']['scope']) == delta_ids
          and record['summary']['raw_fetched'] == meta['candidate_count'])
    checks('the recomposition record is structurally sound and consistent',
          validatemod.structure(record) == []
          and validatemod.consistency(record) == [])
    tally = evalmod.evaluate_record(loaded)
    checks('an untouched recomposition passes every recipe check (%s)'
          % tally.overall(), tally.ok())
    checks('and replays identically',
          replaymod.replay(loaded).status == 'identical')

    # A small pool plus a delta overflows; the retained posts stay and the
    # overflow is recorded (the disk cap still holds here).
    retained, delta, _cursor, _visible, result, overflowed = (
        _cook_recomposition(78, folder, cap=6))
    page = overflowed.record['recomposition']
    checks('an overflowing pool keeps its retained posts and records why',
          page['candidate_count'] > page['candidate_cap']
          and page['overflow'] is True and page['pool_cap'] >= 9
          and set(str(s.get('id') or '') for s in retained)
          <= {entry['id'] for entry in overflowed.record['posts']}
          and result.candidate_count == page['candidate_count'])
    checks('an overflowing recomposition still replays identically',
          replaymod.replay(overflowed).status == 'identical')

    cases = (
        ('a candidate count that is not the input',
         lambda value, _record: value.update(
             candidate_count=value['candidate_count'] + 1)),
        ('an input id that is not a post',
         lambda value, _record: value['input'][0].update(id='ghost')),
        ('an input id that is empty',
         lambda value, _record: value['input'][0].update(id='')),
        ('an input id twice',
         lambda value, _record: value['input'].append(
             dict(value['input'][0]))),
        ('no combined input',
         lambda value, _record: value.pop('input')),
        ('a cursor that is not an id',
         lambda value, _record: value.update(cursor=5)),
        ('a cluster limit that is not positive',
         lambda value, _record: value.update(cluster_limit=0)),
        ('a protected count that is not the input',
         lambda value, _record: value.update(
             protected=value['protected'] + 1)),
        ('a protected id that is not in the input',
         lambda value, _record: value['protected_ids'].append('ghost')),
        ('an evicted count that is not the ids',
         lambda value, _record: value.update(evicted=value['evicted'] + 1)),
        ('a delta count that is negative',
         lambda value, _record: value['delta'].update(scope=-1)),
        ('origin counts that are not the input',
         lambda value, _record: value['origin_counts'].update(scope=99)),
        ('an overflow flag that is not the count past the cap',
         lambda value, _record: value.update(
             candidate_count=value['candidate_cap'] + 1)),
        ('a pool cap smaller than the merge',
         lambda value, _record: value.update(pool_cap=1)),
        ('a persistable flag that is not the count against the disk cap',
         lambda value, _record: value.update(
             persistable=not value['persistable'])),
        ('no candidate cap',
         lambda value, _record: value.pop('candidate_cap')),
    )
    for label, change in cases:
        bad = _copy(loaded, _tamper_recomposition(change))
        tally = evalmod.evaluate_record(bad)
        checks('%s fails the record check (%s)'
              % (label, ' '.join(tally.examples['record'])[:70]),
              tally.verdict('record') == 'FAIL')
    for label, change in (
            ('a candidate count that is not the input',
             lambda value, _record: value.update(
                 candidate_count=value['candidate_count'] + 1)),
            ('an overflow flag that is not the count past the cap',
             lambda value, _record: value.update(
                 candidate_count=value['candidate_cap'] + 1)),
            ('a persistable flag that is not the count against the disk cap',
             lambda value, _record: value.update(
                 persistable=not value['persistable']))):
        bad = _copy(loaded, _tamper_recomposition(change))
        checks('%s is not replayed as identical' % label,
              _replay_not_identical(bad))
    protected_heat_cases(checks, folder)
    d4_grouping_cases(checks, folder)


def protected_heat_cases(checks, folder):
    """A protected heat cut spares the old visible posts; the recorded
    overrun is what evaluate expects, and tampering it fails."""
    recipe = default_recipe('protected heat')
    recipe.kitchen.modifiers = [
        Modifier(type='heat', percentile_threshold=50)]
    protected = {str(number) for number in range(1, 8)}
    posts = [_status(number, fav=0) for number in range(1, 8)]
    posts += [_status(number, fav=100) for number in range(8, 11)]
    _result, loaded = _cook_pool(
        recipe, posts, folder, 'protected-heat', visible=protected)
    row = loaded.record['heat'][0]
    checks('a protected heat cut spares the protected posts and records it '
           '(%s)' % row, row['protected_kept'] == 2 and row['after'] == 7)
    tally = evalmod.evaluate_record(loaded)
    checks('an untouched protected-heat recomposition evaluates PASS (%s)'
           % tally.overall(),
           tally.ok() and tally.verdict('heat') == 'PASS'
           and tally.verdict('removal_reasons') == 'PASS')
    checks('and replays identically',
           replaymod.replay(loaded).status == 'identical')
    for label, value in (('a spared count lower than the cut', 1),
                         ('a spared count past the cut', 3)):
        bad = _copy(loaded, lambda record, value=value: record['heat'][
            0].update(protected_kept=value))
        tally = evalmod.evaluate_record(bad)
        checks('%s fails the heat check' % label,
               tally.verdict('heat') == 'FAIL')


def d4_grouping_cases(checks, folder):
    """The D4 bound groups 500 of 620 and passes the rest through
    ungrouped; evaluate must not demand a group from every post. The
    grouping's own protected count and group metadata stay checked."""
    if deps.unavailable_reason('numpy', 'kmedoids'):
        checks.out('skip - kmedoids is not installed: the D4 grouping '
                   'cases are skipped')
        return
    recipe = default_recipe('D4 grouping')
    recipe.kitchen.modifiers = [Modifier(
        type='similarity_cluster', max_per_cluster=1,
        cluster_strategy='best_score')]
    protected = {str(number) for number in range(601, 611)}
    posts = [_status(number) for number in range(1, 621)]
    _result, loaded = _cook_pool(
        recipe, posts, folder, 'd4-grouping', visible=protected)
    record = loaded.record
    clustered = [entry for entry in record['posts']
                 if entry['score'] is not None and 'cluster' in entry]
    ungrouped = [entry for entry in record['posts']
                 if entry['score'] is not None and 'cluster' not in entry]
    page = record['cluster']
    checks('the D4 bound groups 500 of 620 and leaves 120 ungrouped '
           '(%d, %d)' % (len(clustered), len(ungrouped)),
           page['status'] == 'ok' and page['n'] == 500
           and len(clustered) == 500 and len(ungrouped) == 120)
    tally = evalmod.evaluate_record(loaded)
    checks('a D4 partial grouping evaluates PASS (%s)' % tally.overall(),
           tally.ok() and tally.verdict('cluster') == 'PASS'
           and tally.verdict('record') == 'PASS')
    checks('and replays identically',
           replaymod.replay(loaded).status == 'identical')
    bad = _copy(loaded, lambda item: next(
        entry for entry in item['posts'] if 'cluster' in entry
    )['cluster'].update(id=99))
    tally = evalmod.evaluate_record(bad)
    checks('a group id that is not one of the grouping k fails the cluster '
           'check', tally.verdict('cluster') == 'FAIL')
    bad = _copy(loaded, lambda item: item['cluster'].update(
        protected_kept=999))
    tally = evalmod.evaluate_record(bad)
    checks('a grouping protected count that is not the spared posts fails '
           'the cluster check', tally.verdict('cluster') == 'FAIL')
    bad = _copy(loaded, lambda item: item['cluster'].update(n=499))
    tally = evalmod.evaluate_record(bad)
    checks('a grouped count that is not the D4 subset fails the cluster '
           'check', tally.verdict('cluster') == 'FAIL')
