# SPDX-License-Identifier: GPL-3.0-or-later
"""The Feed Chef feature benchmark: what a reader gets, on known worlds.

Autoresearch harness (see ``bench/feedchef_autoresearch.sh``). The
unit of work is the project's own outcome harness: the same 12 seeded
synthetic worlds and the same fixed recipe configurations that
``bench/feedchef_audit.py outcome`` and the committed outcome gate
(``feedchefaudit/outcomegate.py``, ``outcome-baseline.json``) use,
cooked through the real engine (``fuzz.cook``: pantry, diet, kitchen,
audit off, no log files).

The primary figure is ``ndcg10_full``: nDCG@10 of the ``full`` recipe's
shown order against the ideal order of the same pantry page, measured by
the engagement score this world defines as ground truth
(``kitchen.base_score``: favourites + 2.5 boosts + 1.5 replies). It is
bounded in [0, 1], so a run is comparable across engine changes, and it
is order-sensitive and set-sensitive: a recipe gains by both keeping the
page's strongest posts and placing them early. Raw DCG instead rises
with the shown count, and ``top10_engagement`` ignores everything after
the first ten; the gate's own table is reported beside it.

Secondary figures are the same outcome for the other pantry
configurations (``ndcg10_mean`` over them, plus the ones with room to
move), the ``full`` row's gate columns, and the engine's CPU time per
cook (median over every cook in the run).

Everything is deterministic: fixed seeds, a pinned clock (``fuzz.NOW``),
no network, no display, no home-folder writes (the caller points XDG at
a temporary directory), and ``PYTHONHASHSEED=0``.

Prints one JSON line. ``--json PATH`` also writes it. ``--baseline``
compares the shared columns with the committed outcome baseline and
reports drift on stderr (the gate itself is ``meson test -C build
'feedchef outcome gate'``); drift is expected while a ranking change is
being measured, so it never changes the exit code.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for path in (ROOT, HERE):
    if path not in sys.path:
        sys.path.insert(0, path)

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

from feedchefaudit import fuzz, outcomeeval, outcomegate
from src.feedchef import auditconst, kitchen as kitchenmod
from src.feedchef.recipe import default_recipe
from src.feedchef.textutil import content_of, parse_created_at

SEEDS = 12
K = 10
# The gate's tolerances for the columns both harnesses share. A ranking
# change under measurement is expected to drift, so the bench only
# reports it; ``feedchef outcome gate`` is the test that fails.
TOLERANCE = {
    'shown': 0.0,
    'top10_engagement': 0.05,
    'recall_top_decile': 0.002,
    'author_diversity': 0.002,
    'fresh_share': 0.002,
}
# ``topic-coffee`` shows statuses from the hashtag and focus pools, not
# only the pantry page the ideal is computed over, so its nDCG would
# compare two different universes. Its gate columns are still reported
# by the project's own ``outcome`` command; it stays out of this mean.
NDCG_CONFIGS = tuple(name for name, _make in outcomeeval.CONFIGS
                     if name != 'topic-coffee')


def _dcg(gains) -> float:
    return sum(gain / math.log2(index + 2)
               for index, gain in enumerate(gains))


def _fresh(status) -> bool:
    created = parse_created_at(content_of(status).get('created_at'))
    return (created is not None
            and (fuzz.NOW - created).total_seconds() < 3600)


def _row(pantry, ideal_dcg, shown) -> dict[str, float]:
    """One configuration's outcome on one world. The counters match
    ``feedchefaudit.outcomeeval._metrics`` so the shared columns can be
    compared with the committed gate baseline; ``ndcg10`` is this
    harness's own figure."""
    shown_ids = [str(status.get('id') or '') for status in shown]
    pantry_ids = {str(status.get('id') or '') for status in pantry}
    ranked = sorted(pantry, key=kitchenmod.base_score, reverse=True)
    top = {str(status.get('id'))
           for status in ranked[:max(1, len(ranked) // 10)]}
    head = shown[:K]
    gains = [kitchenmod.base_score(status) for status in head]
    authors = {str((status.get('reblog') or status).get('account', {})
                   .get('id') or '') for status in shown}
    in_pantry = [sid for sid in shown_ids if sid in pantry_ids]
    return {
        'shown': float(len(shown)),
        'ndcg10': _dcg(gains) / ideal_dcg if ideal_dcg > 0 else 0.0,
        'top10_engagement': statistics.mean(gains) if gains else 0.0,
        'recall_top_decile': (
            len(top & set(in_pantry)) / len(top) if top else 0.0),
        'author_diversity': len(authors) / len(shown) if shown else 0.0,
        'fresh_share': (sum(1 for status in shown if _fresh(status))
                        / len(shown) if shown else 0.0),
    }


def run(seeds: int = SEEDS) -> dict:
    configs, skipped = outcomeeval._configs()
    rows = {name: [] for name, _make in configs}
    cooks = 0
    cook_cpu = 0.0
    for seed in range(seeds):
        world = fuzz.World(random.Random(9100 + seed),
                           default_recipe('outcome'))
        ideal_gains = [kitchenmod.base_score(status) for status in sorted(
            world.fetch_scope(None, 40), key=kitchenmod.base_score,
            reverse=True)[:K]]
        ideal_dcg = _dcg(ideal_gains)
        for name, make in configs:
            started = time.process_time()
            results = fuzz.cook(world, make(), 9100 + seed, pages=1,
                                count=40, audit=False, now=fuzz.NOW,
                                persist=False)
            cook_cpu += time.process_time() - started
            cooks += 1
            shown = list(results[0].items) if results else []
            pantry = world.fetch_scope(None, 40)
            rows[name].append(_row(pantry, ideal_dcg, shown))
    means = {
        name: {key: statistics.mean(entry[key] for entry in entries)
               for key in entries[0]}
        for name, entries in rows.items()
    }
    available = [name for name in NDCG_CONFIGS if name in means]
    return {
        'seeds': seeds,
        'engine_rev': auditconst.ENGINE_REV,
        'skipped': skipped,
        'configs': means,
        'ndcg10_mean': statistics.mean(means[name]['ndcg10']
                                       for name in available),
        'cook_cpu_ms': cook_cpu * 1000.0 / cooks if cooks else 0.0,
    }


def _baseline_drift(result: dict) -> list[str]:
    """Where the shared columns differ from the committed baseline, at
    the gate's own tolerances."""
    try:
        baseline = outcomegate.load(outcomegate.DEFAULT_PATH)
    except outcomegate.GateError as error:
        return ['cannot read the baseline: %s' % error]
    drift = []
    old_rev = baseline.get('engine_rev')
    if old_rev != result['engine_rev']:
        drift.append('engine_rev: %r -> %r'
                     % (old_rev, result['engine_rev']))
    for name, expected in (baseline.get('configs') or {}).items():
        current = result['configs'].get(name)
        if current is None:
            drift.append('%s: missing (baseline has it)' % name)
            continue
        for key, tolerance in TOLERANCE.items():
            old = expected.get(key)
            new = current.get(key)
            if old is None or new is None:
                continue
            if abs(float(old) - float(new)) > tolerance:
                drift.append('%s.%s: %.6g -> %.6g'
                             % (name, key, old, new))
    return drift


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--json', dest='json_path',
                        help='write the result here as well')
    parser.add_argument('--seeds', type=int, default=SEEDS)
    parser.add_argument('--baseline', action='store_true',
                        help='report drift from the committed outcome '
                             'baseline on stderr')
    args = parser.parse_args()
    result = run(args.seeds)
    if args.baseline:
        for line in _baseline_drift(result):
            print('baseline drift: %s' % line, file=sys.stderr)
    text = json.dumps(result, sort_keys=True)
    if args.json_path:
        with open(args.json_path, 'w', encoding='utf-8') as handle:
            handle.write(text + '\n')
    print(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
