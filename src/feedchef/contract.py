# SPDX-License-Identifier: GPL-3.0-or-later
"""The promises of a Feed Chef recipe, declared once (no widgets).

Every control of the recipe builder promises something about the posts it
lets through. Each per-post promise is a predicate here, with a stable id
(the name of the recipe field it comes from) and a description for logs.
The diet and the network reach stages call these predicates to decide;
``FeedEngine`` calls them again, on every post it is about to return, as
an independent final guard: a post that breaks a promise at that point is
dropped and logged, because it means a stage has a bug.

A promise reads the post the reader sees: the boosted post for a boost
(``textutil.content_of``), never the wrapper.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from itertools import islice
from typing import Any, Callable

from .. import quoteline
from . import cluster as clustermod
from . import heat as heatmod
from . import relevance as relevancemod
from .recipe import FeedRecipe, NetworkReachConfig, max_per
from .textutil import (account_of, content_of, host_of_account, squash_space,
                       status_created_at, strip_html)

# What a freshness factor is raised to when the recipe also boosts
# trending posts, so that an old viral post is not scored zero (Java's
# FRESHNESS_FLOOR_FOR_TRENDING).
FRESHNESS_FLOOR = 0.2

# status -> compound score in [-1, 1], or None when the post is not judged
# (a language the sentiment engines do not read).
SentimentJudge = Callable[[dict], 'float | None']


@dataclass(frozen=True)
class Facts:
    """What a predicate may need besides the recipe and the post."""

    follow_ids: frozenset[str] | None = None
    # account id -> degree (0 the viewer, 1 a follow, 2+ through the graph)
    degrees: dict[str, int] | None = None
    self_id: str = ''
    sentiment: SentimentJudge | None = None
    # Whether the native Bluesky setting is on: it decides whether the row
    # shows a quote as a card and hides its "RE: <link>" line.
    native_bluesky: bool = False


@dataclass(frozen=True)
class Promise:
    id: str
    description: str
    active: Callable[[FeedRecipe], bool]
    holds: Callable[[FeedRecipe, dict, Facts], bool]


# Reading a post

def post_text(status: dict[str, Any], native_bluesky: bool = False) -> str:
    """The text of the post without HTML, whitespace squashed to single
    spaces: what the minimum length counts, and what blocked words are
    matched in. A link counts in full (its hidden parts included), a
    mention and a hashtag by their written form; a line or paragraph break
    counts as one space. The "RE: <link>" line is left out exactly when
    the row hides it (``quoteline.hidden``), so the count is the text the
    reader sees."""
    content = content_of(status)
    return squash_space(strip_html(
        content.get('content'),
        drop_quote_inline=quoteline.hidden(content, native_bluesky)))


def text_length(status: dict[str, Any], native_bluesky: bool = False) -> int:
    return len(post_text(status, native_bluesky))


def spoiler_of(status: dict[str, Any]) -> str:
    content = content_of(status)
    return str(content.get('spoiler_text') or content.get('spoilerText')
               or '')


def attachments_of(status: dict[str, Any]) -> list[dict]:
    content = content_of(status)
    items = (content.get('media_attachments')
             or content.get('mediaAttachments') or [])
    return [item if isinstance(item, dict) else {} for item in items]


def has_tag(status: dict[str, Any], tag: str) -> bool:
    needle = tag.lower()
    return any(str((item or {}).get('name') or '').lower() == needle
               for item in content_of(status).get('tags') or [])


def blocked_hit(status: dict[str, Any], words: list[str]) -> str | None:
    """The first blocked word found as a whole word, ignoring case, in the
    text of the post or in its content warning; None when there is none.
    The boundary is "not next to a letter or digit" (Unicode), so a word
    with a symbol in it, like c++, still matches."""
    if not words:
        return None
    text = post_text(status)
    spoiler = squash_space(spoiler_of(status))
    for word in words:
        # An entry of several words matches across a line break or a
        # no-break space: both sides are read with single spaces.
        needle = squash_space(word)
        if not needle:
            continue
        pattern = re.compile(r'(?<!\w)%s(?!\w)' % re.escape(needle), re.I)
        if pattern.search(text) or pattern.search(spoiler):
            return word
    return None


def author_id(status: dict[str, Any]) -> str:
    """The account of the post's content: the booster is not the author."""
    return str(account_of(status, wrapper=False).get('id') or '')


# Network reach

def reach_kind(config: NetworkReachConfig) -> str | None:
    """What "Only People I Follow" lets through: None when the filter is
    off (or switched off by ``include_unknown``, which lets strangers in
    on purpose), 'follows' for one degree or more, 'self' for degree zero.

    The builder never sets ``include_unknown``; an imported recipe may,
    and it is honoured as written. Own posts always pass (a set
    ``include_self`` or not): the viewer is degree zero."""
    if not config.enabled or config.max_degrees is None:
        return None
    if config.include_unknown:
        return None
    return 'follows' if int(config.max_degrees) >= 1 else 'self'


def degree_of(account_id: str,
              follow_ids: frozenset[str] | set[str] | None,
              degrees: dict[str, int] | None = None) -> int:
    """The degree of an account in the follow graph: 0 the viewer, 1 a
    follow, 2+ through the graph, -1 unknown. *degrees* is the graph the
    preload built; *follow_ids* alone is the degree-1 fallback of an older
    cache."""
    if degrees:
        found = degrees.get(account_id)
        if found is not None:
            return int(found)
    if follow_ids is not None and account_id in follow_ids:
        return 1
    return -1


def reach_allows(config: NetworkReachConfig, account_id: str,
                 follow_ids: frozenset[str] | set[str] | None,
                 self_id: str,
                 degrees: dict[str, int] | None = None) -> bool:
    kind = reach_kind(config)
    if kind is None:
        return True
    if not account_id:
        return False
    if account_id == self_id:
        return True
    if kind != 'follows':
        return False
    degree = degree_of(account_id, follow_ids, degrees)
    return 0 < degree <= int(config.max_degrees)


# The promises, in the order the diet checks them

def _keyword(recipe, status, facts):
    return blocked_hit(status, recipe.diet.keyword_blocklist) is None


def _media(recipe, status, facts):
    return bool(attachments_of(status))


def _alt_text(recipe, status, facts):
    # Posts without media have nothing to describe and pass.
    return all(str(item.get('description') or '').strip()
               for item in attachments_of(status))


def _sensitive(recipe, status, facts):
    return not bool(content_of(status).get('sensitive'))


def _min_length(recipe, status, facts):
    return text_length(status, facts.native_bluesky) \
        >= recipe.diet.hard_filters.min_content_length


def _positive(recipe, status, facts):
    judge = facts.sentiment
    if judge is None:
        from . import sentiment as sentmod
        judge = sentmod.score_status
    score = judge(status)
    # None: a language that is not judged is neither hidden nor boosted.
    return score is None or score >= 0.0


def _excluded(recipe, status, facts):
    return not any(has_tag(status, tag)
                   for tag in recipe.pantry.hashtags_exclude)


def _included(recipe, status, facts):
    return any(has_tag(status, tag)
               for tag in recipe.pantry.hashtags_include)


def _follows(recipe, status, facts):
    return reach_allows(recipe.pantry.network_reach, author_id(status),
                        facts.follow_ids, facts.self_id, facts.degrees)


def _guessed(recipe, status, facts):
    """A post with no declared language is only read by the sentiment
    engines on a guess that passes the gates: enough text, 'en' or 'pt',
    a probability of at least ``langguess.MIN_P``."""
    from . import langguess
    from . import sentiment as sentmod
    if langguess.declared(status) is not None:
        return True
    judge = facts.sentiment or sentmod.score_status
    # What the engine did (a post judged, or not) against what the gates
    # allow, worked out here from the guess alone: a judge that reads a post
    # it should not, or skips one it should read, is caught.
    found = langguess.guess(status)
    allowed = (found is not None and found[1] >= langguess.MIN_P
               and found[0] in langguess.ACTED)
    return (judge(status) is not None) == allowed


PROMISES: tuple[Promise, ...] = (
    Promise('keyword_blocklist',
            'no blocked word, as a whole word, in the text or the content '
            'warning',
            lambda r: bool(r.diet.keyword_blocklist), _keyword),
    Promise('must_have_media', 'at least one media attachment',
            lambda r: r.diet.hard_filters.must_have_media, _media),
    Promise('must_have_alt_text',
            'every media attachment has alt text (no media: passes)',
            lambda r: r.diet.hard_filters.must_have_alt_text, _alt_text),
    Promise('no_sensitive_media', 'the post is not flagged sensitive',
            lambda r: r.diet.hard_filters.no_sensitive_media, _sensitive),
    Promise('min_content_length',
            'the text without HTML has at least the minimum characters',
            lambda r: r.diet.hard_filters.min_content_length > 0,
            _min_length),
    Promise('positive_only',
            'an English or Portuguese post does not read as negative',
            lambda r: r.diet.hard_filters.positive_only, _positive),
    Promise('hashtags_exclude', 'carries none of the excluded hashtags',
            lambda r: bool(r.pantry.hashtags_exclude), _excluded),
    Promise('hashtags_include',
            'carries at least one of the included hashtags',
            lambda r: bool(r.pantry.hashtags_include), _included),
    Promise('network_reach',
            'the content author is followed, or is the viewer',
            lambda r: reach_kind(r.pantry.network_reach) is not None,
            _follows),
    Promise('language_guess',
            'a post with no declared language is judged only on a guess of '
            'English or Portuguese with enough text and confidence',
            lambda r: r.diet.hard_filters.positive_only or any(
                m.type == 'sentiment_boost' for m in r.kitchen.modifiers),
            _guessed),
)

PROMISE_IDS = tuple(promise.id for promise in PROMISES)
DIET_IDS = frozenset(PROMISE_IDS[:6])


def violations(
    recipe: FeedRecipe,
    status: dict[str, Any],
    *,
    follow_ids: frozenset[str] | set[str] | None = None,
    self_id: str = '',
    sentiment: SentimentJudge | None = None,
    only: frozenset[str] | set[str] | None = None,
    first: bool = False,
    native_bluesky: bool = False,
    degrees: dict[str, int] | None = None,
) -> list[str]:
    """Ids of the promises of *recipe* that *status* breaks, in order.

    *follow_ids* is the viewer's follow set (None when it is not known,
    which fails "Only People I Follow" closed), *degrees* the follow graph
    (account id -> degree) when the preload built more than the first
    degree, *sentiment* the judge of the post's language, *only* narrows
    the check to some ids and *first* stops at the first broken promise."""
    facts = Facts(
        follow_ids=None if follow_ids is None else frozenset(follow_ids),
        # Shared, never copied: violations runs once per post, and the
        # graph is read-only here (the caller owns it).
        degrees=degrees or None,
        self_id=str(self_id or ''), sentiment=sentiment,
        native_bluesky=native_bluesky)
    # A generator, so *first* stops checking at the first broken promise.
    broken = (promise.id for promise in PROMISES
              if (only is None or promise.id in only)
              and promise.active(recipe)
              and not promise.holds(recipe, status, facts))
    return list(islice(broken, 1)) if first else list(broken)


# The promises about the page as a whole. A post that breaks one is dropped
# by the guard like one that breaks a promise of its own, and the removal
# reason is `guard:<id>`.

LIST_IDS = ('relevance_order', 'cluster_cap', 'fresh_floor',
            'instance_cap', 'fire_badge')
# The promises about the heat cut and the freshness fallback of a page: they
# name no post (a cut that hid the wrong number of posts cannot be undone), so
# the guard records them and drops nothing.
PAGE_IDS = ('heat_count', 'heat_fallback', 'fresh_fallback')


@dataclass(frozen=True)
class ListFacts:
    """What the stages decided that the list promises are checked against
    (the kitchen's ``meta``); the guard never recomputes the grouping or
    the relevance, the audit's ``evaluate`` does."""

    # Relevance of each post to the focus, by the id of its entry; None
    # when the recipe has no focus (or no post matched it).
    relevance: dict[str, float] | None = None
    # Group of each post, by id; None when the grouping did not run.
    groups: dict[str, int] | None = None
    # (freshness factor, raised by the floor) of each post that has one.
    fresh: dict[str, tuple[float, bool]] | None = None
    # Posts per server shown by the earlier pages of the cook session.
    instance_counts: dict[str, int] | None = None
    # The page's one clock reading, which the freshness check needs.
    now: Any = None
    # One row per heat modifier ({requested, used, before, after}); None
    # when the kitchen did not say.
    heat: list[dict[str, Any]] | None = None
    # The final score of each post and the Hot badge the kitchen gave
    # ({'ids': [...]}); None when it did not say.
    scores: dict[str, float] | None = None
    fire: dict[str, Any] | None = None
    # Whether the kitchen raised the page's freshness factors to the floor
    # because every score was zero (see ``fresh_fallback_wanted``).
    fresh_fallback: bool = False
    # The wrapper ids visible when a recomposition began (D6). They count
    # toward every cap below but are never the post a cap drops; None is
    # an ordinary cook, whose guard is unchanged.
    protected: frozenset[str] | None = None


def _sid(status: dict[str, Any]) -> str:
    return str(status.get('id') or '')


def _grouping(recipe: FeedRecipe):
    return next((mod for mod in recipe.kitchen.modifiers
                 if mod.type == 'similarity_cluster'), None)


def floor_holds(trending: bool, factor: float, lifted: bool) -> bool:
    """"Favor Fresh Posts" raises a factor under 0.2 to 0.2 exactly when
    the recipe also has "Boost Trending Topics": with it no factor is
    under the floor, without it the floor never lifted one."""
    return factor >= FRESHNESS_FLOOR if trending else not lifted


def expected_freshness(status: dict[str, Any], decay_minutes: Any,
                       now, trending: bool) -> float | None:
    """What the freshness factor of a post must be, written out here and
    not read from the kitchen: 1 - age / fade-out, kept in [0, 1], raised to
    the floor with trending; None when freshness leaves the post be (no
    date, a date in the future, or no fade-out)."""
    try:
        decay = float(decay_minutes or 360)
    except (TypeError, ValueError):
        return None
    created = status_created_at(status, content=True)
    if decay <= 0 or created is None or now is None:
        return None
    age = (now - created).total_seconds() / 60.0
    if age < 0:
        return None
    factor = max(0.0, min(1.0, 1.0 - age / decay))
    return max(factor, FRESHNESS_FLOOR) if trending else factor


def expected_fresh_factor(status: dict[str, Any], recipe: FeedRecipe,
                          now, floor: bool) -> float | None:
    """What the freshness factor of a post must be, written out here
    (see ``expected_freshness``): the factor of the **first** "Favor
    Fresh Posts" modifier, because that is the one the kitchen applies
    — multiplicative modifiers apply once per type, so a duplicated
    freshness modifier in an imported recipe cannot square the fade
    (and cannot push a floored factor under the floor by multiplying
    two 0.2s). None when no freshness modifier touches the post."""
    for mod in recipe.kitchen.modifiers:
        if mod.type == 'freshness':
            return expected_freshness(status, mod.decay_minutes, now, floor)
    return None


def fresh_fallback_wanted(recipe: FeedRecipe,
                          rows: list[tuple[float, float | None]]) -> bool:
    """Whether a page must have its freshness factors raised to the floor
    because freshness zeroed every score (the moshidon ``auto_fallback``
    rule, freshness half). *rows* holds, for each post the kitchen scored,
    its base (engagement) score and the product of its freshness factors
    *without* any floor (None: freshness leaves it be). It is wanted when
    the recipe has "Favor Fresh Posts" and not "Boost Trending Topics" (which
    already has the floor), at least one post has engagement, and the
    final score of every post is zero: the other factors only ever raise a
    score, so a zero stays zero."""
    mods = [mod.type for mod in recipe.kitchen.modifiers]
    if 'freshness' not in mods or 'trending' in mods or not rows:
        return False
    # Undated/future posts (fresh is None: the fade leaves them be)
    # neither need rescuing nor block it, as in kitchen._fallback_needed.
    dated = [(base, fresh) for base, fresh in rows if fresh is not None]
    if not dated or not any(base > 0 for base, _fresh in dated):
        return False
    return all(base * fresh == 0 for base, fresh in dated)


def fresh_fallback_violations(recipe: FeedRecipe, applied: bool) -> list[str]:
    """``['fresh_fallback']`` when the page says it used the fallback and
    the recipe cannot have needed it: no "Favor Fresh Posts", or with
    "Boost Trending Topics" (the floor is already there). Whether it was
    needed for the posts is what ``fresh_fallback_wanted`` says, which
    ``evaluate`` asks of the record."""
    if not applied:
        return []
    mods = [mod.type for mod in recipe.kitchen.modifiers]
    return [] if 'freshness' in mods and 'trending' not in mods \
        else ['fresh_fallback']


def instance_caps(recipe: FeedRecipe) -> list[int]:
    """The cap per server of every diversity modifier that caps them: all
    of them must hold on the page."""
    return [max_per(mod.max_per_cluster) for mod in recipe.kitchen.modifiers
            if mod.type == 'diversity'
            and 'instance' in (mod.diversity_dimensions or [])]


def instance_cap(recipe: FeedRecipe) -> int | None:
    """The tightest of ``instance_caps``, or None."""
    caps = instance_caps(recipe)
    return min(caps) if caps else None


def list_violations(recipe: FeedRecipe, ordered: list[dict[str, Any]],
                    facts: ListFacts) -> dict[str, list[str]]:
    """The posts of *ordered* that break a promise about the page, with the
    ids of the promises (see ``LIST_IDS``), in page order:

    * ``relevance_order``: with a focus the page is non-increasing by
      relevance; a post more relevant than the one before it, or whose
      relevance is not a number, breaks it.
    * ``cluster_cap``: at most ``max_per_cluster`` posts of each group;
      the ones past the cap break it.
    * ``fresh_floor``: each post's freshness factor is the one the recipe
      calls for, recomputed here: raised to 0.2 with trending and only then.
    * ``instance_cap``: at most ``max_per_cluster`` posts per server over
      the cook session, for each diversity modifier that caps servers; the
      ones past the cap break it.
    * ``fire_badge``: a post wears the Popular badge exactly when its score
      is above the 90th percentile of the scores of the page (and a page
      whose scores are all equal gives none); one that wears it without, or
      lacks it with, breaks it (both directions).

    A post in ``facts.protected`` (a recomposition, D6) still counts toward
    ``cluster_cap`` and ``instance_cap`` but is never the post those caps
    drop: only unprotected posts are reported. It breaks every other
    promise (the hard filters ran earlier, and ordering and freshness are
    not cuts)."""
    found: dict[str, list[str]] = {}
    protected = facts.protected or frozenset()

    def add(status, promise):
        found.setdefault(_sid(status), []).append(promise)

    if facts.fire is not None and facts.scores is not None:
        # The threshold is the one the kitchen made from the scores of its
        # whole page (a post the guard drops later cannot move it); it must
        # be the page's 90th percentile of those scores, and the badge goes
        # exactly to the posts above it.
        flagged = set(facts.fire.get('ids') or ())
        threshold = facts.fire.get('threshold')
        page = facts.fire.get('scores')
        sound = page is None or threshold == heatmod.fire_threshold(page)
        for status in ordered:
            score = facts.scores.get(_sid(status), 0.0)
            wanted = threshold is not None and score > threshold
            if not sound or (_sid(status) in flagged) != wanted:
                add(status, 'fire_badge')

    if facts.relevance is not None \
            and relevancemod.focus_keywords(recipe.kitchen):
        last = None
        for status in ordered:
            score = facts.relevance.get(_sid(status), 0.0)
            if score != score or (last is not None and score > last):
                add(status, 'relevance_order')
            else:
                last = score
    grouping = _grouping(recipe)
    if facts.groups is not None and grouping is not None:
        per = clustermod.max_per_cluster(grouping.max_per_cluster)
        seen: Counter[int] = Counter()
        for status in ordered:
            group = facts.groups.get(_sid(status))
            if group is None:
                continue
            seen[group] += 1
            if seen[group] > per and _sid(status) not in protected:
                add(status, 'cluster_cap')
    if facts.fresh is not None and any(
            mod.type == 'freshness' for mod in recipe.kitchen.modifiers):
        # The floor is there with trending, and on a page whose scores
        # freshness zeroed (the fallback).
        floor = facts.fresh_fallback or any(
            mod.type == 'trending' for mod in recipe.kitchen.modifiers)
        for status in ordered:
            row = facts.fresh.get(_sid(status))
            if row is None:
                continue
            wanted = expected_fresh_factor(status, recipe, facts.now, floor)
            if wanted is None or not abs(row[0] - wanted) <= 1e-12:
                add(status, 'fresh_floor')
    for cap in instance_caps(recipe):
        counts = dict(facts.instance_counts or {})
        for status in ordered:
            server = host_of_account(account_of(status, wrapper=True))
            if not server:
                continue
            counts[server] = counts.get(server, 0) + 1
            if counts[server] > cap and _sid(status) not in protected \
                    and 'instance_cap' not in found.get(_sid(status), ()):
                add(status, 'instance_cap')
    return found


def heat_violations(recipe: FeedRecipe,
                    rows: list[dict[str, Any]] | None,
                    protected: frozenset[str] | set[str] | None = None
                    ) -> list[str]:
    """The promises about the heat cut that a page breaks, from what each
    "Hide the Least Engaging" modifier asked for and did (``rows``, one per
    modifier, in order; None: nothing to judge):

    * ``heat_count``: the cut hid exactly floor(P_used x n' / 100) of the
      n' posts it judged, and never all of them. A row says which posts it
      judged: its ``judged`` count (the unprotected posts of a
      recomposition, D6; the whole page when it is absent — an ordinary
      page or an older record's row).
    * ``heat_fallback``: the step asked for is the recipe's, and the step
      used is the first one, from it down, that leaves at least
      ``heat.MIN_LEFT`` posts of the judged ones, or Cool (the fallback was
      neither skipped nor made without need).

    A row of the older shape (one with a heat-level ``protected_kept`` and
    no ``judged``) judged the whole page and may spare posts the cut would
    have hidden: ``protected_kept`` is then the count it says it spared,
    and the count plus the posts it did hide must still be the cut's
    number. *protected* (a recomposition, D6) is what makes that allowed;
    an ordinary page (None) may not claim any. A row with a ``judged``
    count claims nothing: the cut judges only the unprotected posts, and a
    protected post is neither counted nor hidden."""
    if rows is None:
        return []
    mods = [mod for mod in recipe.kitchen.modifiers if mod.type == 'heat']
    protected = protected or frozenset()
    found: list[str] = []
    add = found.append

    if len(rows) != len(mods):
        add('heat_fallback')
    for mod, row in zip(mods, rows, strict=False):
        wanted = heatmod.whole(heatmod.clean(mod.percentile_threshold))
        if 'judged' in row:
            judged = row['judged']
            if isinstance(judged, bool) or not isinstance(judged, int) \
                    or judged < 0 or judged > row['before']:
                add('heat_count')
                judged = row['before']
            elif not len(protected) and judged != row['before']:
                # An ordinary page protects nobody: the cut judges all of
                # it, and the row must say so.
                add('heat_count')
            elif len(protected) \
                    and judged < row['before'] - len(protected):
                # The posts the cut did not judge are the protected posts
                # still there (D6): never more of them than the
                # recomposition protects. Some protected posts may be
                # gone before the cut (hard diet, reach, viewer-hide), so
                # the bound is one-sided.
                add('heat_count')
        else:
            judged = row['before']
        if row['requested'] != wanted or row['used'] != heatmod.used(
                row['requested'], judged):
            add('heat_fallback')
        hidden = row['before'] - row['after']
        if 'judged' in row:
            # The cut judges the unprotected posts only and claims
            # nothing spared: a protected post is never a candidate.
            if int(row.get('protected_kept') or 0) \
                    or hidden != heatmod.hidden_count(row['used'], judged):
                add('heat_count')
        else:
            claimed = int(row.get('protected_kept') or 0)
            if claimed < 0 or hidden + claimed != heatmod.hidden_count(
                    row['used'], row['before']) or (claimed
                                                    and not protected):
                add('heat_count')
    return list(dict.fromkeys(found))
