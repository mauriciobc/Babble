#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read a Feed Chef pulse journal and print what the adaptive-baseline
gate needs (``Docs/feed-chef-pulse-plan.md``). Standard library only;
nothing here is installed.

    python3 bench/feedchef_pulse.py PULSE.jsonl [--recipe ID]

The journal is ``pulse-g<N>.jsonl`` in the account's audit-log folder
(``~/.local/state/babble/feed_chef_logs/acct-*/``). Per recipe it prints:

1. coverage: samples per hour of day and per mode, the gaps between
   samples, the days and waking hours seen, and whether the gate can be
   read yet (7 days, 5 samples in every waking hour);
2. arrival by hour, from recompositions only: new scope posts per hour
   since the previous sample (a first page resets it; truncated deltas are
   left out), and the arrival ages of the new posts;
3. hot share per mode (local, server tag, server status; never mixed);
4. threshold headroom: the heat that would make 5% of a page hot, by hour,
   its p90/p10 across hours, and how often the recipe's theta is more than
   1.5x away from it;
5. the v1 surge/lull rule (ratio >= 3 or <= 1/3 against a 24 h EMA);
6. topic bursts at the observed cadence for the v2.1 rule and for v1's.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from datetime import datetime

FIRST, RECOMPOSE = 'first', 'recompose'
HOUR_S = 3600.0


def load(path: str) -> list[dict]:
    rows = []
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get('v') == 1 and 't' in row:
                rows.append(row)
    rows.sort(key=lambda row: row['t'])
    return rows


def pct(values, q):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    return values[min(len(values) - 1,
                      max(0, math.ceil(q * len(values)) - 1))]


def fmt(value, digits=2):
    if value is None:
        return '-'
    return ('%.' + str(digits) + 'f') % value


def day_of(row) -> str:
    return datetime.fromtimestamp(row['t']).strftime('%Y-%m-%d')


# --- 1. coverage --------------------------------------------------------------

def coverage(rows) -> dict:
    by_hour = defaultdict(lambda: defaultdict(int))
    days_by_hour = defaultdict(set)
    for row in rows:
        by_hour[row['hour']][row['mode']] += 1
        days_by_hour[row['hour']].add(day_of(row))
    gaps = [(b['t'] - a['t']) / 60.0 for a, b in zip(rows, rows[1:], strict=False)]
    waking = sorted(hour for hour, days in days_by_hour.items()
                    if len(days) >= 3)
    days = {day_of(row) for row in rows}
    thin = [hour for hour in waking
            if sum(by_hour[hour].values()) < 5]
    print('1. Coverage')
    for hour in range(24):
        if hour in by_hour:
            counts = by_hour[hour]
            print('   %02dh  first %3d  recompose %3d  days %d'
                  % (hour, counts[FIRST], counts[RECOMPOSE],
                     len(days_by_hour[hour])))
    print('   gaps (min): p50 %s  p90 %s  max %s'
          % (fmt(pct(gaps, .5), 0), fmt(pct(gaps, .9), 0),
             fmt(max(gaps) if gaps else None, 0)))
    ready = len(days) >= 7 and bool(waking) and not thin
    print('   days %d, waking hours %s, gate readable: %s%s'
          % (len(days), waking, 'yes' if ready else 'no',
             '' if not thin else ' (under 5 samples: %s)' % thin))
    return {'ready': ready, 'waking': waking}


# --- 2. arrival ---------------------------------------------------------------

def arrival(rows) -> None:
    rates = defaultdict(list)
    arr = defaultdict(list)
    previous = None
    for row in rows:
        if row['mode'] == FIRST:
            previous = None
            continue
        if previous is not None and not row.get('trunc'):
            hours = (row['t'] - previous['t']) / HOUR_S
            if hours > 0:
                rates[row['hour']].append(row.get('new_scope', 0) / hours)
        if (row.get('arr') or {}).get('p50') is not None:
            arr[row['hour']].append(row['arr'])
        previous = row
    print('2. Arrival (recompositions, untruncated)')
    for hour in range(24):
        if hour in rates or hour in arr:
            print('   %02dh  new scope/h p50 %s (p10 %s, p90 %s)  '
                  'arrival age p50 %s min'
                  % (hour, fmt(pct(rates[hour], .5), 1),
                     fmt(pct(rates[hour], .1), 1),
                     fmt(pct(rates[hour], .9), 1),
                     fmt(pct([a['p50'] for a in arr[hour]], .5), 0)))


# --- 3. hot share ---------------------------------------------------------------

def hot_share(rows) -> None:
    print('3. Hot share per mode')
    for mode in (FIRST, RECOMPOSE):
        picked = [row for row in rows if row['mode'] == mode and row['n']]
        if not picked:
            continue
        for kind in ('local', 'server_tag', 'server_status'):
            shares = [row['hot'][kind] / row['n'] for row in picked
                      if (row.get('hot') or {}).get(kind) is not None]
            if not shares:
                print('   %-9s %-13s unknown' % (mode, kind))
                continue
            zero = sum(1 for s in shares if s == 0) / len(shares)
            high = sum(1 for s in shares if s > .15) / len(shares)
            print('   %-9s %-13s p10 %s p50 %s p90 %s  at 0: %s  >15%%: %s'
                  % (mode, kind, fmt(pct(shares, .1)), fmt(pct(shares, .5)),
                     fmt(pct(shares, .9)), fmt(zero), fmt(high)))
            if mode == RECOMPOSE and kind == 'local':
                outside = sum(1 for s in shares
                              if not .02 <= s <= .15) / len(shares)
                print('   %-9s %-13s outside [2%%, 15%%]: %s (the level '
                      'check reads this)' % ('', '', fmt(outside)))


# --- 4. headroom ----------------------------------------------------------------

def headroom(rows, waking) -> None:
    picked = [row for row in rows if row['mode'] == RECOMPOSE
              and (row.get('hot') or {}).get('head5') is not None]
    by_hour = defaultdict(list)
    for row in picked:
        by_hour[row['hour']].append(row['hot']['head5'])
    medians = {hour: pct(values, .5) for hour, values in by_hour.items()
               if not waking or hour in waking}
    print('4. Threshold headroom (heat that makes 5% of a page hot)')
    for hour in sorted(medians):
        print('   %02dh  median %s' % (hour, fmt(medians[hour])))
    positive = [value for value in medians.values() if value]
    low, high = pct(positive, .1), pct(positive, .9)
    ratio = high / low if low else None
    off = [row for row in picked if row.get('theta') and row['hot']['head5']
           and max(row['theta'] / row['hot']['head5'],
                   row['hot']['head5'] / row['theta']) > 1.5]
    share = len(off) / len(picked) if picked else None
    print('   p90/p10 across hours: %s (2a needs >= 2)' % fmt(ratio))
    print('   cooks with theta > 1.5x off: %s (2a needs >= 0.30)'
          % fmt(share))


# --- 5. shock rule (v1) ----------------------------------------------------------

def shocks(rows) -> None:
    ema = None
    start = None
    previous = None
    fired = defaultdict(int)
    for row in rows:
        if row['mode'] == FIRST:
            previous = None
            continue
        if previous is None or row.get('trunc'):
            previous = row
            continue
        hours = (row['t'] - previous['t']) / HOUR_S
        previous = row
        if hours <= 0:
            continue
        rate = row.get('new_scope', 0) / hours
        start = start or row['t']
        if ema is not None and row['t'] - start >= 24 * HOUR_S and ema > 0:
            ratio = rate / ema
            if ratio >= 3 or ratio <= 1 / 3:
                fired[row['hour']] += 1
        alpha = 1 - math.exp(-hours / 24.0)
        ema = rate if ema is None else ema + alpha * (rate - ema)
    print('5. v1 surge/lull rule: %d firings %s'
          % (sum(fired.values()), dict(sorted(fired.items()))))


# --- 6. bursts ------------------------------------------------------------------

def bursts(rows, *, consecutive, b0, warmup_h, cooldown_h) -> dict:
    """Run a burst rule over the token rows. A first page resets the
    consecutive-sample chain; a token missing from a sample whose list was
    cut (tok_total > 40) is unknown and left as it was."""
    base, seen, streak, cool = {}, {}, defaultdict(int), {}
    events, start = [], None
    open_at = {}
    for row in rows:
        if row['mode'] == FIRST:
            streak.clear()
            continue
        now = row['t']
        start = start or now
        counts = {tok[0]: tok for tok in row.get('tok') or ()}
        complete = (row.get('tok_total') or 0) <= len(counts)
        for token in list(base):
            if now - seen[token] > 48 * HOUR_S:
                for table in (base, seen, cool):
                    table.pop(token, None)
        warm = now - start >= warmup_h * HOUR_S
        for token in set(base) | set(counts):
            if token not in counts and not complete:
                continue
            posts, authors, share = (counts[token][1:4] if token in counts
                                     else (0, 0, 0.0))
            b = base.get(token, b0)
            ok = (posts >= 3 and authors >= 3 and share <= .5
                  and (posts - b) / math.sqrt(b + 1) >= 3
                  and posts / (b + 1) >= 3)
            streak[token] = streak[token] + 1 if ok else 0
            if ok and warm and streak[token] >= consecutive \
                    and now >= cool.get(token, 0) and token not in open_at:
                open_at[token] = (now, 1)
                cool[token] = now + cooldown_h * HOUR_S
            elif ok and token in open_at:
                open_at[token] = (open_at[token][0], open_at[token][1] + 1)
            elif not ok and token in open_at:
                began, samples = open_at.pop(token)
                events.append((token, began, now, samples))
            previous = seen.get(token, now)
            decay = 2 ** (-(now - previous) / (12 * HOUR_S))
            base[token] = decay * b + (1 - decay) * posts
            seen[token] = now
        if len(base) > 2000:
            for token in sorted(base, key=seen.get)[:len(base) - 2000]:
                for table in (base, seen, cool):
                    table.pop(token, None)
    end = rows[-1]['t'] if rows else 0
    events += [(token, began, end, samples)
               for token, (began, samples) in open_at.items()]
    days = max(1.0, (end - (start or end)) / (24 * HOUR_S))
    durations = [(e[2] - e[1]) / HOUR_S for e in events]
    tops = defaultdict(int)
    for token, *_rest in events:
        tops[token] += 1
    return {'per_day': len(events) / days,
            'samples': pct([e[3] for e in events], .5),
            'hours': pct(durations, .5),
            'top': sorted(tops.items(), key=lambda kv: (-kv[1], kv[0]))[:20],
            'unknown': sum(1 for row in rows
                           if (row.get('tok_total') or 0)
                           > len(row.get('tok') or ()))}


def report_bursts(rows) -> None:
    print('6. Bursts at the observed cadence')
    for name, options in (
            ('v2.1 rule', dict(consecutive=2, b0=.25, warmup_h=24,
                               cooldown_h=6)),
            ('v1 rule', dict(consecutive=1, b0=0.0, warmup_h=0,
                             cooldown_h=0))):
        found = bursts(rows, **options)
        print('   %-9s %s per day (2b needs 0.5-5), median %s samples / %s h '
              '(2b needs <= 3 h)'
              % (name, fmt(found['per_day']), fmt(found['samples'], 0),
                 fmt(found['hours'], 1)))
        print('             top: %s' % ', '.join(
            '%s x%d' % pair for pair in found['top']) or '-')
    print('   samples with a cut word list (unknown, not zero): %d'
          % bursts(rows, consecutive=2, b0=.25, warmup_h=24,
                   cooldown_h=6)['unknown'])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('journal')
    parser.add_argument('--recipe')
    args = parser.parse_args(argv)
    rows = load(args.journal)
    recipes = defaultdict(list)
    for row in rows:
        if args.recipe is None or row.get('recipe') == args.recipe:
            recipes[row.get('recipe')].append(row)
    if not recipes:
        print('no pulse lines')
        return 1
    for recipe, picked in sorted(recipes.items(), key=lambda kv: -len(kv[1])):
        print('== recipe %s (%d samples)' % (recipe, len(picked)))
        facts = coverage(picked)
        arrival(picked)
        hot_share(picked)
        headroom(picked, facts['waking'])
        shocks(picked)
        report_bursts(picked)
    return 0


if __name__ == '__main__':
    sys.exit(main())
