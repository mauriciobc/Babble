# SPDX-License-Identifier: GPL-3.0-or-later
"""The freshness floor check of a Feed Chef record.

Split out of ``evaluate.py`` to keep it under the project's file-size
limit; the rules and their wording are the same.
"""

from datetime import datetime

from src.feedchef import contract, kitchen as kitchenmod
from src.feedchef.textutil import status_created_at


def tail(sid):
    return sid[-6:]


def mods(recipe, kind):
    return [mod for mod in recipe.kitchen.modifiers if mod.type == kind]


def pre_floor_score(entry, status, recipe, now, connection):
    """A post's score as the kitchen made it before any freshness floor:
    base times the (first) freshness factor, plus the Connections bonus
    scaled by that factor when it is listed after the connection modifier.
    *connection* is the index of the one connection modifier. Only the
    first freshness modifier applies, as in the kitchen.

    Only zero-ness is judged, and every other factor (sentiment, trending)
    is positive, so they do not enter."""
    score = float(entry['score']['base'])
    bonus = float(entry['score'].get('connection') or 0.0)
    for index, mod in enumerate(recipe.kitchen.modifiers):
        if mod.type != 'freshness':
            continue
        factor = kitchenmod.freshness_factor(status, mod, now, False)
        if factor is not None:
            score *= factor
            if index > connection:
                bonus *= factor
        break  # first freshness only, as the kitchen applies it
    return score + bonus


def check_floor(tally, rebuilt):
    """"Favor Fresh Posts" raises a factor under 0.2 exactly when the
    recipe also has "Boost Trending Topics", or the page's scores were all
    zero because freshness faded every post (the fallback), and says so.
    Whether the fallback was due is worked out here from the base scores
    and the dates of the record, with no floor."""
    recipe = rebuilt.recipe
    fresh = mods(recipe, 'freshness')
    fallback = bool(rebuilt.record.get('fresh_fallback'))
    if not fresh:
        if fallback:
            tally.add('floor', 1, 1, 'the page used the freshness fallback '
                      'and the recipe has no "Favor Fresh Posts"')
        return
    now = datetime.fromisoformat(rebuilt.record['clock']['now_utc'])
    scored = [e for e in rebuilt.entries() if e['score'] is not None]
    connections = [index for index, mod in enumerate(recipe.kitchen.modifiers)
                   if mod.type == 'connection']
    if scored and connections:
        if len(connections) == 1:
            # The snapshot keeps the modifier order, so the score before the
            # floor is exact: base x freshness, plus the bonus scaled by the
            # freshness listed after it.
            # Dated posts only, as in kitchen._fallback_needed: an
            # undated/future post keeps its engagement and blocks nothing.
            def _dated(entry):
                created = status_created_at(
                    rebuilt.statuses[entry['id']], content=True)
                return created is not None and created <= now \
                    and kitchenmod.freshness_factor(
                        rebuilt.statuses[entry['id']], fresh[0], now,
                        False) is not None

            dated = [entry for entry in scored if _dated(entry)]
            needed = (not kitchenmod.has_trending(recipe)
                      and any(entry['score']['base'] > 0 for entry in dated)
                      and all(pre_floor_score(
                          entry, rebuilt.statuses[entry['id']], recipe, now,
                          connections[0]) == 0 for entry in dated))
            tally.add('floor', 1, fallback != needed,
                      'the freshness fallback is %s, and the ordered scores '
                      'say it %s be' % ('recorded' if fallback
                                        else 'not recorded',
                                        'must not' if fallback else 'must'))
        else:
            tally.add('floor', 1, 0, 'not judged: several Connections '
                      'modifiers, whose bonuses are recorded as one sum')
    elif scored:
        rows = [(e['score']['base'], contract.expected_fresh_factor(
            rebuilt.statuses[e['id']], recipe, now, False)) for e in scored]
        tally.add('floor', 1, fallback != contract.fresh_fallback_wanted(
            recipe, rows), 'the freshness fallback is %s, and the scores '
            'say it %s be' % ('recorded' if fallback else 'not recorded',
                              'must not' if fallback else 'must'))
    elif fallback:
        # A claim with no scored post to base it on is as wrong as one the
        # scores do not support (a page that scored nothing used no floor).
        tally.add('floor', 1, 1, 'the page used the freshness fallback and '
                  'scored no post')
    trending = kitchenmod.has_trending(recipe) or fallback
    for entry in rebuilt.entries():
        if entry['score'] is None:
            continue
        status = rebuilt.statuses[entry['id']]
        # The first freshness modifier only, as the kitchen applies it.
        wanted = kitchenmod.freshness_factor(status, fresh[0], now, trending)
        wanted = 1.0 if wanted is None else wanted
        lifted = trending and kitchenmod.floor_applied(
            status, fresh[0], now)
        score = entry['score']
        bad = (score['fresh'] != wanted
               or bool(score.get('fresh_floor')) != bool(lifted)
               or (trending and len(fresh) == 1
                   and not contract.floor_holds(True, score['fresh'], lifted)))
        tally.add('floor', 1, bad, '%s: freshness %r, floor %s' % (
            tail(entry['id']), score['fresh'], score.get('fresh_floor')))
