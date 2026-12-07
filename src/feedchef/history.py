# SPDX-License-Identifier: GPL-3.0-or-later
"""The recipe's recent audit records and what is made of them (no widgets,
standard library only; meant to run on a worker, never on the main thread).

The decision log keeps the audit record of every page it cooked
(``decisionlog``). The health badge of a recipe, the Kitchen Report's
quality section and the alert all read the last cooks from there, so a
recipe that is not open has a badge too. The cook on screen is also handed in
(its records are in memory and, between the cook and the write, may not be on
disk yet); a record that is both is counted once.
"""

from __future__ import annotations

import json
import logging
from typing import Any, NamedTuple

from . import advice, decisionlog, health, quality
from .recipe import FeedRecipe

log = logging.getLogger('babble.feedchef')
# The recipes whose logs could not be judged, so that each is said once.
_said: set[str] = set()


class Analysis(NamedTuple):
    health: health.Health
    # quality.assess_pages of the cook on screen, or None without one.
    metrics: dict[str, Any] | None
    recommendations: list[advice.Recommendation]
    fresh_fallback: bool


def _shaped(record: Any) -> bool:
    """Whether *record* has the shape the quality code reads: a log that
    was edited, truncated or written by something else is left out rather
    than allowed to break the numbers of a recipe."""
    if not isinstance(record, dict):
        return False
    posts = record.get('posts')

    def plain(row, keys):
        return all(row.get(key) is None or isinstance(row[key], dict)
                   for key in keys)

    def text_or_none(row, key):
        return row.get(key) is None or isinstance(row[key], str)

    def scalar(row, key):
        return row.get(key) is None or isinstance(
            row[key], (str, int, float, bool))

    def removal_shaped(removal):
        # A removal names its stage and reason; ``{}`` is no removal.
        return not removal or (
            isinstance(removal.get('stage'), str)
            and text_or_none(removal, 'reason')
            and (removal.get('also') is None
                 or isinstance(removal['also'], list)))

    def mods_shaped(recipe):
        snapshot = (recipe or {}).get('snapshot')
        kitchen = (snapshot or {}).get('kitchen') if isinstance(
            snapshot, dict) else None
        return (snapshot is None or isinstance(snapshot, dict)) and (
            kitchen is None or isinstance(kitchen, dict)
            and (kitchen.get('modifiers') is None
                 or isinstance(kitchen['modifiers'], list)))

    heat = record.get('heat')
    by_reason = (record.get('summary') or {}).get('by_reason') \
        if isinstance(record.get('summary'), dict) else None
    return (plain(record, ('outcome', 'recipe', 'clock', 'summary', 'merge',
                           'cluster'))
            and all(scalar(record, key)
                    for key in ('cook_id', 'page_index', 'hop'))
            and text_or_none(record.get('outcome') or {}, 'status')
            and text_or_none(record.get('recipe') or {}, 'hash')
            and mods_shaped(record.get('recipe'))
            and (heat is None or isinstance(heat, list)
                 and all(isinstance(row, dict) for row in heat))
            and (by_reason is None or isinstance(by_reason, dict))
            and (posts is None or isinstance(posts, list)
                 and all(isinstance(p, dict) for p in posts))
            and all(plain(p, ('facts', 'rules', 'removal', 'score', 'sent',
                              'follow', 'cluster'))
                    and removal_shaped(p.get('removal'))
                    for p in posts or ()))


def _read(path: str) -> dict[str, Any] | None:
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            record = (json.load(handle) or {}).get('audit')
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    return record if _shaped(record) else None


def _records(files: list[list[str]]) -> list[dict[str, Any]]:
    return [r for cook in files for r in map(_read, cook) if r is not None]


def load_records(recipe_id: str, cooks: int = health.WINDOW, *,
                 account_key: str) -> list[dict[str, Any]]:
    """The audit records of the last *cooks* cooks of a recipe of one
    account, oldest first; a log that cannot be read or has no record is
    left out."""
    return _records(decisionlog.recent_cooks_many(
        [recipe_id], cooks, account_key=account_key)[recipe_id])


def _key(record: dict[str, Any]) -> tuple:
    recipe = record.get('recipe')
    return (record.get('cook_id'), record.get('page_index'),
            record.get('hop'),
            recipe.get('hash') if isinstance(recipe, dict) else None)


def merged(recipe_id: str, live=(), *, account_key: str) -> list[dict[str, Any]]:
    """The records on disk and the live ones, a page once (the live one
    stands)."""
    live = list(live)
    seen = {_key(record) for record in live}
    return [record for record in load_records(recipe_id, account_key=account_key)
            if _key(record) not in seen] + live


def _unjudged(recipe_id: str) -> None:
    """Say once that the logs of *recipe_id* could not be judged (called
    from an ``except`` block, for the traceback)."""
    if recipe_id not in _said:
        _said.add(recipe_id)
        log.warning('feedchef: the logs of recipe %s could not be '
                    'judged', recipe_id, exc_info=True)


def health_of(recipe_id: str, live=(), *, account_key: str) -> health.Health:
    """The health of a recipe from its logs and the live records (which
    are held to the same shape as the ones on disk); logs that cannot be
    judged are Unknown, said once."""
    try:
        return health.assess(quality.summaries(merged(
            recipe_id, [r for r in live if _shaped(r)],
            account_key=account_key)))
    except Exception:
        _unjudged(recipe_id)
        return health.assess([])


def health_map(recipe_ids, *, account_key: str) -> dict[str, health.Health]:
    """The health of each recipe, from the logs alone. The folder is read
    once; a recipe whose logs cannot be judged is Unknown (and said once),
    and never takes the others with it."""
    recipe_ids = list(recipe_ids)
    files = decisionlog.recent_cooks_many(recipe_ids, health.WINDOW,
                                         account_key=account_key)
    found = {}
    for recipe_id in recipe_ids:
        try:
            found[recipe_id] = health.assess(
                quality.summaries(_records(files[recipe_id])))
        except Exception:
            _unjudged(recipe_id)
            found[recipe_id] = health.assess([])
    return found


def analyze(recipe: FeedRecipe, live, others=None, *,
            account_key: str) -> Analysis:
    """Everything the quality section needs: the health of *recipe*, the
    metrics of the cook on screen (*live*, its records) and the advice
    for it (judged against *others*, the reader's other recipes)."""
    live = [record for record in live if _shaped(record)]
    try:
        found = quality.assess_pages(live) if live else None
        if found is not None and not found['pages']:
            found = None
        return Analysis(
            health_of(recipe.id, live, account_key=account_key), found,
            advice.recommend(recipe, found, list(others or ()) or None),
            any(record.get('fresh_fallback') for record in live
                if (record.get('outcome') or {}).get('status')
                in quality.SHOWN))
    except Exception:
        _unjudged(recipe.id)
        return Analysis(health.assess([]), None, [], False)
