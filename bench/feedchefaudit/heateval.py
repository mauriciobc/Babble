# SPDX-License-Identifier: GPL-3.0-or-later
"""The heat check of a Feed Chef record.

Split out of ``evaluate.py`` to keep it under the project's file-size
limit. From revision 15 the cut hides an exact clamped count and keeps
the step it was asked. Through revision 14 it stepped down, and that
step's count is the decimal floor revision 14 recorded (18.4 % of 375
is 69, not the 68 a binary float gives). A row with no ``judged``
count keeps that step-down whatever the revision. The arithmetic is
written out here, not read from the engine, so a wrong cut in the
engine cannot pass its own check.
"""

import math
from fractions import Fraction

from feedchefaudit.flooreval import mods as _mods
from src.feedchef.auditconst import REV_HEAT_CLAMP, REV_HEAT_JUDGED


def _hidden(percent, total):
    """How many of *total* a revision through 14 hides at *percent*.

    The percent is read as the decimal it was written as, never as a
    binary float, and the cut never hides every post. 18.4 % of 375 is
    69. Revision 14 recorded that count; the step-down walks it."""
    if percent <= 0 or total <= 0:
        return 0
    share = Fraction(str(percent)) * total / 100
    return max(0, min(share.numerator // share.denominator, total - 1))


def _clamp_hidden(percent, total, kept):
    """The revision-15 hide count: floor(Fraction(str(P)) * n / 100),
    never the whole batch, and never so many that fewer than 4 posts
    remain once *kept* are counted."""
    if percent <= 0 or total <= 0:
        return 0
    share = Fraction(str(percent)) * total / 100
    asked = min(share.numerator // share.denominator, total - 1)
    return min(asked, max(0, total + kept - 4))


def _clamp_trimmed(percent, total, kept):
    """Whether the page floor of revision 15 hid fewer than *percent*."""
    if percent <= 0 or total <= 0:
        return False
    share = Fraction(str(percent)) * total / 100
    asked = min(share.numerator // share.denominator, total - 1)
    return _clamp_hidden(percent, total, kept) < asked


def _heat_step(requested, total, min_left, spared=0):
    """The percent a revision-14 page is cut at: the first of the
    requested one and then Fire (90), Hot (75) and Warm (50) below it
    that leaves at least *min_left* posts, else Cool (0)."""
    if requested <= 0:
        return 0
    for percent in [requested] + [s for s in (90, 75, 50)
                                  if s < requested]:
        if spared + total - _hidden(percent, total) >= min_left:
            return percent
    return 0


def heat_expected(recipe, scored, rows=None, protected=0, engine_rev=None):
    """(posts the heat cut must hide, why the record's steps are wrong or
    ''). Each heat modifier cuts what is left. Without the record's own
    rows (a record from before the fallback) each cuts at the percent it
    asks for.

    A row with a ``judged`` count judged only the unprotected posts of a
    recomposition. From revision 15 (and for the current engine, None)
    the step used is the one asked, and ``trimmed``, when present, matches
    the page floor. Through revision 14 the step is the first that leaves
    the page minimum; below revision 13 the judged posts stood alone.
    A row with no ``judged`` count keeps that step-down and may spare
    posts (``protected_kept``): its floor was 5 posts. *protected* is how
    many ids the recomposition protects. Some may be gone before the cut,
    so the bound is one-sided."""
    total = 0
    left = scored
    legacy = isinstance(engine_rev, int) and engine_rev < REV_HEAT_JUDGED
    modern = engine_rev is None or (
        isinstance(engine_rev, int) and engine_rev >= REV_HEAT_CLAMP)
    found = _mods(recipe, 'heat')
    wrong = ''
    if rows is not None and len(rows) != len(found):
        wrong = 'the record has %d heat rows for %d modifiers' % (
            len(rows), len(found))
        rows = None
    for index, mod in enumerate(found):
        try:
            requested = float(mod.percentile_threshold
                              if mod.percentile_threshold is not None else 0)
        except (TypeError, ValueError):
            requested = 0.0
        requested = (max(0.0, min(100.0, requested))
                     if math.isfinite(requested) else 0.0)
        if rows is None:
            # A record that never wrote rows cut at the percent it asked,
            # with no step-down. From revision 15 that percent is still
            # clamped so four posts remain.
            expected = (_clamp_hidden(requested, left, 0) if modern
                        else _hidden(requested, left))
            total += expected
            left -= expected
            continue
        row = rows[index]
        judged = row.get('judged')
        if 'judged' in row and (isinstance(judged, bool)
                                or not isinstance(judged, int)
                                or judged < 0 or judged > left):
            wrong = wrong or (
                'a heat row has a judged count that is not a count of the '
                'page it judged')
            judged = None
        elif 'judged' in row and not protected and judged != left:
            wrong = wrong or (
                'an ordinary page protects nobody, so the row judged %d '
                'of its %d posts' % (judged, left))
        elif 'judged' in row and protected and judged < left - protected:
            wrong = wrong or (
                'the row did not judge %d posts, the recomposition '
                'protects %d' % (left - judged, protected))
        newer = 'judged' in row and judged is not None
        population = judged if newer else left
        min_left = 4 if newer else 5
        spared = left - judged if newer and not legacy else 0
        if modern and newer:
            spared = left - judged
            expected = _clamp_hidden(requested, population, spared)
            if float(row['requested']) != requested \
                    or float(row['used']) != float(row['requested']) \
                    or row['before'] != left:
                wrong = wrong or (
                    'heat asked for %s and used %s of %d posts; the cut '
                    'keeps the step it was asked and trims the count'
                    % (row['requested'], row['used'], left))
            trimmed = _clamp_trimmed(requested, population, spared)
            if 'trimmed' in row and bool(row['trimmed']) != trimmed:
                wrong = wrong or (
                    'heat says the page floor %s, and it %s' % (
                        'trimmed the cut' if row['trimmed'] else
                        'did not trim the cut',
                        'did' if trimmed else 'did not'))
            if 'protected_kept' in row:
                wrong = wrong or (
                    'a heat row of the judged shape claims a spared count')
            if row['after'] != left - expected:
                wrong = wrong or (
                    'a heat row says %d posts left, the cut leaves %d'
                    % (row['after'], left - expected))
            total += expected
            left -= expected
            continue
        used = _heat_step(requested, population, min_left, spared)
        expected = _hidden(used, population)
        if float(row['requested']) != requested \
                or float(row['used']) != used or row['before'] != left:
            wrong = wrong or (
                'heat asked for %s, used %s of %d posts; the first step '
                'that leaves %d is %s' % (
                    row['requested'], row['used'], left, min_left, used))
        spared = 0
        if newer:
            if 'protected_kept' in row:
                wrong = wrong or (
                    'a heat row of the judged shape claims a spared count')
        elif 'protected_kept' in row:
            kept = row['protected_kept']
            if isinstance(kept, bool) or not isinstance(kept, int) \
                    or kept < 0:
                wrong = wrong or (
                    'a heat row has a protected count that is not a '
                    'non-negative integer')
            elif kept > expected:
                wrong = wrong or (
                    'a heat row spared %d posts, the cut hides at most '
                    '%d' % (kept, expected))
            else:
                spared = kept
        hide = expected - spared
        if row['after'] != left - hide:
            wrong = wrong or (
                'a heat row says %d posts left, the cut leaves %d'
                % (row['after'], left - hide))
        total += hide
        left -= hide
    return total, wrong
