# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay of one audit record through the real FeedEngine.

The record holds every input of the page: the posts and where each came
from, the clock, the trends, the follow verdicts, the viewer's hides (the
user's filters are not replayable, their verdicts are recorded) and the
sentiment each post was judged with. The engine is built over fake fetches
that hand those back, and the record it then writes is compared with the
one it replays: same posts, same reasons, same order, same scores, bit for
bit. Nothing about the comparison is loosened to make a record pass.
"""

import collections
import contextlib
import tempfile
from datetime import datetime

from src.feedchef import audit as auditmod
from src.feedchef import cluster as clustermod
from src.feedchef import langguess
from src.feedchef import decisionlog, kitchen as kitchenmod
from src.feedchef import network_reach as reachmod
from src.feedchef import pantry as pantrymod
from src.feedchef import refresh as refreshmod
from src.feedchef.engine import FeedEngine
from feedchefaudit import validate as validatemod
from feedchefaudit.records import (LogError, Rebuilt, check_replayable,
                                   patched)

# What a mismatch names, from the earliest stage on.
_FIELD_STAGE = (('origin', 'pantry'), ('also_in', 'pantry'),
                ('facts', 'facts'), ('follow', 'reach'), ('viewer', 'viewer'),
                ('rules', 'rules'),
                ('sent', 'sentiment'), ('score', 'kitchen'),
                ('cluster', 'kitchen'),
                ('removal', 'removal'), ('rank', 'order'))
# What a recomposition record says that a replay can compute again from
# the recorded input: the derived caps and flags (``validate.derived``) as
# well as the counts, protection and bound. The rest (what its fetches
# returned, what the pool evicted, what failed softly) is history a replay
# must not rerun, so it is normalized out of the comparison.
_RECOMPOSITION_STABLE = ('mode', 'candidate_count', 'candidate_cap',
                         'pool_cap', 'disk_cap', 'protected',
                         'protected_ids', 'cursor', 'has_more',
                         'cluster_limit', 'overflow', 'persistable',
                         'committed_candidate_count', 'committed_overflow',
                         'committed_persistable',
                         'input', 'origin_counts')

# What a replay reproduces from the record besides its pages: the account
# id, the params and the recipe's id. A tampered one is a mismatch; the
# merge stays out (the UI writes it after a peek is shown, and
# ``record_violations`` judges it).
_STABLE = ('account', 'params', 'recipe')
# The derived facts a replay recomputes and writes into the record it makes,
# so a coherent edit of any of them is a mismatch (``validate.derived``).
# The eviction list and the reconciliation itself stay out: they are
# history, and the committed facts are derived from them.
_DERIVED = ('candidate_cap', 'pool_cap', 'disk_cap', 'overflow',
            'persistable', 'committed_candidate_count', 'committed_overflow',
            'committed_persistable')


class Result:
    """status: identical | mismatch | skipped (nothing to replay)."""

    def __init__(self, status, detail='', partial=0, drift=(), stage='',
                 unverified=0):
        self.status = status
        self.detail = detail
        self.partial = partial
        # Posts whose text is not the one the record was made with (the
        # sidecar is gone or was changed): a replay of them is not proof.
        self.unverified = unverified
        self.drift = list(drift)
        self.stage = stage


def _entry_view(entry, unreliable):
    facts = dict(entry['facts'])
    facts.pop('text_ref', None)
    # A guess that drifts is a warning (Rebuilt.guess_drift), not a
    # mismatch: the replay feeds the recorded one back.
    facts.pop('lang_guess', None)
    if unreliable:
        facts.pop('text_len', None)
        facts.pop('text_sha256', None)
    return {**entry, 'facts': facts}


def _field(key, left, right):
    """Where two values of a post differ, by name only: a replay's report
    is pasted into issues and holds none of what the post says."""
    if isinstance(left, dict) and isinstance(right, dict):
        for name in sorted({*left, *right}):
            if left.get(name) != right.get(name):
                return '%s.%s' % (key, name)
    return key


def _page_view(record):
    """The page's grouping record without the library versions (a version
    that differs is not a difference of the page: see ``_versions``)."""
    page = record.get('cluster')
    if not isinstance(page, dict):
        return page
    return {key: value for key, value in page.items() if key != 'versions'}


def _versions(record):
    """What differs between the libraries the record was made with and the
    ones here, as a sentence; '' when nothing does."""
    found = []
    page = record.get('cluster')
    if isinstance(page, dict) and isinstance(page.get('versions'), dict):
        now = clustermod.versions()
        for name, then in page['versions'].items():
            if then != now.get(name):
                found.append('%s %s recorded, %s here' % (
                    name, then or '?', now.get(name) or '?'))
    guess = (record.get('env') or {}).get('lang_guess') or {}
    if guess.get('version') and guess['version'] != langguess.version():
        found.append('py3langid %s recorded, %s here' % (
            guess['version'], langguess.version() or '?'))
    return ', '.join(found)


def _stable(record, key):
    value = record.get(key)
    if key in ('account', 'recipe'):
        return (value or {}).get('id')
    return value


def _list_difference(ours, theirs):
    """(post id, what) of the first difference between two id lists."""
    left, right = collections.Counter(ours), collections.Counter(theirs)
    for sid in dict.fromkeys(ours + theirs):
        if left[sid] == right[sid]:
            continue
        if not right[sid]:
            return sid, 'missing from the replay (recorded, not replayed)'
        if not left[sid]:
            return sid, 'extra in the replay (replayed, not recorded)'
        return sid, 'listed %d times in the record, %d in the replay' % (
            left[sid], right[sid])
    index = next(at for at, pair in enumerate(zip(ours, theirs, strict=True))
                 if pair[0] != pair[1])
    return ours[index], 'moved: the lists differ at position %d' % index


def _heat_pairs(recorded, replayed):
    """(recorded, replayed) heat rows a replay compares, row by row. The
    ``judged`` count is part of a current row and compared when both
    sides have it; a record from before it has none while a fresh replay
    writes one, so the key is then ignored — the cut's own before/after
    say whatever it changed."""
    recorded = list(recorded or ())
    replayed = list(replayed or ())
    pairs = []
    for index in range(max(len(recorded), len(replayed))):
        mine = dict(recorded[index]) if index < len(recorded) else None
        theirs = dict(replayed[index]) if index < len(replayed) else None
        if mine is not None and 'judged' not in mine \
                and theirs is not None:
            theirs.pop('judged', None)
        pairs.append((mine, theirs))
    return pairs


def first_difference(recorded, replayed, unreliable=()):
    """(stage, post id, what) of the first difference between two records,
    or None when they agree on everything a replay reproduces."""
    ours = [entry['id'] for entry in recorded['posts']]
    theirs = [entry['id'] for entry in replayed['posts']]
    if ours != theirs:
        # A post twice, or in another place, would vanish into the dicts
        # below: compare the lists themselves, as multisets and then in
        # order.
        return 'pantry', *_list_difference(ours, theirs)
    for key in _STABLE:
        if _stable(recorded, key) != _stable(replayed, key):
            return 'pantry', '', '%s differs' % key
    mine = {entry['id']: entry for entry in recorded['posts']}
    other = {entry['id']: entry for entry in replayed['posts']}
    for sid, entry in mine.items():
        left = _entry_view(entry, sid in unreliable)
        right = _entry_view(other[sid], sid in unreliable)
        for key, stage in _FIELD_STAGE:
            if left.get(key) != right.get(key):
                return stage, sid, '%s differs' % _field(
                    key, left.get(key), right.get(key))
    if recorded['sources'] != replayed['sources']:
        return 'pantry', '', 'sources differ'
    for key in ('summary', 'outputs'):
        if recorded[key] != replayed[key]:
            name = next(name for name in recorded[key]
                        if recorded[key][name] != replayed[key].get(name))
            return 'order' if name == 'order' else 'summary', '', \
                '%s.%s differs' % (key, name)
    for key in ('trends', 'local_heat'):
        if recorded['env'][key] != replayed['env'][key]:
            return 'kitchen', '', 'env.%s differs' % key
    if any(mine != theirs for mine, theirs
           in _heat_pairs(recorded.get('heat'), replayed.get('heat'))):
        return 'kitchen', '', 'heat differs'
    if recorded.get('fresh_fallback') != replayed.get('fresh_fallback'):
        return 'kitchen', '', 'fresh_fallback differs'
    if recorded.get('variant') != replayed.get('variant'):
        return 'summary', '', 'variant differs'
    recomposition = _recomposition_difference(recorded, replayed)
    if recomposition:
        return 'summary', '', recomposition
    if _page_view(recorded) != _page_view(replayed):
        return 'kitchen', '', '%s differs' % _field(
            'cluster', _page_view(recorded), _page_view(replayed))
    if recorded['cursor_out'] != replayed['cursor_out']:
        return 'pantry', '', 'cursor_out differs'
    return None


def _recomposition_difference(recorded, replayed):
    """What differs in the recomposition facts a replay recomputes, or ''.

    A record and its replay either both are a recomposition or neither is.
    Only the stable fields are compared; the delta and retention history
    is what the refresh fetched, which a replay deliberately does not."""
    left = recorded.get('recomposition')
    right = replayed.get('recomposition')
    if left is None and right is None:
        return ''
    if left is None or right is None:
        return 'recomposition differs (only one record has it)'
    for key in _RECOMPOSITION_STABLE:
        if left.get(key) != right.get(key):
            return 'recomposition.%s differs' % key
    return ''


def _fetchers(rebuilt):
    """The fake fetch functions that hand back what each source gave, in
    its own order: the record lists them (a post twice in one source, a post
    with no id and ids that are not digits all come back as they were)."""
    sources = rebuilt.record['sources']

    def posts(slots):
        return [{'tags': [{'name': name} for name in slot['tags']],
                 'content': '', 'media_attachments': []}
                if isinstance(slot, dict) else rebuilt.statuses[slot]
                for slot in slots]

    def search(query, timeout=None):
        return posts(sources['focus'].get(query.lstrip('#'), []))

    return (lambda max_id, count: posts(sources['scope']),
            lambda tag, count: posts(sources['hashtag'].get(tag, [])),
            search)


def _engine(rebuilt):
    """The engine of a replay: every fetch is what the record says, and
    the clock, trends and follow list are its own."""
    record = rebuilt.record
    env = record['env']
    scope, hashtag, search = _fetchers(rebuilt)
    follows = sorted(rebuilt.follow_ids())
    # The reach cache is seeded with the record's graph, not fetched again:
    # a fake fetch would rebuild degree one only and the preload would
    # overwrite the recorded degrees. "following" is degree one (what
    # Connections reads); the degrees let reach judge 2+ (an older record
    # has none, and every allowed author is then degree one).
    degrees = rebuilt.follow_degrees() or None
    first = sorted(rebuilt.degree_one_ids()) if degrees else follows
    trends = kitchenmod.ServerTrendContext(
        trending_hashtags=dict(env['trends']['tags']),
        trending_status_ids=set(env['trends']['status_ids']))
    now = datetime.fromisoformat(record['clock']['now_utc'])
    engine = FeedEngine(
        account_key='replay#' + str(record['account']['id']),
        self_account_id=env['self_id'], fetch_scope=scope,
        fetch_hashtag=hashtag, search_statuses=search,
        fetch_trends=lambda: trends,
        native_bluesky=lambda: env['native_bluesky'],
        app_version=record['app']['version'])
    engine.reach.set_following(set(first), degrees=degrees)
    engine.clock = lambda: now
    # The searches of More Like This are staggered to be kind to a
    # server; a replay asks no one.
    engine.search_stagger_ms = 0
    return engine


def _hidden(rebuilt):
    return {entry['id'] for entry in rebuilt.entries()
            if entry['viewer'] == 'hidden'}


def run(rebuilt):
    """Cook the recorded page again; the record it writes."""
    record = rebuilt.record
    env = record['env']
    hidden = _hidden(rebuilt)
    engine = _engine(rebuilt)
    try:
        engine.init_preload()
        result = engine.process_feed_sync(
            rebuilt.recipe, max_id=record['cursor_in'],
            count=record['params']['count'],
            author_counts=record['params']['author_counts_in'],
            instance_counts=record['params'].get('instance_counts_in'),
            hide=(lambda status: str(status.get('id') or '') in hidden)
            if env['viewer_filter'] else None,
            cook_id=record['cook_id'], page_index=record['page_index'],
            hop=record['hop'], variant=record.get('variant'))
    finally:
        engine.shutdown()
        # The follow-list preload may still be writing its cache file.
        engine._reach_executor.shutdown(wait=True)
    return result.logger.record


def _recorded_input(rebuilt):
    """(statuses in the recorded order, origins) of a recomposition."""
    metadata = rebuilt.record.get('recomposition') or {}
    entries = metadata.get('input')
    if not isinstance(entries, list) or not entries:
        raise LogError('the recomposition record has no combined input')
    statuses, origins = [], {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise LogError('the recomposition input is not a list of posts')
        sid = str(entry.get('id') or '')
        if sid not in rebuilt.statuses:
            raise LogError('the recomposition input names a post (%s) that '
                           'is not in the record' % sid[-6:])
        if sid in origins:
            raise LogError('the recomposition input names a post twice')
        statuses.append(rebuilt.statuses[sid])
        origins[sid] = list(entry.get('origins') or ())
    if set(origins) != set(rebuilt.statuses):
        raise LogError('the recomposition input is not every post of the '
                       'record')
    return statuses, origins


def _run_recomposition(rebuilt):
    """Rank the recorded union through the shared stages, fetching not."""
    record = rebuilt.record
    metadata = record['recomposition']
    statuses, origins = _recorded_input(rebuilt)
    hidden = _hidden(rebuilt)
    engine = _engine(rebuilt)
    try:
        engine.init_preload()
        # The derived facts are this build's and the input's, never the
        # record's: a record that raised a cap, or its committed count, to
        # excuse its own overflow (or one the disk cannot hold) is replayed
        # with the real ones, and the comparison above then names the
        # difference. The reconciliation is validated history a replay does
        # not rerun, but the committed count is derived from it, and the
        # evictions from the cuts the input implies.
        derived = validatemod.derived(metadata, record.get('reconciliation'),
                                     record['outputs']['order'])
        replayed = refreshmod.recorded_metadata(statuses, origins, metadata)
        replayed.update({key: derived[key] for key in _DERIVED})
        result = refreshmod.recompose_recorded(
            engine, rebuilt.recipe, statuses, origins=origins,
            metadata=replayed,
            count=record['params']['count'],
            hide=(lambda status: str(status.get('id') or '') in hidden)
            if record['env']['viewer_filter'] else None,
            cook_id=record['cook_id'], page_index=record['page_index'],
            variant=record.get('variant'))
    finally:
        engine.shutdown()
        # The follow-list preload may still be writing its cache file.
        engine._reach_executor.shutdown(wait=True)
    return result.logger.record


def replay(loaded, force=False):
    """A Result for one loaded log. Raises LogError for a record that
    cannot be replayed."""
    check_replayable(loaded, force, replay=True)
    record = loaded.record
    if record['outcome']['status'] not in auditmod.FINISHED:
        return Result('skipped', 'the cook did not finish (%s): nothing '
                      'to replay' % record['outcome']['status'])
    try:
        return _replay(record, loaded)
    except (LookupError, TypeError, ValueError, AttributeError) as error:
        raise LogError('the record cannot be replayed (%s)'
                       % type(error).__name__) from error


@contextlib.contextmanager
def recorded_grouping(record):
    """While inside, the grouping runs with the start, seed and weights
    the record says it used, so a record made with other ones replays."""
    saved = (clustermod.INIT, clustermod.SEED, clustermod.WEIGHTS,
             clustermod.MAX_ITER)
    page = record.get('cluster')
    if isinstance(page, dict):
        clustermod.INIT = page.get('init', clustermod.INIT)
        clustermod.SEED = page.get('seed', clustermod.SEED)
        clustermod.WEIGHTS = tuple(page.get('weights', clustermod.WEIGHTS))
        clustermod.MAX_ITER = page.get('max_iter', clustermod.MAX_ITER)
    try:
        yield
    finally:
        (clustermod.INIT, clustermod.SEED, clustermod.WEIGHTS,
         clustermod.MAX_ITER) = saved


def _replay(record, loaded):
    rebuilt = Rebuilt(loaded)
    if not rebuilt.words_whole():
        return Result(
            'skipped', 'the relevance sort and similarity grouping read the '
            'whole text of every post, and the sidecar does not hold it')
    drift = rebuilt.drift()
    old = (decisionlog._root, reachmod._root)
    saved_cache = dict(pantrymod._mlt_cache)
    pantrymod._mlt_cache.clear()
    try:
        with tempfile.TemporaryDirectory(prefix='feedchef-replay-') as tmp:
            decisionlog.set_root(tmp + '/logs')
            reachmod.set_root(tmp + '/reach')
            with patched(rebuilt), recorded_grouping(record):
                again = (_run_recomposition(rebuilt)
                         if record.get('recomposition') else run(rebuilt))
    finally:
        decisionlog.set_root(old[0])
        reachmod.set_root(old[1])
        pantrymod._mlt_cache.clear()
        pantrymod._mlt_cache.update(saved_cache)
    if again is None:
        raise LogError('the replay wrote no audit record')
    found = first_difference(record, again, rebuilt.unreliable)
    partial = len(rebuilt.unreliable)
    unverified = len(rebuilt.unverified)
    if found is None:
        return Result('identical', partial=partial, drift=drift,
                      unverified=unverified)
    different = _versions(record)
    if different:
        # Another version of a library may group or guess otherwise: no
        # verdict, rather than a mismatch the code did not cause.
        return Result('skipped', 'a library version differs (%s): the '
                      'cook may differ, so there is no verdict' % different,
                      partial=partial, drift=drift, unverified=unverified)
    stage, sid, what = found
    return Result('mismatch', '%s%s: %s' % (
        stage, ' (post %s)' % sid[-6:] if sid else '', what),
        partial=partial, drift=drift, stage=stage, unverified=unverified)

