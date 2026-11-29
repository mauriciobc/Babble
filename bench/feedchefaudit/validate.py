# SPDX-License-Identifier: GPL-3.0-or-later
"""What a record must look like, and what it must say about itself, before
anything reads it.

``structure`` is the shape (keys and types), checked first so that nothing
downstream indexes into a record that is not one. ``consistency`` is what
the record claims about its own numbers: every post is selected or removed
once, and the summary adds up. Both return the problems found, as lines a
person can read; an empty list is a sound record. Neither needs the engine,
the recipe or the sidecar.
"""

from datetime import datetime

from src.feedchef import audit as auditmod

_NONE = type(None)
_NUM = (int, float)
STATUSES = ('ok', 'peek', 'shown', 'failed', 'cancelled')

TOP = {'schema': int, 'engine_rev': int, 'session_id': str, 'cook_id': str,
       'page_index': int, 'hop': int, 'cursor_in': (str, _NONE),
       'cursor_out': (str, _NONE), 'app': dict, 'recipe': dict,
       'account': dict, 'clock': dict, 'env': dict, 'params': dict,
       'sources': dict, 'outcome': dict, 'summary': dict, 'outputs': dict,
       'posts': list}
RECIPE = {'id': str, 'hash': str, 'snapshot': dict}
ENV = {'self_id': str, 'native_bluesky': bool, 'viewer_filter': bool,
       'follow': dict, 'trends': dict, 'local_heat': dict}
SUMMARY = {'raw_fetched': int, 'pantry_in': int, 'duplicates': int,
           'no_id': int, 'selected': int, 'guard_checked': int,
           'by_reason': dict}
POST = {'id': str, 'cid': str, 'origin': str, 'also_in': list,
        'facts': dict, 'follow': dict, 'viewer': (str, _NONE),
        'rules': dict, 'sent': (dict, _NONE), 'score': (dict, _NONE),
        'removal': (dict, _NONE), 'rank': int}
FACTS = {'created_w': (str, _NONE), 'created_c': (str, _NONE),
         'fav': _NUM, 'reblog': _NUM, 'reply': _NUM, 'tags': list,
         'lang': (str, _NONE), 'media': int, 'alt': int, 'sensitive': bool,
         'text_len': int, 'text_ref': str, 'text_sha256': str,
         'author_id': (str, _NONE), 'booster_id': (str, _NONE),
         'boost': bool}
SCORE = {'base': _NUM, 'fresh': _NUM, 'sent': _NUM, 'trend': _NUM,
         'final': (*_NUM, _NONE)}
# The additive facts of a refresh (stages.recompose). Stable fields are
# recomputed by a replay; the rest are what this refresh's fetches saw.
RECOMPOSITION = {
    'mode': str, 'retained': int, 'delta': dict, 'candidate_count': int,
    'candidate_cap': int, 'pool_cap': int, 'disk_cap': int,
    'overflow': bool, 'persistable': bool,
    'previous_scope_id': (str, _NONE), 'newest_scope_id': (str, _NONE),
    'protected': int, 'protected_ids': list, 'cursor': (str, _NONE),
    'has_more': bool, 'cluster_limit': int, 'evicted': int,
    'evicted_ids': list, 'soft_errors': list, 'input': list,
    'origin_counts': dict}
RECOMPOSITION_INPUT = {'id': str, 'origins': list}


def _typed(value, kinds):
    kinds = kinds if isinstance(kinds, tuple) else (kinds,)
    if isinstance(value, bool) and bool not in kinds:
        return False
    return isinstance(value, kinds)


def _need(problems, where, obj, spec):
    """Whether *obj* is an object with every key of *spec*, typed."""
    if not isinstance(obj, dict):
        problems.append('%s is not an object' % where)
        return False
    sound = True
    for key, kinds in spec.items():
        if key not in obj:
            problems.append('%s has no %s' % (where, key))
            sound = False
        elif not _typed(obj[key], kinds):
            problems.append('%s.%s has the wrong type' % (where, key))
            sound = False
    return sound


def _snapshot(problems, snapshot):
    meta, pantry = snapshot.get('meta'), snapshot.get('pantry')
    if not (isinstance(meta, dict) and isinstance(meta.get('name'), str)):
        problems.append('recipe.snapshot has no meta.name')
    if not (isinstance(pantry, dict) and isinstance(pantry.get('scope'),
                                                      str)):
        problems.append('recipe.snapshot has no pantry.scope')


def _post(problems, index, entry):
    where = 'posts[%d]' % index
    if not _need(problems, where, entry, POST):
        return
    _need(problems, where + '.facts', entry['facts'], FACTS)
    if not _need(problems, where + '.follow', entry['follow'],
                 {'verdict': str}):
        return
    group = entry.get('cluster')
    if group is not None:
        _need(problems, where + '.cluster', group,
              {'id': int, 'medoid': str})
    for key, spec in (('score', SCORE), ('removal', {
            'stage': str, 'reason': str, 'also': list}), ('sent', {
            'engine': object, 'score': (*_NUM, _NONE)})):
        if entry[key] is not None:
            _need(problems, '%s.%s' % (where, key), entry[key], spec)
    if not all(isinstance(rule, str) for rule in entry['rules'].values()):
        problems.append('%s.rules has the wrong type' % where)


def _sources(problems, sources):
    scope, tags, focus = (sources.get('scope'), sources.get('hashtag'),
                          sources.get('focus'))
    cache = sources.get('cache')
    if not (isinstance(scope, list) and isinstance(tags, dict)
            and isinstance(focus, dict)
            and all(isinstance(v, list) for v in (*tags.values(),
                                                  *focus.values()))):
        problems.append('sources has the wrong shape')
    # A recomposition adds the cache list; an ordinary record has none.
    if cache is not None and not isinstance(cache, list):
        problems.append('sources.cache has the wrong type')


def _recomposition(problems, value):
    """The shape of the additive recomposition object, when there is one."""
    if not _need(problems, 'recomposition', value, RECOMPOSITION):
        return
    if value['mode'] != 'recompose':
        problems.append('recomposition.mode is not recompose')
    if value['retained'] < 0 or value['candidate_count'] < 0 \
            or value['protected'] < 0 or value['evicted'] < 0:
        problems.append('recomposition has a negative count')
    if value['cluster_limit'] < 1:
        problems.append('recomposition.cluster_limit is not positive')
    for key in ('candidate_cap', 'pool_cap', 'disk_cap'):
        if value[key] < 1:
            problems.append('recomposition.%s is not positive' % key)
    if any(not isinstance(count, int) or isinstance(count, bool)
           or count < 0 for count in value['delta'].values()):
        problems.append('recomposition.delta has a count that is not a '
                        'non-negative integer')
    if not all(isinstance(name, str) and not isinstance(count, bool)
               and isinstance(count, int) and count >= 0
               for name, count in value['origin_counts'].items()):
        problems.append('recomposition.origin_counts is not a count per '
                        'origin')
    seen_ids = set()
    for index, entry in enumerate(value['input']):
        where = 'recomposition.input[%d]' % index
        if not _need(problems, where, entry, RECOMPOSITION_INPUT):
            continue
        if not entry['id']:
            problems.append('%s has no id' % where)
        elif entry['id'] in seen_ids:
            problems.append('%s names a post twice' % where)
        seen_ids.add(entry['id'])
        if not entry['origins'] or not all(
                isinstance(origin, str) and origin
                for origin in entry['origins']):
            problems.append('%s has no usable origin' % where)
    seen_protected = set()
    for sid in value['protected_ids']:
        if not isinstance(sid, str) or not sid:
            problems.append('recomposition.protected_ids has an id that is '
                            'not text')
            break
        if sid in seen_protected:
            problems.append('recomposition.protected_ids names a post twice')
            break
        seen_protected.add(sid)
    if not all(isinstance(error, str) for error in value['soft_errors']):
        problems.append('recomposition.soft_errors has a message that is '
                        'not text')
    if not all(isinstance(sid, str) and sid for sid in value['evicted_ids']):
        problems.append('recomposition.evicted_ids has an id that is not '
                        'text')
    if 'cap' in value and (not isinstance(value['cap'], int)
                           or isinstance(value['cap'], bool)
                           or value['cap'] < 1):
        problems.append('recomposition.cap is not a positive integer')


def _recomposition_consistent(record, problems):
    """What a recomposition says about its own input that cannot be true."""
    value = record.get('recomposition')
    if value is None:
        return
    input_ids = [entry['id'] for entry in value['input']]
    post_ids = [entry['id'] for entry in record['posts']]
    if value['candidate_count'] != len(input_ids):
        problems.append('recomposition.candidate_count is %d, the input '
                        'has %d posts' % (value['candidate_count'],
                                          len(input_ids)))
    if set(input_ids) != set(post_ids):
        problems.append('the recomposition input is not every post of the '
                        'record')
    if value['candidate_count'] != record['summary']['pantry_in']:
        problems.append('recomposition.candidate_count is not the posts of '
                        'the pantry')
    protected = set(value['protected_ids'])
    kept = sum(1 for sid in input_ids if sid in protected)
    if value['protected'] != kept:
        problems.append('recomposition.protected is %d, %d of its protected '
                        'ids are in the input' % (value['protected'], kept))
    if protected - set(input_ids):
        problems.append('recomposition.protected_ids names a post that is '
                        'not in the input')
    if value['retained'] > value['candidate_count']:
        problems.append('recomposition.retained is more than the candidates '
                        'it ranked')
    if value['pool_cap'] < value['candidate_count'] \
            or value['pool_cap'] < value['candidate_cap']:
        problems.append('recomposition.pool_cap is smaller than what it '
                        'merged')
    if value['overflow'] != (
            value['candidate_count'] > value['candidate_cap']):
        problems.append('recomposition.overflow is not the candidate count '
                        'past the pool cap')
    if value['persistable'] != (
            value['candidate_count'] <= value['disk_cap']):
        problems.append('recomposition.persistable is not the candidate '
                        'count against the disk cap')
    if value['evicted'] != len(value['evicted_ids']):
        problems.append('recomposition.evicted is not the ids it says it '
                        'evicted')
    if 'retained' in value['delta'] \
            and value['delta']['retained'] != value['retained']:
        problems.append('recomposition.delta.retained is not the retained '
                        'count')
    counts = {}
    for entry in value['input']:
        for origin in entry['origins']:
            counts[origin] = counts.get(origin, 0) + 1
    if value['origin_counts'] != counts:
        problems.append('recomposition.origin_counts is not the origins of '
                        'the input')
    if value['cursor'] != record['cursor_out']:
        problems.append('recomposition.cursor is not the page cursor')


def structure(record):
    """The problems with the shape of *record* (empty when it is sound).
    Stops at the first level that is broken, so the lines stay few."""
    problems = []
    if not isinstance(record, dict):
        return ['the audit record is not an object']
    if not _need(problems, 'the record', record, TOP):
        return problems
    if not (_need(problems, 'recipe', record['recipe'], RECIPE)
            and _need(problems, 'env', record['env'], ENV)
            and _need(problems, 'summary', record['summary'], SUMMARY)
            and _need(problems, 'outputs', record['outputs'],
                      {'order': list, 'author_counts_out': dict})
            and _need(problems, 'outcome', record['outcome'],
                      {'status': str, 'error': str})
            and _need(problems, 'params', record['params'],
                      {'count': int, 'author_counts_in': dict})
            and _need(problems, 'account', record['account'],
                      {'id': str, 'instance': str})
            and _need(problems, 'clock', record['clock'],
                      {'now_utc': (str, _NONE)})):
        return problems
    _snapshot(problems, record['recipe']['snapshot'])
    _sources(problems, record['sources'])
    # Revision 3 added these; a record of revision 2 has none of them.
    for where, key in (('params', 'instance_counts_in'),
                       ('outputs', 'instance_counts_out')):
        if key in record[where] and not isinstance(record[where][key], dict):
            problems.append('%s.%s has the wrong type' % (where, key))
    if 'cluster' in record and not _need(
            problems, 'cluster', record['cluster'],
            {'status': str, 'n': int, 'k': int, 'strategy': str,
             'max_per': int, 'init': str, 'seed': int, 'weights': list}):
        return problems
    if 'heat' in record and not (isinstance(record['heat'], list) and all(
            _need(problems, 'heat', row, {
                'requested': _NUM, 'used': _NUM, 'before': int,
                'after': int}) for row in record['heat'])):
        problems.append('heat has the wrong shape')
        return problems
    if 'fresh_fallback' in record and record['fresh_fallback'] is not True:
        problems.append('fresh_fallback has the wrong shape')
    if 'variant' in record and not _need(
            problems, 'variant', record['variant'],
            {'id': str, 'seed': int, 'original': str, 'proposed': str}):
        return problems
    if 'recomposition' in record:
        _recomposition(problems, record['recomposition'])
        if len(problems) > 8:
            return problems
    if record['outcome']['status'] not in STATUSES:
        problems.append('outcome.status is not one of %s' % ', '.join(
            STATUSES))
    if not all(isinstance(sid, str) for sid in record['outputs']['order']):
        problems.append('outputs.order has an id that is not text')
    status = record['outcome']['status']
    if status == 'shown' and 'merge' not in record:
        problems.append('a shown peek has no merge')
    elif 'merge' in record and not (_need(problems, 'merge', record['merge'], {
            'window': int, 'size': int, 'inserted': list, 'head': list,
            'order': str, 'keys': list}) and status == 'shown'):
        problems.append('merge is only for a peek that was shown')
    if record['outcome']['status'] in auditmod.FINISHED:
        try:
            datetime.fromisoformat(record['clock']['now_utc'])
        except (TypeError, ValueError):
            problems.append('the clock is not a date')
    for index, entry in enumerate(record['posts']):
        _post(problems, index, entry)
        if len(problems) > 8:
            break
    return problems


def _selected(record, problems, by_id):
    """The posts the order names must be posts of the record, once each,
    scored, kept and ranked as the order says."""
    order = record['outputs']['order']
    if len(set(order)) != len(order):
        problems.append('outputs.order names a post twice')
    for position, sid in enumerate(order):
        entry = by_id.get(sid)
        if entry is None:
            problems.append('outputs.order names a post (%s) that is not in '
                            'posts' % sid[-6:])
            continue
        if entry['removal'] is not None:
            problems.append('post %s is selected and removed' % sid[-6:])
        if entry['rank'] != position:
            problems.append('post %s has rank %d, its place in the order '
                            'is %d' % (sid[-6:], entry['rank'], position))
        if entry['score'] is None or entry['score']['final'] is None:
            problems.append('selected post %s has no score' % sid[-6:])


def _removed(record, problems, entry, counted):
    removal = entry['removal']
    tail = entry['id'][-6:]
    if removal is None:
        problems.append('post %s is neither selected nor removed' % tail)
        return
    reason = removal['reason']
    if not auditmod.is_reason(reason) or not all(
            isinstance(also, str) and auditmod.is_reason(also)
            for also in removal['also']):
        problems.append('post %s has a removal reason that is not in the '
                        'closed set' % tail)
        return
    counted[reason] = counted.get(reason, 0) + 1
    if entry['rank'] != -1:
        problems.append('removed post %s has rank %d' % (tail,
                                                        entry['rank']))
    viewer = entry['viewer']
    asked = record['env']['viewer_filter']
    if reason == 'viewer_hide' and not (asked and viewer == 'hidden'):
        problems.append('post %s was removed by the viewer filter, which '
                        'the record does not show it hid' % tail)
    elif reason != 'viewer_hide' and viewer == 'hidden':
        problems.append('post %s is marked hidden by the viewer filter but '
                        'removed for %s' % (tail, reason))


def consistency(record):
    """What a structurally sound record says that cannot be true."""
    problems = []
    status = record['outcome']['status']
    posts = record['posts']
    order = record['outputs']['order']
    # Both are written from the one account id the engine was built with
    # (the account key's id, or self_id when the key has none); a replay
    # is built from the record's own account and cannot tell.
    if str(record['account'].get('id')) != record['env']['self_id']:
        problems.append('account.id is not env.self_id')
    if status == 'failed' and (order or any(
            entry['rank'] >= 0 for entry in posts)):
        return problems + ['failed cook with output']
    if status not in auditmod.FINISHED:
        return problems
    by_id = {}
    for entry in posts:
        if entry['id'] in by_id:
            problems.append('post %s is in the record twice'
                            % entry['id'][-6:])
        by_id[entry['id']] = entry
    summary = record['summary']
    _selected(record, problems, by_id)
    _recomposition_consistent(record, problems)
    selected = set(order)
    counted = {}
    for entry in posts:
        if entry['id'] not in selected:
            _removed(record, problems, entry, counted)
        elif entry['viewer'] == 'hidden':
            problems.append('post %s is selected and hidden' % entry['id'][-6:])
    if not record['env']['viewer_filter'] and any(
            entry['viewer'] is not None for entry in posts):
        problems.append('a post has a viewer verdict but there was no '
                        'viewer filter')
    if summary['pantry_in'] != len(posts):
        problems.append('summary.pantry_in is %d, the record has %d posts'
                        % (summary['pantry_in'], len(posts)))
    if summary['selected'] != len(order):
        problems.append('summary.selected is %d, outputs.order has %d'
                        % (summary['selected'], len(order)))
    if summary['pantry_in'] != len(order) + sum(summary['by_reason'].values()):
        problems.append('summary.pantry_in is not selected plus the removals')
    if summary['by_reason'] != counted:
        problems.append('summary.by_reason is not the removals counted')
    if counted.get('cluster_cap') and (record.get('cluster') or {}).get(
            'status') != 'ok':
        problems.append('posts were removed by the grouping, which the '
                        'record does not show ran')
    guard = sum(count for reason, count in counted.items()
                if reason.startswith('guard:'))
    if summary['guard_checked'] != len(order) + guard:
        problems.append('summary.guard_checked is %d, the guard was given '
                        '%d posts' % (summary['guard_checked'],
                                      len(order) + guard))
    sources = record['sources']
    slots = [*sources['scope'], *(slot for found in sources['hashtag'].values()
                                  for slot in found),
             *(slot for found in sources['focus'].values()
               for slot in found)]
    if isinstance(sources.get('cache'), list):
        slots.extend(sources['cache'])
    if summary['raw_fetched'] != len(slots):
        problems.append('summary.raw_fetched is %d, the sources list %d'
                        % (summary['raw_fetched'], len(slots)))
    for slot in slots:
        if isinstance(slot, str) and slot not in by_id:
            problems.append('a source lists a post (%s) that is not in '
                            'posts' % slot[-6:])
            break
    return problems
