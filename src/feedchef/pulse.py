# SPDX-License-Identifier: GPL-3.0-or-later
"""The pulse journal: what a timeline looked like at each refresh, for
the adaptive-baseline gate (``Docs/feed-chef-pulse-plan.md``).

One JSON line per committed first page (``CookMode.FIRST``, page 0, hop
0) and per committed recomposition (``CookMode.RECOMPOSE``, page 0): how
many posts arrived, how hot their tags were against the recipe's
threshold, and which words two or more people used in the new posts.
It is observe-only: nothing here changes a post, an order, a score or an
audit record, and no ranking code reads the journal.

``observe`` runs at the end of ``stages.cook`` and only builds the line
(kept on ``FeedResult.pulse``). ``commit`` writes it from the feed
source's commit point, so a refresh that is refused, superseded or
cancelled writes nothing (its delta would be fetched and counted again).
A peek, an older page, a window emission, a live cook and a replay never
build a line: they are not named FIRST/RECOMPOSE with a delta.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any

from . import decisionlog
from . import kitchen as kitchenmod
from . import kitchenfactors
from . import optimizer
from .auditconst import ENGINE_REV
from .recipe import BUZZ_DEFAULT, buzz_threshold
from .textutil import (account_of, content_of, status_created_at, strip_html,
                       text_tokens)

log = logging.getLogger('babble.feedchef')

VERSION = 1
MAX_TOKENS = 40
# An anchor in Mastodon HTML is a mention, a hashtag or a link: its text
# is a handle, a tag or an address, never words of the post.
_ANCHOR = re.compile(r'<a\b[^>]*>.*?</a\s*>', re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class Delta:
    """What a recomposition counted as new: the wrapper ids (*ids*), the
    ones the scope delta brought (*scope_ids*, the rest came from the
    hashtag and focus deltas), and whether the scope delta hit its page
    cap (*truncated*: the count is a lower bound)."""

    ids: frozenset[str] = frozenset()
    scope_ids: frozenset[str] = frozenset()
    truncated: bool = False


def _sid(status: dict[str, Any]) -> str:
    return str(status.get('id') or '')


def _pct(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile *q* (0-1) of *values*, one decimal."""
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))
    return round(ordered[index], 1)


def _minutes(now: datetime, created) -> float | None:
    if created is None:
        return None
    return max(0.0, (now - created).total_seconds() / 60.0)


def theta_of(recipe) -> float | None:
    """The heat threshold the kitchen's trending modifier applies (the
    first one, as the kitchen keeps one multiplier per type): a value at
    or under 0 is ``BUZZ_DEFAULT``; None without a trending modifier or
    for a threshold that never fires (non-finite)."""
    for mod in recipe.kitchen.modifiers:
        if mod.type != 'trending':
            continue
        try:
            value = float(buzz_threshold(mod.growth_threshold) or 0)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(value):
            return None
        return round(value if value > 0 else BUZZ_DEFAULT, 3)
    return None


def _trends(future):
    """The server trends if the kitchen's future already answered, else
    None (unknown). Never waits: the kitchen gave it up to 5 s."""
    if future is None:
        return kitchenmod.EMPTY_TRENDS
    try:
        if not future.done():
            return None
        server = future.result(timeout=0)
    except Exception:
        return None
    return None if getattr(server, 'partial', False) else server


def post_text(status: dict[str, Any]) -> str:
    """The words of a post for the token count: its body with mention,
    hashtag and link anchors removed, its content warning and alt texts."""
    content = content_of(status)
    body = _ANCHOR.sub(' ', content.get('content') or '')
    parts = [body.replace('<', ' <'), content.get('spoiler_text') or '']
    for media in content.get('media_attachments') or []:
        if isinstance(media, dict):
            parts.append(media.get('description') or '')
    return strip_html(' '.join(parts))


def tokens(posts: list[dict[str, Any]]) -> tuple[list[list], int]:
    """The shared words of *posts*: ``([token, posts, authors, max share],
    ...)`` for tokens in two or more posts by two or more content authors,
    most posts first then by token, at most ``MAX_TOKENS``; and how many
    met the bar. One post per content id; direct posts are left out; a
    boost counts the boosted post's author."""
    seen: set[str] = set()
    counts: dict[str, dict[str, int]] = {}
    for status in posts:
        content = content_of(status)
        if 'direct' in (status.get('visibility'), content.get('visibility')):
            continue
        key = str(content.get('id') or _sid(status))
        if not key or key in seen:
            continue
        seen.add(key)
        author = str(account_of(status).get('id') or '')
        words = set(text_tokens(post_text(status)))
        for tag in content.get('tags') or []:
            name = str((tag or {}).get('name') or '').lower()
            if name:
                words.add('#' + name)
        for word in words:
            by_author = counts.setdefault(word, {})
            by_author[author] = by_author.get(author, 0) + 1
    rows = []
    for word, by_author in counts.items():
        total = sum(by_author.values())
        real = [name for name in by_author if name]
        if total < 2 or len(real) < 2:
            continue
        share = max(by_author.values()) / total
        rows.append([word, total, len(real), round(share, 2)])
    rows.sort(key=lambda row: (-row[1], row[0]))
    return rows[:MAX_TOKENS], len(rows)


def heat_fields(posts, server, now, theta) -> tuple[dict, dict]:
    """``tags`` (local heats with no server trends, server tags removed)
    and ``hot``: posts at or over *theta*, server-tag and server-status
    posts (the server counts are None when *server* is unknown), and
    ``head5``, the best-tag heat the top 5% of posts reach (the threshold
    that would make 5% of the page hot; 0 when fewer posts are hot)."""
    heat = kitchenmod.local_tag_heat(posts, kitchenmod.EMPTY_TRENDS, now)
    server_tags = set(server.trending_hashtags) if server else set()
    for name in server_tags:
        heat.pop(name, None)
    values = sorted(heat.values())
    tags = {'count': len(values), 'p50': _pct(values, 0.5),
            'p90': _pct(values, 0.9),
            'max': round(values[-1], 1) if values else None}
    local = tag_posts = status_posts = 0
    trending_ids = server.trending_status_ids if server else set()
    best = []
    for status in posts:
        content = content_of(status)
        best.append(kitchenfactors.tag_trend(status, heat))
        if theta is not None and best[-1] >= theta:
            local += 1
        names = {str((tag or {}).get('name') or '').lower()
                 for tag in content.get('tags') or []}
        if names & server_tags:
            tag_posts += 1
        if str(content.get('id') or '') in trending_ids:
            status_posts += 1
    hot = {'local': local if theta is not None else None,
           'server_tag': tag_posts if server is not None else None,
           'server_status': status_posts if server is not None else None,
           'head5': round(sorted(best, reverse=True)[
               max(0, math.ceil(0.05 * len(best)) - 1)], 2) if best else None}
    return tags, hot


def entry(*, now: datetime, mode: str, recipe, arm, posts, new_posts,
          new_scope: int, truncated: bool, server, theta) -> dict[str, Any]:
    """The journal line of one cook, from plain inputs: *posts* is what
    the kitchen received, *new_posts* the new ones among them, *server*
    the trends (None: unknown)."""
    arrivals = [m for m in (_minutes(now, status_created_at(s, content=False))
                            for s in new_posts) if m is not None]
    ages = [m for m in (_minutes(now, status_created_at(s))
                        for s in new_posts) if m is not None]
    engaged = [b for b in (kitchenmod.base_score(s) for s in posts) if b > 0]
    tags, hot = heat_fields(posts, server, now, theta)
    tok, tok_total = tokens(new_posts)
    epoch = now.timestamp()
    return {
        'v': VERSION, 't': round(epoch, 3),
        'hour': datetime.fromtimestamp(epoch).hour, 'mode': mode,
        'recipe': recipe.id, 'ident': optimizer.identity(recipe)[:16],
        'arm': arm, 'rev': ENGINE_REV, 'n': len(posts),
        'new': len(new_posts), 'new_scope': new_scope,
        'new_tag': len(new_posts) - new_scope, 'trunc': int(bool(truncated)),
        'arr': {'p10': _pct(arrivals, 0.1), 'p50': _pct(arrivals, 0.5),
                'p90': _pct(arrivals, 0.9),
                'span': round(max(arrivals) - min(arrivals), 1)
                if arrivals else None},
        'age50': _pct(ages, 0.5),
        'boosts': sum(1 for s in new_posts if isinstance(s.get('reblog'),
                                                           dict)),
        'eng': {'count': len(engaged), 'p50': _pct(engaged, 0.5)},
        'theta': theta, 'tags': tags, 'hot': hot,
        'tok': tok, 'tok_total': tok_total,
    }


def _sampled(args, delta: Delta | None) -> str | None:
    """The mode to sample, or None: a first page named FIRST (page 0, hop
    0, no peek, no cursor), or a page-0 recomposition with its delta."""
    from .stages import CookMode
    if args.peek or args.page_index:
        return None
    if args.mode == CookMode.FIRST and delta is None \
            and not args.hop and not args.max_id:
        return CookMode.FIRST
    if args.mode == CookMode.RECOMPOSE and delta is not None:
        return CookMode.RECOMPOSE
    return None


def observe(ctx, pantry, posts, trends_future,
            delta: Delta | None = None) -> dict[str, Any] | None:
    """The line for ``FeedResult.pulse``, or None when this cook is not
    sampled (or the decision log is off). *posts* is what the kitchen
    received. Never raises and never changes *posts*."""
    try:
        mode = _sampled(ctx.args, delta)
        if mode is None or not ctx.logger.persistent:
            return None
        posts = list(posts)
        if delta is None:
            new_posts = posts
            scope_ids = {_sid(s) for s in pantry.scope_items}
        else:
            new_posts = [s for s in posts if _sid(s) in delta.ids]
            scope_ids = delta.scope_ids
        variant = ctx.args.variant
        return entry(
            now=ctx.now, mode=mode, recipe=ctx.recipe,
            arm=variant.get('id') if isinstance(variant, dict) else None,
            posts=posts, new_posts=new_posts,
            new_scope=sum(1 for s in new_posts if _sid(s) in scope_ids),
            truncated=bool(delta and delta.truncated),
            server=_trends(trends_future), theta=theta_of(ctx.recipe))
    except Exception:
        log.debug('feedchef: pulse line not built', exc_info=True)
        return None


def commit(engine, result) -> None:
    """Write *result*'s line (once) on the engine's background worker,
    for the generation its cook began in: the feed source calls it where
    it commits a shown page."""
    line = getattr(result, 'pulse', None)
    if not line:
        return
    result.pulse = None
    work = partial(decisionlog.journal_pulse,
                   getattr(engine, 'account_key', None), line,
                   getattr(getattr(result, 'logger', None),
                           'generation', None))
    background = getattr(engine, 'run_background', None)
    if background is not None:
        background(work)
    else:
        work()
