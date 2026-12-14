# SPDX-License-Identifier: GPL-3.0-or-later
"""How well a recipe's posts did, computed from audit records (no widgets,
no GTK, standard library only, no new fetch).

A faithful port of moshidon's ``toot_quality_metrics.py``: the same formulas,
thresholds and bands, applied to the posts an audit record (schema 2,
engine revision 10) already holds, stage by stage:

* **pantry**: the posts the pantry's hashtags let through;
* **diet**: those still there after the diet, "Only People I Follow" and the
  viewer's own filters (what enters the kitchen);
* **kitchen**: the posts the page shows.

Each stage's posts are judged against the recipe's own criteria (the
pantry's hashtags and the diet's rules, read from the record's per-post
``rules``), and scored:

* validation score: 1 for a post that meets every criterion, halved when
  it fails the pantry's, 0 when it fails the diet's;
* quality score ``q``: the engagement the kitchen uses (favorites x 1 +
  boosts x 2.5 + replies x 1.5), times the recipe's "Favor Fresh Posts"
  fade, with no floor on that product. Revision 14 and later use the
  hyperbolic fade; 12 and 13 use the linear fade raised to 0.2; an older
  record uses that line only when the cook floored it;
* depth: ``min(ln(1 + q) / ln(51), 1)`` when ``q > 0``, else 0 (it
  saturates at ``q >= 50``);
* relevance score: validation x 0.4 + depth x 0.6.

The aggregate of a stage has the validity rate, the mean and median
quality, the mean relevance, the percentiles P25 to P95 (the value at
index int(p x n / 100) of the sorted scores) and the bands Low, Medium,
High and Very High (under 25, 50, 75 and 100 percent of the page's 90th
percentile, so one viral post does not flatten the rest into Low).
Reach is the share of posts with ``q > 0``. Depth is the mean depth of
those posts (0 when none are engaged). The engagement index is
``0.5 * reach + 0.5 * depth``, and 0 when no post is engaged. The recipe
score, of the kitchen stage, is validity x 0.4 + the mean validation
score x 0.1 + that index x 0.5.

**What the score measures.** Babble enforces every filter of a recipe and
checks each post again before it is shown, so at the diet and kitchen stages
validity is 100% by construction. The pantry stage shows what the diet then
removed. The recipe score therefore mostly measures *engagement* (and its
fade with age), not whether the recipe does what it says. The aggregates
carry ``caveat: 'validity_enforced'`` for a screen to say so
(``caveat_text``).
"""

from __future__ import annotations

import math
import statistics
from bisect import bisect_right
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from . import contract
from .audit import SHOWN
from .auditconst import (REV_FLOOR_UNCONDITIONAL, REV_FRESH_HALF,
                         REV_FRESH_PLAIN, REV_LOG_SCORE)
from .words import ENGLISH, Words
from .textutil import parse_count, parse_created_at

STAGES = ('pantry', 'diet', 'kitchen')
BANDS = ('low', 'medium', 'high', 'very_high')
PERCENTS = (25, 50, 75, 90, 95)
# Depth saturates at q >= DEPTH_K: min(ln(1+q) / ln(1+K), 1).
DEPTH_K = 50
# The recipe score: validity rate, mean validation, two-part engagement.
RECIPE_WEIGHTS = (0.4, 0.1, 0.5)
CAVEAT = 'validity_enforced'

_PANTRY_IDS = ('hashtags_include', 'hashtags_exclude')
# What the diet side of validity looks at: the diet's six rules, and "Only
# People I Follow" (moshidon has no such rule; it belongs to the diet side).
_DIET_IDS = tuple(contract.DIET_IDS) + ('network_reach',)
# The removal stages that keep a post out of a stage's posts; the kitchen's
# are the posts nothing removed.
_GONE = {'pantry': ('pantry',),
         'diet': ('pantry', 'diet', 'reach', 'viewer'),
         'kitchen': None}


def caveat_text(words: Words = ENGLISH) -> str:
    """What the reader is told about the score (translatable)."""
    _ = words.gettext
    return _('Your filters are always applied, so the score reflects how '
             'much people engaged with the posts shown.')


def band_names(words: Words = ENGLISH) -> dict[str, str]:
    _ = words.gettext
    return {'low': _('Low'), 'medium': _('Medium'), 'high': _('High'),
            'very_high': _('Very High')}


def state_of(score: float) -> str:
    """'excellent' (0.85 and up), 'good' (0.7), 'moderate' (0.55) or
    'poor'. On a kitchen stage every post is valid, so the score is
    ``0.5 + 0.5 * Qn`` and a page with no engaged post scores exactly
    0.5 (poor). The bands grade that engagement index: 0.85 is Qn 0.7,
    0.7 is Qn 0.4, 0.55 is Qn 0.1.
    """
    return next((name for floor, name in ((0.85, 'excellent'), (0.7, 'good'),
                                           (0.55, 'moderate'))
                 if score >= floor), 'poor')


# -- one post -----------------------------------------------------------

def fresh_mods(snapshot: dict[str, Any]) -> list[float]:
    """The fade-out, in minutes, of a recipe snapshot's "Favor Fresh
    Posts" modifier: the **first** one only, as the kitchen applies it
    (one multiplicative modifier per type). Multiplying every decay —
    as this did before — let a duplicated freshness modifier square
    the fade in the report (and in the optimizer's reward) while the
    kitchen applied it once. 360 when none is set; one that is not
    above zero leaves the score be."""
    for mod in (snapshot.get('kitchen') or {}).get('modifiers') or ():
        if isinstance(mod, dict) and mod.get('type') == 'freshness':
            try:
                decay = float(mod.get('decay_minutes') or 360)
            except (TypeError, ValueError, OverflowError):
                return []
            return [decay] if decay > 0 else []
    return []


def count_of(value: Any) -> tuple[float, bool]:
    """A reaction count as a number, and whether it was not one: the
    kitchen's own reading (``textutil.parse_count``), kept under this
    name because the reports and tests ask for it. One parser for a
    count everywhere, so the quality report cannot disagree with the
    kitchen about the post it is judging."""
    return parse_count(value)


def engagement_depth(q: float) -> float:
    """How far one post's engagement goes, from 0 to 1.

    ``q`` of 0 or less is not engaged. Depth is
    ``min(ln(1 + q) / ln(51), 1)`` and saturates at ``q >= DEPTH_K``.
    """
    if not q > 0 or not math.isfinite(q):
        return 0.0
    return min(math.log1p(q) / math.log(DEPTH_K + 1), 1.0)


def quality_score(facts: dict[str, Any], decays: list[float],
                  now: datetime | None, revision: int = 14,
                  legacy_floor: bool = False) -> float:
    """Engagement times freshness. A post dated after the record's clock
    keeps its engagement unfaded. *revision* selects the fade: 14 and
    later the hyperbolic one (no floor), 12 and 13 the linear fade
    raised to 0.2, and older records that line only when *legacy_floor*
    says the cook raised it."""
    return _scored(facts, decays, now, revision, legacy_floor)[0]


def _fresh_factor(age: float, decay: float, revision: int,
                  legacy_floor: bool) -> float:
    """The fade for one decay. Revision 14+ is hyperbolic, with this
    module's own literals (not the kitchen's names): revision 19 has the
    fade-out as the half-life (τ=decay), 18 has τ=decay/2, and 14 through
    17 use the γ=1.5 curve."""
    if not decay > 0:
        return 1.0
    if isinstance(revision, int) and revision >= REV_LOG_SCORE:
        half = decay / 2.0
        if isinstance(revision, int) and revision >= REV_FRESH_HALF:
            gamma, tau = 1.0, decay
        elif isinstance(revision, int) and revision >= REV_FRESH_PLAIN:
            gamma, tau = 1.0, half
        else:
            gamma = 1.5
            tau = half / (2.0 ** (2.0 / 3.0) - 1.0) if half else 0.0
        if not tau > 0.0:
            return 1.0 if not age else math.ldexp(1.0, -1022)
        ratio = age / tau
        if not math.isfinite(ratio) or ratio < 0:
            ratio = math.inf
        factor = math.exp(-gamma * math.log1p(min(ratio, 1e300)))
        if not factor > 0.0 or not math.isfinite(factor):
            return math.ldexp(1.0, -1022)
        return factor
    factor = max(0.0, min(1.0, 1.0 - age / decay))
    # 12 and 13 always raise a factor under 0.2. Older cooks do so
    # only when the record says the floor was on. Pinned literals.
    if ((isinstance(revision, int) and revision >= REV_FLOOR_UNCONDITIONAL)
            or legacy_floor) \
            and factor < 0.2:
        return 0.2
    return factor


def _scored(facts, decays, now, revision: int = 14,
            legacy_floor: bool = False) -> tuple[float, bool]:
    fav, bad_a = count_of(facts.get('fav'))
    reblog, bad_b = count_of(facts.get('reblog'))
    reply, bad_c = count_of(facts.get('reply'))
    score = fav * 1.0 + reblog * 2.5 + reply * 1.5
    flagged = bad_a or bad_b or bad_c
    created = parse_created_at(facts.get('created_c'))
    if created is None or now is None:
        return score, flagged
    age = (now - created).total_seconds() / 60.0
    if not math.isfinite(age) or age < 0:
        return score, flagged
    for decay in decays:
        score *= _fresh_factor(age, decay, revision, legacy_floor)
    return score, flagged


def assess_entry(entry: dict[str, Any], decays: list[float],
                 now: datetime | None, revision: int = 14,
                 legacy_floor: bool = False) -> dict[str, Any]:
    """The assessment of one post of a record: ``is_valid``,
    ``validation_score``, ``quality_score``, ``relevance_score`` and the
    ``reasons`` it is not valid, as ids (``pantry:hashtags_include``,
    ``diet:must_have_alt_text``)."""
    rules = entry.get('rules') or {}
    reasons = []
    score = 1.0
    broken = [name for name in _PANTRY_IDS if rules.get(name) == 'fail']
    if broken:
        score *= 0.5
        reasons.extend('pantry:' + name for name in broken)
    broken = [name for name in _DIET_IDS if rules.get(name) == 'fail']
    if broken:
        score = 0.0
        reasons.extend('diet:' + name for name in broken)
    quality, flagged = _scored(entry.get('facts') or {}, decays, now,
                               revision, legacy_floor)
    # q of 0 is not engaged: depth stays 0, and it does not enter the mean.
    depth = engagement_depth(quality)
    return {'is_valid': not reasons, 'validation_score': score,
            'quality_score': quality, 'reasons': reasons,
            'bad_counts': flagged, 'depth': depth,
            'relevance_score': score * 0.4 + depth * 0.6}


# -- aggregates -----------------------------------------------------------

def percentiles(scores: list[float]) -> dict[str, float]:
    """moshidon's percentiles: the sorted score at int(p x n / 100)."""
    if not scores:
        return {}
    ordered = sorted(scores)
    count = len(ordered)
    return {'p%d' % p: ordered[min(int(p / 100.0 * count), count - 1)]
            for p in PERCENTS}


def distribution(scores: list[float]) -> dict[str, int]:
    """How many scores are Low (under 25% of the page's 90th
    percentile), Medium (under 50), High (under 75) and Very High.
    Relative to the percentile, not the maximum: one viral post must not
    flatten the rest of a page into Low. A page whose positives are too
    sparse to fill the percentile (p90 is 0) judges against its best
    positive score instead, so the one engaged post is not Low; a page
    with no positive at all stays all-Low."""
    if not scores:
        return {}
    best = percentiles(scores).get('p90', 0.0)
    if best <= 0:
        best = max(scores) if any(score > 0 for score in scores) else 0
    found = dict.fromkeys(BANDS, 0)
    for score in scores:
        share = (score / best) * 100 if best > 0 else 0
        found[BANDS[bisect_right((25, 50, 75), share)]] += 1
    return found


def aggregate(assessments: list[dict[str, Any]]) -> dict[str, Any]:
    """The metrics of a list of assessments (moshidon's
    ``calculate_aggregate_metrics``, with the rejection reasons as ids)."""
    if not assessments:
        return {'total_toots': 0, 'valid_toots': 0, 'invalid_toots': 0,
                'validity_rate': 0.0, 'avg_quality_score': 0.0,
                'avg_validation_score': 0.0, 'avg_relevance_score': 0.0,
                'reach': 0.0, 'depth': 0.0, 'engagement_index': 0.0,
                'rejection_reasons': {},
                'quality_distribution': {}, 'bad_counts': 0,
                'caveat': CAVEAT}
    valid = sum(1 for item in assessments if item['is_valid'])
    reasons = dict(Counter(reason for item in assessments
                           for reason in item['reasons']))
    quality = [item['quality_score'] for item in assessments]
    relevance = [item['relevance_score'] for item in assessments]
    engaged = [item['depth'] for item in assessments
               if item['quality_score'] > 0]
    reach = len(engaged) / len(assessments)
    # No engaged post: depth and the index are 0, not a mean of nothing.
    depth = statistics.mean(engaged) if engaged else 0.0
    index = 0.0 if not engaged else 0.5 * reach + 0.5 * depth
    return {
        'total_toots': len(assessments), 'valid_toots': valid,
        'invalid_toots': len(assessments) - valid,
        'validity_rate': valid / len(assessments) * 100,
        'avg_quality_score': statistics.mean(quality),
        'median_quality_score': statistics.median(quality),
        'avg_validation_score': statistics.mean(
            item['validation_score'] for item in assessments),
        'avg_relevance_score': statistics.mean(relevance),
        'reach': reach, 'depth': depth, 'engagement_index': index,
        'rejection_reasons': reasons,
        # Posts whose counts were not numbers (read as 0).
        'bad_counts': sum(1 for item in assessments if item['bad_counts']),
        'quality_distribution': distribution(quality),
        'quality_percentiles': percentiles(quality),
        'relevance_percentiles': percentiles(relevance),
        'caveat': CAVEAT}


def recipe_score(metrics: dict[str, Any]) -> float:
    """The score of a recipe, 0 to 1, from a stage's aggregate.

    ``0.4 * validity + 0.1 * mean(validation) + 0.5 * Qn``, rounded to
    3 places. ``Qn`` is the engagement index (``0.5 * reach + 0.5 *
    depth``), and 0 when no post has ``q > 0``. A kitchen stage whose
    posts are all valid and none engaged scores 0.5.
    """
    if not metrics.get('total_toots'):
        return 0.0
    validity = metrics.get('validity_rate', 0.0) / 100.0
    validation = metrics.get('avg_validation_score', validity)
    if 'engagement_index' in metrics:
        index = metrics['engagement_index']
    else:
        reach = metrics.get('reach', 0.0)
        index = 0.0 if not reach else (
            0.5 * reach + 0.5 * metrics.get('depth', 0.0))
    return round(validity * RECIPE_WEIGHTS[0] + validation * RECIPE_WEIGHTS[1]
                 + index * RECIPE_WEIGHTS[2], 3)


# -- from audit records -----------------------------------------------------

def stage_entries(record: dict[str, Any]) -> dict[str, list[dict]]:
    """The posts of each stage of a record: a post is in a stage when no
    earlier stage removed it (a post the kitchen or the guard removed was in
    the diet's, one nothing removed is in the kitchen's, the page)."""
    found: dict[str, list[dict]] = {name: [] for name in STAGES}
    for entry in record.get('posts') or ():
        removal = entry.get('removal')
        stage = removal['stage'] if removal else None
        for name in STAGES:
            gone = _GONE[name]
            if stage is None or (gone is not None and stage not in gone):
                found[name].append(entry)
    return found


def clock_of(record: dict[str, Any]) -> datetime | None:
    """The clock reading of a record as an aware datetime: a reading with
    no zone is read as UTC (the engine writes UTC), one that is not a date
    is None (the posts then keep their engagement unfaded)."""
    try:
        now = datetime.fromisoformat(record['clock']['now_utc'])
    except (KeyError, TypeError, ValueError):
        return None
    return now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now


def _assess_stages(record: dict[str, Any]) -> dict[str, list[dict]]:
    snapshot = (record.get('recipe') or {}).get('snapshot') or {}
    decays = fresh_mods(snapshot)
    now = clock_of(record)
    revision = record.get('engine_rev')
    # 14+ hyperbolic, 12–13 linear with the 0.2 floor, below 12 the old
    # conditional floor. Pinned to those literals, not ENGINE_REV. A
    # record that names no revision predates the field, so it takes the
    # oldest reading, as the Kitchen Report's rows do (auditreport).
    if not isinstance(revision, int):
        revision = 0
    legacy_floor = False
    if revision < REV_FLOOR_UNCONDITIONAL:
        # Old conditional-floor cooks: the floor was on when the recipe
        # trended or the page-wide fallback tripped. Preserve that even
        # if the only explicit lift flags sit on posts since removed.
        snapshot_mods = (snapshot.get('kitchen') or {}).get('modifiers') or ()
        trended = any(isinstance(m, dict) and m.get('type') == 'trending'
                      for m in snapshot_mods)
        any_lift_flag = any((e.get('score') or {}).get('fresh_floor')
                            for e in record.get('posts') or ())
        legacy_floor = (_floored(record) or any_lift_flag or trended
                        or bool(record.get('fresh_fallback')))
    return {name: [assess_entry(entry, decays, now, revision, legacy_floor)
                   for entry in entries]
            for name, entries in stage_entries(record).items()}


def _report(pooled: dict[str, list[dict]], pages: int,
            sizes: dict[str, list[int]]) -> dict[str, Any]:
    report: dict[str, Any] = {name: aggregate(pooled[name])
                              for name in STAGES}
    report['recipe_quality_score'] = recipe_score(report['kitchen'])
    report['state'] = state_of(report['recipe_quality_score'])
    report['pages'] = pages
    # How many posts each stage had on each page: the advice judges
    # moshidon's absolute thresholds and the heat fallback per page.
    report['page_sizes'] = sizes
    report['caveat'] = CAVEAT
    return report


def assess_pages(records: list[dict[str, Any]]) -> dict[str, Any]:
    """The metrics of each stage over the pages of one cook (the records
    that were shown, in any order), pooled, and the recipe score."""
    pooled: dict[str, list[dict]] = {name: [] for name in STAGES}
    sizes: dict[str, list[int]] = {name: [] for name in STAGES}
    pages = 0
    for record in records:
        if (record.get('outcome') or {}).get('status') not in SHOWN:
            continue
        pages += 1
        for name, found in _assess_stages(record).items():
            pooled[name].extend(found)
            sizes[name].append(len(found))
    return _report(pooled, pages, sizes)


def shares(kitchen: dict[str, Any]) -> tuple[int, float, float]:
    """(posts, % Low, % High or Very High) of a stage's aggregate."""
    total = kitchen.get('total_toots', 0)
    band = kitchen.get('quality_distribution') or {}
    if not total:
        return total, 0.0, 0.0
    return (total, band.get('low', 0) / total * 100,
            (band.get('high', 0) + band.get('very_high', 0)) / total * 100)


def cook_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Numbers and flags only, for one cook (its shown pages): the recipe
    score and its state, how many posts it showed, their mean quality, the
    share of them that is Low, whether every score was zero, and whether
    the freshness floor lifted a factor or a heat step ran lower than
    asked."""
    report = assess_pages(records)
    kitchen = report['kitchen']
    shown = [r for r in records
             if (r.get('outcome') or {}).get('status') in SHOWN]
    total, low, _high = shares(kitchen)
    return {
        'score': report['recipe_quality_score'], 'state': report['state'],
        'posts': total, 'pages': report['pages'],
        'avg_quality': kitchen['avg_quality_score'], 'low_pct': low,
        'zero_scores': total > 0 and kitchen['avg_quality_score'] == 0,
        'fresh_fallback': any(_floored(r) for r in shown),
        'heat_stepped': any(
            row.get('trimmed') or row.get('used') != row.get('requested')
            for r in shown for row in r.get('heat') or ()),
    }


def _floored(record: dict[str, Any]) -> bool:
    """Whether any shown post of *record* had its freshness factor
    lifted to the 0.2 floor (the per-post flag the record keeps; a
    removed post's flag is not the cook's)."""
    return any((entry.get('score') or {}).get('fresh_floor')
               for entry in record.get('posts') or ()
               if entry.get('removal') is None)


def group_cooks(records: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The records split into cooks (by recipe hash and cook id), in the
    order each cook first appears; records of failed or cancelled pages are
    kept out."""
    cooks: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in records:
        if (record.get('outcome') or {}).get('status') not in SHOWN:
            continue
        key = ((record.get('recipe') or {}).get('hash', ''),
               str(record.get('cook_id') or ''))
        cooks.setdefault(key, []).append(record)
    return list(cooks.values())


def summaries(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The summary of each cook of *records*, oldest first by the clock the
    records carry (not the order they were given in; a cook whose clock
    cannot be read sorts last, in the order given), a cook with no shown
    page left out."""
    def when(group):
        clocks = [c for c in map(clock_of, group) if c is not None]
        return min(clocks).timestamp() if clocks else float('inf')
    return [found for found in (cook_summary(group) for group in sorted(
        group_cooks(records), key=when)) if found['pages']]
