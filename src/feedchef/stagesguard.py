# SPDX-License-Identifier: GPL-3.0-or-later
"""The final contract guard, split from the stage orchestration.

The guard is the last line of defence: every promise of the recipe is
asked again of the posts about to be returned, independently of the stage
that was supposed to enforce it. It is here rather than in ``stages.py``
because the page-level promises (``contract.LIST_IDS``) made that module
the longest of the Feed Chef core; the stage code imports this one, the
tests never do.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from . import contract
from .audit import NULL
from .recipe import FeedRecipe

if TYPE_CHECKING:
    from .decisionlog import FeedDecisionLogger
    from .stages import _Judge

log = logging.getLogger('babble.feedchef')


def check_promises(engine, recipe: FeedRecipe, ordered: list[dict[str, Any]],
                   judge: _Judge, logger: FeedDecisionLogger,
                   native_bluesky: bool = False, audit=NULL,
                   facts: contract.ListFacts | None = None,
                   follow=None
                   ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The final contract guard: every promise of the recipe, checked
    again on every post about to be returned, independently of the
    stages. A violator is dropped and recorded; it means a stage is
    wrong. *follow* is the page's follow-graph snapshot (None: read the
    cache now)."""
    reach = recipe.pantry.network_reach
    follow_ids = None
    degrees = None
    if contract.reach_kind(reach) == 'follows':
        snapshot = follow if follow is not None \
            else engine.reach.cache_snapshot()
        # A frozenset once: violations is called for every post and would
        # copy the set each time.
        follow_ids = (frozenset(snapshot.following_ids)
                      if snapshot.following_ids is not None else None)
        degrees = snapshot.degrees
    kept = []
    dropped: dict[str, int] = {}
    for status in ordered:
        broken = contract.violations(
            recipe, status, follow_ids=follow_ids,
            self_id=engine.self_account_id, sentiment=judge,
            native_bluesky=native_bluesky, degrees=degrees)
        audit.guard_verdict(str(status.get('id') or ''), broken)
        if not broken:
            kept.append(status)
            continue
        post_id = str(status.get('id') or '')
        for promise_id in broken:
            dropped[promise_id] = dropped.get(promise_id, 0) + 1
            logger.add_error('contract:%s:%s' % (promise_id, post_id))
            log.warning(
                'feedchef: contract %s broken by post %s: a stage let '
                'it through; dropped', promise_id, post_id)
    if facts is not None:
        kept = _guard_list(recipe, kept, facts, logger, audit,
                           dropped)
    return kept, {'checked': len(ordered), 'dropped': dropped}


def _guard_list(recipe, kept, facts, logger, audit, dropped):
    """The promises about the page as a whole (``contract.LIST_IDS``),
    asked of the posts that kept their own; a violator is dropped and
    recorded the same way."""
    protected = frozenset(facts.protected or ())
    for promise_id in contract.heat_violations(
            recipe, facts.heat, protected=protected):
        dropped[promise_id] = dropped.get(promise_id, 0) + 1
        logger.add_error('contract:%s' % promise_id)
        log.warning('feedchef: contract %s broken by the heat cut of '
                    'the page', promise_id)
    # No overrun to police: the cut judges the unprotected posts only
    # (``apply_heat``), so a protected post is never hidden by heat — a
    # protected post that is absent was removed by a hard diet, reach or
    # viewer-hide rule, which the heat promises say nothing about (D6).
    broken = contract.list_violations(recipe, kept, facts)
    if not broken:
        return kept
    for status in kept:
        post_id = str(status.get('id') or '')
        for promise_id in broken.get(post_id, ()):
            dropped[promise_id] = dropped.get(promise_id, 0) + 1
            logger.add_error('contract:%s:%s' % (promise_id, post_id))
            log.warning(
                'feedchef: contract %s broken by post %s: a stage let '
                'it through; dropped', promise_id, post_id)
        if post_id in broken:
            audit.guard_verdict(post_id, broken[post_id])
    return [status for status in kept
            if str(status.get('id') or '') not in broken]
