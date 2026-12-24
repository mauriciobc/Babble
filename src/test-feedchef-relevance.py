#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef: the relevance sort, the freshness fade and the fading focus.

Display-free. The cases are Java's own tests (`TFIDFCalculatorTest`,
`RelevanceComparatorTest`, `FeedEngineTest`), ported, and the formulas written
out again from Java's source: the smoothed IDF, the augmented TF, the
cosine and the reference vector. Freshness is the hyperbolic fade (an old
viral post still outranks a recent reply). The relevance runs on the engine
worker, in plain Python (no numpy is imported by it).
"""

import math
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures
from src.feedchef import decisionlog as logmod
from src.feedchef import focus as focusmod
from src.feedchef import contract
from src.feedchef import kitchen as kitchenmod
from src.feedchef import network_reach as reachmod
from src.feedchef import relevance as relevancemod
from src.feedchef import deps
from src.feedchef.engine import FeedEngine
from src.feedchef.recipe import (
    KitchenConfig, Modifier, default_recipe, max_per, recipe_from_dict,
    recipe_to_dict, validate_for_import)
from src.feedchef.textutil import tfidf_vector

TMP = tempfile.mkdtemp(prefix='feedchef-relevance-')
reachmod.set_root(os.path.join(TMP, 'reach'))
logmod.set_root(os.path.join(TMP, 'logs'))
NOW = datetime.now(timezone.utc)


def close(a, b, tol=1e-12):
    return abs(a - b) <= tol


def post(sid, text, *, fav=0, reblog=0, reply=0, age_min=10, author='a',
         tags=()):
    return {
        'id': sid, 'content': '<p>%s</p>' % text, 'spoiler_text': '',
        'created_at': (NOW - timedelta(minutes=age_min)).isoformat(),
        'favourites_count': fav, 'reblogs_count': reblog,
        'replies_count': reply, 'sensitive': False,
        'account': {'id': author, 'url': 'https://ex.ample/@%s' % author},
        'tags': [{'name': t} for t in tags], 'media_attachments': []}


# --- Java's TFIDFCalculatorTest: the formulas ------------------------------

corpus = [post('1', 'apple banana'), post('2', 'apple orange'),
          post('3', 'banana'), post('4', 'noise apple')]
vectors = relevancemod.vectors_of(corpus)
# N = 4; apple is in 3 documents, banana in 2, orange in 1: the smoothed
# IDF is log(4 / (1 + df)) + 1 (1.0, 1.2877, 1.6931) and every term here
# occurs once, so the augmented TF is 0.5 + 0.5 * 1 / 1 = 1.
check('smoothed IDF: apple log(4/4)+1, orange log(4/2)+1 (Java)',
      close(vectors[1].terms['apple'], 1.0)
      and close(vectors[1].terms['orange'], math.log(2) + 1)
      and close(vectors[0].terms['banana'], math.log(4 / 3) + 1))
check('smoothed IDF: the rarer term scores higher, common ones still '
      'score above zero',
      vectors[1].terms['orange'] > vectors[1].terms['apple'] > 0)
check('the norm is the Euclidean norm of the terms',
      close(vectors[1].norm, math.sqrt(1.0 + (math.log(2) + 1) ** 2)))
# A term in every document keeps a positive weight (Java's "no negative
# values" fix): log(3 / (1 + 3)) + 1 = 0.7123.
cats = relevancemod.vectors_of([post('1', 'cats are cute'),
                                post('2', 'cats are fluffy'),
                                post('3', 'cats are adorable')])
check('a term in every document is positive (%.4f)' % cats[0].terms['cats'],
      close(cats[0].terms['cats'], math.log(3 / 4) + 1)
      and cats[0].terms['cats'] > 0)
check('and the posts still resemble each other',
      relevancemod.cosine(cats[0], cats[1]) > 0)
# The augmented TF: the most frequent term has 1.0, one half as frequent
# 0.75.
tf = tfidf_vector(['rain', 'rain', 'sun'], {'rain': 1, 'sun': 1}, 1)
check('augmented TF: 0.5 + 0.5 * count / most frequent',
      close(tf['rain'], 1.0 * (math.log(1 / 2) + 1))
      and close(tf['sun'], 0.75 * (math.log(1 / 2) + 1)))

words = relevancemod.vectors_of([post('1', 'apple banana'),
                                 post('2', 'cherry date'),
                                 post('3', 'apple cherry'),
                                 post('4', 'noise')])
check('cosine: no shared term is 0 (Java)',
      relevancemod.cosine(words[0], words[1]) == 0.0)
check('cosine: a shared term is above 0',
      relevancemod.cosine(words[0], words[2]) > 0.0)
check('cosine: a vector with itself is 1',
      close(relevancemod.cosine(words[0], words[0]), 1.0, 1e-9))
check('cosine is symmetric to the last bit',
      relevancemod.cosine(words[0], words[2])
      == relevancemod.cosine(words[2], words[0]))
check('cosine with an empty vector is 0',
      relevancemod.cosine(relevancemod.Vector({}), words[0]) == 0.0)
check('a vector keeps at most 100 terms, the best first (Java)',
      len(relevancemod.Vector({'t%03d' % i: float(i)
                               for i in range(150)}, 100).items) == 100
      and 't149' in relevancemod.Vector(
          {'t%03d' % i: float(i) for i in range(150)}, 100).terms
      and 't049' not in relevancemod.Vector(
          {'t%03d' % i: float(i) for i in range(150)}, 100).terms)

# --- fuzzy matching: synonyms x0.5, word-level trigram Jaccard >= 0.5 ------

names = {'coffee': ('espresso', 'brew', 'ffe', 'mocha')}
expanded = relevancemod.expand_vector({'coffee': 2.0, 'off': 3.0}, names)
check('expansion: the top 3 synonyms at half the score, merged by max',
      expanded['espresso'] == 1.0 and expanded['brew'] == 1.0
      and expanded['ffe'] == 1.0 and 'mocha' not in expanded)
check('expansion: no bag of trigrams, and a real word keeps its score',
      expanded['off'] == 3.0 and 'cof' not in expanded
      and 'fee' not in expanded)
check('expansion: only terms of 4+ characters with a positive score',
      relevancemod.expand_vector({'cat': 5.0, 'zero': 0.0},
                                 {'cat': ('kitten',)})
      == {'cat': 5.0, 'zero': 0.0})
check('word similarity is the trigram Jaccard, and a short word matches '
      'only itself',
      relevancemod.word_similarity('cat', 'car') < 0.5
      and relevancemod.word_similarity('cats', 'car') < 0.5
      and relevancemod.word_similarity('catty', 'car') < 0.5
      and relevancemod.word_similarity('photography', 'photograph') >= 0.5
      and relevancemod.word_similarity('cats', 'cat') == 0.5
      and relevancemod.word_similarity('ai', 'ai') == 1.0
      and relevancemod.word_similarity('ai', 'aid') == 0.0)
photo_sim = relevancemod.word_similarity('photography', 'photograph')
kept = relevancemod.align_words(
    {'photograph': 2.0, 'photography': 2.0}, ['photograph'],
    {'photograph': 2.0, 'photography': 2.0})
raised = relevancemod.align_words(
    {'photograph': 0.2, 'photography': 4.0}, ['photograph'],
    {'photograph': 0.2, 'photography': 4.0})
check('an exact term keeps its full score; a stronger neighbour raises '
      'it by max at 0.5 * similarity * score',
      kept['photograph'] == 2.0
      and close(raised['photograph'], 0.5 * photo_sim * 4.0))
check('expansion: a skipped synonym does not use one of the three slots',
      (lambda vector: vector['espresso'] == 1.0
       and vector['mocha'] == 1.0 and vector['bean'] == 1.0)(
          relevancemod.expand_vector(
              {'coffee': 2.0, 'brew': 1.0},
              {'coffee': ('brew', 'espresso', 'mocha', 'bean')})))

check('a synonym database reads the flat format, lowercased, and drops '
      'malformed entries',
      relevancemod.load_synonyms({'Coffee': ['Espresso']})
      == {'coffee': ('espresso',)}
      and relevancemod.load_synonyms({'x': 'not a list'}) == {}
      and relevancemod.load_synonyms(['not a dict']) == {})

related = [post('1', 'coffee grinder'), post('2', 'espresso machine')]
plain = relevancemod.vectors_of(related)
fuzzy = relevancemod.vectors_of(
    related, fuzzy=True, synonyms={'coffee': ('espresso',)})
check('fuzzy: a synonym gives two posts a shared term, so their cosine '
      'is no longer 0',
      relevancemod.cosine(plain[0], plain[1]) == 0.0
      and relevancemod.cosine(fuzzy[0], fuzzy[1]) > 0.0)
off = relevancemod.relevance_scores(
    related, ['espresso'], fuzzy=False, synonyms={'coffee': ('espresso',)})
on = relevancemod.relevance_scores(
    related, ['espresso'], fuzzy=True, synonyms={'coffee': ('espresso',)})
check('the flag gates the expansion: the coffee post is irrelevant to '
      '"espresso" without it, relevant with it',
      off['1'] == 0.0 and on['1'] > 0.0 and on['2'] > 0.0)
half = relevancemod.vectors_of(
    [post('1', 'coffee')], fuzzy=True, synonyms={'coffee': ('espresso',)})
check('a synonym weighs exactly half the term, with no second fuzzy factor',
      half[0].terms['espresso'] == 0.5 * half[0].terms['coffee'])
none_db = {}
car = relevancemod.relevance_scores(
    [post('1', 'cat'), post('2', 'cats'), post('3', 'catty')],
    ['car'], fuzzy=True, synonyms=none_db)
check('cat, cats and catty do not match car (Jaccard under 0.5)',
      car == {'1': 0.0, '2': 0.0, '3': 0.0}
      and not relevancemod.matched(car))
shared = relevancemod.relevance_scores(
    [post('1', 'singing')], ['running'], fuzzy=True, synonyms=none_db)
check('a shared trigram is not a match: singing does not match running',
      shared['1'] == 0.0 and not relevancemod.matched(shared))
photo = relevancemod.relevance_scores(
    [post('1', 'photography'), post('2', 'unrelated words here')],
    ['photograph'], fuzzy=True, synonyms=none_db)
check('photography matches photograph and clears the 0.05 floor',
      photo['1'] >= relevancemod.MATCH_FLOOR and photo['2'] == 0.0
      and relevancemod.matched(photo))
close_pair = relevancemod.relevance_scores(
    [post('1', 'cats')], ['cat'], fuzzy=True, synonyms=none_db)
check('cats matches cat at Jaccard 0.5 and clears the floor',
      close_pair['1'] >= relevancemod.MATCH_FLOOR)
# Digits are not word characters, so the padding has to be letters or
# every filler collapses into one token and the cosine stays high.
filler = ' '.join(
    'qw' + chr(ord('a') + i // 26) + chr(ord('a') + i % 26)
    for i in range(40))
weak = relevancemod.relevance_scores(
    [post('1', 'cats ' + filler)], ['cat'], fuzzy=True, synonyms=none_db)
check('a fuzzy hit under 0.05 is not a match (%.4f)' % weak['1'],
      0.0 < weak['1'] < relevancemod.MATCH_FLOOR
      and not relevancemod.matched(weak))
check('matched is the 0.05 floor, not any score above zero',
      not relevancemod.matched({})
      and not relevancemod.matched({'1': 0.0, '2': 0.049})
      and relevancemod.matched({'1': 0.05})
      and relevancemod.matched({'1': 0.049, '2': 0.05}))

relevancemod.set_synonyms({'espresso': ('coffee',)})
gated = default_recipe()
gated.kitchen.modifiers = []
gated.kitchen.active_focus_keywords = ['coffee']
gated.kitchen.enable_fuzzy_matching = False
_ordered, _s, gate_off = kitchenmod.score_statuses(
    [post('1', 'espresso machine')], gated, now=NOW)
gated.kitchen.enable_fuzzy_matching = True
_ordered, _s, gate_on = kitchenmod.score_statuses(
    [post('1', 'espresso machine')], gated, now=NOW)
relevancemod.set_synonyms(None)
check('the kitchen reads the recipe\'s flag (off: no match, the recipe\'s '
      'order; on: relevant)',
      gate_off.get('relevance_scores') is None
      and gate_off.get('focus_unmatched') is True
      and gate_on['relevance_scores']['1'] >= relevancemod.MATCH_FLOOR)
relevancemod.set_synonyms(None)
miss = default_recipe()
miss.kitchen.modifiers = []
miss.kitchen.enable_fuzzy_matching = True
miss.kitchen.active_focus_keywords = ['car']
_ordered, _s, missed = kitchenmod.score_statuses(
    [post('1', 'cat'), post('2', 'cats'), post('3', 'catty')], miss, now=NOW)
check('a focus of "car" does not match cat, cats or catty, so the '
      'recipe\'s order stands',
      missed.get('focus_unmatched') is True
      and missed.get('relevance_scores') is None)
miss.kitchen.active_focus_keywords = ['running']
_ordered, _s, stray = kitchenmod.score_statuses(
    [post('1', 'singing a song')], miss, now=NOW)
check('a shared character trigram no longer counts as a matched focus',
      stray.get('focus_unmatched') is True)
miss.kitchen.active_focus_keywords = ['photograph']
_ordered, _s, hit = kitchenmod.score_statuses(
    [post('1', 'photography')], miss, now=NOW)
check('the kitchen treats photography as a match for photograph',
      hit.get('focus_unmatched') is not True
      and hit['relevance_scores']['1'] >= relevancemod.MATCH_FLOOR)
miss.kitchen.active_focus_keywords = ['cat']
_ordered, _s, quiet = kitchenmod.score_statuses(
    [post('1', 'cats ' + filler)], miss, now=NOW)
check('a fuzzy hit under 0.05 leaves the focus unmatched',
      quiet.get('focus_unmatched') is True)

# --- Java's RelevanceComparatorTest ----------------------------------------

space = [post('ref1', 'space exploration rockets stars'),
         post('sim1', 'space rockets launch stars'),
         post('mod1', 'space telescope stars'),
         post('unrel1', 'cooking recipe pasta sauce'),
         post('unrel2', 'music concert band guitar')]
space_vectors = relevancemod.vectors_of(space)
scores = {s['id']: relevancemod.cosine(space_vectors[0], v)
          for s, v in zip(space, space_vectors, strict=True)}
order = sorted((s for s in space if s['id'] != 'ref1'),
               key=lambda s: -scores[s['id']])
check('relevance sorts by similarity: sim1, then mod1, then the unrelated',
      [s['id'] for s in order[:2]] == ['sim1', 'mod1']
      and {s['id'] for s in order[2:]} == {'unrel1', 'unrel2'})
check('the reference post is 1.0 to itself (Java: 1.0 +- 0.001)',
      close(scores['ref1'], 1.0, 1e-9))
check('a similar post scores well and an unrelated one 0 (sim1 %.3f)'
      % scores['sim1'], scores['sim1'] > 0.5 and scores['unrel1'] == 0.0)
check('relevance_scores gives one score per post, by id; an unknown id '
      'has none',
      set(relevancemod.relevance_scores(
          space, ['space', 'stars'])) == {s['id'] for s in space})

# --- the reference vector of a focus ---------------------------------------

ref = relevancemod.reference_vector(['coffee', 'tea'])
check('no weights: every keyword is 1.0',
      ref.terms == {'coffee': 1.0, 'tea': 1.0}
      and close(ref.norm, math.sqrt(2)))
ref = relevancemod.reference_vector(['coffee', 'tea', 'milk'],
                                    [0.8, 0, -3])
check('a weight not above zero is 0.1 (Java); the reference vector is '
      'scaled so that its largest weight is 1 (only proportions matter)',
      ref.terms == {'coffee': 1.0, 'tea': 0.125, 'milk': 0.125})
check('proof: a missing weight falls back per keyword (1.0 for that '
      'keyword only, not every keyword reset to equal)',
      relevancemod.reference_vector(
          ['coffee', 'tea'], [0.5]).terms == {'coffee': 0.5, 'tea': 1.0}
      and relevancemod.usable_weights(['a', 'b', 'c'], [2.0])
      == [2.0, 1.0, 1.0])
check('a keyword is read in the form the words are tokenized in',
      relevancemod.reference_vector(['Café']).terms == {'cafe': 1.0})
check('a blank keyword is no focus',
      relevancemod.focus_keywords(KitchenConfig(
          active_focus_keywords=[' ', ''])) == []
      and relevancemod.focus_keywords(KitchenConfig(
          active_focus_keywords=['coffee'])) == ['coffee'])

# --- the bundled OpenWordnet-PT database ------------------------------------

# A fresh process, so the one-load memo is unset (the kitchen above has
# already asked): the file beside the module is found, read and kept.
probe = subprocess.run(
    [sys.executable, '-c',
     'import sys; sys.path.insert(0, %r);'
     'from src.feedchef import relevance;'
     'print(relevance.ensure_synonyms());'
     'print(len(relevance._synonyms or {}));'
     'print("casa" in (relevance._synonyms or {}))'
     % os.path.dirname(srcdir)],
    capture_output=True, text=True)
lines = probe.stdout.split()
check('the bundled synonym database is found and loaded once (%s terms)'
      % (lines[1] if len(lines) > 1 else '?'),
      lines[:1] == ['True'] and len(lines) == 3 and int(lines[1]) > 10000
      and lines[2] == 'True')
relevancemod.set_synonyms({'mine': ('yours',)})
check('an existing database is never replaced by the bundled one',
      relevancemod.ensure_synonyms()
      and relevancemod._synonyms == {'mine': ('yours',)})
relevancemod.set_synonyms(None)
# The audit evaluator runs no stage: in a fresh process it must still expand
# with the bundled database, or a correct cook is judged wrong ('abrigo' and
# 'casa' are synonyms; nothing else makes them match).
probe = subprocess.run(
    [sys.executable, '-c',
     'import sys; sys.path.insert(0, %r); sys.path.insert(0, %r);'
     'from types import SimpleNamespace;'
     'from feedchefaudit import evaluate;'
     'from src.feedchef.recipe import FeedRecipe, KitchenConfig;'
     'recipe = FeedRecipe(kitchen=KitchenConfig('
     'active_focus_keywords=["casa"]));'
     'post = {"id": "1", "content": "<p>abrigo</p>",'
     ' "account": {"id": "a"}, "created_at": "2026-12-06T12:00:00Z"};'
     'rebuilt = SimpleNamespace(recipe=recipe, statuses={"1": post},'
     ' entries=lambda: [{"id": "1", "score": {"final": 1.0},'
     ' "removal": None}], words_whole=lambda: True);'
     'print(evaluate._relevance_map(rebuilt)["1"])'
     % (os.path.dirname(srcdir),
        os.path.join(os.path.dirname(srcdir), 'bench'))],
    capture_output=True, text=True)
check('the audit evaluator expands with the bundled database too (%s)'
      % probe.stdout.strip(),
      probe.returncode == 0 and float(probe.stdout.strip() or 0) > 0)

# --- no numpy, no dependence on order ---------------------------------------

rng = random.Random(7)
pool = [post(str(i), ' '.join(rng.sample(
    ['coffee', 'morning', 'weather', 'garden', 'music', 'travel', 'books',
     'rain', 'story', 'night'], 4))) for i in range(120)]
start = time.perf_counter()
base = relevancemod.relevance_scores(pool, ['coffee', 'morning'], [1.0, 0.5])
took = (time.perf_counter() - start) * 1000
check('relevance reads plain Python: numpy was not imported (%.1f ms for '
      '120 posts)' % took, 'numpy' not in sys.modules and took < 500)
shuffled = list(pool)
random.Random(3).shuffle(shuffled)
check('the scores do not depend on the order of the posts, to the bit',
      relevancemod.relevance_scores(shuffled, ['coffee', 'morning'],
                                    [1.0, 0.5]) == base)

# --- the focus orders the page, over the engagement (FeedEngineTest) ---------

mock = [post('1', 'Linux is a kernel. Arch uses pacman.', fav=50, reblog=20),
        post('2', 'I hate everything. This is the worst app ever.'),
        post('3', 'Morning coffee is the best.', fav=5, reply=1),
        post('4', 'Just walking the dog.', fav=2)]
recipe = default_recipe()
recipe.kitchen.modifiers = []
recipe.kitchen.active_focus_keywords = ['coffee', 'morning', 'best']
ordered, _scores, meta = kitchenmod.score_statuses(mock, recipe, now=NOW)
check('relevance sorting overrides the score: the coffee post is first '
      '(Java FeedEngineTest)', ordered[0]['id'] == '3')
check('and the ones with no match follow newest first, then by id',
      [s['id'] for s in ordered] == ['3', '4', '2', '1'])
check('the kitchen reports the relevance it used',
      meta['relevance_scores']['3'] > 0
      and meta['relevance_scores']['1'] == 0.0)
recipe.kitchen.active_focus_keywords = None
ordered, _scores, meta = kitchenmod.score_statuses(mock, recipe, now=NOW)
check('without a focus the engagement orders the page again',
      ordered[0]['id'] == '1' and meta['relevance_scores'] is None)

# --- freshness (hyperbolic; an old viral post still wins) -----------------

viral = post('viral', 'Trending topic.', fav=100, reblog=50, age_min=240)
recent = post('recent', 'Just posted.', reblog=0, reply=1, age_min=60)
fresh = Modifier(type='freshness', decay_minutes=120)
trend = Modifier(type='trending')
floored = default_recipe()
floored.kitchen.modifiers = [fresh, trend]
ordered, _s, meta = kitchenmod.score_statuses([recent, viral], floored,
                                              now=NOW)
check('an old viral post still outranks a recent reply of 1',
      ordered[0]['id'] == 'viral')
check('the factor is the hyperbolic fade, a plain number',
      abs(meta['fresh']['viral'] - contract.expected_freshness(
          viral, 120, NOW)) < 1e-9
      and abs(meta['fresh']['recent'] - 2.0 / 3.0) < 1e-9)
plain = default_recipe()
plain.kitchen.modifiers = [fresh]
ordered, _s, meta = kitchenmod.score_statuses([recent, viral], plain,
                                              now=NOW)
check('without trending the same fade holds, and the viral post still '
      'wins',
      ordered[0]['id'] == 'viral'
      and abs(meta['fresh']['viral'] - contract.expected_freshness(
          viral, 120, NOW)) < 1e-9)
check('the fade-out is a factor of one half, and a future date is 1',
      abs(kitchenmod.freshness_factor(
          post('n', 'now', age_min=120), fresh, NOW) - 0.5) < 1e-9
      and kitchenmod.freshness_factor(
          post('n', 'now', age_min=-5), fresh, NOW) == 1.0)

# --- focus_decay (Babble's definition: Java never applied it) -------------

kit = KitchenConfig(active_focus_keywords=['a1', 'b2'],
                    active_focus_hashtags=['x'], focus_decay=0.5)
check('decay: weights are multiplied and the recipe changes',
      focusmod.decay_focus(kit)
      and kit.active_focus_weights == [0.5, 0.5]
      and kit.active_focus_keywords == ['a1', 'b2'])
focusmod.decay_focus(kit)
focusmod.decay_focus(kit)
check('decay: 0.5 ** 3 = 0.125 is still above 0.1',
      kit.active_focus_weights == [0.125, 0.125])
check('decay: a weight under 0.1 is dropped, and with none left the '
      'focus clears, hashtags too',
      focusmod.decay_focus(kit) and kit.active_focus_keywords is None
      and kit.active_focus_weights is None
      and kit.active_focus_hashtags is None)
kit = KitchenConfig(active_focus_keywords=['a1', 'b2', 'c3'],
                    active_focus_weights=[1.0, 0.15, 0.4], focus_decay=0.5)
focusmod.decay_focus(kit)
check('decay: only the term that fell under 0.1 goes (0.15 * 0.5 = 0.075)',
      kit.active_focus_keywords == ['a1', 'c3']
      and kit.active_focus_weights == [0.5, 0.2])
exact = KitchenConfig(active_focus_keywords=['a1'],
                      active_focus_weights=[0.2], focus_decay=0.5)
focusmod.decay_focus(exact)
check('decay: a weight of exactly 0.1 is kept',
      exact.active_focus_keywords == ['a1']
      and exact.active_focus_weights == [0.1])
check('decay 1.0 (the default) never changes anything',
      not focusmod.decay_focus(KitchenConfig(
          active_focus_keywords=['a1'], focus_decay=1.0))
      and not focusmod.decay_focus(KitchenConfig(
          active_focus_keywords=['a1'])))
hashtags = KitchenConfig(active_focus_hashtags=['x'], focus_decay=0.5)
steps = 0
while hashtags.active_focus_hashtags:
    check_changed = focusmod.decay_focus(hashtags)
    steps += 1
check('a focus of hashtags only fades by its strength: 0.5 ** 4 = 0.0625 '
      'clears it at the 4th refresh (%d)' % steps,
      steps == 4 and check_changed and hashtags.active_focus_strength == 1.0)
kept = KitchenConfig(active_focus_hashtags=['x'], active_focus_keywords=['aaa'],
                     focus_decay=0.5)
focusmod.decay_focus(kept)
check('the strength is multiplied on each refresh and stored',
      kept.active_focus_strength == 0.5)
check('decay reads a weight as the relevance sort does: 0, negative and '
      'NaN are 0.1, so they are gone after one refresh at 0.5',
      all(focusmod.decay_focus(k) and k.active_focus_keywords is None
          for k in (KitchenConfig(active_focus_keywords=['aaa'],
                                  active_focus_weights=[w], focus_decay=0.5)
                    for w in (0, -1, float('nan')))))
check('the strength survives a round trip and an old recipe reads 1.0',
      recipe_from_dict(recipe_to_dict(default_recipe()))
      .kitchen.active_focus_strength == 1.0
      and recipe_from_dict({'kitchen': {'active_focus_strength': 0.4}})
      .kitchen.active_focus_strength == 0.4
      and recipe_from_dict({'kitchen': {'active_focus_strength': 'x'}})
      .kitchen.active_focus_strength == 1.0)
check('a decay of 0 or less clears the focus at the next refresh',
      focusmod.decay_focus(KitchenConfig(
          active_focus_keywords=['a1'], focus_decay=0.0)))
cycles = KitchenConfig(active_focus_keywords=['a1'], focus_decay=0.9)
refreshes = 0
while cycles.active_focus_keywords:
    focusmod.decay_focus(cycles)
    refreshes += 1
check('decay: 0.9 lasts about log(0.1) / log(0.9) = 21.9 refreshes (%d)'
      % refreshes, refreshes == 22)

# --- the order does not change while the keywords remain (S3) ---------------

rng = random.Random(3)
vocab = 'alpha beta gamma delta omega sigma kappa theta lambda zeta'.split()
flips = 0
for _trial in range(400):
    count = rng.randint(5, 30)
    pool_ = [post(str(100 + i), ' '.join(rng.choices(vocab, k=rng.randint(
        1, 4))), age_min=rng.choice([5, 5, 5, 10])) for i in range(count)]
    words = rng.sample(vocab, rng.randint(1, 4))
    weights = [rng.choice([0.3, 0.5, 1.0, 2.0, 0.7]) for _w in words]
    factor = rng.choice([0.9, 0.5, 0.99])
    faded = [w * factor for w in weights]
    one = relevancemod.relevance_scores(pool_, words, weights)
    two = relevancemod.relevance_scores(pool_, words, faded)
    flips += ([p['id'] for p in kitchenmod.order_statuses(pool_, one, 'score')]
              != [p['id'] for p in kitchenmod.order_statuses(
                  pool_, two, 'score')])
check('scaling every weight by one factor never reorders a page (400 '
      'random pages, %d reordered)' % flips, flips == 0)
equal = [post('1', 'alpha beta'), post('2', 'beta alpha'),
         post('3', 'alpha beta')]
scores = relevancemod.relevance_scores(equal, ['alpha', 'beta'], [0.7, 0.3])
check('equally relevant posts tie exactly, whatever the rounding of the '
      'sums (%r)' % sorted(set(scores.values())),
      len(set(scores.values())) == 1)
twins = [post('1', 'alpha beta gamma'), post('2', 'gamma beta alpha')]
tied = relevancemod.relevance_scores(twins, ['alpha'])
ref = relevancemod.reference_vector(['alpha'])
raw = relevancemod.cosine(ref, relevancemod.vectors_of(twins)[0])
check('the stored relevance is the cosine rounded to 12 digits, so equal '
      'posts tie',
      tied['1'] == tied['2'] == float('%.12g' % raw)
      and tied == relevancemod.relevance_scores(twins, ['alpha']))

# --- the 100-term trim runs after expansion --------------------------------

crowded = {'word%03d' % i: float(i + 1) for i in range(120)}
synonyms = {term: ('syn' + term,) for term in crowded}
cut = relevancemod.Vector(relevancemod.expand_vector(crowded, synonyms), 100)
check('the 100-term trim runs after expansion: a synonym of a strong term '
      'can push a weak original out',
      'word119' in cut.terms and 'synword119' in cut.terms
      and 'word000' not in cut.terms)

# --- a focus that matches nothing keeps the recipe's order (N4) -------------

nothing = default_recipe()
nothing.kitchen.modifiers = []
nothing.kitchen.active_focus_keywords = ['zzzzzz']
ordered, _s, meta = kitchenmod.score_statuses(mock, nothing, now=NOW)
check('a focus no post matches does not turn the page into newest first: '
      'the recipe\'s order stays, and the page says so',
      ordered[0]['id'] == '1' and meta['focus_unmatched'] is True
      and meta['relevance_scores'] is None
      and 'relevance' not in meta)

# --- max_per_cluster is never an exception (S1) -----------------------------

check('a malformed cap reads as 1 and never raises',
      [max_per(v) for v in (None, 0, -3, 'x', float('inf'), float('nan'),
                            10 ** 400, 4, '2', True)]
      == [1, 1, 1, 1, 1, 1, 10 ** 400, 4, 2, 1])
bad_caps = []
for value in ('x', float('inf'), 0, -1, None, 1.5, True):
    for kind in ('similarity_cluster', 'diversity'):
        try:
            validate_for_import({'meta': {'name': 'n'}, 'kitchen': {
                'modifiers': [{'type': kind, 'max_per_cluster': value}]}})
            bad_caps.append((kind, value))
        except ValueError:
            pass
check('an imported cap that is not a whole number of 1 or more is '
      'rejected (None, a missing one, is fine; accepted: %r)' % bad_caps,
      bad_caps == [('similarity_cluster', None), ('diversity', None)])
for kind in ('similarity_cluster', 'diversity'):
    cooked = default_recipe()
    cooked.kitchen.modifiers = [Modifier(
        type=kind, max_per_cluster='x', diversity_dimensions=['instance'])]
    ordered, _s, meta = kitchenmod.score_statuses(
        [post(str(i), 'word%d' % i, author='a%d' % i) for i in range(30)],
        cooked, now=NOW)
    check('a cap of "x" on %s cooks a page without raising' % kind,
          len(ordered) >= 1)
try:
    validate_for_import({'meta': {'name': 'n'}, 'kitchen': {'modifiers': [
        {'type': 'diversity', 'max_per_cluster': 0}]}})
except ValueError as error:
    check('the message says what is wrong (%s)' % error,
          'max_per_cluster' in str(error) and '1 or more' in str(error))

# --- the cook works on a copy of the recipe (N6) ---------------------------

fading = default_recipe()
fading.kitchen.modifiers = []
fading.kitchen.active_focus_keywords = ['coffee']
fading.kitchen.focus_decay = 0.5


def mutate_while_fetching(max_id, count):
    focusmod.decay_focus(fading.kitchen)  # what a refresh does meanwhile
    return [dict(p) for p in mock]


copy_engine = FeedEngine(
    account_key='copy#1', self_account_id='me',
    fetch_scope=mutate_while_fetching, search_statuses=None)
cooked = copy_engine.process_feed_sync(fading, count=10)
copy_engine.shutdown()
snapshot = cooked.logger.record['recipe']['snapshot']['kitchen']
check('a recipe changed while its cook runs does not change the cook or '
      'its record (the record says weights None, the recipe now %s)'
      % fading.kitchen.active_focus_weights,
      snapshot['active_focus_weights'] is None
      and fading.kitchen.active_focus_weights == [0.5]
      and cooked.items[0]['id'] == '3')

# --- everything on the engine worker (Principle 5) --------------------------

seen_threads = {}
warned_before = set(deps._warned)
real_scores = relevancemod.relevance_scores


def spy(*args, **kwargs):
    seen_threads['relevance'] = threading.current_thread()
    return real_scores(*args, **kwargs)


relevancemod.relevance_scores = spy
engine = FeedEngine(
    account_key='relevance#1', self_account_id='me',
    ui_idle=lambda cb: cb(),  # no main loop here: await on the worker
    fetch_scope=lambda max_id, count: [dict(p) for p in mock],
    search_statuses=lambda query, timeout=None: [])
done = threading.Event()
box = []
focused = default_recipe()
focused.kitchen.modifiers = []
focused.kitchen.active_focus_keywords = ['coffee']
engine.process_feed(focused, on_done=lambda r: (box.append(r), done.set()),
                    on_error=lambda e: (box.append(e), done.set()))
done.wait(30)
engine.shutdown()
worker = seen_threads.get('relevance')
check('the relevance ran on the engine worker, not the main thread (%s)'
      % (worker.name if worker else None),
      worker is not None and worker is not threading.main_thread()
      and worker.name.startswith('feedchef-engine'))
check('and the cooked page is ordered by it',
      box and not isinstance(box[0], BaseException)
      and box[0].items[0]['id'] == '3')
relevancemod.relevance_scores = real_scores
check('no dependency was imported on the main thread by the cook',
      not deps._warned - warned_before)

sys.exit(1 if failures else 0)
