# Feed Chef refresh recomposition — implementation plan

| | |
|---|---|
| **Title** | Feed Chef refresh recomposition — retain cached posts, fetch newer deltas, and rerank the combined timeline |
| **Identifier / version** | `BABBLE-PLN-FC-REFRESH-001` — v1.0 — approved |
| **Date** | 2026-11-30 |
| **Author** | AI-assisted implementation draft for the Babble maintainer |
| **Approved by** | Independent Tech Lead re-review, 2026-11-30; the pull request is the approval record |
| **Software baseline** | PR #172 rebased onto merged `main` `1317aec` with WP11–WP14 follow-up fixes |
| **References** | [Feed Chef ADR](../feed-chef-adr.md), [Feed Chef PRD](../../FEED_CHEF_PRD.md), [Timeline pipeline](../timeline-pipeline.md), [verified review remediation plan](feed-chef-refresh-review-fix-plan.md), [post-stack fix plan](feed-chef-refresh-post-stack-fix-plan.md), [test plan](feed-chef-refresh-test-plan.md), [Documentation policy](../documentation-policy.md), `CLAUDE.md`, `AGENTS.md` |
| **Scope** | Feed Chef refresh/recomposition, candidate retention, newer-post ingestion, cache format, model application, audit/replay, tests, and rollout. It does not redesign the ranking algorithm or the recipe builder. |
| **Purpose** | Turn the requested UX into an executable, testable plan: a refresh keeps the posts already known, fetches newer posts, and runs the complete Feed Chef funnel over the combined set instead of replacing the timeline with a new first page. |

## 1. Problem statement

The requested UX is:

> While browsing a recipe timeline, a refresh keeps the posts already known in cache, fetches newer posts, and recomposes the timeline by ranking all retained and new posts together.

The current implementation does not do this:

- `FeedChefTimelinePage.cook()` clears `TimelineModel` and loads a first page (`src/feedchefpages.py:460-472`).
- `FeedChefSource.fetch()` starts that first page without a cursor and creates a new cook session (`src/feedchefsource.py:283-328`).
- The bridge only knows `max_id`; there is no newer-than request (`src/feedchefbridge.py:67-97`).
- The post cache is an output snapshot used when reopening a page, not an input candidate pool for refresh (`src/feedchefcache.py:111-153`).
- Smart New Posts retains the visible list, but only reranks a 50-row head and may reject the peek entirely (`src/feedchef/smartmerge.py:23-25`, `src/feedchefpeek.py:388-426`).

A correct implementation needs a distinct **recomposition request**. Merging already-scored posts is insufficient because heat, similarity grouping, diversity, focus relevance, and the final guard are all computed over the page as a whole.

## 2. Evidence collected before planning

The following probes were run against the current tree before this plan was finalized. They are evidence for the design, not proposed test results.

### E1 — Current refresh discards the old timeline

A headless GTK probe loaded IDs `00003, 00002, 00001`, queued a refresh response containing `00009, 00008`, and called `FeedChefTimelinePage.refresh()`.

```text
before refresh: ['00003', '00002', '00001']
after refresh:  ['00009', '00008']
engine max_id calls: [[None, None]]
```

This confirms the current refresh is a first-page cook, not a newer-than merge.

The existing `feedchef cache` Meson test also passed and explicitly asserts this behavior at `src/test-feedchef-cache.py:116-118`.

### E2 — The shared funnel can rank an old+new union

A prototype used the existing `stages.begin()`, `stages.ready()`, `pantry.build_pantry()`, and `stages.cook()` over a deduplicated union.

Input:

```text
old: id 1 score 5, id 2 score 4, id 3 score 3
new: id 4 score 10, updated id 1 score 20
```

Output:

```text
ranked output ids: ['1', '4', '2', '3']
updated id 1 score: 20.0
```

This confirms that the existing diet/kitchen/guard pipeline can be reused. The new work is delta ingestion, candidate ownership, and request/state integration, not a second ranking implementation.

### E3 — `replace_ordered()` preserves row identity, but not fresh payloads

A model probe reordered three posts and verified that every existing `StatusItem` object was reused. It then supplied a newer payload for the same ID.

```text
reordered: ['3', '1', '2']
StatusItem identity preserved: True
payload after same-id update: 0
```

The replacement payload carried `favourites_count=99`, but the row kept the old value. Recompose must therefore update reused items in place when their raw payload changes.

### E4 — The API wrappers already accept `min_id`

Direct wrapper probes produced:

```text
GET /timelines/home {'min_id': '123', 'limit': '40'}
GET /timelines/public {'min_id': '123', 'limit': '40'}
GET /timelines/tag/gnome {'min_id': '123', 'limit': '40'}
```

The missing piece is the Feed Chef bridge/source contract, not endpoint support.

### E5 — Recompose cost is acceptable without clustering, bounded with clustering

Synthetic benchmark on the development container, median of three runs unless noted, audit off:

| Operation | Posts | Median CPU time | Output |
|---|---:|---:|---:|
| Current first-page cook | 40 | 1.20 ms | 40 |
| Prototype recompose | 40 | 0.68 ms | 40 |
| Prototype recompose | 200 | 2.69 ms | 150 |
| Prototype recompose | 500 | 5.56 ms | 150 |
| Prototype recompose | 1,000 | 10.21 ms | 150 |
| Recompose + similarity clustering | 40 | 2.06 ms | 12 |
| Recompose + similarity clustering | 100 | 8.48 ms | 15 |
| Recompose + similarity clustering | 200 | 32.87 ms | 15 |
| Recompose + similarity clustering | 500 | 183.19 ms | 15 |
| Recompose + similarity clustering | 1,000 | 748.59 ms | 15 |

The 150/15 outputs reflect the test recipe's diversity/grouping caps. The important result is the growth curve: ordinary recompose is cheap at the existing 1,000-post cache cap, but clustering 1,000 posts is a material latency cost.

Additional model evidence:

| Operation | Posts | Median |
|---|---:|---:|
| `TimelineModel.replace_ordered()` with reversed order | 200 | 2.00 ms |
| Same | 500 | 6.33 ms |
| Same | 1,000 | 12.43 ms |

### E6 — Candidate storage is practical, but should avoid duplication

Using the existing compact post layout, synthetic snapshots were approximately:

| Posts | Snapshot size |
|---:|---:|
| 40 | 14 KB |
| 200 | 70 KB |
| 500 | 176 KB |
| 1,000 | 351 KB |

The cache should store visible posts once and only the additional hidden candidates in source state. Storing the full candidate list and the visible list separately would duplicate the common case.

### E7 — Optional dependencies are available in the test environment

`numpy`, `kmedoids`, `py3langid`, and `segno` are installed and importable. Tests must still cover their absence because the shipped feature degrades without them.

### E8 — Baseline verification

- `meson test -C build 'feedchef cache' -v` passed under headless mutter at 1280×1024.
- The broader Feed Chef suite passed 29 registered tests across split runs during the preceding review.
- `ruff check src/feedchef src/feedchef*.py` passed.

These were pre-implementation checks. Current implementation status and later test runs are recorded in §16.

### E9 — Real Mastodon volumetry and cache coverage

Aggregate-only measurements from local real snapshots and fresh public hashtag samples on 2026-11-29. The Feed Chef snapshot was parsed directly during this session; when the standalone harness later ran, that file was no longer present, so the study labels its figures as reported rather than re-measured. The Catch Up snapshot and all five tag samples were independently reproduced by the harness:

| Source | Sample | Observed rate | Approximate posts/day | Cap 200 coverage | Cap 500 coverage | Cap 1,000 coverage |
|---|---|---:|---:|---:|---:|---:|
| Home timeline | 800-post Catch Up snapshot | 6.60/h | 158 | 30.9 h | 72.1 h | 121.1 h (only 800 sampled) |
| `#gnome` | 400 fresh posts | 0.66/h | 16 | 290.3 h | >14 days | >28 days |
| `#linux` | 400 fresh posts | 19.71/h | 473 | 6.5 h | 20.3 h | ~40.6 h |
| `#python` | 400 fresh posts | 3.69/h | 89 | 61.5 h | >11 days | >22 days |
| `#mastodon` | 400 fresh posts | 5.09/h | 122 | 33.8 h | 78.6 h | >6 days |
| `#art` | 400 fresh posts | 23.11/h | 555 | 6.6 h | 17.3 h | ~34.6 h |
| Federated recipe snapshot | 466 posts | 17.84/h over 26.13 h; 465 in ~3 h | 428 average; recent burst much higher | <1 h in the burst | 26.1 h in the snapshot | Not sampled; burst extrapolation is unreliable |

Storage evidence from the real Feed Chef snapshot:

- 466 visible posts; 28,542,823-byte file.
- Visible-post JSON: ~2.26 MB.
- Source/audit JSON: ~23.87 MB; audit history, not post count, dominates this snapshot.
- A 1,000-candidate post payload is therefore plausible (~5 MB synthetic), but audit retention must be measured separately.

Full public timelines on mastodon.social and ursal.zone returned HTTP 422 without authentication; hashtag timelines on mastodon.social remained public. The measured method and results are recorded in `Docs/feed-chef-volumetry.md`; the live sampler is deferred to a separate tool change that must use the shared Mastodon client.

**Measurement-driven direction:** retain 1,000 as the upper bound for high-volume tags/public recipes, use 500 as the normal high-volume target, and expect Home/low-volume tags to retain far less in practice. No fixed cap guarantees a 24-hour federated window during a burst. The cap is a maximum, not a preallocation target; future adaptive sizing should use observed arrival rate and a declared coverage horizon.

The existing six-hour disk TTL is a separate bound: persisted coverage is `min(cap-derived span, 6h)`. The sampled sources produce about 40 Home posts, 4 `#gnome`, 22 `#python`, 31 `#mastodon`, 118 `#linux`, 139 `#art`, 107 average federated, and up to ~930 recent-burst federated posts in six hours. Thus a 500-post disk cap covers the six-hour window for every sampled Home/tag source; the 1,000 upper bound matters mainly for federated bursts or longer in-session retention. Multi-day reopen coverage requires changing TTL, not only increasing the cap.

## 3. UX requirements and acceptance criteria

### 3.1 Requirements

| ID | Requirement |
|---|---|
| UX-R01 | A refresh must retain the current candidate set instead of clearing the timeline. |
| UX-R02 | A refresh must request posts newer than the last successful scope high-water mark, plus newer deltas from other active recipe sources. |
| UX-R03 | Retained and new posts must be deduplicated by status ID; a newer payload for the same ID replaces the retained payload. |
| UX-R04 | The complete funnel—diet, reach, viewer filters, kitchen, and guard—must run over the combined candidate set. |
| UX-R05 | Older-page pagination must continue from the existing scope cursor and `has_more`; refresh must not move that cursor. |
| UX-R06 | Applying a recomposition must preserve unchanged `StatusItem` objects and update changed payloads in place. |
| UX-R07 | A failed or cancelled refresh must leave the current list, cursor, counts, and cache snapshot intact. |
| UX-R08 | A cache round-trip must retain enough state to perform a delta refresh after reopening. |
| UX-R09 | A/B experiments must rank the combined set with the selected arm and record exactly one trial for the refresh. |
| UX-R10 | Streamed edits/deletes and recipe changes must update or invalidate retained candidates. |
| UX-R11 | Cache and candidate limits must be explicit, enforced, and observable. |
| UX-R12 | Existing first load, older-page, time-window, and Smart New Posts behavior must not regress outside the agreed refresh triggers. |
| UX-R13 | Posts visible at refresh start must be protected from heat, clustering, and diversity removal during recomposition; hard filters remain authoritative. |
| UX-R14 | Cache limits must be justified by measured source volumetry and a declared coverage horizon; actual retained count and overflow must be observable. |

### 3.2 Acceptance scenarios

| ID | Scenario | Expected result |
|---|---|---|
| AC-01 | Refresh with old IDs 1–3 and new IDs 8–9 | Final list contains 1–3 and 8–9, subject only to recipe filters/caps, in newly computed rank order. |
| AC-02 | New response contains an updated ID already retained | The updated payload and engagement counts are used for scoring and shown in the existing row. |
| AC-03 | Refresh returns no new posts | Old candidates are retained and recomposed; no post disappears merely because the delta was empty. |
| AC-04 | Scope delta fails | Current list remains visible; a non-destructive refresh error is shown; cursor/counts/cache do not advance. |
| AC-05 | Hashtag or MLT delta fails | Successful sources are recomposed; the soft failure is logged; scope failure semantics remain unchanged. |
| AC-06 | User loads older pages, then refreshes | Older cursor is unchanged; subsequent older-page request uses the same scope cursor as before refresh. |
| AC-07 | Reopen from cache, then refresh | Retained candidates are restored; refresh sends `min_id`; old posts participate in ranking. |
| AC-08 | A/B experiment is running | The selected arm ranks old+new together; the trial is scored once; the user's normal cache is not overwritten by an arm. |
| AC-09 | Post is deleted while retained | It is removed from candidates, visible model, score cache, and next snapshot. |
| AC-10 | Post is edited while retained | New raw payload replaces the old one without replacing the `StatusItem` or losing unrelated view state. |
| AC-11 | Supersede a refresh with another refresh | Only the newest result is applied; the older task is cancelled/answered and cannot mutate state. |
| AC-12 | Cache is version 1 | It remains readable; the first refresh uses a safe full-page delta bootstrap, then writes version 2. |
| AC-13 | New posts would normally push out old posts through heat/clustering/diversity | Every old visible post remains unless a hard filter rejects it; the protected exception is audited. |

## 4. Scope and non-goals

### In scope

- Manual pull-to-refresh and any explicit window reload that calls `FeedChefTimelinePage.refresh()`.
- Restored-cache refresh behavior.
- Scope and hashtag `min_id` deltas.
- More Like This search refresh and deduplication.
- Candidate retention and cache versioning.
- Full-funnel recomposition and model application.
- Audit/replay support for recomposition.
- Tests, performance gates, documentation, and rollout.

### Non-goals

- Changing base score, modifier formulas, tie-breaking, or recipe defaults.
- Turning the Smart New Posts timer into full recomposition unless H0 explicitly chooses that.
- Guaranteeing unlimited historical retention.
- Rebuilding the generic `TimelinePage` paging state machine.
- Fixing unrelated Feed Chef review findings unless they block this change.

## 5. Blocking product decisions

These decisions must be frozen at H0. The plan uses the recommended defaults below if the maintainer accepts them.

| ID | Decision | Approved default | Status |
|---|---|---|---|
| D1 | What does “all posts” mean? | Retain every raw post fetched in the current session/cache, including posts currently removed by diet, heat, clustering, or diversity. Visible posts remain a subset. | approved |
| D2 | Which triggers recompose? | Manual refresh and stale-cache reopen. Keep the five-minute Smart New Posts timer as a peek. | approved |
| D3 | Candidate bound | 1,000 candidates for retained hidden-state persistence. The in-memory pool may temporarily exceed 1,000 rather than evict an old visible post; disk persistence is skipped while over the cap. | approved |
| D4 | Clustering at the bound | Cap clustering recompositions at 500 candidates. Do not silently accept the measured 749 ms path as the default. | approved |
| D5 | Empty delta | Recompose retained candidates even when no new posts arrive, so focus decay, recipe changes, and A/B arms still take effect. | approved |
| D6 | Can old visible posts disappear? | No post visible at refresh start may be removed by heat, clustering, or diversity. Hard diet, reach, and viewer-hide rules still apply if their inputs change. The heat cut judges only the unprotected posts: a protected post is neither counted in its denominator nor hidden (`apply_heat` in `src/feedchef/kitchen.py`). | approved |
| D7 | Cache TTL | Keep the existing six-hour TTL. “All” means all retained within that policy, not all history forever. | approved |

### 5.1 Protected-visible-set semantics

D6 changes recomposition, not ordinary first load or older-page behavior:

1. Capture the set of status IDs visible immediately before refresh.
2. Run hard filters over all candidates. A protected post that fails diet, reach, or viewer-hide is still removed; the normal recipe remains authoritative.
3. Score and order all surviving candidates together.
4. Heat, similarity clustering, and diversity may remove only **unprotected** candidates during recomposition.
5. Protected posts remain in the result even when that makes a ranking-stage cap exceed its normal limit.
6. The final guard must accept the protected exception for ranking-stage/list-cap promises and record it explicitly. It must not silently weaken guards for first load, older pages, peeks, or window emissions.
7. Audit metadata records the protected IDs/count and any cap overrun caused by protection.
8. If preserving the protected set would exceed the 1,000-candidate retention cap, the in-memory pool is allowed to overflow. No old visible post is evicted; the combined set is ranked; disk persistence is skipped until the candidate count is back at or below 1,000. Source state records `candidate_count` and `overflow` so this is observable.

This gives “never drop old” its intended meaning—refresh does not lose already visible posts merely because the new ranking is recomputed—without allowing a changed hard filter to be ignored.

## 6. Proposed architecture

### 6.1 End-to-end flow

```text
FeedChefTimelinePage.refresh()
        │
        ▼
RequestScope ticket + FeedChefSource.recompose()
        │
        ▼
FeedEngine.refresh_candidates()             [engine worker]
        │
        ├── fetch newer scope page(s) with min_id
        ├── fetch newer included-hashtag pages with min_id
        ├── rerun More Like This searches when focus is active
        │
        ▼
CandidatePool.upsert(deltas)                 [new payload wins]
        │
        ▼
stages.preset_pantry(combined candidates)
        │
        ▼
ready → diet → reach → viewer filters → kitchen → guard
        │
        ▼
RefreshResult(FeedResult + delta/candidate metadata)
        │
        ▼  GLib.idle_add
FeedChefSource._on_recomposed()
        │
        ├── commit newest scope high-water mark
        ├── preserve older cursor / has_more
        ├── reset and replace session diversity counts from full result
        ├── update candidates, audits, scores, Popular IDs
        ▼
FeedChefTimelinePage applies result
        │
        ▼
TimelineModel.replace_ordered()
        │
        ▼
CacheController schedules version-2 snapshot
```

### 6.2 New module: `src/feedchef/candidates.py`

Keep candidate logic pure and independently testable. `feedchefsource.py` is already 569 lines; candidate ownership, serialization, and eviction do not belong there.

Proposed responsibilities:

- `CandidatePool`
  - Ordered mapping keyed by wrapper status ID.
  - `upsert(status, origin)` replaces the raw payload, preserves position, and unions origins.
  - `extend(statuses, origin)` for batch ingestion.
  - `discard(status_id)` for streamed deletes.
  - `ordered_statuses()` returns deterministic input order for the kitchen.
  - `hidden_statuses(visible_ids)` returns candidates not present in the visible model.
  - `snapshot()` / `restore()` for cache state.
  - Explicit maximum size and eviction policy from D3/D4.
- `newest_scope_id(statuses)` computes the high-water mark using the same numeric-aware ID ordering as pagination.
- `merge_delta(retained, delta)` is a thin, tested wrapper around `upsert`.

Do not key candidates by boosted content ID. Mastodon pages by wrapper ID, and a boost wrapper is a distinct timeline entry. Dedupe behavior for repeated boosts remains the responsibility of the existing pantry/model rules.

### 6.3 Request modes

The current `_Cook.older` boolean cannot represent first page, older page, peek, and recomposition cleanly. Introduce an explicit mode:

```text
CookMode.FIRST
CookMode.OLDER
CookMode.PEEK
CookMode.RECOMPOSE
```

Use it in `_Cook` and the new engine request metadata. Existing behavior maps to:

- `fetch()` without `max_id` → `FIRST`
- `fetch()` with `max_id` → `OLDER`
- `SourcePeek.peek()` → `PEEK`
- `refresh()` → `RECOMPOSE`

This avoids adding several booleans that can contradict each other.

### 6.4 State ownership

| State | Owner | Notes |
|---|---|---|
| Visible posts/order | `TimelineModel` | Never used as the sole candidate store if D1 includes hidden candidates. |
| Candidate pool | `FeedChefSource` | Updated only by results that are actually accepted. |
| Older scope cursor / `has_more` | `FeedChefSource` | Unchanged by recomposition. |
| Newest scope high-water mark | `FeedChefSource` | Advances only after a successful scope delta. |
| Current cook session counts | `FeedChefSource` | Reset for full recomposition, then replaced from `FeedResult`. |
| Scores / relevance / Popular IDs | `FeedChefSource` | Rebuilt from the recomposition result. |
| Disk snapshot | `CacheController` + `postcache` | Versioned, private, bounded, best effort. |
| Experiment state | `ExperimentController` + optimizer sidecar | Planner selects the recipe arm; source records the resulting trial. |

## 7. Detailed work packages

### WP0 — Decisions and baseline

| Task | Action | Done when |
|---|---|---|
| T0.1 | Resolve D1–D7 with the maintainer. Record decisions in this plan. | No blocking `[A DEFINIR]` remains. |
| T0.2 | Run the full suite under the mandated headless-mutter command and record counts. | Baseline is green and cited in the implementation PR. |
| T0.3 | Re-run E1–E6 probes or convert them into permanent tests. | Current behavior and proposed-path evidence are reproducible. |

### WP1 — Candidate pool

| Task | Files | Action | Done when |
|---|---|---|---|
| T1.1 | `src/feedchef/candidates.py` | Implement `CandidatePool`, deterministic upsert/order, delete, bounds, snapshot/restore, and `newest_scope_id`. | Pure unit tests pass; no GTK imports. |
| T1.2 | `src/test-feedchef-candidates.py`, `src/meson.build` | Add standalone tests and register/install the new module. | `file size rule` and module-boundary tests pass. |
| T1.3 | `src/feedchefsource.py` | Ingest accepted `scope_items`, `hashtag_posts`, and `more_like_this` into the pool. Remove deleted IDs and update edited IDs. | Canceled/stale results do not mutate candidates. |

Candidate tests must cover:

- New payload wins for a duplicate ID.
- Original insertion position is retained on update.
- Numeric and non-numeric IDs.
- Boost wrappers remain distinct.
- Delete removes the candidate.
- Snapshot/restore round-trip.
- Cap and visible-first eviction.
- Missing optional fields and malformed restored entries.

### WP2 — Newer-than ingestion

| Task | Files | Action | Done when |
|---|---|---|---|
| T2.1 | `src/feedchefbridge.py` | Extend `_params()` and `fetch_scope_for()` with optional `min_id`; reject simultaneous `min_id` and `max_id`. | Wire tests show `min_id` on Home, Local, Federated, and List requests. |
| T2.2 | `src/feedchefbridge.py`, `src/feedchef/engine.py` | Inject explicit `fetch_newer_scope` and `fetch_newer_hashtag` callables. Keep existing first/older fetch signatures stable. | Existing engine tests need no compatibility shim. |
| T2.3 | `src/feedchef/refresh.py` or `engine.py` | Add bounded parallel delta gathering for scope and up to three hashtags; rerun MLT searches when focus is active. | Scope failure is hard; hashtag/MLT failure is soft; cancellation is observed. |
| T2.4 | `src/test-feedchef-pipeline.py` or new refresh test | Add request-shape and deadline tests. | No first-page request is made when a valid high-water mark exists. |

More Like This has no cursor. Refresh must rerun the same bounded searches used by the pantry and deduplicate their results into the candidate pool. It must not pretend the search endpoint supports `min_id`.

### WP3 — Full-funnel recomposition

| Task | Files | Action | Done when |
|---|---|---|---|
| T3.1 | `src/feedchef/engine.py` | Add `refresh_candidates()` (or a similarly explicit name) on the engine worker. It copies the recipe, gathers deltas, merges candidates, and runs the shared stages. | No ranking logic is duplicated. |
| T3.2 | `src/feedchef/stages.py` | Add a recomposition entry path using `begin()`, `ready()`, `preset_pantry()`, and `cook()`. Carry retained/delta/protected counts into audit metadata. | E2 prototype is reproduced by production code and tests. |
| T3.3 | `src/feedchef/engine.py`, `src/feedchef/stages.py`, `src/feedchef/kitchen.py`, `src/feedchef/contract.py` | Start recomposition with empty author/server counts. Pass the protected-visible set into ranking stages and the guard so only unprotected candidates can be cut. | Diversity is not applied twice; AC-13 passes; ordinary cooks keep existing guard semantics. |
| T3.4 | `src/feedchef/engine.py` | Preserve the older cursor and `has_more`; advance only the newest-scope high-water mark. | AC-06 passes. |
| T3.5 | `src/feedchef/refresh.py` | Return a `RefreshResult` containing `FeedResult`, delta counts, candidate count, and newest scope ID. | Source can commit state atomically on the main thread. |

The recomposition must run even for an empty delta if D5 is accepted. It must not call `stages.gather()`, because that would fetch another first page.

### WP4 — Source and page integration

| Task | Files | Action | Done when |
|---|---|---|---|
| T4.1 | `src/feedchefsource.py` | Add `recompose(callback, cancellable)` and a `_Cook` mode of `RECOMPOSE`. Snapshot candidates for the worker; commit only if still current. | Superseded/cancelled refreshes cannot mutate state. |
| T4.2 | `src/feedchefsource.py` | Add `_on_recomposed()` to update high-water mark, candidates, counts, audits, scores, Popular IDs, and session recipe. | State changes are one accepted transaction. |
| T4.3 | `src/feedchefpages.py` | Replace `refresh()` → `cook()` with a RequestScope-owned recomposition request. Do not call `model.clear()`. | AC-01 and AC-11 pass. |
| T4.4 | `src/feedchefpages.py` | Add a recomposition completion handler that calls `model.replace_ordered()`, `_sync_empty()`, cache scheduling, experiment scoring, and `_pull_done()`. | Existing rows do not blink; spinner always ends. |
| T4.5 | `src/feedchefpages.py` | On refresh failure, keep the list visible and show a toast/banner instead of replacing it with the full error page. | AC-04 passes. |
| T4.6 | `src/feedchefpeek.py`, `src/feedchefwindowctl.py` | Invalidate held peeks and pending window emissions when recomposition starts. | A stale peek/emission cannot overwrite the recomposed list. |
| T4.7 | `src/feedchefcache.py` | Add a cache transition for recomposition: invalidate old restore answers, mark the new snapshot fresh, and schedule a write after apply. | No old snapshot overwrites the recomposed state. |

The refresh spinner should appear over the existing list. The full-screen “Cooking Your Timeline” page remains for first load or recipe changes that genuinely replace the session.

### WP5 — Model application and cache v2

| Task | Files | Action | Done when |
|---|---|---|---|
| T5.1 | `src/timelinedata.py` | In `replace_ordered()`, reuse matching `StatusItem` objects but call `update()` when the raw payload differs. Handle boost/carousel cases explicitly. | E3 stale-payload probe is inverted and passes. |
| T5.2 | `src/postcache.py` | Bump snapshot `VERSION` to 2. Keep visible posts in `posts`; add hidden candidates and `newest_scope_id` to source state. | Visible posts are not duplicated on disk. |
| T5.3 | `src/feedchefsource.py` | Extend `snapshot_state()` / `restore_state()` with candidate pool and high-water mark. Validate before mutating state. | Damaged candidate state falls back safely. |
| T5.4 | `src/feedchefcache.py` | On restore, rebuild candidate pool from visible posts plus hidden candidates. On save, serialize only hidden candidates. | AC-07 passes; snapshot size remains bounded. |
| T5.5 | `src/feedchefcache.py`, `src/postcache.py` | Version-1 migration: restore visible posts; absent high-water mark forces a safe full-page bootstrap on first refresh, merged with retained candidates before ranking. | Old snapshots remain usable and are upgraded after refresh. |
| T5.6 | `src/feedchefcache.py` | If D2 is accepted, stale-cache reopen triggers recomposition instead of a Smart New Posts peek. | Cached timelines use the same refresh semantics immediately. |

Cache validation must enforce:

- Persisted total candidates ≤ 1,000; an over-cap in-memory pool is marked `overflow` and is not written.
- Every candidate is a dictionary with a non-empty ID.
- Visible IDs are unique and resolve to retained payloads where applicable.
- `newest_scope_id` is absent or a valid scalar ID.
- Snapshot version/fingerprint/TTL rules remain intact.

### WP6 — Audit and replay

| Task | Files | Action | Done when |
|---|---|---|---|
| T6.1 | `src/feedchef/audit.py`, `src/feedchef/auditbuild.py` | Record recomposition metadata: mode, retained count, delta count, candidate count, newest scope ID, and cap/eviction status. | Kitchen Report/Why This Post can distinguish recomposition from first-page cook. |
| T6.2 | `src/feedchef/audit.py` | Preserve per-post origin (`scope`, `hashtag`, `focus`, `cache`) while recording the combined input in deterministic order. | Audit does not falsely label every retained post as newly fetched scope. |
| T6.3 | `bench/feedchefaudit/replay.py` | Replay recomposition through the new combined-input path rather than pretending it was a first-page fetch. | A recomposition record replays to the same order and facts. |
| T6.4 | `bench/feedchefaudit/validate.py`, `evaluate.py`, `selfcases.py` | Validate new metadata and add tamper cases. | Missing/invalid recomposition facts fail cleanly. |
| T6.5 | `src/feedchef/auditconst.py` | Keep schema 2 if the change is additive; bump `ENGINE_REV` only if existing stage semantics change. Document the choice. | Old logs remain readable; replay behavior is explicit. |

A pragmatic replay option is to record the exact combined candidate order and let replay call the same recomposition entry point. This is preferable to reconstructing the union indirectly through `sources.scope`.

### WP7 — Tests, performance, and documentation

| Task | Action | Done when |
|---|---|---|
| T7.1 | Add unit tests for candidate merge, newer-ID calculation, cache migration, and payload update. | Pure tests pass without a display. |
| T7.2 | Add integration tests for AC-01 through AC-12. | Feed Chef UI/source tests pass under mutter. |
| T7.3 | Add audit replay/evaluation tests for recomposition and tampered metadata. | `feedchef audit` and audit UI tests pass. |
| T7.4 | Add benchmark coverage at 40/200/500/1,000 candidates, with and without clustering. | Gates in §10 pass on the reference environment. |
| T7.5 | Update `Docs/feed-chef-adr.md` deviations 11 and 18, `Docs/manual/13-feed-chef.md`, pt-BR manual, and Mallard help if user-visible behavior changes. | Documentation test passes; English and pt-BR formal docs agree. |
| T7.6 | Add any new translatable error/status strings to `po/POTFILES.in` and regenerate catalogues. | `ui strings` and `po check` pass. |
| T7.7 | Update `Docs/README.md` and this plan's progress/change history. | The plan is discoverable and status is accurate. |

## 8. Cache format and migration

### 8.1 Version-2 shape

```text
meta:
  version: 2
  fingerprint
  saved_at

posts:
  visible status dictionaries in current order

source:
  cursor
  has_more
  stalled
  author_counts
  instance_counts
  cook_id
  page_index
  fire_ids
  audits
  last_audit
  scores
  shown
  merged_peek_ids
  newest_scope_id
  hidden_candidates:
    - status dictionary
      origins: [...]
```

Only candidates not already in `posts` are stored in `hidden_candidates`. This keeps the common case—where every candidate is visible—at approximately the current snapshot size.

### 8.2 Version-1 migration

1. Read the version-1 snapshot using existing validation.
2. Restore visible posts and source state.
3. Seed the candidate pool from visible posts.
4. Leave `newest_scope_id` unknown.
5. On first refresh, fetch the newest scope page without `min_id`, merge it into retained candidates, and recompose the union.
6. Write a version-2 snapshot after the accepted result.

This preserves old posts on the first refresh instead of discarding them, while avoiding an unsafe guess about which visible IDs belonged to the scope.

### 8.3 Invalidation

Existing invalidation remains:

- Recipe fingerprint change.
- Six-hour expiry.
- Recipe deletion.
- Feed Chef disabled.
- Audit logs cleared.
- Empty/error/A-B-arm pages.

New invalidation:

- Candidate retention pressure evicts hidden candidates first; if that would evict an old visible post, the pool overflows in memory and disk persistence is skipped.
- Streamed delete removes the candidate.
- Recipe edit changes the fingerprint and forces a fresh first cook.
- Failed recomposition does not overwrite the last good snapshot.

## 9. Concurrency, cancellation, and failure semantics

- A refresh owns a `RequestScope` ticket. A newer refresh cancels/supersedes the older one.
- Candidate snapshots are copied before worker use; the worker never mutates main-thread dictionaries in place.
- The source commits candidates, high-water mark, counts, and audits only when the result is still current.
- Scope delta failure is a hard failure for the refresh, but unlike first load it must not erase the current timeline.
- Hashtag and MLT failures remain soft and are recorded.
- Refresh preserves the older cursor even if the scope delta succeeds.
- A successful empty delta may recompose, but must not advance `newest_scope_id`.
- The newest scope high-water mark advances when the scope request succeeds, even if the kitchen later removes all returned posts.
- A/B recomposition uses the selected recipe arm for the whole union; it is not cached as the user's normal recipe.
- The optimizer's existing trial-collision risk must be covered by a concurrent-refresh test. If the test fails, trial reservation becomes a blocking prerequisite rather than a follow-up.

## 10. Performance and resource plan

### 10.1 Reference measurements

Use E5/E6 as the initial baseline, not as universal hardware guarantees.

### 10.2 Proposed gates

| Gate | Target |
|---|---|
| Recompose 1,000 candidates without clustering | p50 ≤ 50 ms CPU on the reference environment |
| `replace_ordered()` for 1,000 rows | p50 ≤ 25 ms on the main thread |
| Recompose 500 candidates with clustering | p50 ≤ 250 ms CPU |
| Recompose 1,000 with clustering | Blocked until D4 is resolved; current measured median is ~749 ms |
| Snapshot with 1,000 candidates | ≤ ~500 KB for synthetic fixture, excluding audit sidecars |
| Main-thread network/disk work | None; all delta fetch, ranking, encoding, and writes stay off the UI thread |

### 10.3 If clustering exceeds the gate

Choose one explicitly:

1. Lower the clustering candidate cap to 500 while retaining 1,000 for non-clustering recipes.
2. Optimize/reuse clustering structures across recompositions.
3. Recluster only a defined head/window while still ranking the full set by score.

Option 3 changes product semantics and requires a new decision. It must not be introduced silently.

## 11. Test plan and traceability

### 11.1 Unit tests

| Test | Covers |
|---|---|
| Candidate upsert/new-wins/order/origins | UX-R03 |
| Candidate delete and snapshot round-trip | UX-R08, UX-R10 |
| Cap and visible-first eviction | UX-R11 |
| Numeric/non-numeric newest scope ID | UX-R02, UX-R05 |
| `replace_ordered()` payload update and identity | UX-R06 |
| Version-1 cache migration | UX-R08 |
| `min_id` parameter construction | UX-R02 |

### 11.2 Integration tests

| Test | Covers |
|---|---|
| Old+new recomposition order and membership | AC-01 |
| Updated duplicate payload | AC-02 |
| Empty delta recomposition | AC-03 |
| Scope failure keeps current list/state | AC-04 |
| Soft hashtag/MLT failure | AC-05 |
| Older cursor unchanged | AC-06 |
| Cache restore then delta refresh | AC-07 |
| A/B arm recomposition and single scoring | AC-08 |
| Stream delete/edit updates candidates | AC-09, AC-10 |
| Superseded refresh ignored | AC-11 |
| Version-1 bootstrap refresh | AC-12 |
| Held peek/window emission invalidation | UX-R12 |
| Viewer-filter change over retained candidates | UX-R04 |
| Protected old visible posts survive ranking cuts; hard filter rejection still removes | AC-13, UX-R13 |
| Guard accepts only audited recomposition protection, never ordinary cooks | AC-13, UX-R12 |

### 11.3 UI tests

- Old list remains visible during refresh; spinner appears and always clears.
- No full-list clear/rebuild blink.
- Existing row view state survives when the same `StatusItem` is reused.
- Changed payload rebinds the row.
- Failure leaves the list usable and shows a non-destructive message.
- Narrow, large-text, dark, and high-contrast layouts are not regressed.

### 11.4 Audit tests

- Recompose record includes retained/delta/candidate counts.
- Replay reproduces order, scores, guard result, and paging facts.
- Tampered counts, missing candidate input, or invalid high-water mark fail validation.
- Existing page/peek/window records still replay.

### 11.5 Required suite commands

```sh
ruff check src/feedchef src/feedchef*.py

XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  meson test -C build 'feedchef*' -j1

XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  meson test -C build 'module boundary' 'file size rule' \
    'api boundary' 'ui strings' 'documentation' -j1
```

The aggregate Feed Chef run exceeds two minutes on the current environment; use a larger timeout or split it rather than treating the harness timeout as a test failure.

## 12. Rollout and rollback

### Rollout

1. Merge WP0–WP3 behind the normal branch review; no user-facing change yet.
2. Merge WP4–WP6 with tests and documentation in the same PR.
3. Verify with a real account: first load, several older pages, manual refresh, reopen from cache, refresh again.
4. Compare network request counts, refresh latency, row churn, and cache size against the baseline.
5. Enable for all users only after the performance gates and acceptance scenarios pass.

No new GSettings key is planned. The behavior is the correct default once merged.

### Rollback

- Revert the source/page recomposition path; first-page refresh remains available.
- Keep version-2 cache readers for one release so a downgrade does not make existing snapshots unreadable.
- If version-2 snapshots cannot be read by the downgraded build, clear only the Feed Chef post-cache directory on rollback; recipes and audit logs are separate.
- Do not delete candidate data as part of ordinary rollback unless privacy policy requires it.

## 13. Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| “All posts” is interpreted differently by product and engineering | Wrong cache scope and acceptance tests | Resolve D1/D6 at H0; encode the decision in UX-R01 and AC-01. |
| Candidate pool grows without bound | Memory/disk/latency growth | Explicit cap, visible-first eviction, metrics, and D4 clustering gate. |
| Wrong high-water mark skips posts | Permanent missing posts | Track wrapper IDs from scope only; test boosts and numeric IDs. |
| Refresh moves older cursor | Older pages skipped or repeated | Preserve cursor/has_more; AC-06. |
| Diversity counts double-count retained posts | New posts unfairly dropped | Reset counts for full recomposition; test multi-page sessions. |
| Stale payload reused | Wrong counts/content in rows | Update reused `StatusItem` in place; AC-02. |
| Failed refresh erases current list | Core UX regression | Non-destructive error path; AC-04. |
| Concurrent refresh/A/B trials collapse | Invalid experiment | Concurrent-refresh test; reserve trials if needed. |
| Cache migration loses candidates | First refresh still drops old posts | Version-1 bootstrap merges full newest page with retained visible posts. |
| Audit replay cannot reproduce union | Transparency regression | Record exact combined input and replay through the same recomposition path. |
| Clustering latency at 1,000 | Slow refresh | D4 cap/optimization decision and benchmark gate. |
| Cached engagement counts are old | Ranking uses stale popularity | Accepted under “old cached + new”; document or add a later metadata-refresh strategy. |

## 14. Milestones and dependencies

```text
H0 decisions/baseline
    ├── S1 candidate pool
    ├── S2 newer-than ingestion
    └── after S1 + S2:
            S3 recomposition engine
                │
                ▼
            S4 source/page integration
                │
                ├── S5 model + cache v2
                └── S6 audit/replay
                │
                ▼
            S7 tests/performance/docs
                │
                ▼
            release gate
```

Human checkpoints:

- **CP1 after H0:** candidate semantics, triggers, cap, and clustering policy approved.
- **CP2 after S3:** production recompose matches E2 and benchmark gates.
- **CP3 after S4/S5:** manual UX and cache migration accepted.
- **CP4 after S7:** full suite, audit replay, documentation, and performance evidence accepted.

## 15. Definition of done

- [ ] D1–D7 are resolved and recorded.
- [ ] Current refresh no longer clears the model or performs an unscoped first-page cook.
- [ ] Newer scope and hashtag requests use `min_id`; MLT is rerun and deduplicated.
- [ ] Retained and new candidates are ranked by the complete existing funnel.
- [ ] Older cursor and `has_more` survive refresh.
- [ ] Diversity counts are recomputed once over the combined set.
- [ ] Old visible posts are protected from ranking-stage cuts, with hard filters still authoritative.
- [ ] Reused rows keep identity and receive updated payloads.
- [ ] Failed/cancelled refresh leaves list and cache intact.
- [ ] Cache v2 round-trips candidates and migrates v1 safely.
- [ ] A/B experiments record one trial per accepted refresh.
- [ ] Audit replay reproduces recomposition.
- [ ] Performance gates pass, including an explicit clustering policy.
- [ ] All Feed Chef, boundary, UI-string, documentation, and audit tests pass.
- [ ] ADR, manual/help, translations, and `Docs/README.md` are updated where required.
- [ ] Progress and change history in this plan are updated.

## 16. Progress

| Slice | Status | Notes |
|---|---|---|
| H0 decisions and baseline | decisions approved; baseline collected | E1–E8 completed; D1–D7 resolved, including protected-visible semantics |
| S1 candidate pool | implemented; reviewed | Pure pool + 76 checks landed and registered in the integration |
| S2 newer-than ingestion | implemented; reviewed | `min_id` bridge/engine building blocks and wire tests landed; full Feed Chef suite reported green |
| S3 recomposition engine | implemented; reviewed | Delta gather + protected full-funnel rerank landed; async cancellation/deadline hardening added; 33 Feed Chef/boundary tests green |
| S4 source/page integration | implemented; reviewed | CandidatePool + transactional source/page refresh landed; first-cook mark and window ingestion fixed; 31 Feed Chef tests green; modules/test registered |
| S5 model/cache v2 | implemented; reviewed | Candidate-aware restore, quiet stale recompose, fixed committed cap, O(1) signature and coherent worker snapshot landed; visible-over-cap ordering and replay pool/model races fixed |
| S6 audit/replay | implemented; reviewed | Protected heat/D4-partial evaluation, secret redaction, deterministic committed/reconciliation/eviction validation and shipped-CLI tamper cases landed; audit self-test 264 checks |
| S7 tests/performance/docs | Tech Lead re-review pending | UX docs/checklist, QA matrix, volumetry decision record and translations landed; N1–N24 pass independent runtime and integration QA; viewerstate 40 checks; full 186-test suite twice at 185 pass / 1 documented skip, Feed Chef 41/41 |

## 17. Change history

| Version | Date | Author | Change |
|---|---|---|---|
| 0.1 | 2026-11-29 | AI-assisted draft for the Babble maintainer | Initial plan, based on current-code inspection and E1–E8 probes. Includes blocking product decisions, architecture, work packages, cache migration, audit/replay, performance gates, tests, and rollout. |
| 0.2 | 2026-11-29 | AI-assisted draft for the Babble maintainer | Resolved D1–D7 from maintainer answers: all fetched candidates, manual/stale-cache triggers, 1,000 candidates/six hours, clustering cap 500, empty-delta recomposition, and protected old-visible semantics with hard filters still authoritative. |
| 0.3 | 2026-11-29 | AI-assisted draft for the Babble maintainer | Added approved in-memory overflow/no-visible-eviction policy and E9 real Mastodon volumetry evidence, including the six-hour TTL interaction and 500-target/1,000-upper-bound recommendation. |
| 0.4 | 2026-11-29 | AI-assisted draft for the Babble maintainer | Recorded implementation completion: candidate pool, min_id deltas, protected recomposition, source/page/cache integration, audit/replay/evaluation, UX docs, QA matrix, volumetry study and translations. The final headless full suite passed 175 tests with one documented skip; the feature is ready for repository handoff. |
| 0.5 | 2026-11-29 | AI-assisted review remediation | Added executable proof and WP1–WP7 for the PR #172 Tech Lead findings: fixed committed cap, visible-row admission, restore identity, concurrent/window reconciliation, complete delta paging, cancellation/deadlines, recipe/window transactions, cache-cost reduction, audit redaction/integrity, translation/boundary fixes and volumetry-harness removal. Independent QA and final full-suite counts pending. |
| 0.6 | 2026-11-29 | Independent QA A/B | QA A verified WP1–WP5, found and closed the at-cap replay race, and re-ran its probes/regressions. QA B verified WP6–WP7 with 11/11 targeted tests and 264/264 audit self-test checks. All reviewed findings are closed; final aggregate full-suite verification pending. |
| 0.7 | 2026-11-29 | Final verification | The documented headless-mutter full suite passed **181 tests with 1 documented skip**, including **37/37 Feed Chef tests**. Static, documentation, UI-string, translation and boundary gates pass. The feature and review remediation are ready for maintainer approval. |
| 0.8 | 2026-11-30 | Post-stack rebase and independent QA | Rebased onto `1317aec`, preserved the merged review stack and closed N1–N12. Final catalogues are 2390/0/0, audit self-test 264/264, N12 10/10 mutter + 5/5 Xvfb, and the full suite twice at 184 passed / 1 documented skip (40/40 Feed Chef). |
| 0.9 | 2026-11-30 | Independent Tech Lead review | REQUEST CHANGES: reproduced N13–N19 in live refresh paths. The v0.8 counts are the accepted pre-follow-up baseline; fixes and fresh QA/Tech Lead review are required before merge. |
| 0.10 | 2026-11-30 | Follow-up implementation and runtime QA | N13–N19 are fixed and independently green, including live-ingest identity, window supersession, first-page hashtag resume, original-cancel MLT binding, absent-edit precedence, translation retention and quiet automatic failure. Final integration/full-suite QA and Tech Lead re-review are pending. |
| 0.11 | 2026-11-30 | Final independent QA | N1–N19 pass; viewerstate 5/5 and refresh UI 5/5 under mutter; audit 264/264; catalogues 2390/0/0; full 186-test suite twice at 185 passed / 1 documented skip, including 41/41 Feed Chef. Tech Lead re-review is pending. |
| 0.12 | 2026-11-30 | Independent Tech Lead re-review | REQUEST CHANGES: accepted N14–N19 and the five tested N13 paths, reproduced N20–N22 in held/queued stream, carousel-edit and cache-reopen paths, and assigned WP13. |
| 0.13 | 2026-11-30 | AI-assisted WP13 implementation | N20–N22 fixes landed: deferred stream canonicalization, carousel rebinding, and cache-persisted/signed hashtag marks with atomic restore. Original probes are reported green; independent QA/full-suite/Tech Lead re-review are pending. |
| 0.14 | 2026-11-30 | Independent runtime QA | N20–N22 PASS; viewerstate 34/34 on mutter and Xvfb, all original re-review probes green, N1–N19/audit/static gates remain green. Final integration/full-suite QA and Tech Lead re-review are pending. |
| 0.15 | 2026-11-30 | Final independent QA | N1–N22 pass; viewerstate 5/5 at 34 checks and refresh UI 5/5 at 74; audit 264/264; catalogues 2390/0/0; full 186-test suite twice at 185 passed / 1 documented skip, including 41/41 Feed Chef. Tech Lead re-review is pending. |
| 0.16 | 2026-11-30 | Independent Tech Lead review | REQUEST CHANGES: accepted N20–N22, reproduced N23 deferred-visible protection at the cap, and recorded N24 duplicate-inner carousel as an unconfirmed candidate requiring executable reproduction. Assigned WP14. |
| 0.17 | 2026-11-30 | AI-assisted WP14 implementation | N23 deferred-visible protection fixed; N24 reproduced and fixed by binding every duplicate-inner carousel card in order. Original probes are reported green; viewerstate is 40 checks. Independent QA/full-suite/Tech Lead re-review are pending. |
| 0.18 | 2026-11-30 | Final independent QA | N1–N24 pass; viewerstate 5/5 at 40 checks and refresh UI 5/5 at 74; audit 264/264; catalogues 2390/0/0; full 186-test suite twice at 185 passed / 1 documented skip, including 41/41 Feed Chef. Tech Lead re-review is pending. |
| 1.0 | 2026-11-30 | Independent Tech Lead approval | APPROVE after WP14: N1–N24 and every release gate verified; viewerstate 40 checks, audit 264/264, catalogues 2390/0/0, and full suite twice at 185 OK / 0 FAIL / 1 documented skip with 41/41 Feed Chef. |
