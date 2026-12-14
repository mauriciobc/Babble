# SPDX-License-Identifier: GPL-3.0-or-later
"""``outcomeeval``: does a recipe configuration change what a reader
actually gets, on worlds whose posts are known?

The contract tests prove a cook does what its recipe says (correctness).
They cannot prove the recipe was worth cooking (validity). This harness
is the validity half, at the strength the data allows: seeded synthetic
worlds from ``fuzz`` (110 posts with known authors, tags, languages,
ages and engagement counts), each cooked through the real engine under
several fixed configurations, compared on outcome metrics over the
**same** pantry page:

* ``shown`` — how many posts the configuration shows;
* ``mean_engagement`` — mean base score of the shown posts. Biased in
  favour of hiding configurations (heat raises it by construction);
  reported with that health warning attached, never alone;
* ``top10_engagement`` / ``top10_fresh_share`` — the same, over the
  first ten posts **in shown order**: a reader meets the top of the
  page first, so an ordering configuration (chronological vs score vs
  freshness) is only visible here, never in set metrics;
* ``recall_top_decile`` — of the pantry page's top-decile posts by
  engagement (the objective popularity frontier this synthetic world
  defines), the share the configuration actually shows, over the
  matched pantry universe (posts fetched from outside the pantry, as
  a topic configuration also shows, do not enter it). Unbiased
  between hiding and showing configurations;
* ``dcg`` / ``mean_top_rank`` — discounted engagement in shown order
  and the mean shown position of the top-decile posts: the
  rank-sensitive pair that sees ordering effects inside the top 10
  (a fade that only reorders the same ten posts is invisible to set
  metrics, visible here);
* ``fresh_share`` — share of shown posts under an hour old;
* ``author_diversity`` — distinct shown authors (the booster for a
  boost) per shown post;
* ``tag_precision`` — for the topic configuration, the share of shown
  posts carrying the included hashtag.

What this cannot prove: that engagement is what a reader values, or
that synthetic counts resemble a real timeline's. It proves the
direction and size of each modifier's effect on known ground truth,
which is what the inherited constants (freshness decay, heat steps,
trending threshold) needed and never had. Numbers only: no post id,
handle or text is printed.
"""

from __future__ import annotations

import random
import statistics

from feedchefaudit import fuzz
from src.feedchef import kitchen as kitchenmod
from src.feedchef.recipe import Modifier, default_recipe
from src.feedchef.textutil import content_of, parse_created_at


def _recipe(base_sort='score', modifiers=(), include=()):
    recipe = default_recipe('outcome')
    recipe.kitchen.base_sort = base_sort
    recipe.kitchen.modifiers = list(modifiers)
    recipe.pantry.hashtags_include = list(include)
    return recipe


CONFIGS = (
    ('chronological', lambda: _recipe('chronological')),
    ('engagement', lambda: _recipe()),
    ('freshness-6h', lambda: _recipe(modifiers=[
        Modifier(type='freshness', decay_minutes=360)])),
    ('freshness-12h', lambda: _recipe(modifiers=[
        Modifier(type='freshness', decay_minutes=720)])),
    ('freshness-24h', lambda: _recipe(modifiers=[
        Modifier(type='freshness', decay_minutes=1440)])),
    ('heat-50', lambda: _recipe(modifiers=[
        Modifier(type='heat', percentile_threshold=50)])),
    ('heat-75', lambda: _recipe(modifiers=[
        Modifier(type='heat', percentile_threshold=75)])),
    ('heat-90', lambda: _recipe(modifiers=[
        Modifier(type='heat', percentile_threshold=90)])),
    ('trending', lambda: _recipe(modifiers=[
        Modifier(type='trending', growth_threshold=0.3)])),
    ('sentiment', lambda: _recipe(modifiers=[
        Modifier(type='sentiment_boost', sentiment_boost=0.5)])),
    ('cluster', lambda: _recipe(modifiers=[
        Modifier(type='similarity_cluster', max_per_cluster=2,
                 cluster_strategy='best_score')])),
    ('full', lambda: _recipe(modifiers=[
        Modifier(type='freshness', decay_minutes=360),
        Modifier(type='trending', growth_threshold=0.3),
        Modifier(type='sentiment_boost', sentiment_boost=0.5),
        Modifier(type='diversity', max_per_cluster=3,
                 diversity_dimensions=['author'])])),
    ('topic-coffee', lambda: _recipe(include=['coffee'])),
)


def _metrics(world, shown):
    pantry = world.fetch_scope(None, 40)
    pantry_ids = {str(s.get('id') or '') for s in pantry}
    ranked = sorted(pantry, key=kitchenmod.base_score, reverse=True)
    top = {str(s.get('id')) for s in ranked[:max(1, len(ranked) // 10)]}
    shown_ids = [str(s.get('id') or '') for s in shown]
    # Matched universe: recall is measured only over the pantry page
    # every configuration was offered (a topic configuration also
    # shows hashtag-pool posts from outside it; those count in
    # coffee_share and DCG, which describe what the reader sees, but
    # must not inflate or deflate pantry recall).
    in_pantry = [sid for sid in shown_ids if sid in pantry_ids]
    ranks = [shown_ids.index(sid) + 1 for sid in top if sid in shown_ids]
    import math as _math
    dcg = sum(kitchenmod.base_score(s) / _math.log2(i + 2)
              for i, s in enumerate(shown))
    authors = {str((s.get('reblog') or s).get('account', {})
                  .get('id') or '') for s in shown}
    fresh = 0
    tagged = 0
    for status in shown:
        created = parse_created_at(content_of(status).get('created_at'))
        if created is not None and \
                (fuzz.NOW - created).total_seconds() < 3600:
            fresh += 1
        if any(str((t or {}).get('name') or '').lower() == 'coffee'
               for t in content_of(status).get('tags') or []):
            tagged += 1
    head = shown[:10]
    head_fresh = sum(
        1 for s in head
        if (lambda c: c is not None and
            (fuzz.NOW - c).total_seconds() < 3600)(
                parse_created_at(content_of(s).get('created_at'))))
    return {
        'shown': len(shown),
        'mean_engagement': statistics.mean(
            [kitchenmod.base_score(s) for s in shown]) if shown else 0.0,
        'top10_engagement': statistics.mean(
            [kitchenmod.base_score(s) for s in head]) if head else 0.0,
        'top10_fresh_share': head_fresh / len(head) if head else 0.0,
        'recall_top_decile': (
            len(top & set(in_pantry)) / len(top) if top else 0.0),
        'dcg': dcg,
        # Missing top-decile posts count just below the last shown post:
        # averaging only over found posts would flatter a configuration
        # that shows one top post first and drops the rest.
        'mean_top_rank': (statistics.mean(
            ranks + [len(shown) + 1] * (len(top) - len(ranks)))
            if top else 0.0),
        'fresh_share': fresh / len(shown) if shown else 0.0,
        'author_diversity': len(authors) / len(shown) if shown else 0.0,
        'coffee_share': tagged / len(shown) if shown else 0.0,
        'followed_share': (
            sum(1 for s in shown
                if str(content_of(s).get('account', {}).get('id') or '')
                in world.follows | {fuzz.ME}) / len(shown)
            if shown else 0.0),
    }


def _field_shape(world, rng):
    """Reshape a synthetic world toward the field aggregates measured
    from real audit logs (the maintainer's, numbers only): ~79% of
    posts have zero engagement and ~91% are under an hour old (median
    age 0.4 h), where the raw fuzz world has ~5% zero-engagement and a
    median age of a day. Ages are remapped by an exponential quantile
    (tau=25 min over the synthetic 1-3000 min range: median ~17 min,
    ~91% under an hour for plain posts; boost wrapper ages compress
    toward 0) and counts zeroed independently per post (the field's
    age↔engagement correlation is not reproduced; this scenario tests
    robustness of the constants under the field's marginals, nothing
    more — with ages this young the fade constants barely bind, which
    is itself the finding)."""
    from datetime import timedelta
    from math import log

    def shape(status):
        content = status.get('reblog') or status
        # One holder for a plain post (status *is* content there:
        # shaping both would compress its age twice).
        holders = (status,) if content is status else (status, content)
        for holder in holders:
            created = parse_created_at(holder.get('created_at'))
            if created is not None:
                age_min = (fuzz.NOW - created).total_seconds() / 60.0
                u = min(max(age_min / 3000.0, 0.0), 0.999)
                new_min = -25.0 * log(1.0 - u)
                holder['created_at'] = (
                    fuzz.NOW - timedelta(minutes=new_min)).isoformat()
        if rng.random() < 0.79:
            content['favourites_count'] = 0
            content['reblogs_count'] = 0
            content['replies_count'] = 0

    for status in world.pool + world.focus_pool:
        shape(status)
    for pool in world.tag_pool.values():
        for status in pool:
            shape(status)


# The gate compares these means. Keep the list in one place so a new
# metric is either gated deliberately or is visibly not.
METRICS = ('shown', 'mean_engagement', 'top10_engagement',
           'top10_fresh_share', 'recall_top_decile', 'dcg',
           'mean_top_rank', 'fresh_share', 'author_diversity',
           'coffee_share', 'followed_share')
HARNESS_VERSION = 1


def _configs():
    """The configurations that can run here, and the skipped names."""
    from src.feedchef import deps as _deps
    configs = CONFIGS
    skipped = []
    if _deps.unavailable_reason('numpy', 'kmedoids'):
        configs = tuple(c for c in CONFIGS if c[0] != 'cluster')
        skipped.append('cluster')
    return configs, skipped


def _collect(seeds: int = 12, field_shaped: bool = False):
    """Run every configuration over the seeded worlds and return the
    per-configuration rows plus the skipped configuration names."""
    configs, skipped = _configs()
    totals = {name: [] for name, _make in configs}
    for seed in range(seeds):
        world = fuzz.World(random.Random(9100 + seed),
                           default_recipe('outcome'))
        if field_shaped:
            _field_shape(world, random.Random(555000 + seed))
        for name, make in configs:
            results = fuzz.cook(world, make(), 9100 + seed, pages=1,
                                count=40, audit=False, now=fuzz.NOW,
                                persist=False)
            shown = list(results[0].items) if results else []
            totals[name].append(_metrics(world, shown))
    return totals, skipped


def snapshot(seeds: int = 12, field_shaped: bool = False) -> dict:
    """The gate's committed form: means per configuration, the engine
    revision and the harness identity. No post id, handle or text."""
    totals, skipped = _collect(seeds, field_shaped)
    configs = {}
    for name, rows in totals.items():
        configs[name] = {
            'shown': statistics.mean(r['shown'] for r in rows),
            'top10_engagement_sd': (
                statistics.pstdev([r['top10_engagement'] for r in rows])
                if len(rows) > 1 else 0.0),
        }
        for key in METRICS:
            if key == 'shown':
                continue
            configs[name][key] = statistics.mean(r[key] for r in rows)
    from src.feedchef import auditconst
    return {
        'format': HARNESS_VERSION,
        'engine_rev': auditconst.ENGINE_REV,
        'seeds': seeds,
        'field_shaped': bool(field_shaped),
        'skipped': skipped,
        'configs': configs,
    }


def run(seeds: int = 12, field_shaped: bool = False) -> int:
    """Cook each configuration over *seeds* worlds and print the means
    (with the top-10 engagement spread across seeds)."""
    totals, skipped = _collect(seeds, field_shaped)
    if skipped:
        print('outcomeeval: %s unavailable here; %s skipped\n'
              % ('/'.join(skipped), ', '.join(skipped)))
    print('outcomeeval%s: %d synthetic worlds of 110 posts, one 40-post '
          'pantry page each, real engine\n' % (
              ' (field-shaped marginals)' if field_shaped else '', seeds))
    print('%-16s %6s %9s %8s %9s %8s %8s %8s %8s %8s' % (
        'configuration', 'shown', 'top10Eng', 'sd', 'meanEng',
        'recTop10', 'DCG', 'topRank', 'top10Fr', 'authors'))
    for name, rows in totals.items():
        def mean(key, rows=rows):
            return statistics.mean(r[key] for r in rows)
        print('%-16s %6.1f %9.2f %8.2f %9.2f %8.3f %8.1f %8.2f %8.3f %8.3f' % (
            name, mean('shown'), mean('top10_engagement'),
            statistics.pstdev([r['top10_engagement'] for r in rows])
            if len(rows) > 1 else 0.0,
            mean('mean_engagement'), mean('recall_top_decile'),
            mean('dcg'), mean('mean_top_rank'),
            mean('top10_fresh_share'), mean('author_diversity')))
    if 'heat-90' in totals and 'heat-75' in totals:
        def _mean(rows, key):
            return statistics.mean(r[key] for r in rows)
        if _mean(totals['heat-90'], 'shown') == _mean(
                totals['heat-75'], 'shown'):
            print('heat-90 steps down to heat-75 at this page size '
                  '(at least 4 posts must remain), so the two rows match')
    print('\nmeanEng is biased toward hiding configurations (heat '
          'raises it by construction); DCG is an unnormalised sum and '
          'penalises hiding configurations the other way; matched-'
          'universe recTop10 is the unbiased column. Synthetic counts '
          'are not a real timeline\'s.')
    return 0
