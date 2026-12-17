# SPDX-License-Identifier: GPL-3.0-or-later
"""The per-post factors of a Feed Chef score, split from the page stages.

``kitchen`` orders and cuts a page; the arithmetic of engagement,
freshness, sentiment, trend and connection lives here so the page module
stays a stage table and the constants have one home. Everything is pure
and display-free; the kitchen's tests import through ``kitchen``'s public
names, which this module provides.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from .recipe import (BUZZ_DEFAULT, Modifier, buzz_threshold,
                     connection_points)
from .textutil import (account_of, content_of, parse_count,
                       status_created_at)

_HALF_LIFE_HOURS = 12.0
_DECAY = math.log(2) / _HALF_LIFE_HOURS
_SERVER_TAG_BOOST = 1.5
_MAX_CONNECTION_BONUS = 1_000_000.0  # stored points, before /25
EPSILON = 0.5
# The fade is the plain hyperbola (γ = 1): a heavy tail keeps an old
# engaged post visible, and the fade-out is the half-life.
FRESH_GAMMA = 1.0
# τ/h so F(h) = 0.5: 1 / (2^(1/γ) - 1); 1.0 for the plain hyperbola,
# whose half-life is the stored fade-out.
FRESH_TAU_PER_H = 1.0 / (2.0 ** (1.0 / FRESH_GAMMA) - 1.0)
TREND_CAP = 2.0
# T times sentiment stays under one reaction over none.
BOOST_CAP = (math.log1p(1.0) + EPSILON) / EPSILON * (1.0 - 1e-6)
TREND_HEAT_SLOPE = 0.5
SERVER_TREND = 1.35


def base_score(status: dict[str, Any]) -> float:
    """Engagement (fav x 1 + boosts x 2.5 + replies x 1.5), counts via
    ``parse_count``: malformed is 0, never a cancellation/exception."""
    content = content_of(status)
    fav = parse_count(content.get('favourites_count')
                      if content.get('favourites_count') is not None
                      else content.get('favouritesCount'))[0]
    reblog = parse_count(content.get('reblogs_count')
                         if content.get('reblogs_count') is not None
                         else content.get('reblogsCount'))[0]
    reply = parse_count(content.get('replies_count')
                        if content.get('replies_count') is not None
                        else content.get('repliesCount'))[0]
    return fav * 1.0 + reblog * 2.5 + reply * 1.5


def _age_minutes(status: dict[str, Any],
                 now: datetime | None = None) -> float:
    created = status_created_at(status, content=True)
    if created is None:
        return 0.0
    now = now or datetime.now(timezone.utc)
    return (now - created).total_seconds() / 60.0


def freshness_factor(status: dict[str, Any], mod: Modifier,
                     now: datetime | None = None) -> float | None:
    """Plain hyperbolic fade ``(1 + age/τ)^(-1)`` with ``τ = decay``:
    the fade-out is the half-life. None when decay is not a positive
    finite number. Age is minutes since the content's date (a boost
    keeps the boosted post's); a future or missing date is 0. No floor:
    the factor shrinks toward 0 and stays above it."""
    try:
        decay = float(mod.decay_minutes or 360)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(decay) or decay <= 0:
        return None
    age = _age_minutes(status, now)
    if not math.isfinite(age) or age < 0:
        age = 0.0
    # The fade-out is the half-life. A subnormal fade can round to 0.
    tau = FRESH_TAU_PER_H * decay
    if not tau > 0.0:
        return 1.0 if age == 0.0 else math.ldexp(1.0, -1022)
    ratio = age / tau
    if not math.isfinite(ratio) or ratio < 0:
        ratio = math.inf
    factor = math.exp(-FRESH_GAMMA * math.log1p(min(ratio, 1e300)))
    if not factor > 0.0 or not math.isfinite(factor):
        return math.ldexp(1.0, -1022)
    return factor


def has_trending(recipe) -> bool:
    return any(mod.type == 'trending' for mod in recipe.kitchen.modifiers)


def sentiment_factor(sentiment: float, mod: Modifier) -> float | None:
    """``1 + sentiment x boost`` (boost clamped to [0, 1], non-finite
    disabling); negative posts are not penalised."""
    try:
        boost = float(mod.sentiment_boost or 0.0)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(boost) or not math.isfinite(sentiment):
        return None
    boost = max(0.0, min(1.0, boost))
    # The sentiment itself is a compound in [-1, 1] by construction;
    # clamp it too, so the factor is bounded whatever a caller passes.
    sentiment = max(-1.0, min(1.0, sentiment))
    if sentiment > 0 and boost > 0:
        return 1.0 + sentiment * boost
    return None


def local_tag_heat(statuses: list[dict[str, Any]], server,
                   now: datetime | None = None) -> dict[str, float]:
    heat: dict[str, float] = {}
    authors: dict[str, set[str]] = {}
    now = now or datetime.now(timezone.utc)
    # Oldest first (order-independent full weight), and '' is one
    # author like any other (unattributed posts cannot each count full).
    dated = []
    for position, status in enumerate(statuses):
        created = status_created_at(status, content=False)
        if created is not None:
            dated.append((created, position, status))
    for created, _position, status in sorted(dated):
        age_h = max(0.0, (now - created).total_seconds() / 3600.0)
        decay = math.exp(-_DECAY * age_h)
        if decay < 0.01:
            continue
        author = str(account_of(status, wrapper=True).get('id') or '')
        content = content_of(status)
        for tag in content.get('tags') or []:
            name = str((tag or {}).get('name') or '').lower()
            if not name:
                continue
            seen = authors.setdefault(name, set())
            amount = 1.0 * decay if author not in seen else 0.1 * decay
            seen.add(author)
            heat[name] = heat.get(name, 0.0) + amount
    cleaned = {}
    for name, value in heat.items():
        # At least two distinct real authors, or one real author with
        # heat >= 1.5 (Java's escape). The unknown author ('') counts
        # for neither: twenty unattributed posts are one identity
        # repeating, not a crowd, and must not clear the bar alone.
        # A tag on the server's own trending list skips the two-author and
        # heat gate: the server's list is the crowd evidence. It still
        # needs one real author, though: posts with no known author are
        # one identity repeating, and must not carry a tag in alone.
        real = {a for a in authors.get(name, ()) if a}
        if name in server.trending_hashtags:
            if not real:
                continue
        elif len(real) < 2 and (not real or value < 1.5):
            continue
        if name in server.trending_hashtags:
            value *= _SERVER_TAG_BOOST
        cleaned[name] = value
    return cleaned


def connection_bonus(status: dict[str, Any],
                     following_ids: frozenset[str] | set[str] | None,
                     mod: Modifier) -> float | None:
    """Extra reactions for a degree-one follow (50 stored → 2), or
    None. Added inside the log, so the bonus fades with the post."""
    if not following_ids:
        return None
    points = connection_points(mod.bonus_score, _MAX_CONNECTION_BONUS)
    if points is None:
        return None
    author = str(account_of(status).get('id') or '')
    return points if author and author in following_ids else None


def tag_trend(status: dict[str, Any], tag_heat: dict[str, float]) -> float:
    """The best heat of the tags the post carries (0: none of them is
    hot), what the trending threshold judges."""
    content = content_of(status)
    trend_score = 0.0
    for tag in content.get('tags') or []:
        name = str((tag or {}).get('name') or '').lower()
        trend_score = max(trend_score, tag_heat.get(name, 0.0))
    return trend_score


def trending_factor(status: dict[str, Any], tag_heat: dict[str, float],
                    server, mod: Modifier) -> float | None:
    """``min(2, A·B)``; None when both are 1. ``A`` grows with heat
    once it reaches the threshold; ``B`` is 1.35 for a server trend.
    A non-finite threshold never fires; non-finite heat is very high."""
    content = content_of(status)
    # A stored slider value is a heat threshold; an old slider number
    # is coerced at read time, so a recipe and its raw snapshot agree.
    threshold = buzz_threshold(mod.growth_threshold)
    try:
        threshold = float(threshold or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(threshold):
        return None
    if threshold <= 0:  # unset, None or 0: the shared buzz-30 default
        threshold = BUZZ_DEFAULT
    heat = tag_trend(status, tag_heat)
    if not math.isfinite(heat):
        heat = math.inf
    amplitude = (1.0 + TREND_HEAT_SLOPE * math.log1p(heat)
                 if heat >= threshold else 1.0)
    content_id = str(content.get('id') or '')
    server_boost = (SERVER_TREND if content_id
                    and content_id in server.trending_status_ids else 1.0)
    if amplitude == 1.0 and server_boost == 1.0:
        return None
    return min(TREND_CAP, amplitude * server_boost)
