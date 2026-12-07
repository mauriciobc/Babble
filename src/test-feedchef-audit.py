#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef audit: the record the engine writes beside each decision log.

Display-free. The audit only observes, so the same world cooked with it on
and off must give the same posts, order, scores and counts; every record
the fuzz writes must replay identically; retention is per recipe (the last
20 cooks of each, under a 50 MB cap) and Clear Audit Logs works; the
sidecar that holds the text is private; an export carries counts,
verdicts, hashes and dates only; and capture costs at most 5 ms (p95) per
40-post page.
"""

import json
import os
import random
import re
import stat
import statistics
import sys
import tempfile
import time

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))
sys.path.insert(0, os.path.join(os.path.dirname(srcdir), 'bench'))

from src.testkit.feedchefkit import check, failures
from feedchefaudit import evaluate as evalmod
from feedchefaudit import fuzz
from feedchefaudit import replay as replaymod
from feedchefaudit.collect import collect
from feedchefaudit.records import expand, load
from src.feedchef import audit as auditmod
from src.feedchef import auditbuild as auditbuildmod
from src.feedchef import auditreport, words
from src.feedchef import decisionlog as logmod
from src.feedchef import deps
from src.feedchef import network_reach as reachmod

# 60 cases: the neutrality check compares the same seed's cook with the
# audit on and off, so its power grows with CASES, and the fuzz shapes are
# recipe-driven, not seed-driven. The volume bound is 12 posts per case, so
# a smaller CASES keeps its own floor. Raise FEEDCHEF_AUDIT_CASES for a
# deep sweep (the nightly tier may set 240).
CASES = int(os.environ.get('FEEDCHEF_AUDIT_CASES', '60'))
TIMED = int(os.environ.get('FEEDCHEF_AUDIT_TIMED', '60'))
TMP = tempfile.mkdtemp(prefix='feedchef-audit-')
reachmod.set_root(os.path.join(TMP, 'reach'))


def fresh_logs(name):
    root = os.path.join(TMP, name)
    logmod.set_root(root)
    return root


def hide_some(status):
    return int(status['id']) % 7 == 0


def page_view(result):
    return (result.items, result.score_map, result.author_counts,
            result.has_more, result.scope_oldest_id,
            result.next_page_max_id, result.kitchen_meta, result.guard)


# --- neutrality: the same world with the audit on and off ----------------

fresh_logs('neutral')
different = []
pages_seen = posts_seen = hidden_posts = 0
for case in range(CASES):
    rng = random.Random(1000 + case)
    recipe = fuzz.random_recipe(rng)
    world = fuzz.World(rng, recipe)
    # Every fourth cook is a cook of the A/B optimizer (the variant is
    # recorded, never read, so it too leaves the page as it was).
    mine, other = auditmod.recipe_hash(recipe), 'f' * 64
    variant = None if case % 4 else {
        'id': 'AB'[case // 4 % 2], 'seed': case, 'n': 0,
        'original': mine if case // 4 % 2 == 0 else other,
        'proposed': mine if case // 4 % 2 == 1 else other}
    on = fuzz.cook(world, recipe, case, now=fuzz.NOW, hide=hide_some,
                   variant=variant)
    off = fuzz.cook(world, recipe, case, audit=False, now=fuzz.NOW,
                    hide=hide_some, variant=variant)
    if len(on) != len(off) or any(
            page_view(a) != page_view(b) for a, b in zip(on, off, strict=True)):
        different.append(1000 + case)
    pages_seen += len(on)
    posts_seen += sum(len(r.items) for r in on)
    hidden_posts += sum(
        e['removal'] is not None and e['removal']['reason'] == 'viewer_hide'
        for r in on for e in r.logger.record['posts'])
check('audit on and off agree on items, order, scores, counts and meta '
      '(%d cooks, %d pages, %d posts shown, %d viewer hides)%s'
      % (CASES, pages_seen, posts_seen, hidden_posts,
         ' -- seeds %r' % different[:5] if different else ''),
      not different and posts_seen > 10 * CASES and hidden_posts > 0)
check('a cook with the audit off has no audit record',
      off[0].logger.record is None)

# --- every record the fuzz wrote replays identically ----------------------

logs = [load(path) for path in expand([fresh_logs('neutral')])]
audit_logs = [item for item in logs if item.record]
results = [replaymod.replay(item) for item in audit_logs]
bad = [(item.record['cook_id'], r.detail)
       for item, r in zip(audit_logs, results, strict=True)
       if r.status != 'identical']
check('every fuzz record replays identically (%d of %d)'
      % (len(results) - len(bad), len(results)),
      not bad and len(results) >= CASES)
if bad:
    print('   ', bad[:3])
tally = evalmod.Tally()
for pages in evalmod.group_cooks(audit_logs).values():
    tally.merge(evalmod.evaluate_cook(pages))
check('every fuzz cook passes every recipe check (%s)' % ', '.join(
    '%s %d' % (rule, tally.checked[rule]) for rule in evalmod.RULES),
    tally.ok() and all(
        tally.checked[rule] for rule in evalmod.RULES
        # Posts are only guessed at with py3langid (CI installs it).
        if (rule != 'language' or not deps.unavailable_reason('py3langid'))
        # A merge exists only for a peek that was shown: the self-test and
        # 'feedchef peek' judge it.
        and rule != 'merge'))
record = audit_logs[0].record
check('the record is schema 2, from engine revision %d, app "dev"'
      % auditmod.ENGINE_REV,
      record['schema'] == 2 and record['engine_rev'] == auditmod.ENGINE_REV
      and record['app']['version'] == 'dev')
by_reason = {}
for item in audit_logs:
    summary = item.record['summary']
    check_sum = summary['selected'] + sum(summary['by_reason'].values())
    if check_sum != summary['pantry_in']:
        by_reason['sum'] = item.record['cook_id']
    for reason in summary['by_reason']:
        if not auditmod.is_reason(reason):
            by_reason[reason] = 1
check('every post is selected or removed once, for a reason of the closed '
      'set', not by_reason)

# --- the sidecar is private; an export carries no text, handle or id ------

some = audit_logs[0]
mode = stat.S_IMODE(os.stat(auditmod.sidecar_path(some.path)).st_mode)
check('the text sidecar is mode 0600 (%o)' % mode, mode == 0o600)
dir_mode = stat.S_IMODE(os.stat(os.path.dirname(some.path)).st_mode)
check('the log folder is 0700 (%o)' % dir_mode, dir_mode == 0o700)
export = os.path.join(TMP, 'export.json')
lines = []
collect([fresh_logs('neutral')], json_path=export, out=lines.append)
with open(export, encoding='utf-8') as handle:
    exported = handle.read()
secrets = set()
for item in audit_logs:
    for entry in item.record['posts']:
        secrets.update((entry['id'], entry['cid']))
        for key in ('author_id', 'booster_id'):
            if entry['facts'][key]:
                secrets.add('"%s"' % entry['facts'][key])
    secrets.update((item.record['recipe']['id'], item.record['cook_id'],
                    item.record['session_id']))
    for row in (item.sidecar or {}).values():
        secrets.add(row['text'][:20])
# A post id is a run of digits that could sit inside a hex hash by
# chance: it counts as leaked only as a token of its own.
# Ids and hashes are whole tokens (looked up in a set: the export has grown
# a quality section per recipe, and a regex scan per id is minutes); what has
# punctuation or spaces in it (a handle in quotes, the start of a text) is
# searched for as before.
tokens = set(re.findall(r'[0-9A-Za-z]+', exported))
leaked = sorted(
    s for s in secrets if s and (
        s in tokens if re.fullmatch(r'[0-9A-Za-z]+', s) else re.search(
            r'(?<![0-9A-Za-z])%s(?![0-9A-Za-z])' % re.escape(s), exported)))
check('the export (%d bytes) carries none of %d ids, handles or texts%s'
      % (len(exported), len(secrets), ' -- %r' % leaked[:3] if leaked
         else ''), not leaked)
exports = json.loads(exported)
check('the export has the recipe hash, dates, counts and verdicts',
      exports['recipes'] and all(
          re.fullmatch(r'[0-9a-f]{64}', row['recipe_hash'])
          and re.fullmatch(r'\d{4}-\d\d-\d\d', row['last_day'])
          and row['verdicts']['promises'] in ('PASS', 'FAIL', 'n/a')
          for row in exports['recipes']))

# --- retention ----------------------------------------------------------

root = fresh_logs('retention')


def persist(recipe_id, cook_id, pad=0, pages=1):
    for _page in range(pages):
        rec = auditmod.Recorder(fuzz.default_recipe(recipe_id),
                                cook_id=cook_id)
        rec.sidecar['pad'] = {'text': 'x' * pad}
        logger = logmod.FeedDecisionLogger(recipe_id, rec, cook_id)
        logger.persist()
    time.sleep(0.004)


def cooks_of(recipe_id):
    return {re.search(r'__c([0-9a-f]+)_', name).group(1)
            for name in os.listdir(root)
            if name.startswith('session_') and '_%s__c' % recipe_id in name}


for number in range(25):
    persist('busy', '%012x' % number, pages=2)
    if number < 5:
        persist('quiet', '%012x' % (100 + number))
busy, quiet = cooks_of('busy'), cooks_of('quiet')
check('a busy recipe keeps its last 20 cooks (%d), all their pages'
      % len(busy), busy == {'%012x' % n for n in range(5, 25)}
      and sum(1 for n in os.listdir(root) if '_busy__c' in n
              and not n.endswith('.text.json')) == 40)
check('a busy recipe never evicts another one (%d cooks of 5)' % len(quiet),
      len(quiet) == 5)
removed, undeleted = logmod.clear('quiet')
check('clear(id) removes one recipe only (%d cooks)' % removed,
      removed == 5 and not undeleted and not cooks_of('quiet')
      and cooks_of('busy'))
logmod.MAX_BYTES = 300 * 1024
for number in range(12):
    persist('big', '%012x' % (200 + number), pad=60 * 1024)
total = sum(os.path.getsize(os.path.join(root, n)) for n in os.listdir(root))
check('the folder stays under its size cap (%d of %d bytes), oldest first'
      % (total, logmod.MAX_BYTES), total <= logmod.MAX_BYTES
      and '%012x' % 211 in cooks_of('big') and '%012x' % 200 not in
      cooks_of('big'))
logmod.MAX_BYTES = 50 * 1024 * 1024
removed, undeleted = logmod.clear()
check('clear removes every log and sidecar (%d cooks)' % removed,
      removed > 0 and not undeleted and not [n for n in os.listdir(root)
                           if n.startswith('session_')])

# --- the source: one cook id per refresh session, the audit of a post ------

from gi.repository import GLib

from src import feedchefbridge
from src.feedchef.engine import FeedResult
from src.feedchefsource import FeedChefSource, viewer_hides


class _Logger:
    def __init__(self, record):
        self.record = record


class _FakeEngine:
    def __init__(self):
        self.calls = []

    def cancel(self):
        pass

    def process_feed(self, recipe, **kwargs):
        self.calls.append(kwargs)
        number = len(self.calls)
        record = {'posts': [{'id': 'p%d' % number}]}
        kwargs['on_done'](FeedResult(
            items=[{'id': 'p%d' % number}], next_page_max_id=None,
            has_more=True, scope_oldest_id='c%d' % number,
            logger=_Logger(record)))


def fetch(source, params):
    got = []
    source.fetch(params, lambda _obj, result, _data: got.append(result))
    context = GLib.MainContext.default()
    for _spin in range(200):
        if got:
            break
        context.iteration(False)
    return source.finish(got[0])


engine = _FakeEngine()
source = FeedChefSource(engine, fuzz.default_recipe('source'))
fetch(source, {})
fetch(source, {'max_id': 'x'})
fetch(source, {})
first, older, refresh = engine.calls
check('an older page goes on with its cook, a refresh starts another',
      first['cook_id'] == older['cook_id'] != refresh['cook_id']
      and (first['page_index'], older['page_index'],
           refresh['page_index']) == (0, 1, 0)
      and first['hop'] == older['hop'] == 0)
found = source.audit_for('p3')
check('audit_for finds a post of the shown page, last_audit is its page',
      found is not None and found[0]['id'] == 'p3'
      and source.last_audit is found[1])
check('a refresh forgets the pages of the cook it replaced',
      source.audit_for('p1') is None and source.audit_for('zzz') is None)
check('the hide filter takes the one clock reading of the page',
      viewer_hides.takes_now is True)
check('the engine is made with the version the launcher sets, "dev" '
      'otherwise', feedchefbridge.app_version() == 'dev')

# --- cost: at most 5 ms (p95) per 40-post page --------------------------

fresh_logs('timing')
deltas = []
shown = []
for case in range(TIMED):
    rng = random.Random(5000 + case)
    recipe = fuzz.random_recipe(rng)
    world = fuzz.World(rng, recipe)
    cells = {}
    for flag in (False, True, False, True, False, True):
        logmod.clear()
        started = time.perf_counter()
        pages = fuzz.cook(world, recipe, case, pages=1, count=40,
                          audit=flag, now=fuzz.NOW, hide=hide_some)
        cells.setdefault(flag, []).append(time.perf_counter() - started)
    deltas.append((min(cells[True]) - min(cells[False])) * 1000.0)
    shown.append(len(pages[0].items))
deltas.sort()
p95 = deltas[min(len(deltas) - 1, int(len(deltas) * 0.95))]
print('# capture cost per page over %d pages: median %.2f ms, p95 %.2f ms, '
      'max %.2f ms' % (len(deltas), statistics.median(deltas), p95,
                       deltas[-1]))
check('capture adds at most 5 ms (p95) per 40-post page (%.2f ms)' % p95,
      p95 <= 5.0)
# What keeps it there: what is the same for every record of a process is
# asked once (the installed version of the language detector, the text of a
# post that the diet, the contract, the guard and the audit all read).
from src.feedchef import langguess as langmod
from src.feedchef import textutil as textmod
check('the capture reads nothing twice: the detector\'s version and the '
      'text of a post are cached (%s, %s)' % (
          langmod.version.cache_info(), textmod._strip.cache_info()),
      langmod.version.cache_info().hits > 0
      and textmod._strip.cache_info().hits > 0
      and textmod.strip_html('<p>a<br>b</p>') == textmod._strip.__wrapped__(
          '<p>a<br>b</p>', False)
      and textmod.strip_html(None) == '' and textmod.strip_html('') == ''
      and textmod.strip_html('<p>x</p>', drop_quote_inline=True).strip()
      == 'x')

# --- defects an adversarial review found --------------------------------

import ast
import logging
import threading
from datetime import timedelta

from src.feedchef import kitchen as kitchenmod
from src.feedchef import pantry as pantrymod
from src.feedchef.engine import FeedEngine
from src.feedchef.recipe import Modifier


def post(sid, author='a1', text='a plain note about the weather today',
         tags=(), fav=1, minutes=30):
    status = {
        'created_at': (fuzz.NOW - timedelta(minutes=minutes)).isoformat(),
        'content': '<p>%s</p>' % text, 'spoiler_text': '',
        'sensitive': False, 'language': 'en', 'favourites_count': fav,
        'reblogs_count': 0, 'replies_count': 0, 'account': {'id': author},
        'tags': [{'name': name} for name in tags],
        'media_attachments': []}
    if sid is not None:
        status['id'] = sid
    return status


class Fixed:
    """Fetches that return fixed lists."""

    def __init__(self, scope, tags=None, focus=None, follows=()):
        self.scope, self.tags = scope, tags or {}
        self.focus, self.follows = focus or [], sorted(follows)

    def engine(self, **extra):
        engine = FeedEngine(
            account_key='h#me', self_account_id='me',
            fetch_scope=lambda max_id, count: list(self.scope),
            fetch_hashtag=lambda tag, count: list(self.tags.get(tag, [])),
            search_statuses=lambda query: list(self.focus),
            fetch_trends=lambda: kitchenmod.ServerTrendContext(
                trending_hashtags={}, trending_status_ids=set()),
            fetch_following_page=lambda max_id: (
                [{'id': a} for a in self.follows], None), **extra)
        engine.clock = lambda: fuzz.NOW
        engine.init_preload()
        return engine

    def cook(self, recipe, root, audit=True, hide=None, **extra):
        logmod.set_root(root)
        pantrymod._mlt_cache.clear()
        engine = self.engine(**extra)
        engine.audit = audit
        try:
            return engine.process_feed_sync(
                recipe, count=40, author_counts={}, hide=hide,
                cook_id='cx', page_index=0)
        finally:
            engine.shutdown()
            engine._reach_executor.shutdown(wait=True)


def logs_in(root):
    return [load(path) for path in expand([root])]


# 5. ids that are not digits, a post with no id, a post twice in a source.
pleroma = ['AbC9x', 'AbC9a', 'zz', 'AbC9x', 'A1b2', 'Zz9']
world = Fixed(
    [post(sid, author='u%d' % (i % 3), tags=['coffee'] if i % 2 else (),
          fav=i % 4) for i, sid in enumerate(pleroma)]
    + [post(None, tags=['news']), post(None)],
    tags={'tea': [post('tea1', tags=['tea']), post('AbC9a', tags=['tea'])]},
    focus=[post('foc1'), post('foc1'), post('AbC9a')])
recipe = default = fuzz.default_recipe('pleroma')
recipe.pantry.hashtags_include = ['tea']
recipe.kitchen.active_focus_keywords = ['coffee']
recipe.kitchen.modifiers = [
    Modifier(type='heat', percentile_threshold=25),
    Modifier(type='diversity', max_per_cluster=1,
             diversity_dimensions=['author'])]
recipe.pantry.hashtags_include = []
root = os.path.join(TMP, 'pleroma')
result = world.cook(recipe, root, hide=lambda s: s.get('id') == 'zz')
page = logs_in(root)[0]
again = replaymod.replay(page)
check('a source with ids that are not digits, an id twice and posts with '
      'no id replays identically (%s)' % (again.detail or again.status),
      again.status == 'identical')
summary = page.record['summary']
check('the record counts the duplicates and the posts with no id '
      '(%d, %d)' % (summary['duplicates'], summary['no_id']),
      summary['duplicates'] >= 2 and summary['no_id'] == 2
      and page.record['sources']['scope'][-1] == {'tags': []})
check('and passes evaluate', evalmod.evaluate_record(page).ok()
      and evalmod.evaluate_cook([page]).overall() == 'PASS')

# 6. a preview leaves no audit record.
from src import feedchefbridge

check('make_engine(audit=False) makes an engine with no audit, True is '
      'the default',
      feedchefbridge.make_engine(None, 'i#1', '1', recipe, audit=False
                                 ).audit is False
      and feedchefbridge.make_engine(None, 'i#1', '1', recipe).audit is True)
with open(os.path.join(os.path.dirname(srcdir), 'src',
                       'feedchefpreview.py'), encoding='utf-8') as handle:
    calls = [node for node in ast.walk(ast.parse(handle.read()))
             if isinstance(node, ast.Call)
             and getattr(node.func, 'id', '') == 'make_engine']
check('the preview dialog asks for an engine with audit=False',
      len(calls) == 1 and any(
          kw.arg == 'audit' and getattr(kw.value, 'value', None) is False
          for kw in calls[0].keywords))

# 7: (the report of a replay is tested in the self-test.)

# 8a. a hook that cannot record never reaches the cook.
rec = auditmod.Recorder(fuzz.default_recipe('hooks'))
hooks = ('clock', 'fetched', 'hashtag_fetched', 'pantry', 'counts',
         'follow_state', 'diet_decisions', 'reach_removed', 'viewer_checked',
         'trends_seen', 'judged_scores', 'heat_map', 'factor', 'kitchen_cut',
         'guard_verdict', 'finish', 'failed', 'cancelled')
raised = []
for name in hooks:
    try:
        getattr(rec, name)(object(), object(), object())
    except Exception as error:
        raised.append('%s: %s' % (name, type(error).__name__))
check('no audit hook raises on what it cannot read (%d hooks)%s'
      % (len(hooks), ' -- %r' % raised[:3] if raised else ''), not raised)
check('a recorder that gave up builds a failed record with a note, no '
      'posts', rec.build()['outcome']['status'] == 'failed'
      and 'audit capture failed' in rec.build()['outcome']['error']
      and not rec.build()['posts'])


def broken_facts(rec, build, status, ref):
    raise ValueError('a post the recorder cannot read')


plain = Fixed([post('%d' % (900 + i), author='u%d' % (i % 4))
               for i in range(20)])
real = auditbuildmod._facts
auditbuildmod._facts = broken_facts
try:
    shown = plain.cook(fuzz.default_recipe('broken'),
                       os.path.join(TMP, 'broken'))
finally:
    auditbuildmod._facts = real
quiet = plain.cook(fuzz.default_recipe('broken'),
                   os.path.join(TMP, 'quiet'), audit=False)
record = logs_in(os.path.join(TMP, 'broken'))[0].record
check('a post the recorder cannot read behaves as audit off: same posts, '
      'the record says it failed',
      page_view(shown) == page_view(quiet) and shown.items
      and record['outcome']['status'] == 'failed'
      and 'audit capture failed' in record['outcome']['error']
      and record['outputs']['order'] == []
      and evalmod.evaluate_record(
          logs_in(os.path.join(TMP, 'broken'))[0]).ok())

# 8b. a failed cook's error holds no token and no query string.
def leak(max_id, count):
    raise RuntimeError('HTTP 500 https://secret.example/api/v1/timelines/'
                       'home?access_token=SECRETTOKEN&max_id=1 '
                       'Authorization: Bearer SECRETBEARER')


root = os.path.join(TMP, 'leak')
logmod.set_root(root)
engine = Fixed([]).engine()
engine.fetch_scope = leak
try:
    engine.process_feed_sync(fuzz.default_recipe('leak'), cook_id='c',
                             page_index=0)
except RuntimeError:
    pass
engine.shutdown()
engine._reach_executor.shutdown(wait=True)
text = open(logs_in(root)[0].path, encoding='utf-8').read()
check('a failed cook records its error without a token, a bearer or a '
      'query string',
      'SECRETTOKEN' not in text and 'SECRETBEARER' not in text
      and 'access_token' not in text and 'max_id=1' not in text
      and 'HTTP 500' in text)

# 8c. clear removes temporary files too.
root = fresh_logs('tmpfiles')
os.makedirs(root, exist_ok=True)
for name in ('session_1_k0__cdead_abcdef.text.json.tmp',
             'session_1_k0__cdead_abcdef.json.tmp',
             'session_2_k1.json.tmp',
             'session_1_k0__cdead_abcdef.json.%s.tmp' % ('ab12' * 8),
             'session_1_k0__cdead_abcdef.text.json.%s.tmp' % ('cd34' * 8)):
    with open(os.path.join(root, name), 'w', encoding='utf-8') as handle:
        handle.write('{"p0":{"text":"SECRET"}}')
persist('k0', 'dead')
logmod.clear()
check('clear removes the temporary files, sidecar ones included',
      os.listdir(root) == [])

# 8d. a log folder with looser permissions is made private.
root = fresh_logs('loose')
os.makedirs(root, mode=0o755, exist_ok=True)
os.chmod(root, 0o755)
persist('k0', 'beef')
mode = stat.S_IMODE(os.stat(root).st_mode)
check('an existing log folder that was open to others becomes 0700 (%o)'
      % mode, mode == 0o700)

# 8e. the cap trims the pages of a single oversized cook, oldest first.
root = fresh_logs('onecook')
logmod.MAX_BYTES = 100 * 1024
persist('solo', 'aaaa', pad=30 * 1024, pages=12)
logmod.MAX_BYTES = 50 * 1024 * 1024
total = sum(os.path.getsize(os.path.join(root, n)) for n in os.listdir(root))
pages_left = [n for n in os.listdir(root) if not n.endswith('.text.json')]
check('one cook over the size cap loses its oldest pages (%d bytes of '
      '%d, %d pages left), the newest stays' % (
          total, 100 * 1024, len(pages_left)),
      total <= 100 * 1024 and 1 <= len(pages_left) < 12)
logmod.MAX_BYTES = 1
persist('solo2', 'bbbb', pad=1024, pages=3)
logmod.MAX_BYTES = 50 * 1024 * 1024
check('a cap smaller than one page still keeps the newest page',
      len([n for n in os.listdir(root) if '_solo2__' in n
           and not n.endswith('.text.json')]) == 1)

# 8f. a log folder that cannot be written is a warning, never a failed cook.
if os.geteuid() != 0:
    root = os.path.join(TMP, 'readonly')
    os.makedirs(root)
    os.chmod(root, 0o500)
    seen = []

    class Catch(logging.Handler):
        def emit(self, entry):
            seen.append(entry.getMessage())

    handler = Catch()
    logging.getLogger('babble.feedchef').addHandler(handler)
    try:
        for flag in (True, False):
            done = plain.cook(fuzz.default_recipe('ro'), root, audit=flag)
            check('an unwritable log folder: the cook still succeeds '
                  '(audit %s, %d posts)' % (flag, len(done.items)),
                  len(done.items) > 0)
    finally:
        logging.getLogger('babble.feedchef').removeHandler(handler)
        os.chmod(root, 0o700)
    check('and the failure is logged as a warning (%d)' % len(seen),
          any('could not write' in line for line in seen))

# 4. a cook cancelled after its record was written does not stay 'ok'.
root = os.path.join(TMP, 'cancel')
logmod.set_root(root)
engine = plain.engine()
done = threading.Event()
engine.audit = True
engine.process_feed(
    fuzz.default_recipe('cancel'), count=40, cook_id='cc', page_index=0,
    hide=lambda status: (engine.cancel(), False)[1],
    on_done=lambda result: done.set())
engine._current.result(timeout=20)
engine.shutdown()
engine._reach_executor.shutdown(wait=True)
cancelled = logs_in(root)
check('a cook cancelled during its page is recorded as cancelled, and its '
      'on_done never ran (%s)' % [p.record['outcome']['status']
                                  for p in cancelled],
      not done.is_set() and cancelled
      and all(p.record['outcome']['status'] == 'cancelled'
              for p in cancelled))
check('a cancelled record is not a page: evaluate passes, replay skips',
      all(evalmod.evaluate_record(p).ok() for p in cancelled)
      and all(replaymod.replay(p).status == 'skipped' for p in cancelled))
root = os.path.join(TMP, 'late')
result = plain.cook(fuzz.default_recipe('late'), root)
result.logger.mark_cancelled()
late = logs_in(root)[0]
check('a record already written is rewritten as cancelled when the cook '
      'was cancelled after it', late.record['outcome']['status']
      == 'cancelled' and result.logger.record['outcome']['status']
      == 'cancelled')

# --- the words of a record say only what the record holds ------------------

REPORT_RULES = auditreport.rule_titles(words.ENGLISH)
EXTRA_PASSED = {'Your Own Post', 'From Someone You Follow',
                'Allowed by the Network Rule', 'Allowed by Your Filters',
                'No Checks Passed', 'No Rules Applied'}
fresh_logs('words')
posts_read = passed_rows = skipped_rules = not_checked = numbers = 0
wrong = []
for case in range(60):
    rng = random.Random(5000 + case)
    recipe = fuzz.random_recipe(rng)
    world = fuzz.World(rng, recipe)
    for result in fuzz.cook(world, recipe, case, pages=2, now=fuzz.NOW,
                            hide=hide_some):
        record = result.logger.record
        for entry in record['posts']:
            posts_read += 1
            sections = {s.title: s.rows for s in
                        auditreport.explain_post(entry, record)}
            rules = entry['rules']
            judged = isinstance((entry['sent'] or {}).get('score'),
                                (int, float))
            # Only Positive passes an unjudged post without checking its
            # tone, so it is not a check it passed.
            passed = {title for rule, title in REPORT_RULES.items()
                      if rules.get(rule) == 'pass'
                      and (rule != 'positive_only' or judged)}
            skipped_rules += sum(1 for v in rules.values() if v == 'n/a')
            shown = {row.title for row in sections['Checks It Passed']}
            passed_rows += len(shown)
            if (shown - EXTRA_PASSED) != passed \
                    or (passed and shown & {'No Rules Applied',
                                            'No Checks Passed'}):
                wrong.append(('passed', case, entry['id']))
            if not judged and REPORT_RULES['positive_only'] in shown:
                wrong.append(('tone claimed', case, entry['id']))
            # A rule that did not apply is never listed as passed.
            for rule, verdict in rules.items():
                if verdict != 'pass' and REPORT_RULES.get(rule) in shown:
                    wrong.append(('n/a shown', case, entry['id']))
            sent = entry['sent']
            tone = [r for r in sections.get('About This Post', [])
                    if r.title == 'Tone']
            unchecked = sections.get('Not Checked', [])
            if bool(sent and isinstance(sent['score'], (int, float))) != bool(tone) \
                    or any(not r.value for r in tone):
                wrong.append(('tone', case, entry['id']))
            if sent and sent['score'] is None:
                not_checked += 1
                if [r.title for r in unchecked] != ['Tone'] or tone:
                    wrong.append(('not checked', case, entry['id']))
            elif unchecked:
                wrong.append(('not checked without reason', case,
                              entry['id']))
            if entry['facts'].get('lang'):
                language = [r for r in sections['About This Post']
                            if r.title == 'Language']
                if not language or not language[0].value \
                        or language[0].value == entry['facts']['lang']:
                    wrong.append(('language', case, entry['id']))
            if bool(entry['facts'].get('boost')) != any(
                    r.title == 'Boosted'
                    for r in sections['Where It Came From']):
                wrong.append(('boost', case, entry['id']))
            ranked = sections.get('How It Was Ranked')
            if ranked is None:
                continue
            by_title = {r.title: r for r in ranked}
            score = entry['score']
            if score is None:
                continue
            numbers += 1
            if by_title['Reactions'].value != '%.1f' % score['base'] \
                    or by_title['Score'].value != '%.1f' % score['final']:
                wrong.append(('numbers', case, entry['id']))
            for key, title in (('fresh', 'Freshness'), ('sent', 'Positive Tone'),
                               ('trend', 'Trending')):
                if title not in by_title:
                    continue
                text = by_title[title].value
                factor = score[key]
                if text.startswith('× less than'):
                    ok = 0 < factor < 0.001
                else:
                    ok = abs(float(text[2:]) - factor) <= 0.05 * factor \
                        + 1e-12
                if not ok or text in ('× 0', '× 0.0') and factor != 0:
                    wrong.append(('factor', case, entry['id'], text, factor))
            position = by_title.get('Position')
            if position and position.value != '%d of %d' % (
                    entry['rank'] + 1, record['summary']['selected']):
                wrong.append(('position', case, entry['id']))
check('every statement of Why This Post? is in the record: passed rows are '
      'rules that passed, never one that did not apply, tone only when '
      'judged, every number matches (%d posts, %d passed rows, %d n/a rules, '
      '%d not judged, %d scored)%s'
      % (posts_read, passed_rows, skipped_rules, not_checked, numbers,
         ' -- %r' % wrong[:3] if wrong else ''),
      not wrong and posts_read > 500 and skipped_rules > 0 and numbers > 100)
check('a small factor is never written as zero',
      auditreport._factor(0.004, words.ENGLISH) == '× 0.004'
      and auditreport._factor(0.00001, words.ENGLISH)
      == '× less than 0.001'
      and auditreport._factor(0, words.ENGLISH) == '× 0'
      and auditreport._factor(1.234, words.ENGLISH) == '× 1.23')
check('a language with no name is "Another language", never its code',
      auditreport._language_name('xx', words.ENGLISH)
      == 'Another language'
      and auditreport._language_name('xx', words.Words(
          lambda t: t, words._plural, lambda c: 'Xish'))  == 'Xish')

# The reader-outcome journal lives and dies with the audit logs.
logmod.journal_action('acct#journal', {
    'epoch': 1.0, 'post_id': '42', 'action': 'favourite',
    'cook_id': 'cook-1', 'recipe_id': 'r1', 'variant': 'B'})
_journaled = logmod.read_actions('acct#journal')
check('proof: a reader action journals under the account and reads '
      'back; Clear Audit Logs deletes it with the logs',
      len(_journaled) == 1 and _journaled[0]['post_id'] == '42'
      and _journaled[0]['variant'] == 'B')
logmod.clear()
check('proof: after Clear, the journal reads empty (new generation)',
      logmod.read_actions('acct#journal') == [])
logmod.journal_action('acct#journal', {
    'epoch': 2.0, 'post_id': '43', 'action': 'bookmark',
    'cook_id': 'cook-2', 'recipe_id': 'r1', 'variant': 'A'})
# Simulate a restart: the in-memory generation resets, the persisted
# one (written by clear) must be adopted so the entry survives.
logmod._generation = 0
logmod._generation_root = None
check('proof: a post-Clear journal entry survives a restart (the '
      'generation is persisted, not process memory)',
      [a['post_id'] for a in logmod.read_actions('acct#journal')]
      == ['43'])
# Bounds: the trim keeps the newest lines; the tail read returns them.
_outcome_file = logmod._outcome_path(
    'acct#journal', logmod._current_generation())
with open(_outcome_file, 'w', encoding='utf-8') as _handle:
    for _i in range(3000):
        _handle.write('{"post_id": "%d", "action": "favourite", '
                      '"epoch": 3.0}\n' % _i)
logmod._trim_outcomes(_outcome_file)
_trimmed = logmod.read_actions('acct#journal')
check('proof: the journal trim keeps the newest entries and the tail '
      'read returns them',
      len(_trimmed) == logmod._JOURNAL_KEEP_LINES
      and _trimmed[0]['post_id'] == '1000'
      and _trimmed[-1]['post_id'] == '2999')
# A journal write failure (here: the log root is a file, so no
# directory can be made) is logged by the journal itself, once, and
# never raised into the toggle that succeeded on the server.
import logging as _logging

_journal_records = []


class _CaptureHandler(_logging.Handler):
    def emit(self, record):
        _journal_records.append(record)


_saved_root = logmod._root
_capture = _CaptureHandler()
_logging.getLogger('babble.feedchef').addHandler(_capture)
try:
    with tempfile.NamedTemporaryFile(delete=False) as _root_file:
        _root_path = _root_file.name
    logmod.set_root(_root_path)
    logmod.journal_action('acct#journal', {'post_id': 'x'})
    logmod.journal_action('acct#journal', {'post_id': 'y'})
finally:
    _logging.getLogger('babble.feedchef').removeHandler(_capture)
    logmod.set_root(_saved_root)
    os.unlink(_root_path)
_journal_warnings = [r for r in _journal_records
                      if r.levelno >= _logging.WARNING
                      and 'journal write failed' in r.getMessage()]
check('proof: a journal write failure warns once and never raises',
      len(_journal_warnings) == 1)

sys.exit(1 if failures else 0)
