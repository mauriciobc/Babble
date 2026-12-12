# SPDX-License-Identifier: GPL-3.0-or-later
"""The steps of "Hide the Least Engaging", the page floor, and the Popular
badge (no widgets, standard library only).

The reader picks a step, not a percent: Cool (nothing hidden), Warm, Hot or
Fire. A recipe imported with another percent keeps it exactly (the builder
calls it Custom). From engine revision 15 the cut hides an exact count,

    min(floor(Fraction(str(P)) * n / 100), n - 1, max(0, n + kept - MIN_LEFT))

and the step the page shows is the one that was asked for. When that floor
hides fewer posts than the percent asked, the page says the cut was trimmed
so at least ``MIN_LEFT`` posts remain (or every post, when the page is
smaller than that). Records through revision 14 are checked with the pinned
``legacy_*`` helpers: the old step-down, which is not monotone in the
percent.
The Popular badge marks a post whose linear score is strictly above the
90th percentile of the page's own scores that are above 0, with the same
linear interpolation the kitchen has always used.
"""

from __future__ import annotations

import math
from fractions import Fraction

# (name, percent), the hottest first. The names the builder and the
# legacy step-down walk; the live cut does not step down.
STEPS = (('fire', 90), ('hot', 75), ('warm', 50), ('cool', 0))
# A page keeps at least this many posts through the heat cut. Four, not
# five: Fire (90%) of a 40-post page leaves exactly 4, and "Fire" means
# the cut runs.
MIN_LEFT = 4
# The Popular badge: a score strictly above this percentile of the page's.
FIRE_PERCENTILE = 90


def clean(value) -> float:
    """A stored percent as everything reads it (the kitchen, the audit, the
    builder): a number kept between 0 and 100, 0 when it is missing or not
    one (a heat modifier with no percent hides nothing)."""
    try:
        number = float(value if value is not None else 0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return max(0.0, min(100.0, number))


def whole(value):
    """*value* as an int when it is a whole number (what the record and the
    builder show), else as it is."""
    return int(value) if float(value).is_integer() else float(value)


def step_of(percent) -> str | None:
    """The name of the standard step with this percent ('cool', 'warm',
    'hot' or 'fire'), or None for a Custom one."""
    number = clean(percent)
    for name, value in STEPS:
        if number == value:
            return name
    return None


def _share_floor(percent: float, total: int) -> int:
    """floor(Fraction(str(P)) * n / 100). *percent* is already ``clean``ed,
    so two decimals such as 18.4 stay exact (a binary float floor of
    18.4 * 375 / 100 is 68, and the count is 69)."""
    share = Fraction(str(percent)) * total / 100
    return share.numerator // share.denominator


def _asked(percent, total: int) -> int:
    """How many of *total* the percent asks to hide, before the page floor:
    floor(P * n / 100), and never all of them."""
    number = clean(percent)
    if number <= 0 or total <= 0:
        return 0
    return max(0, min(_share_floor(number, total), total - 1))


def hidden_count(percent, total: int, kept: int = 0) -> int:
    """How many of *total* posts the cut at *percent* hides.

    ``kept`` posts are on the page and never judged (the protected posts
    of a recomposition). The count is the percent's floor, never the whole
    batch, and never so many that fewer than ``MIN_LEFT`` posts would
    remain on the page. P <= 0 or n <= 0 hides nothing."""
    asked = _asked(percent, total)
    if asked <= 0:
        return 0
    try:
        spare = int(kept)
    except (TypeError, ValueError):
        spare = 0
    return min(asked, max(0, total + spare - MIN_LEFT))


def trimmed(percent, total: int, kept: int = 0) -> bool:
    """Whether the page floor hid fewer posts than *percent* asked for."""
    return hidden_count(percent, total, kept) < _asked(percent, total)


def legacy_hidden_count(percent, total: int) -> int:
    """The hide count of engine revisions through 14: floor(P * n / 100)
    in binary floating point, and never all of them. Pinned so an old
    record still verifies; the live cut is ``hidden_count``."""
    number = clean(percent)
    if number <= 0 or total <= 0:
        return 0
    return max(0, min(int(math.floor(number * total / 100.0)), total - 1))


def legacy_left_after(percent, total: int, kept: int = 0) -> int:
    """The posts a revision-14 cut at *percent* left on the page: the
    *total* it judged, less those it hid, plus *kept* posts it did not
    judge."""
    return max(0, kept) + total - legacy_hidden_count(percent, total)


def legacy_candidates(requested) -> list:
    """The percents the old fallback tried, in order: the requested one,
    then every standard step below it, ending with Cool (0)."""
    number = clean(requested)
    if number <= 0:
        return [0]
    found = [whole(number)]
    found += [value for _name, value in STEPS if value < number]
    return found if found[-1] == 0 else found + [0]


def legacy_used(requested, total: int, kept: int = 0):
    """The percent a page was cut at through revision 14: the first of
    ``legacy_candidates(requested)`` that leaves ``MIN_LEFT`` posts or
    more, or 0 (Cool). Not monotone: a higher percent can hide fewer
    posts than a lower one, which is why revision 15 clamps instead."""
    for percent in legacy_candidates(requested):
        if percent <= 0 or legacy_left_after(percent, total, kept) >= MIN_LEFT:
            return percent
    return 0


def percentile(values: list[float], percent: float) -> float:
    """The *percent*th percentile of *values* by linear interpolation
    between the closest ranks; -1 for no values or a percent of 0 or less."""
    if not values or percent <= 0:
        return -1.0
    ordered = sorted(values)
    if percent >= 100:
        return ordered[-1]
    rank = (percent / 100.0) * (len(ordered) - 1)
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    if low == high:
        return ordered[low]
    weight = rank - low
    # Exact when the two neighbours are equal (no rounding error from the
    # weights), which a threshold compared with > needs.
    return ordered[low] + (ordered[high] - ordered[low]) * weight


def _positive(score) -> bool:
    """Whether *score* is a finite number above 0. A huge integer that
    cannot become a float is not (``math.isfinite`` raises on it)."""
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return False
    try:
        number = float(score)
    except (OverflowError, ValueError):
        return False
    return math.isfinite(number) and number > 0


def fire_threshold(scores: list[float]) -> float | None:
    """The score a post must beat to wear the Popular badge, or None when
    no post can.

    The threshold is the 90th percentile, by linear interpolation, of the
    finite scores that are above 0. Every cook since revision 14 scores
    above 0, so a mass of zeros cannot pin the threshold at 0.0. None when
    that set is empty or every score in it is equal (nothing stands out).
    A tie at the top that reaches this percentile — about a tenth of the
    page sharing the highest score — leaves the threshold equal to that
    score, and the strict ``>`` comparison then badges nobody."""
    finite = [float(score) for score in scores if _positive(score)]
    if not finite or min(finite) == max(finite):
        return None
    return percentile(finite, FIRE_PERCENTILE)
