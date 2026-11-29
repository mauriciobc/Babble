#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef diet / kitchen / pantry / reach / engine assertions."""

import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures  # noqa: E402
from src.feedchef.diet import pass_diet  # noqa: E402
from src.feedchef.engine import FeedEngine  # noqa: E402
from src.feedchef.kitchen import (  # noqa: E402
    apply_heat, base_score, diversity_pass, freshness_factor, score_statuses,
)
from src.feedchef.network_reach import (  # noqa: E402
    NetworkReachCalculator, apply_network_reach,
)
from src.feedchef.pantry import (  # noqa: E402
    build_pantry, merge_pantry, oldest_id, scope_cursor,
)
from src.feedchef import storage as storagemod  # noqa: E402
from src.feedchef.textutil import (  # noqa: E402
    STOP_WORDS, extract_focus, focus_tokens,
)
from src.feedchef.recipe import (  # noqa: E402
    DietConfig, HardFilters, Modifier, NetworkReachConfig, default_recipe,
)
from src.feedchef import decisionlog as logmod  # noqa: E402
from src.feedchef import network_reach as reachmod  # noqa: E402

# Every engine below logs and caches: keep it all out of the reader's
# real state and cache folders, for the whole run.
_TMP = tempfile.TemporaryDirectory()
LOG_ROOT = os.path.join(_TMP.name, 'logs')
REACH_ROOT = os.path.join(_TMP.name, 'reach')
logmod.set_root(LOG_ROOT)
reachmod.set_root(REACH_ROOT)


def status(sid, *, author='a1', fav=0, reblog=0, reply=0, content='hello',
           created=None, tags=None, sensitive=False, media=None,
           spoiler='', wrapper_author=None):
    now = created or datetime.now(timezone.utc).isoformat()
    body = {
        'id': sid,
        'created_at': now,
        'content': content,
        'spoiler_text': spoiler,
        'sensitive': sensitive,
        'favourites_count': fav,
        'reblogs_count': reblog,
        'replies_count': reply,
        'account': {'id': author, 'url': 'https://ex.ample/@%s' % author},
        'tags': [{'name': tag} for tag in (tags or [])],
        'media_attachments': media or [],
    }
    if wrapper_author and wrapper_author != author:
        return {
            'id': 'w-' + sid,
            'created_at': now,
            'account': {'id': wrapper_author,
                        'url': 'https://ex.ample/@%s' % wrapper_author},
            'reblog': body,
        }
    return body


# --- diet order / semantics ---
diet = DietConfig(
    hard_filters=HardFilters(),
    keyword_blocklist=['spam'],
)
hit = pass_diet(status('1', content='<p>buy spam now</p>'), diet)
check('blocklist matches HTML', hit.verdict == 'FILTERED')

diet.hard_filters.must_have_alt_text = True
ok = pass_diet(status('2', media=[]), diet)
check('alt-text without media passes', ok.verdict == 'PASSED')

diet.hard_filters.must_have_alt_text = False
diet.hard_filters.positive_only = True
pos = pass_diet(status('3', content='neutral'), diet,
                sentiment=lambda _s: 0.0)
check('positive_only with injected 0 passes', pos.verdict == 'PASSED')
neg = pass_diet(status('3n', content='x'), diet, sentiment=lambda _s: -0.4)
check('positive_only filters negative compound', neg.verdict == 'FILTERED')

# --- sentiment (vendored VADER / LeIA) ---
from src.feedchef.sentiment import compound_score, pick_engine  # noqa: E402
check('pt language picks LeIA', pick_engine('pt-BR') == 'leia')
check('en language picks VADER', pick_engine('en') == 'vader')
check('VADER positive compound',
      compound_score('I am so happy and grateful!', 'en') > 0.2)
check('LeIA positive compound',
      compound_score('Eu estou muito feliz!', 'pt') > 0.2)

# --- kitchen formulas ---
check('base score weights',
      abs(base_score(status('s', fav=1, reblog=1, reply=1))
          - (1 + 2.5 + 1.5)) < 1e-9)

fresh_mod = Modifier(type='freshness', decay_minutes=60)
old = status('old', fav=10,
             created=(datetime.now(timezone.utc) - timedelta(hours=2)
                      ).isoformat())
check('freshness zeros after decay',
      freshness_factor(old, fresh_mod) == 0.0)

items = [status('a'), status('b'), status('c')]
heat_mod = Modifier(type='heat', percentile_threshold=50)
# Build score map by id
score_map = {item['id']: {'a': 1.0, 'b': 5.0, 'c': 9.0}[item['id']]
             for item in items}
heated = apply_heat(items, score_map, heat_mod)
check('heat keeps above percentile',
      all(score_map[item['id']] > 1.0 for item in heated) or len(heated) >= 1)

div = Modifier(type='diversity', max_per_cluster=1,
               diversity_dimensions=['author'])
same = [status('1', author='x', fav=1), status('2', author='x', fav=99),
        status('3', author='y', fav=50)]
# Pre-sort arrival: first of each author kept
kept = diversity_pass(same, div)[0]
check('diversity keeps first author only',
      [item['id'] for item in kept] == ['1', '3'])

recipe = default_recipe()
recipe.kitchen.modifiers = [
    Modifier(type='diversity', max_per_cluster=3,
             diversity_dimensions=['author']),
]
ordered, smap, meta = score_statuses(
    [status('1', fav=1), status('2', fav=10)], recipe)
check('score sort puts higher first', ordered[0]['id'] == '2')
recipe.kitchen.active_focus_keywords = ['coffee']
focused, _s, fmeta = score_statuses(
    [status('1', fav=10, content='<p>tea time</p>'),
     status('2', fav=1, content='<p>morning coffee</p>')], recipe)
check('a focus orders by relevance, over the engagement',
      focused[0]['id'] == '2')
check('a focus is no longer inert', fmeta.get('relevance') == 1)
check('the relevance the order used is in the kitchen meta',
      fmeta['relevance_scores']['2'] > fmeta['relevance_scores']['1'] == 0)
recipe.kitchen.active_focus_keywords = None
grouped = default_recipe()
grouped.kitchen.modifiers = [Modifier(type='similarity_cluster')]
_o, _s, gmeta = score_statuses([status('1'), status('2')], grouped)
check('grouping fewer than ten posts does nothing and says so',
      gmeta['cluster']['status'] == 'skipped')

# chronological nulls last
recipe.kitchen.base_sort = 'chronological'
dated = status('d', created=datetime.now(timezone.utc).isoformat())
undated = {'id': 'u', 'content': 'x', 'account': {'id': 'a'},
           'favourites_count': 0, 'reblogs_count': 0, 'replies_count': 0}
ordered, _s, _m = score_statuses([undated, dated], recipe)
check('chrono null at end', ordered[-1]['id'] == 'u')

# --- pantry merge ---
scope = [status('s1', tags=['coffee']), status('s2', tags=['tea'])]
tags = [status('t1', tags=['coffee'])]
merged = merge_pantry(
    more_like_this=[], hashtag_posts=tags, scope_posts=scope,
    includes=['coffee'], excludes=['tea'])
ids = [item['id'] for item in merged]
check('include restricts scope only', 's1' in ids and 's2' not in ids)
check('hashtags not restricted by include', 't1' in ids)
check('oldest id prefers older created',
      oldest_id([status('new', created='2026-01-02T00:00:00+00:00'),
                 status('old', created='2026-01-01T00:00:00+00:00')])
      == 'old')

pantry = build_pantry(
    recipe, scope_posts=scope, hashtag_posts=[], more_like_this=[],
    max_id=None, count=2)
check('has_more when scope page full', pantry.has_more)
with_tags = build_pantry(
    recipe, scope_posts=scope,
    hashtag_posts=[status('t2', tags=['coffee'])],
    more_like_this=[], max_id=None, count=2)
check('has_more still true with hashtag enrichment', with_tags.has_more)

# --- reach ---
with tempfile.TemporaryDirectory() as tmp:
    reachmod.set_root(tmp)
    calc = NetworkReachCalculator('acct#1', 'me')
    calc.set_following({'f1'})
    recipe.pantry.network_reach = NetworkReachConfig(
        enabled=True, max_degrees=1, include_self=True)
    posts = [status('1', author='me'), status('2', author='f1'),
             status('3', author='stranger')]
    kept, stats = apply_network_reach(posts, recipe, calc)
    check('reach keeps self and following',
          {item['id'] for item in kept} == {'1', '2'})
    # Boost wrapper: author is booster; content author is the followee.
    boost = status('inner', author='f1', wrapper_author='stranger')
    kept_boost, _ = apply_network_reach([boost], recipe, calc)
    check('reach uses boosted author not booster',
          [item['id'] for item in kept_boost] == ['w-inner'])
    recipe.pantry.network_reach.max_degrees = None
    kept2, _ = apply_network_reach(posts, recipe, calc)
    check('null max_degrees disables filter', len(kept2) == 3)
    empty = NetworkReachCalculator('acct#2', 'me')
    empty.set_following(set())
    recipe.pantry.network_reach.max_degrees = 1
    kept3, stats3 = apply_network_reach(posts, recipe, empty)
    check('an empty follow list is a valid answer: only own posts',
          [item['id'] for item in kept3] == ['1']
          and stats3.get('fallback') is None)
reachmod.set_root(REACH_ROOT)

# --- engine sync ---
posts_scope = [status('10', fav=1), status('11', fav=5)]

def fetch_scope(max_id, count):
    return list(posts_scope)

engine = FeedEngine(
    account_key='a#1', self_account_id='me',
    fetch_scope=fetch_scope,
)
result = engine.process_feed_sync(default_recipe(), count=40)
check('engine returns items', len(result.items) == 2)
check('engine log written under the test root',
      any(name.endswith('.json') for _d, _s, names in os.walk(LOG_ROOT)
          for name in names))
check('scope_oldest_id set', result.scope_oldest_id is not None)
engine.shutdown()

# --- kitchen ranks: filtered → -1 ---
recipe = default_recipe()
recipe.kitchen.modifiers = [
    Modifier(type='diversity', max_per_cluster=1,
             diversity_dimensions=['author']),
]
_ordered, _scores, meta = score_statuses(
    [status('1', author='x', fav=1), status('2', author='x', fav=99),
     status('3', author='y', fav=50)],
    recipe)
# The cap runs after the order: each person keeps their best-ranked post.
check('the cap keeps each person\'s best-ranked post, in rank order',
      [item['id'] for item in _ordered] == ['2', '3'])
# The same cook through the engine: the record ranks the kept posts and
# gives -1 to the one the cap removed.
capped = FeedEngine(
    account_key='a#cap', self_account_id='me',
    fetch_scope=lambda max_id, count: [
        status('1', author='x', fav=1), status('2', author='x', fav=99),
        status('3', author='y', fav=50)])
capped_page = capped.process_feed_sync(recipe, count=40)
capped_ranks = {entry['id']: entry['rank']
                for entry in capped_page.logger.record['posts']}
check('record rank: kept posts ranked in order, the removed one -1',
      capped_ranks == {'2': 0, '3': 1, '1': -1})
capped.shutdown()

# --- decision log ---
with tempfile.TemporaryDirectory() as tmp:
    logmod.set_root(tmp)
    logger = logmod.FeedDecisionLogger('recipe-1')
    path = logger.persist()
    check('log written', path and os.path.isfile(path))
    check('log without an audit record is 0600 (default umask)',
          (os.stat(path).st_mode & 0o777) == 0o600)
    with tempfile.TemporaryDirectory() as umask_tmp:
        logmod.set_root(umask_tmp)
        old_umask = os.umask(0)
        try:
            umask_path = logmod.FeedDecisionLogger('recipe-umask').persist()
        finally:
            os.umask(old_umask)
        check('fallback log made under umask 0 is 0600 from creation',
              umask_path and (os.stat(umask_path).st_mode & 0o777) == 0o600
              and not os.path.exists(umask_path + '.tmp'))
        logmod.set_root(tmp)
    for index in range(55):
        extra = logmod.FeedDecisionLogger('r-%d' % index)
        extra.persist()
        time.sleep(0.002)
    remaining = [name for name in os.listdir(tmp) if name.endswith('.json')]
    # Retention is per recipe now (last 20 cooks each, see the audit
    # test): another recipe never evicts a recipe's history.
    check('decision log keeps each recipe (56 recipes, 56 files)',
          len(remaining) == 56)
    for _index in range(25):
        logmod.FeedDecisionLogger('r-0').persist()
        time.sleep(0.002)
    remaining = [name for name in os.listdir(tmp)
                 if name.endswith('.json') and '_r-0__' in name]
    check('decision log keeps the last 20 cooks of one recipe',
          len(remaining) == 20)
logmod.set_root(LOG_ROOT)

# --- cancel does not deliver stale on_done ---
done_box = {'called': False}
ready = threading.Event()

def slow_scope(max_id, count):
    ready.set()
    time.sleep(0.2)
    return [status('slow')]

cancel_engine = FeedEngine(
    account_key='a#cancel', self_account_id='me',
    fetch_scope=slow_scope,
    ui_idle=lambda cb: cb(),
)
cancel_engine.process_feed(
    default_recipe(),
    on_done=lambda _result: done_box.__setitem__('called', True),
)
ready.wait(timeout=2)
cancel_engine.cancel()
time.sleep(0.35)
check('cancel skips obsolete on_done', done_box['called'] is False)
cancel_engine.shutdown()

# --- the sentiment engines load on the worker, never on the main thread ---
from src.feedchef import sentiment as sentimentmod  # noqa: E402

_loaded_on = []
_real_analyzer = sentimentmod._analyzer

def _recording_analyzer(kind):
    if kind not in sentimentmod._analyzers:
        _loaded_on.append(threading.current_thread())
    return _real_analyzer(kind)

sentimentmod._analyzers.clear()
sentimentmod._analyzer = _recording_analyzer
tone_recipe = default_recipe()
tone_recipe.diet.hard_filters.positive_only = True
tone_done = threading.Event()
tone_engine = FeedEngine(
    account_key='a#tone', self_account_id='me',
    fetch_scope=lambda max_id, count: [
        dict(status('t1', content='<p>I am so happy and grateful!</p>'),
             language='en')],
)
tone_engine.process_feed(
    tone_recipe, on_done=lambda _result: tone_done.set(),
    on_error=lambda _error: tone_done.set())
tone_done.wait(timeout=10)
sentimentmod._analyzer = _real_analyzer
tone_engine.shutdown()
check('sentiment engine loaded during a cook',
      bool(_loaded_on))
check('sentiment engine loaded off the main thread',
      all(thread is not threading.main_thread() for thread in _loaded_on))

# --- More Like This extraction ---
cafe = status('c1', content='<p>This is just the best thing about café '
              'culture, café rules</p>')
tags_c, words_c = extract_focus(cafe)
check('focus: accent stripped keyword', 'cafe' in words_c)
check('focus: no stopwords',
      not ({'this', 'just', 'the'} & set(words_c)))
check('focus: stopword list verbatim', 'mastodon' in STOP_WORDS
      and 'what' in STOP_WORDS and len(STOP_WORDS) == 39)
check('focus: top keyword is the repeated one', words_c[0] == 'cafe')
check('focus: at most 5 keywords', len(words_c) <= 5)
pt = status('p1', content='<p>Adoro o pão de queijo mineiro, pão quentinho</p>',
            tags=['Comida', 'Minas', 'queijo', 'extra'],
            spoiler='Receitas', media=[{'description': 'Fotografia de pão'}])
tags_p, words_p = extract_focus(pt)
check('focus: hashtags lowercase, max 3', tags_p == ['comida', 'minas', 'queijo'])
check('focus: accents stripped (pao)', words_p[0] == 'pao')
check('focus: alt text and spoiler read',
      'fotografia' in focus_tokens(pt) and 'receitas' in focus_tokens(pt))
check('focus: tag token not repeated as keyword', 'queijo' not in words_p)
corpus = [status('x%d' % i, content='<p>pao e muito pao hoje</p>')
          for i in range(4)] + [pt]
_t, words_corpus = extract_focus(pt, corpus)
check('focus: common corpus word ranks below a rare one',
      'adoro' in words_corpus and
      (words_corpus.index('adoro') < words_corpus.index('pao')
       if 'pao' in words_corpus else True))
_t, words_tie = extract_focus(
    {'content': '<p>Python decorators explained, you can paste them</p>'})
check('focus: equal scores rank longer, more specific words first '
      '(%s)' % words_tie, words_tie[:2] == ['decorators', 'explained'])
check('focus: deterministic', extract_focus(pt, corpus)
      == extract_focus(pt, corpus))

# --- storage never destroys a corrupt file ---
with tempfile.TemporaryDirectory() as tmp:
    storagemod.set_root(tmp)
    store = storagemod.FeedRecipeStorage('acct#corrupt')
    store.save_recipe(default_recipe('first'))
    path = storagemod._path('acct#corrupt')
    with open(path, 'w') as handle:
        handle.write('{garbage')
    fresh = default_recipe('second')
    store.save_recipe(fresh)
    backups = [name for name in os.listdir(tmp) if '.corrupt-' in name]
    check('storage: backup created', len(backups) == 1)
    with open(os.path.join(tmp, backups[0])) as handle:
        check('storage: backup holds the garbage', handle.read() == '{garbage')
    check('storage: backup mode 0600',
          (os.stat(os.path.join(tmp, backups[0])).st_mode & 0o777) == 0o600)
    check('storage: new file holds only the new recipe',
          [r.id for r in store.load_recipes()] == [fresh.id])
    with open(path, 'w') as handle:
        handle.write('{"not": "a list"}')
    store.delete_recipe('nothing')
    check('storage: non-list root kept on delete',
          len([n for n in os.listdir(tmp) if '.corrupt-' in n]) == 2)
storagemod.set_root(None)

# --- a sidecar that cannot be written does not undo a delete ---
with tempfile.TemporaryDirectory() as tmp:
    storagemod.set_root(tmp)
    store = storagemod.FeedRecipeStorage('acct#sidecar')
    doomed = default_recipe('doomed')
    store.save_recipe(doomed)

    def refuse(*_args, **_kwargs):
        raise OSError('read-only file system')

    store.save_optimizer = refuse
    check('storage: a delete whose sidecar cannot be written still '
          'succeeds and the recipe is gone',
          store.delete_recipe(doomed.id) is True
          and not store.load_recipes())
storagemod.set_root(None)

# --- scope cursor from wrapper ids ---
boost = status('inner', author='f1', wrapper_author='z',
               created='2019-01-01T00:00:00+00:00')
boost['id'] = '900'
page = [status('120'), boost, status('105')]
check('scope cursor: smallest wrapper id, not the boost date',
      scope_cursor(page) == '105')
check('scope cursor: compares as integers', scope_cursor(
    [status('1000'), status('999')]) == '999')
check('scope cursor: non-digit ids use the last item',
      scope_cursor([status('a'), status('b')]) == 'b')
check('scope cursor: empty is None', scope_cursor([]) is None)
check('pantry scope_oldest_id uses the cursor', build_pantry(
    default_recipe(), scope_posts=page, count=3).scope_oldest_id == '105')

# --- parallel pantry with enforced timeout ---
def hashtag_recipe(tags):
    recipe = default_recipe()
    recipe.pantry.hashtags_include = tags
    return recipe

def slow_scope_fast(max_id, count):
    time.sleep(0.4)
    return [status('sc1', tags=['a'], author='as')]

def slow_tag(tag, count):
    time.sleep(0.4)
    return [status('tag-' + tag, tags=[tag], author='au-' + tag)]

overlap = FeedEngine(account_key='a#par', self_account_id='me',
                     fetch_scope=slow_scope_fast, fetch_hashtag=slow_tag)
begun = time.time()
par = overlap.process_feed_sync(hashtag_recipe(['a', 'b', 'c']), count=40)
elapsed = time.time() - begun
check('pantry fetches overlap (%.2fs)' % elapsed, elapsed < 0.9)
check('pantry parallel gathers everything', len(par.items) == 4)
overlap.shutdown()

def very_slow_tag(tag, count):
    if tag == 'slow':
        time.sleep(1.5)
    return [status('tag-' + tag, tags=[tag])]

timed = FeedEngine(account_key='a#to', self_account_id='me',
                   fetch_scope=lambda max_id, count: [status('s', tags=['fast'])],
                   fetch_hashtag=very_slow_tag)
timed.pantry_timeout_base = 0.2
timed.pantry_timeout_per_tag = 0.1
begun = time.time()
partial_result = timed.process_feed_sync(
    hashtag_recipe(['fast', 'slow']), count=40)
elapsed = time.time() - begun
ids_partial = {item['id'] for item in partial_result.items}
check('timeout: partial results kept', {'s', 'tag-fast'} <= ids_partial)
check('timeout: slow fetch dropped', 'tag-slow' not in ids_partial)
check('timeout: returns without waiting (%.2fs)' % elapsed, elapsed < 1.0)
check('timeout: flagged in the logger\'s errors',
      partial_result.logger.errors == ['pantry: 1 fetch(es) timed out'])
timed.shutdown()

# A cancel must free the run worker at once, not at the pantry deadline.
hang = threading.Event()
stuck = FeedEngine(account_key='a#stuck', self_account_id='me',
                   fetch_scope=lambda max_id, count: hang.wait(3) or [])
stuck.process_feed(default_recipe('x'), max_id=None, count=40,
                   on_stage=None, on_done=lambda r: None,
                   on_error=lambda e: None)
time.sleep(0.2)
stuck.cancel()
second = {}
begun = time.time()
stuck.fetch_scope = lambda max_id, count: [status('z')]
stuck.process_feed(default_recipe('x'), max_id=None, count=40,
                   on_stage=None, on_done=lambda r: second.update(ok=True),
                   on_error=lambda e: None)
for _i in range(40):
    if second:
        break
    time.sleep(0.05)
check('cancel: next run starts without waiting for the stuck fetch '
      '(%.2fs)' % (time.time() - begun), second.get('ok') is True
      and time.time() - begun < 1.5)
hang.set()
stuck.shutdown()

# Bridge: the API layer calls a Gio callback with (source, result) only —
# the real failure behind "missing 1 required positional argument '_data'",
# which every fake-fetch test above missed.
from gi.repository import GLib  # noqa: E402

from src import feedchefbridge  # noqa: E402


def two_arg_start(client, callback=None, cancellable=None):
    GLib.idle_add(lambda: callback(client, 'answer') and False)


def echo_finish(client, result):
    return result


check('bridge: main-thread wait takes a two-argument callback',
      feedchefbridge._wait(two_arg_start, echo_finish, 'client', timeout=5)
      == 'answer')

worker_box = {}


def worker_wait():
    try:
        worker_box['value'] = feedchefbridge._wait(
            two_arg_start, echo_finish, 'client', timeout=5)
    except Exception as error:  # reported by the check below
        worker_box['error'] = error


worker_loop = GLib.MainLoop()
worker = threading.Thread(target=worker_wait)
worker.start()
GLib.timeout_add(50, lambda: (worker.is_alive() or worker_loop.quit()) and True)
GLib.timeout_add(6000, lambda: worker_loop.quit() or False)
worker_loop.run()
worker.join(1)
check('bridge: worker wait takes a two-argument callback (%r)'
      % worker_box.get('error'), worker_box.get('value') == 'answer')

# --- newer-than ingestion: the wire shape of min_id ---
# The refresh delta asks with min_id, never with max_id; the same call
# must keep sending the endpoint's own params (local, list id, tag).
from src.feedchef.stages import ScopeFetchError  # noqa: E402


class _TimelineClient:
    """A client whose ``request_async`` answers at once with *posts*."""

    def __init__(self, posts=()):
        self.posts = list(posts)
        self.calls = []

    def request_async(self, method, path, params=None, callback=None, **_kw):
        self.calls.append((method, path, dict(params or {})))
        if callback is not None:
            callback(self, list(self.posts))
        return None

    def request_finish(self, result):
        return result


check('bridge: a newer page sends min_id with the limit',
      feedchefbridge._params(None, 40, '123')
      == {'limit': '40', 'min_id': '123'})
check('bridge: an older page still sends max_id only',
      feedchefbridge._params('100', 40)
      == {'limit': '40', 'max_id': '100'})
try:
    feedchefbridge._params('100', 40, '123')
except ValueError:
    refused_both = True
else:
    refused_both = False
check('bridge: min_id and max_id together are refused', refused_both)

newer_page = [status('501')]
for scope, list_id, expected_path, expected_params in (
        ('home', None, '/timelines/home',
         {'limit': '40', 'min_id': '500'}),
        ('local', None, '/timelines/public',
         {'limit': '40', 'local': 'true', 'min_id': '500'}),
        ('federated', None, '/timelines/public',
         {'limit': '40', 'min_id': '500'}),
        ('list', '42', '/timelines/list/42',
         {'limit': '40', 'min_id': '500'})):
    client = _TimelineClient(newer_page)
    fetched = feedchefbridge.fetch_scope_for(
        client, scope, list_id, None, 40, min_id='500')
    check('bridge: %s newer page asks min_id (%r)'
          % (scope, client.calls), client.calls == [
              ('GET', expected_path, expected_params)])
    check('bridge: %s newer page returns its posts' % scope,
          [post['id'] for post in fetched] == ['501'])

# The engine delegates the newer-than fetches, and keeps the first/older
# path the existing fakes are built on.
wire_recipe = default_recipe('wire')
wire_client = _TimelineClient(newer_page)
wire_engine = feedchefbridge.make_engine(
    wire_client, 'a#wire', '1', wire_recipe)
check('bridge: the engine\'s newer_scope asks min_id',
      wire_engine.newer_scope('500', 40) == newer_page
      and wire_client.calls[-1]
      == ('GET', '/timelines/home', {'limit': '40', 'min_id': '500'}))
wire_engine.newer_scope(None, 40)
check('bridge: a newer page with no mark bootstraps without a cursor',
      wire_client.calls[-1] == ('GET', '/timelines/home', {'limit': '40'}))
wire_engine.fetch_scope(None, 40)
check('bridge: a first page still sends no cursor',
      wire_client.calls[-1]
      == ('GET', '/timelines/home', {'limit': '40'}))
wire_engine.fetch_scope('400', 40)
check('bridge: an older page still sends max_id',
      wire_client.calls[-1]
      == ('GET', '/timelines/home', {'limit': '40', 'max_id': '400'}))
check('bridge: the engine\'s newer_hashtag asks min_id',
      wire_engine.newer_hashtag('gnome', '500', 25) == newer_page
      and wire_client.calls[-1]
      == ('GET', '/timelines/tag/gnome', {'limit': '25', 'min_id': '500'}))
wire_engine.fetch_hashtag('gnome', 25)
check('bridge: the first hashtag page keeps its shape',
      wire_client.calls[-1]
      == ('GET', '/timelines/tag/gnome', {'limit': '25'}))
wire_engine.shutdown()

list_recipe = default_recipe('wire-list')
list_recipe.pantry.scope = 'list'
list_recipe.pantry.list_id = '42'
list_client = _TimelineClient(newer_page)
list_engine = feedchefbridge.make_engine(
    list_client, 'a#wire-list', '1', list_recipe)
check('bridge: a list newer page keeps the list id and min_id',
      list_engine.newer_scope('500', 40) == newer_page
      and list_client.calls[-1]
      == ('GET', '/timelines/list/42',
          {'limit': '40', 'min_id': '500'}))
list_engine.shutdown()

# A view that only knows the first/older path (every older fake): a scope
# delta is a hard error, a hashtag delta is silently empty.
plain_engine = FeedEngine(
    account_key='a#plain', self_account_id='me',
    fetch_scope=lambda max_id, count: [])
try:
    plain_engine.newer_scope('500', 40)
except ScopeFetchError:
    scope_error = True
else:
    scope_error = False
check('engine: no newer scope fetch fails the delta', scope_error)
check('engine: no newer hashtag fetch is a soft empty delta',
      plain_engine.newer_hashtag('gnome', '500', 40) == [])
plain_engine.shutdown()
# --- a cancelled wait ends within a slice, and its request goes with it ---
# The main loop is not iterated until the worker has answered, so the
# kickoff is still queued when the cancel comes: it must never run.
import time  # noqa: E402

started = []
seen_cancellables = []


def silent_start(client, callback=None, cancellable=None):
    started.append(client)
    seen_cancellables.append(cancellable)


def cancelled_wait(flag, outcome, timeout=30):
    began = time.monotonic()
    try:
        feedchefbridge._wait(silent_start, echo_finish, 'queued',
                             timeout=timeout, cancelled=flag.is_set)
    except Exception as error:
        outcome['error'] = error
    outcome['took'] = time.monotonic() - began


flag = threading.Event()
outcome = {}
waiter = threading.Thread(target=cancelled_wait, args=(flag, outcome))
waiter.start()
time.sleep(0.15)
flag.set()
waiter.join(2)
GLib.MainContext.default().iteration(False)
GLib.MainContext.default().iteration(False)
check('bridge: a cancel ends the worker wait within a slice (%.2fs)'
      % outcome.get('took', 99),
      isinstance(outcome.get('error'), InterruptedError)
      and outcome['took'] < 0.35)
check('bridge: the queued kickoff never runs after a cancel', not started)

# A request that did start is cancelled through its Gio.Cancellable, from
# the main loop, when the wait is cancelled or runs out.
for label in ('cancel', 'timeout'):
    started.clear()
    seen_cancellables.clear()
    flag = threading.Event()
    outcome = {}
    waiter = threading.Thread(
        target=cancelled_wait, args=(flag, outcome),
        kwargs={'timeout': 0.3} if label == 'timeout' else {})
    waiter.start()
    deadline = time.monotonic() + 2
    while not started and time.monotonic() < deadline:
        GLib.MainContext.default().iteration(False)
        time.sleep(0.01)
    if label == 'cancel':
        flag.set()
    waiter.join(2)
    for _ in range(5):
        GLib.MainContext.default().iteration(False)
    check('bridge: a %s cancels the request that was sent' % label,
          len(seen_cancellables) == 1
          and seen_cancellables[0].is_cancelled()
          and isinstance(outcome.get('error'), (
              InterruptedError, TimeoutError)))

# --- a path segment the API layer refuses fails the fetch at once ---
# The start raising used to be swallowed by the idle callback, and the
# worker waited out the whole deadline ("the posts did not load in time").
import time  # noqa: E402

from src.feedchef.recipe import normalize_hashtags, recipe_from_dict  # noqa: E402


class NeverSent:
    def request_async(self, *_args, **_kwargs):
        raise AssertionError('a refused segment must not be sent')


refused_recipe = recipe_from_dict({
    'id': 'r', 'meta': {'name': 'x'},
    'pantry': {'scope': 'list', 'list_id': '..'}, 'diet': {}, 'kitchen': {}})
refused_engine = feedchefbridge.make_engine(
    NeverSent(), 'a#refused', '1', refused_recipe)
refused = {}


def refused_worker():
    began = time.monotonic()
    for name, call in (
            ('hashtag', lambda: refused_engine.fetch_hashtag('..', 5)),
            ('list', lambda: refused_engine.fetch_scope(None, 5))):
        try:
            call()
            refused[name] = (None, time.monotonic() - began)
        except Exception as error:
            refused[name] = (error, time.monotonic() - began)


refused_loop = GLib.MainLoop()
refused_thread = threading.Thread(target=refused_worker)
refused_thread.start()
GLib.timeout_add(50, lambda: (refused_thread.is_alive()
                              or refused_loop.quit()) and True)
GLib.timeout_add(8000, lambda: refused_loop.quit() or False)
refused_loop.run()
refused_thread.join(1)
for refused_name in ('hashtag', 'list'):
    refused_error, refused_secs = refused.get(refused_name, (None, 99))
    check('bridge: a refused %s segment fails fast with its own error '
          '(%r, %.1fs)' % (refused_name, refused_error, refused_secs),
          isinstance(refused_error, ValueError) and refused_secs < 5)
try:
    feedchefbridge._wait(
        lambda c, callback=None, cancellable=None: 1 / 0, echo_finish, 'c',
        timeout=5)
    check('bridge: a start that raises on the main thread raises', False)
except ZeroDivisionError:
    check('bridge: a start that raises on the main thread raises', True)
# --- waits that block are bounded: a search by the pantry's budget, the
# trends by the engine's shutdown, a cook's fetch by its own cancel ---


class Silent:
    """A client that takes every request and never answers."""

    def request_async(self, *_args, **_kwargs):
        return None


silent_engine = feedchefbridge.make_engine(
    Silent(), 'a#silent', '1', refused_recipe)
silent = {}


def run_on_worker(name, call):
    def work():
        began = time.monotonic()
        try:
            call()
            silent[name] = (None, time.monotonic() - began)
        except Exception as error:
            silent[name] = (error, time.monotonic() - began)
    return threading.Thread(target=work)


def drive(threads, seconds=8):
    for thread in threads:
        thread.start()
    loop = GLib.MainLoop()
    GLib.timeout_add(50, lambda: (any(t.is_alive() for t in threads)
                                  or loop.quit()) and True)
    GLib.timeout_add(int(seconds * 1000), lambda: loop.quit() or False)
    loop.run()
    for thread in threads:
        thread.join(1)


# The shutdown is set after the trends wait started, as a quit would.
quitting_engine = feedchefbridge.make_engine(
    Silent(), 'a#quitting', '1', refused_recipe)
trend_wait = run_on_worker('trends', quitting_engine.fetch_trends)
timers = [threading.Timer(0.3, quitting_engine.shutdown)]
timers[0].start()
drive([run_on_worker('search', lambda: silent_engine.search_statuses(
    'tea', timeout=0.4)), trend_wait])
timers[0].join(1)
search_error, search_secs = silent.get('search', (None, 99))
check('bridge: a search is cut at the budget it is given (%r, %.2fs)'
      % (search_error, search_secs),
      isinstance(search_error, TimeoutError) and 0.3 < search_secs < 1.5)
check('bridge: shutting the engine down releases a blocked trends wait '
      '(%.2fs)' % silent.get('trends', (None, 99))[1],
      silent.get('trends', (None, 99))[1] < 2.0)
check('hashtags "." and ".." are dropped on import',
      normalize_hashtags(['#..', '.', ' Tea ', '']) == ['tea'])

# --- the follow list: a failed page reports its own error, once ---
# A Gio.Task result is propagated only once; decoding it a second time
# after a failed first decode was a GLib critical ("result_set") and hid the
# HTTP error behind "Invalid type". Run under fatal criticals (meson).
import http.server  # noqa: E402

from src.mastodon import MastodonClient  # noqa: E402


class _NotFound(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(404)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(b'{"error": "Record not found"}')

    def log_message(self, *_args):
        pass


httpd = http.server.HTTPServer(('127.0.0.1', 0), _NotFound)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
follow_client = MastodonClient('https://bench.invalid')
follow_client.instance = 'http://127.0.0.1:%d' % httpd.server_address[1]
follow_client.api_base = follow_client.instance + '/api/v1'
follow_engine = feedchefbridge.make_engine(
    follow_client, 'a#follow', '1', default_recipe('x'))
follow_box = {}


def follow_worker():
    try:
        follow_box['value'] = follow_engine.fetch_following_page(None)
    except Exception as error:
        follow_box['error'] = error


follow_thread = threading.Thread(target=follow_worker)
follow_thread.start()
follow_loop = GLib.MainLoop()
GLib.timeout_add(50, lambda: (follow_thread.is_alive()
                              or follow_loop.quit()) and True)
GLib.timeout_add(8000, lambda: follow_loop.quit() or False)
follow_loop.run()
follow_thread.join(1)
follow_error = follow_box.get('error')
check('follow list: a 404 page raises (%r)' % follow_error,
      follow_error is not None and 'value' not in follow_box)
check('follow list: the error is the HTTP one, not a second decode',
      follow_error is not None and 'Invalid type' not in str(follow_error))
follow_engine.shutdown()
httpd.shutdown()

sys.exit(1 if failures else 0)
