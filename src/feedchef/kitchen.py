# SPDX-License-Identifier: GPL-3.0-or-later
"""Kitchen scoring — mashdon ``applyKitchen`` order (not Elk rank).

Math notes (inherited heuristics; see the ADR): base fav·1 +
reblog·2.5 + reply·1.5 via ``parse_count`` (the quality report's reading
too). Multiplicative modifiers apply once per type; ``connection`` is
additive and is applied after every multiplier, whatever its place in
the recipe. Every factor is finite and bounded because a stored recipe
is imported text. Scores are page-relative, which is why the audit
records every factor, not the total.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from . import cluster as clustermod
from . import heat as heatmod
from . import relevance as relevancemod
from .audit import NULL
from .contract import FRESHNESS_FLOOR
from .recipe import (BUZZ_DEFAULT, FeedRecipe, Modifier, buzz_threshold,
                     uses_connection)
from .recipe import max_per as max_per_value
from .textutil import (account_of, content_of, host_of_account, parse_count,
                       status_created_at)

_HALF_LIFE_HOURS = 12.0
_DECAY = math.log(2) / _HALF_LIFE_HOURS
_SERVER_TAG_BOOST = 1.5
_STATUS_TREND_BONUS = 5.0
# The largest trending multiplier: heat grows with the page, so an
# uncapped factor would let one hot post bury every other term. 10x is
# above the server-trending floor (1 + 5) with headroom.
TRENDING_FACTOR_CAP = 10.0
_MAX_CONNECTION_BONUS = 1_000_000.0

# D4: the most candidates a recomposition's similarity grouping runs on.
# Above it the grouping sees a deterministic subset (protected first, then
# candidate order) and every other post passes through ungrouped.
CLUSTER_LIMIT = 500


@dataclass(frozen=True)
class Protection:
    """What a recomposition must not lose, and how far it may group
    (D4/D6): heat/diversity may remove only posts outside *ids* (the
    visible set at refresh start; hard filters already ran, so a
    protected post here is one the recipe still lets in), and
    *cluster_limit* bounds grouping (None: unbounded, an ordinary cook)."""

    ids: frozenset[str] = frozenset()
    cluster_limit: int | None = None

    def holds(self, status: dict[str, Any]) -> bool:
        return str(status.get('id') or '') in self.ids


@dataclass
class ServerTrendContext:
    trending_hashtags: dict[str, float] = field(default_factory=dict)
    trending_status_ids: set[str] = field(default_factory=set)
    partial: bool = False  # one trends endpoint failed; this half is real


EMPTY_TRENDS = ServerTrendContext()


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
                     now: datetime | None = None,
                     floor: bool = True) -> float | None:
    """What freshness multiplies the score by; None: it leaves it be.
    A factor under `FRESHNESS_FLOOR` is raised to it (always: an old
    engaged post ranks below a fresh one with equal engagement, above a
    fresh one with none); pass *floor* False for the raw fade. A
    non-finite decay leaves the score be (never raise)."""
    try:
        decay = float(mod.decay_minutes or 360)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(decay) or decay <= 0:
        return None
    age = _age_minutes(status, now)
    if age < 0:
        return None
    factor = max(0.0, min(1.0, 1.0 - age / decay))
    if floor and factor < FRESHNESS_FLOOR:
        return FRESHNESS_FLOOR
    return factor


def floor_applied(status: dict[str, Any], mod: Modifier,
                  now: datetime | None = None) -> bool:
    """Whether the floor raised this post's freshness factor."""
    raw = freshness_factor(status, mod, now, floor=False)
    return raw is not None and raw < FRESHNESS_FLOOR


def has_trending(recipe: FeedRecipe) -> bool:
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


def local_tag_heat(statuses: list[dict[str, Any]],
                   server: ServerTrendContext,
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
        # A tag on the server's own trending list skips the local author
        # and noise gate entirely: the server's own trending list is the
        # crowd evidence, so no local heat or author is required at all.
        if name not in server.trending_hashtags:
            real = {a for a in authors.get(name, ()) if a}
            if len(real) < 2 and (not real or value < 1.5):
                continue
        if name in server.trending_hashtags:
            value *= _SERVER_TAG_BOOST
        cleaned[name] = value
    return cleaned


def connection_bonus(status: dict[str, Any],
                     following_ids: frozenset[str] | set[str] | None,
                     mod: Modifier) -> float | None:
    """The ``connection`` modifier's flat bonus for a degree-one follow's
    post (the boosted post's author; the viewer's own get none), or None.
    Added, not multiplied."""
    if not following_ids:
        return None
    try:
        bonus = float(mod.bonus_score if mod.bonus_score is not None else 0.0)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(bonus) or bonus <= 0:
        return None
    bonus = min(bonus, _MAX_CONNECTION_BONUS)  # the import bound, here too
    author = str(account_of(status).get('id') or '')
    return bonus if author and author in following_ids else None


def _tag_trend(status: dict[str, Any], tag_heat: dict[str, float]) -> float:
    """The best heat of the tags the post carries (0: none of them is
    hot), what the trending threshold judges."""
    content = content_of(status)
    trend_score = 0.0
    for tag in content.get('tags') or []:
        name = str((tag or {}).get('name') or '').lower()
        trend_score = max(trend_score, tag_heat.get(name, 0.0))
    return trend_score


def carries_hot_tag(status: dict[str, Any],
                    tag_heat: dict[str, float]) -> bool:
    """Whether the post carries a hot tag: the only case the lift applies."""
    return _tag_trend(status, tag_heat) > 0


def trending_factor(status: dict[str, Any], tag_heat: dict[str, float],
                    server: ServerTrendContext,
                    mod: Modifier) -> float | None:
    """What trending multiplies the score by; None: not hot. The
    threshold is absolute heat units, not a percent/growth rate; a
    non-finite threshold never triggers, and the factor is capped
    (``TRENDING_FACTOR_CAP``): heat grows with the page."""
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
    trend_score = _tag_trend(status, tag_heat)
    if not math.isfinite(trend_score):
        trend_score = TRENDING_FACTOR_CAP
    content_id = str(content.get('id') or '')
    if content_id and content_id in server.trending_status_ids:
        trend_score += _STATUS_TREND_BONUS
    if trend_score >= threshold:
        return min(1.0 + trend_score, TRENDING_FACTOR_CAP)
    return None


def apply_heat(statuses: list[dict[str, Any]], scores: dict[str, float],
               mod: Modifier, protected_ids: frozenset[str] | set[str] | None = None
               ) -> list[dict[str, Any]]:
    """Hide exactly floor(P x n' / 100) of the n' posts the cut judges:
    the ones with the lowest score, the older first among equals, and
    never all of them (a batch of one is never emptied). The rest keep
    their order.

    On an ordinary page the cut judges every post (n' == n). On a
    recomposition (D6) *protected_ids* are the posts already on screen:
    the cut judges only the new, unprotected posts — a protected post is
    neither counted in n' nor ever hidden, so the screen is not emptied."""
    protected = protected_ids or frozenset()
    candidates = [item for item in statuses
                  if str(item.get('id') or '') not in protected] \
        if protected else statuses
    hide = heatmod.hidden_count(mod.percentile_threshold, len(candidates))
    if hide <= 0 or not candidates:
        return statuses

    def weakest(item):
        created = status_created_at(item, content=True) or _NO_DATE
        return (scores.get(str(item.get('id')), 0.0), created, _id_key(item))

    hidden = {id(item) for item in sorted(candidates, key=weakest)[:hide]}
    return [item for item in statuses if id(item) not in hidden]


def author_key(status: dict[str, Any]) -> str:
    """The person a post counts for in "Limit Posts per Person": the
    account that put it in the feed, so a boost counts for the booster
    (Java does the same), not for the author of the boosted post."""
    return str(account_of(status, wrapper=True).get('id') or '')


def instance_key(status: dict[str, Any]) -> str:
    """The server a post counts for in the 'instance' dimension of the
    cap: the host of the account that put it in the feed (as for the
    person), '' when it has none (such a post is never capped, as in Java)."""
    return host_of_account(account_of(status, wrapper=True))


def diversity_dimensions(mod: Modifier) -> tuple[bool, bool]:
    """(by person, by server): what a diversity modifier caps. A modifier
    with no dimensions caps the person, as in Java."""
    dimensions = mod.diversity_dimensions or ['author']
    return 'author' in dimensions, 'instance' in dimensions


def diversity_pass(statuses: list[dict[str, Any]], mod: Modifier,
                   counts: dict[str, int] | None = None,
                   instance_counts: dict[str, int] | None = None,
                   protected_ids: frozenset[str] | set[str] | None = None
                   ) -> tuple[list[dict[str, Any]], dict[int, str]]:
    """The posts the cap keeps, and the reason each of the others was
    removed for (``id(post)`` -> 'author_cap' or 'instance_cap'). A post
    is kept while its person, and its server when the modifier caps those,
    each have fewer than ``max_per_cluster`` kept posts, so only a kept
    post is counted.

    A post in *protected_ids* (a recomposition, D6) is always kept and
    counts toward both caps; only unprotected posts are removed. The
    guarded recomposition allows the cap to be overrun that way, and the
    guard is told which posts are protected."""
    max_per = max_per_value(mod.max_per_cluster)
    by_person, by_server = diversity_dimensions(mod)
    protected = protected_ids or frozenset()
    people = dict(counts or {})
    servers = dict(instance_counts or {})
    kept = []
    removed: dict[int, str] = {}
    for status in statuses:
        author = author_key(status)
        server = instance_key(status) if by_server else ''
        spared = str(status.get('id') or '') in protected
        if not spared and by_person and people.get(author, 0) >= max_per:
            removed[id(status)] = 'author_cap'
            continue
        if not spared and server and servers.get(server, 0) >= max_per:
            removed[id(status)] = 'instance_cap'
            continue
        if by_person:
            people[author] = people.get(author, 0) + 1
        if server:
            servers[server] = servers.get(server, 0) + 1
        kept.append(status)
    return kept, removed


def tally_authors(statuses: list[dict[str, Any]],
                  counts: dict[str, int] | None = None) -> dict[str, int]:
    """*counts* plus one for each post of each person in *statuses*."""
    total = dict(counts or {})
    for status in statuses:
        author = author_key(status)
        total[author] = total.get(author, 0) + 1
    return total


def tally_instances(statuses: list[dict[str, Any]],
                    counts: dict[str, int] | None = None) -> dict[str, int]:
    """*counts* plus one for each post of each server in *statuses* (a post
    with no server is not counted)."""
    total = dict(counts or {})
    for status in statuses:
        server = instance_key(status)
        if server:
            total[server] = total.get(server, 0) + 1
    return total


def _id_key(status: dict[str, Any]) -> tuple[int, Any]:
    """Ids compare as integers when they are digits (Mastodon), else as
    text; a tie in time or score then breaks the same way every run."""
    sid = str(status.get('id') or '')
    return (1, int(sid)) if sid.isdigit() else (0, sid)


_NO_DATE = datetime.min.replace(tzinfo=timezone.utc)


def order_statuses(statuses: list[dict[str, Any]], scores: dict[str, float],
                   base_sort: str) -> list[dict[str, Any]]:
    """'chronological': newest first by the created_at of the post the
    reader sees (posts without a date last, in arrival order), ties by id,
    newest id first. Otherwise: highest final score first, ties newest
    first, then by id."""
    if base_sort == 'chronological':
        with_date = []
        without = []
        for item in statuses:
            created = status_created_at(item, content=True)
            if created is None:
                without.append(item)
            else:
                with_date.append((created, _id_key(item), item))
        with_date.sort(key=lambda row: (row[0], row[1]), reverse=True)
        return [row[2] for row in with_date] + without

    def key(item):
        created = status_created_at(item, content=True) or _NO_DATE
        return (scores.get(str(item.get('id')), 0.0), created, _id_key(item))

    return sorted(statuses, key=key, reverse=True)


def _tie_key(status: dict[str, Any]) -> tuple:
    """(date, id) of the post the reader sees: the larger, the newer."""
    return (status_created_at(status, content=True) or _NO_DATE,
            _id_key(status))


class _Page:
    """What the modifier handlers of one ``score_statuses`` call share:
    the posts, the recipe's clock and trends, and what the stages have
    made so far (``working``, ``ordered``, ``scores``, ``meta``)."""

    def __init__(self, statuses, recipe, server, sentiment_by_id,
                 author_counts, instance_counts, now, audit, protection,
                 following_ids=None):
        self.statuses = statuses
        self.recipe = recipe
        self.server = server
        self.sentiment_by_id = sentiment_by_id
        self.author_counts = author_counts
        self.instance_counts = instance_counts
        # The people the viewer follows (degree one) for "connections";
        # None when the list is not known (the bonus then does nothing).
        self.following_ids = following_ids
        self.now = now
        self.audit = audit
        self.protection = protection
        self.scores: dict[str, float] = {}
        self.meta: dict[str, Any] = {
            'heat_steps': [], 'fire': None, 'cluster': None,
            # What the final guard checks the page against
            # (contract.ListFacts): each post's freshness
            # factor and whether the floor raised it, the
            # relevance the order used, the group of each
            # post.
            'fresh': {}, 'relevance_scores': None,
            'groups': None}
        self.tag_heat: dict[str, float] = {}
        self.words = None
        self.working: list[dict[str, Any]] = []
        self.ordered: list[dict[str, Any]] = []


# Scoring handlers: each gives one post's (kind, factor); None leaves it be.
def _freshness(page, status, sid, mod):
    factor = freshness_factor(status, mod, page.now)
    lifted = floor_applied(status, mod, page.now)
    if lifted:
        page.audit.fresh_floor(sid)
    if factor is not None:
        # The (single, first) freshness factor and whether it was lifted.
        before, was_lifted = page.meta['fresh'].get(sid, (1.0, False))
        page.meta['fresh'][sid] = (before * factor,
                                   was_lifted or bool(lifted))
    return 'fresh', factor


def _sentiment_boost(page, status, sid, mod):
    # Posts that are not judged (other languages) keep theirs.
    factor = (sentiment_factor(page.sentiment_by_id[sid], mod)
              if sid in page.sentiment_by_id else None)
    return 'sent', factor


def _trending(page, status, sid, mod):
    return 'trend', trending_factor(status, page.tag_heat, page.server, mod)


def _connection(page, status, sid, mod):
    return 'connection', connection_bonus(status, page.following_ids, mod)


# The scoring modifiers: multiplicative factors, but for 'connection',
# whose value is added (see ``_score_posts``).
FACTORS = {'freshness': _freshness, 'sentiment_boost': _sentiment_boost,
           'trending': _trending, 'connection': _connection}
# The scoring modifiers whose value is added to the score, not multiplied.
ADDITIVE = frozenset(('connection',))


# The modifiers that act on the page as a whole, and the order the stages
# run in (Java's, but for the cap): each handler takes the page and the
# modifiers of its type, in recipe order. 'order' has none of its own.
ORDER = ('similarity_cluster', 'heat', 'order', 'diversity')


def _similarity_cluster(page, mods):
    if mods:
        # Only the first one is applied.
        page.working = _group(page.working, mods[0], page.meta, page.audit,
                              page.words, page.protection, page.scores)


def _heat_stage(page, mods):
    for mod in mods:
        page.working = _heat(page.working, page.scores, mod, page.meta,
                             page.audit, page.protection.ids)


def _order(page, _mods):
    recipe, meta, audit, working = (page.recipe, page.meta, page.audit,
                                    page.working)
    keywords = relevancemod.focus_keywords(recipe.kitchen)
    ordered = None
    if keywords:
        # Java: a focus replaces the base sort (cosine over what is left).
        weights = recipe.kitchen.active_focus_weights
        found = relevancemod.relevance_scores(
            working, keywords, weights, page.words,
            fuzzy=page.recipe.kitchen.enable_fuzzy_matching)
        if relevancemod.matched(found) or not working:
            audit.relevance(found, keywords, weights)
            meta['relevance'] = len(keywords)
            meta['relevance_scores'] = found
            ordered = order_statuses(working, found, 'score')
        else:
            # Babble, not Java: an unmatched focus keeps the recipe's
            # order (Java's would silently become newest-first) and says so.
            meta['focus_unmatched'] = True
            audit.focus_unmatched()
    if ordered is None:
        ordered = order_statuses(working, page.scores,
                                 recipe.kitchen.base_sort)
    page.ordered = ordered


def _diversity(page, mods):
    audit = page.audit
    for mod in mods:
        ordered = page.ordered
        # Only a recomposition has a protected set to hand the pass.
        if page.protection.ids:
            kept, removed = diversity_pass(
                ordered, mod, page.author_counts, page.instance_counts,
                page.protection.ids)
        else:
            kept, removed = diversity_pass(
                ordered, mod, page.author_counts, page.instance_counts)
        if audit.enabled:
            for reason in ('author_cap', 'instance_cap'):
                audit.kitchen_cut(reason, ordered, [
                    item for item in ordered
                    if removed.get(id(item)) != reason])
        page.ordered = kept


STAGES = {'similarity_cluster': _similarity_cluster, 'heat': _heat_stage,
          'order': _order, 'diversity': _diversity}


def _prepare(page):
    """The page's heat of tags and its word cache."""
    page.tag_heat = local_tag_heat(page.statuses, page.server, page.now)
    page.audit.heat_map(page.tag_heat)
    page.words = relevancemod.WordCache()
    page.audit.words(page.words)


def _score_posts(page):
    """The score of each post: its engagement, every multiplicative
    modifier in the recipe's order, then the additive ones — the recipe
    order cannot change the flat bonus or the hot-tag floor (below)."""
    audit, scores = page.audit, page.scores
    # One multiplicative modifier per type (the first): a duplicated
    # freshness/trending/sentiment must not square a fade or stack a
    # boost; the additive connection bonus is exempt and runs last.
    seen_types: set[str] = set()
    multiplicative: list[tuple] = []
    additive: list[tuple] = []
    for mod in page.recipe.kitchen.modifiers:
        if mod.type not in FACTORS or mod.type in seen_types:
            continue
        if mod.type in ADDITIVE:
            additive.append((FACTORS[mod.type], mod))
        else:
            seen_types.add(mod.type)
            multiplicative.append((FACTORS[mod.type], mod))
    steps = multiplicative + additive
    # The hot-tag floor is a starting condition, not a step: raising it
    # inside the chain would let earlier modifiers undo it.
    hot = carries_hot_tag if has_trending(page.recipe) else None
    for status in page.statuses:
        sid = str(status.get('id') or '')
        content_id = str(content_of(status).get('id') or sid)
        score = base_score(status)
        audit.factor(sid, 'base', score)
        if hot is not None and hot(status, page.tag_heat):
            score = max(score, 1.0)  # a fresh post on a hot tag can rise
        bonus = 0.0
        for handler, mod in steps:
            kind, factor = handler(page, status, sid, mod)
            if factor is None:
                continue
            # Additives come last: a flat bonus scaled by whatever
            # modifiers happen to be listed before it would depend on
            # an order the reader cannot see or change.
            if kind in ADDITIVE:
                score += factor
                bonus += factor
                continue
            score *= factor
            audit.factor(sid, kind, factor)
        if bonus:
            # One row for the whole bonus: the audit's factors of a kind
            # compose, and an additive one must be summed, not multiplied.
            audit.factor(sid, 'connection', bonus)
        scores[sid] = score
        scores[content_id] = score


def _close(page):
    """The Hot badge of the page."""
    meta = page.meta
    meta['fire'] = _fire(page.ordered, page.scores)
    page.audit.heat_steps(meta['heat_steps'])
    page.audit.fire(meta['fire'])


def score_statuses(
    statuses: list[dict[str, Any]],
    recipe: FeedRecipe,
    *,
    server: ServerTrendContext | None = None,
    sentiment_by_id: dict[str, float] | None = None,
    author_counts: dict[str, int] | None = None,
    instance_counts: dict[str, int] | None = None,
    now: datetime | None = None,
    audit=None,
    protection: Protection | None = None,
    following_ids: frozenset[str] | set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, float], dict[str, Any]]:
    """Score, group, filter by heat, order, then cap each person.

    The order of the stages is Java's, but for the cap: similarity
    grouping, then the heat cut, then the order (by relevance to the
    focus when there is one, else by *base_sort*), and the cap after the
    order so that it keeps each person's best-ranked posts (``ORDER``
    names them, ``STAGES`` holds each). *author_counts*
    and *instance_counts* (posts per person and per server already shown by
    earlier pages of the cook session) make the cap one on the whole
    session.

    *now* is the one clock reading of the page (None: read it here); *audit*
    only observes: the factors and the posts each cut removed.
    *protection* is what a recomposition must keep through heat, the
    similarity grouping and diversity, and the D4 grouping bound; None is
    an ordinary cook, unchanged. *following_ids* is the viewer's first-degree
    follow list, for the flat ``connection`` bonus (None: unknown, no
    bonus)."""
    page = _Page(statuses, recipe, server or EMPTY_TRENDS,
                 sentiment_by_id or {}, author_counts, instance_counts,
                 now or datetime.now(timezone.utc),
                 NULL if audit is None else audit,
                 protection or Protection(), following_ids=following_ids)
    if following_ids is None and uses_connection(recipe):
        # The cook never waits for the list, but the record says the bonus
        # could not be applied (no silent no-op).
        page.audit.connection_fallback()
    _prepare(page)
    # One pass: the freshness floor holds on it already (it is
    # unconditional), so there is no second pass to compose with.
    _score_posts(page)
    page.working = list(statuses)
    for name in ORDER:
        STAGES[name](page, [mod for mod in recipe.kitchen.modifiers
                            if mod.type == name])
    _close(page)
    return page.ordered, page.scores, page.meta


def _heat(working: list[dict[str, Any]], scores: dict[str, float],
          mod: Modifier, meta: dict[str, Any], audit,
          protected_ids: frozenset[str] | None = None
          ) -> list[dict[str, Any]]:
    """One modifier's heat cut at the first step leaving enough posts
    (``heat.used``); *meta*/audit say asked vs used. On a recomposition
    (D6) *protected_ids* are the posts already on screen: the cut judges
    only the unprotected posts — the step the fallback picks (``used``)
    and the count it hides both read that population, and the row records
    it as ``judged`` (an ordinary page's row judges the whole page). A
    protected post is never a candidate, so it is never hidden."""
    before = len(working)
    protected = frozenset(protected_ids or ())
    judged = sum(1 for item in working
                 if str(item.get('id') or '') not in protected) \
        if protected else before
    requested = heatmod.whole(heatmod.clean(mod.percentile_threshold))
    percent = heatmod.used(requested, judged)
    stepped = mod if percent == requested else dataclasses.replace(
        mod, percentile_threshold=percent)
    # The ordinary call shape is the one a test may have replaced.
    kept = (apply_heat(working, scores, stepped, protected_ids)
            if protected_ids else apply_heat(working, scores, stepped))
    if audit.enabled:
        audit.kitchen_cut('heat_cut', working, kept)
    row = {'requested': requested, 'used': percent, 'before': before,
           'after': len(kept), 'judged': judged}
    meta['heat_steps'].append(row)
    return kept


def _fire(ordered: list[dict[str, Any]], scores: dict[str, float]
          ) -> dict[str, Any]:
    """The Hot badge of the page: the score a post must beat (the 90th
    percentile of the scores of the posts shown) and the ids of the posts
    that beat it."""
    shown = [(str(item.get('id') or ''),
              scores.get(str(item.get('id') or ''), 0.0))
             for item in ordered]
    threshold = heatmod.fire_threshold([score for _sid, score in shown])
    return {'threshold': threshold, 'scores': [s for _sid, s in shown],
            'ids': [sid for sid, score in shown
                    if threshold is not None and score > threshold]}


def _cluster_subset(working: list[dict[str, Any]], limit: int,
                    protection: Protection) -> list[dict[str, Any]]:
    """The deterministic D4 subset: protected posts first, in page order,
    then every other post in page order, up to *limit*."""
    chosen = [status for status in working if protection.holds(status)][:limit]
    if len(chosen) < limit:
        seen = {id(status) for status in chosen}
        for status in working:
            if len(chosen) >= limit:
                break
            if id(status) not in seen:
                chosen.append(status)
                seen.add(id(status))
    return chosen


def _group(working: list[dict[str, Any]], mod: Modifier,
           meta: dict[str, Any], audit, words: relevancemod.WordCache,
           protection: Protection, scores: dict[str, float] | None = None
           ) -> list[dict[str, Any]]:
    """Similarity grouping of the page (see ``cluster.py``): the posts
    each group keeps, or all of them when it did not run, which *meta* and
    the audit then say and why.

    A recomposition bounds the posts the grouping sees (D4): above
    ``protection.cluster_limit`` it groups a deterministic subset
    (protected first, then page order) and every post outside keeps its
    place ungrouped. Protected posts the grouping would have cut are kept
    too; *meta* records both facts for the guard and the report.
    """
    limit = protection.cluster_limit
    subset = working
    ungrouped = 0
    if limit is not None and len(working) > limit:
        subset = _cluster_subset(working, limit, protection)
        ungrouped = len(working) - len(subset)
    # Selection ranks by this cook's modified scores (a post faded to
    # zero must not win its group); ``scores`` None: raw engagement.
    def _score_of(status):
        return base_score(status) if scores is None else scores.get(
            str(status.get('id') or ''), base_score(status))

    outcome = clustermod.run(subset, mod, score_of=_score_of,
                             tie_key=_tie_key, words=words)
    record = outcome.record()
    if limit is not None:
        record['input'] = len(working)
        record['limit'] = limit
        record['clustered'] = len(subset)
        record['ungrouped'] = ungrouped
    subset_ids = {id(status) for status in subset}
    if outcome.status == 'ok':
        chosen = {id(status) for status in outcome.kept}
        spared = 0
        for status in subset:
            if id(status) not in chosen and protection.holds(status):
                chosen.add(id(status))
                spared += 1
        outcome.kept = [status for status in working
                        if id(status) in chosen or id(status) not in subset_ids]
        if protection.ids:
            record['protected_kept'] = spared
    elif ungrouped:
        # The grouping did not run (too few posts, or no kmedoids): every
        # post outside the subset must still pass through.
        chosen = {id(status) for status in outcome.kept}
        outcome.kept = [status for status in working
                        if id(status) in chosen or id(status) not in subset_ids]
    meta['cluster'] = record
    audit.cluster(outcome)
    if outcome.status == 'ok':
        meta['groups'] = {sid: group[0]
                          for sid, group in outcome.groups.items()}
    if outcome.status != 'ok':
        return outcome.kept if ungrouped else working
    if audit.enabled:
        audit.kitchen_cut('cluster_cap', working, outcome.kept)
    return outcome.kept
