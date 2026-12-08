# SPDX-License-Identifier: GPL-3.0-or-later
"""The freshness floor check of a Feed Chef record.

Split out of ``evaluate.py`` to keep it under the project's file-size
limit; the rules and their wording are the same.
"""

from datetime import datetime

from src.feedchef import contract, kitchen as kitchenmod


def tail(sid):
    return sid[-6:]


def mods(recipe, kind):
    return [mod for mod in recipe.kitchen.modifiers if mod.type == kind]


def check_floor(tally, rebuilt):
    """The freshness floor is unconditional: every scored post's factor
    is what the fade-out gives, raised to 0.2 at the least, and the
    record says which were lifted."""
    recipe = rebuilt.recipe
    fresh = mods(recipe, 'freshness')
    if not fresh:
        return
    now = datetime.fromisoformat(rebuilt.record['clock']['now_utc'])
    for entry in rebuilt.entries():
        if entry['score'] is None:
            continue
        status = rebuilt.statuses[entry['id']]
        # The first freshness modifier only, as the kitchen applies it.
        wanted = kitchenmod.freshness_factor(status, fresh[0], now)
        wanted = 1.0 if wanted is None else wanted
        lifted = kitchenmod.floor_applied(status, fresh[0], now)
        score = entry['score']
        bad = (score['fresh'] != wanted
               or bool(score.get('fresh_floor')) != lifted
               or (len(fresh) == 1 and not contract.floor_holds(
                   score['fresh'])))
        tally.add('floor', 1, bad, '%s: freshness %r, floor %s' % (
            tail(entry['id']), score['fresh'], score.get('fresh_floor')))
