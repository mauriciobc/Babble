#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef pulse journal (``feedchef/pulse.py``), with no display.

Pulse only observes: a cook ranks and records the same with it as
without it. A committed first page and a committed recomposition each
write one line; a refused or superseded refresh, a peek, an older page,
a window emission, a live cook and a replay write none. A recomposition
counts words only from its new posts; direct posts and the text of
mention, hashtag and link anchors never reach the words, and a post
boosted three times is one author. Clear Audit Logs removes the journal,
a restart recovers the generation from a pulse-only folder, and the
byte trim keeps the newest lines under the cap.
"""

import json
import math
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
os.environ['TZ'] = 'America/Sao_Paulo'
time.tzset()

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures, pump_until

from gi.repository import GLib

from src import postcache
from src.feedchef import candidates as candmod
from src.feedchef import decisionlog as logmod
from src.feedchef import kitchen as kitchenmod
from src.feedchef import network_reach as reachmod
from src.feedchef import pantry as pantrymod
from src.feedchef import pulse as pulsemod
from src.feedchef import refresh as refreshmod
from src.feedchef import stages
from src.feedchef import storage as storagemod
from src.feedchef.engine import FeedEngine
from src.feedchef.recipe import BUZZ_DEFAULT, Modifier, default_recipe
from src.feedchef.stages import CookMode
from src.feedchefsource import FeedChefSource

_TMP = tempfile.TemporaryDirectory()
logmod.set_root(os.path.join(_TMP.name, 'logs'))
reachmod.set_root(os.path.join(_TMP.name, 'reach'))
postcache.set_root(os.path.join(_TMP.name, 'posts'))
storagemod.set_root(os.path.join(_TMP.name, 'recipes'))

NOW = datetime(2026, 1, 1, 15, 0, tzinfo=timezone.utc)   # 12:00 in São Paulo


def post(number, *, author=None, text='post', tags=(), minutes=10, fav=0,
         visibility='public'):
    number = int(number)
    author = author or 'a%d' % number
    return {'id': str(number),
            'created_at': (NOW - timedelta(minutes=minutes)).isoformat(),
            'content': '<p>%s</p>' % text, 'spoiler_text': '',
            'sensitive': False, 'favourites_count': fav,
            'reblogs_count': 0, 'replies_count': 0, 'visibility': visibility,
            'account': {'id': author, 'acct': author,
                        'url': 'https://ex.test/@%s' % author},
            'tags': [{'name': tag} for tag in tags], 'media_attachments': []}


def boost(number, original, booster):
    return {'id': str(number), 'created_at': NOW.isoformat(),
            'visibility': 'public',
            'account': {'id': booster, 'acct': booster,
                        'url': 'https://ex.test/@%s' % booster},
            'reblog': original}


def status_ids(items):
    return [str(item.get('id') or '') for item in items]


def recipe_of(trending=True):
    recipe = default_recipe('Pulse')
    recipe.kitchen.modifiers = [Modifier(type='trending')] if trending else []
    return recipe


def make_engine(*, scope=(), newer=(), key='acct#pulse'):
    state = {'scope': list(scope), 'newer': list(newer)}
    engine = FeedEngine(
        account_key=key, self_account_id='me',
        fetch_scope=lambda max_id, count: list(state['scope']),
        fetch_newer_scope=lambda min_id, count: list(state['newer']),
        ui_idle=lambda callback: GLib.idle_add(callback))
    engine.clock = lambda: NOW
    engine.audit = True
    engine.persist_log = True
    return engine, state


def journal(key='acct#pulse'):
    path = os.path.join(logmod.log_dir(key), 'pulse-g%d.jsonl'
                        % logmod._current_generation())
    try:
        with open(path, encoding='utf-8') as handle:
            return [json.loads(line) for line in handle if line.strip()]
    except OSError:
        return []


def drain(engine):
    """Wait until the engine worker ran everything queued before now."""
    done = threading.Event()
    engine.run_background(done.set)
    done.wait(10)


# --- words: anchors, direct posts, boosts ---------------------------------

linked = ('greve <span class="h-card"><a href="https://ex.test/@ana" '
          'class="u-url mention">@<span>anaclara</span></a></span> '
          '<a href="https://ex.test/tags/metro" class="mention hashtag">'
          '#<span>metroviario</span></a> <a href="https://jornal.example/x">'
          '<span>jornal.example/reportagem</span></a>')
original = post(1, author='b1', text='greve geral hoje')
words, total = pulsemod.tokens([
    post(2, author='b2', text=linked),
    post(3, author='b3', text=linked),
    post(4, author='b4', text='segredo segredo', visibility='direct'),
    post(5, author='b5', text='segredo', visibility='direct'),
    boost(6, original, 'c1'), boost(7, original, 'c2'),
    boost(8, original, 'c3'),
    post(9, author='b9', text='greve', tags=('greve',)),
    post(10, author='b10', text='nada', tags=('greve',)),
])
by_word = {row[0]: row for row in words}
check('anchor text (mention, hashtag, link) never becomes a word (%r)'
      % sorted(by_word),
      not {'anaclara', 'metroviario', 'jornal', 'example', 'reportagem'}
      & set(by_word))
check('direct posts never reach the words', 'segredo' not in by_word)
check('a post boosted three times is one post by its own author (%r)'
      % by_word.get('greve'),
      by_word.get('greve') == ['greve', 4, 4, 0.25]
      and 'geral' not in by_word)
check('hashtags count as #name from the post tags (%r)'
      % by_word.get('#greve'),
      by_word.get('#greve') == ['#greve', 2, 2, 0.5] and total == len(words))
shared = ['termo%s%s' % (first, second) for first in 'ab'
          for second in 'abcdefghijklmnopqrstuvwxyz'][:50]
cut, cut_total = pulsemod.tokens(
    [post(200 + i, author='x%d' % (i % 2), text=' '.join(shared))
     for i in range(4)])
check('at most 40 words are kept, most posts then by word, and tok_total '
      'counts them all (%d, %d)' % (len(cut), cut_total),
      len(cut) == pulsemod.MAX_TOKENS and cut_total == 50
      and [row[0] for row in cut] == sorted(shared)[:40])

# --- the threshold --------------------------------------------------------

check('no trending modifier: theta is null',
      pulsemod.theta_of(recipe_of(trending=False)) is None)
check('an unset threshold reads as BUZZ_DEFAULT',
      pulsemod.theta_of(recipe_of()) == round(BUZZ_DEFAULT, 3))
odd = recipe_of()
odd.kitchen.modifiers[0].growth_threshold = math.nan
old_scale = recipe_of()
old_scale.kitchen.modifiers[0].growth_threshold = 0.5
check('a threshold that never fires is null; the old slider scale is coerced',
      pulsemod.theta_of(odd) is None
      and pulsemod.theta_of(old_scale) == 3.0)
tags, hot = pulsemod.heat_fields(
    [post(1, author='a', tags=('x',)), post(2, author='b', tags=('x',))],
    None, NOW, 1.0)
check('unknown server trends leave the server counts null, never 0 (%r)'
      % hot,
      hot['server_tag'] is None and hot['server_status'] is None
      and hot['local'] == 2 and tags['count'] == 1 and hot['head5'] > 1.0)
server = kitchenmod.ServerTrendContext(trending_hashtags={'x': 1.0},
                                       trending_status_ids={'1'})
tags, hot = pulsemod.heat_fields(
    [post(1, author='a', tags=('x',)), post(2, author='b', tags=('x',))],
    server, NOW, 1.0)
check('server-trending tags leave the local heats and count apart (%r, %r)'
      % (tags, hot),
      tags['count'] == 0 and hot == {'local': 0, 'server_tag': 2,
                                     'server_status': 1, 'head5': 0.0})

# --- observe-only: the same ranking and record with pulse on or off --------

retained = [post(i, author='r%d' % (i % 3), text='retido antigo',
                 tags=('velho',), minutes=120, fav=i) for i in range(1, 9)]
delta = [post(i, author='n%d' % (i % 4), text='greve metro agora',
              tags=('greve',), minutes=5, fav=i % 3) for i in range(20, 28)]


def recompose_once():
    pantrymod._mlt_cache.clear()
    engine, _state = make_engine(newer=delta)
    pool = candmod.CandidatePool(cap=candmod.DEFAULT_CAP)
    pool.extend(retained, 'scope')
    result = engine.refresh_candidates_sync(
        recipe_of(), candidates=pool, count=40,
        visible_ids={'1', '2', '3'}, newest_scope_id='8')
    engine.shutdown()
    return result


def flat(value, prefix=''):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            out.update(flat(item, '%s/%s' % (prefix, key)))
        return out
    if isinstance(value, list):
        out = {}
        for index, item in enumerate(value):
            out.update(flat(item, '%s[%d]' % (prefix, index)))
        return out
    return {prefix: value}


first_off = second_off = None
real_observe = pulsemod.observe
pulsemod.observe = lambda *_args, **_kwargs: None
try:
    first_off = recompose_once()
    second_off = recompose_once()
finally:
    pulsemod.observe = real_observe
with_pulse = recompose_once()
record_a = flat(first_off.result.logger.record)
record_b = flat(second_off.result.logger.record)
volatile = {key for key in set(record_a) | set(record_b)
            if record_a.get(key) != record_b.get(key)}
record_on = flat(with_pulse.result.logger.record)
changed = sorted(key for key in set(record_a) | set(record_on)
                 if key not in volatile
                 and record_a.get(key) != record_on.get(key))
check('pulse on or off: the same order and scores',
      status_ids(first_off.result.items) == status_ids(with_pulse.result.items)
      and first_off.result.score_map == with_pulse.result.score_map)
check('pulse on or off: the same audit record (%r)' % changed[:5],
      not changed and len(record_on) > 50)
line = with_pulse.result.pulse
check('the off runs build no line; the on run builds one',
      first_off.result.pulse is None and isinstance(line, dict))

# --- a recomposition counts words only from its new posts -----------------

words = {row[0] for row in line['tok']}
check('a recomposition reads words from new_ids only (%r)' % sorted(words),
      {'greve', 'metro', '#greve'} <= words
      and not {'retido', 'antigo', '#velho'} & words)
check('the line counts all posts and the new ones by origin (%r)'
      % {key: line[key] for key in ('n', 'new', 'new_scope', 'new_tag',
                                    'trunc', 'mode')},
      line['n'] == 16 and line['new'] == 8 and line['new_scope'] == 8
      and line['new_tag'] == 0 and line['trunc'] == 0
      and line['mode'] == CookMode.RECOMPOSE)
check('the line carries its context (%r)'
      % {key: line[key] for key in ('v', 'hour', 'rev', 'arm', 'theta')},
      line['v'] == 1 and line['hour'] == 12 and line['t'] == NOW.timestamp()
      and line['rev'] == 18 and line['arm'] is None
      and line['theta'] == round(BUZZ_DEFAULT, 3)
      and len(line['ident']) == 16 and line['recipe'])
check('arrival and age read the new posts (%r, %r)'
      % (line['arr'], line['age50']),
      line['arr']['p50'] == 5.0 and line['arr']['span'] == 0.0
      and line['age50'] == 5.0 and line['boosts'] == 0)
check('the hot counts read the local heats against theta (%r, %r)'
      % (line['tags'], line['hot']),
      line['tags']['count'] == 2 and line['hot']['local'] == 16)

# --- which cooks build a line ---------------------------------------------

engine, state = make_engine(scope=retained)
recipe = recipe_of()
plain = engine.process_feed_sync(recipe)
named = engine._process_sync(
    recipe, stages.CookArgs(mode=CookMode.FIRST), on_stage=None,
    cancel=threading.Event())
older = engine._process_sync(
    recipe, stages.CookArgs(max_id='5', mode=CookMode.OLDER), on_stage=None,
    cancel=threading.Event())
hopped = engine._process_sync(
    recipe, stages.CookArgs(max_id='5', hop=1, mode=CookMode.FIRST),
    on_stage=None, cancel=threading.Event())
peeked = engine._process_sync(
    recipe, stages.CookArgs(peek=True, page_index=1001), on_stage=None,
    cancel=threading.Event())
check('a cook with no mode (a live cook, a window emission, a replay) '
      'builds no line, even with no cursor', plain.pulse is None)
check('a first page named FIRST builds one, with every post new (%r)'
      % (named.pulse or {}).get('new'),
      named.pulse is not None and named.pulse['mode'] == CookMode.FIRST
      and named.pulse['new'] == named.pulse['n'] == 8
      and named.pulse['new_scope'] == 8)
check('an older page, a later hop and a peek build none',
      older.pulse is None and hopped.pulse is None and peeked.pulse is None)
engine.persist_log = False
quiet = engine._process_sync(
    recipe, stages.CookArgs(mode=CookMode.FIRST), on_stage=None,
    cancel=threading.Event())
check('with the decision log off nothing is built', quiet.pulse is None)
engine.persist_log = True
record = with_pulse.result.logger.record
replayed = refreshmod.recompose_recorded(
    engine, recipe_of(), [row for row in with_pulse.result.scope_items],
    origins={}, metadata=refreshmod.recorded_metadata(
        list(with_pulse.result.scope_items), {}, record['recomposition']))
check('a replayed recomposition builds no line', replayed.pulse is None)
engine.shutdown()

# --- the feed source writes at commit only --------------------------------

key = 'acct#source'
engine, state = make_engine(scope=retained, key=key)
source = FeedChefSource(engine, recipe_of())
source.window_listener = None
done = []
source.fetch({}, lambda _src, task, *_args: done.append(source.finish(task)))
pump_until(lambda: done and not source.busy, seconds=10)
drain(engine)
lines = journal(key)
check('a committed first page writes one line (%r)'
      % [row.get('mode') for row in lines],
      len(lines) == 1 and lines[0]['mode'] == CookMode.FIRST)

state['newer'] = delta[:4]
answered = []
source.recompose(lambda *_args: answered.append(True),
                 visible_ids=set(status_ids(done[0])))
pump_until(lambda: answered and source._active is None, seconds=10)
drain(engine)
lines = journal(key)
check('a committed recomposition writes one more line (%r)'
      % [(row.get('mode'), row.get('new')) for row in lines],
      len(lines) == 2 and lines[1]['mode'] == CookMode.RECOMPOSE
      and lines[1]['new'] == 4)

state['newer'] = delta[4:]
answered = []
source.recompose(lambda *_args: answered.append(True), visible_ids=set())
source.journal.overflow = True     # the live changes cannot be reconciled
pump_until(lambda: answered and source._active is None, seconds=10)
drain(engine)
check('a refused recomposition writes nothing (%d lines, %r)'
      % (len(journal(key)), source.last_reconciliation_error),
      len(journal(key)) == 2 and source.last_reconciliation_error)

answered = []
source.recompose(lambda *_args: answered.append('first'), visible_ids=set())
source.recompose(lambda *_args: answered.append('second'), visible_ids=set())
pump_until(lambda: len(answered) == 2 and source._active is None, seconds=10)
drain(engine)
lines = journal(key)
check('a superseded recomposition writes nothing; the one that lands '
      'writes one line (%d lines)' % len(lines), len(lines) == 3)

source.peek(set())
pump_until(lambda: source._peek_token is None, seconds=10)
drain(engine)
check('a peek writes nothing', len(journal(key)) == 3)
engine.shutdown()

# --- the journal file: generation, clear, recovery, trim -------------------

stale = logmod._current_generation()
logmod.journal_pulse('acct#gen', {'n': 1}, stale)
logmod.clear()
check('Clear Audit Logs removes the pulse journal',
      not any(name.startswith('pulse-g')
              for _dir, _sub, names in os.walk(logmod.log_dir())
              for name in names))
logmod.journal_pulse('acct#gen', {'n': 2}, stale)
check('a line from a cook made before the clear is not written',
      not journal('acct#gen'))
folder = logmod.log_dir('acct#gen')
os.makedirs(folder, exist_ok=True)
with open(os.path.join(folder, 'pulse-g41.jsonl'), 'w',
          encoding='utf-8') as handle:
    handle.write('{}\n')
logmod._generation_root = None
check('a restart recovers the generation from a pulse-only folder (%d)'
      % logmod._current_generation(), logmod._current_generation() == 41)

limits = logmod._PULSE_MAX_BYTES, logmod._PULSE_KEEP_BYTES
logmod._PULSE_MAX_BYTES, logmod._PULSE_KEEP_BYTES = 2000, 1200
try:
    for index in range(200):
        logmod.journal_pulse('acct#trim', {'i': index, 'pad': 'x' * 20})
    path = os.path.join(logmod.log_dir('acct#trim'), 'pulse-g41.jsonl')
    kept = journal('acct#trim')
    size = os.path.getsize(path)
    mode = os.stat(path).st_mode & 0o777
finally:
    logmod._PULSE_MAX_BYTES, logmod._PULSE_KEEP_BYTES = limits
check('the trim keeps the newest lines, in order, under the cap '
      '(%d bytes, last %r)' % (size, kept[-1:] and kept[-1]['i']),
      size <= 2000 and kept[-1]['i'] == 199
      and [row['i'] for row in kept]
      == list(range(200 - len(kept), 200)) and len(kept) > 10)
check('the journal is private (0600: %o)' % mode, mode == 0o600)

sys.exit(1 if failures else 0)
