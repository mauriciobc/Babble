# SPDX-License-Identifier: GPL-3.0-or-later
"""What a record must look like, and what it must say about itself, before
anything reads it.

``structure`` is the shape (keys and types), checked first so that nothing
downstream indexes into a record that is not one. ``consistency`` is what
the record claims about its own numbers: every post is selected or removed
once, the summary adds up, and the recomposition's caps and flags are the
ones the input and this build produce (``derived``) rather than the ones
the record would like to have. Both return the problems found, as lines a
person can read; an empty list is a sound record. Neither needs the engine,
the recipe or the sidecar.
"""

from datetime import datetime

from src import postcache
from src.feedchef import audit as auditmod
from src.feedchef import candidates as candmod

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
# ``candidate_*``/``overflow``/``persistable`` describe the ranked input;
# ``committed_*`` describe the pool the source kept after the trim, derived
# from that input plus the trim's evictions and the journal's
# reconciliation. ``reconciliation`` is optional: it exists only when a
# live change landed while the worker ranked the snapshot.
RECOMPOSITION = {
    'mode': str, 'retained': int, 'delta': dict, 'candidate_count': int,
    'candidate_cap': int, 'pool_cap': int, 'disk_cap': int,
    'overflow': bool, 'persistable': bool,
    'committed_candidate_count': int, 'committed_overflow': bool,
    'committed_persistable': bool,
    'previous_scope_id': (str, _NONE), 'newest_scope_id': (str, _NONE),
    'protected': int, 'protected_ids': list, 'cursor': (str, _NONE),
    'has_more': bool, 'cluster_limit': int, 'evicted': int,
    'evicted_ids': list, 'soft_errors': list, 'input': list,
    'origin_counts': dict}
RECOMPOSITION_INPUT = {'id': str, 'origins': list}
# What the candidate journal reconciled into the commit: the requested
# delete target, the ids an edit replaced, the rows that arrived (a stream
# insert, a peek or window emission) and every candidate id a delete
# actually removed (the target and any boost wrapper showing it, hence
# ``deleted`` and ``removed`` may overlap).
RECONCILIATION = {'deleted': list, 'edited': list, 'inserted': list,
                  'removed': list}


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


def _reconciliation(problems, where, value):
    """The shape of a reconciliation, and the one thing its buckets must
    not do: a row that arrived is not also a row this transaction deleted,
    edited or removed. ``deleted`` and ``removed`` may overlap on purpose
    (``removed`` names every candidate id a delete took, the boost wrappers
    included, and the delete target is one of them)."""
    if not _need(problems, where, value, RECONCILIATION):
        return
    found = {}
    for key in RECONCILIATION:
        ids = value[key]
        if not all(isinstance(sid, str) and sid for sid in ids):
            problems.append('%s.%s has an id that is not text'
                            % (where, key))
            continue
        if len(set(ids)) != len(ids):
            problems.append('%s.%s names a post twice' % (where, key))
        found[key] = set(ids)
    if 'inserted' not in found:
        return
    overlap = found['inserted'] & (
        found.get('deleted', set()) | found.get('edited', set())
        | found.get('removed', set()))
    if overlap:
        problems.append('%s.inserted names a post the same transaction '
                        'deleted, edited or removed (%s)'
                        % (where, ', '.join(sorted(overlap)[:3])))


def _recomposition(problems, value):
    """The shape of the additive recomposition object, when there is one."""
    if not _need(problems, 'recomposition', value, RECOMPOSITION):
        return
    if value['mode'] != 'recompose':
        problems.append('recomposition.mode is not recompose')
    if value['retained'] < 0 or value['candidate_count'] < 0 \
            or value['protected'] < 0 or value['evicted'] < 0 \
            or value['committed_candidate_count'] < 0:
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
    elif len(set(value['evicted_ids'])) != len(value['evicted_ids']):
        problems.append('recomposition.evicted_ids names a post twice')
    if 'reconciliation' in value:
        _reconciliation(problems, 'recomposition.reconciliation',
                        value['reconciliation'])
    if 'cap' in value and (not isinstance(value['cap'], int)
                           or isinstance(value['cap'], bool)
                           or value['cap'] < 1):
        problems.append('recomposition.cap is not a positive integer')


def _trim(order, cap, protected):
    """The ids ``CandidatePool.trim`` removes from *order*, in its order.

    The pool keeps *protected*; every other id is a candidate for removal,
    oldest first by the same numeric-aware key as pagination
    (``candidates.id_key``), and protected rows alone over *cap* leave the
    pool over it instead of being cut. The audit may not trust the
    eviction list the record states, so it makes this same cut.
    """
    overflow = len(order) - cap if cap > 0 else len(order)
    if overflow <= 0:
        return []
    kept = set(protected)
    unprotected = [sid for sid in order if sid not in kept]
    return sorted(unprotected, key=candmod.id_key)[:overflow]


def derived(value, reconciliation=None, ranked=None):
    """The caps and flags a recomposition record must have, from its input.

    ``candidate_cap`` is the pool's fixed cap (``candidates.DEFAULT_CAP``)
    and ``disk_cap`` the post cache's bound (``postcache.MAX_POSTS``): both
    are this build's constants, not something a record may choose, or a
    record could raise a cap and make its own overflow or unpublishability
    disappear. ``overflow`` and ``persistable`` follow from the candidate
    count against them, and ``pool_cap`` from the merge the record says it
    made: the working pool is never smaller than the retained candidates
    plus the deltas it merged (``refresh.recompose``), nor than the
    candidates it ranks or the posts it protected.

    Only the *input*, the ranked rows and the reconciliation are read: the
    candidates' ids in order, the ids the kitchen returned, the counts, the
    retained count, the delta per source, the protected ids and what the
    journal changed. Nothing here trusts a fact the record states about its
    own pool — least of all ``evicted_ids``, which is checked rather than
    believed: a record could add a real hidden candidate to it and lower its
    committed count to excuse the difference.

    The committed pool is derived by *making the cuts the source makes*:
    the ranked union is trimmed to the fixed cap with the protected ids and
    the returned rows kept (``refresh.recompose``), the reconciliation's
    removals and insertions are applied, and the result is trimmed once
    more with the protected ids and the rows now on screen
    (``feedchefrefreshsource``). The first cut's and the second cut's ids
    are the evictions the record may name; the surviving count and its two
    flags are the committed facts. A retained hidden candidate that
    resurfaces in ``inserted`` is deduplicated by the set, not counted
    twice.
    """
    def count(key, source=value):
        found = source.get(key) if isinstance(source, dict) else None
        return found if isinstance(found, int) and not isinstance(
            found, bool) and found > 0 else 0

    def ids(key, source):
        values = source.get(key) if isinstance(source, dict) else None
        return [str(value) for value in values or ()
                if isinstance(value, (str, int))
                and not isinstance(value, bool) and str(value)]

    candidate_count = count('candidate_count')
    rows = value.get('input') if isinstance(value, dict) else None
    if isinstance(rows, list):
        # The input is what was ranked: a count the record states is not
        # evidence about the pool.
        candidate_count = len(rows)
    retained = count('retained')
    protected = count('protected')
    delta = value.get('delta') if isinstance(value, dict) else None
    delta = delta if isinstance(delta, dict) else {}
    fetched = sum(count(label, delta)
                  for label in ('scope', 'hashtag', 'focus'))
    candidate_cap = candmod.DEFAULT_CAP
    disk_cap = postcache.MAX_POSTS
    # The reconciliation may be nested (the source writes it beside the
    # committed facts) or top-level (a record from before it was nested).
    if not isinstance(reconciliation, dict):
        reconciliation = value.get('reconciliation')
        reconciliation = reconciliation if isinstance(
            reconciliation, dict) else {}
    removed = set(ids('removed', reconciliation))
    inserted = ids('inserted', reconciliation)
    inputs = [str(row.get('id') or '') for row in rows or ()
              if isinstance(row, dict) and str(row.get('id') or '')]
    returned = [str(sid) for sid in (ranked or ()) if str(sid)]
    protected_ids = set(ids('protected_ids', value))
    # The cut the worker makes before it writes the record.
    first = _trim(inputs, candidate_cap, protected_ids | set(returned))
    evicted = set(first)
    ranked_pool = [sid for sid in inputs if sid not in evicted]
    # The journal's transaction, then the cut the source makes at commit.
    pool = [sid for sid in ranked_pool if sid not in removed]
    seen = set(pool)
    for sid in inserted:
        if sid not in removed and sid not in seen:
            pool.append(sid)
            seen.add(sid)
    on_screen = (set(returned) | set(inserted)) - removed
    second = _trim(pool, candidate_cap, protected_ids | on_screen)
    committed = len(pool) - len(second)
    return {
        'candidate_cap': candidate_cap,
        'pool_cap': max(candidate_cap, candidate_count, protected,
                        retained + fetched),
        'disk_cap': disk_cap,
        'overflow': candidate_count > candidate_cap,
        'persistable': candidate_count <= disk_cap,
        'committed_candidate_count': committed,
        'committed_overflow': committed > candidate_cap,
        'committed_persistable': committed <= disk_cap,
        'evicted_ids': first + second,
        'first_evicted': first,
    }


def _recomposition_consistent(record, problems):
    """What a recomposition says about its own input that cannot be true."""
    value = record.get('recomposition')
    if value is None:
        return
    input_ids = [entry['id'] for entry in value['input']]
    known = set(input_ids)
    post_ids = [entry['id'] for entry in record['posts']]
    if value['candidate_count'] != len(input_ids):
        problems.append('recomposition.candidate_count is %d, the input '
                        'has %d posts' % (value['candidate_count'],
                                          len(input_ids)))
    # The combined input is the pool that was ranked; the record's posts
    # are the page it produced. A hidden candidate is a candidate without
    # being a post, so a post must be one of the input, never a stranger.
    extra = [sid for sid in post_ids if sid not in known]
    if extra:
        problems.append('the record has %d post(s) that are not in the '
                        'recomposition input (e.g. %s)'
                        % (len(extra), extra[0][-6:]))
    if value['candidate_count'] != record['summary']['pantry_in']:
        problems.append('summary.pantry_in is %r, the combined input has %d '
                        'posts' % (record['summary']['pantry_in'],
                                   value['candidate_count']))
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
    top = record.get('reconciliation')
    nested = value.get('reconciliation')
    if isinstance(top, dict) and isinstance(nested, dict) and top != nested:
        problems.append('the record and its recomposition do not carry the '
                        'same reconciliation')
    expected = derived(value, top if isinstance(top, dict) else nested,
                       record['outputs']['order'])
    if value['candidate_cap'] != expected['candidate_cap']:
        problems.append('recomposition.candidate_cap is %r, not the fixed '
                        'pool cap (%d)' % (value['candidate_cap'],
                                           expected['candidate_cap']))
    if value['pool_cap'] != expected['pool_cap']:
        problems.append('recomposition.pool_cap is %r, not what the merge '
                        'of the input needs (%d)'
                        % (value['pool_cap'], expected['pool_cap']))
    if value['disk_cap'] != expected['disk_cap']:
        problems.append('recomposition.disk_cap is %r, not the cache bound '
                        '(%d)' % (value['disk_cap'], expected['disk_cap']))
    if value['overflow'] != expected['overflow']:
        problems.append('recomposition.overflow is not the candidate count '
                        'past the fixed pool cap')
    if value['persistable'] != expected['persistable']:
        problems.append('recomposition.persistable is not the candidate '
                        'count against the disk cap')
    if value['committed_candidate_count'] != expected[
            'committed_candidate_count']:
        problems.append('recomposition.committed_candidate_count is %r, the '
                        'cuts the ranked union and its history make leave %d'
                        % (value['committed_candidate_count'],
                           expected['committed_candidate_count']))
    if value['committed_overflow'] != expected['committed_overflow']:
        problems.append('recomposition.committed_overflow is not the '
                        'committed count past the fixed cap')
    if value['committed_persistable'] != expected['committed_persistable']:
        problems.append('recomposition.committed_persistable is not the '
                        'committed count against the disk cap')
    if value['evicted'] != len(value['evicted_ids']):
        problems.append('recomposition.evicted is not the ids it says it '
                        'evicted')
    # The evictions are checked against the cuts the input and the history
    # imply, never believed: an eviction the cuts do not make is a way to
    # lower the committed count after the fact.
    claimed = list(value['evicted_ids'])
    allowed = expected['evicted_ids']
    reconciled = isinstance(top, dict) or isinstance(nested, dict)
    if not set(claimed) <= set(allowed):
        problems.append('recomposition.evicted_ids names a post the fixed '
                        'cap and the protected rows do not evict (%s)'
                        % ', '.join(sorted(set(claimed) - set(allowed),
                                           key=candmod.id_key)[:3]))
    elif reconciled and claimed != allowed:
        # With a reconciliation, the source also trims after the journal,
        # and a live change may have trimmed once without recording it; the
        # worker's own cut must still be there, and nothing outside the two
        # cuts may be. A record whose pool could not have been trimmed
        # without a journal (below) must name the cut exactly.
        if not set(expected['first_evicted']) <= set(claimed):
            problems.append('recomposition.evicted_ids does not name the '
                            'posts the ranked union evicted')
    elif claimed != allowed:
        problems.append('recomposition.evicted_ids is not the evictions of '
                        'the ranked union (%d claimed, %d derived)'
                        % (len(claimed), len(allowed)))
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
    if 'heat' in record and any(
            'trimmed' in row and not isinstance(row['trimmed'], bool)
            for row in record['heat']):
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
    if 'reconciliation' in record:
        _reconciliation(problems, 'reconciliation', record['reconciliation'])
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
    # A recomposition's ``pantry_in`` is the combined input it ranked, which
    # is not the page it recorded: `_recomposition_consistent` holds it to
    # the input's count instead. An ordinary cook records every post it
    # merged, so there the two are the same.
    recomposition = record.get('recomposition')
    if not isinstance(recomposition, dict):
        if summary['pantry_in'] != len(posts):
            problems.append('summary.pantry_in is %d, the record has %d posts'
                            % (summary['pantry_in'], len(posts)))
        if summary['pantry_in'] != len(order) + sum(
                summary['by_reason'].values()):
            problems.append('summary.pantry_in is not selected plus the '
                            'removals')
    if summary['selected'] != len(order):
        problems.append('summary.selected is %d, outputs.order has %d'
                        % (summary['selected'], len(order)))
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
    # The sources name the combined input, so a recomposition may list a
    # hidden candidate that is not one of the recorded posts.
    known = set(by_id)
    if isinstance(recomposition, dict):
        known |= {str(row.get('id') or '')
                  for row in recomposition.get('input') or ()
                  if isinstance(row, dict)}
    for slot in slots:
        if isinstance(slot, str) and slot not in known:
            problems.append('a source lists a post (%s) that is not in '
                            'posts' % slot[-6:])
            break
    return problems
