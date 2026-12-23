# SPDX-License-Identifier: GPL-3.0-or-later
"""The committed pool and the journal's reconciliation, in the self-test.

Two real records are produced here, not assembled by hand:

* a recomposition over 1,005 candidates that shows 33 rows — the record is
  wider than the page, so its posts are a *subset* of the combined input
  (a hidden candidate is a candidate without being a post);
* a refresh held while an edit, a delete and an insert landed — the source
  reconciles its journal into the commit, and the record carries the
  ``reconciliation`` and the ``committed_*`` facts the source wrote.

The committed count is a function of the input and the history, so a
coherent edit to it, or to the ``inserted``/``removed`` buckets it is
derived from, must fail the library and the shipped command. The
reconciliation itself is history a replay does not rerun.

The eviction list is not trusted either: the cuts it names are *made* from
the input, its protected ids and its returned rows, and both cuts' ids are
compared with what the record claims. Adding a real hidden candidate to
``evicted_ids`` and lowering the committed count to match — the exemption
that would otherwise be self-justified — fails, and so does dropping an
eviction the cut really made. A record with no committed facts at all is
refused rather than read as needing no exemption.
"""

import copy
import os
import time

from feedchefaudit import evaluate as evalmod
from feedchefaudit import replay as replaymod
from feedchefaudit import validate as validatemod
from feedchefaudit.recompositioncases import (_cook_pool, _copy, _shipped,
                                              _status, _write)
from feedchefaudit.records import Loaded, LogError, expand, load
from src.feedchef import candidates as candmod
from src.feedchef import decisionlog, network_reach
from src.feedchef.recipe import default_recipe


def _only_log(folder):
    paths = expand([folder])
    return paths[0] if paths else None


def _page_record(loaded):
    """The record holding the ranked page as its ``posts``.

    A recomposition ranks the retained pool and the delta; the page it
    shows is the kitchen's output. A record may therefore keep the page
    while stating the union's counts, and the validator must accept it: a
    hidden candidate is not a post. ``pantry_in`` stays the union's
    ``candidate_count``.
    """
    record = copy.deepcopy(loaded.record)
    shown = set(record['outputs']['order'])
    record['posts'] = [entry for entry in record['posts']
                       if entry['id'] in shown]
    record['summary']['by_reason'] = {}
    record['summary']['pantry_in'] = record['recomposition'][
        'candidate_count']
    return Loaded(loaded.path, {**loaded.payload, 'audit': record}, record,
                  loaded.sidecar)


def page_record_cases(checks, folder):
    """A real >40 recomposition: input wider than the page."""
    # The default recipe caps a person at a handful of rows, so the page
    # is far smaller than the union the refresh ranked.
    recipe = default_recipe('wide')
    retained = [_status(number) for number in range(1, 1001)]
    delta = [_status(number) for number in range(1001, 1006)]
    visible = {str(number) for number in range(971, 1001)}
    logs = os.path.join(folder, 'logs')
    old = (decisionlog._root, network_reach._root)
    decisionlog.set_root(logs)
    network_reach.set_root(os.path.join(folder, 'reach'))
    try:
        _result, loaded = _cook_pool(
            recipe, retained, logs, 'wide', delta=delta, visible=visible)
    finally:
        decisionlog.set_root(old[0])
        network_reach.set_root(old[1])
    record = loaded.record
    meta = record['recomposition']
    shown = record['outputs']['order']
    checks('a real recomposition ranks far more candidates than it shows '
           '(%d ranked, %d shown)'
           % (meta['candidate_count'], len(shown)),
           meta['candidate_count'] == 1005 and 0 < len(shown) < 40)
    checks('every recorded post is one of the combined input (%d posts)'
           % len(record['posts']),
           {entry['id'] for entry in record['posts']}
           <= {row['id'] for row in meta['input']})
    checks('the record the engine writes is sound and replays',
           validatemod.structure(record) == []
           and validatemod.consistency(record) == []
           and replaymod.replay(loaded).status == 'identical')
    tally = evalmod.evaluate_record(loaded)
    checks('and evaluates PASS, its protected rows over the person cap '
           'allowed (%s)' % tally.overall(), tally.ok())
    page = _page_record(loaded)
    checks('a record holding only the ranked page is sound too (%d posts)'
           % len(page.record['posts']),
           validatemod.structure(page.record) == []
           and validatemod.consistency(page.record) == [])
    stranger = _copy(loaded, lambda item: item['posts'].append(
        {**copy.deepcopy(item['posts'][0]), 'id': '99999'}))
    problems = validatemod.consistency(stranger.record)
    checks('a post that is not a candidate is still refused (%s)'
           % ' '.join(problems)[:60],
           any('not in the recomposition input' in line for line in problems))
    eviction_cases(checks, loaded, os.path.join(folder, 'evictions'))


def _hidden_unprotected(record):
    """One real hidden candidate the fixed cut did not evict."""
    meta = record['recomposition']
    taken = (set(meta['evicted_ids']) | set(meta['protected_ids'])
             | set(record['outputs']['order']))
    order = sorted((row['id'] for row in meta['input']),
                   key=candmod.id_key)
    return next((sid for sid in order if sid not in taken), None)


def _evict_coherently(record):
    """Add a real hidden candidate to the evictions, lower the committed
    count, and keep both flag sets consistent with the edited count: the
    record now says the cap excused a candidate it never cut."""
    meta = record['recomposition']
    sid = _hidden_unprotected(record)
    meta['evicted_ids'].append(sid)
    meta['evicted'] += 1
    meta['committed_candidate_count'] -= 1
    count = meta['committed_candidate_count']
    meta['committed_overflow'] = count > meta['candidate_cap']
    meta['committed_persistable'] = count <= meta['disk_cap']


def _hide_eviction(record):
    """Drop an eviction the cut really made, keeping the committed count:
    the list is history the record may not rewrite."""
    meta = record['recomposition']
    meta['evicted_ids'].pop(0)
    meta['evicted'] -= 1


def _replay_status(loaded):
    try:
        return replaymod.replay(loaded).status
    except LogError:
        return 'refused'


def eviction_cases(checks, loaded, folder):
    """The eviction list is checked against the cuts, never believed."""
    sid = _hidden_unprotected(loaded.record)
    checks('a real record leaves a hidden candidate for a coherent eviction '
           'tamper (%s)' % sid, bool(sid))
    if not sid:
        return
    bad = _tampered(loaded, _evict_coherently)
    tally = evalmod.evaluate_record(bad)
    checks('an eviction the fixed cut does not make fails the record check '
           '(%s)' % ' '.join(tally.examples['record'])[:70],
           tally.verdict('record') == 'FAIL')
    status = _replay_status(bad)
    checks('and is not replayed as identical (%s)' % status,
           status != 'identical')
    path = _write(os.path.join(folder, 'coherent'), 'session_0_t.json',
                  loaded, record=bad.record)
    code, printed = _shipped('replay', path)
    checks('the shipped replay refuses the coherent eviction (exit %d)'
           % code, code == 1 and 'identical' not in printed)
    code, printed = _shipped('evaluate', path)
    checks('the shipped evaluate refuses the coherent eviction (exit %d)'
           % code, code == 1 and 'FAIL' in printed)
    bad = _tampered(loaded, _hide_eviction)
    tally = evalmod.evaluate_record(bad)
    checks('an eviction the cut did make cannot be dropped from the list '
           '(%s)' % ' '.join(tally.examples['record'])[:70],
           tally.verdict('record') == 'FAIL')
    path = _write(os.path.join(folder, 'hidden'), 'session_0_t.json',
                  loaded, record=bad.record)
    code, printed = _shipped('evaluate', path)
    checks('the shipped evaluate refuses the rewritten eviction list '
           '(exit %d)' % code, code == 1 and 'FAIL' in printed)


def _source_record(folder):
    """(Loaded, None) of a real reconciled record, or (None, why).

    The refresh is held on its scope fetch while the page edits, deletes
    and inserts; the source replays the journal at commit and writes the
    reconciliation beside the committed facts.
    """
    try:
        from gi.repository import GLib
        from src.feedchefsource import FeedChefSource
        from src.feedchef.engine import FeedEngine
        from src.feedchef.recipe import default_recipe
    except Exception as error:  # no PyGObject, or no display stack
        return None, type(error).__name__
    import threading
    from src import postcache
    from src.feedchef import pantry as pantrymod

    started, release = threading.Event(), threading.Event()

    def held(min_id, count):
        started.set()
        release.wait(15)
        return []

    def pump_until(condition, seconds=20):
        context = GLib.MainContext.default()
        deadline = GLib.get_monotonic_time() + int(seconds * 1e6)
        while not condition() and GLib.get_monotonic_time() < deadline:
            while context.iteration(False):
                pass
            GLib.usleep(2000)
        return condition()

    logs = os.path.join(folder, 'logs')
    old = (decisionlog._root, network_reach._root)
    decisionlog.set_root(logs)
    network_reach.set_root(os.path.join(folder, 'reach'))
    postcache.set_root(os.path.join(folder, 'posts'))
    engine = FeedEngine(
        account_key='audit#me', self_account_id='me',
        fetch_scope=lambda max_id, count: [],
        fetch_hashtag=lambda tag, count: [],
        fetch_newer_scope=held,
        fetch_newer_hashtag=lambda tag, min_id, count: [],
        search_statuses=lambda query, timeout=None: [],
        ui_idle=lambda callback: GLib.idle_add(callback),
        fetch_following_page=lambda max_id: ([], None))
    engine.audit = True
    engine.persist_log = True
    source = FeedChefSource(engine, default_recipe('Reconciled'))
    source.window_listener = None
    boost = {**_status(100), 'content': '', 'sensitive': False,
             'account': {'id': 'a1', 'url': 'https://ex.test/@a1'},
             'reblog': _status(5)}
    source.candidates.extend([boost, _status(1), _status(2), _status(5)],
                             'scope')
    source.visible_ids = {'100', '5', '1', '2'}
    done = []
    pantrymod._mlt_cache.clear()
    try:
        source.recompose(lambda *_args: done.append(True),
                         visible_ids=source.visible_ids)
        started.wait(10)
        # The journal: an edit of a retained post, a delete whose boost
        # wrapper must go with it, and a stream insert of a brand-new post.
        source.update_candidate(_status(2, content='edited-live'))
        source.forget_candidate('5')
        source.remember_candidate(_status(2000))
        release.set()
        pump_until(lambda: done or source._active is None)
        path = _only_log(logs)
        # The source rewrites the record with its reconciliation off the
        # main thread; wait for the file to be the committed one.
        deadline = time.monotonic() + 10
        while path is None and time.monotonic() < deadline:
            pump_until(lambda: False, seconds=0.05)
            path = _only_log(logs)
        while time.monotonic() < deadline:
            if path is not None:
                record = load(path).record
                if isinstance(record, dict) \
                        and record.get('reconciliation'):
                    return load(path), None
            pump_until(lambda: False, seconds=0.05)
        return None, 'the record was not rewritten with its reconciliation'
    finally:
        engine.shutdown()
        engine._reach_executor.shutdown(wait=True)
        decisionlog.set_root(old[0])
        network_reach.set_root(old[1])


def _tampered(loaded, change):
    record = copy.deepcopy(loaded.record)
    change(record)
    return Loaded(loaded.path, {**loaded.payload, 'audit': record}, record,
                  loaded.sidecar)


def _raise_committed(record):
    meta = record['recomposition']
    meta['committed_candidate_count'] += 1
    meta['committed_overflow'] = False
    meta['committed_persistable'] = True


def _erase(record, bucket, value):
    record['recomposition']['reconciliation'][bucket].remove(value)
    record['reconciliation'][bucket].remove(value)


def _add(record, bucket, value):
    record['recomposition']['reconciliation'][bucket].append(value)
    record['reconciliation'][bucket].append(value)


def committed_cases(checks, folder):
    """A real >40 page record, and the committed facts of a reconciled
    one: derived from the input and the history, never copied."""
    page_record_cases(checks, os.path.join(folder, 'wide'))
    reconciliation_cases(checks, os.path.join(folder, 'reconciled'))
    legacy_cases(checks, os.path.join(folder, 'wide'))


def legacy_cases(checks, folder):
    """A record without the committed facts cannot be judged, so it is
    refused rather than read as "no exemption needed"."""
    logs = os.path.join(folder, 'logs')
    path = _only_log(logs)
    if path is None:
        checks('the wide record is on disk for the legacy case', False)
        return
    loaded = load(path)

    def legacy(record):
        for key in ('committed_candidate_count', 'committed_overflow',
                    'committed_persistable'):
            record['recomposition'].pop(key, None)

    bad = _tampered(loaded, legacy)
    problems = validatemod.structure(bad.record)
    checks('a record with no committed facts fails the shape (%s)'
           % ' '.join(problems)[:60],
           any('committed_candidate_count' in line for line in problems))
    checks('and is refused for replay (%s)' % _replay_status(bad),
           _replay_status(bad) == 'refused')
    checks('and fails the record check in evaluate',
           evalmod.evaluate_record(bad).verdict('record') == 'FAIL')
    written = _write(os.path.join(folder, 'legacy'), 'session_0_t.json',
                     loaded, record=bad.record)
    code, printed = _shipped('replay', written)
    checks('the shipped replay refuses the legacy record (exit %d)' % code,
           code == 2 and 'cannot replay' in printed)


def reconciliation_cases(checks, folder):
    """The committed facts are derived from the input and the history."""
    loaded, why = _source_record(folder)
    if loaded is None:
        checks.out('skip - the reconciled record needs PyGObject (%s)' % why)
        return
    record = loaded.record
    meta = record['recomposition']
    recon = record.get('reconciliation') or {}
    checks('the source reconciles an edit, a delete and an insert (%r)'
           % recon,
           recon.get('deleted') == ['5']
           and recon.get('edited') == ['2']
           and recon.get('inserted') == ['2000']
           and recon.get('removed') == ['100', '5'])
    checks('and nests the same reconciliation in the recomposition',
           meta.get('reconciliation') == recon)
    inputs = {row['id'] for row in meta['input']}
    evicted = set(meta['evicted_ids'])
    committed = len((inputs - set(recon['removed']) - evicted)
                    | set(recon['inserted']))
    checks('the committed count is the input less removed and evicted, plus '
           'inserted (%d)' % committed,
           meta['committed_candidate_count'] == committed
           and meta['committed_overflow'] is False
           and meta['committed_persistable'] is True)
    checks('the reconciled record is sound, replays and evaluates',
           validatemod.structure(record) == []
           and validatemod.consistency(record) == []
           and replaymod.replay(loaded).status == 'identical'
           and evalmod.evaluate_record(loaded).ok())
    checks('the record on disk is the committed one (committed count %d)'
           % meta['committed_candidate_count'],
           load(loaded.path).record['recomposition'][
               'committed_candidate_count']
           == meta['committed_candidate_count'])

    cases = (
        ('a raised committed count with its flags cleared', _raise_committed),
        ('a removed boost wrapper erased', lambda item: _erase(
            item, 'removed', '100')),
        ('an inserted id erased', lambda item: _erase(
            item, 'inserted', '2000')),
        ('an inserted id added', lambda item: _add(
            item, 'inserted', '99999')),
        ('an inserted id that was also removed', lambda item: _add(
            item, 'inserted', '100')),
    )
    for label, change in cases:
        bad = _tampered(loaded, change)
        tally = evalmod.evaluate_record(bad)
        checks('%s fails the record check (%s)'
               % (label, ' '.join(tally.examples['record'])[:70]),
               tally.verdict('record') == 'FAIL')
        try:
            status = replaymod.replay(bad).status
        except LogError:
            status = 'refused'
        checks('%s is not replayed as identical (%s)' % (label, status),
               status != 'identical')
        path = _write(os.path.join(folder, 'tampered'),
                      'session_0_t.json', loaded, record=bad.record)
        code, printed = _shipped('replay', path)
        checks('the shipped replay refuses %s (exit %d)'
               % (label, code), code in (1, 2) and 'identical' not in printed)
        code, printed = _shipped('evaluate', path)
        checks('the shipped evaluate refuses %s (exit %d)'
               % (label, code), code == 1 and 'FAIL' in printed)
    path = _write(os.path.join(folder, 'original'), 'session_1_ok.json',
                  loaded)
    code, printed = _shipped('replay', path)
    checks('the shipped replay accepts the original reconciled record '
           '(exit %d)' % code, code == 0 and 'identical' in printed)
    code, printed = _shipped('evaluate', path)
    checks('the shipped evaluate accepts the original reconciled record '
           '(exit %d)' % code, code == 0 and 'overall: PASS' in printed)
