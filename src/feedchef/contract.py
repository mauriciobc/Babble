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

import math
import re
from collections import Counter
from dataclasses import dataclass
from itertools import islice
from typing import Any, Callable

from .. import quoteline
from . import cluster as clustermod
from . import heat as heatmod
from . import relevance as relevancemod
from .auditconst import (REV_FRESH_HALF, REV_FRESH_PLAIN, REV_HEAT_CLAMP,
                         REV_HEAT_JUDGED)
from .recipe import FeedRecipe, NetworkReachConfig, max_per
from .textutil import (account_of, content_of, host_of_account, squash_space,
                       status_created_at, strip_html)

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
    # Neutral (|score| within the shared band) is not negative: kept.
    from .sentiment import NEUTRAL_BAND
    return score is None or score > -NEUTRAL_BAND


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
# The promises about the heat cut of a page: they name no post (a cut that
# hid the wrong number of posts cannot be undone), so the guard records
# them and drops nothing.
PAGE_IDS = ('heat_count', 'heat_fallback')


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
    # Freshness factor of each post that has one (the hyperbolic fade).
    fresh: dict[str, float] | None = None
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
    # The wrapper ids visible when a recomposition began (D6). They count
    # toward every cap below but are never the post a cap drops; None is
    # an ordinary cook, whose guard is unchanged.
    protected: frozenset[str] | None = None
    # Posts the grouping says it kept past one share per group (the
    # ``spill`` of its record). None: allow what the groups themselves
    # justify. A claimed spill is never trusted above that.
    cluster_spill: int | None = None


def _sid(status: dict[str, Any]) -> str:
    return str(status.get('id') or '')


def _grouping(recipe: FeedRecipe):
    return next((mod for mod in recipe.kitchen.modifiers
                 if mod.type == 'similarity_cluster'), None)


def expected_freshness(status: dict[str, Any], decay_minutes: Any,
                       now, revision: int | None = None) -> float | None:
    """The freshness factor, written out here and not read from the
    kitchen: the plain hyperbola ``(1 + age/τ)^(-1)`` with ``τ = h``
    and ``h`` the fade-out, which is also the half-life. A future or
    missing date is age 0 (factor 1). None only when the fade-out is
    not a positive finite number, or *now* is missing. The factor
    stays above 0.

    *revision* is the engine revision of a stored record (None: the live
    engine). Revision 18 had ``τ = h / 2``; 14 through 17 the γ = 1.5
    curve with ``τ = (h / 2) / (2^(2/3) - 1)``. The linear fade of
    revisions before 14 is the audit's own (``flooreval``)."""
    try:
        decay = float(decay_minutes or 360)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(decay) or decay <= 0 or now is None:
        return None
    created = status_created_at(status, content=True)
    age = 0.0 if created is None else (now - created).total_seconds() / 60.0
    if not math.isfinite(age) or age < 0:
        age = 0.0
    # Own literals, not the kitchen's names: the plain hyperbola, with
    # τ the fade-out (the half-life). A subnormal fade can round to a
    # tau of 0, which must not divide.
    gamma = 1.0
    tau = decay if decay > 0.0 else 0.0
    if isinstance(revision, int) and revision < REV_FRESH_HALF:
        half = decay / 2.0
        if revision >= REV_FRESH_PLAIN:
            tau = half if half > 0.0 else 0.0
        else:
            gamma = 1.5
            tau = half / (2.0 ** (2.0 / 3.0) - 1.0) if half > 0.0 else 0.0
    if not tau > 0.0:
        return 1.0 if age == 0.0 else math.ldexp(1.0, -1022)
    ratio = age / tau
    if not math.isfinite(ratio) or ratio < 0:
        ratio = math.inf
    factor = math.exp(-gamma * math.log1p(min(ratio, 1e300)))
    if not factor > 0.0 or not math.isfinite(factor):
        return math.ldexp(1.0, -1022)
    return factor


def expected_fresh_factor(status: dict[str, Any], recipe: FeedRecipe,
                          now) -> float | None:
    """The freshness factor of the **first** "Favor Fresh Posts"
    modifier (see ``expected_freshness``): multiplicative modifiers
    apply once per type, so a duplicated one cannot square the fade.
    None when no freshness modifier touches the post."""
    for mod in recipe.kitchen.modifiers:
        if mod.type == 'freshness':
            return expected_freshness(status, mod.decay_minutes, now)
    return None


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


def _fire_badge_breaks(ordered, facts):
    # The threshold is the one the kitchen made from the scores of its
    # whole page (a post the guard drops later cannot move it); it must
    # be the page's 90th percentile of those scores, and the badge goes
    # exactly to the posts above it.
    if facts.fire is None or facts.scores is None:
        return
    flagged = set(facts.fire.get('ids') or ())
    threshold = facts.fire.get('threshold')
    page = facts.fire.get('scores')
    sound = page is None or threshold == heatmod.fire_threshold(page)
    for status in ordered:
        score = facts.scores.get(_sid(status), 0.0)
        wanted = threshold is not None and score > threshold
        if not sound or (_sid(status) in flagged) != wanted:
            yield _sid(status)


def _relevance_breaks(recipe, ordered, facts):
    if facts.relevance is None \
            or not relevancemod.focus_keywords(recipe.kitchen):
        return
    last = None
    for status in ordered:
        score = facts.relevance.get(_sid(status), 0.0)
        if score != score or (last is not None and score > last):
            yield _sid(status)
        else:
            last = score


def _spill_allowance(facts, per):
    """How many posts may go past *per* in their group on this page."""
    sizes = Counter(facts.groups.values())
    allowance = clustermod.spill_slots(
        len(facts.groups), len(sizes), per, sizes.values())
    claimed = facts.cluster_spill
    if isinstance(claimed, int) and not isinstance(claimed, bool) \
            and claimed >= 0:
        # The record may claim fewer slots than the groups justify
        # (a revision that did not spill). It cannot claim more.
        allowance = min(allowance, claimed)
    return allowance


def _cluster_breaks(recipe, ordered, facts, protected):
    grouping = _grouping(recipe)
    if facts.groups is None or grouping is None:
        return
    per = clustermod.max_per_cluster(grouping.max_per_cluster)
    allowance = _spill_allowance(facts, per)
    seen: Counter[int] = Counter()
    for status in ordered:
        group = facts.groups.get(_sid(status))
        if group is None:
            continue
        seen[group] += 1
        if seen[group] <= per:
            continue
        if allowance > 0:
            allowance -= 1
        elif _sid(status) not in protected:
            yield _sid(status)


def _fresh_breaks(recipe, ordered, facts):
    if facts.fresh is None or not any(
            mod.type == 'freshness' for mod in recipe.kitchen.modifiers):
        return
    # The recorded factor must be the formula's, within 1e-9.
    for status in ordered:
        recorded = facts.fresh.get(_sid(status))
        if recorded is None:
            continue
        wanted = expected_fresh_factor(status, recipe, facts.now)
        number = recorded if isinstance(recorded, (int, float)) \
            and not isinstance(recorded, bool) else None
        if (wanted is None or number is None
                or not abs(number - wanted) <= 1e-9):
            yield _sid(status)


def _instance_breaks(cap, ordered, facts, protected):
    counts = dict(facts.instance_counts or {})
    for status in ordered:
        server = host_of_account(account_of(status, wrapper=True))
        if not server:
            continue
        counts[server] = counts.get(server, 0) + 1
        if counts[server] > cap and _sid(status) not in protected:
            yield _sid(status)


def list_violations(recipe: FeedRecipe, ordered: list[dict[str, Any]],
                    facts: ListFacts) -> dict[str, list[str]]:
    """The posts of *ordered* that break a promise about the page, with the
    ids of the promises (see ``LIST_IDS``), in page order:

    * ``relevance_order``: with a focus the page is non-increasing by
      relevance; a post more relevant than the one before it, or whose
      relevance is not a number, breaks it.
    * ``cluster_cap``: at most ``max_per_cluster`` posts of each group,
      plus the spill that holds four posts on a short page (and fills a
      group that could not take its share). Those extra posts are
      allowed in page order; a post past that breaks it.
    * ``fresh_floor``: each post's freshness factor is the one the recipe
      calls for, recomputed here (the hyperbolic fade; the id is the
      historical name of the check).
    * ``instance_cap``: at most ``max_per_cluster`` posts per server over
      the cook session, for each diversity modifier that caps servers; the
      ones past the cap break it.
    * ``fire_badge``: a post wears the Popular badge exactly when its score
      is above the 90th percentile of the page's scores that are above 0
      (and a page whose such scores are all equal, or has none, gives
      none); one that wears it without, or lacks it with, breaks it (both
      directions).

    A post in ``facts.protected`` (a recomposition, D6) still counts toward
    ``cluster_cap`` and ``instance_cap`` but is never the post those caps
    drop: only unprotected posts are reported. It breaks every other
    promise (the hard filters ran earlier, and ordering and freshness are
    not cuts)."""
    protected = facts.protected or frozenset()
    over_cap = dict.fromkeys(
        sid for cap in instance_caps(recipe)
        for sid in _instance_breaks(cap, ordered, facts, protected))
    found: dict[str, list[str]] = {}
    for promise, broken in (
            ('fire_badge', _fire_badge_breaks(ordered, facts)),
            ('relevance_order', _relevance_breaks(recipe, ordered, facts)),
            ('cluster_cap',
             _cluster_breaks(recipe, ordered, facts, protected)),
            ('fresh_floor', _fresh_breaks(recipe, ordered, facts)),
            ('instance_cap', over_cap)):
        for sid in broken:
            found.setdefault(sid, []).append(promise)
    return found


def _judged_count(row, protected):
    """The posts *row*'s cut judged, and whether the count it gives is
    one a page protecting *protected* posts can have."""
    before = row['before']
    if 'judged' not in row:
        return before, True
    judged = row['judged']
    if isinstance(judged, bool) or not isinstance(judged, int) \
            or judged < 0 or judged > before:
        return before, False
    if not protected:
        # An ordinary page protects nobody: the cut judges all of it, and
        # the row must say so.
        return judged, judged == before
    # The posts the cut did not judge are the protected posts still there
    # (D6): never more of them than the recomposition protects. Some
    # protected posts may be gone before the cut (hard diet, reach,
    # viewer-hide), so the bound is one-sided.
    return judged, judged >= before - protected


def _clamped_row(row, wanted, judged):
    """Whether *row* kept the step, and cut the count, of revision 15."""
    spared = row['before'] - judged
    step = row['requested'] == wanted and row['used'] == row['requested']
    if step and 'trimmed' in row:
        step = bool(row['trimmed']) == heatmod.trimmed(
            row['used'], judged, spared)
    # The cut judges the unprotected posts only and claims nothing
    # spared: a protected post is never a candidate.
    count = not int(row.get('protected_kept') or 0) \
        and row['before'] - row['after'] == heatmod.hidden_count(
            row['used'], judged, spared)
    return step, count


def _stepped_row(row, wanted, judged, protected, pre_protected):
    """:func:`_clamped_row` for the step-down through revision 14."""
    # Revision 13 counts the protected posts the cut did not judge
    # toward the page minimum; up to 12 the judged posts stood alone.
    # A row with no judged count judged the whole page (spared 0 here;
    # its protected_kept is checked below).
    spared = 0 if pre_protected or 'judged' not in row \
        else row['before'] - judged
    step = row['requested'] == wanted and row['used'] == heatmod.legacy_used(
        row['requested'], judged, spared)
    claimed = int(row.get('protected_kept') or 0)
    hidden = row['before'] - row['after']
    if 'judged' in row:
        return step, not claimed and hidden == heatmod.legacy_hidden_count(
            row['used'], judged)
    return step, claimed >= 0 and (protected or not claimed) \
        and hidden + claimed == heatmod.legacy_hidden_count(
            row['used'], row['before'])


def heat_violations(recipe: FeedRecipe,
                    rows: list[dict[str, Any]] | None,
                    protected: frozenset[str] | set[str] | None = None,
                    engine_rev: int | None = None) -> list[str]:
    """The promises about the heat cut that a page breaks, from what each
    "Hide the Least Engaging" modifier asked for and did (``rows``, one per
    modifier, in order; None: nothing to judge):

    * ``heat_count``: the cut hid exactly the count its rule names of the
      n' posts it judged, and never all of them. A row says which posts it
      judged: its ``judged`` count (the unprotected posts of a
      recomposition, D6; the whole page when it is absent — an ordinary
      page or an older record's row).
    * ``heat_fallback``: the step asked for is the recipe's. From revision
      15 the step used is that same step (the page floor trims the count,
      it does not pick a cooler step), and a ``trimmed`` flag, when the
      row has one, matches whether the floor bound. Through revision 14
      the step used is the first one, from the one asked down, that leaves
      at least ``heat.MIN_LEFT`` posts on the page. *engine_rev* below 13
      keeps the older rule of that step-down: the judged posts alone.
      None is the current engine.

    A row of the older shape (one with a heat-level ``protected_kept`` and
    no ``judged``) keeps the step-down rule whatever *engine_rev* says: it
    judged the whole page and may spare posts the cut would have hidden.
    ``protected_kept`` is then the count it says it spared, and the count
    plus the posts it did hide must still be the cut's number. *protected*
    (a recomposition, D6) is what makes that allowed; an ordinary page
    (None) may not claim any. A row with a ``judged`` count claims
    nothing: the cut judges only the unprotected posts, and a protected
    post is neither counted nor hidden."""
    if rows is None:
        return []
    # Pinned to the boundary names, not ENGINE_REV. None is the current
    # engine (the clamped count). A row with no ``judged`` count is the
    # shape written before that count existed, and keeps the step-down
    # even when the record around it was rewritten.
    pre_protected = isinstance(engine_rev, int) \
        and engine_rev < REV_HEAT_JUDGED
    modern = engine_rev is None or (
        isinstance(engine_rev, int) and engine_rev >= REV_HEAT_CLAMP)
    mods = [mod for mod in recipe.kitchen.modifiers if mod.type == 'heat']
    kept = len(protected or ())
    found: list[str] = []
    if len(rows) != len(mods):
        found.append('heat_fallback')
    for mod, row in zip(mods, rows, strict=False):
        wanted = heatmod.whole(heatmod.clean(mod.percentile_threshold))
        judged, sound = _judged_count(row, kept)
        if modern and 'judged' in row:
            step, count = _clamped_row(row, wanted, judged)
        else:
            step, count = _stepped_row(row, wanted, judged, kept,
                                       pre_protected)
        if not sound:
            found.append('heat_count')
        if not step:
            found.append('heat_fallback')
        if not count:
            found.append('heat_count')
    return list(dict.fromkeys(found))
