# SPDX-License-Identifier: GPL-3.0-or-later
"""``field``: counterfactual orderings over the posts in real audit logs.

The synthetic outcome harness (``outcomeeval``) proves modifier effects
on a world whose joint distribution is invented. This is the same
question on posts a real cook actually gathered: for each retained
audit record (the reader's own logs, numbers only — no post text,
handle or id is ever printed), the pantry posts' recorded counts and
dates are re-ordered under chronological, engagement, a decay sweep
(6 h / 12 h / 24 h / 48 h, each with and without the 0.2 floor) and
heat-on-engagement, and the top-10 engagement (overall and within the
30-360 min age band, where the age↔engagement confound is partly
controlled), top-decile recall and freshness are averaged over pages
with their spread. Pages are also stratified by whether the cook used
a time window, and the deduplicated post union (content id + created
date) is reported with its effective size: window emissions re-cook
the same posts, so post-rows overstate the independent sample.

Read the caveats before quoting it: the logs are one user's (the
maintainer's development machine), retained only as far as the
20-cooks-per-recipe rotation reaches, and engagement accumulates
with age — older posts have had more time to collect it, which
flatters every non-chronological ordering (the age-banded column is
the partial control). It corroborates the direction and rough size
of the constants' effects on real posts; it does not establish
reader value.

Usage: ``feedchef_audit.py field`` (the app's own log folder).
"""

from __future__ import annotations

import glob
import json
import os
import statistics
from datetime import datetime, timezone


def _parse(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _load_records(root):
    records = []
    for path in glob.glob(os.path.join(root, '**', '*.json'),
                          recursive=True):
        if 'sidecar' in path:
            continue
        try:
            with open(path, encoding='utf-8') as handle:
                payload = json.load(handle)
        except Exception:
            continue
        record = payload.get('audit') if isinstance(payload, dict) else None
        if record is None or not record.get('posts'):
            continue
        if (record.get('outcome') or {}).get('status') \
                not in ('ok', 'shown'):
            continue
        if (record.get('summary') or {}).get('raw_fetched', 0) >= 20:
            records.append(record)
    return records


def _base(facts):
    return ((facts.get('fav') or 0) * 1.0 + (facts.get('reblog') or 0) * 2.5
            + (facts.get('reply') or 0) * 1.5)


def _factor(age_min, decay, floor=0.0):
    if age_min is None or age_min < 0:
        return 1.0
    return max(floor, min(1.0, 1.0 - age_min / decay))


def _by_fade(posts, decay, floor=0.0):
    return sorted(posts, key=lambda p: (
        p['base'] * _factor(p['age'], decay, floor),
        p['created'] or p['min']), reverse=True)


def _configs():
    configs = {
        'chronological': lambda ps: sorted(
            ps, key=lambda p: p['created'] or p['min'], reverse=True),
        'engagement': lambda ps: sorted(
            ps, key=lambda p: (p['base'], p['created'] or p['min']),
            reverse=True),
    }
    for decay in (360, 720, 1440, 2880):
        configs['fresh%d' % decay] = (
            lambda ps, d=decay: _by_fade(ps, d))
        configs['fresh%d+floor' % decay] = (
            lambda ps, d=decay: _by_fade(ps, d, 0.2))
    return configs


def _page_metrics(posts, ordered, top):
    head = ordered[:10]
    band = [p for p in ordered
            if p['age'] is not None and 30 <= p['age'] <= 360][:10]
    return {
        'top10_eng': statistics.mean(p['base'] for p in head) if head else 0.0,
        'band_top10_eng': statistics.mean(p['base'] for p in band)
        if band else 0.0,
        'top10_fresh': sum(
            1 for p in head
            if p['age'] is not None and p['age'] < 60) / len(head)
        if head else 0.0,
        'recall': len(top & {p['id'] for p in ordered}) / len(top)
        if top else 0.0,
        'shown': len(ordered),
    }


def _print_table(title, results):
    print(title)
    print('%-24s %6s %16s %10s %8s %9s %9s' % (
        'configuration', 'shown', 'top10Eng (mean±sd)', 'bandEng',
        'recTop10', 'top10Fr', 'ΔengMed'))
    engagement = results.get('engagement') or []
    for name, rows in results.items():
        if not rows:
            continue

        def mean(key, rows=rows):
            return statistics.mean(r[key] for r in rows)

        def sd(key, rows=rows):
            return statistics.pstdev([r[key] for r in rows]) \
                if len(rows) > 1 else 0.0

        # Paired per-page difference vs engagement (same pages, same
        # order): the median is far tighter than the marginal SDs,
        # which are dominated by a few viral posts.
        paired = [r['top10_eng'] - e['top10_eng']
                  for r, e in zip(rows, engagement, strict=False)]
        delta = statistics.median(paired) if paired else 0.0
        print('%-24s %6.1f %7.2f ±%-7.2f %10.2f %8.3f %9.3f %9.2f' % (
            name, mean('shown'), mean('top10_eng'), sd('top10_eng'),
            mean('band_top10_eng'), mean('recall'),
            mean('top10_fresh'), delta))


def run(root=None) -> int:
    """Aggregate the counterfactuals over the retained logs and print
    number-only summaries."""
    root = root or os.path.expanduser(
        '~/.local/state/babble/feed_chef_logs')
    records = _load_records(root)
    print('fieldcounter: %d real pages analysed (numbers only)'
          % len(records))
    if not records:
        print('no retained audit logs with at least 20 raw posts')
        return 0
    configs = _configs()
    names = list(configs) + ['heat75-on-engagement']
    # Per-page results overall and per stratum; the deduplicated union
    # across pages (content id + created date) with its own ordering.
    overall = {name: [] for name in names}
    strata = {'window': {name: [] for name in names},
              'non-window': {name: [] for name in names}}
    stratum_cooks = {'window': set(), 'non-window': set()}
    union = {}
    ages = []
    smallest = datetime.min.replace(tzinfo=timezone.utc)
    cooks = set()
    for record in records:
        now = _parse(((record.get('clock') or {}).get('now_utc')))
        if now is None:
            continue
        cooks.add(str(record.get('cook_id') or ''))
        posts = []
        for entry in record.get('posts') or []:
            facts = entry.get('facts') or {}
            created = _parse(facts.get('created_c'))
            age = (now - created).total_seconds() / 60.0 if created \
                else None
            if age is not None:
                ages.append(age / 60.0)
            post = {'id': entry.get('id'), 'base': _base(facts),
                    'created': created, 'age': age, 'min': smallest,
                    'author': facts.get('booster_id')
                    or facts.get('author_id')}
            posts.append(post)
            key = (str(entry.get('cid') or entry.get('id') or ''),
                   str(facts.get('created_c') or ''))
            union.setdefault(key, post)
        if len(posts) < 20:
            continue
        window = record.get('window') or {}
        stratum = 'window' if window.get('time_window_hours') \
            else 'non-window'
        stratum_cooks[stratum].add(str(record.get('cook_id') or ''))
        top = {p['id'] for p in sorted(
            posts, key=lambda p: p['base'], reverse=True)
            [:max(1, len(posts) // 10)]}
        ordered = {name: fn(posts) for name, fn in configs.items()}
        by_engagement = ordered['engagement']
        keep = len(by_engagement) - int(75 * len(by_engagement) / 100)
        ordered['heat75-on-engagement'] = by_engagement[:keep]
        for name, rows in ordered.items():
            metrics = _page_metrics(posts, rows, top)
            overall[name].append(metrics)
            strata[stratum][name].append(metrics)
    unique = list(union.values())
    print('pages=%d cooks=%d post-rows=%d unique-posts=%d (deduped by '
          'content id + created); window pages=%d (%d cooks), '
          'non-window pages=%d (%d cooks)'
          % (len(records), len(cooks), len(ages), len(unique),
             len(strata['window']['engagement']),
             len(stratum_cooks['window']),
             len(strata['non-window']['engagement']),
             len(stratum_cooks['non-window'])))
    if not strata['non-window']['engagement']:
        print('no non-window pages in the retained logs: the '
              'non-window regime is covered only by outcomeeval')
    _print_table('all pages:', overall)
    for stratum in ('window', 'non-window'):
        rows = strata[stratum]['engagement']
        if rows:
            _print_table('%s pages (%d):' % (stratum, len(rows)),
                         {k: strata[stratum][k]
                          for k in ('chronological', 'engagement',
                                    'fresh360', 'fresh720',
                                    'fresh1440', 'fresh2880',
                                    'fresh720+floor', 'fresh1440+floor',
                                    'heat75-on-engagement')})
    if unique:
        top_u = {p['id'] for p in sorted(
            unique, key=lambda p: p['base'], reverse=True)
            [:max(1, len(unique) // 10)]}
        union_ordered = {name: fn(unique) for name, fn in configs.items()}
        by_engagement = union_ordered['engagement']
        keep = len(by_engagement) - int(75 * len(by_engagement) / 100)
        union_ordered['heat75-on-engagement'] = by_engagement[:keep]
        print('deduplicated union (%d posts, one ordering each, no '
              'spread):' % len(unique))
        for name, rows in union_ordered.items():
            metrics = _page_metrics(unique, rows, top_u)
            print('%-24s %6d %10.2f %10.2f %8.3f' % (
                name, metrics['shown'], metrics['top10_eng'],
                metrics['band_top10_eng'], metrics['recall']))
    if ages:
        ages.sort()
        print('post age hours (all rows): n=%d median=%.1f p25=%.1f '
              'p75=%.1f share>6h=%.3f share>24h=%.3f' % (
                  len(ages), ages[len(ages) // 2], ages[len(ages) // 4],
                  ages[3 * len(ages) // 4],
                  sum(1 for a in ages if a > 6) / len(ages),
                  sum(1 for a in ages if a > 24) / len(ages)))
    print('one user\'s retained logs; engagement accumulates with age '
          '(bandEng controls for it only within 30-360 min).')
    return 0
