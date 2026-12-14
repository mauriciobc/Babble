# SPDX-License-Identifier: GPL-3.0-or-later
"""What the audit record is made of and does not change: the schema and
engine revision, the text cap, and the three small functions that name a
stage, a recipe and a text. A leaf (no import of ``audit`` or
``auditbuild``), so both import it at load time; ``audit`` re-exports
these names for its callers."""

from __future__ import annotations

import hashlib
import json

from .recipe import FeedRecipe, recipe_to_dict

SCHEMA = 2
# Bumped by hand whenever the meaning of a stage changes; a replay refuses
# a record made by another revision unless it is forced. 11: the heat cut
# reads the unprotected posts of a recomposition (``judged`` rows) and its
# floor is four posts. 12: the connection bonus is added after every
# multiplier (the recipe order cannot change it) and the freshness floor
# of 0.2 is unconditional (no page-wide all-zero fallback); a replay of an
# older log would re-cook it with the new math and mismatch instead of
# saying why. 13: the heat step-down counts the protected posts of a
# recomposition toward the page minimum, and a server-trending tag needs
# one real author to enter the tag heat. 14: score is
# (ln(1+b+bonus)+0.5)·F·min(T·sent, 2.386); F is hyperbolic (γ=1.5)
# with no floor; T is at most 2; the connection bonus sits inside the
# log; hot_lift is gone; the heat cut reads its percent as an exact
# decimal (18.4 % of 375 hides 69, not 68). 15: the heat cut hides a
# clamped count (no step-down) and says when the page floor trimmed it;
# the Popular badge is strictly above the 90th percentile of scores
# above 0; the pantry keeps the newest wrapper of each content id.
# 16: fuzzy relevance matches a whole word by trigram Jaccard (at least
# 0.5, weight 0.5 * similarity * score) instead of a bag of character
# trigrams, and a focus counts as matched only when some post reaches
# relevance 0.05. 17: grouping starts at two posts; k is
# clamp((n + 5) // 10, 1, 5); the round-robin keeps at least four posts
# when the page has them, and cluster_cap allows that spill. 18: the
# freshness fade is the plain hyperbola (γ=1.0) with half the fade-out
# as its half-life; 19 makes the fade-out itself the half-life.
# Revisions 14 through 17 re-read with γ=1.5.
ENGINE_REV = 19

# Where a stored record's meaning changes. Readers of old records compare
# against these names, never a bare number: the live path uses ENGINE_REV,
# and a boundary is a compatibility contract, not a tuning knob. The comment
# above names the behaviour at each revision.
REV_FLOOR_UNCONDITIONAL = 12  # linear fade, the 0.2 floor every time
REV_HEAT_JUDGED = 13          # the heat cut judges unprotected posts
REV_LOG_SCORE = 14            # log engagement, hyperbolic fade, no floor
REV_HEAT_CLAMP = 15           # clamped exact heat cut
REV_CLUSTER_SMOOTH = 17       # two-post grouping and the keep floor
REV_FRESH_PLAIN = 18          # γ=1 freshness fade (14-17: γ=1.5)
REV_FRESH_HALF = 19           # the fade-out is the half-life (18: τ=decay/2)

# The stripped text kept per post in the sidecar.
TEXT_CAP = 2000

_STAGES = {'reach_not_followed': 'reach', 'viewer_hide': 'viewer',
           'heat_cut': 'kitchen', 'author_cap': 'kitchen',
           'cluster_cap': 'kitchen', 'instance_cap': 'kitchen'}


def stage_of(reason: str) -> str:
    if reason.startswith('pantry_'):
        return 'pantry'
    return _STAGES.get(reason) or reason.partition(':')[0]


def text_digest(text: str, spoiler: str) -> str:
    """sha256 of the text and the spoiler exactly as the sidecar keeps
    them: the proof that the sidecar is the one this record was made with."""
    return hashlib.sha256(
        (text + '\0' + spoiler).encode('utf-8')).hexdigest()


def recipe_hash(recipe: FeedRecipe) -> str:
    """sha256 of the recipe as the same canonical JSON everywhere."""
    text = json.dumps(recipe_to_dict(recipe), sort_keys=True,
                      separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()
