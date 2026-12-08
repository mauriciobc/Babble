#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef: every promise the recipe builder makes, held to the engine.

Display-free. A seeded generator of realistic statuses (boosts, media with
and without alt text, sensitive, content warnings, languages, tags, counts,
dates, followed / unfollowed / own authors) and of random recipes runs
through the real FeedEngine with fake fetch functions over three pages
(scope pages, hashtag timelines, More Like This results), and the combined
output is checked against oracles written here, not against the contract
module. The guard must never drop anything on that data; with a stage
broken on purpose it must drop and record every violator.
"""

import html
import json
import math
import os
import unicodedata
import copy
import random
import re
import sys
import tempfile
from types import SimpleNamespace
from datetime import datetime, timedelta

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

# The synonym database the app bundles, read here as plain data: an oracle
# written against the engine's own loader would prove nothing.
with open(os.path.join(srcdir, 'feedchef', 'own-pt-synonyms.json'),
          encoding='utf-8') as _synonyms_file:
    BUNDLED_SYNONYMS = json.load(_synonyms_file)

sys.path.insert(0, os.path.join(os.path.dirname(srcdir), 'bench'))

from src.testkit.feedchefkit import check, failures
from feedchefaudit.fuzz import (
    ME, NOW, World, cook, random_recipe,
)
from src.feedchef import decisionlog as logmod
from src.feedchef import contract as contractmod
from src.feedchef import deps
from src.feedchef import heat as heatmod
from src.feedchef import kitchen as kitchenmod
from src.feedchef.recipe import Modifier, default_recipe
from src.feedchef import network_reach as reachmod
from src.feedchef import sentiment as sentmod
from src.feedchef.textutil import focus_tokens

CASES = int(os.environ.get('FEEDCHEF_CONTRACT_CASES', '240'))
# Grouping needs the optional kmedoids package: without it the kitchen says
# so and removes nothing, and there is no group to check (CI installs it).
HAVE_KMEDOIDS_MISSING = bool(deps.unavailable_reason('numpy', 'kmedoids'))

TMP = tempfile.mkdtemp(prefix='feedchef-contract-')
reachmod.set_root(os.path.join(TMP, 'reach'))
logmod.set_root(os.path.join(TMP, 'logs'))


# --- the oracles (nothing here calls the contract module) ----------------

def plain(content):
    return html.unescape(re.sub(r'<[^>]*>', '', content.get('content') or ''))


def content_of(status):
    return status.get('reblog') or status


def percentile(values, pct):
    ordered = sorted(values)
    rank = pct / 100.0 * (len(ordered) - 1)
    low, high = int(math.floor(rank)), int(math.ceil(rank))
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def judged(content):
    lang = (content.get('language') or '').lower()
    return lang == 'en' or lang.startswith('en-') or lang == 'pt' \
        or lang.startswith('pt-')


def oracle_violations(recipe, status, follows):
    """The promises a post breaks, from the plain text of the promise."""
    content = content_of(status)
    broken = []
    body = plain(content).lower()
    spoiler = (content.get('spoiler_text') or '').lower()
    for word in recipe.diet.keyword_blocklist:
        pattern = r'(?<!\w)%s(?!\w)' % re.escape(word.lower())
        if re.search(pattern, body) or re.search(pattern, spoiler):
            broken.append('blocked words')
            break
    hard = recipe.diet.hard_filters
    media = content.get('media_attachments') or []
    if hard.must_have_media and not media:
        broken.append('only with media')
    if hard.must_have_alt_text and any(
            not (m.get('description') or '').strip() for m in media):
        broken.append('alt text')
    if hard.no_sensitive_media and content.get('sensitive'):
        broken.append('sensitive')
    if hard.min_content_length and len(body.strip()) < hard.min_content_length:
        broken.append('minimum length')
    if hard.positive_only and judged(content):
        text = '%s %s' % (plain(content), content.get('spoiler_text') or '')
        if sentmod.compound_score(text, content['language']) < 0:
            broken.append('only positive')
    names = {t['name'] for t in content.get('tags') or []}
    if set(recipe.pantry.hashtags_exclude) & names:
        broken.append('exclude hashtags')
    if recipe.pantry.hashtags_include \
            and not set(recipe.pantry.hashtags_include) & names:
        broken.append('include hashtags')
    reach = recipe.pantry.network_reach
    if reach.enabled and reach.max_degrees is not None \
            and not reach.include_unknown:
        author = content['account']['id']
        if author != ME and author not in follows:
            broken.append('only people I follow')
    return broken


def fallback_step(requested, n):
    """The percent a heat cut of *n* posts is made at: the requested one
    when it leaves at least 4 posts, else the next lower standard step
    that does, else 0 (Cool)."""
    for percent in [requested] + [s for s in (90, 75, 50) if s < requested]:
        if percent <= 0:
            return 0
        if n - min(math.floor(percent * n / 100), n - 1) >= 4:
            return percent
    return 0


def non_increasing(values):
    return all(values[i] >= values[i + 1] for i in range(len(values) - 1))


def key_of(status):
    content = content_of(status)
    return (datetime.fromisoformat(content['created_at']),
            int(status['id']))


def oracle_relevance(corpus, keywords, weights, fuzzy=True):
    """Relevance of each post of *corpus* to a focus, from Java's formulas
    written out again here (the tokens are textutil's: they have their own
    tests): smoothed IDF over the corpus, augmented TF, the fuzzy expansion
    when the recipe enables it (trigrams and the bundled synonyms) applied
    to the post vectors **and** to the reference vector (Babble's symmetric
    deviation from Java, under which expanding only the posts dilutes every
    cosine), a reference vector from the keywords and weights, the
    cosine."""
    total = len(corpus)
    tokens = [focus_tokens(s) for s in corpus]
    df = {}
    for words in tokens:
        for word in set(words):
            df[word] = df.get(word, 0) + 1

    def vector(words):
        counts = {}
        for word in words:
            counts[word] = counts.get(word, 0) + 1
        top = max(counts.values()) if counts else 1
        scores = {word: (0.5 + 0.5 * n / top)
                  * (math.log(total / (1 + df[word])) + 1)
                  for word, n in counts.items()}
        if fuzzy:
            original = set(counts)
            for word in sorted(counts):
                score = scores[word]
                if len(word) < 4 or score <= 0:
                    continue
                added = 0
                for synonym in BUNDLED_SYNONYMS.get(word, ()):
                    if added >= 3:
                        break
                    if len(synonym) < 3 or synonym in original:
                        continue
                    scores[synonym] = max(scores.get(synonym, 0.0),
                                          score * 0.5)
                    added += 1
                for index in range(len(word) - 2):
                    trigram = word[index:index + 3]
                    if trigram in original:
                        continue
                    scores[trigram] = max(scores.get(trigram, 0.0),
                                         score * 0.2)
        return scores

    def fold(word):
        word = unicodedata.normalize('NFD', word.lower())
        return ''.join(c for c in word if not unicodedata.combining(c))

    equal = not weights or len(weights) != len(keywords)
    ref = {}
    for index, word in enumerate(keywords):
        weight = 1.0 if equal else (
            weights[index] if weights[index] > 0 else 0.1)
        ref[fold(word)] = weight
    if fuzzy:
        # The same expansion the posts get, over the reference's terms:
        # synonyms x0.5 (at most 3), trigrams x0.2, merged by max, terms
        # under 4 characters untouched (relevance.expand_vector).
        expanded = dict(ref)
        original = set(ref)
        for word in sorted(ref):
            value = ref[word]
            if len(word) < 4 or value <= 0:
                continue
            added = 0
            for synonym in BUNDLED_SYNONYMS.get(word, ()):
                if added >= 3:
                    break
                if len(synonym) < 3 or synonym in original:
                    continue
                expanded[synonym] = max(expanded.get(synonym, 0.0),
                                         value * 0.5)
                added += 1
            for index in range(len(word) - 2):
                trigram = word[index:index + 3]
                if trigram in original:
                    continue
                expanded[trigram] = max(expanded.get(trigram, 0.0),
                                         value * 0.2)
        ref = expanded

    def cosine(a, b):
        na = math.sqrt(sum(v * v for v in a.values()))
        nb = math.sqrt(sum(v * v for v in b.values()))
        if not na or not nb:
            return 0.0
        return sum(v * b[k] for k, v in a.items() if k in b) / (na * nb)

    return {s['id']: cosine(ref, vector(words))
            for s, words in zip(corpus, tokens, strict=True)}


def host_of(status):
    return status['account']['url'].split('/')[2]


# --- the fuzz ------------------------------------------------------------

problems = {}
seen = {}


def fail(promise, seed, detail):
    problems.setdefault(promise, []).append('seed %d: %s' % (seed, detail))


def count_seen(name, amount=1):
    seen[name] = seen.get(name, 0) + amount


total_items = 0
for case in range(CASES):
    seed = 1000 + case
    rng = random.Random(seed)
    recipe = random_recipe(rng)
    world = World(rng, recipe)
    results = cook(world, recipe, case, now=NOW)
    by_id = {s['id']: s for s in [*world.pool, *world.focus_pool, *(
        s for found in world.tag_pool.values() for s in found)]}
    combined = [item for r in results for item in r.items]
    total_items += len(combined)
    reach = recipe.pantry.network_reach
    for result in results:
        if result.guard['dropped'] or result.guard['checked'] < len(
                result.items):
            fail('guard silent', seed, 'guard dropped %r'
                 % (result.guard['dropped'],))
    count_seen('guard checked', sum(r.guard['checked'] for r in results))
    for item in combined:
        broken = oracle_violations(recipe, item, world.follows)
        for promise in broken:
            fail(promise, seed, 'post %s breaks it' % item['id'])
    ids = [i['id'] for i in combined]
    if len(ids) != len(set(ids)):
        fail('no duplicates', seed, 'duplicate ids')
    for name, active in (
            ('blocked words', bool(recipe.diet.keyword_blocklist)),
            ('only with media', recipe.diet.hard_filters.must_have_media),
            ('alt text', recipe.diet.hard_filters.must_have_alt_text),
            ('sensitive', recipe.diet.hard_filters.no_sensitive_media),
            ('minimum length',
             recipe.diet.hard_filters.min_content_length > 0),
            ('only positive', recipe.diet.hard_filters.positive_only),
            ('include hashtags', bool(recipe.pantry.hashtags_include)),
            ('exclude hashtags', bool(recipe.pantry.hashtags_exclude)),
            ('only people I follow', reach.enabled)):
        if active:
            count_seen(name, len(combined))
    # The person cap holds over the whole session.
    for mod in recipe.kitchen.modifiers:
        if mod.type == 'diversity':
            per = {}
            for item in combined:
                account = item['account']['id']
                per[account] = per.get(account, 0) + 1
            if any(n > mod.max_per_cluster for n in per.values()):
                fail('per person', seed, 'counts %r over %d'
                     % (per, mod.max_per_cluster))
            count_seen('per person', len(combined))
    focus = bool(recipe.kitchen.active_focus_hashtags
                 or recipe.kitchen.active_focus_keywords)
    keywords = recipe.kitchen.active_focus_keywords
    kinds = {mod.type: mod for mod in recipe.kitchen.modifiers}
    # The cap per server holds over the whole session.
    server_cap = next((m.max_per_cluster for m in recipe.kitchen.modifiers
                       if m.type == 'diversity'
                       and 'instance' in (m.diversity_dimensions or [])),
                      None)
    if server_cap is not None:
        per_server = {}
        for item in combined:
            per_server[host_of(item)] = per_server.get(host_of(item), 0) + 1
        if any(n > server_cap for n in per_server.values()):
            fail('per server', seed, 'counts %r over %d'
                 % (per_server, server_cap))
        count_seen('per server', len(combined))
    for result in results:
        items = result.items
        meta = result.kitchen_meta
        if keywords and meta.get('focus_unmatched'):
            # No post matched the focus: the recipe's own order stands.
            count_seen('focus unmatched', len(items))
        if keywords and not meta.get('focus_unmatched'):
            # Posts are ordered by relevance to the focus, which is the
            # cosine of Java's formulas (recomputed here over the posts
            # that were left after the grouping and the heat cut).
            found = meta['relevance_scores']
            shown = [found[i['id']] for i in items]
            if not non_increasing([round(s, 9) for s in shown]):
                fail('order by relevance', seed, 'page not by relevance')
            again = oracle_relevance(
                [by_id[sid] for sid in found], keywords,
                recipe.kitchen.active_focus_weights,
                recipe.kitchen.enable_fuzzy_matching)
            if any(abs(again[sid] - found[sid]) > 1e-9 for sid in found):
                fail('relevance', seed, 'a cosine is not Java\'s')
            count_seen('order by relevance', len(items))
            count_seen('relevance', len(found))
        groups = meta.get('groups')
        if groups is not None and 'similarity_cluster' in kinds:
            per = max(1, kinds['similarity_cluster'].max_per_cluster or 1)
            kept = {}
            for item in items:
                kept[groups[item['id']]] = kept.get(
                    groups[item['id']], 0) + 1
            if any(n > per for n in kept.values()):
                fail('per group', seed, 'groups %r over %d' % (kept, per))
            count_seen('per group', len(items))
        if 'freshness' in kinds:
            decay = kinds['freshness'].decay_minutes
            # The floor is there with trending, and on a page whose scores
            # freshness zeroed (the fallback), which is worked out below
            # from the posts and compared with what the kitchen said.
            floor_on = 'trending' in kinds or bool(meta.get('fresh_fallback'))
            raws = {}
            for sid, (factor, lifted) in meta['fresh'].items():
                age = (NOW - datetime.fromisoformat(
                    content_of(by_id[sid])['created_at'])
                    ).total_seconds() / 60.0
                raw = max(0.0, min(1.0, 1.0 - age / decay)) \
                    if age >= 0 else None
                if raw is None:
                    continue
                raws[sid] = raw
                want = max(raw, 0.2) if floor_on else raw
                if abs(factor - want) > 1e-12 \
                        or lifted != (floor_on and raw < 0.2):
                    fail('freshness floor', seed, 'factor %r, expected %r'
                         % (factor, want))
                count_seen('freshness floor')
                if 'trending' in kinds and raw < 0.2:
                    count_seen('floor lifted')
                elif raw < 0.2 and not floor_on:
                    count_seen('floor not lifted without trending')
            engagement = {
                sid: (content_of(by_id[sid]).get('favourites_count', 0)
                      + 2.5 * content_of(by_id[sid]).get('reblogs_count', 0)
                      + 1.5 * content_of(by_id[sid]).get('replies_count', 0))
                for sid in raws}
            due = ('trending' not in kinds and bool(raws)
                   and any(engagement.values())
                   and all(engagement[sid] * raws[sid] == 0 for sid in raws))
            if due != bool(meta.get('fresh_fallback')):
                fail('freshness fallback', seed,
                     'the page %s the fallback, the scores say it %s be'
                     % ('used' if meta.get('fresh_fallback') else 'did not '
                        'use', 'must' if due else 'must not'))
            count_seen('freshness fallback')
            if due:
                count_seen('fallback applied')
        # The Hot badge: posts above the page's own 90th percentile, and no
        # others (both directions).
        if items:
            shown = [result.score_map[i['id']] for i in items]
            top = percentile(shown, 90)
            flagged = set(meta['fire']['ids'])
            want = {i['id'] for i in items
                    if result.score_map[i['id']] > top}
            if flagged != want:
                fail('hot badge', seed, 'flagged %d posts, %d are above '
                     'the 90th percentile' % (len(flagged), len(want)))
            count_seen('hot badge', len(items))
            count_seen('hot posts', len(want))
        chronological = recipe.kitchen.base_sort == 'chronological'
        if keywords and not meta.get('focus_unmatched'):
            ordered, name = True, 'order by relevance'
        elif chronological:
            keys = [key_of(i) for i in items]
            ordered = non_increasing(keys)
            name = 'order newest first'
        else:
            scores = [result.score_map[i['id']] for i in items]
            ordered = non_increasing([round(s, 9) for s in scores])
            name = 'order most engaging'
        if not ordered:
            fail(name, seed, 'page out of order')
        if not keywords or meta.get('focus_unmatched'):
            count_seen(name, len(items))
        if focus and (not keywords or meta.get('focus_unmatched')):
            # A focus of hashtags only does not change the order.
            count_seen('order with focus', len(items))
        for mod in recipe.kitchen.modifiers:
            if mod.type != 'heat' or not mod.percentile_threshold:
                continue
            page_ids = [e['id'] for e in result.logger.record['posts']
                        if e['score']]
            page_scores = [result.score_map[i] for i in page_ids]
            if not page_scores:
                continue
            # Exactly floor(P x n / 100) of the n posts go, the lowest
            # first, and never all of them.
            n = len(page_scores)
            clustered = meta.get('groups')
            if clustered is not None and 'similarity_cluster' in kinds:
                # The grouping runs first: each group keeps
                # min(max_per_cluster, its size) posts, and heat judges
                # what is left.
                per = max(1, kinds['similarity_cluster'].max_per_cluster
                          or 1)
                sizes = {}
                for group in clustered.values():
                    sizes[group] = sizes.get(group, 0) + 1
                n = sum(min(per, size) for size in sizes.values())
            # The fallback: the first step, from the requested one down,
            # that leaves 4 posts (or Cool); the oracle is written here.
            used = fallback_step(mod.percentile_threshold, n)
            hide = min(math.floor(used * n / 100), n - 1) if used else 0
            info = result.kitchen_meta['heat_steps'][-1]
            if (info['before'], info['after'], info['used']) \
                    != (n, n - hide, used):
                fail('heat', seed, 'kept %d of %d at %s, expected %d at %s'
                     % (info['after'], info['before'], info['used'],
                        n - hide, used))
            if used != mod.percentile_threshold:
                count_seen('heat fell back')
            else:
                count_seen('heat held')
            if mod.percentile_threshold not in (0, 50, 75, 90):
                count_seen('heat custom')
            if hide and clustered is None:
                cutoff = sorted(page_scores)[hide - 1]
                for item in items:
                    if result.score_map[item['id']] < cutoff - 1e-9:
                        fail('heat', seed, 'kept %s below a hidden post'
                             % item['id'])
            count_seen('heat', len(page_ids))
    # Included hashtags reach every source, a focus included.
    if recipe.pantry.hashtags_include and focus:
        count_seen('include hashtags with focus', len(combined))

check('the generator ran %d cases and produced posts (%d)'
      % (CASES, total_items), CASES >= 200 and total_items > 1000)
check('the guard checked every returned post (%d) and dropped none'
      % seen.get('guard checked', 0), 'guard silent' not in problems)
for name in ('blocked words', 'only with media', 'alt text', 'sensitive',
             'minimum length', 'only positive', 'include hashtags',
             'exclude hashtags', 'only people I follow', 'per person',
             'order newest first', 'order most engaging', 'order with focus',
             'order by relevance', 'relevance', 'per group', 'per server',
             'freshness floor', 'freshness fallback', 'heat', 'hot badge'):
    bad = problems.get(name, [])
    check('promise: %s (%d posts checked)%s'
          % (name, seen.get(name, 0),
             ' -- ' + '; '.join(bad[:3]) if bad else ''),
          not bad and (seen.get(name, 0) > 50 or (
              name == 'per group' and HAVE_KMEDOIDS_MISSING)))
check('the freshness floor lifted a factor with trending (%d) and never '
      'without it (%d posts under 0.2 left alone)'
      % (seen.get('floor lifted', 0),
         seen.get('floor not lifted without trending', 0)),
      seen.get('floor lifted', 0) > 5
      and seen.get('floor not lifted without trending', 0) > 5)
check('the freshness fallback was used on pages whose scores freshness '
      'zeroed (%d), and only on those' % seen.get('fallback applied', 0),
      seen.get('fallback applied', 0) >= 1)
check('the heat cut fell back to a lower step (%d), held its step (%d) and '
      'met a Custom percent (%d)' % (
          seen.get('heat fell back', 0), seen.get('heat held', 0),
          seen.get('heat custom', 0)),
      seen.get('heat fell back', 0) > 5 and seen.get('heat held', 0) > 5
      and seen.get('heat custom', 0) > 5)
check('the Hot badge was given to some posts (%d) and withheld from the '
      'rest' % seen.get('hot posts', 0),
      0 < seen.get('hot posts', 0) < seen.get('hot badge', 0))
check('no duplicate posts across pages' + ' -- %s' % problems.get(
    'no duplicates', ''), 'no duplicates' not in problems)
check('the seeded focus cases bind included hashtags (%d posts)'
      % seen.get('include hashtags with focus', 0),
      seen.get('include hashtags with focus', 0) > 0)


# --- two freshness modifiers: the page keeps the product of their factors
def two_fresh_cook(trending=False):
    recipe = default_recipe('two fresh')
    recipe.kitchen.modifiers = [
        Modifier(type='freshness', decay_minutes=600),
        Modifier(type='freshness', decay_minutes=1200)]
    if trending:
        recipe.kitchen.modifiers.append(
            Modifier(type='trending', growth_threshold=0.3))
    world = World(random.Random(78), recipe)
    return cook(world, recipe, 9002, pages=1, now=NOW)[0], recipe


for with_trending in (False, True):
    page, two_recipe = two_fresh_cook(with_trending)
    rows = page.kitchen_meta['fresh']
    wanted = {str(item['id']): contractmod.expected_fresh_factor(
        item, two_recipe, NOW, with_trending) for item in page.items}
    mismatched = [sid for sid, (factor, _l) in rows.items()
                  if wanted.get(sid) is not None
                  and abs(factor - wanted[sid]) > 1e-12]
    check('two freshness modifiers (trending %s): the page keeps the '
          'product of both factors (%d posts, %d differ)'
          % (with_trending, len(rows), len(mismatched)),
          rows and not mismatched)
    check('and the guard does not reject them for it (%r)'
          % page.guard['dropped'],
          not page.guard['dropped'].get('fresh_floor', 0))


# --- every recipe the import accepts cooks (the schema's property check) ----
from src.feedchef.recipe import (
    recipe_to_dict, validate_for_import)

_MUTATIONS = [
    (('kitchen', 'focus_decay'), [0, 0.5, 2, 1000]),
    (('kitchen', 'active_focus_strength'), [0, 1000]),
    (('kitchen', 'active_focus_weights'), [[], [0], [-1.0, 1e6]]),
    (('kitchen', 'active_focus_keywords'), [[], [''], ['cats', 'dogs']]),
    (('kitchen', 'active_focus_hashtags'), [[], ['a', '#b']]),
    (('pantry', 'network_reach'), [
        {'enabled': True, 'max_degrees': 0},
        {'enabled': True, 'max_degrees': 10, 'include_self': None}]),
    (('pantry', 'hashtags_include'), [[''], ['#a', 'A']]),
    (('pantry', 'hashtags_exclude'), [['x', 'x']]),
    (('pantry', 'scope'), ['list', 'local', 'federated']),
    (('diet', 'keyword_blocklist'), [[''], ['the']]),
    (('kitchen', 'modifiers'), [
        [{'type': 'freshness', 'decay_minutes': 0}],
        [{'type': 'freshness', 'decay_minutes': 1}],
        [{'type': 'sentiment_boost', 'sentiment_boost': 0}],
        [{'type': 'trending', 'growth_threshold': 0}],
        [{'type': 'heat', 'percentile_threshold': 100}],
        [{'type': 'heat', 'percentile_threshold': 0.5}],
        [{'type': 'diversity', 'max_per_cluster': 10 ** 9}],
        [{'type': 'similarity_cluster', 'similarity_threshold': 0,
          'cluster_strategy': 'CENTROID', 'max_per_cluster': 1}],
        [{'type': 'unheard_of', 'decay_minutes': 5}]]),
]
accepted, cooked_ok, broke = 0, 0, []
for seed in range(40):
    base = recipe_to_dict(random_recipe(random.Random(seed)))
    for pick in range(3):
        rng = random.Random(seed * 10 + pick)
        data = copy.deepcopy(base)
        for path, values in rng.sample(_MUTATIONS, 2):
            node = data
            for key in path[:-1]:
                node = node.setdefault(key, {})
            node[path[-1]] = copy.deepcopy(rng.choice(values))
        try:
            mutated = validate_for_import(data)
        except ValueError:
            continue
        accepted += 1
        try:
            cook(World(random.Random(seed), mutated), mutated, 8000 + seed,
                 pages=1, now=NOW)
            cooked_ok += 1
        except Exception as error:
            broke.append('seed %d/%d: %r' % (seed, pick, error))
check('every accepted mutation of a fuzz recipe cooks (%d of %d)%s'
      % (cooked_ok, accepted, ' -- ' + '; '.join(broke[:3]) if broke
         else ''), accepted > 20 and not broke)

# --- the heat fallback and the Hot badge, each with a stage broken on purpose

def fire_cook(patch=None):
    """One page of a Fire-heat recipe over a world of 40 posts; *patch* is
    applied to the kitchen for the cook and undone."""
    recipe = default_recipe('fire')
    recipe.kitchen.modifiers = [Modifier(type='heat',
                                         percentile_threshold=90)]
    rng = random.Random(77)
    world = World(rng, recipe)
    saved = (kitchenmod.heatmod, kitchenmod._fire)
    try:
        if patch:
            patch()
        return cook(world, recipe, 9001, pages=1, now=NOW)[0]
    finally:
        kitchenmod.heatmod, kitchenmod._fire = saved


def shim(**names):
    return SimpleNamespace(**{**vars(heatmod), **names})


honest = fire_cook()
check('Fire heat on 40 posts runs at Fire, leaves 4 and the guard is '
      'silent (%s)' % honest.kitchen_meta['heat_steps'],
      honest.kitchen_meta['heat_steps'][-1]['requested'] == 90
      and honest.kitchen_meta['heat_steps'][-1]['used'] == 90
      and len(honest.items) == 4 and not honest.guard['dropped'])
check('and the page tells the step it asked for and the step it used',
      honest.kitchen_meta['heat_steps'] == [
          {'requested': 90, 'used': 90, 'before': 40, 'after': 4,
           'judged': 40}])
skipped = fire_cook(lambda: setattr(
    kitchenmod, 'heatmod', shim(used=lambda requested, n: 75)))
check('a stage that steps below the first step that leaves 4 is caught '
      'by the guard (%r)' % skipped.guard['dropped'],
      skipped.guard['dropped'].get('heat_fallback') == 1)
needless = fire_cook(lambda: setattr(
    kitchenmod, 'heatmod', shim(used=lambda requested, n: 50)))
check('a stage that falls further than it must is caught too (%r)'
      % needless.guard['dropped'],
      needless.guard['dropped'].get('heat_fallback') == 1)
miscount = fire_cook(lambda: setattr(
    kitchenmod, 'heatmod', shim(hidden_count=lambda percent, n: 3)))
check('a cut that hides another number of posts than floor(P x n / 100) is '
      'caught (%r)' % miscount.guard['dropped'],
      miscount.guard['dropped'].get('heat_count') == 1)
rows = [{'requested': 90, 'used': 90, 'before': 40, 'after': 4}]
heat_recipe = default_recipe('rows')
heat_recipe.kitchen.modifiers = [Modifier(type='heat',
                                          percentile_threshold=90)]
check('the contract judges the rows of a page: right, a step it did not ask '
      'for, no rows, and Cool on a page too short for any cut',
      contractmod.heat_violations(heat_recipe, rows) == []
      and contractmod.heat_violations(
          heat_recipe, [{**rows[0], 'requested': 75}]) == ['heat_fallback']
      and contractmod.heat_violations(heat_recipe, []) == ['heat_fallback']
      and contractmod.heat_violations(heat_recipe, [
          {'requested': 90, 'used': 0, 'before': 3, 'after': 3}]) == []
      and contractmod.heat_violations(heat_recipe, None) == [])
check('a Custom percent steps to the next lower standard step',
      heatmod.candidates(60) == [60, 50, 0]
      and heatmod.candidates(95) == [95, 90, 75, 50, 0]
      and heatmod.candidates(90) == [90, 75, 50, 0]
      and heatmod.candidates(0) == [0] and heatmod.used(60, 10) == 60
      and heatmod.used(60, 11) == 60)

# --- a recomposition's cut judges the unprotected posts only (D6, WP1) ----

cut_page = [{'id': str(i),
             'created_at': (NOW - timedelta(minutes=i)).isoformat(),
             'account': {'id': 'a%d' % i}, 'content': '<p>x</p>',
             'spoiler_text': '', 'tags': [], 'media_attachments': []}
            for i in range(40)]
cut_protected = frozenset(str(i) for i in range(10))
cut_scores = {str(i): 0.0 for i in range(10)}
cut_scores.update({str(i): 10000.0 for i in range(10, 40)})
cut_mod = Modifier(type='heat', percentile_threshold=75)
cut_kept = kitchenmod.apply_heat(cut_page, cut_scores, cut_mod,
                                 protected_ids=cut_protected)
cut_ids = {str(item['id']) for item in cut_kept}
check('a recomposition cut judges the 30 new posts only: 22 of them go, '
      'the 8 newest new posts and all 10 protected stay',
      len(cut_kept) == 18 and cut_protected <= cut_ids
      and cut_ids - cut_protected == {str(i) for i in range(10, 18)})
check('the same page without protection is cut over all 40 as before',
      {str(item['id']) for item in kitchenmod.apply_heat(
          cut_page, cut_scores, cut_mod)}
      == {str(i) for i in range(10, 20)})
check('a page that is all protected hides nothing',
      [str(item['id']) for item in kitchenmod.apply_heat(
          cut_page, cut_scores, cut_mod,
          protected_ids=frozenset(str(i) for i in range(40)))]
      == [str(i) for i in range(40)])

def judged_row(**fields):
    """A heat row of *fields* over the 40-post page: judged 30, 8 of
    them left after the cut."""
    return {'requested': 75, 'used': 75, 'before': 40, 'after': 18,
            'judged': 30, **fields}


judged_recipe = default_recipe('judged')
judged_recipe.kitchen.modifiers = [Modifier(type='heat',
                                            percentile_threshold=75)]
check('a judged row is judged on the 30 unprotected posts it names',
      contractmod.heat_violations(judged_recipe, [judged_row()],
                                  protected=cut_protected) == [])
for label, fields, wanted in (
        ('claiming the old all-posts count', {'after': 10},
         ['heat_count']),
        ('hiding another number of the judged posts', {'after': 19},
         ['heat_count']),
        ('claiming a spared count', {'protected_kept': 8},
         ['heat_count']),
        ('cut at another step', {'used': 50},
         ['heat_fallback', 'heat_count']),
        ('naming a count that is not of the page', {'judged': 50},
         ['heat_count'])):
    check('a judged row %s is caught' % label,
          contractmod.heat_violations(judged_recipe, [judged_row(**fields)],
                                      protected=cut_protected) == wanted)
check('an ordinary page must have judged the whole page it records',
      contractmod.heat_violations(
          judged_recipe, [judged_row(judged=30)]) == ['heat_count']
      and contractmod.heat_violations(
          judged_recipe, [judged_row(judged=40, after=10)]) == [])
check('a judged count that implies more protected posts than the '
      'recomposition protects is caught',
      contractmod.heat_violations(
          judged_recipe, [judged_row(judged=30)],
          protected=frozenset({'0', '1'})) == ['heat_count']
      and contractmod.heat_violations(
          judged_recipe, [judged_row(judged=38, after=12)],
          protected=frozenset({'0', '1'})) == []
      and contractmod.heat_violations(
          judged_recipe, [judged_row(judged=39, after=11)],
          protected=frozenset({'0', '1'})) == [])
check('an all-protected page judges nobody and breaks no promise',
      contractmod.heat_violations(
          judged_recipe, [judged_row(used=0, judged=0, after=40)],
          protected=frozenset(str(i) for i in range(40))) == [])
old_row = {'requested': 75, 'used': 75, 'before': 40, 'after': 18,
           'protected_kept': 8}
check('an old row keeps its own rule: the spared count adds up to the '
      'all-posts cut, and an ordinary page may claim none',
      contractmod.heat_violations(
          judged_recipe, [dict(old_row)],
          protected=cut_protected) == []
      and contractmod.heat_violations(
          judged_recipe, [dict(old_row, protected_kept=9)],
          protected=cut_protected) == ['heat_count']
      and contractmod.heat_violations(
          judged_recipe, [dict(old_row)]) == ['heat_count'])
real_fire = kitchenmod._fire
extra = fire_cook(lambda: setattr(
    kitchenmod, '_fire', lambda ordered, scores: {
        **real_fire(ordered, scores),
        'ids': [str(i['id']) for i in ordered]}))
check('a Popular badge on a post that is not above the 90th percentile is '
      'caught and the post dropped (%r)' % extra.guard['dropped'],
      extra.guard['dropped'].get('fire_badge', 0) >= 1
      and len(extra.items) < len(honest.items))
none = fire_cook(lambda: setattr(
    kitchenmod, '_fire', lambda ordered, scores: {
        **real_fire(ordered, scores), 'ids': []}))
check('and so is the lack of one on a post above it (%r)'
      % none.guard['dropped'], none.guard['dropped'].get('fire_badge', 0) >= 1)
lying = fire_cook(lambda: setattr(
    kitchenmod, '_fire', lambda ordered, scores: {
        **real_fire(ordered, scores), 'threshold': -1.0}))
check('a threshold that is not the 90th percentile of the page is caught '
      '(%r)' % lying.guard['dropped'],
      lying.guard['dropped'].get('fire_badge', 0) >= 1)
check('the honest page flags %d of %d posts, from its own threshold'
      % (len(honest.kitchen_meta['fire']['ids']), len(honest.items)),
      honest.kitchen_meta['fire']['threshold'] == heatmod.fire_threshold(
          honest.kitchen_meta['fire']['scores']))
# The guard dropping a post later does not move the threshold: the badge
# of the posts that stay is judged against the kitchen's page.
dropping = fire_cook(lambda: setattr(
    kitchenmod, '_fire', lambda ordered, scores: real_fire(ordered, scores)))
check('a page whose scores are all equal gives no badge',
      heatmod.fire_threshold([3.0] * 10) is None
      and kitchenmod._fire(
          [{'id': '1'}, {'id': '2'}], {'1': 2.0, '2': 2.0})['ids'] == [])

sys.exit(1 if failures or problems else 0)
