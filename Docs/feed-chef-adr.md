# ADR — Feed Chef v1 (Babble)

Status: accepted for implementation. Behaviour source of truth is mashdon
`master` @ `23277cd1ca40f6fe618c4f246896fd80777bf4ea`, not the PRD where they
diverge. **Two Java revisions are pinned.** `23277cd` is the reference of the
v1 rows below (contract table, deviations 1 to 19). `bc0b874` (moshidon,
branch `claude/review-feed-recipe-timelines-hZSbi`) is the reference of Phase 1
(engine revision 3): the relevance sort, the similarity grouping and its
weights (0.1 / 0.7 / 0.2), the freshness floor and the 450 ms stagger
(deviations 6, 20 to 24, and the freshness and diversity rows). A row or
deviation that names one SHA means that one. The PRD describes newer behaviour that is **not** on that master
SHA; Babble v1 does not implement PRD-only rows. Adversarial review:
Project store `internal/feed-chef-plan-adversarial-review-deep.md`.

## Product one-liner

**Catch Up** is a period digest of the home timeline (skim grid/list).
**Feed Chef** is a continuous recipe-driven timeline with a chosen scope and
client-side modifiers. They coexist; neither replaces the other. Ranked-home
(`Docs/timeline-algorithm.md`) and mashdon `AlgorithmicTimeline` stay out of
v1.

## Contract table (Java × PRD × Babble v1)

| Capability | Java `master` | PRD | Babble v1 |
|---|---|---|---|
| `pantry.time_window_hours` | absent | pantry 1–12 h | **v1.1: gated like Moshidon** — backfill only when set (1–12); `RequestMode` stays an implementation detail, not a recipe field |
| `RequestMode` / `onTimelineCacheUpdated` | absent | yes | **v1.1:** the window's emissions are the `onTimelineCacheUpdated` flow (deviation 26); the enum itself stays out |
| `expected_outcome` | absent | yes | **absent** |
| Pantry fetch shape | 1 scope + ≤3 tags if `maxId is None` + MLT search if focus; timeout `30+10*n`; partial | + window | **= Java** (parallel, enforced timeout); Babble `has_more` follows **scope page fullness** (not “single_task only”) so scope-oldest pagination works with tags/MLT |
| UI cursor | last id after kitchen sort | oldest of merged pantry | **smallest wrapper id of the scope response** (deliberate fix) |
| Base score | fav·1 + reblog·2.5 + reply·1.5 on content | same | **= Java** (not Elk `rank()`) |
| `freshness` | `23277cd`: `score *= factor`. `bc0b874`: `score *= 0.6 + 0.4 * factor`, with the floor of 0.2 on the factor | blend 0.4 | **Revision 19 and later: plain hyperbolic fade (γ=1) whose half-life is the fade-out, no floor, no blend (deviation 21); revision 18 re-reads with half the fade-out as the half-life, and 14 through 17 with γ=1.5.** Engagement is `ln(1 + reactions + connection) + 0.5`, and the connection bonus (stored points ÷ 25) sits inside that log. The 0.2 floor is how revisions 12 and 13, and older records that recorded a lift, are re-read |
| `heat` / `diversity` | heat after scores, before structural; diversity pre-sort, author only | PRD order / instance | **Java order; revision 15 hides a clamped exact count (at least 4 posts left), the lowest first.** The step-down is how records through revision 14 are verified (see Promises) |
| `similarity_cluster` / TF-IDF / synonyms | present | present | **active** since engine revision 3: TF-IDF relevance sort and similarity grouping (deviations 6, 20); **fuzzy expansion** (revision 16) maps a post word onto a focus term when the Jaccard of their character-trigram sets is at least 0.5. A bag of trigrams is not a feature. Synonyms only with a database (no `synonyms.json` 16 MB LGPL in the binary); grouping needs the optional `kmedoids` package and says so when it is missing |
| Sentiment | `SimpleSentimentAnalyzer` + `sentiment_words.json` (~94 KB); often `0` if missing | present | **Vendored VADER (EN) + LeIA (pt*)** — MIT, no PyPI; activates `positive_only` / `sentiment_boost` (Babble upgrade, not Java JSON parity) |
| Server trends | deadlocked same executor | own executor / 2 s | **separate thread + 5 min memory cache**; never nest `submit`+`get` on that pool |
| Network reach | degree 1 only; `null` disables; author = **boosted** content account; everyone passes while the list loads or is empty | BFS / null=∞ | **BFS to `max_degrees` (revision 7), bounded and persisted; null=off; boosted author** (= Java), but **fails closed** (deviation 12) |
| More Like This | same timeline pantry when focus is set; UI can set focus | dedicated fragment | **pantry MLT = Java**; focus via import **or** timeline “More like this” (no dedicated fragment) |
| Builder controls | full (icon, lists, diet/kitchen sliders, modifiers) + preview sheet | full | Java form fields in a HIG `Adw.Dialog` (`src/feedchefbuilder.py`), without `include_unknown` (deviation 7), plus an icon table, `positive_only`, `sentiment_boost`, the similarity grouping (posts per group, which post stays), the server dimension of the person cap, and a **preview** (`FeedChefPreviewDialog`, own engine) |
| Import confirm | always confirm (name/author); then upsert replaces silently | varies | **= Java** (always confirm; replace without a second prompt) |
| Engine lifetime | `new` per view | factory singleton | **= Java** (no singleton) |

## Explicit Babble deviations

1. Pagination cursor = oldest status id from the **scope** fetch, not the
   last kitchen-sorted row and not the merged-pantry oldest id.
2. Server trend fetch runs on a dedicated worker; the trends worker calls
   `fetch_trends` directly (no nested `submit`+`get` on the same pool).
3. `babble://feedchef?recipe=` is handled in `BabbleApplication.on_open`
   before OAuth; Base64 URL-safe with padding restored; host must be
   `feedchef` (not an arbitrary path segment).
4. Fuzzy matching (revision 16) maps a post word onto a focus term when
   the Jaccard of their character-trigram sets is at least 0.5, at weight
   `0.5 * similarity * score`. A bag of trigrams is not a feature.
   Synonym expansion still needs a database, and Babble ships none
   (no 16 MB LGPL `synonyms.json`). `relevance.set_synonyms()` takes one
   when an app has it. The builder has no control for the flag: an imported
   recipe's value is kept (on when absent).
5. Sentiment is **vendored VADER + LeIA** (`src/feedchef/vendor/`, MIT
   NOTICE), not mashdon’s JSON lexicon and not a PyPI dependency: the
   copies track upstream master (VADER `44fc044`, 2026-03-02; LeIA
   `5daede6`, 2022-01-18), which no PyPI release carries (vaderSentiment
   3.3.2 is from 2020; PyPI's `LeIA` is another project; `leia-br` is an
   unofficial repackaging). The NOTICE records the revisions. `pt` /
   `pt-*` status language → LeIA, `en` / `en-*` → VADER, any other language, or none
   and no confident guess → not judged (deviation 15). Scores are VADER
   `compound` in [-1, 1].
6. **A focus orders the page by relevance** (engine revision 3; this lifts the
   first version's fallback to `base_sort`). Java's `applyRelevanceSort` is
   ported (`src/feedchef/relevance.py`): a TF-IDF vector per post (augmented
   TF, smoothed IDF `log(N / (1 + df)) + 1`, at most 100 terms) over the posts
   that are left after the grouping and the heat cut, the reference vector of
   `active_focus_keywords` with `active_focus_weights` (all 1.0 when they are
   not given for every keyword, 0.1 for a weight not above zero), and the
   cosine; the page is ordered by it, then by the tie rule of deviation 16.
   The focus replaces `base_sort` while it is set, as in Java. What differs:
   the fuzzy expansion (synonyms, and word-level trigram Jaccard) follows
   the recipe's `enable_fuzzy_matching`, as for deviation 4; a
   keyword is lowercased and stripped of accents like the words of a post
   (Java compares it as written); sums run over sorted terms, so a score does
   not depend on dictionary order. The code is plain Python, not numpy: at the
   size of a page (120 posts: 2 ms measured by `feedchef relevance`) a loop is
   fast enough, and a BLAS sum need not round like a loop, which a replay
   would show. A recipe that sets no focus is untouched. The audit records
   `score.relevance` for every post that reached the order.
7. The Java builder is ported in part, on purpose (see Builder below). Not
   exposed, each for a reason in the code, not for want of time:
   `include_unknown` (the only thing it does is switch the follow filter
   off, which "Only People I Follow" already does). The
   similarity grouping ("Group Similar Posts": posts per
   group and which post stays) and the server dimension of the person cap
   ("Count Servers Too") are exposed since engine revision 3, each active in
   the kitchen; a control for the grouping is shown but not editable, with the
   reason, while the optional packages it needs are missing.
8. The scope cursor is `pantry.scope_cursor`: the smallest **wrapper** id
   (integers when all are digits, else the last item), because Mastodon
   pages by the timeline entry id and a boost carries the old date of the
   boosted post. `oldest_id()` stays the mirror of Java's `next_page_max_id`.
9. A recipes file that cannot be read (or is not a JSON list) is renamed to
   `<name>.corrupt-<unix-ts>` (mode 0600) before a save or delete writes;
   Java wipes it. `load_recipes` stays read-only.
10. More Like This is per post (an entry in the post's overflow menu, added
   through the generic `page.` hook of `statusmenu`), not on the top post.
   Keywords are the top 5 TF-IDF terms of the post against the current
   timeline (the post alone when empty); accents are stripped and the 39
   Java stopwords apply. The focus those keywords make orders the page by
   relevance (deviation 6) and fades with `focus_decay` (deviation 23).
11. The timeline is a `TimelinePage` over `feedchefsource.FeedChefSource`.
    Its `RequestScope` supersedes a request in flight (the source answers
    CANCELLED and stops the engine), so no request gate of its own is kept.
    Older pages use the scope cursor of the last result, not TimelinePage's
    id cursor. A refresh fetches newer scope pages with `min_id` until a
     short/empty page, the pantry deadline or the page cap, and pages each
     included hashtag through the same bounded pager. The source keeps a
     monotonic resume mark per hashtag, so a truncated hashtag gap continues
     on the next accepted pull without moving the scope high-water mark.
     The refresh reruns active More Like This searches and recomposes the
     retained candidates plus the
    deltas through the full funnel. It applies the new kitchen order without
    clearing the list; posts visible at refresh start are protected from heat,
    grouping and diversity cuts, while hard filters still apply. The committed
     pool keeps the fixed 1,000-candidate cap: hidden candidates are trimmed
     oldest-first, and only visible rows alone may overflow in memory and skip
     disk persistence. Stream/window changes that land during the refresh are
     journaled and replayed with delete > edit > insert precedence, including
     boost wrappers; the audit carries the additive reconciliation delta. Every
     fetch is cancellable end to end.

12. **"Only People I Follow" fails closed.** Java let everyone in while the
    follow list was loading or empty. Here the content author (the boosted
    account for a boost) must be within `max_degrees` or be the viewer.
    Degrees come from the follow graph, walked breadth-first from the
    viewer's list: the viewer is 0, a follow 1, their follows 2, and so on.
    Above degree one the walk reads one page of each account's following
    and spends at most 40 requests per preload; a graph cut by that budget,
    or by a failed page of a later account, is flagged `truncated`, and an
    account it did not reach is unknown and treated as not allowed (so a
    truncated graph can hide a post of a far degree, never show a stranger).
    The degrees are persisted with the list in the same per-account JSON,
    and an older cache without them reads as degree one. A graph larger
    than the budget is a sample: each level's accounts are read in a random
    order (a `random.Random` per walk, injectable for tests), so successive
    walks reach different accounts instead of always the first ones in id
    order; the degrees each cook used are recorded per post in the audit, so
    replay is unaffected. The file also stores the `depth` the walk went
    (the depth actually walked: a walk with no way to fetch an account's
    following, over a viewer who follows someone, records 1). A first-degree
    walk keeps the deeper entries a deeper walk saved (`keep_deeper`), and
    then writes `truncated` as the new walk's flag **or** the old one's,
    and the larger `depth`, so a sampled graph does not look complete after
    a restart. A page that judges a graph that is `truncated`, or shallower
    than its recipe's depth (the deeper walk had not landed when the bounded
    wait ran out), records `follow.partial` in the audit (only when the
    recipe's depth is above one, and only when true); Why This Post? shows
    one "Network Only Partly Loaded" line for a post let in at degree two or
    more, and the Kitchen Report one line for the cook. Ranking is
    unchanged, so there is no engine revision. The walks are serialised on
    one worker, and each freezes its depth when it is submitted. A deeper
    request replaces a walk that has not started (it is cancelled, so one
    walk runs, at the deeper depth; a cook waiting on the cancelled one
    waits on the replacement) and queues behind one that runs. A walk
    queued behind a **first-degree** walk reuses the viewer's list that
    walk loaded instead of fetching it again (a deeper walk's `truncated`
    also carries its breadth-first cut, so its list is fetched afresh).
    After `shutdown()` the wait for a preload returns at once. While the
    list is not known the cook **waits** for the preload (`FeedEngine.reach_wait_timeout`,
    20 s, cancellable); if it cannot be loaded (a failed page, no way to
    load it, or the timeout) the cook fails with `FollowListError` and the
    page shows its error page, titled "Could Not Check Who You Follow", with
    Try Again (a retry restarts the load). A list that loaded and is empty
    is a valid answer: only the viewer's own posts show. The list is cached
    on disk per account: a cache read from disk is used at once and is
    **stale** until this session's preload replaces it (it may miss a follow
    made since it was written, or keep an unfollowed account, until then;
    the preload runs whenever a timeline opens, and the decision log records
    the `network_reach_stale_cache` fallback). A failed refresh keeps a
    stale list; only "no list at all" is an error. A failed page fails the
    whole load of the viewer's own list (a partial list would hide followed
    people and be saved as complete). That list's page cap is 250 x 80
    accounts, above Mastodon's default follow limit of 7,500; a hit is
    logged and flagged `truncated`.
    `include_unknown` is a recipe field and is **honoured as written** (true
    lets strangers in and needs no list), but the builder never sets it. An
    own post always passes, `include_self` or not (the viewer is degree
    zero, as in Java's `degree()`).
13. **Included hashtags bind every source** except a hashtag timeline, which
    carries the tag by construction (the final guard asserts it): the scope
    and the More Like This search results are restricted to posts with at
    least one included hashtag, so a focus narrows within the recipe and
    does not escape it. Excluded hashtags apply to every source. One limit
    remains: More Like This posts come from the server-wide search, so they
    obey every filter but are not bound to "Posts From".
14. **"Limit Posts per Person" is a cap on the cook session, applied after the
    order.** Java capped each batch in arrival order. Here the cap runs after
    the kitchen's ordering, so each person keeps their best-ranked posts, and
    the per-person counts travel with the session: `FeedChefSource` passes
    `author_counts` to every page and keeps `FeedResult.author_counts` only
    for a page it showed (a cancelled cook is not counted), and a refresh
    resets them. The person is the account that put the post in the feed
    (the booster for a boost, as in Java); the builder says so. A
    time-window emission is the one exception: it re-cooks the fast path's
    posts and starts its cap baselines empty because it replaces the list
    rather than appending to it. Its own page check holds the cap; the
    audit's cook-level rule counts appended pages only
    (`_cook_cap_counts`), so a post re-cooked by twenty emissions is not
    counted twenty times.
15. **Posts in other languages are not judged; a post with no declared
    language is judged on a confident guess** (maintainer's decision,
    2026-11-23). `sentiment.score_status` reads a post in English (VADER) or
    Portuguese (LeIA) by its declared language (the boosted post's, else the
    wrapper's); any other declared language is not judged, and a declared
    language is never second-guessed. For a post that declares **none**, a
    guess by py3langid (`src/feedchef/langguess.py`, through `feedchef.deps`,
    on the engine worker; restricted to `RUNTIME_LANGS`, the set
    `bench/feedchefaudit/langbench.py` measured, held equal by a test; text
    cleaned as langbench cleans it: links and handles removed) is acted on only
    when **all** hold: the cleaned visible text is at least 40 characters, the
    normalised probability is at least 0.63, and the guess is `en` (VADER) or
    `pt` (LeIA). Any other guess, a lower probability, or a short text is "not
    judged", as before: "Only Positive Posts" neither hides nor "Favor Positive
    Posts" boosts it. **Why these numbers** (`langbench`, 1,371 posts that
    declare a language, once per distinct text): the labels are the authors'
    declared languages, which are noisy (clients default the field), so the
    precisions are a lower-bound proxy; posts under 40 characters are excluded
    because the detector is unreliable on them; 0.63 gave the best worst-case
    Wilson 95% lower bound of precision over `en` and `pt` (0.929) with
    coverage 0.89; no threshold reached the 0.97 the plan hoped for, and the
    maintainer chose to enable guessing at that point rather than leave these
    posts unjudged. The guess is deterministic. **Recorded:**
    `facts.lang_guess {lang, p}` (p a float) for every post that declares no
    language and has 40 characters of text, whatever the answer, **when the
    recipe reads sentiment** (positive-only or favor-positive; a recipe that
    does not never imports py3langid, Principle 6), `sent.engine`
    for a judged one, and `env.lang_guess {status, reason, min_p, min_chars, version}`
    per page; without py3langid the status is `unavailable`, the Kitchen Report
    says so for a recipe that reads sentiment, and such posts stay unjudged.
    **Enforced:** the contract promise `language_guess` (a judged post with no
    declared language must have an acted-on guess: enough text, `en` or `pt`,
    at least 0.63) is checked by the guard, and `evaluate` has a `language`
    rule that holds each such post to p >= 0.63, a matching engine and 40
    characters. **Replay** feeds the recorded guess back and runs the guesser
    again to compare: a guesser that answers otherwise is a drift warning (as for
    sentiment); a selection that changes (the guard dropping a post whose guess
    is below the gate) is a mismatch. Why This Post? says "Guessed as English,
    78% sure" for such a post.
16. **Order is total and tied by id.** "Newest first" is non-increasing by the
    created_at of the post the reader sees, ties by id, newest id first;
    "Most engaging" is non-increasing by final score (after the freshness,
    trending and sentiment boosts), ties newest first, then by id. A focus of
    keywords replaces both: the page is non-increasing by relevance, with the
    same tie rule (deviation 6); a focus of hashtags only changes nothing.
17. **Blocked words and the minimum length read the visible text.** Java
    matched the HTML source (a blocked word such as `href` hit every link).
    The text is the post's HTML stripped, with the content warning; a word
    matches as a whole word ignoring case, where the boundary is "not next
    to a letter or digit" in Unicode (so `café` and `c++` match). The
    minimum length counts the characters of that text, with a link counted
    in full (the hidden parts of its markup included); the builder says
    "links counted in full". Block boundaries separate words: a `<br>` is a
    newline, a paragraph, `<div>`, list item or blockquote a blank line, and
    every run of whitespace (newlines and no-break spaces included) is read
    as one space before a word is matched or the length counted, so a blocked
    entry of several words matches across a line break and `<p>a</p><p>b</p>`
    is five characters, not four. The minimum length counts what the reader
    sees: the "RE: <link>" line of a quote post is left out exactly when the
    row hides it because it shows the quote as a card
    (`quoteline.hidden`, the one decision the row's `wants_inline_dropped`
    reads too, with the native Bluesky setting asked once per cook).
18. **A scope that fails is an error, a page is never cut, a refresh keeps
    the session.** A scope fetch that raises or misses its deadline fails the
    cook (`ScopeFetchError` for the deadline). On first load or an older-page
    request the page shows its error page with Try Again, because an empty
    page with `has_more` false would end paging while older posts existed.
    This holds on page one even when hashtag or More Like This posts arrived:
    without the scope there is no cursor to continue from, so returning only
    those would show a partial feed that looks complete. A refresh's newer
    scope delta is also a hard failure, but it is non-destructive: the posts,
    cursor, counts, candidates and focus already on screen stay unchanged and
    the reader gets a refresh error with Try Again. A hashtag or More Like This
    fetch that fails stays soft (logged). The
    engine never truncates a page to `count`: the scope's cursor has already
    moved past every post it returned, so a post cut after the merge (page one
    holds the scope's page plus hashtag and More Like This posts) would be
    skipped forever; `count` is only the size asked of the scope. `FeedChefSource`
    changes its cursor, `has_more` and person counts only when a page lands;
    a refresh that fails or is cancelled leaves the session as it was and the
    older pages go on from the old cursor. The viewer's own filters are
    applied before the kitchen (`feedchefsource.viewer_hides`, the HOME
    context `TimelinePage` gives a source without a path, action 'hide'
    only; 'warn' and 'blur' posts stay, shown collapsed or covered), so a
    hidden post uses no slot of "Limit Posts per Person" and no place in the
    heat percentile.
19. **The follow list on disk is used at once, and may be stale.** The first
    cook after the app starts reads the list written by the last session and
    does not wait for the preload that replaces it (waiting would make
    opening a recipe depend on a few hundred requests every time). Until the
    preload lands, "Only People I Follow" can still show an account
    unfollowed since the list was written, and miss one followed since. The
    reader's next refresh after the preload is exact; the decision log marks
    the first cook `network_reach_stale_cache`. Accepted: the list is as old
    as the last time a timeline was opened, and a fail-closed wait on every
    open would cost more than the briefly stale answer; a recipe that must
    be exact is refreshed once.

20. **Similarity grouping** (`src/feedchef/cluster.py`; the "Group Similar
    Posts" modifier `similarity_cluster`), Java's `applySimilarityClustering`
    with these pins and changes. *Similarity* of two posts is
    `0.1 * Jaccard(hashtags) + 0.7 * cosine(TF-IDF) + 0.2 * same person`:
    the weights of the current Java (`PostSimilarityCalculator` at bc0b874,
    rebalanced from 0.3 / 0.5 / 0.2 because hashtags are rare; the audit
    records the weights, so a change of them is a one-line edit and old
    records still replay). *k* is `min(5, max(1, (n + 5) // 10))`, and fewer
    than two posts are not grouped (recorded as `skipped`). The round-robin
    keeps at least four posts when the page has them, continuing past one
    share per group; `cluster_cap` allows that spill. `similarity_threshold` is
    stored by Java and read by nothing; it is not read here either. The posts
    are grouped by **k-medoids (FasterPAM, the `kmedoids` package) over
    `1 - similarity`**, from `init='build'` and `random_state=0` (both
    recorded), where Java runs a randomly started PAM-like loop: the same
    posts **in the same order** always give the same groups (the distances are
    built in page order and a tie between equally good medoids is settled by
    position, so another order may group differently), and a replay reproduces
    them (a record made with other settings replays with the ones it names).
    The record holds `max_iter` and the versions of `kmedoids` and numpy; a
    replay where a version differs and the page differs gives no verdict
    (`skipped`, the versions named), not a mismatch, and one made on a machine
    without `kmedoids` is "cannot be replayed here". The library's answer is
    checked (labels and medoids in range, one medoid per group, a finite
    loss); a malformed one is `unavailable`. Groups are
    numbered by the page position of their medoid. *Selection* is Java's
    round robin (`ClusterSelector`): each group keeps up to
    `max_per_cluster` posts (1 when missing; Java returned nothing for 0, here
    it is at least 1), `best_score` by engagement (Java's raw replies, boosts
    and favourites count, not the score after the modifiers), `most_recent` by
    date, `centroid` (Java's enum is `CENTROID_THEN_SCORE`; a recipe may spell it `centroid`, as Java's builder writes it, or `centroid_then_score`, and both are accepted) the medoid first and then by
    engagement; equal keys are broken newest first, then by id, where Java
    kept the order of arrival; the kept posts keep their order in the page.
    A post is read as the post it shows (hashtags, words), and "the same
    person" is the account that put it in the feed, as for the cap
    (deviation 14); Java reads the wrapper's own fields, which are empty for a
    boost. The stage
    sits where Java puts it: **grouping, then the heat cut, then the order,
    then the person cap**, so heat hides floor(P x n / 100) of what is left of
    the grouping. A removed post has the reason `cluster_cap`, and the record
    holds each post's group and medoid and, per page, the loss, k, start,
    seed, weights and strategy. **Without `numpy` and `kmedoids`, or when the
    call fails, the modifier is marked `unavailable` with the reason (the
    kitchen meta, the audit record, and the builder, which shows the row but
    not editable) and removes nothing: never a quiet no-op.** Only the first
    grouping modifier of a recipe applies; another is listed as inert. K-means
    and e-means were considered (the plan, "Dependencies"): the dissimilarity
    mixes sets and a same-person term that are not vectors, and a real post is
    needed as the centre of a group, which a medoid is; at 40 to 120 posts
    FasterPAM takes under a millisecond. The loss is recorded so that another
    algorithm can be compared with it later. Measured on 2026-11-28 (`emeans`
    0.2.3, the fuzz World's posts, k by `group_count`, scored on the true
    distances): e-means over an MDS embedding of the same distances had a
    higher loss in 100 of 100 pages (median +2 % at 20 posts, +7 % at 40 to
    160) and, with the embedding, was slower at every size. Over raw TF-IDF,
    tag and author vectors (no distance matrix) it was faster end to end
    (3.4 ms against 12.2 ms at 160 posts, 20 ms against 409 ms at 1,000),
    but it then groups by another similarity than Java's and its loss was
    5 to 9 % higher. FasterPAM stays.
21. **Freshness has no floor (revision 14).** The live fade is hyperbolic,
    `F = (1 + age/τ)^(−γ)`, with no floor: an old post keeps a small
    positive weight, and a post with no reactions still scores `0.5 * F`.
    Revision 19 is the plain hyperbola, γ = 1, with `τ = h`: the stored
    fade-out is the half-life. Revision 18 re-reads with γ = 1 and
    `τ = h / 2`; revisions 14 through 17 with γ = 1.5 and
    `τ = (h / 2) / (2^(2/3) − 1)`. Revisions 12 and 13 re-read with
    the linear fade raised to 0.2; older records raise it only when the cook
    recorded the lift (`score.fresh_floor`), the page-wide fallback, or a
    trending modifier. Java's blend (`0.6 + 0.4 * factor`) stays out.
22. **The server dimension of the person cap.** `diversity_dimensions` may hold
    `'author'` (the default), `'instance'` or both; the cap (`max_per_cluster`)
    applies to each. The server is the host of the account that put the post
    in the feed; a post whose account has no host is never capped by it (Java).
    Only a kept post is counted for either dimension (Java counted the person
    of a post the server cap then refused). The counts of both travel with the
    session: `FeedResult.instance_counts` and the engine's `instance_counts`
    parameter sit beside `author_counts` (which is unchanged, so old callers
    and records read as before; `params.instance_counts_in` and
    `outputs.instance_counts_out` are new and optional in the record). The
    removal reason is `instance_cap`.
22b. **A cap is read tolerantly and imported strictly.** `max_per_cluster` of a
    `similarity_cluster` or `diversity` modifier is read by `recipe.max_per`: a
    whole number of 1 or more, and 1 for anything else (missing, 0, negative,
    text, infinite), never an exception, the same for both modifiers (Java
    returned no post at all for a grouping cap of 0). `validate_for_import`
    rejects a value that is not a whole number of 1 or more, with a message
    that says so.
23. **`focus_decay` is Babble's definition.** Java keeps the field in the recipe
    and nothing applies it. Here (`src/feedchef/focus.py`): on each refresh
    the reader asks for while a focus is active, every focus weight is
    multiplied by `focus_decay` (a keyword with no weight counts as 1.0); a
    keyword whose weight is then below 0.1 is dropped; when none is left the
    focus clears (hashtags too). The faded copy is what the refresh worker
    ranks; only the four focus fields are applied to the recipe as it is
    stored at commit time, under the storage lock, and the banner follows
    only after an accepted recomposition. A concurrent rename or blocklist
    edit survives; a recipe deleted meanwhile stays deleted. A failed,
    cancelled or superseded refresh leaves the committed focus unchanged. A
    value of 1.0 or more never decays. Every weight is multiplied by the same
    number, so the order does not change while keywords remain: the decay is the
    focus's lifetime (22 refreshes at 0.9 from equal weights), and a keyword
    imported with a smaller weight goes first. A hashtag has no weight: it
    stays until the keywords are gone. It runs in `FeedChefTimelinePage.pull_refresh`
    (the reader's refresh), never in the engine, so a page always cooks with
    the weights its record shows.
    **Revision (review):** the focus has a **strength**
    (`kitchen.active_focus_strength`, 1.0 when it is set, serialised; a recipe
    without it reads 1.0) that is multiplied by `focus_decay` on each refresh,
    so a focus of hashtags only, which has no weights, fades too: the whole
    focus (hashtags and keywords) clears when the strength is under 0.1, or when
    it had keywords and none is left. Setting a focus or clearing it resets the
    strength. A weight is read as the relevance sort reads it (0, negative or
    not a number is 0.1), so the two never disagree. The order does not change
    while keywords remain: the relevance reference vector is scaled by its
    largest weight and relevances are rounded to 12 significant digits
    (deviation 6), so a uniform fade cannot reorder a page (400 random pages, 0
    reordered). The engine cooks a **copy** of the recipe taken when the cook
    starts, and a refresh cancels the cook in flight before it prepares the
    faded copy, so a record always shows the weights the page was cooked with.
    Known and left as it is: a wheel pull at the top of the page is a refresh,
    and fades the focus too.
24. **The 450 ms stagger is Java's, for the searches of More Like This.** Java
    pauses 450 ms between the *searches* of its More Like This (the hashtag
    searches, then the keyword one); the hashtag *timelines* of the pantry are
    fetched in parallel with no pause. Babble does the same:
    `FeedEngine.search_stagger_ms = 450` is the pause between two searches of
    `pantry.fetch_more_like_this` (none before the first, none on a cache hit),
    and it is a wait on the cook's cancel event, so a cancelled cook ends at
    once with `pantry.Cancelled` (not a failed search; nothing is cached; any
    other `InterruptedError`, a search's own, is a soft failure). Java searches
    by keyword only when there are no hashtags, so its pause before the keyword
    search never fires; here too a focus searches hashtags or the top keyword,
    never both. Java runs these searches before it waits for the pantry; here the
    scope and hashtag fetches are **started first** and the searches run while
    they are under way, so page one is not delayed by up to 0.9 s, and the
    pantry's deadline (30 s plus 10 s per hashtag timeline) starts when the
    searches end. A replay sets the pause to 0.
25. **A focus that matches nothing keeps the recipe's order** (Babble, not Java:
    Java sorts by relevance whatever the scores, which makes every score 0 and
    the page "newest first" with the recipe's order lost). When no post of the
    page has any relevance, the kitchen orders it as the recipe says, records
    `focus_unmatched` (kitchen meta and the record), the focus banner says none
    of the posts here match it, and Why This Post? says the page is in the
    recipe's order. The relevance promise is then not made for that page.
26. **The first-load time window (v1.1, PRD §5.4.1).** Off by default. When
    `pantry.time_window_hours` is set (a whole number of 1 to 12; the builder
    reads it as a spin row where 0 means off, and `validate_for_import`
    rejects anything else), the recipe timeline opens on the fast path — a
    normal first page — and then reaches further back in the background
    (`src/feedchef/window.py`, started by the source after the session's
    first page, including after a refresh): pages of the scope timeline of
    `COOK_COUNT` (40), each followed by an **emission** that cooks everything
    fetched so far — the PRD's DIET+KITCHEN over the accumulated set, the
    fast path's hashtag and More Like This posts included — through the
    whole pipeline, and the list is replaced by it (the PRD's
    `onTimelineCacheUpdated` flow). This matches Moshidon `FeedEngineImpl`:
    `scheduleBackgroundFullWindowFetch` runs only for `INITIAL_FAST` when
    `timeWindowHours != null` (and there for federated/local; Babble also
    paginates home/list — see below). Without a window, older posts come
    from scroll pagination alone. The Babble choices:
    - **Stop conditions, in the PRD's order:** empty page (`empty_page`), the
      cutoff (`hit_cutoff`, which alone sets `completed_by_cutoff`), the page
      cap `max(5, min(100, hours × 10))` (`max_pages`), a page over its 30 s
      budget (`timeout`), a failed page (`error`). The last two keep the posts
      collected so far. The stop is decided **before** the emission is cooked,
      so the emission that lands carries the final facts; an empty page stops
      without an emission, and its facts go out with the window's end.
    - **No synthetic `since_id`** in the page requests (the PRD's snowflake
      is best-effort there too): the cutoff is client-side, and a wrong
      snowflake epoch could end the window early with empty pages.
    - **The cutoff reads the wrapper's `created_at`**: a boost is the new
      event of the reader's timeline whatever the age of the post it shows,
      and the window pages by the wrapper ids (the PRD's parenthetical).
    - **No client-side filter on the window's items**: the boundary posts of
      the last page (older than the cutoff) stay in the feed. The window
      decides how far the first load reaches, not what the feed may show; the
      reader pages on below the window from the scope cursor.
    - **Every timeline scope backfills** — home, local, federated and list —
      by paginating the live timeline. The PRD's home path reads the app's
      persisted home cache (`LocalPostRepository`), which Babble does not
      have; paginating the API is the honest substitute, and no reader-facing
      promise changes. `expected_outcome` stays out (it was never in v1).
    - **The window runs on its own executor** (`feedchef-window`), not the
      trends worker: a 30 s-per-page fetch of up to 100 pages would starve
      the trends fetch behind it (the same reasoning as deviation 2).
    - **A peek never cancels the window.** PRD step 1 has every
      `processFeed` cancel the background fetch; here `process_feed` only
      supersedes when it is not a peek (a peek supersedes nothing, and the
      source refuses one while a cook or the window runs — `FeedChefSource.busy`),
      so the auto-refresh poll cannot cut an hour-long backfill short. A
      refresh also keeps the filling fetcher alive: its emissions are
       transactional and are reconciled if they land during recomposition. A
       new cook, an older page or page close cancels it as the PRD says.
    - **An experiment's arm does not backfill:** the arms are compared page
      for page; the reader's recipe cooks alone when it is shown.
    - **One sentiment judge for the whole fetch**, so the emissions do not
      re-judge the accumulated posts on every page.
    - **Empty cap baselines on every emission.** An emission re-cooks the
      fast path's posts plus everything the window fetched; carrying the
      fast path's author/server counts would double-count those posts and
      the diversity / server caps would drop already-visible ones. The
      emission's own tallies become the session baseline for the next
      older page. The recipe is deep-copied when the window starts, as
      every other cook does, so a focus that fades on refresh cannot
      mutate an emission mid-pipeline.
    - **No display truncation:** the emission shows everything the kitchen
      kept (the heat cut, the grouping and the caps bound it); cutting a
      page's tail would skip those posts for good, against the never-truncate
      rule (deviation 18).
    - **The reader keeps their place:** at the top of the list (scroll ≤ 24
      px) the emission replaces it at once; further down it is held behind
      the new-posts pill (`%d New Post(s)`), and the pill applies it — the
      reader asks for the cooked feed instead of being moved under.
    - **The window facts** (`time_window_hours`, `cache_window_complete`,
      `cache_window_stopped_reason`, `cache_window_pages_fetched`,
      `cache_window_oldest_post_timestamp`) go to the decision log's pantry
      stage and the audit record's `window` of every emission, and the final
      facts of the session's fetch are kept by the source (`window_facts`).
      `has_more` after a time or page-cap stop is **True** (those stops are
      not the end of the timeline); after an empty page it is False. The
      final cursor and has_more are published on the window's end as well
      as on every emission, so a dropped emission cannot leave the reader
      unable to page on. The post-kitchen content of an emission updates
      the cursor, the person counts and the audit pages like any shown page.
    - **One second between pages** (`FeedEngine.page_pause`, Catch Up's
      `FETCH_PAUSE_SECONDS`): a window of up to 100 pages must not hammer
      the server. The pause is an `Event.wait` on the fetch's cancel event,
      so a refresh, an older page or `engine.cancel()` ends it at once
      (`stopped_reason` `cancelled`). Tests set it to 0.

27. **The six-hour post cache (Babble).** A cook is billed per request, so
    leaving a recipe for Home and coming back must not cook it again.
    `src/postcache.py` keeps the shown posts in kitchen order and the
    source's paging, counts, audit and score state in a private,
    account-scoped file under the user cache directory; a fresh page
    (pushed from the list or a pinned place rebuilt) starts from it with no
    API request: a hit loads neither posts nor the follow list (the most
    expensive part of a cook) until the reader asks for more, since the
    follow-list preload starts with the first cook, older page or peek
    (`FeedChefSource.ensure_preload`, once per engine), not with the page.
    A held peek or window pill is not restored: those are
    transient, and the next poll or refresh brings them back. The rules:
    - **Written like Catch Up's snapshots.** The directories are 0700 and
      the files 0600, written through a unique temporary name and renamed
      into place (`src/privatefiles.py`, shared with `catchup/store.py`,
      whose format is unchanged). A Feed Chef module may not import Catch
      Up's `store`, `fetch` or `pipeline`, so what both need lives in
      neutral modules: `privatefiles.py` and `backgroundwork.py`
      (`run_in_thread`).
    - **Off the main thread.** `src/feedchefcache.py` (`CacheController`,
      owned by the page like the peek) reads the snapshot on a worker while
      the page shows its loading page, and a cook that starts meanwhile
      wins. A save gathers references to the posts and the source's state
      on the main thread; the worker encodes, writes and prunes. One write
      is in flight at a time, a request that arrives meanwhile runs when it
      ends, and a dict changed during encoding is tried once more.
    - **Never a snapshot of nothing, or of too much.** An empty list, an
      error page and an A/B arm's page forget the snapshot instead of
      saving it, and so does a list of more than 1,000 posts (cutting it
      would break the cursor that pages on from its end). A snapshot that
      is valid JSON but not a snapshot of this source (a bad score row,
      a page index that is not a number) is a miss: the file is forgotten
      and the page cooks.
    - **Kept in step with the list.** The list is saved a second after any
      change (a page, a window emission, a stream delete, a merged peek) and
      at once when the page leaves the screen, which also catches what is
      not a change of the list (a favourite, a boost, an edit). The age of
      a restored list is kept by every save, so reopening never makes it
      look fresher; a list older than the peek interval peeks right away.
    - **Nothing outlives its reason.** A snapshot expires after six hours
      and every write prunes the account's older files. A rename keeps it
      (the fingerprint leaves out the recipe's metadata) and any other
      edit does not. Deleting a recipe, Clear Audit Logs (the cached lists
      carry audit records), removing the account and turning Feed Chef off
      delete it. A closed page cancels its timer and starts no write; a
      write already in flight is discarded if the cache was cleared
      meanwhile (a forget moves the generation of what it forgets: all,
      one account or one recipe. The write checks its own tuple before it
      makes the folder and after it renames the file, and removes what it
      wrote when it moved, so another recipe's forget never discards it).
    - **Current filters, stale blocks.** A restored list drops the posts
      the reader's filters hide now (`viewer_hides`), but a block or mute
      made on another client is not known to the cache: it can be up to
      the six-hour TTL stale on a restored list, until the next cook.
    - **Leaving a page does not forget a good snapshot.** Nothing is saved
      or forgotten while a cook or an older page is out, and a page whose
      posts, counts and flags are as they were at the last write is not
      written again.

## Promises and enforcement

Each promise the builder makes is a predicate in `src/feedchef/contract.py`
(one id each, the name of the recipe field). The stage listed decides; the
guard runs every predicate again on every returned post
(`FeedEngine._guard`), drops a violator, logs `contract:<id>:<post id>` in
the logger's errors (which a failed page's audit record carries) and at
warning level, and reports
`FeedResult.guard = {'checked', 'dropped'}`. The oracles in
`src/test-feedchef-contract.py` are written without the contract module; the
fuzz runs 240 seeded cases over three pages.

| UI wording | Stage | Guard predicate | Test (`feedchef contract`) |
|---|---|---|---|
| Blocked Words: whole words, in the post and its content warning, ignoring case | diet | `keyword_blocklist` | fuzz: blocked words |
| Only Posts With Media | diet | `must_have_media` | fuzz: only with media |
| Require Alt Text on Media: posts without media still show | diet | `must_have_alt_text` (every attachment described; no media passes) | fuzz: alt text |
| Hide Posts Marked Sensitive: posts flagged as sensitive, often those with a content warning | diet | `no_sensitive_media` (the `sensitive` flag) | fuzz: sensitive |
| Minimum Length: characters of text, links counted in full | diet | `min_content_length` (the hidden "RE:" line is not counted) | fuzz: minimum length; link, padding, boost and quote-line cases |
| Only Positive Posts: hides English and Portuguese posts that read as negative | diet | `positive_only` (None = not judged passes) | fuzz: only positive; per-language cases |
| Include Hashtags: at least one of them | pantry merge (scope, More Like This); hashtag timelines by construction | `hashtags_include` | fuzz: include hashtags (focus cases included); a lying hashtag timeline; More Like This case |
| Exclude Hashtags: never | pantry merge (every source) | `hashtags_exclude` | fuzz: exclude hashtags |
| Only People I Follow: plus your own posts, boosts judged by the original author | reach (after the wait for the follow list) | `network_reach` (unknown list fails closed) | loading, error, timeout, retry, empty, no-source, stale-disk and include_unknown cases; fuzz: only people I follow |
| Order: Newest first | kitchen order | (list level) | fuzz: order newest first; tie-by-id case |
| Order: Most engaging | kitchen order | (list level) | fuzz: order most engaging; order with focus |
| Hide the Least Engaging: Warm, Hot or Fire (50, 75, 90 percent of each batch; off is the switch; an imported percent is kept and said); engagement is replies, boosts and favorites, weighted, after freshness and trending. A page never keeps fewer than 4 posts: revision 15 hides a clamped exact count and says when the floor trimmed it. Records through revision 14 still verify with the old step-down | kitchen heat | `heat_count` and `heat_fallback` (page level, guard: recorded, no post to drop) | fuzz: heat (exact count at the level used, fallback, imported percents); `feedchef contract`: a stage that skips or overdoes the fallback, a wrong count; `feedchef steps`; the audit's `heat` rule; `feedchef regressions` |
| Popular badge: a post whose score is above the 90th percentile of the page's scores (none when every score is equal) | kitchen (after the cap) | `fire_badge` (list level, guard, both directions, against the kitchen's own threshold) | fuzz: hot badge; `feedchef contract`: a badge on a post that is not above, none on one that is, a threshold that is not the percentile; the audit's `fire` rule; `feedchef experience` |
| Revisions before 12: when freshness gives every post a score of zero (and the recipe has no "Boost Trending Topics", which already had the floor), the page raises its freshness factors to the 0.2 floor, for that page only, and says so. Revision 14 and later have no floor (the plain hyperbola from 18) | kitchen (scoring) | `fresh_fallback` (page level, guard: recorded, no post to drop; `fresh_floor` on a live cook checks the hyperbolic factor, and on an older record the floor of that revision) | fuzz: freshness fallback (used exactly when the scores say it is due); `feedchef fallback`; the audit's `floor` rule (works out from the record's base scores and dates whether it was due) |
| Favor Fresh Posts: newer posts rank higher; the fade is a hyperbolic half-life with no floor, so an old post keeps a small positive weight. From revision 19 the fade-out is the half-life | kitchen score | (list level) | 300 equal pairs |
| Boost Trending Topics: hashtags many people use now, and posts trending on the server | kitchen score | (list level) | 300 equal pairs; a server-trending post |
| Favor Positive Posts: English and Portuguese posts that read as positive rank higher | kitchen score | (list level) | per-language cases |
| Limit Posts per Person: until you refresh; a boost counts for the person who boosted | kitchen cap, after the order, session counts | (list level) | fuzz: per person; 3-page best-ranked case |
| Count Servers Too: at most N posts per server, over the session | kitchen cap, after the order, session counts | `instance_cap` (list level, guard) | fuzz: per server; `feedchef cluster`: honest and broken stage |
| Group Similar Posts: at most N posts of each group of similar posts | kitchen grouping, before heat | `cluster_cap` (list level, guard) | fuzz: per group; `feedchef cluster`: honest and broken stage; the audit's `cluster` rule |
| More Like This focus: the page is non-increasing by relevance to the focus | kitchen order | `relevance_order` (list level, guard) | fuzz: order by relevance and an oracle that writes Java's formulas again; `feedchef relevance`; the audit's `relevance` rule |
| Favor Fresh Posts, revision 14 and later: no floor. Through revision 13 a factor under 0.2 was raised to 0.2 (unconditionally at 12 and 13; before that, only with trending, the page-wide fallback, or a recorded lift). `fresh_floor` checks that a record's factor matches the formula of its revision | kitchen score | `fresh_floor` (list level, guard) | fuzz: freshness floor, both directions; `feedchef relevance`; the audit's `floor` rule |
| New posts worth seeing, merged into the top of the list: no post twice, every inserted post from a recorded peek page, only the first 50 posts ordered again and by the recipe's order rule, the rest of the list untouched | page (`smartmerge.merge_violations`, before the model is touched) | `merge_duplicate`, `merge_foreign`, `merge_members`, `merge_window`, `merge_tail`, `merge_order` (merge level: a merge that breaks one is refused, nothing is inserted; the audit's `merge` rule judges the record of a shown peek) | `feedchef peek`; the audit self-test |

2026-12 (PR #193): the heat floor moved from 5 to 4 posts, so Fire (90%) runs
on a 40-post page and leaves 4; on a recomposition the cut judges only the
unprotected posts (the row records `judged`) and never hides or counts a
protected one. Audit rows written before that (heat-level `protected_kept`,
no `judged`) keep the floor-5/whole-page rule, and the audit's engine
revision is 11.

The two promises about the heat cut name no post (a cut that hid the wrong
number of posts cannot be undone): `contract.PAGE_IDS`
(`heat_count`, `heat_fallback`, `contract.heat_violations`) are recorded by
the guard in `guard.dropped`, with a `contract:<id>` error in the log, and
nothing is dropped for them. `heat_fallback` is "the step asked for is the
recipe's, and the step used is the first, from it down, that leaves at least
`heat.MIN_LEFT` (4) posts, or Cool"; `heat_count` is "the cut hid exactly
floor(P_used x n / 100) of the n posts, never all of them". The audit records
one row per heat modifier (`heat`: requested, used, before, after).
`fresh_fallback` (`contract.fresh_fallback_violations`) is also a page promise:
the page says it used the freshness fallback only for a recipe that has "Favor
Fresh Posts" and not "Boost Trending Topics".

The promises about the page as a whole (`relevance_order`, `cluster_cap`,
`fresh_floor`, `instance_cap`, `fire_badge`; `contract.LIST_IDS`, `contract.list_violations`) are
checked by the guard after the per-post ones, against what the stages decided
(`kitchen_meta['relevance_scores']`, `['groups']`, `['fresh']`, the session's
server counts), and a post that breaks one is dropped and logged as
`guard:<id>`, like any other. `evaluate` recomputes them from the record
(see Audit).

"Hide the Least Engaging" (revision 15) hides a clamped exact count of the
lowest scores of a batch (what is left of it after "Group Similar Posts"
took its share): `min(floor(P × n / 100), n − 1, max(0, n + kept − 4))`,
the older first among equal scores, so at least 4 posts remain when the
page has them. A page the floor trims says so. Records through revision 14
still verify with the step-down. The rest keep their order.
This replaces Java's percentile cut with a relax rule: it hid a count that
depended on ties, and nothing at all when every score was equal.

## Builder (= Java form + HIG)

The builder is an `Adw.Dialog` (`feedchefbuilder.py`) that edits a copy of
the recipe: Cancel discards it, Save stores it, and a new recipe is not
stored before Save. It edits: name and icon; pantry source (Home, Local,
Federated or one of the account's lists, loaded through the lists API),
include and exclude hashtags, and "Only People I Follow" (network reach on,
one degree, or off; an imported recipe's other degree count is kept until
the switch is changed); diet blocklist, media, alt text and sensitive-media
filters, "Only Positive Posts" (`positive_only`) and the minimum length;
the kitchen order (most engaging or newest first) and the seven modifiers
that run today (freshness in hours, heat percent, posts per person with a
"Count Servers Too" switch for the server dimension, trending growth in
percent, "Favor Positive Posts" as a strength of 10 to 100 percent, written as
`sentiment_boost` 0.1 to 1.0, "Boost People You Follow" as a flat bonus of 0
to 100 points (50 when first switched on), and "Group Similar Posts" with
posts per group and which post stays: most engaging, newest, or most
typical), each an expander with an enable switch. The grouping row needs numpy and kmedoids:
asked without importing them (`deps.unavailable_reason`), it is shown but not
editable, with the reason, when they are missing. Writing back keeps the modifier order, adds a newly
enabled one at the end, removes a switched-off one, and leaves unsupported
modifiers and values the reader did not touch as they were. No ingredient is
unsupported any more, so the plain "not supported" row is not shown;
sentiment, connections, the similarity grouping and the focus sort all have
their own controls.

**Sentiment is active.** `positive_only` hides posts whose score is
negative, and `sentiment_boost` lifts positive ones, scored by the vendored
VADER (English) and LeIA (Portuguese). Only those two languages are judged
(deviation 15); the dialog says "English and Portuguese" and names no engine.

**The icon** is `recipe.meta.icon`, which keeps a mashdon icon enum name
(default `PIZZA`) so a shared recipe round-trips. `src/feedchef/icons.py`
holds the table (23 entries, one icon each, every one present in the
Adwaita icon theme or Babble's own icons); the builder gives each a
translated label and shows them in a popover of flat buttons. A name not in
the table shows the chef hat (`babble-feed-chef-symbolic`). The icon is the
prefix of the recipe's row and of its pinned sidebar entry; the Feed Chef
place itself keeps the chef hat.

**The preview** ("Preview Recipe", beside "Copy Share Link") opens
`FeedChefPreviewDialog` (`feedchefpreview.py`): a `ToastDialog` holding a
`TimelinePage` over a `FeedChefSource` of a copy of the unsaved recipe,
with an engine of its own that is shut down when the dialog closes. It has
no focus banner, no edit button and no More Like This entry.

## Audit: a replayable record of every page

The decision log (v1 `stages`) could not answer "why is this post here, or
not": no recipe snapshot, no origin, no reason for a removal after the diet,
no score breakdown, a clock read inside the stages. Every engine page now
also writes a schema-2 record under the `audit` key of its log
(`src/feedchef/audit.py`, GTK-free). `bench/feedchef_audit.py` reads it.

**The audit only observes.** The engine hooks take a recorder; the default
`NullAudit` does nothing and no selection code reads from it. Neutrality is a
test (`feedchef audit record`): the same world with the audit on and off
gives the same items, order, scores, counts and kitchen meta over the fuzz
seeds. Capture adds under 5 ms (p95) per 40-post page, measured by that test
and run on the engine worker, never the UI thread. `FeedEngine.audit = False`
turns it off; `FeedEngine.clock` is the one reading of the time per page (the
kitchen and the viewer filter take it as `now`).

**What a record holds** (one entry per unique post):

- identity: `session_id`, `cook_id` (one per refresh session), `page_index`,
  `hop` (an empty page followed by the next older one), cursors;
- `app.version` (`babble.VERSION`, "dev" when unset), the recipe id, its
  sha256 (`recipe_hash`, canonical JSON) and the full snapshot, the account;
- the environment a replay needs: the clock, `self_id`, the Bluesky setting,
  the follow state (fresh, stale, none or error, the count and a 16-hex
  fingerprint: the list itself is never stored), the server trends of the page,
  the local tag heat, the author counts the page started from;
- per post: `origin` (`scope`, `hashtag:<tag>`, `focus:<term>`) and
  `also_in`, `facts` (dates, counts, tags, language, media and alt, sensitive,
  text length and a reference into the sidecar, author and booster ids), the
  follow verdict, a pass/fail/n-a result for each promise in the order the
  stages ask them, the sentiment (engine and score), the score breakdown
  (`base`, `fresh`, `sent`, `trend` factors, `final`), the removal and the
  rank.

**Each removed post has exactly one reason, from a closed set** (`is_reason`):
`pantry_excluded_tag`, `pantry_missing_included_tag`, `diet:<promise>`,
`reach_not_followed`, `viewer_hide`, `cluster_cap`, `heat_cut`, `author_cap`,
`instance_cap`, `guard:<promise>` (a promise of a post, or one about the page). The guard is the only stage that lists every promise a post
breaks (`removal.also`). Two deviations from the first plan: a post fetched
twice is one entry (the duplicate is an `also_in` and a count in
`summary.duplicates`, not a removal), and a post with no id is only counted
(`summary.no_id`). `summary.pantry_in == selected + sum(by_reason)` holds.

**Engine revision 3** (`audit.ENGINE_REV`) added, all optional in the schema so
records of revision 2 still load (they replay only with `--force`, as ever,
and evaluate refuses them for the same reason): `score.relevance` and
`score.fresh_floor`; per post `cluster: {id, medoid}` and
`facts.host` (the server the cap counts) and, for a recipe that reads words,
`facts.focus_sha256`; per page `cluster: {status, n, k, strategy, max_per, init,
seed, weights, loss}` (`status` is `ok`, `skipped` for fewer than ten posts, or
`unavailable` with a `reason`); `params.instance_counts_in`,
`outputs.instance_counts_out`; the reasons `cluster_cap` and `instance_cap`.
The sidecar gains `focus` (the words the relevance sort and the grouping read:
the body, the content warning and every alt text, 2,000 characters) for a
recipe with a focus or a grouping, because the visible text the contract
reads is not the text the TF-IDF reads; it is private like the rest. A
replay patches `textutil.focus_text` with it, sets the grouping's start, seed
and weights to the recorded ones, and turns the stagger off; a record whose
sidecar cannot give the whole focus text of every post is `skipped`, never a
false mismatch. Writing the log uses the one-shot C JSON encoder (the bytes
are the same, several times faster), which pays for the larger record: capture
costs a median of 1.3 ms and 2.3 to 2.7 ms at p95 per 40-post page (three runs
of the test's own harness over the fuzz, which has grouping and focus recipes;
the same harness on the code before the change measured 2.6 to 2.7 and 4.3 to
4.6 under the same load, so it was close to the 5 ms budget). The saving is
three things asked once: the installed version of the language detector
(`functools.cache`), the stripped text of a post (an `lru_cache` of 512 on the
pure body of `strip_html`, which the diet, the contract, the guard and the
audit all read) and which promises a recipe makes (once per record, not per
post). The records are byte for byte the same: the fuzz records (posts, outputs
and summary of 80 pages) compare equal before and after, and the neutrality
and replay tests pass.

**Replay is the proof.** `replay` rebuilds each post from its facts and the
sidecar, runs the real engine over fake fetches that hand them back in the
sources the record names, at the recorded clock, and compares the record it
writes with the one it replays: posts, reasons, rules, scores, order, bit for
bit (floats go out as `repr`, which round-trips). What is not replayable is
recorded and fed back: the viewer's own filter verdicts, the sentiment score of
each post (the analyser is re-run on the rebuilt text only to warn about
drift). A record made by another `ENGINE_REV` (bumped by hand when a stage
changes meaning) is refused unless `--force`. When the text is not whole (a
post over 2,000 characters, or the sidecar deleted) the two rules that read it
(blocked words, minimum length) use their recorded verdicts and the replay says
how many posts it did so for ("partial"). Known limits: the follow list is
snapshotted once, after the wait, so a preload that lands mid-cook can make
the reach stage and the record disagree; a post cannot be proven
when its text cannot be checked.

**The record vouches for itself.** Each source's list of posts is recorded
(`sources`: the scope, each hashtag and each More Like This term, in order, a
post twice or with no id included), so a replay rebuilds the exact order and
counts, ids that are not digits included. Each post carries the sha256 of its
sidecar text; `evaluate` and `replay` report a text that is missing or does
not match as unverified (`PASS (text unverified: N)`, and `replay` exits 3
unless `--allow-partial`). The viewer filter's verdict is recorded per post,
and `evaluate` first checks the record's own consistency (every post selected
or removed once, the summary adding up, a failed cook with no output) and its
shape, so a malformed or contradictory log is a FAIL with a reason, never a
traceback. A page cooked twice counts once; a cook cancelled after its record
was written is rewritten as `cancelled`. A preview leaves no audit record.

**`evaluate`** checks the output against the recipe snapshot with no
tolerance: every kept post keeps every promise, the order is the recipe's (by
relevance when there is a focus, recomputed from the recorded keywords,
weights and words, and `score.relevance` must be the cosine), the grouping
kept what its strategy says from the recorded groups (`cluster`: the selection is checked against the groups the record
names; it is the replay that runs the clustering again and compares it), the
freshness factor and its floor are what the recipe says (`floor`, in both directions: raised with trending and only then), heat
removed exactly floor(P_used x n / 100) of what the grouping left, with P_used the first step from the requested one down that leaves 4 posts (or Cool), the Popular badge is on exactly the posts above the 90th percentile of the page's scores (`fire`, both directions; none when all scores are equal), the cap per
person and per server holds across the pages of a cook, the hashtags and the follow setting are respected, no post
was dropped by the guard (a stage let a violator through), and each removal is
justified by the recipe. `viewer_hide` is the one reason it cannot judge.

**Privacy.** The visible text (the stripped text the contract reads, 2,000
characters at most, and the content warning) goes to `<log>.text.json` beside
the log, mode 0600 in the 0700 log folder; it is deleted with its log and never
exported. `collect --json` and Copy Report carry counts, verdicts, the recipe
hash and dates: no post id, handle, text, account or recipe name (the test
greps the export for every id, handle and text it recorded).

**Retention.** The last 20 cooks of each recipe (grouped by `cook_id`, so every
page and hop of a cook stays together), then a 50 MB cap on the folder, oldest
cook first and the newest always kept; one busy recipe never evicts another's
history. `decisionlog.clear()` (all recipes, or one by id) backs Clear Audit
Logs.

**In the app.** The record is read in two places, both worded by
`src/feedchef/auditreport.py` (GTK-free: it takes the app's gettext and
ngettext as a `Words`, English by default), with `auditlayout.py` owning the
`Row`/`Section` shape and the renderer; `bench/feedchefaudit/show.py` uses
the same pair, so the command line and the dialogs say the same thing.
`src/feedchefexplain.py` lays the rows out and holds no page, client or source.

- **Why This Post?** is an entry of the post menu of a recipe's timeline
  (`FeedChefTimelinePage.post_menu_entries`, access key W). It opens a dialog
  with "Where It Came From", "Checks It Passed" (each rule that applied and
  held, the follow verdict, the language and tone when they were judged) and
  "How It Was Ranked" (reactions, then freshness, positive tone and trending
  as multipliers when the recipe uses them, the score, and the position among
  the posts of its page). A post with no record (not in the pages kept by
  `FeedChefSource.audit_for`) shows "No Record for This Post". A removed
  post, which the dialog can only reach through a record, gets "Why It Was
  Removed" in place of the ranking; a guard drop is called "removed by a
  safety check".
- **Kitchen Report** is a button in the recipe page's header. It sums the
  pages of the last cook (`FeedChefSource.cook_audits`, which a refresh
  starts again): posts gathered, posts shown, each reason posts were left out
  for in plain words, and the recipe's settings as one line of counts and kinds
  (no names). Copy Report puts counts, verdicts, the recipe hash and dates on
  the clipboard, in English, and no post id, handle, name or text. Open Logs
  Folder opens the log folder with `Gtk.FileLauncher` (a portal when
  sandboxed). Clear Audit Logs asks first ("Clear Audit Logs?", Cancel by
  default) and then calls `decisionlog.clear()`, which deletes the
  history of every recipe on this machine. With no cook yet the dialog is a
  status page, "No Report Yet".

Test: `feedchef audit ui` (the real Recorder's record behind a fake engine).

**Where the audit code lives.** The record is observed where each fact is
known and built elsewhere, so no file has to hold both:

- `src/feedchef/stages.py`: one function per stage of a cook (`gather`,
  `diet`, `reach`, `viewer_hide`, `kitchen`, `guard`, `caps`, `finish`, with
  the reports between them) over a read-only `CookContext`: what one stage
  hands to the next (the trends, the judge, the stage clocks) is its return
  value, and the engine members the stages use are public
  (`trends_executor`, `server_trends`, `stagger`, `await_follow_list`).
  `gather` is a sequence of `_start_fetches`, `_more_like_this`,
  `_wait_fetches` and `_fetched_posts`. `FeedEngine._process_sync` is the
  sequence of them. The final guard (`check_promises` and its page-level
  list) is `stagesguard.py`; `guard` calls it. The audit calls stay in the
  stage that owns the fact.
- `src/feedchef/audit.py`: the event sinks (`Recorder`, filling a trace),
  `NullAudit`, `recipe_hash` and `write_private`. No caller changed.
- `src/feedchef/auditbuild.py`: the record building, as functions of the
  recorder and a small `Build` (the text sidecar and the promises the recipe
  makes). It only reads the recorder; `build_record` returns the record and
  the sidecar, and `Recorder.build()` keeps the sidecar.
- `src/feedchef/auditconst.py`: a leaf holding `SCHEMA`, `ENGINE_REV`,
  `TEXT_CAP`, `recipe_hash`, `stage_of` and `text_digest`. `audit` and
  `auditbuild` both import it at load time (so they do not import each
  other), and `audit` re-exports the names.
- `src/feedchef/words.py`: `Words`, `ENGLISH` and `_plural`, the app's
  gettext handed in by the caller. Every text module imports them from here;
  `auditreport` still re-exports them for one release.
- `bench/feedchefaudit/selfcheck.py` is the runner of `self-test` and
  `selfcases.py` holds its recipes and tampered records. The size rule
  (`file size rule`) walks `bench/feedchefaudit/` as well.

## Heat levels, the fallback and the Popular badge (Phase 2)

Babble, not Java. Java's heat is a percentile threshold the builder sets with
a slider; the PRD asks for named levels and for a page that does not run dry.

- **Levels.** "Hide the Least Engaging" is an on/off switch with a toggle
  group Warm (50), Hot (75), Fire (90); off is the switch, not a level. A
  recipe with another percent (an imported one) selects no level, says
  "Imported value: 62.5%. Choose a level to replace it." and keeps the exact
  value until a level is picked. A percent is read one way everywhere
  (`heat.clean`: a number from 0 to 100, 0 when missing); an import with one
  outside 0 to 100 is refused (`validate_for_import`).
- **Floor (revision 15).** The cut hides a clamped exact count and keeps
  the level asked. At least 4 posts remain when the page has them; a shorter
  page says the cut was trimmed. Records through revision 14 still verify
  with the step-down (Fire, Hot, Warm, then every post). The live count of
  the builder uses the same clamp.
- **Popular badge.** A post whose score is strictly above the 90th percentile
  of the page's scores that are above 0 (`heat.percentile`, linear
  interpolation, exact between equal neighbours) gets a "Popular" chip with
  a flame icon (the first of `fire-symbolic`, `flame-symbolic`,
  `babble-trending-symbolic` the theme has, else text only). A page whose
  positive scores are all equal, or a tie that reaches that percentile,
  badges nobody. The chip is
  built lazily through a generic row hook (`rowdecor`: a page offers
  `row_decorations(status)`, `StatusRow.add_decoration_chip` places it). The
  audit records `score.fire`. The guard judges the badge against the
  threshold and the scores of the kitchen's whole page, so a post it drops
  later cannot make a false violation; `evaluate` recomputes the percentile
  from the kept posts alone.
- **Engine revision 4.** `ENGINE_REV` is 4: the record gained `heat` and
  `score.fire`, and heat and the badge changed meaning. A replay of a revision
  3 record says "made by engine revision 3" and stops.

## The builder and the recipe page (Phase 2)

- **Sentence.** `feedchef/sentence.py` writes the recipe as one sentence from
  whole translatable phrases in whole-sentence templates, one per source ("Posts
  from Home about #cats, without sensitive posts, most engaging first"); the
  phrases join with a template for each length up to four, and more settings end
  in "N more settings". It is a wrapped label at the top of the builder and the
  recipe list's subtitle, with "Chef: @handle" when the recipe has one.
- **Live count.** `feedchef/livecook.py` fetches the pantry (scope, included
  hashtags, More Like This) once on its own worker and cooks it again through
  the real engine, audit and decision log off, on every change after a 300 ms
  debounce; only a change of scope, list, hashtags, follow filter or focus
  fetches again. Each edit supersedes the request in flight. The old count
  stays, dimmed, "Updating…", until the new one arrives, is mirrored into the
  Preview Recipe row and announced; a failure is "Could not count posts" with a
  retry. **It is a view the reader asked for by editing, so it is not gated by
  `sysstate` (power saver, metered connection), unlike the peek cooks of Phase
  3.** Its cost is one pantry fetch per change of source settings.
- **Relax Filters.** The empty page offers to turn off the rule that removed
  most of the last cook's posts (the audit's `by_reason`, summed over the
  cook's pages; `feedchef/relax.py`), saves, cooks again, and shows an Undo
  toast. Undo works on the recipe as it is stored then (only that rule comes
  back, other edits stay), also when the page is gone, and never brings back a
  deleted recipe (it says so).
- **Recipe from the list.** A recipe opened from the Recipes list is pushed on
  the window's navigation stack (`open_recipe`), so the back button, Escape,
  Alt+Left and the swipe return to the list with its scroll kept
  (`scrollkeep`). It is its own page instance, not the cached place of a
  pinned sidebar entry (one widget cannot be a root place and a pushed page),
  so a recipe that is pinned and opened from the list has two pages and two
  engines while both exist; the pushed one is freed when the reader goes back,
  and goes by itself when Feed Chef is turned off. A pinned entry stays a
  top-level place, with the place cache, the stream router and `forget_many`
  as before.
- **Preview before import.** The import question has a Preview response: a
  preview of a copy of the incoming recipe (nothing stored, no audit record, no
  decision log, no follow list unless the recipe needs it), then the question
  comes back if the reader closed the preview and Feed Chef is still on.
- **Chef.** A share fills `meta.author` with the sharer's `@user@instance` when
  it is empty and never overwrites an author; the stored recipe is not changed.
  An imported name and chef are one line of plain text (no control or direction
  characters, 200 characters), and every place that shows them with markup
  escapes them. The import question reads "Chef: @handle" on its own line.
- **Share link and QR.** A link is `babble://feedchef?r=2.<blob>`: the recipe
  without the default recipe's values and without None, the id as the 22
  characters of its UUID, minimal JSON, raw deflate (level 9), base64url; the
  reader inflates at most 64 KiB, lays it over the default recipe and validates
  it as an import. The old `recipe=` links still read; an unknown `r=` version
  is not a recipe. The Share Recipe dialog (`feedchefshare.py`) shows the link,
  Copy Link, and a QR code made by segno on a worker when it opens (never
  before): black on white with a quiet zone of 4 modules, at least 3 pixels a
  module, nearest-pixel scaled, whatever the theme. A code above version 25 is
  not drawn ("This recipe is too large for a QR code. Copy the link instead.");
  without segno the dialog is the link and Copy Link.

Tests: `feedchef steps`, `feedchef live`, `feedchef experience`.

## Smart New Posts (Phase 3, Java section 12)

A recipe page asks again for page one while it is on screen, and offers the
result as a pill only when it is worth interrupting the reader. The decisions
are in `src/feedchef/smartmerge.py` (no widget); `src/feedchefpeek.py` holds
the two halves that touch the page (`SourcePeek` for `FeedChefSource`,
`PeekController` for `FeedChefTimelinePage`, a controller the page owns).

- **Score cache.** An LRU (`collections.OrderedDict`) of
  `SCORE_CACHE_SIZE` = 100 final scores by post id in `FeedChefSource`,
  filled from every page that is shown (and from a peek once its posts are).
  The scores of posts still in the list are never evicted (`keep`: the
  source's set of shown ids); the LRU of 100 forgets only posts no longer
  shown, so the cache grows with the list. A merge whose window has a post
  with no score is refused (`merge_unscored`).
  The relevance to a focus is kept beside the score and leaves with it. A
  recomposition clears and rebuilds this score cache from the full result
  (the combined candidates have just been ranked again).
- **Peek.** `FeedEngine.process_feed(..., peek=True, exclude=ids)`: a cook of
  page one on the engine worker (never the main thread), started with the
  cook session's person and server counts, so "Limit Posts per Person" and
  "Count Servers Too" keep holding across the merged list. The ids on screen
  are dropped from the sources before the pantry (a boost counts by the post
  it shows too), so they use no one's slot of the cap and the record names
  only what the peek could add. Audit outcome `peek`; `page_index` is
  `PEEK_PAGE_BASE` (1000) plus a serial, so a peek never shares the key of a
  page of the cook. A peek starts only when no cook is out; a refresh or an
  older page cancels one in flight (one engine, one worker). The result is
  held, one at a time: a newer peek replaces it and deletes its log (on the
  worker), and an older page landing or a refresh drops it (the counts moved,
  so it no longer fits). The pill count is the number of new posts the list would take
  (`TimelineModel.unseen`); a peek with none is dropped.
- **The timer is the poll timer of `TimelinePage`.** `_peek_sync` sets it to
  300 s (`PEEK_INTERVAL_S`) and `_on_auto_refresh` peeks instead of
  refreshing. Separately, reopening a saved list older than that interval
  starts a quiet recomposition: the spinner may show, but no unsolicited
  announcement or completion toast is made. The timer itself exists only while
  a recipe page is mapped and is the visible page of its navigation view (a
  page pushed over it covers it; the
  page follows `notify::visible-page`), the window is visible, Feed Chef is on
  (it follows `changed::feed-chef-enabled`), and the system is neither in power saver nor on a
  metered connection (read from `sysstate`; it is removed, not just ignored,
  and comes back on the same signals). Feed Chef off, a closed page, a hidden
  window, a page left or disposed: no timer at all (Principle 6).
- **Cost.** One request to the recipe's scope (plus a hashtag fetch for each
  included hashtag, which page one asks for as always) every five minutes for
  each open recipe page that is on screen, none while paused. Page one is
  never fetched more often than that, and the cook runs off the main thread.
- **When the pill shows.** The strict 90th percentile (linear interpolation)
  of the age-free quality of the posts on screen (the rows the list reports as
  laid out inside the viewport; the top five rows when it has not been laid
  out), and the pill only if at least one new post's age-free quality is
  strictly above it. Freshness is not part of the comparison: a new post is
  newer by construction. With no visible post that has a quality there is
  nothing to compare with and no pill (Java would use 0.0); when every visible
  quality is equal, only a strictly greater new post clears it. Otherwise the
  result is held silently, and a refresh shows those posts in order anyway.
  The label is "N New Posts Worth Seeing" (`ngettext`).
- **The click.** The held posts go on top and only the first
  `RERANK_WINDOW_SIZE` = 50 posts are ordered again, by the recipe's own
  order rule (`kitchen.order_statuses`, so the v1 tie rules: newer first, then
  the larger id; relevance when the recipe has a focus whose posts all have it
  cached; the creation date for "Newest first"); a post with no cached score
  counts as 0.0, as in Java. The model applies it with
  `TimelineModel.merge_head`: one splice for each run of rows that changed (a
  post put on top and one in the middle are two), the same `StatusItem`
  objects for every row that stays, no reload. Then the page scrolls to the
  top (`TimelinePage` sets the value, with no animation to respect).
- **What the merge keeps.** A merge is checked before the model is touched
  (`merge_violations`): no post twice, every inserted id from the peek page's
  own selection, the same set of posts plus the inserted ones, only the first
  50 changed and in order, the rest unchanged. A merge that breaks one is
  refused and the peek dropped. Caps hold because the peek started from the
  session counts, which become the peek's counts on insertion; heat and the
  Popular badge are per page as recorded (the peek page's heat cut and fire
  ids; the fire ids join the session's on insertion), and the cluster cap is
  per page.
- **Audit.** A peek's record is `outcome.status` `peek`. When its posts are
  inserted it becomes `shown` (the page's own record, changed in memory on the
  main thread and written by the worker) and gains `merge`: `{window,
  inserted, head, order, keys}`, the ids put on top, the window after the
  merge and the value (relevance or score) each of its posts was ordered by.
  `bench/feedchefaudit` treats `peek` and `shown` like `ok` for every promise
  of the page, replays them (the sources are recorded after the shown ids
  were dropped, so the replay needs no exclusion), counts only `ok` and
  `shown` pages toward the cap of the cook (`audit.SHOWN`), and judges a
  merge with the new `merge` rule (`smartmerge.record_violations`: ids from
  the peek page, none twice, the window within its size, the keys never
  rising). The Kitchen Report counts a `shown` page and ignores a `peek`.
  Why This Post? says "It arrived later as a new post" for an inserted post.
  The file is rewritten by the worker from shallow copies the page makes on
  the main thread (`FeedDecisionLogger.writer()`), so the worker never sees
  the record change. A peek cancelled while it cooks, or one that lands after
  the page closed, has its log and sidecar deleted (on the worker; a shut-down
  engine runs the work on a short-lived thread instead of skipping it).
  **Known gap:** if the write that marks a peek `shown` is lost (quit before
  the worker ran), the log still says `peek` although its posts were shown.
  `evaluate_cook` reports it as a note when it can detect it: a later page of
  the cook starts from the counts the peek ended with. A merge into a list
  whose model groups boosts into a carousel is refused (the rows would not be
  the posts that were checked).
- **Tests.** `feedchef peek` (the cache, the threshold, the merge and its
  refusals, a real engine's peek record, replay and evaluation, the timer and
  every pause, the pill, the splices, the stale peek, a freed page) and the
  audit self-test (a shown peek, an inserted id from no peek page, a post
  twice, a rising order).
- **Decisions the plan left open.** The pill counts every new post, not only
  those above the threshold; the click inserts all of them. Peeks go through
  `process_feed` so they share the worker with the cooks (a cook always wins:
  it cancels a peek). A peek's log is kept only while it is the held one.

## Quality layer (Phase 4: moshidon's quality tools, and the A/B optimizer)

Ported from moshidon's Python tools (`toot_quality_metrics.py`,
`quality_based_recommendations.py`, `rule_based_recommendations.py`,
`comparison_recommendations.py`, `algorithm_improvement_analyzer.py`,
`smart_defaults.py` with `optimal_scope_defaults.py`, `auto_fallback.py`,
`recommendation_engine.py` and `feed_chef_improvements.md`), with their
formulas, thresholds and weights, as GTK-free modules in `src/feedchef/` that
compute from audit records and fetch nothing. The UI (a later part) calls them
on workers.

| Module | What it holds |
|---|---|
| `quality.py` | per-post validation, quality and relevance; the per-stage aggregates (P25-P95, the four bands, validity rate); the recipe score (validity 0.4, engagement 0.35, relevance 0.25); a cook's summary |
| `health.py` | Working Well / Needs Attention with reasons, and the alert (mean score under 0.5 over the last 10 cooks) |
| `advice.py` | the rule-based, quality-based, analyzer and comparison recommendations, each with a field, current and suggested value, severity, an impact labelled an estimate, and edits that apply to a copy and undo |
| `recipeedit.py` | the reversible edits (`heat`, `freshness`, `base_sort`, `scope`, `hard.*`, `hashtags_include`) that advice, modes and the optimizer share |
| `templates.py` | the New Recipe templates, the modes and the "More Posts <-> Better" slider |
| `optimizer.py` | the A/B optimizer's state machine |

### What the score measures (the honest caveat)

Babble enforces every filter and checks each post again before it is shown, so
**validity is 100% at the diet and kitchen stages by construction**. The
recipe score is computed from the kitchen stage, so it mostly measures how
much people *engaged* with the posts (and how the fade-out aged them), not
whether the recipe keeps its rules. Every aggregate carries
`caveat: 'validity_enforced'`, `quality.caveat_text()` says it in words, the CLI
prints it first and the JSON carries it. The pantry stage is where validity
can be under 100%: it shows what the diet then removed.

### Mappings (moshidon concept -> Babble)

- **Stages.** moshidon judges the posts "after pantry", "after diet" and
  "after kitchen", each against the pantry's and the diet's criteria. Babble:
  *pantry* = the posts no pantry-hashtag removal took out; *diet* = those no
  removal before the kitchen took out (diet, "Only People I Follow", the
  viewer's own filters), what enters the kitchen; *kitchen* = the page shown.
  A post's validity is read from the record's per-post `rules` (pass, fail or
  n/a), not recomputed: pantry rules (`hashtags_include`, `hashtags_exclude`)
  halve the validation score, diet rules (the six diet rules, plus
  `network_reach`, which moshidon has no counterpart for) zero it.
- **Quality score.** moshidon's formula (favorites 1 + boosts 2.5 + replies
  1.5) times the recipe's "Favor Fresh Posts" fade, from the record's counts
  and dates. It has no floor and no sentiment or trending factor, so numbers
  compare with moshidon's; for a recipe with trending, or a page that used the
  fallback below, it differs from the kitchen's final score.
- **Heat.** A moshidon heat threshold is a free percent; a suggestion is
  mapped to the *nearest* Babble step (Cool 0, Warm 50, Hot 75, Fire 90; a tie
  to the hotter). The slider and the modes map *down* (40 -> Cool, 60 -> Warm,
  80 -> Hot), so "More Posts" never hides more than moshidon's value would.
- **Freshness.** `decay_minutes` as moshidon, with its cap of a day for a
  doubled fade-out.
- **Moshidon's "overall score" and "estimated filter rate".** The first is a
  heuristic of how complex the settings are, the second a guess from them;
  neither exists here. The comparison recommender's "score below 0.3" reads the
  recipe quality score, and the filter-rate rule reads the *actual* share the
  diet removed in the last cook (pantry stage against diet stage). The
  settings-only numbers (`complexity`, `aggressiveness`) are ported as written.
- **Where Babble's own promise wins.** moshidon's `auto_fallback` lowers a
  heat threshold by 15 when fewer than 5 posts are left. Babble has a stricter
  promise already: `heat.used` steps a page down Fire -> Hot -> Warm -> Cool
  to the first step that leaves 4 posts, recorded and judged by `heat_count`
  and `heat_fallback`. It is reused and not duplicated: advice never suggests a
  step the page would fall back from. Moshidon's third fallback ("raise the
  heat when over 85% of posts are Low") is a suggestion here (`heat_up`), not
  a change made behind the reader's back.

### What advice does not suggest

Never something the engine cannot do, and nothing that would break a promise.
Moshidon's absolute thresholds (fewer than 5 or 10 posts, more than 20) and the
heat fallback are judged on a *page*: the metrics carry how many posts each
stage had on each page (§page_sizes§) and the smallest non-empty page is the
one checked, so a step a typical page would fall back from is not suggested.
A post count that is not a number (text, NaN, negative) is read as 0, flagged
(§bad_counts§) and never reaches a score or a file; a post dated after the
record's clock keeps its engagement unfaded, as the kitchen leaves its
freshness be; a clock with no zone is read as UTC. Also:
a heat step the page would fall back from; a change that leaves a recipe the
import refuses or does not change it; a newest-first order for a recipe with a
focus (More Like This); switching off alt text (moshidon itself says to keep
it); cutting blocked words (nobody can tell which); the "too conservative"
rule (it fires only for a newest-first recipe, whose order is the reader's
choice); the Home source for a list. A suggestion that needs the reader's
choice (which hashtags; "review the filters") is `manual` and has no edits.
Moshidon's recipe-score check reads a key its own caller does not pass (it is
always 0), and its impact estimate adds the "all scores zero" gain whatever the
data; the intent is ported (the real score, the real mean). Every impact is an
*estimate*: the percentages are moshidon's guesses, shown under "Estimate:".

### Templates, defaults, modes and the slider

Recent News (newest first, a 12-hour fade-out, the federated timeline,
#news), Viral (most engaging, Fire, a day-long fade-out, federated), Topic
(federated, the reader's hashtag, Warm, a day-long fade-out), Safe Feed (Home,
alt text, no sensitive posts, minimum length 20, Warm) and Blank (the default
recipe: Home and a cap of 3 per person). moshidon names the four use cases
but gives no numbers; the values are its own scope defaults mapped to Babble's
steps. Light and medium fade-outs are moshidon's 12 and 6 hours. The slider
bands are 0-25 (More Posts: Cool, newest first, no fade-out), 25-75
(Balanced: Warm, most engaging, 12 hours) and 75-100 (Better: Hot, 6 hours);
Explore, Focused and Premium are those three, Custom leaves the recipe alone. A
recipe with a focus (More Like This) keeps its sort in every mode and at every
slider position, as the advice does (the focus decides the order); a slider
position that is not a number is no preset and leaves the recipe as it is.
Names go through the caller's gettext (`Words`), as in the audit report.

### The freshness fallback (engine revisions 5 through 11)

Historical. From revision 14 the live cook has no floor: the fade is
hyperbolic and a positive reaction weight never becomes zero. This section
is how records from revision 5 through 11 are read.

When every final score of a page is zero *because of freshness decay*, the
page uses the 0.2 floor for its freshness factors, for that page only. The
condition (`contract.fresh_fallback_wanted`): the recipe has "Favor Fresh Posts"
and not "Boost Trending Topics" (which already has the floor), some post has
engagement, and the score of every post is zero. It is the freshness half of
moshidon's `auto_fallback` (which instead doubled the decay in the saved recipe
or switched to chronological: a silent change of the reader's recipe, not
done). The kitchen sets `meta['fresh_fallback']`, the audit records
`fresh_fallback: true` (and each lifted post's `fresh_floor`), the engine adds
the fallback `fresh_floor_fallback` to the decision log so a screen can say it
(the toast is the UI's), the guard's `fresh_floor` check expects the floor on
such a page and only there, and the page promise `fresh_fallback` (in
`contract.PAGE_IDS`) fails a page that claims it for a recipe that cannot have
needed it. `evaluate` recomputes whether it was due from the record's base
scores and dates (rule `floor`), `replay` compares the flag, `validate` checks
its shape. A page that claims the fallback and scored no post fails the same
rule (consistently a FAIL, whatever the recipe). `ENGINE_REV` is 5; the audit record also gained an optional
`variant` (below).

### The A/B optimizer: permission and restore rules

**What it measures: the reader's own reactions to the new posts each recipe
showed, not the quality of the recipe.** Optimizer v3 (WP4) counts a post
once when the reader favorites, bookmarks or boosts it (the outcome journal)
within the action window of the trial cook that first showed it, and only
when that post was not already on screen. The post is credited to that arm;
a post both arms showed counts for neither (`readerrate`). A favorite and a
boost on the same post are one success, so the count never exceeds the posts
that arm showed. Public engagement counts are not used: the kitchen's own
modifiers are functions of them, so any measure built from them is decided
by the direction of the change (the rejected v1 score and the rejected nDCG
design both were). The verdict is a one-sided exact Fisher test on those
per-post successes. A heat-only change is still never proposed
(`optimizer.testable`): it stays one-click advice. The UI says which recipe
the reader reacted to more, never "better".

- **Permission.** `propose` builds a state in the phase `proposed` from a
  recommendation that has edits and is not heat-only; nothing is cooked
  differently until the reader accepts (`accept`). Declining is kept, so the
  same change is not proposed again. No phase implies permission. `trials` is
  4 to 50 (each arm needs 2 cooks); anything else is a `ValueError`, and a
  stored state out of that range is no state.
- **Edits, not recipes.** The state holds the change as *edits* and their
  *undo*, never whole recipes. Variant B is made at cook time by applying the
  edits to the recipe the reader has now (`next_cook`), so a focus that fades on
  every refresh, More Like This included, is in both arms as it is that day,
  and the kept recipe (`result_recipe(state, current)`) and the undo
  (`restore(state, current)`) are applied to the current recipe too.
- **Identity.** An experiment belongs to a recipe by `optimizer.identity`: the
  recipe's hash without its name and without the focus a refresh rewrites
  (`active_focus_keywords`, `_weights`, `_hashtags`, `_strength`). A rename or a
  fading focus does not end it; any other change aborts it (`aborted`), and
  `restore` then refuses (nothing of the reader's is overwritten). The audit
  record's own recipe hash is of the whole recipe of that cook, and the tag
  names both A's and B's hash for that cook.
- **Trials.** Variant B alternates with A on refreshes, strictly A, B, A, B
  (rewards arrive late, so a bandit could not use them, and alternation keeps
  the arms comparable; moshidon's "after 10 uses"). The measure is the
  reader's own favourites, boosts and bookmarks on the new posts each arm
  showed, at most once per post (`readerrate`), never the recipe score,
  which the recipe's own modifiers inflate.
- **Only a refresh's first page is a trial.** The engine records no variant
  for a peek (Smart New Posts) or for a page past the first, and the sample is
  `optimizer.sample_of(records, tag)` (in `readerrate`): the new posts of the
  page-0, hop-0, shown record that carries the tag, never a peek's or a
  load-more's. A post both arms showed counts for neither.
- **Verdict.** After the trials and the action window, B is kept only on a
  one-sided exact Fisher test of the posts the reader reacted to (alpha
  0.10, at least 6 such posts and 30 new posts shown per arm); otherwise it
  is reverted, and `inconclusive` when too few. The stored recipe is never
  changed while it runs; a kept B is saved by the caller. A verdict already
  saved under version 3 is left as stored. One that is still running is
  recalculated from its log and the journal.
- **Off and restore.** `turn_off` ends it in any phase. `restore` applies the
  undo to the current recipe when it is the kept variant, returns the
  current recipe when it is the original, and returns nothing otherwise. With
  no focus and no other change that is the original recipe exactly (the same
  stored form, field for field).
- **Where the state lives.** In a sidecar per account
  (`feed-chef/optimizer/<account>.json`, mode 0600 from its creation, through
  the audit's atomic private writer, in a 0700 folder;
  `FeedRecipeStorage.load_optimizer` validates it with `optimizer.validate`
  and `save_optimizer`), never in the recipe: the share link is made from the
  recipe alone, so the state cannot leak into one; the recipe's file and hash
  stay as they were; a lost, corrupt or invalid sidecar only ends an
  experiment. Deleting a recipe deletes its state.
- **Recorded.** Each cook carries a tag (variant id, seed, the number of the
  trial, the hashes of A and B for that cook) passed as
  `process_feed(variant=)` and written to the audit record of its first page.
  The `variant` rule of `evaluate` checks that the record's recipe is the one
  the variant names. A replay passes the recorded variant back and compares
  it. The CLI reports an experiment as one line (the cooks of each arm and
  their mean score, no seed); the cooks of arm B are not listed as a recipe.

### Recipe health

`health.assess` over the cook summaries (`quality.summaries`, oldest first):
Working Well, or Needs Attention with the reasons `low_score` (the mean of the
last 10 under 0.5, judged from 3 cooks on), `few_posts` (the last cook showed
fewer than 5), `zero_scores` and `mostly_low` (over 85% of its posts Low:
moshidon's fallback conditions). The alert is: the mean score over the last 10
cooks is under 0.5, and it needs exactly 10 cooks. Cooks are ordered by the
clock their records carry (not by the order they are handed over), a record
with no readable clock sorting last.

### The quality screens

The core above has no widgets; these are the screens on top of it. Nothing of
it computes on the main thread (Principle 5): `feedchefquality.worker()` is one
daemon thread, `feedchef-quality`, niced, started on first use, that runs a
job and hands the answer back through `GLib.idle_add` to a weak callback (a
job superseded or whose owner is gone is never delivered). It also writes the
optimizer's sidecar, so what it persists is written in the order given. A
recipe that never reaches the quality layer never starts it.

- **Kitchen Report, Quality section** (`feedchefqualityview`, a mixin of the
  dialog). The groups are there at once and fill when `history.analyze` answers:
  the score with the honest caveat as the group's description
  (`quality.caveat_text`), reach and depth (the two-part index
  `0.5 * reach + 0.5 * depth`, 0 when no shown post has `q > 0`; depth
  saturates at `q >= 50`), the four bands as a count and a bar (words
  first, the bar is only for a glance), the posts at the pantry, diet and
  kitchen stages,
  the issues (the health reasons), and the suggestions (`advice.describe`),
  each with an Apply button, or only text when it needs the reader's choice.
  A cook whose page used the freshness fallback says so in the section. Words
  come through the dialog's `Words`, so the core stays translatable.
- **Apply** saves the recipe with the change, cooks it again and shows an
  Undo toast; Undo applies the edit's own undo (`recipeedit.restore`) to the
  recipe as it is then, so what the reader changed since stays.
- **Health badge** on the recipe list: icon and words (Working Well, Needs
  Attention; hidden until a recipe has been cooked), computed on the worker from
  the recipe's last cooks in the decision log (`decisionlog.recent_cooks`,
  `history`), cached for the session and refreshed after a cook lands.
- **Banner and Improve…**: when the mean over the last 10 cooks is under 0.5
  the recipe's page shows "This recipe's posts have been less engaging lately".
  Improve… opens "Improve This Recipe", the Quality section alone (it needs no
  cook on screen, since the cooks may be from another session). A recipe that
  was Working Well and newly needs attention shows a toast once per session and
  recipe, with a button to the same dialog (the first health computed in a
  session is the baseline, so opening a recipe that already needs attention
  says nothing).
- **The experiment** is offered in the Quality section as Try a Change (the
  first `optimizer.testable` suggestion). The confirmation dialog says what
  changes, that it alternates over the next N refreshes, that it is kept only
  if the reader favourites, boosts or bookmarks clearly more of the new posts
  it shows, and that it can be stopped any time and restores the recipe. Only
  then `optimizer.accept`. A
  refresh asks `optimizer.next_cook` what to cook and passes the plan's tag as
  `variant` for the first page; after it lands the worker computes
  `optimizer.sample_of` and the page records the result. State lives in the
  sidecar (written on the worker). A banner "Experiment running (3 of 20)" has
  Stop, which turns it off and restores. A kept change is saved with a toast and
  an Undo that restores it exactly; every other end (not better, inconclusive,
  expired, an earlier version's) says so in its own words, held until the page
  has a window; the Kitchen Report shows each arm's reactions and new posts;
  Clear Audit Logs during an experiment empties the reaction journal, so its
  verdict is inconclusive and the recipe stays as it was; editing the
  recipe ends the experiment. A peek and a load-more never carry a variant, and
  both cook the recipe the page on screen was cooked from (the experiment's
  arm), so a list never changes recipe in the middle.
- **New Recipe** opens a chooser (Blank, Recent News, Viral, Topic, Safe Feed;
  `templates.new_recipe`, with the icon that suits it), then the builder.
- **Builder**: a Style group (before Kitchen) with the four modes and the
  More Posts / Better Posts slider. They write the heat, fade-out and order
  controls through `templates.with_mode` / `with_slider`; editing one of those
  by hand turns the mode to the mode its values are, or Custom. A recipe with a
  focus keeps its order.

Decisions the plan did not settle: Blank stays blank (smart defaults are not
applied to it: the heat it would add changes what "start from Home" shows); the
experiment's sidecar is read before each transition and written at once on the
main thread (a few hundred bytes, measured 0.4 ms for a write and a read, so
no window overwrites another's state and nothing is lost at quit; no sidecar
is written for a recipe that was deleted); peeks cook the recipe of the page on screen; the
proactive toast is once per session and recipe, not once per session. The
builder's writeback of a control (`ModifierEditor.apply`) now remembers what it
wrote: before, a control that went back to the value it first showed was not
written, leaving the previous value in the recipe.

### CLI

`bench/feedchef_audit.py quality [LOG...] [--recipe ID] [--since DATE] [--json
PATH]` prints, per recipe, the caveat, the stages, the health and the advice;
`collect` prints the same section and its `--json` adds it per recipe. The
JSON has numbers, ids, the recipe hash and dates only (a list of hashtags only
as its length); the test checks that every string in it is an id, a date or a
hash.

## Out of v1

`RequestMode` as a recipe-facing enum, `LocalPostRepository` in the engine,
`FeedEngineFactory`, `expected_outcome`, dedicated MLT
fragment, mashdon `sentiment_words.json` (replaced by VADER/LeIA),
freshness blend 0.4, the synonym database (trigram expansion is in, revision 6),
federated 8 h manual QA. The pantry time window arrived in v1.1
(deviation 26) without a recipe-facing `RequestMode`. Internally the engine
names first page, older page, peek and recomposition explicitly; older
pages use `max_id`, refresh deltas use `min_id`, and recomposition ranks the
retained candidate union without clearing the visible list.
`LocalPostRepository` stays out (deviation 26 says how each scope backfills;
the candidate pool and post cache are the recipe page's retained state).

## Module boundary

Package `src/feedchef/` may use the standard library, `api`, `statustext`
and `quoteline` (display-free). It must not import Catch Up UI/fetch/store/tiles,
`navigation`, or `catchup.rank*`. Catch Up must not import `feedchef`.
PyGObject may be imported lazily inside a function that needs it, never at
module load; source/page glue that needs `Gio.Task` lives in the root module
`feedchefrefreshsource.py`. Enforced by prefix rules in
`testkit/moduleboundary.py` (R12 optional-import boundary and R13 no load-time
`gi` in the engine package).

**The engine (display-free, `src/feedchef/`).** `engine.py` (the worker, the
cancellation and the `process_feed` entry) runs the stages of `stages.py`,
with the final contract guard in `stagesguard.py`; the kitchen's stage table
is `kitchen.py` and its per-post arithmetic `kitchenfactors.py`; the audit is
`audit.py` (sinks) plus `auditbuild.py` (the record) and is worded by
`auditreport.py`, with `auditlayout.py` owning the row/section shape and the
renderer; `words.py` is the `Words` every text module takes.

**The screens (`src/feedchef*.py`).** A page or dialog does not inherit a
concern of its own as a mixin of its private state: it owns a controller
(`feedchefcontroller.PageController`, a GObject that holds its owner by a weak
reference, so the only strong reference runs from the page to the controller
and both are freed together). The page forwards the hooks the toolkit calls
and names the accessors a controller uses (listed below; a controller reads
the page's public attributes `source`, `model`, `recipe`, `storage`,
`account`, `client`, `new_pill` and `new_posts_revealer` as well, and never a
private one). A callback that lands after the owner was freed does nothing
(`feedchefcontroller.guarded`).

| Owner | Controller | Module |
| --- | --- | --- |
| `FeedChefTimelinePage` | `peek`: `PeekController` (the timer, the pill, the merge) | `feedchefpeek` |
| `FeedChefTimelinePage` | `experiment`: `ExperimentController` (health, suggestions, the A/B experiment) | `feedchefexperiment` |
| `FeedChefTimelinePage` | `focus_ctl`: `FocusController` (More Like This, the banner; not `focus`, which would shadow `Gtk.Widget.focus()`) | `feedcheffocus` |
| `FeedChefListPage` (`feedcheflist`) | `health`: `ListHealth` (the recipe badges) | `feedchefquality` |
| `FeedChefBuilderDialog` | `modes`: `Modes` (the Style group) | `feedchefmodes` |
| `FeedChefBuilderDialog` | `summary`: `LiveSummary` (the sentence and the live count; its debounce timer holds nothing, so a closed builder is freed at once) | `feedchefbuilderlive` |
| `KitchenReportDialog` | `quality`: `QualityReport` (the Quality section) | `feedchefqualityview` |

`CloseWhenFeedChefOff` (`feedchefpreview`) stays a mixin on purpose: it is a
one-behaviour lifecycle helper (close the dialog when `feed-chef-enabled` turns
off) that holds no state of its own and reads none of the dialog's.

The page's own accessors for them: `scope_closed`, `is_loading()`,
`polling`, `viewport`, `set_pill_count()`, `cook()` and `switch_to()`; the
builder's: `current_recipe()`, `controls_edited()` and `has_countable_scope()`. `feedchefpages` keeps the
recipe's timeline and the pushed page; the recipe list moved to
`feedcheflist`. The session caches of the quality layer (`HEALTH`, `ALERTED`,
`DECLINED`) are dropped when `feed-chef-enabled` turns off
(`navigation.forget_feed_chef_session`).

## Kitchen policy

The kitchen applies the modifiers that act on a page as a whole through
`kitchen.STAGES`, a table keyed by stage (`similarity_cluster`, `heat`,
`order`, `diversity`) whose sequence `kitchen.ORDER` fixes (Java's), and the
per-post factors through `kitchen.FACTORS`.

Silent no-ops are forbidden. Every modifier type now has a handler; one that
cannot run here (grouping without numpy and kmedoids) is marked `unavailable`
with the reason in the kitchen meta and the audit record, and not editable in
the builder. Elk `rank()` / DPP / `affinity` are not
kitchen implementations.

**Connections** (`connection`, which no Java stage applied): the kitchen adds
the modifier's `bonus_score` to the score of a post whose content author is in
the viewer's first-degree following list, the one "Only People I Follow"
filters with. It is an additive step in the recipe's modifier order, so a
freshness factor listed after it scales the bonus and one listed before does
not. A boost counts for the author of the post it shows (as reach judges it),
the viewer's own posts are degree zero and get no bonus, and a missing,
non-positive or non-finite `bonus_score` adds nothing. The list is read from
the reach cache without waiting: while it is unknown (or has never loaded)
the bonus is simply not applied, and the cook never fails for it. The audit
records the summed bonus as the `connection` factor of the post's score.

## Audit remediation (2026-12): bounds, honesty, and outcome evidence

A Tech Lead audit scored math validity, user value, engineering and
promise honesty below A. The remediation, each item proved by a named
test (search the suites for `proof:`):

* **Counts and factors are bounded in the kitchen itself.** One count
  parser (`textutil.parse_count`, shared with the quality report, clamped
  at 10^15) so a malformed count is 0 everywhere and cannot cancel other
  terms; sentiment boost clamped to [0, 1] and its input to [-1, 1];
  trending multiplier capped at 10; connection bonus capped per modifier
  at the import bound (duplicated connection modifiers stack additively
  by design, repeated bonuses being their meaning); a non-finite stored
  parameter disables its modifier instead of raising or scoring inf.
  Multiplicative modifiers (freshness, trending, sentiment) apply
  once per type — the first — so an imported duplicate cannot square
  a fade or push a floored factor under the floor; `contract`
  reads freshness the same way. Local tag heat is order-independent
  (oldest first; the unknown author counts once).
* **TF-IDF:** Portuguese stopwords join the English list, and fuzzy
  expansion now applies to the focus reference vector as well as the
  posts (Babble deviation: expanding one side only diluted cosines).
  The contract test's oracle writes the symmetric formulas.
* **Quality/optimizer:** the recipe score floors at 0.5 at the kitchen
  stage (validity enforced and counted twice), so the state bands moved
  to 0.85/0.7/0.55 (a zero-engagement page is poor, not good), the
  optimizer's reward rose to 0.75 (half the engagement cap) and its
  default length to 20 cooks; quality freshness now applies the
  kitchen's floor, so floored posts are not scored zero. Advice
  impacts are qualitative — the analyzer measures no effect size and
  no longer invents percentages.
* **Promise honesty:** the builder warns when an imported
  `include_unknown` switches "Only People I Follow" off and clears it
  on save; the recipe sentence claims the reach filter only when it
  filters (and names degree ≥ 2 and Connections); the experiment says
  "more engagement", never "better"; the freshness fallback explains
  itself, not trending; trending's spin row is "Minimum Buzz" in
  absolute heat units, not a percent growth rate; More Like This says
  it is saved in the recipe and searches beyond its source; the
  Kitchen Report names a stale follow list, ungrouped similarity and
  soft failures (hashtag / More Like This / trends), recorded per page
  as `soft_failures` kinds in the audit record.
* **Engineering bounds:** window emissions carry the 500-post cluster
  bound and the window has a total budget; `cluster.fit` itself
  refuses > 2,000 posts; the More Like This cache is locked, never
  caches failures, and keeps partial results; window fetches bind the
  fetcher's cancel; cooks share one in-flight trends job and failures
  cool down for a minute; a broken py3langid submodule or vendored
  sentiment engine degrades to "not judged"; failed optional imports
  retry after 60 s; the import schema caps list lengths, string
  lengths and modifier count.
* **Outcome evidence:** `feedchef_audit.py outcome` cooks fixed
  configurations over seeded synthetic worlds (known ground truth)
  through the real engine and reports shown count, top-10 engagement
  (order-sensitive), matched-universe top-decile recall, DCG and
  mean top-decile rank (both shown-count-sensitive, as printed),
  freshness, author diversity and topic precision — e.g. engagement ordering roughly
  doubles top-10 engagement over chronological at a freshness cost,
  a 6 h fade collapses to chronological order on multi-hour-old
  corpora (the annihilation the floor exists to soften), heat keeps
  the top decile while showing a quarter of the page, and the topic
  configuration trades recall for 100% tag precision. Synthetic
  counts are not a real timeline; the harness proves direction and
  size of modifier effects, not reader value in the field.
* **Field evidence (the maintainer's own audit logs, numbers only).**
  The retained logs on the development machine (48 records, engine
  revisions 5 and 9; rotation keeps the newest 20 cooks per recipe)
  were aggregated without reading any post text: of 47 shown pages,
  modifiers in use were diversity 41, heat 41, trending 35, freshness
  6, connection 6; scopes federated 35, home 12; time windows of
  6–8 h on most pages. Heat stepped down on 5 of 41 rows (90 → 75) on
  real page sizes; the freshness fallback never fired; only 17 of
  21,951 scored posts had a zero freshness factor; the guard dropped
  nothing. Counterfactual orderings over the real posts of 41 pages
  (≥20 raw posts; window emissions included, so pages are not
  independent, and engagement accumulates with age, which flatters
  non-chronological orders): mean top-10 engagement was 3.8 under
  chronological order, 67.6 under engagement, 27.5 under a 6 h fade,
  48.6 under a 24 h fade and 66.8 under 24 h with the 0.2 floor —
  the floor costing almost nothing on this corpus (median post age
  0.4 h, 1.8% older than 6 h, because window pages are fresh by
  construction). This is one user's development usage, not a field
  population; it corroborates the synthetic direction (engagement
  ordering delivers far more of the corpus's engagement to the top
  of the page than chronology; short fades destroy it) and the
  constants' behaviour at real page sizes. It does not establish
  reader value beyond that user. The committed tool
  (`feedchef_audit.py field`) adds: 1,560 unique posts deduplicated
  across pages; a decay sweep that is monotonic and smooth in both
  regimes (all pages, top-10 engagement: 6 h 27.5, 12 h 32.3, 24 h
  48.6, 48 h 65.3 against engagement's 67.6 — no knife-edge at the
  12 h default, and with the floor every decay from 6 h up recovers
  ≈-engagement); the non-window stratum (6 pages: chronological 24.6,
  engagement 186.3, 12 h 93.6, 12 h+floor 180.9); and an age-banded
  (30–360 min) top-10 column controlling the accumulation confound
  within that band (non-window: engagement 67.6 vs chronological
  12.8). The synthetic harness gained a freshness-12h configuration
  for the same sweep on uniform ages.
* **Second-round corrections (independent re-audit).** Three items the
  first remediation overstated, fixed: the quality report read only
  the first freshness decay (it multiplied duplicates the kitchen
  applies once); similarity selection now ranks by the cook's modified
  scores (engine revision 10), with the evaluator reading old records
  by their revision; and the trends bridge now raises when an endpoint
  fails, so the failure cooldown and the soft-failure record
  engage in production instead of caching an empty or partial context
  as success.
  Also: counts clamp at 10^15 and huge ints cannot raise; the audit
  facts read counts as the kitchen does; unattributed posts alone
  cannot make a hashtag hot; focus weights fall back per keyword;
  undated posts no longer block the freshness fallback; health/advice
  thresholds moved to the reachable bands and validity advice reads
  the pantry stage (audit-directory pruning stays per-write: a
  throttled variant broke the retention contract and was reverted);
  broken optional engines retry after a minute instead of
  staying cached for the process; Kitchen Report failure rows
  aggregate over all pages of a cook; hashtag/MLT timeouts record soft
  failures; More Like This toasts only after a saved focus (in-memory
  focus restored on failure). The outcome harness gained matched-
  universe recall, DCG/mean-rank order metrics, heat/trending/
  sentiment/cluster ablations, spread across seeds, a field-shaped
  scenario (79% zero-engagement, ages remapped by an exponential
  quantile toward the field marginals — median ~17 min vs the field's
  ~24, ~91% under an hour; boosts' wrapper ages compress toward 0, and
  the age↔engagement correlation is not reproduced), and bench cooks no longer write logs into the reader's
  real log folder. Residual, disclosed: audit persistence itself is
  still synchronous on the engine worker, refresh
  still shares status dicts with the main thread by design (the
  identity invariant edits rely on), and clustering keeps its
  disclosed k·max condensation.

## Outcome gate and ranking freeze (2026-12)

The outcome harness was a printed report, and the rule that a ranking
change lists old -> new lived in a working note. #199 changed the score
space, the `full` configuration's top-10 engagement fell from 30.35 to
20.45 and matched-universe recall from 0.958 to 0.792, and the five
ranking PRs after it shipped without a table. That is no longer left to
review discipline:

* `bench/feedchefaudit/outcome-baseline.json` commits the means of the
  twelve seeded worlds for every configuration, the engine revision and
  the harness version.
* `src/test-feedchef-outcome-gate.py` (meson `feedchef outcome gate`)
  runs the real harness and fails when any committed metric moves beyond
  its tolerance, when a configuration disappears, or when `ENGINE_REV`
  changes without a new baseline. It also proves itself against the
  pre-#199 full row.
* Regenerating is deliberate:
  `python3 bench/feedchef_audit.py outcome --write-baseline`. The
  baseline diff is the old -> new table the change must carry.
  `outcome --json PATH` writes the same numbers for review.

The gate records the #199 trade rather than hiding it:

| Configuration | #193 | #194 | #199 and HEAD | Decision |
|---|---:|---:|---:|---|
| freshness-6h top-10 engagement | 16.49 | 34.44 | 20.50 | Kept: still above chronological (16.49); the hyperbolic fade does not zero an old engaged post |
| sentiment top-10 engagement | 34.61 | 34.61 | 28.32 | Kept: the trend x sentiment cap and log-scale weight make a no-reaction post unable to outrank a reacted one |
| full top-10 engagement | 30.35 | 27.41 | 20.45 | Recorded as a known cost, not a silent gain |
| full matched-universe recall | 0.958 | 0.979 | 0.792 | Recorded as a known cost; revisit at the pulse gate |

**Ranking freeze.** Until the pulse journal's pre-registered gate is
readable (seven days, five samples in every waking hour), no new ranking
constant, modifier or report ships. A change that must move a number
updates the baseline, names the old -> new value and its reason in the
ADR, and bumps `ENGINE_REV` only once. The next ranking decision is made
from field data, not from another synthetic pass.
