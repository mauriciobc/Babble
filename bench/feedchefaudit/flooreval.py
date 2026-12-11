# SPDX-License-Identifier: GPL-3.0-or-later
"""The freshness check of a Feed Chef record.

Split out of ``evaluate.py`` to keep it under the project's file-size
limit. Revision 14 and later record the hyperbolic fade and no floor
flag. Revision 13 and earlier record the linear fade raised to 0.2;
that branch is pinned here so a later kitchen cannot rewrite it.
"""

import math
from datetime import datetime

from src.feedchef import contract
from src.feedchef.textutil import status_created_at


def tail(sid):
    return sid[-6:]


def mods(recipe, kind):
    return [mod for mod in recipe.kitchen.modifiers if mod.type == kind]


def legacy_freshness(status, decay_minutes, now):
    """The rev-13 factor and whether the 0.2 floor raised it.

    ``(None, False)`` when freshness left the post be (a date in the
    future, or a decay that is not a positive number). A missing date
    is age 0, factor 1, not raised — what the kitchen of that revision
    recorded."""
    try:
        decay = float(decay_minutes or 360)
    except (TypeError, ValueError, OverflowError):
        return None, False
    if not math.isfinite(decay) or decay <= 0 or now is None:
        return None, False
    created = status_created_at(status, content=True)
    if created is None:
        return 1.0, False
    age = (now - created).total_seconds() / 60.0
    if not math.isfinite(age) or age < 0:
        return None, False
    raw = max(0.0, min(1.0, 1.0 - age / decay))
    if raw < 0.2:
        return 0.2, True
    return raw, False


def check_floor(tally, rebuilt):
    """Every scored post's freshness factor is the one its engine
    revision calls for, and the floor flag matches that revision."""
    recipe = rebuilt.recipe
    fresh = mods(recipe, 'freshness')
    if not fresh:
        return
    now = datetime.fromisoformat(rebuilt.record['clock']['now_utc'])
    revision = rebuilt.record.get('engine_rev')
    legacy = isinstance(revision, int) and revision < 14
    decay = fresh[0].decay_minutes
    for entry in rebuilt.entries():
        if entry['score'] is None:
            continue
        status = rebuilt.statuses[entry['id']]
        score = entry['score']
        if legacy:
            wanted, lifted = legacy_freshness(status, decay, now)
            wanted = 1.0 if wanted is None else wanted
            bad = (score['fresh'] != wanted
                   or bool(score.get('fresh_floor')) != lifted)
        else:
            wanted = contract.expected_freshness(status, decay, now)
            wanted = 1.0 if wanted is None else wanted
            bad = (abs(score['fresh'] - wanted) > 1e-9
                   or bool(score.get('fresh_floor')))
        tally.add('floor', 1, bad, '%s: freshness %r, floor %s' % (
            tail(entry['id']), score['fresh'], score.get('fresh_floor')))
