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
  defines), the share the configuration actually shows. Unbiased
  between hiding and showing configurations;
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
    ('freshness-24h', lambda: _recipe(modifiers=[
        Modifier(type='freshness', decay_minutes=1440)])),
    ('heat-75', lambda: _recipe(modifiers=[
        Modifier(type='heat', percentile_threshold=75)])),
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
    ranked = sorted(pantry, key=kitchenmod.base_score, reverse=True)
    top = {str(s.get('id')) for s in ranked[:max(1, len(ranked) // 10)]}
    shown_ids = [str(s.get('id') or '') for s in shown]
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
            len(top & set(shown_ids)) / len(top) if top else 0.0),
        'fresh_share': fresh / len(shown) if shown else 0.0,
        'author_diversity': len(authors) / len(shown) if shown else 0.0,
        'coffee_share': tagged / len(shown) if shown else 0.0,
        'followed_share': (
            sum(1 for s in shown
                if str(content_of(s).get('account', {}).get('id') or '')
                in world.follows | {fuzz.ME}) / len(shown)
            if shown else 0.0),
    }


def run(seeds: int = 12) -> int:
    """Cook each configuration over *seeds* worlds and print the means."""
    totals = {name: [] for name, _make in CONFIGS}
    for seed in range(seeds):
        world = fuzz.World(random.Random(9100 + seed),
                           default_recipe('outcome'))
        for name, make in CONFIGS:
            results = fuzz.cook(world, make(), 9100 + seed, pages=1,
                                count=40, audit=False, now=fuzz.NOW)
            shown = list(results[0].items) if results else []
            totals[name].append(_metrics(world, shown))
    print('outcomeeval: %d synthetic worlds of 110 posts, one 40-post '
          'pantry page each, real engine\n' % seeds)
    print('%-16s %6s %9s %9s %8s %8s %8s %8s' % (
        'configuration', 'shown', 'top10Eng', 'meanEng', 'recTop10',
        'top10Fr', 'authors', 'coffee%'))
    for name, rows in totals.items():
        def mean(key, rows=rows):
            return statistics.mean(r[key] for r in rows)
        print('%-16s %6.1f %9.2f %9.2f %8.3f %8.3f %8.3f %8.3f' % (
            name, mean('shown'), mean('top10_engagement'),
            mean('mean_engagement'), mean('recall_top_decile'),
            mean('top10_fresh_share'), mean('author_diversity'),
            mean('coffee_share')))
    print('\nmeanEng is biased toward hiding configurations (heat '
          'raises it by construction);\nrecTop10 is not. Synthetic '
          'counts are not a real timeline\'s.')
    return 0
