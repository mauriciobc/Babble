# SPDX-License-Identifier: GPL-3.0-or-later
"""The audit self-test's recomposition cases: a refresh record keeps its
combined input, real origins, overflow state and protection; it replays
identically, and a tampered count, id, cursor, bound or missing input fails
validation. The positive cooks, the replay of an overflowing pool and the
tamper cases live together here so ``selfcases`` stays a readable module.
"""

import copy
import json
import os
import random
import subprocess
import sys

from feedchefaudit import evaluate as evalmod
from feedchefaudit import fuzz
from feedchefaudit import replay as replaymod
from feedchefaudit import validate as validatemod
from feedchefaudit.records import Loaded, LogError, expand, load
from src.feedchef import audit as auditmod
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


def _write(folder, name, loaded, record=None):
    """A log file of *loaded* (its record replaced by *record*) with its
    sidecar, for a check that has to go through the files and the command."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name)
    payload = {**loaded.payload,
               'audit': loaded.record if record is None else record}
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle)
    if loaded.sidecar is not None:
        with open(auditmod.sidecar_path(path), 'w',
                  encoding='utf-8') as handle:
            json.dump(loaded.sidecar, handle)
    return path


def _recomposition_recipe():
    recipe = default_recipe('recomposition')
    recipe.kitchen.modifiers = []
    return recipe


def _recomposition_engine(newer):
    engine = FeedEngine(
        account_key='recomposition#%s' % fuzz.ME, self_account_id=fuzz.ME,
        fetch_scope=lambda max_id, count: [],
        fetch_newer_scope=lambda min_id, count: list(newer),
        fetch_newer_hashtag=lambda tag, min_id, count: [],
        search_statuses=lambda query, timeout=None: [],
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
               visible=None):
    """Cook one recomposition over *retained* (a cache) and *delta*."""
    pool = candmod.CandidatePool()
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


def _cook_recomposition(seed, folder):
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
        visible=visible)
    cursor = str(retained[-1].get('id') or '')
    return retained, delta, cursor, visible, result, loaded


def _page_recipe(name):
    """A recipe whose page is small: one author, ten rows of it. The
    retained visible rows are protected through the cap, so a refresh over
    a full pool shows those plus the ten the cap keeps."""
    recipe = _recomposition_recipe()
    recipe.id = name
    recipe.kitchen.modifiers = [
        Modifier(type='diversity', max_per_cluster=10,
                 diversity_dimensions=['author'])]
    return recipe


def _cook_overflow(folder):
    """A recomposition over a full pool plus a delta, with a page.

    999 retained candidates and 3 new ones rank as 1,002; the recipe's cap
    shows 40 rows (the 30 visible posts are protected through it); the
    committed pool trims the two hidden candidates past the fixed cap, so
    it is 1,000 and persistable while the ranked union it came from is not.
    """
    recipe = _page_recipe('overflow')
    visible = {str(number) for number in range(970, 1000)}
    retained = [_status(number, fav=0 if str(number) in visible else 100)
                for number in range(1, candmod.DEFAULT_CAP)]
    delta = [_status(number) for number in range(10001, 10004)]
    result, loaded = _cook_pool(
        recipe, retained, folder, 'overflow', delta=delta, visible=visible)
    return retained, delta, visible, result, loaded


def _cook_all_visible_overflow(folder):
    """The other overflow the fixed cap permits: every candidate is a row
    the reader can see, so nothing is trimmed and the committed pool itself
    is past the cap (and not persisted)."""
    recipe = _page_recipe('visible overflow')
    retained = [_status(number) for number in range(1, candmod.DEFAULT_CAP)]
    delta = [_status(number) for number in range(10001, 10004)]
    visible = {str(status.get('id') or '') for status in (*retained, *delta)}
    result, loaded = _cook_pool(
        recipe, retained, folder, 'visible-overflow', delta=delta,
        visible=visible)
    return retained, delta, visible, result, loaded


def _shipped(*argv):
    """(exit code, output) of the audit command as it ships: a subprocess
    running ``bench/feedchef_audit.py``, not a call into its library."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    shipped = os.path.join(here, 'feedchef_audit.py')
    env = {**os.environ, 'GSETTINGS_BACKEND': 'memory'}
    env.setdefault('BABBLE_SRCDIR', os.path.join(here, 'src'))
    run = subprocess.run([sys.executable, shipped, *argv],
                         capture_output=True, text=True, env=env,
                         timeout=120)
    return run.returncode, run.stdout + run.stderr


def _tamper_recomposition(change):
    def mutate(record):
        change(record['recomposition'], record)
    return mutate


def verifier_cases(checks, loaded):
    """What a replay compares before it projects the pages by id: a
    duplicated, missing, extra or reordered post, and another recipe id
    (the replay rebuilds the recipe from its snapshot, so it catches one)."""
    base = loaded.record
    checks('a record equals itself',
           replaymod.first_difference(base, base) is None)

    def duplicate(record):
        record['posts'].append(copy.deepcopy(record['posts'][0]))

    def reorder(record):
        record['posts'][0], record['posts'][1] = (record['posts'][1],
                                                  record['posts'][0])

    def missing(record):
        record['posts'].pop(0)

    def extra(record):
        record['posts'].append({**copy.deepcopy(record['posts'][0]),
                                'id': '1'})

    for label, change, word in (('a duplicated post', duplicate, 'times'),
                                ('a missing post', missing, 'missing'),
                                ('an extra post', extra, 'extra'),
                                ('a pure reorder', reorder, 'moved')):
        other = copy.deepcopy(base)
        change(other)
        found = replaymod.first_difference(base, other)
        checks('%s is a replay difference (%s)'
               % (label, found and found[2]),
               found is not None and found[0] == 'pantry'
               and word in found[2])
    other = copy.deepcopy(base)
    other['merge'] = {'window': 50}
    checks('a merge is not compared by a replay (the UI writes it later)',
           replaymod.first_difference(base, other) is None)
    result = replaymod.replay(_copy(
        loaded, lambda record: record['recipe'].update(id='other-recipe')))
    checks('another recipe id is a replay mismatch (%s)' % result.status,
           result.status == 'mismatch')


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
    verifier_cases(checks, loaded)

    # A full pool plus a delta ranks past the fixed cap. The page it shows
    # is the recipe's 40 rows (the 30 visible posts protected through the
    # person cap), and the committed pool trims only the hidden candidates
    # past the cap: 1,000, which is not the 1,002 the kitchen ranked.
    _retained, _delta, visible, result, overflowed = _cook_overflow(folder)
    record = overflowed.record
    page = record['recomposition']
    shown = set(record['outputs']['order'])
    checks('a refresh ranks the 1,002 candidates and shows its page of 40 '
           '(%d ranked, %d shown, %d protected)'
           % (page['candidate_count'], len(shown), len(shown & visible)),
           page['candidate_count'] == 1002 and len(shown) == 40
           and len(shown & visible) == 30)
    checks('every post visible before the refresh survives in the page (%d)'
           % len(visible), visible <= shown)
    checks('the ranked union is past the disk cap and not persistable '
           '(%r/%r)' % (page['candidate_count'], page['persistable']),
           page['candidate_count'] > page['candidate_cap']
           and page['candidate_cap'] == candmod.DEFAULT_CAP
           and page['overflow'] is True and page['persistable'] is False
           and page['pool_cap'] >= page['candidate_count'])
    checks('the committed pool is the fixed cap and is persistable '
           '(%r/%r/%r)' % (page['committed_candidate_count'],
                          page['committed_overflow'],
                          page['committed_persistable']),
           page['committed_candidate_count'] == candmod.DEFAULT_CAP
           and page['committed_overflow'] is False
           and page['committed_persistable'] is True)
    checks('the result states the committed facts, not the ranked ones',
           result.candidate_count == page['committed_candidate_count']
           and result.overflow is page['committed_overflow']
           and result.persistable is page['committed_persistable']
           and len(result.candidates) == page['committed_candidate_count'])
    checks('an overflowing recomposition still replays identically',
           replaymod.replay(overflowed).status == 'identical')
    facts = validatemod.derived(page, None, record['outputs']['order'])
    checks('the caps of a record are the code\'s, not the record\'s',
           all(facts.get(key) == page[key] for key in (
               'candidate_cap', 'pool_cap', 'disk_cap', 'overflow',
               'persistable', 'committed_candidate_count',
               'committed_overflow', 'committed_persistable', 'evicted_ids')))
    checks('the cut evicts exactly the two hidden candidates past the cap '
           '(%r)' % (facts['evicted_ids'],),
           len(facts['evicted_ids']) == 2
           and facts['evicted_ids'] == page['evicted_ids']
           and not set(facts['evicted_ids']) & (visible | shown)
           and set(facts['evicted_ids']) <= {
               row['id'] for row in page['input']})

    # The other overflow the fixed cap permits: every candidate is visible,
    # so nothing is trimmed and the committed pool itself is over the cap.
    _retained, _delta, visible, result, all_visible = (
        _cook_all_visible_overflow(folder))
    page = all_visible.record['recomposition']
    checks('a pool whose candidates are all visible is not trimmed and is '
           'not persisted (%d)' % page['committed_candidate_count'],
           page['candidate_count'] == 1002
           and page['committed_candidate_count'] == 1002
           and page['committed_overflow'] is True
           and page['committed_persistable'] is False
           and page['evicted_ids'] == []
           and result.candidate_count == 1002)
    checks('and still replays identically',
           replaymod.replay(all_visible).status == 'identical')
    checks('and is sound and PASSes evaluation',
           validatemod.structure(all_visible.record) == []
           and validatemod.consistency(all_visible.record) == []
           and evalmod.evaluate_record(all_visible).ok())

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
    derived_cap_cases(checks, loaded, overflowed)
    protected_heat_cases(checks, folder)
    d4_grouping_cases(checks, folder)


def _raise_candidate_cap(value, _record):
    """A coherent edit: the cap is raised past the count, so the overflow
    flag and the persisted flag become legitimate on the record's face."""
    value['candidate_cap'] = value['candidate_count'] + 1
    value['overflow'] = False
    value['persistable'] = value['candidate_count'] <= value['disk_cap']


def _raise_disk_cap(value, _record):
    """Another coherent edit: the disk bound is raised so a pool past the
    real bound reads as publishable."""
    value['disk_cap'] = value['candidate_count'] + 1
    value['persistable'] = True


def _raise_pool_cap(value, _record):
    value['pool_cap'] = value['pool_cap'] + 1


def _raise_candidate_cap_only(value, _record):
    value['candidate_cap'] = value['candidate_cap'] + 1


def _tampered_log(loaded, change, folder, name):
    record = copy.deepcopy(loaded.record)
    change(record['recomposition'], record)
    return _write(folder, name, loaded, record=record)


def derived_cap_cases(checks, loaded, overflowed):
    """The caps and flags are the code's and the input's, not the record's:
    a coherent cap edit fails the library and the shipped command alike.

    The raised cap is edited on the overflowing record, where raising it
    past the count makes ``overflow`` false and ``persistable`` true on the
    record's face — a coherent story the verifier must still refuse.
    """
    cases = (
        ('a raised candidate cap that clears the overflow',
         _raise_candidate_cap, overflowed),
        ('a disk cap past the cache bound', _raise_disk_cap, loaded),
        ('a candidate cap past the fixed pool cap', _raise_candidate_cap_only,
         loaded),
        ('a pool cap that is not the merge', _raise_pool_cap, loaded),
    )
    for label, change, target in cases:
        bad = _copy(target, _tamper_recomposition(change))
        tally = evalmod.evaluate_record(bad)
        checks('%s fails the record check (%s)'
              % (label, ' '.join(tally.examples['record'])[:70]),
              tally.verdict('record') == 'FAIL')
        checks('%s is not replayed as identical' % label,
              _replay_not_identical(bad))
        path = _tampered_log(
            target, change, os.path.join(os.path.dirname(target.path),
                                         'tampered'), 'session_0_t.json')
        code, printed = _shipped('replay', path)
        checks('the shipped replay refuses %s (exit %d)'
              % (label, code), code == 1 and 'mismatch' in printed)
        code, printed = _shipped('evaluate', path)
        checks('the shipped evaluate refuses %s (exit %d)'
              % (label, code), code == 1 and 'FAIL' in printed)
    original, printed = _shipped('replay', overflowed.path)
    checks('the shipped replay accepts the original overflow (exit %d)'
          % original, original == 0 and 'identical' in printed)
    original, printed = _shipped('evaluate', overflowed.path)
    checks('the shipped evaluate accepts the original overflow (exit %d)'
          % original, original == 0 and 'overall: PASS' in printed)


def protected_heat_cases(checks, folder):
    """A protected heat cut judges only the unprotected posts; the row
    records that count (``judged``), evaluate expects the cut it says,
    and tampering it fails. A row of the older shape (heat-level
    ``protected_kept``, no ``judged``) still evaluates under the rule its
    engine wrote it under."""
    recipe = default_recipe('protected heat')
    recipe.kitchen.modifiers = [
        Modifier(type='heat', percentile_threshold=50)]
    protected = {str(number) for number in range(1, 8)}
    posts = [_status(number, fav=0) for number in range(1, 8)]
    posts += [_status(number, fav=100) for number in range(8, 18)]
    _result, loaded = _cook_pool(
        recipe, posts, folder, 'protected-heat', visible=protected)
    row = loaded.record['heat'][0]
    checks('a protected heat cut judges the 10 unprotected posts only and '
           'records it (%s)' % row,
           row['judged'] == 10 and row['after'] == 12
           and row['before'] == 17 and row['used'] == 50
           and 'protected_kept' not in row)
    tally = evalmod.evaluate_record(loaded)
    checks('an untouched protected-heat recomposition evaluates PASS (%s)'
           % tally.overall(),
           tally.ok() and tally.verdict('heat') == 'PASS'
           and tally.verdict('removal_reasons') == 'PASS')
    checks('and replays identically',
           replaymod.replay(loaded).status == 'identical')
    for label, change in (('a judged count that is not the cut', 9),
                          ('an after that is not the judged cut', 11)):
        bad = _copy(loaded, lambda record, change=change: record['heat'][
            0].update(judged=change)
            if change == 9 else record['heat'][0].update(after=change))
        tally = evalmod.evaluate_record(bad)
        checks('%s fails the heat check' % label,
               tally.verdict('heat') == 'FAIL')
    # A row of the older shape: the whole page judged, the spared count
    # added to the posts hidden — what the engine wrote before this
    # change. The record's own posts (five heat removals) fix its numbers,
    # and its floor was 5 posts: used(50, 17) is 50, the cut hides at
    # most 8 of the page, and the golden row spares 3 of them.
    old_row = {'requested': 50, 'used': 50, 'before': 17, 'after': 12,
               'protected_kept': 3}
    old = _copy(loaded, lambda record: record['heat'].__setitem__(
        0, dict(old_row)))
    tally = evalmod.evaluate_record(old)
    checks('an old-shape row still evaluates under its own rule (%s)'
           % tally.verdict('heat'), tally.verdict('heat') == 'PASS')
    bad = _copy(loaded, lambda record: record['heat'][0].update(
        protected_kept=4))
    tally = evalmod.evaluate_record(bad)
    checks('a judged heat row that claims a spared count fails',
           tally.verdict('heat') == 'FAIL')
    bad_old = _copy(loaded, lambda record: record['heat'].__setitem__(
        0, dict(old_row, protected_kept=9)))
    tally = evalmod.evaluate_record(bad_old)
    checks('a tampered old-shape protected_kept fails the heat check',
           tally.verdict('heat') == 'FAIL')
    fire_step_cases(checks, folder)


def fire_step_cases(checks, folder):
    """Revision 13: the protected posts on the page count toward the page
    minimum, so 6 new posts under Fire over 30 protected stay at Fire. A
    record of revision 12 judged the new posts alone and stepped to Cool;
    the evaluator keeps that rule for it, and the same row in a current
    record fails."""
    recipe = default_recipe('fire step')
    recipe.kitchen.modifiers = [
        Modifier(type='heat', percentile_threshold=90)]
    posts = [_status(number, fav=0) for number in range(1, 31)]
    posts += [_status(number, fav=100) for number in range(31, 37)]
    protected = {str(number) for number in range(1, 31)}
    _result, loaded = _cook_pool(
        recipe, posts, folder, 'fire-step', visible=protected)
    row = loaded.record['heat'][0]
    checks('30 protected + 6 new under Fire stay at Fire (%s)' % row,
           row['used'] == 90 and row['judged'] == 6 and row['after'] == 31)
    tally = evalmod.evaluate_record(loaded)
    checks('and the current record evaluates PASS (%s)' % tally.overall(),
           tally.verdict('heat') == 'PASS')
    cool = dict(row, used=0, after=36)
    checks('the evaluator reads a rev-12 Cool row under the old rule, and '
           'faults it in a current record',
           evalmod._heat_expected(recipe, 36, [cool], 30, 12)[1] == ''
           and evalmod._heat_expected(recipe, 36, [cool], 30, 13)[1] != '')
    bad = _copy(loaded, lambda record: record['heat'][0].update(
        used=0, after=36))
    tally = evalmod.evaluate_record(bad)
    checks('the same Cool row in a current record fails the heat check',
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
