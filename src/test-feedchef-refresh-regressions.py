#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The post-stack regressions of a Feed Chef refresh (N1-N7), proven here.

No display and no request. Each section pins one finding of
``Docs/feed-chef-refresh-post-stack-fix-plan.md`` with its own probe:
N1 strict raw recipe persistence (siblings survive a focus update, a blank
name is sanitized, an unreadable target raises and writes nothing); N2 the
completion count is the new posts the ranking shows, with ``new`` kept as
the fetched count; N3 a cancelled refresh does no work at all; N4 a burst
past the old journal bound is replayed whole and a lost entry or a hard cap
refuses the refresh visibly; N5 a boosted post's edit reaches every row and
both rows bind to the pool's payloads; N6 hashtag gaps page to the end and
a later failure keeps the earlier pages; N7 the engine imports no
``postcache`` (AST and a subprocess import).
"""

import ast
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

# Never the user's real dconf, data or state.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
root = os.path.dirname(srcdir)
sys.path.insert(0, root)

from src.testkit.feedchefkit import check, failures, pump_until  # noqa: E402

from gi.repository import GLib  # noqa: E402

from src import postcache  # noqa: E402
from src.entities import lift  # noqa: E402
from src.feedchef import candidates as candmod  # noqa: E402
from src.feedchef import decisionlog, network_reach  # noqa: E402
from src.feedchef import pantry as pantrymod  # noqa: E402
from src.feedchef import refresh as refreshmod  # noqa: E402
from src.feedchef import storage as storagemod  # noqa: E402
from src.feedchef.engine import FeedEngine  # noqa: E402
from src.feedchef.recipe import default_recipe, recipe_to_dict  # noqa: E402
from src import feedchefrefreshsource as refreshsource  # noqa: E402
from src import timelinedata  # noqa: E402
from src.feedchefsource import FeedChefSource  # noqa: E402

TimelineModel = timelinedata.TimelineModel
# The binding helpers are what this file proves; a missing one is a red
# check, never an import that stops every other probe from running.
bind_row_payload = getattr(timelinedata, 'bind_row_payload', None) \
    or (lambda row, payload: False)

_TMP = tempfile.TemporaryDirectory()
decisionlog.set_root(os.path.join(_TMP.name, 'logs'))
network_reach.set_root(os.path.join(_TMP.name, 'reach'))
postcache.set_root(os.path.join(_TMP.name, 'posts'))
storagemod.set_root(os.path.join(_TMP.name, 'recipes'))

NOW = '2026-01-01T00:00:00Z'


def post(number, *, content='post', author=None):
    number = int(number)
    return {'id': str(number), 'created_at': NOW,
            'content': '<p>%s %d</p>' % (content, number),
            'sensitive': False, 'favourites_count': 0, 'reblogs_count': 0,
            'replies_count': 0, 'favourited': False, 'reblogged': False,
            'bookmarked': False, 'visibility': 'public',
            'account': {'id': author or 'a%d' % number,
                        'acct': author or 'a%d' % number,
                        'url': 'https://ex.test/@a%d' % number},
            'tags': [], 'media_attachments': []}


def text_id(status):
    return str(status.get('id') or '')


def ids(statuses):
    return [text_id(status) for status in statuses]


def boost(wrapper, inner):
    return {'id': str(wrapper), 'created_at': NOW, 'content': '',
            'account': {'id': 'booster', 'acct': 'booster'},
            'reblog': inner}


def make_engine(*, newer=(), hashtag=None, search=None,
                ui_idle=None, newer_hashtag=None):
    """A real engine whose fetches come from lists the test owns."""
    state = {'newer': list(newer)}
    calls = {'newer': [], 'hashtag': [], 'search': []}

    def fetch_scope(max_id, count):
        return []

    def fetch_newer_scope(min_id, count):
        calls['newer'].append((min_id, count))
        return list(state['newer'])

    def fetch_newer_hashtag(tag, min_id, count):
        calls['hashtag'].append((tag, min_id, count))
        if newer_hashtag is not None:
            return list(newer_hashtag(tag, min_id, count))
        return list((hashtag or {}).get(tag) or ())

    def search_statuses(query):
        calls['search'].append(query)
        return list(search(query)) if search is not None else []

    engine = FeedEngine(
        account_key='acct#regress', self_account_id='me',
        fetch_scope=fetch_scope, fetch_newer_scope=fetch_newer_scope,
        fetch_newer_hashtag=fetch_newer_hashtag,
        search_statuses=search_statuses,
        ui_idle=ui_idle or (lambda callback: GLib.idle_add(callback)))
    engine.audit = False
    engine.persist_log = False
    return engine, state, calls


def source_of(engine, recipe):
    source = FeedChefSource(engine, recipe)
    source.window_listener = None
    return source


def refresh_sync(engine, recipe, pool, **kwargs):
    pantrymod._mlt_cache.clear()
    return engine.refresh_candidates_sync(recipe, candidates=pool, **kwargs)


def recipe_of(*, includes=(), blocklist=(), focus_keywords=None):
    recipe = default_recipe('Regress')
    recipe.pantry.hashtags_include = list(includes)
    recipe.diet.keyword_blocklist = list(blocklist)
    recipe.kitchen.active_focus_keywords = focus_keywords
    return recipe


def finish_or_error(source, task):
    """The rows a task answered, or the GLib.Error it refused with."""
    try:
        return source.finish(task)
    except GLib.Error as error:
        return error


# --- N1: strict raw recipe persistence -------------------------------------

store = storagemod.FeedRecipeStorage('acct#raw')
recipes_dir = os.path.dirname(storagemod._path('acct#raw'))


def write_raw(items):
    path = storagemod._path('acct#raw')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(items, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
    return path


def read_raw(path):
    with open(path, encoding='utf-8') as handle:
        return json.load(handle)


def quarantine_files():
    return [name for name in os.listdir(recipes_dir) if '.corrupt-' in name]


MISSING = object()          # the reader these probes need, when it is absent


def focus_update(target, **fields):
    """A focus update as the controller makes it (bounds to the four)."""
    values = {'active_focus_strength': 0.5,
              'active_focus_weights': [0.5],
              'active_focus_keywords': ['coffee'],
              'active_focus_hashtags': []}
    values.update(fields)
    method = getattr(store, 'update_recipe_focus', None)
    if method is None:
        return MISSING
    return method(target, **values)


keep = default_recipe('Keep')
invalid = {'id': 'bad', 'meta': 'not-an-object'}
without_id = {'meta': {'name': 'No id'}, 'kitchen': {'modifiers': []}}
path = write_raw([recipe_to_dict(keep), invalid, without_id])
try:
    updated = focus_update(keep.id)
    error = None
except Exception as found:            # a missing reader is red, not a crash
    updated, error = None, found
after = read_raw(path)
check('N1 a focus update lands on the raw target (%r, error %r)'
      % (updated is not None, error),
      updated is not None and updated is not MISSING and error is None)
check('N1 unknown and unparseable siblings survive value-for-value (%r)'
      % (after[1:],), len(after) == 3 and after[1] == invalid
      and after[2] == without_id)
check('N1 no .corrupt file is created by a raw focus update (%r)'
      % quarantine_files(), quarantine_files() == [])
target = [item for item in after if item.get('id') == keep.id]
check('N1 only the four focus fields are applied to the target (%r)'
      % (target[0]['kitchen'] if target else None,),
      bool(target) and target[0]['kitchen']['active_focus_strength'] == 0.5
      and target[0]['kitchen']['active_focus_weights'] == [0.5]
      and target[0]['kitchen']['active_focus_keywords'] == ['coffee']
      and target[0]['meta']['name'] == 'Keep')

blank = default_recipe('   ')
write_raw([recipe_to_dict(blank)])
try:
    focus_update(blank.id)
    blank_error = None
except Exception as found:
    blank_error = found
blank_after = read_raw(storagemod._path('acct#raw'))[0]
check('N1 a blank target name is sanitized by validation (%r, %r)'
      % (blank_after.get('meta', {}).get('name'), blank_error),
      blank_error is None
      and blank_after.get('meta', {}).get('name') == 'Untitled Recipe')

broken_target = {'id': 'target', 'meta': 'not-an-object'}
path = write_raw([broken_target, invalid])
before_bytes = open(path, 'rb').read()
try:
    focus_update('target')
    refused = False
except Exception:
    refused = True
check('N1 an unreadable target raises and writes nothing',
      refused and open(path, 'rb').read() == before_bytes
      and read_raw(path) == [broken_target, invalid])

write_raw([recipe_to_dict(default_recipe('Gone'))])
missing = focus_update('no-such-recipe')
check('N1 a missing recipe makes the focus update return None (%r)'
      % (missing,), missing is None)


def unreadable_root():
    path = write_raw([{}])
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write('{"not": "a list"}\n')
    before = open(path, 'rb').read()
    try:
        focus_update('anything')
        refused = False
    except Exception:
        refused = True
    return refused and open(path, 'rb').read() == before


check('N1 an unreadable root raises and is left as it is', unreadable_root())

renamed = default_recipe('Rename me')
storagemod.FeedRecipeStorage('acct#raw').save_recipe(renamed)
concurrent = store.get_recipe_by_id(renamed.id)
concurrent.meta.name = 'Renamed elsewhere'
concurrent.diet.keyword_blocklist = ['other']
store.save_recipe(concurrent)
try:
    focus_update(renamed.id)
    focus_error = None
except Exception as found:
    focus_error = found
survived = store.get_recipe_by_id(renamed.id)
check('N1 a concurrent rename and blocklist edit survive the focus update '
      '(%r / %r / %r)'
      % (survived.meta.name if survived else None,
         survived.diet.keyword_blocklist if survived else None, focus_error),
      focus_error is None and survived is not None
      and survived.meta.name == 'Renamed elsewhere'
      and survived.diet.keyword_blocklist == ['other']
      and survived.kitchen.active_focus_weights == [0.5])

# save/update/delete use the raw reader: an unparseable sibling survives.
path = write_raw([invalid, without_id])
extra = default_recipe('Added')
store.save_recipe(extra)
saved = read_raw(path)
check('N1 save_recipe keeps the unparseable siblings it did not touch',
      saved[0] == invalid and saved[1] == without_id)
store.delete_recipe(extra.id)
check('N1 delete_recipe keeps the unparseable siblings it did not touch',
      read_raw(path) == [invalid, without_id])


# --- N2: count the new posts that are shown --------------------------------

delta = [post(1000 + number) for number in range(40)]
for offset in (3, 12, 21, 30, 39):
    delta[offset] = post(1000 + offset, content='spam')
engine, _state, _calls = make_engine(newer=delta)
result = refresh_sync(engine, recipe_of(blocklist=['spam']),
                      candmod.CandidatePool(), count=40)
shown = set(ids(result.result.items))
check('N2 40 fetched with 5 filtered shows 35 rows (%d)' % len(shown),
      result.deltas.get('new') == 40 and len(shown) == 35)
check('N2 the accepted delta says 35 new posts were shown (%r)'
      % (result.deltas.get('new_shown'),),
      result.deltas.get('new_shown') == 35)
record = result.result.kitchen_meta['recomposition']
check('N2 the record keeps the fetched count and the shown one (%r)'
      % (record.get('delta'),),
      record['delta'].get('new') == 40
      and record['delta'].get('new_shown') == 35)
engine.shutdown()

# A genuine new post filtered out is not counted; duplicates count once.
engine, _state, _calls = make_engine(
    newer=[post(1), post(2, content='spam'), post(1), post(3)])
result = refresh_sync(engine, recipe_of(blocklist=['spam']),
                      candmod.CandidatePool())
check('N2 a filtered new post is not counted as shown, and a repeated id '
      'counts once (new %r, shown %r)'
      % (result.deltas.get('new'), result.deltas.get('new_shown')),
      result.deltas.get('new') == 3
      and result.deltas.get('new_shown') == 2)
engine.shutdown()

# A retained hidden post that resurfaces with no delta is not new.
pool = candmod.CandidatePool()
pool.extend([post(1), post(2)], 'scope')
engine, _state, _calls = make_engine(newer=[])
result = refresh_sync(engine, recipe_of(), pool, visible_ids={'2'},
                      newest_scope_id='2')
check('N2 a retained hidden post that resurfaces with new == 0 shows 0 new '
      '(%r)' % (result.deltas.get('new_shown'),),
      '1' in ids(result.result.items)
      and result.deltas.get('new') == 0
      and result.deltas.get('new_shown') == 0)
engine.shutdown()

# The audit validation accepts the new non-negative integer.
sys.path.insert(0, os.path.join(root, 'bench'))
from feedchefaudit import validate as auditvalidate  # noqa: E402
engine, _state, _calls = make_engine(newer=[post(9)])
engine.audit = True
engine.persist_log = True
result = refresh_sync(engine, recipe_of(), candmod.CandidatePool())
grown = result.result.logger.record
check('N2 a record with new_shown is still a sound schema-2 record (%r, %r)'
      % (grown['recomposition']['delta'].get('new_shown'),
         auditvalidate.structure(grown)),
      grown['recomposition']['delta'].get('new_shown') == 1
      and auditvalidate.structure(grown) == [])
engine.shutdown()


# --- N3: a cancelled refresh does no work ---------------------------------

pool = candmod.CandidatePool()
pool.extend([post(2), post(1)], 'scope')
work = {'begin': 0}
engine, _state, calls = make_engine(
    newer=[post(3)], hashtag={'gnome': [post(4)]},
    search=lambda query: [post(5)])
real_begin = refreshmod.stages.begin


def counting_begin(*args, **kwargs):
    work['begin'] += 1
    return real_begin(*args, **kwargs)


cancel = threading.Event()
cancel.set()
refreshmod.stages.begin = counting_begin
try:
    try:
        refreshmod.recompose(engine, recipe_of(
            includes=['gnome'], focus_keywords=['coffee']), pool,
            newest_scope_id='2', cancel=cancel)
        cancelled = False
    except InterruptedError:
        cancelled = True
finally:
    refreshmod.stages.begin = real_begin
check('N3 a preset cancel makes recompose raise before any work '
      '(%r, begin %d, calls %r)'
      % (cancelled, work['begin'], calls),
      cancelled and work['begin'] == 0 and calls['newer'] == []
      and calls['hashtag'] == [] and calls['search'] == [])
engine.shutdown()

# Cancelled while queued: the worker must not start the request.
gate = threading.Event()
engine, _state, calls = make_engine(
    newer=[post(3)], hashtag={'gnome': [post(4)]},
    search=lambda query: [post(5)], ui_idle=lambda callback: callback())
engine._executor.submit(gate.wait, 5)
done, errors = [], []
engine.refresh_candidates(recipe_of(includes=['gnome'],
                                    focus_keywords=['coffee']),
                          candidates=pool, newest_scope_id='2',
                          on_done=done.append, on_error=errors.append)
queued = engine._current
engine._cancel.set()          # a cancel that lost the race to cancel the queue
gate.set()
queued.result(5)
time.sleep(0.2)
check('N3 a refresh cancelled after queueing and before its worker starts '
      'issues no fetch or search (%r, done %r, errors %r)'
      % (calls, done, errors),
      calls['newer'] == [] and calls['hashtag'] == []
      and calls['search'] == [] and done == [] and errors == [])
engine.shutdown()


# --- N4: no silent journal loss -------------------------------------------


def held_refresh(source):
    """Start a refresh whose scope fetch waits; return (started, release)."""
    started, release = threading.Event(), threading.Event()

    def blocking(min_id, count):
        started.set()
        release.wait(20)
        return []

    source.engine.fetch_newer_scope = blocking
    outcomes = []
    source.recompose(lambda _src, task, _data: outcomes.append(
        finish_or_error(source, task)), visible_ids=source.visible_ids)
    started.wait(5)
    return release, outcomes


engine, _state, _calls = make_engine()
engine.audit = True
engine.persist_log = True
source = source_of(engine, recipe_of())
source.candidates.extend([post(number) for number in range(1, 11)],
                         'scope')
source.visible_ids = {'1', '2'}
release, finished = held_refresh(source)
source.forget_candidate('1')
source.update_candidate(post(2, content='edited-live'))
for number in range(1000, 1600):
    source.remember_candidate(post(number))
coverage = [entry.seq for entry in source._journal]
check('N4 a 602-entry burst keeps a gapless sequence (%d entries, %r..%r)'
      % (len(coverage), coverage[:1], coverage[-1:]),
      coverage == list(range(1, 603)))
release.set()
pump_until(lambda: finished, seconds=30)
rows = ids(finished[0]) if finished and isinstance(finished[0], list) else []
pool = {text_id(status): status
        for status in source.candidates.ordered_statuses()}
record = source.last_audit or {}
reconciled = record.get('reconciliation') or {}
row_content = {text_id(status): status.get('content')
               for status in (finished[0] if isinstance(finished[0], list)
                              else ())}
check('N4 the delete survives a burst past the old journal bound (%r)'
      % ('1' in pool,), '1' not in pool and '1' not in rows)
check('N4 the edit survives the burst in the pool and the rows (%r / %r)'
      % (pool.get('2', {}).get('content'), row_content.get('2')),
      'edited-live' in (pool.get('2', {}).get('content') or '')
      and 'edited-live' in (row_content.get('2') or ''))
check('N4 all 600 inserts of the burst were replayed (%r..%r)'
      % ('1000' in rows, '1599' in rows),
      '1000' in rows and '1599' in rows and '1000' in pool
      and '1599' in pool)
check('N4 the reconciliation names the delete, the edit and the inserts '
      '(deleted %r, edited %r, %d inserted)'
      % (reconciled.get('deleted'), reconciled.get('edited'),
         len(reconciled.get('inserted') or ())),
      reconciled.get('deleted') == ['1']
      and reconciled.get('edited') == ['2']
      and '1000' in reconciled.get('inserted', [])
      and '1599' in reconciled.get('inserted', [])
      and '1' not in reconciled.get('inserted', []))
check('N4 the commit compacts the journal it replayed (%d left)'
      % len(source._journal), source._journal == [])
engine.fetch_newer_scope = lambda min_id, count: []
second = []
source.recompose(lambda _src, task, _data: second.append(
    finish_or_error(source, task)), visible_ids=source.visible_ids)
pump_until(lambda: second, seconds=30)
second_rows = ids(second[0]) if second and isinstance(second[0], list) else []
second_pool = {text_id(status): status.get('content')
               for status in source.candidates.ordered_statuses()}
check('N4 a second empty refresh preserves the reconciled state (%d rows)'
      % len(second_rows),
      '1' not in second_rows and '1000' in second_rows
      and '1599' in second_rows and '1' not in second_pool
      and 'edited-live' in (second_pool.get('2') or ''))
engine.shutdown()

# A lost entry refuses the stale result instead of committing it.
engine, _state, _calls = make_engine()
source = source_of(engine, recipe_of())
source.candidates.extend([post(2), post(1)], 'scope')
source.visible_ids = {'2', '1'}
release, outcomes = held_refresh(source)
source.remember_candidate(post(50))
source._journal.pop(0)                     # the lost live change
release.set()
pump_until(lambda: outcomes, seconds=30)
check('N4 a journal gap refuses the stale worker result (%r)'
      % (outcomes[0] if outcomes else None,),
      bool(outcomes) and isinstance(outcomes[0], GLib.Error)
      and 'live change' in outcomes[0].message)
check('N4 a refused refresh keeps the live pool (%r)'
      % sorted(text_id(status)
               for status in source.candidates.ordered_statuses()),
      '1' in source.candidates and '2' in source.candidates
      and '50' in source.candidates)
check('N4 the refusal is recorded on the source (%r)'
      % (getattr(source, 'last_reconciliation_error', None),),
      bool(getattr(source, 'last_reconciliation_error', None)))
engine.shutdown()

# A hard memory bound may never drop a prefix: it refuses instead.
engine, _state, _calls = make_engine()
source = source_of(engine, recipe_of())
source.candidates.extend([post(2), post(1)], 'scope')
source.visible_ids = {'2', '1'}
release, outcomes = held_refresh(source)
had_hard = hasattr(refreshsource, 'JOURNAL_HARD_LIMIT')
before_hard = getattr(refreshsource, 'JOURNAL_HARD_LIMIT', None)
refreshsource.JOURNAL_HARD_LIMIT = 4
try:
    for number in range(60, 70):
        source.remember_candidate(post(number))
    sequences = [entry.seq for entry in source._journal]
    still_there = {'60', '69'} <= {
        text_id(status) for status in source.candidates.ordered_statuses()}
finally:
    if had_hard:
        refreshsource.JOURNAL_HARD_LIMIT = before_hard
    else:
        del refreshsource.JOURNAL_HARD_LIMIT
release.set()
pump_until(lambda: outcomes, seconds=30)
check('N4 a hard cap never drops a prefix (%d entries, %r..%r, kept %s)'
      % (len(sequences), sequences[:1], sequences[-1:], still_there),
      sequences == list(range(1, 11)) and still_there)
check('N4 a hard cap refuses the refresh visibly (%r)'
      % (outcomes[0] if outcomes else None,),
      bool(outcomes) and isinstance(outcomes[0], GLib.Error)
      and 'live change' in outcomes[0].message)
engine.shutdown()


# --- N5: every boost/original row follows the same edit -------------------

wrapper = boost(200, post(2))
inner = post(2)


def model_with(rows):
    model = TimelineModel()
    model.replace_ordered(rows)
    return model


def rows_of(model):
    return [model.get_item(position)
            for position in range(model.get_n_items())]


model = model_with([wrapper, inner])
rows = rows_of(model)
check('N5 a boost and the original are two rows of one post (%d)'
      % len(rows), len(rows) == 2
      and all(row.status_id == '2' for row in rows))
for row in rows:
    row.translation = {'content': '<p>traducido</p>',
                       'detected_source_language': 'de'}
check('N5 replace_status updates every row that shows the post (%r, %r)'
      % (model.replace_status(post(2, content='edited')),
         [row.status.get('content') for row in rows]),
      all('edited' in row.status.get('content') for row in rows))
check('N5 every updated row loses its stale translation (%r)'
      % ([row.translation for row in rows],),
      all(row.translation is None for row in rows))

engine, _state, _calls = make_engine()
source = source_of(engine, recipe_of())
source.candidates.extend([boost(200, post(2)), post(2)], 'scope')
source.visible_ids = {'200', '2'}
source.update_candidate(post(2, content='edited-live'))
pool = {text_id(status): status
        for status in source.candidates.ordered_statuses()}
check('N5 the pool takes the edit in the wrapper and the post (%r / %r)'
      % ((pool.get('200', {}).get('reblog') or {}).get('content'),
         pool.get('2', {}).get('content')),
      'edited-live' in ((pool.get('200', {}).get('reblog') or {})
                        .get('content') or '')
      and 'edited-live' in (pool.get('2', {}).get('content') or ''))
payloads = getattr(source, 'candidate_payloads', None)
check('N5 the source names the canonical payloads of a post (%r)'
      % (payloads,), callable(payloads)
      and set((payloads('2') or {})) == {'200', '2'})

model = model_with([boost(200, post(2)), post(2)])
canonical = payloads('2') if callable(payloads) else {}
for row in rows_of(model):
    row.translation = {'content': '<p>traducido</p>'}
    bind_row_payload(row, canonical.get(text_id(row.raw)))
installed = {text_id(status): status
             for status in source.candidates.ordered_statuses()}
kept = rows_of(model)
check('N5 the binding adopts the pool payload and drops the stale '
      'translation of changed text (%r / %r)'
      % (kept[0].raw is installed.get('200'),
         kept[1].raw is installed.get('2')),
      kept[0].raw is installed.get('200')
      and kept[1].raw is installed.get('2')
      and all(row.translation is None for row in kept)
      and all(row.raw is installed[text_id(row.raw)] for row in kept))
check('N5 a binding refuses a payload of another wrapper id',
      bind_row_payload(kept[0], post(9)) is False)

# An equal-text, distinct payload swaps the object but keeps its translation.
model = model_with([boost(200, post(2)), post(2)])
copies = [lift(dict(wrapper, reblog=dict(wrapper['reblog']))), lift(inner)]
for row, copy in zip(rows_of(model), copies, strict=True):
    row.translation = {'content': '<p>traducido</p>'}
    bind_row_payload(row, copy)
kept = rows_of(model)
check('N5 an equal-but-distinct payload is adopted without losing a '
      'translation (%r, %r)'
      % ([row.raw is copy for row, copy in zip(kept, copies, strict=True)],
         [row.translation is not None for row in kept]),
      all(row.raw is copy for row, copy in zip(kept, copies, strict=True))
      and all(row.translation is not None for row in kept))

# Engage and translate after an edit, then run an empty refresh.
model = model_with([boost(200, post(2)), post(2)])
canonical = payloads('2') if callable(payloads) else {}
for row in rows_of(model):
    bind_row_payload(row, canonical.get(text_id(row.raw)))
for row in rows_of(model):
    row.status['favourited'] = True
    row.translation = {'content': '<p>traducido</p>'}
    row.emit('changed')
engine.fetch_newer_scope = lambda min_id, count: []
worker_copy = candmod.CandidatePool(cap=10)
worker_copy.restore(source.candidates.snapshot())
result = refresh_sync(engine, recipe_of(), worker_copy,
                      visible_ids=source.visible_ids,
                      newest_scope_id='200')
model.replace_ordered(list(result.result.items))
kept = rows_of(model)
check('N5 an empty refresh keeps the engagement and translation of the '
      'edited rows (%r)'
      % ([(row.favourited, row.translation is not None) for row in kept],),
      len(kept) == 2 and all(row.favourited for row in kept)
      and all(row.translation is not None for row in kept)
      and all('edited-live' in row.status.get('content') for row in kept))
engine.shutdown()


# --- N6: complete hashtag paging ------------------------------------------

ALL = list(range(1, 101))
tag_calls = []


def paged(tag, min_id, count):
    tag_calls.append((tag, min_id))
    start = 0 if min_id is None else int(min_id)
    page = [number for number in ALL if number > start][:count]
    return [post(number, content='tag') for number in page]


engine, _state, calls = make_engine(
    newer=[post(200)], newer_hashtag=paged)
result = refresh_sync(engine, recipe_of(includes=['gnome']),
                      candmod.CandidatePool(), count=40)
got = {text_id(status)
       for status in result.candidates.ordered_statuses()}
check('N6 a 100-post hashtag gap makes three calls (%d: %r)'
      % (len(tag_calls), tag_calls),
      len(tag_calls) == 3
      and [call[1] for call in tag_calls] == [None, '40', '80'])
check('N6 the hashtag gap retains all 100 ids (%d)'
      % len([number for number in ALL if str(number) in got]),
      all(str(number) in got for number in ALL))
check('N6 the hashtag pages are recorded and nothing was truncated (%r)'
      % ({key: result.deltas.get(key)
          for key in ('hashtag', 'hashtag_pages', 'hashtag_truncated')},),
      result.deltas.get('hashtag_pages') == 3
      and result.deltas.get('hashtag_truncated') == 0
      and result.deltas.get('hashtag') == 100)
check('N6 the hashtag paging never moves the scope high-water mark (%r)'
      % (result.newest_scope_id,), result.newest_scope_id == '200')
engine.shutdown()

soft_calls = []


def soft_then_down(tag, min_id, count):
    soft_calls.append((tag, min_id))
    if min_id is None:
        return [post(number, content='tag') for number in range(1, 41)]
    raise RuntimeError('tag down')


engine, _state, _calls = make_engine(
    newer=[post(200)], newer_hashtag=soft_then_down)
result = refresh_sync(engine, recipe_of(includes=['gnome']),
                      candmod.CandidatePool(), count=40)
got = {text_id(status)
       for status in result.candidates.ordered_statuses()}
check('N6 a later soft hashtag failure keeps the pages already fetched '
      '(%d calls, %d ids)'
      % (len(soft_calls), len([n for n in range(1, 41) if str(n) in got])),
      len(soft_calls) == 2 and result.deltas.get('hashtag') == 40
      and all(str(number) in got for number in range(1, 41)))
check('N6 the later soft failure is recorded, not raised (%r)'
      % (result.soft_errors,),
      any(message.startswith('hashtag:gnome:') and 'tag down' in message
          for message in result.soft_errors))
engine.shutdown()

counter = {'page': 0}


def always_full(tag, min_id, count):
    counter['page'] += 1
    base = counter['page'] * 1000
    return [post(base + offset, content='tag') for offset in range(count)]


engine, _state, _calls = make_engine(
    newer=[post(200)], newer_hashtag=always_full)
result = refresh_sync(engine, recipe_of(includes=['gnome']),
                      candmod.CandidatePool(), count=40)
check('N6 the page cap bounds a hashtag that never ends (%d pages, %r)'
      % (counter['page'], result.deltas.get('hashtag_pages')),
      counter['page'] == refreshmod.SCOPE_PAGE_CAP
      and result.deltas.get('hashtag_pages') == refreshmod.SCOPE_PAGE_CAP
      and result.deltas.get('hashtag_truncated') == 1
      and result.newest_scope_id == '200')
engine.shutdown()


# --- N7: the engine package imports no postcache --------------------------


def postcache_imports(directory):
    """(file, line) of every import of ``postcache`` under *directory*."""
    found = []
    for base, _dirs, names in os.walk(directory):
        for name in sorted(names):
            if not name.endswith('.py'):
                continue
            path = os.path.join(base, name)
            with open(path, encoding='utf-8') as handle:
                tree = ast.parse(handle.read(), path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if 'postcache' in alias.name.split('.'):
                            found.append((path, node.lineno))
                elif isinstance(node, ast.ImportFrom):
                    parts = (node.module or '').split('.')
                    if 'postcache' in parts or (
                            not (node.module or '').strip('.')
                            and any(alias.name == 'postcache'
                                    for alias in node.names)):
                        found.append((path, node.lineno))
    return found


violations = postcache_imports(os.path.join(srcdir, 'feedchef'))
check('N7 src/feedchef/ imports no postcache (%r)'
      % [os.path.relpath(path, srcdir) + ':' + str(line)
         for path, line in violations], violations == [])
probe = (
    'import sys\n'
    'sys.path.insert(0, %r)\n'
    'import src.feedchef.engine\n'
    'print(1 if "src.postcache" in sys.modules else 0)\n' % root)
ran = subprocess.run([sys.executable, '-c', probe], cwd=root,
                     capture_output=True, text=True, timeout=120)
check('N7 importing the engine does not load postcache (rc %d, out %r, '
      'err %r)' % (ran.returncode, ran.stdout.strip(),
                   ran.stderr.strip()[-200:]),
      ran.returncode == 0 and ran.stdout.strip() == '0')

sys.exit(1 if failures else 0)
