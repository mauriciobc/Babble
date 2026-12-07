# SPDX-License-Identifier: GPL-3.0-or-later
"""The stages of one Feed Chef cook, in the order the engine runs them.

``FeedEngine._process_sync`` is the sequence; each function here is one
stage of it and works on the ``CookContext`` of the page: gather the
posts, check the follow list, the diet, network reach, the viewer's own
filters, the kitchen, the final guard, the caps. The audit calls stay in
the stage that owns the fact (the recorder only observes). The bodies were
moved out of the engine unchanged: each one starts by naming what it reads
from the context, so the statements below are the ones that ran inline.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from . import contract
from . import diet as dietmod
from . import kitchen as kitchenmod
from . import network_reach as reachmod
from . import pantry as pantrymod
from . import relevance as relevancemod
from . import sentiment as sentimentmod
from .audit import NULL, Recorder
from .decisionlog import FeedDecisionLogger
from .recipe import FeedRecipe, uses_connection
from .textutil import content_of

log = logging.getLogger('babble.feedchef')

# A page that carries its own cursor (a recomposition does: AC-06) says so
# with an explicit value, None included; anything else takes the pantry's.
_OWN_CURSOR = object()


class ScopeFetchError(Exception):
    """The posts of the recipe's scope (Home, a list, ...) could not be
    fetched in time. The page shows its error page with Try Again: an
    empty page that says "no more" would end the paging for good."""


class _Judge:
    """Memoizes the sentiment of each post for one cook: the diet, the
    kitchen and the guard all ask, and the engines are not cheap."""

    MISSING = object()

    def __init__(self):
        self._memo: dict[int, float | None] = {}

    def peek(self, status):
        """The score already asked for, or MISSING; never judges."""
        return self._memo.get(id(status), self.MISSING)

    def __call__(self, status):
        key = id(status)
        if key not in self._memo:
            self._memo[key] = sentimentmod.score_status(status)
        return self._memo[key]


class CookMode:
    """What a cook is for; one explicit value, never a set of booleans."""

    FIRST = 'first'
    OLDER = 'older'
    PEEK = 'peek'
    RECOMPOSE = 'recompose'


@dataclass(frozen=True)
class CookArgs:
    """The arguments of one cook that name the page (those of
    ``FeedEngine.process_feed``, which says what each one is).

    *mode* is one of ``CookMode``; None keeps the older call sites working
    and is read as first/older/peek from *max_id* and *peek*.
    *protected* is the visible set of a recomposition (D6): the kitchen and
    the guard keep those posts through heat, similarity grouping and
    diversity. *cluster_limit* is the D4 bound on the posts the grouping
    sees. Both are None for an ordinary cook, whose stages are unchanged.
    """

    max_id: str | None = None
    count: int = 80
    author_counts: dict[str, int] | None = None
    hide: Callable[[dict[str, Any]], bool] | None = None
    cook_id: str | None = None
    page_index: int = 0
    hop: int = 0
    instance_counts: dict[str, int] | None = None
    peek: bool = False
    exclude: frozenset[str] | set[str] | None = None
    variant: dict[str, Any] | None = None
    mode: str | None = None
    protected: frozenset[str] | None = None
    cluster_limit: int | None = None

    def cook_mode(self) -> str:
        """The mode, from *mode* when it was named and else from the
        older signals (a peek, an older page, the first page)."""
        if self.mode:
            return self.mode
        if self.peek:
            return CookMode.PEEK
        return CookMode.OLDER if self.max_id else CookMode.FIRST


@dataclass
class CookContext:
    """What every stage of one page reads: the recipe and the arguments of
    the cook, its clock, the recorder and the decision log. It is not
    written to after ``begin``: what one stage hands to the next (the
    trends, the judge, the stage clocks) is its return value."""

    engine: Any
    recipe: FeedRecipe
    args: CookArgs
    now: datetime
    cancel: Any
    on_stage: Callable[[str, list[dict[str, Any]]], None] | None
    audit: Any
    logger: FeedDecisionLogger


def notify(ctx: CookContext, stage: str, posts) -> None:
    """Tell the caller's ``on_stage`` (if any) the posts a stage left."""
    on_stage = ctx.on_stage
    if on_stage:
        items = list(posts)
        ctx.engine.ui_idle(lambda: on_stage(stage, items))


def begin(engine, recipe, args: CookArgs, *, on_stage, cancel) -> CookContext:
    """The recorder and the decision log of the page, and its context."""
    audit = (Recorder(
        recipe, account_key=engine.account_key,
        self_id=engine.self_account_id, cook_id=args.cook_id or '',
        page_index=args.page_index, hop=args.hop, cursor_in=args.max_id,
        count=args.count, app_version=engine.app_version,
        # Only the first page of a refresh is a trial of the A/B
        # optimizer: a peek, and a page loaded further down, are not.
        variant=None if args.peek or args.page_index else args.variant)
        if engine.audit else NULL)
    logger = FeedDecisionLogger(recipe.id, audit, args.cook_id,
                                account_key=engine.account_key)
    logger.persistent = engine.persist_log
    if audit.enabled:
        audit.identity['cook_id'] = logger.cook_id
        if args.peek:
            audit.peeked()
    return CookContext(
        engine=engine, recipe=recipe, args=args, now=engine.clock(),
        cancel=cancel, on_stage=on_stage, audit=audit, logger=logger)


def start_trends(ctx: CookContext):
    """Trends on a separate executor (Babble deviation from Java
    deadlock); the future, or None when the recipe has no trending
    modifier."""
    engine = ctx.engine
    if not kitchenmod.has_trending(ctx.recipe):
        return None
    # The shared in-flight job when the engine offers one (no queue of
    # fetches behind a slow one); a fake engine keeps its old submit.
    shared = getattr(engine, 'trends_future', None)
    return (shared(ctx.recipe) if shared is not None
            else engine.trends_executor.submit(engine.server_trends,
                                               ctx.recipe))


def _not_shown(posts, shown_ids):
    """The posts not already on screen (a boost counts by the post it
    shows as well as by itself)."""
    if not shown_ids:
        return posts
    return [post for post in posts
            if str(post.get('id') or '') not in shown_ids
            and str(content_of(post).get('id') or '')
            not in shown_ids]


def _pantry_tags(ctx: CookContext):
    """The hashtags the first page fetches beside the scope."""
    if ctx.args.max_id is None and ctx.engine.fetch_hashtag is not None:
        return list(ctx.recipe.pantry.hashtags_include[:3])
    return []


def _pantry_deadline(ctx: CookContext, tags) -> float:
    """When the pantry's fetches, More Like This included, must be done
    (``time.monotonic()``), counted from before the first one starts."""
    engine = ctx.engine
    return time.monotonic() + (engine.pantry_timeout_base
                               + engine.pantry_timeout_per_tag * len(tags))


def _start_fetches(ctx: CookContext, tags, deadline):
    """The scope and the hashtags, fetched on a pool of this run."""
    engine = ctx.engine
    args = ctx.args
    # One pool per run: a fetch that outlives its deadline cannot be
    # cancelled, and must not hold a worker a later run needs. Its
    # thread ends on its own (the bridge bounds every fetch).
    pool = ThreadPoolExecutor(
        max_workers=1 + len(tags), thread_name_prefix='feedchef-pantry')
    cancel = ctx.cancel

    def bound(fetch):
        # This cook's cancel and the pantry deadline, taken now: by the
        # time the pool thread starts, a newer cook may have replaced the
        # engine's event. A hung request ends at whichever comes first.
        def run(*fetch_args):
            engine.bind_cancel(pantrymod.CancelAfter(cancel, deadline))
            return fetch(*fetch_args)
        return run

    scope_future = pool.submit(bound(engine.fetch_scope), args.max_id,
                               args.count)
    tag_futures = [(tag, pool.submit(bound(engine.fetch_hashtag), tag,
                                     args.count))
                   for tag in tags]
    pool.shutdown(wait=False)
    return scope_future, tag_futures


def _more_like_this(ctx: CookContext, scope_future, tag_futures, deadline,
                    expired):
    """More Like This runs while the scope is already being fetched, so
    its stagger (up to 0.9 s) does not delay page one (Java does it
    before the wait for the latch; the fetches started first here).
    Its searches are still 450 ms apart, and it issues none once the
    pantry's *deadline* has passed (*expired* is then made true)."""
    engine = ctx.engine
    audit = ctx.audit
    mlt_posts: list[dict[str, Any]] = []
    if ctx.args.max_id is None and engine.search_statuses is not None:
        mlt_failed: list[bool] = []
        try:
            mlt_posts = pantrymod.fetch_more_like_this(
                ctx.recipe,
                pantrymod.budgeted(engine.search_statuses, deadline,
                                   ctx.cancel,
                                   bind=pantrymod.cancel_binder(engine)),
                terms=audit.trace.focus_of if audit.enabled else None,
                sequences=(audit.trace.focus_seq if audit.enabled
                           else None),
                pause=engine.stagger(ctx.cancel),
                scope=engine.account_key, deadline=deadline,
                expired=expired, failed=mlt_failed)
            if mlt_failed:
                audit.soft_failure('more_like_this')
            mlt_posts = _not_shown(mlt_posts, ctx.args.exclude or ())
        except (pantrymod.Cancelled, InterruptedError):
            scope_future.cancel()
            for _tag, future in tag_futures:
                future.cancel()
            raise
    return mlt_posts


def _wait_fetches(ctx: CookContext, deadline, scope_future, tag_futures):
    """Wait for the fetches, up to the deadline (``time.monotonic()``,
    set before More Like This ran): the futures that did not answer in
    time, and whether any did not."""
    cancel = ctx.cancel
    logger = ctx.logger
    futures = [scope_future] + [future for _tag, future in tag_futures]
    # Sliced wait: a cancel must not leave the single run worker
    # blocked until the deadline.
    pending = set(futures)
    while pending and not cancel.is_set():
        left = deadline - time.monotonic()
        # A last look (timeout 0) at what finished while More Like This
        # used the budget, then stop.
        _done, pending = wait(pending, timeout=max(0.0, min(0.1, left)))
        if left <= 0:
            break
    if cancel.is_set():
        for future in futures:
            future.cancel()
        raise InterruptedError('cancelled')
    timed_out = False
    if pending:
        # A fetch that missed the deadline is dropped; its late result
        # is never read.
        timed_out = True
        for future in pending:
            future.cancel()
        logger.add_error('pantry: %d fetch(es) timed out' % len(pending))
    return pending, timed_out


def _fetched_posts(ctx: CookContext, pending, scope_future, tag_futures):
    """The scope's posts and the hashtags' (a scope that failed or timed
    out raises; a hashtag that did is only recorded)."""
    logger = ctx.logger
    audit = ctx.audit
    shown_ids = ctx.args.exclude or ()
    hashtag_posts: list[dict[str, Any]] = []
    if scope_future in pending:
        logger.add_error('scope: timed out')
        logger.persist()
        raise ScopeFetchError('the posts did not load in time')
    try:
        scope_posts = _not_shown(scope_future.result(), shown_ids)
    except Exception as error:
        logger.add_error('scope:%s' % error)
        logger.persist()
        raise
    for tag, future in tag_futures:
        if future in pending:
            continue
        try:
            found = _not_shown(future.result(), shown_ids)
            hashtag_posts.extend(found)
            audit.hashtag_fetched(tag, found)
        except Exception as error:
            logger.add_error('hashtag:%s:%s' % (tag, error))
            audit.soft_failure('hashtag')
    return scope_posts, hashtag_posts


def _pantry_ready(ctx: CookContext, pantry,
                  timed_out: bool) -> pantrymod.PantryResult:
    """The audit calls of a pantry that is built (``gather``'s tail; the
    time window's preset pantry shares it)."""
    audit = ctx.audit
    audit.fetched(pantry.more_like_this, pantry.hashtag_posts,
                  pantry.scope_items)
    audit.pantry(pantry.items)
    audit.counts(ctx.args.author_counts, ctx.args.instance_counts)
    pantry.timed_out = timed_out
    notify(ctx, 'PANTRY', pantry.items)
    return pantry


def gather(ctx: CookContext) -> pantrymod.PantryResult:
    """Fetch the scope, the hashtags and More Like This, and merge them
    into the pantry."""
    recipe = ctx.recipe
    args = ctx.args
    audit = ctx.audit
    if ctx.cancel.is_set():
        raise InterruptedError('cancelled')
    ctx.engine.bind_cancel(ctx.cancel)
    tags = _pantry_tags(ctx)
    # The pantry's whole budget runs from here: More Like This is part of
    # it, not before it (finding F6b).
    deadline = _pantry_deadline(ctx, tags)
    scope_future, tag_futures = _start_fetches(ctx, tags, deadline)
    mlt_expired: list[bool] = []
    mlt_posts = _more_like_this(ctx, scope_future, tag_futures, deadline,
                                mlt_expired)
    pending, timed_out = _wait_fetches(ctx, deadline, scope_future,
                                       tag_futures)
    if mlt_expired:
        timed_out = True
        ctx.logger.add_error('pantry: more like this timed out')
    scope_posts, hashtag_posts = _fetched_posts(
        ctx, pending, scope_future, tag_futures)

    pantry = pantrymod.build_pantry(
        recipe,
        scope_posts=scope_posts,
        hashtag_posts=hashtag_posts,
        more_like_this=mlt_posts,
        max_id=args.max_id,
        count=args.count,
        origins=audit.trace,
    )
    return _pantry_ready(ctx, pantry, timed_out)


def preset_pantry(ctx: CookContext, scope_posts, hashtag_posts=(),
                  more_like_this=(), *, has_more=None,
                  timed_out=False) -> pantrymod.PantryResult:
    """The pantry of a cook over posts that were fetched earlier (the
    time window's emissions cook everything its pages fetched so far,
    plus the fast path's hashtags and More Like This). *has_more* is the
    window's own: whether the last scope page it fetched was full."""
    if ctx.cancel.is_set():
        raise InterruptedError('cancelled')
    pantry = pantrymod.build_pantry(
        ctx.recipe,
        scope_posts=scope_posts,
        hashtag_posts=list(hashtag_posts),
        more_like_this=list(more_like_this),
        max_id=None,
        count=ctx.args.count,
        origins=ctx.audit.trace,
    )
    if has_more is not None:
        pantry.has_more = bool(has_more)
    return _pantry_ready(ctx, pantry, timed_out)


def ready(ctx: CookContext, judge=None):
    """The sentiment judge and the clock of the page, then the follow
    list when the recipe's network reach needs it (fail closed: wait for
    the list, or fail the cook). Returns the judge, whether Bluesky is read
    natively, and the page's one follow-graph snapshot (None when no stage
    reads it). *judge*: one carried over the time window's emissions, which
    cook the same posts again and again (a post is judged once)."""
    engine = ctx.engine
    recipe = ctx.recipe
    now = ctx.now
    cancel = ctx.cancel
    audit = ctx.audit
    logger = ctx.logger
    judge = judge if judge is not None else _Judge()
    native = bool(engine.native_bluesky())
    audit.clock(now, native)
    needs = reachmod.needs_follow_list(recipe.pantry.network_reach)
    if needs:
        # Fail closed: wait for the list, or fail the cook. The recipe's
        # depth starts (or deepens) the graph load; a known list answers
        # at once while the deeper walk runs in the background.
        try:
            engine.await_follow_list(
                cancel, max_degrees=int(
                    recipe.pantry.network_reach.max_degrees or 1))
        except reachmod.FollowListError as error:
            audit.follow_state(None, error=True)
            logger.add_error('reach:%s' % error)
            logger.persist()
            raise
    # One snapshot for the whole page: reach, the Connections bonus and the
    # final guard then judge the same graph even if the background walk
    # lands between them (None when no stage reads it).
    follow = None
    if needs or uses_connection(recipe):
        follow = engine.reach.cache_snapshot()
        # The record keeps the list's state for Connections too: a replay
        # cannot rebuild the bonus without it.
        audit.follow_state(follow, wanted=reachmod.graph_depth(recipe))
    return judge, native, follow


def diet(ctx: CookContext, pantry, judge, native):
    """The diet: the posts it lets through."""
    after_diet, decisions = dietmod.apply_diet(
        pantry.items, ctx.recipe, sentiment=judge, native_bluesky=native)
    ctx.audit.diet_decisions(decisions)
    return after_diet


def reach(ctx: CookContext, after_diet, follow=None):
    """Network reach: the posts of the people the recipe lets in.
    *follow* is the page's snapshot (None: read the cache now)."""
    logger = ctx.logger
    try:
        after_reach, _stats = reachmod.apply_network_reach(
            after_diet, ctx.recipe, ctx.engine.reach, follow)
    except reachmod.FollowListError as error:
        logger.add_error('reach:%s' % error)
        logger.persist()
        raise
    ctx.audit.reach_removed(after_diet, after_reach)
    return after_reach


def viewer_hide(ctx: CookContext, after_reach):
    """Drop the posts the viewer's own filters hide, before the kitchen."""
    now = ctx.now
    hide = ctx.args.hide
    audit = ctx.audit
    hidden: list[str] = []
    if hide is not None:
        shown = []
        for status in after_reach:
            if (hide(status, now) if getattr(hide, 'takes_now', False)
                    else hide(status)):
                hidden.append(str(status.get('id') or ''))
            else:
                shown.append(status)
        after_reach = shown
        audit.viewer_checked(
            hidden, [str(status.get('id') or '') for status in shown])
    return after_reach


def kitchen(ctx: CookContext, after_reach, judge, trends_future, follow=None):
    """The kitchen: score, group, cut by heat, order and cap each person.
    Returns the page, the scores and the kitchen's meta. *follow* is the
    page's follow-graph snapshot (None: read the cache now)."""
    recipe = ctx.recipe
    now = ctx.now
    args = ctx.args
    audit = ctx.audit
    server = kitchenmod.EMPTY_TRENDS
    if trends_future is not None:
        try:
            server = trends_future.result(timeout=5)
        except Exception:
            server = kitchenmod.EMPTY_TRENDS
            audit.soft_failure('trends')
    if trends_future is not None and server is kitchenmod.EMPTY_TRENDS \
            and time.time() < getattr(ctx.engine, '_trend_failure_until',
                                      0.0):
        # The fetch itself failed: empty trends must not look like a
        # server with nothing trending.
        audit.soft_failure('trends')
    audit.trends_seen(server)

    # A focused page that expands its words needs the bundled synonym
    # database: read once, here on the worker (never at import or on the
    # main thread), and only when the recipe asks for fuzzy matching.
    if recipe.kitchen.enable_fuzzy_matching \
            and relevancemod.focus_keywords(recipe.kitchen):
        relevancemod.ensure_synonyms()

    sentiment_by_id = {}
    if sentimentmod.recipe_needs_sentiment(recipe):
        for status in after_reach:
            sid = str(status.get('id') or '')
            score = judge(status)
            if sid and score is not None:
                sentiment_by_id[sid] = score

    protection = kitchenmod.Protection(
        ids=frozenset(args.protected or ()),
        cluster_limit=args.cluster_limit)
    # "Connections" adds a flat bonus for the people the viewer follows:
    # the same degree-one list "Only People I Follow" filters with, read
    # without waiting (an unknown list is no bonus, never a failed cook).
    following = None
    if uses_connection(recipe):
        if follow is not None:
            following = follow.following_ids
        else:
            following = ctx.engine.reach.cache_snapshot().following_ids
    return kitchenmod.score_statuses(
        after_reach, recipe, server=server,
        sentiment_by_id=sentiment_by_id, author_counts=args.author_counts,
        instance_counts=args.instance_counts, now=now, audit=audit,
        protection=protection, following_ids=following)


def guard(ctx: CookContext, pantry, ordered, score_map, kitchen_meta,
          judge, native, follow=None):
    """The final contract guard over the kitchen's page, and the
    sentiment scores the audit keeps. *follow* is the page's follow-graph
    snapshot (None: read the cache now)."""
    engine = ctx.engine
    recipe = ctx.recipe
    now = ctx.now
    audit = ctx.audit
    logger = ctx.logger
    ordered, guard_stats = check_promises(
        engine, recipe, ordered, judge, logger, native, audit,
        follow=follow, facts=contract.ListFacts(
            relevance=kitchen_meta.get('relevance_scores'),
            groups=kitchen_meta.get('groups'),
            fresh=kitchen_meta.get('fresh'),
            instance_counts=ctx.args.instance_counts, now=now,
            heat=kitchen_meta.get('heat_steps'), scores=score_map,
            fire=kitchen_meta.get('fire'),
            fresh_fallback=bool(kitchen_meta.get('fresh_fallback')),
            protected=(frozenset(ctx.args.protected)
                       if ctx.args.protected else None)))
    audit.judged_scores(judge, pantry.items)
    if ctx.args.protected:
        protected = frozenset(ctx.args.protected)
        guard_stats['protected'] = sum(
            1 for status in ordered
            if str(status.get('id') or '') in protected)
    return ordered, guard_stats


def caps(ctx: CookContext, ordered):
    """Posts per person and per server in the cook session after this
    page (the counts the next page starts from)."""
    recipe = ctx.recipe
    author_counts = ctx.args.author_counts
    instance_counts = ctx.args.instance_counts
    capped = [mod for mod in recipe.kitchen.modifiers
              if mod.type == 'diversity']
    counts = (kitchenmod.tally_authors(ordered, author_counts)
              if capped else dict(author_counts or {}))
    by_server = any(kitchenmod.diversity_dimensions(mod)[1]
                    for mod in capped)
    instances = (kitchenmod.tally_instances(ordered, instance_counts)
                 if by_server else dict(instance_counts or {}))
    return counts, instances


def finish(ctx: CookContext, pantry, ordered, score_map, counts,
           instances, *, cursor_out=_OWN_CURSOR) -> None:
    """Hand the page to the recorder and write the decision log."""
    cancel = ctx.cancel
    audit = ctx.audit
    logger = ctx.logger
    if cursor_out is _OWN_CURSOR:
        cursor_out = pantry.scope_oldest_id
    audit.finish(ordered, score_map, counts, cursor_out, instances)
    if cancel.is_set():
        audit.cancelled()
    logger.persist()


@dataclass
class FeedResult:
    items: list[dict[str, Any]]
    next_page_max_id: str | None
    has_more: bool
    score_map: dict[str, float] = field(default_factory=dict)
    scope_oldest_id: str | None = None
    kitchen_meta: dict[str, Any] = field(default_factory=dict)
    logger: FeedDecisionLogger | None = None
    # The final contract guard: posts checked, and dropped by promise id
    # (always empty unless a stage has a bug).
    guard: dict[str, Any] = field(
        default_factory=lambda: {'checked': 0, 'dropped': {}})
    # Posts per person in the cook session after this page, for the next
    # one (see ``author_counts`` of ``process_feed``).
    author_counts: dict[str, int] = field(default_factory=dict)
    # The same for servers ("Limit Posts per Person" with the instance
    # dimension).
    instance_counts: dict[str, int] = field(default_factory=dict)
    # The raw source lists of this page (the scope's own posts, and the
    # hashtag and More Like This ones mixed in): the time window's
    # background fetch starts from them, so its emissions cook them
    # again with everything the window fetched.
    scope_items: list[dict[str, Any]] = field(default_factory=list)
    hashtag_posts: list[dict[str, Any]] = field(default_factory=list)
    more_like_this: list[dict[str, Any]] = field(default_factory=list)


def cook(ctx: CookContext, pantry, judge, native, trends, *, follow=None,
         cursor_out=_OWN_CURSOR, before_finish=None, **fields) -> FeedResult:
    """The stages from the diet to the decision log, the same for a page
    and for a window emission; each caller does its own head (what it
    gathers) and names the fields of the result that are its own
    (*fields*: the cursors and the raw source lists). *cursor_out* names
    the record's cursor when the caller keeps one of its own.

    *before_finish* is the recomposition's last transaction: it sees the
    ranked rows and may reconcile/trim them before the audit record is
    built, so the record describes what is actually shown."""
    after_diet = diet(ctx, pantry, judge, native)
    after_reach = viewer_hide(ctx, reach(ctx, after_diet, follow))
    notify(ctx, 'DIET', after_reach)
    ordered, score_map, kitchen_meta = kitchen(
        ctx, after_reach, judge, trends, follow)
    ordered, guard_stats = guard(
        ctx, pantry, ordered, score_map, kitchen_meta, judge, native, follow)
    notify(ctx, 'KITCHEN', ordered)
    if before_finish is not None:
        before_finish(ctx, ordered, score_map)
    counts, instances = caps(ctx, ordered)
    finish(ctx, pantry, ordered, score_map, counts, instances,
           cursor_out=cursor_out)
    return FeedResult(
        items=ordered, has_more=pantry.has_more, score_map=score_map,
        kitchen_meta=kitchen_meta, logger=ctx.logger, guard=guard_stats,
        author_counts=counts, instance_counts=instances, **fields)


def recompose(ctx: CookContext, statuses: list[dict[str, Any]], *,
              cursor: str | None, has_more: bool,
              recomposition: dict[str, Any] | None = None,
              origins=None,
              before_finish=None) -> FeedResult:
    """The full funnel over posts that were fetched earlier: a refresh's
    retained candidates plus its deltas, already deduplicated.

    It never calls ``gather()``: that would fetch a first page and replace
    the union. The pantry is presets over the union, and the stages from
    the diet on are the shared ones, so no ranking is duplicated. The older
    paging state is carried in (*cursor*, *has_more*) and never recomputed
    from the union: a refresh only moves the newer-than mark.

    *origins* is the optional ``CandidatePool`` provenance (wrapper id ->
    origins) of the same union. After the pantry has merged it (which can
    only see one bucket), the trace is relabelled from the pool, so each
    post keeps the origin it really had and the sources are not all scope.
    """
    if recomposition is not None:
        # Before ``cook``: its ``finish`` builds the record, so the facts
        # must be in ``Recorder.identity`` (what ``auditbuild`` spreads
        # into the record) by then. It is an additive top-level key, so a
        # schema-2 reader that does not know it still reads the page.
        # The same dict is shared with ``before_finish``, which adds the
        # committed-pool and reconciliation facts before the record is
        # built: a record must not go stale behind the shown list.
        identity = getattr(ctx.audit, 'identity', None)
        if isinstance(identity, dict):
            identity['recomposition'] = recomposition
    trends = start_trends(ctx)
    pantry = preset_pantry(ctx, statuses, has_more=has_more)
    if origins is not None and getattr(ctx.audit, 'trace', None) is not None:
        ctx.audit.trace.relabel(origins)
        ctx.audit.recomposition_inputs(statuses, origins)
    judge, native, follow = ready(ctx)
    result = cook(ctx, pantry, judge, native, trends, follow=follow,
                  cursor_out=cursor,
                  before_finish=before_finish,
                  next_page_max_id=cursor, scope_oldest_id=cursor,
                  scope_items=list(statuses))
    if recomposition is not None:
        result.kitchen_meta['recomposition'] = recomposition
    return result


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
    if protected and facts.heat:
        # The overrun a recomposition is allowed: a row may say it spared
        # heat victims, but no more than the protected posts still here.
        kept_protected = sum(
            1 for status in kept
            if str(status.get('id') or '') in protected)
        if any(int(row.get('protected_kept') or 0) > kept_protected
               for row in facts.heat):
            dropped['heat_count'] = dropped.get('heat_count', 0) + 1
            logger.add_error('contract:heat_count')
            log.warning('feedchef: contract heat_count broken by a '
                        'protected count the page does not hold')
    for promise_id in contract.fresh_fallback_violations(
            recipe, facts.fresh_fallback):
        dropped[promise_id] = dropped.get(promise_id, 0) + 1
        logger.add_error('contract:%s' % promise_id)
        log.warning('feedchef: contract %s broken by the page: the '
                    'freshness fallback was not needed', promise_id)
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
