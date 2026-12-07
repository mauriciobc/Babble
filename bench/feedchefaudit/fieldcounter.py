# SPDX-License-Identifier: GPL-3.0-or-later
"""``field``: counterfactual orderings over the posts in real audit logs.

The synthetic outcome harness (``outcomeeval``) proves modifier effects
on a world whose joint distribution is invented. This is the same
question on posts a real cook actually gathered: for each retained
audit record (the reader's own logs, numbers only — no post text,
handle or id is ever printed), the pantry posts' recorded counts and
dates are re-ordered under chronological, engagement, 6 h fade, 24 h
fade and 24 h fade with the 0.2 floor, and the top-10 engagement,
top-decile recall and freshness of the result are averaged over pages.

Read the caveats before quoting it: the logs are one user's (the
maintainer's development machine), retained only as far as the
20-cooks-per-recipe rotation reaches, window emissions re-cook the
same posts so pages are not independent, and engagement accumulates
with age — older posts have had more time to collect it, which
flatters every non-chronological ordering. It corroborates the
direction and rough size of the constants' effects on real posts; it
does not establish reader value.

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


def run(root=None) -> int:
    """Aggregate the counterfactuals over the retained logs and print
    number-only summaries."""
    root = root or os.path.expanduser(
        '~/.local/state/babble/feed_chef_logs')
    records = _load_records(root)
    print('fieldcounter: %d real pages analysed (numbers only)' % len(records))
    if not records:
        print('no retained audit logs with at least 20 raw posts')
        return 0
    configs = {
        'chronological': lambda ps: sorted(
            ps, key=lambda p: p['created'] or p['min'], reverse=True),
        'engagement': lambda ps: sorted(
            ps, key=lambda p: (p['base'], p['created'] or p['min']),
            reverse=True),
        'fresh360': lambda ps: _by_fade(ps, 360),
        'fresh1440': lambda ps: _by_fade(ps, 1440),
        'fresh1440+floor': lambda ps: _by_fade(ps, 1440, 0.2),
    }
    results = {name: [] for name in configs}
    results['heat75-on-engagement'] = []
    ages = []
    smallest = datetime.min.replace(tzinfo=timezone.utc)
    for record in records:
        now = _parse(((record.get('clock') or {}).get('now_utc')))
        if now is None:
            continue
        posts = []
        for entry in record.get('posts') or []:
            facts = entry.get('facts') or {}
            created = _parse(facts.get('created_c'))
            age = (now - created).total_seconds() / 60.0 if created \
                else None
            if age is not None:
                ages.append(age / 60.0)
            posts.append({'id': entry.get('id'), 'base': _base(facts),
                          'created': created, 'age': age, 'min': smallest,
                          'author': facts.get('booster_id')
                          or facts.get('author_id')})
        if len(posts) < 20:
            continue
        top = {p['id'] for p in sorted(
            posts, key=lambda p: p['base'], reverse=True)
            [:max(1, len(posts) // 10)]}
        ordered = {name: fn(posts) for name, fn in configs.items()}
        by_engagement = ordered['engagement']
        keep = len(by_engagement) - int(75 * len(by_engagement) / 100)
        ordered['heat75-on-engagement'] = by_engagement[:keep]
        for name, rows in ordered.items():
            head = rows[:10]
            results[name].append({
                'top10_eng': statistics.mean(p['base'] for p in head)
                if head else 0.0,
                'top10_fresh': sum(
                    1 for p in head
                    if p['age'] is not None and p['age'] < 60) / len(head)
                if head else 0.0,
                'recall': len(top & {p['id'] for p in rows}) / len(top)
                if top else 0.0,
                'shown': len(rows),
                'authors': len({p['author'] for p in rows}) / len(rows)
                if rows else 0.0,
            })
    print('%-24s %6s %10s %8s %8s %8s' % (
        'configuration', 'shown', 'top10Eng', 'recTop10', 'top10Fr',
        'authors'))
    for name, rows in results.items():
        if not rows:
            continue

        def mean(key, rows=rows):
            return statistics.mean(r[key] for r in rows)
        print('%-24s %6.1f %10.2f %8.3f %8.3f %8.3f' % (
            name, mean('shown'), mean('top10_eng'), mean('recall'),
            mean('top10_fresh'), mean('authors')))
    if ages:
        ages.sort()
        print('post age hours: n=%d median=%.1f p25=%.1f p75=%.1f '
              'share>6h=%.3f share>24h=%.3f' % (
                  len(ages), ages[len(ages) // 2], ages[len(ages) // 4],
                  ages[3 * len(ages) // 4],
                  sum(1 for a in ages if a > 6) / len(ages),
                  sum(1 for a in ages if a > 24) / len(ages)))
    print('one user\'s retained logs; window emissions are not '
          'independent pages; engagement accumulates with age.')
    return 0
