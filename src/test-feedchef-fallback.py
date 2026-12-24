#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef's freshness fade through the kitchen, the contract, the
audit, replay and evaluate, and the quality section of the audit CLI
(bench/feedchef_audit.py quality), whose JSON carries numbers, ids, hashes
and dates only. No display, no network."""

import json
import os
import random
import re
import subprocess
import sys
import tempfile
from datetime import timedelta

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))
sys.path.insert(0, os.path.join(os.path.dirname(srcdir), 'bench'))

from src.testkit.feedchefkit import check, failures
from src.feedchef import heat
from src.feedchef import quality
from src.feedchef import audit as auditmod
from src.feedchef import contract, kitchen
from src.feedchef import decisionlog as logmod
from src.feedchef import network_reach as reachmod
from src.feedchef.recipe import Modifier

from feedchefaudit import evaluate as evalmod
from feedchefaudit import flooreval as floorevalmod
from feedchefaudit import fuzz, qualityreport, selfcases
from feedchefaudit.collect import collect
from feedchefaudit.qualitykit import metrics, plain
from feedchefaudit.records import expand, load

TMP = tempfile.mkdtemp(prefix='feedchef-quality-')
reachmod.set_root(os.path.join(TMP, 'reach'))


def fresh_logs(name):
    root = os.path.join(TMP, name)
    logmod.set_root(root)
    return root


# --- the freshness fallback --------------------------------------------------------

NOW = fuzz.NOW


def post(sid, minutes, fav=5):
    return {'id': sid, 'created_at': (NOW - timedelta(minutes=minutes)
                                      ).isoformat(),
            'content': '<p>hello there</p>', 'favourites_count': fav,
            'reblogs_count': 0, 'replies_count': 0,
            'account': {'id': 'a' + sid, 'url': 'https://ex.ample/@a'},
            'tags': [], 'media_attachments': []}


faded = plain(scope='home', mods=[Modifier(type='freshness',
                                           decay_minutes=60)])
old = [post('1', 120), post('2', 300, fav=9), post('3', 600, fav=2)]
ordered, scores, meta = kitchen.score_statuses(old, faded, now=NOW)
_factors = [meta['fresh'][p['id']] for p in old]
check('freshness fades as posts age, every score stays above 0, and '
      'the page follows those scores',
      _factors[0] > _factors[1] > _factors[2] > 0
      and all(scores[p['id']] > 0 for p in old)
      and [p['id'] for p in ordered] == sorted(
          (p['id'] for p in old), key=lambda sid: scores[sid],
          reverse=True))
ordered, scores, meta = kitchen.score_statuses(
    old + [post('4', 10)], faded, now=NOW)
check('one fresh post keeps the formula, above the older ones',
      abs(meta['fresh']['4'] - contract.expected_freshness(
          post('4', 10), 60, NOW)) < 1e-9
      and meta['fresh']['4'] > meta['fresh']['1'] > 0
      and scores['4'] > 0)
_aged = kitchen.score_statuses(
    [post('1', 500, fav=30)],
    plain(scope='home', mods=[Modifier(type='freshness',
                                       decay_minutes=360)]),
    now=NOW)[1]['1']
check('an old engaged post past its fade-out keeps a positive score '
      'under its raw engagement',
      0 < _aged < kitchen.base_score(post('1', 500, fav=30)))
ordered, scores, meta = kitchen.score_statuses(
    [post('1', 120, fav=0), post('2', 300, fav=0)], faded, now=NOW)
check('nobody has any engagement: every score is still above zero',
      all(score > 0 for score in scores.values()))
trending = plain(scope='home', mods=[
    Modifier(type='freshness', decay_minutes=60),
    Modifier(type='trending', growth_threshold=2.2)])
ordered, scores, meta = kitchen.score_statuses(old, trending, now=NOW)
check('with Boost Trending Topics the freshness factors are the formula',
      all(abs(meta['fresh'][sid] - contract.expected_freshness(
          next(p for p in old if p['id'] == sid), 60, NOW)) < 1e-9
          for sid in meta['fresh']))
check('the heat half of moshidon\'s auto_fallback stays heat.py\'s: a '
      'page keeps 4 posts, and a revision-14 record still steps down',
      not hasattr(kitchen, 'reduce_heat_threshold')
      and heat.hidden_count(90, 40) == 36
      and heat.hidden_count(90, 30) == 26 and heat.trimmed(90, 30)
      and heat.legacy_used(90, 40) == 90 and heat.legacy_used(90, 30) == 75
      and heat.MIN_LEFT == 4)
check('the page promises no freshness fallback of its own: the floor '
      'holds post by post (the page rule is the heat cut\'s)',
      'fresh_fallback' not in meta
      and 'fresh_fallback' not in contract.PAGE_IDS
      and not hasattr(contract, 'fresh_fallback_wanted')
      and not hasattr(contract, 'fresh_fallback_violations'))
one = post('1', 600)
_wanted = contract.expected_freshness(one, 60, NOW)
check('the guard expects the formula: that factor is right, 0.0 is not',
      contract.list_violations(faded, [one], contract.ListFacts(
          fresh={'1': _wanted}, now=NOW)) == {}
      and contract.list_violations(faded, [one], contract.ListFacts(
          fresh={'1': 0.0}, now=NOW)) == {'1': ['fresh_floor']})
check('a future or missing date is factor 1, and the fade-out is '
      'one half',
      contract.expected_freshness(post('1', -5), 360, NOW) == 1.0
      and contract.expected_freshness(
          {'id': '1', 'content': 'x'}, 360, NOW) == 1.0
      and abs(contract.expected_freshness(post('1', 360), 360, NOW)
              - 0.5) < 1e-9)

# Through the real engine: the record, the guard, the audit's checks.
fresh_logs('fallback')
rng = random.Random(81)
fade = selfcases.fade_recipe()
results = fuzz.cook(fuzz.World(rng, fade), fade, 1, pages=2, now=NOW)
page = results[0]
record = page.logger.record
check('a real page of one-minute fade-out: no floor flag, revision 19, '
      'and every shown score above zero',
      'fresh_fallback' not in record and len(page.items) > 5
      and page.guard['dropped'] == {}
      and all(page.score_map[i['id']] > 0 for i in page.items)
      and all(not (e['score'] or {}).get('fresh_floor')
              and (e['score'] or {}).get('fresh', 0) > 0
              for e in record['posts'] if e['score'])
      and record['engine_rev'] == auditmod.ENGINE_REV == 19)
# An undated post is unfaded and outranks a month-old dated one.
_undated_recipe = plain(mods=[Modifier(type='freshness', decay_minutes=60)])


def _fb_status(sid, created, fav):
    return {'id': sid, 'created_at': created, 'content': '<p>x</p>',
            'spoiler_text': '', 'favourites_count': fav,
            'reblogs_count': 0, 'replies_count': 0,
            'account': {'id': 'a', 'url': 'https://ex.ample/@a'},
            'tags': [], 'media_attachments': []}


_fb_posts = [_fb_status('dated', (NOW - timedelta(days=30)).isoformat(), 100),
             _fb_status('undated', 'not-a-date', 1)]
_fb_kept, _fb_scores, _fb_meta = kitchen.score_statuses(
    _fb_posts, _undated_recipe, now=NOW)
check('an undated post is unfaded and outranks a month-old one',
      abs(_fb_meta['fresh']['undated'] - 1.0) < 1e-9
      and _fb_scores['undated'] > _fb_scores['dated'] > 0)


class Collect:
    failures = 0

    def __init__(self):
        self.out = lambda line: print(line)

    def __call__(self, label, condition):
        if not condition:
            self.failures += 1
            failures.append(label)
        print('%s - %s' % ('ok' if condition else 'FAIL', label))


collector = Collect()
selfcases.fresh_cases(collector, fresh_logs('selfcheck-fresh'))
selfcases.variant_cases(collector, fresh_logs('selfcheck-variant'))

# --- a floored factor that is not recorded fails the floor check -----

from types import SimpleNamespace

empty_page = SimpleNamespace(
    recipe=selfcases.fade_recipe(), statuses={}, entries=lambda: [],
    record={'clock': {'now_utc': NOW.isoformat()}})
silent = evalmod.Tally()
floorevalmod.check_floor(silent, empty_page)
bare = SimpleNamespace(recipe=plain(), statuses={}, entries=lambda: [],
                       record={'clock': {'now_utc': NOW.isoformat()}})
bare_tally = evalmod.Tally()
floorevalmod.check_floor(bare_tally, bare)
check('a page that scored no post has nothing for the floor check to '
      'judge, with or without Favor Fresh Posts',
      silent.verdict('floor') == 'n/a'
      and bare_tally.verdict('floor') == 'n/a')
_old = post('1', 600, fav=10)
_raw = {'id': '1', 'score': {'fresh': 0.0}}
_rev11 = SimpleNamespace(
    recipe=plain(mods=[Modifier(type='freshness', decay_minutes=60)]),
    statuses={'1': _old}, entries=lambda: [_raw],
    record={'engine_rev': 11, 'clock': {'now_utc': NOW.isoformat()},
            'posts': [_raw]})
_rev12 = SimpleNamespace(
    recipe=_rev11.recipe, statuses={'1': _old}, entries=lambda: [_raw],
    record={'engine_rev': 12, 'clock': {'now_utc': NOW.isoformat()},
            'posts': [_raw]})
_t11, _t12 = evalmod.Tally(), evalmod.Tally()
floorevalmod.check_floor(_t11, _rev11)
floorevalmod.check_floor(_t12, _rev12)
check('revision 11 without the conditional floor keeps a raw 0, and '
      'revision 12 still requires the 0.2 floor',
      _t11.verdict('floor') == 'PASS' and _t12.verdict('floor') == 'FAIL')
_lifted = {'id': '1', 'score': {'fresh': 0.2, 'fresh_floor': True}}
_trended = SimpleNamespace(
    recipe=plain(mods=[Modifier(type='freshness', decay_minutes=60),
                       Modifier(type='trending')]),
    statuses={'1': _old}, entries=lambda: [_lifted],
    record={'engine_rev': 11, 'clock': {'now_utc': NOW.isoformat()},
            'posts': [_lifted], 'fresh_fallback': False})
_trend_tally = evalmod.Tally()
floorevalmod.check_floor(_trend_tally, _trended)
check('revision 11 with a trending modifier still expects the floor',
      _trend_tally.verdict('floor') == 'PASS')

# Each hyperbolic revision is judged on its own curve: a post six hours
# old under a six-hour fade-out recorded 0.3118 at revision 17 (γ=1.5),
# 1/3 at 18 (τ=decay/2) and 1/2 at 19 (τ=decay). Literals, not the
# kitchen's names.
_six = post('1', 360, fav=10)
_curves = {17: (1 + 360 / (180 / (2 ** (2 / 3) - 1))) ** -1.5,
           18: 1 / 3, 19: 0.5}


def _floor_verdict(revision, fresh):
    entry = {'id': '1', 'score': {'fresh': fresh}}
    page = SimpleNamespace(
        recipe=plain(mods=[Modifier(type='freshness', decay_minutes=360)]),
        statuses={'1': _six}, entries=lambda: [entry],
        record={'engine_rev': revision,
                'clock': {'now_utc': NOW.isoformat()}, 'posts': [entry]})
    tally = evalmod.Tally()
    floorevalmod.check_floor(tally, page)
    return tally.verdict('floor')


check('a stored record of revision 14 to 19 passes the floor check with '
      'the fade its own revision recorded',
      all(_floor_verdict(rev, _curves[rev]) == 'PASS' for rev in (17, 18, 19))
      and _floor_verdict(14, _curves[17]) == 'PASS')
check('and fails with another revision\'s fade',
      _floor_verdict(17, _curves[19]) == 'FAIL'
      and _floor_verdict(19, _curves[17]) == 'FAIL'
      and _floor_verdict(18, _curves[19]) == 'FAIL')

# --- the CLI: bench/feedchef_audit.py quality, and the section of collect -----------

cli_logs = fresh_logs('cli')
cli_recipe = fuzz.random_recipe(random.Random(2))
cli_recipe.meta.name = 'My Very Private Recipe'
cli_recipe.kitchen.modifiers = [
    Modifier(type='freshness', decay_minutes=720),
    Modifier(type='heat', percentile_threshold=50),
    Modifier(type='diversity', max_per_cluster=3,
             diversity_dimensions=['author'])]
cli_recipe.pantry.hashtags_include = ['coffee']
all_ids = set()
for case in range(12):
    world = fuzz.World(random.Random(900 + case), cli_recipe)
    for page in fuzz.cook(world, cli_recipe, 500 + case, pages=1,
                          now=NOW - timedelta(hours=12 - case)):
        all_ids.update(e['id'] for e in page.logger.record['posts'])
lines = []
json_path = os.path.join(TMP, 'quality.json')
code = qualityreport.run([cli_logs], json_path=json_path, out=lines.append)
text = '\n'.join(lines)
check('quality prints the caveat, each stage, the health and the advice, '
      'and exits 0 (%d lines)' % len(lines),
      code == 0 and quality.caveat_text() in text
      and all('  %-8s ' % name in text for name in quality.STAGES)
      and 'health:' in text and 'cook scores:' in text
      and 'latest cook: recipe score' in text)
with open(json_path, encoding='utf-8') as handle:
    exported = json.load(handle)
row = exported['recipes'][0]
check('--json: one recipe, the 12 cooks\' scores, the stages, the health, '
      'the advice, and the caveat in the data',
      exported['schema'] == 1 and len(exported['recipes']) == 1
      and len(row['cooks']) == 12 and row['caveat'] == 'validity_enforced'
      and set(row['stages']) == {'pantry', 'diet', 'kitchen'}
      and row['health']['state'] in ('working_well', 'needs_attention')
      and row['health']['cooks'] == 10
      and row['recipe_hash'] and row['first_day'] <= row['last_day'])
# Privacy: numbers, ids, verdicts, hashes and dates only.
strings = []


def walk(value, key=''):
    if isinstance(value, dict):
        for k, v in value.items():
            strings.append(('key', k))
            walk(v, k)
    elif isinstance(value, list):
        for v in value:
            walk(v, key)
    elif isinstance(value, str):
        strings.append(('value', value))


walk(exported)
allowed = re.compile(r'^([a-z0-9_:.]+|[0-9]{4}-[0-9]{2}-[0-9]{2}|'
                     r'[0-9a-f]{64})$')
raw = json.dumps(exported)
check('the export has no recipe name, hashtag, post id or text: every '
      'string is an id, a date or a hash',
      all(allowed.match(s) for _kind, s in strings)
      and 'Private' not in raw and 'coffee' not in raw
      and not any(sid in raw for sid in all_ids if len(sid) > 5)
      and not any(word in raw for word in ('wonderful', 'weather', 'fuzz')))
code = qualityreport.run([cli_logs], recipe_id='nothing', out=lines.append)
check('a recipe with no logs, or no logs at all: nothing to report on, '
      'exit 2',
      code == 2 and qualityreport.run([os.path.join(TMP, 'void')],
                                      out=lines.append) == 2)
since = qualityreport.run([cli_logs], since='2999-01-01', out=lines.append)
check('--since after every log: exit 2', since == 2)
lines = []
code = collect([cli_logs], json_path=os.path.join(TMP, 'collect.json'),
               out=lines.append)
with open(os.path.join(TMP, 'collect.json'), encoding='utf-8') as handle:
    collected = json.load(handle)
check('collect has a quality section per recipe, in the text and in the '
      'JSON, and still passes (exit %d)' % code,
      code == 0 and any(line.strip().startswith('quality:') for line in lines)
      and 'quality' in collected['recipes'][0]
      and collected['recipes'][0]['quality']['caveat'] == 'validity_enforced'
      and not any(sid in json.dumps(collected) for sid in all_ids
                  if len(sid) > 5)
      and 'Private' not in json.dumps(collected))
done = subprocess.run(
    [sys.executable, os.path.join(os.path.dirname(srcdir), 'bench',
                                  'feedchef_audit.py'), 'quality', cli_logs,
     '--json', os.path.join(TMP, 'cli.json')],
    capture_output=True, text=True, timeout=60,
    env={**os.environ, 'GSETTINGS_BACKEND': 'memory'})
check('python3 bench/feedchef_audit.py quality runs from the command line',
      done.returncode == 0 and 'recipe score' in done.stdout
      and os.path.isfile(os.path.join(TMP, 'cli.json')))
evaluated = evalmod.Tally()
for pages in evalmod.group_cooks([load(p) for p in expand([cli_logs])
                                  ]).values():
    evaluated.merge(evalmod.evaluate_cook(pages))
check('the logs of that CLI pass every rule of evaluate (the variant rule '
      'has nothing to judge)', evaluated.ok()
      and evaluated.verdict('variant') == 'n/a')

# --- an A/B experiment in the logs is one line, not two recipes --------------------

from src.feedchef import advice, optimizer

experiment_logs = fresh_logs('experiment')
exp_recipe = plain(scope='home', mods=[Modifier(
    type='freshness', decay_minutes=300)])
exp_recipe.id = 'exp'
exp_state = optimizer.accept(optimizer.propose(exp_recipe, advice.recommend(
    exp_recipe, metrics(total=20, avg=1, median=1)), seed=424242,
    trials=6))
for index in range(6):
    exp_state, plan = optimizer.next_cook(exp_state, exp_recipe)
    fuzz.cook(fuzz.World(random.Random(index), plan.recipe), plan.recipe,
              800 + index, pages=1, now=NOW, variant=plan.tag)
    exp_state = optimizer.record_result(
        exp_state, plan.tag, optimizer.Sample(
            optimizer.THIN, plan.arm, 'c%d' % index, NOW.timestamp()),
        now=NOW.timestamp())
lines = []
exp_json = os.path.join(TMP, 'experiment.json')
code = qualityreport.run([experiment_logs], json_path=exp_json,
                         out=lines.append)
text = '\n'.join(lines)
with open(exp_json, encoding='utf-8') as handle:
    raw = handle.read()
exported = json.loads(raw)
row = exported['experiments'][0]
check('the cooks of an experiment are one line with the cooks of each arm '
      'and their mean score (B is not reported as a recipe of its own); '
      'the seed is nowhere',
      code == 0 and len(exported['experiments']) == 1
      and row['cooks_a'] + row['cooks_b'] == 6 and row['cooks_a'] >= 2
      and row['cooks_b'] >= 2 and 'experiment (A/B): A ' in text
      and text.count('recipe (hash') == 1
      and len(exported['recipes']) == 1
      and len(exported['recipes'][0]['cooks']) == row['cooks_a']
      and '424242' not in raw and '424242' not in text
      and set(row) == {'cooks_a', 'cooks_b', 'mean_a', 'mean_b'})
lines = []
collect([experiment_logs], out=lines.append)
check('collect says it too, and still passes',
      any(l_.startswith('experiment (A/B)') for l_ in lines))

sys.exit(1 if failures else 0)
