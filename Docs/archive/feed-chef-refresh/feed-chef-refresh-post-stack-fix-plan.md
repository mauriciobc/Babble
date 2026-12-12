# Feed Chef PR #172 — post-stack rebase and remediation plan

| | |
|---|---|
| **Title** | Feed Chef refresh — post-stack rebase, proven runtime fixes and integration cleanup |
| **Identifier / version** | `BABBLE-PLN-FC-REFRESH-POSTSTACK-001` — v1.0 — approved |
| **Date** | 2026-11-30 |
| **Author** | AI-assisted verification and remediation plan for the Babble maintainer |
| **Approved by** | Independent Tech Lead re-review, 2026-11-30; PR #172 is the approval record |
| **Software baseline** | `feedchef-refresh-recomposition` rebased onto merged `main` `1317aec`; feature commits `54bd428` and `574d5f8`; duplicate `bffe596` dropped |
| **References** | [PR #172](https://github.com/mauriciobc/Babble/pull/172), [review remediation plan](feed-chef-refresh-review-fix-plan.md), [test plan](feed-chef-refresh-test-plan.md), [ADR](../feed-chef-adr.md), PRs #167–#171, `CLAUDE.md`, `AGENTS.md` |
| **Scope** | Strict recipe persistence, shown-new counting, early cancellation, mutation-journal integrity, boost/original edit fan-out, live-ingest payload identity, time-window supersession, hashtag paging/resume, MLT deadline propagation, engine-package persistence import, audit verifier integrity, translation regeneration, test split and final size/boundary gates. |
| **Purpose** | Land #172 on the merged review stack without duplicate implementations, then fix only defects demonstrated by executable probes. |

## 1. Rebase result and preserved decisions

The rebase replayed `6b1ce56` and `ddb6081` onto `1317aec` and skipped `bffe596`.

Proof that the isolation commit is redundant:

- `src/test-state-isolation.py` is byte-identical between `bffe596` and stack commit `8b4c3c8`.
- Every `src/meson.build` addition and the `test-feedchef-steps.py` hunk are already in `8b4c3c8`.
- The only difference is the `CLAUDE.md` test-name line; resolving `bffe596` would delete the stack's `feedchef audit privacy` entry.

Conflict decisions applied:

- #172 keeps the superset bridge (`_abandon`, sliced waits, cancellable, timeout and `min_id`).
- #172 keeps its `pantry.budgeted`/`CancelAfter`; the stack's duplicate `stages._budgeted` is removed.
- #172 keeps its window-epoch/source/controller pair; `active_tag()` is restored from the stack for `feedchefexperiment.py`.
- The stack's strict storage reader is the base; `update_recipe_focus` must be rebuilt on it.
- The stack's catalogues are the base; #172 refresh strings must be restored during regeneration.
- `stages.py` is 742 lines and `bench/feedchefaudit/evaluate.py` 789 lines after the recommended resolution.
- `src/test-feedchef-pipeline.py` became 906 lines because both bridge regression blocks were retained; it needs a scenario split.

## 2. Proof standard

A finding is accepted only with an executable reproduction or generated-artifact check on the pre-fix tree. No code-reading concern is labeled confirmed without a failing probe.

| ID | Finding | Verdict | Proof and observed result |
|---|---|---|---|
| N1 | `update_recipe_focus` uses the lenient reader and skips validation | Confirmed | A raw recipes file containing one valid recipe, one invalid recipe and one item without id was rewritten with only the valid recipe; no corrupt backup. A blank name was written unchanged, while `update_recipe` sanitized it. |
| N2 | Completion count uses fetched candidates, not shown posts | Confirmed | Real engine/controller: 40 fetched, 5 blocked, 35 shown; UI announced `40 new posts`. |
| N3 | A pre-cancelled refresh still starts work | Confirmed | Preset cancel + captured executor: refresh issued a More Like This search; the equivalent cook issued no fetch. Direct `recompose` called `stages.begin` once under preset cancel. |
| N4 | Journal silently drops old mutations past 512 | Confirmed | Held refresh + delete + edit + 600 inserts: journal held seq 91–602; delete/edit vanished; stale post resurrected; `reconciliation={}`. |
| N5 | Boost + original edit/translation still diverges | Confirmed | Fresh cook, restore and held-refresh probes all produced two rows for one post; one `status.update` edited one row, left the other stale with its old translation, while the pool held both edits. |
| N6 | Hashtag gaps still fetch one page | Confirmed | 100-post scope and hashtag gaps: scope made 3 calls and fetched 100; each hashtag made 1 call and missed 60 ids. |
| N7 | Engine package still imports `postcache` | Confirmed | AST/direct import probe: `src/feedchef/refresh.py:41`; importing `engine` loads `src.postcache` transitively. |
| N8 | Translation/size integration is incomplete after rebase | Confirmed | Stack catalogues contain the builder description, but #172 refresh strings require regeneration; `test-feedchef-pipeline.py` is 906 lines. |
| N9 | The rebase dropped the trends-fetch shutdown cancellation hook | Confirmed | The split bridge lifecycle test blocks `fetch_trends`, calls `engine.shutdown()`, and does not release within its 8-second drive window; the check fails with the `99.00s` sentinel (test duration 9.80s). `origin/main` passes `cancelled=shutting_down`, while the rebased bridge omitted it. |
| N10 | The full audit CLI self-test rejects valid recomposition records after the rebase | Confirmed | `BABBLE_SRCDIR=$PWD/src python3 bench/feedchef_audit.py self-test` exits 1 with failures for structural consistency, untouched/protected/D4/real/reconciled evaluation and shipped `evaluate`; validation text includes `account.id is not env.self_id`. The smaller registered audit test's 44 checks do not cover this. |
| N11 | Hashtag page-cap/deadline truncation records but cannot resume | Confirmed | Independent QA with a 1,000-post hashtag and quiet scope: pull 1 fetches 1–800 and sets `hashtag_truncated=1`; pull 2 starts from the same scope mark, refetches 1–800, and still misses 801–1000. |
| N12 | The shown-count UI regression is Xvfb-sensitive | Confirmed test defect | Independent QA runs `feedchef refresh ui` under Xvfb 1280×1024: 72 ok / 1 fail. The viewport is at 35 px, so the product correctly emits the `35 new posts` toast, but the new assertion accepts only an announcement. The same test passes 73/73 under mutter. |
| N13 | Live ingest leaves rows and candidate pool with different payload objects, so the first refresh reverts viewer state | Confirmed blocker | Tech Lead page probe: after a fresh cook, `row.raw is pool payload` is false; after favourite + translation and one refresh, the same row reports `favourited=False`, count 0 and no translation. Stream insert then refresh repeats the loss. |
| N14 | A superseding refresh cancels the filling time-window fetcher | Confirmed | Tech Lead double-refresh probe: first page starts a window; two `page.refresh()` calls produce one `engine.cancel()`, and the window fetch is cancelled instead of kept/restarted. |
| N15 | First-page hashtag failure/timeout loses the starting resume point and can skip the gap after scope advances | Confirmed | Real engine/source probes: pull 1 fails the tag with scope mark 200 and returns `hashtag_marks={}`; pull 2 asks the tag from 200 and never fetches ids 1–199. |
| N16 | Refresh More Like This bypasses the transport-level pantry deadline | Confirmed | Tech Lead probe: refresh returns at 0.50s, but `search_statuses` receives `timeout=None` and returns later at 2.00s in its own thread. |
| N17 | A stream edit of a post absent from the pool is not journaled during a refresh | Confirmed | Held-refresh source probe: off-screen edit reports `changed=False`; the worker's stale fetched payload is committed. |
| N18 | An equal-text newer payload clears a translation on refresh | Confirmed | Tech Lead model probe: same row, translation kept false after count-only payload change; explicit text-aware binding keeps it, while changed text still clears it. |
| N19 | Automatic stale-cache recomposition failure shows an unsolicited toast | Confirmed path defect | `RefreshController.failed()` never checks `_automatic`; the UX checklist's automatic row requires no message. A page-level failure probe/regression is required with the fix. |
| N20 | Held/queued stream inserts land as copies instead of canonical pool payloads | Confirmed blocker | Tech Lead page probes: first-page/reply-filter held stream row is a distinct lifted `Status`; the pool does not see the favourite, and the next refresh resets it to `favourited=False`, count 0. |
| N21 | A carousel card after a live boosted-post edit is not bound to the pool wrapper's inner payload | Confirmed | Tech Lead page probe: edited card content matches the pool but `card is pool inner` is false; after refresh the card is replaced and favourite/count are lost. |
| N22 | Hashtag resume marks are not persisted in the cache snapshot | Confirmed | Tech Lead probe: snapshot has no `hashtag_marks`; restore yields `{}` with scope mark 200, so a first-page-failure gap can be skipped after reopen. |
| N23 | A deferred stream row is not added to the source's visible set when it lands | Confirmed | Tech Lead page probes: queued/held row is visible but absent from `source.visible_ids`; at the 1,000-candidate cap, a subsequent stream insert evicts its candidate. |
| N24 | Duplicate-inner carousel cards leave one card stale after an edit | Confirmed | WP14 probe with two wrappers of one inner post: pre-fix canonical checks `[True, False, True, True]`, engaged second card loses favourite/identity after refresh; post-fix all four are true and the second card keeps engagement/translation. |

## 3. Work packages

### WP1 — Strict raw recipe persistence

**Finding:** N1.

**Tasks**

1. Keep the stack's `_read_raw()` behavior: unreadable roots raise; unknown or unparseable sibling items are preserved verbatim.
2. Route `save_recipe`, `update_recipe` and `delete_recipe` through the raw reader, not `load_recipes()`.
3. Implement `update_recipe_focus` on raw items:
   - find the target by raw `id`;
   - return `None` when absent;
   - parse only the target and raise when it cannot be read;
   - apply only the four focus fields;
   - run `validate_for_save`;
   - replace only that raw item and write every sibling back unchanged.
4. Keep the focus update under the account lock; no whole-file rewrite from parsed recipes.

**Acceptance**

- Invalid/no-id siblings survive a focus update byte-for-value; no `.corrupt-*` file is created.
- A blank target name is sanitized by validation.
- An invalid target raises and writes nothing.
- A concurrent rename/blocklist edit survives; deletion still returns `None`.

### WP2 — Count new posts that are actually shown

**Finding:** N2.

**Tasks**

1. Keep `delta.new` as the historical fetched-candidate count used by audit/benchmark.
2. Track the exact set of ids counted as new while merging deltas.
3. After ranking, compute `new_shown = len(new_ids ∩ ids(result.items))` and add it to the accepted deltas.
4. `RefreshController._apply` uses `new_shown`, falling back to `new` only for old/fake results that do not carry it.
5. Audit validation accepts the new non-negative integer; replay derives or preserves it consistently.

**Acceptance**

- 40 fetched / 5 filtered / 35 shown announces `35 new posts`.
- A retained hidden post resurfacing with `delta.new == 0` still says `No new posts`.
- A genuine new post filtered out is not counted; a genuine new post shown is counted once.

### WP3 — Early cancel before refresh work

**Finding:** N3.

**Tasks**

1. Mirror the cook guard at the top of `refresh_candidates.run`.
2. Check `cancel.is_set()` at `recompose` entry before `stages.begin`, thread-pool creation or More Like This.
3. Keep the existing mid-flight cancellation/deadline behavior.

**Acceptance**

- Preset cancel issues no scope/hashtag/MLT request and calls no stage.
- A cancel after queueing but before `run()` starts issues no work.
- Mid-flight cancel still ends promptly and commits nothing.

### WP4 — No silent journal loss

**Finding:** N4.

**Tasks**

1. Never trim an entry with `seq >` the active refresh's `journal_seq`.
2. Compact only entries no in-flight refresh can need.
3. Add a gap check before commit. If a gap is ever detected, refuse the stale worker result, keep the live pool/list and request a retry instead of committing an unreconciled snapshot.
4. Record an explicit reconciliation overflow/error if a hard memory bound is ever imposed; never drop a prefix silently.
5. Keep delete tombstones and last-edit precedence for the whole transaction.

**Acceptance**

- Held refresh + delete + edit + 600 inserts commits all three changes; no stale resurrection.
- Journal sequence coverage has no gap; reconciliation names delete/edit/insert.
- A second empty refresh preserves the committed state.
- If a future hard cap is exceeded, the refresh is refused visibly rather than losing mutations.

### WP5 — Every boost/original row follows the same edit

**Finding:** N5.

**Tasks**

1. Update every model row that matches an edited status, not only the first.
2. Update every matching item in refresh replay, not only the first.
3. After a source edit, bind each row to the canonical candidate payload for its wrapper id where possible; equal-but-distinct payloads must not reintroduce the restore divergence.
4. Invalidate translation on every row whose translated text changed.
5. Preserve existing boost-wrapper and original-row behavior; this fix must not silently deduplicate or reorder the list.

**Acceptance**

- `[boost(200, post(2)), post(2)]` + one edit updates both rows and both pool entries.
- Both old translations are invalidated; no stale row remains.
- Engage/translate after the edit, then empty refresh: engagement and translation survive.
- Held-refresh edit produces the same model/pool result as an ordinary stream edit.

### WP6 — Complete hashtag paging and remove engine persistence import

**Findings:** N6, N7.

**Tasks**

1. Factor the scope paging loop into a reusable bounded pager.
2. Run it per included hashtag with the same cancel/deadline, dedupe, no-progress and page-cap rules; a later soft failure preserves earlier pages.
3. Record hashtag page/truncation facts without changing the scope high-water mark.
4. Remove `from .. import postcache` from `src/feedchef/refresh.py`; inject the disk bound from the source/persistence layer.
5. Add a boundary rule that `src/feedchef/` does not import `postcache`.

**Acceptance**

- A 100-post hashtag gap makes three calls and retains all 100 ids.
- Deadline/cancel/page-cap truncation resumes without skipping.
- Scope behavior remains unchanged.
- AST boundary probe fails on a new direct `postcache` import; the real tree has none.

### WP7 — Regenerate catalogues and documentation from the merged tree

**Finding:** N8.

**Tasks**

1. Run `babble-pot` and `babble-update-po` from the rebased source.
2. Preserve all stack translations, including the First Load Window description.
3. Restore #172's refresh-string translations from the pre-rebase backup; no fuzzy or untranslated shipped entry.
4. Regenerate the pt-BR manual label table and update localization status claims to the real catalogue state.
5. Update the ADR, refresh plan, QA plan and PR description with the post-stack decisions.

**Acceptance**

- All four catalogues have zero fuzzy/untranslated entries.
- `msgfmt` loads the expected refresh and builder strings.
- The manual table matches the compiled catalogues.
- `documentation`, `ui strings` and all `po check` tests pass.

### WP8 — Split the merged pipeline test and hold the size limit

**Findings:** N8, N9.

**Tasks**

1. Move the stack's bridge lifecycle regression block from `src/test-feedchef-pipeline.py` into a standalone `src/test-feedchef-bridge-review.py`.
2. Restore the stack's `cancelled=shutting_down` hook on `fetch_trends`; the #172 bridge rewrite must not lose shutdown cancellation.
3. Register the new test and list it in `CLAUDE.md`.
4. Keep `src/test-feedchef-pipeline.py` under 800 lines.
5. Re-measure `src/feedchef/stages.py` and `bench/feedchefaudit/evaluate.py` after all edits. If either crosses 800, use the identified seams (`pantryfetch.py` / `validators.py`) rather than an exception.

**Acceptance**

- Every changed module/test is at or under 800 lines or already declared.
- Both bridge regression blocks still run and pass; shutdown releases a blocked trends wait promptly.
- `file size rule`, `module boundary`, Ruff and the full suite pass.

### WP9 — Restore full audit self-test integrity

**Finding:** N10.

**Tasks**

1. Reproduce the full shipped CLI self-test and identify the first record/verifier mismatch.
2. Preserve the merged stack's account identity, audit-history and verifier rules while keeping #172's recomposition record facts.
3. Make valid ordinary, overflow, protected-heat, D4-partial, real and reconciled recomposition records pass structure, consistency, replay and evaluation.
4. Keep every tamper refusal; do not weaken validation or change `delta.new`/`new_shown` semantics to make the fixture pass.

**Acceptance**

- `BABBLE_SRCDIR=$PWD/src python3 bench/feedchef_audit.py self-test` exits 0 with all 264 checks passing.
- The shipped `replay` and `evaluate` commands accept the original valid records and refuse the existing coherent tamper cases.
- `feedchef audit`, refresh regressions, Ruff and file-size remain green.

### WP10 — Close independent runtime QA residuals

**Findings:** N11, N12.

**Tasks**

1. Carry a per-included-hashtag resume mark through the engine result and source state; use it as that tag's next `min_id` without moving the scope high-water mark.
2. Keep marks monotonic, retain them on soft failure/deadline/page-cap truncation, and never commit them on cancellation or a failed refresh.
3. Add a two-pull regression where a quiet scope and a hashtag past the page cap resume at id 801 and retain all 1,000 ids.
4. Make the shown-count UI assertion honor the actual reader position: reset to the top for the announcement case or assert the scrolled-reader toast when appropriate.

**Acceptance**

- Two consecutive real-engine pulls cover hashtag ids 1–1000 with no refetch loop and no gap; the scope mark is unchanged.
- A cancelled/failed refresh leaves the prior per-tag marks untouched.
- `feedchef refresh ui` passes under both Xvfb 1280×1024 and headless mutter with the correct announcement/toast surface.
- Existing N1–N10 regressions, file-size, Ruff and the full audit self-test remain green.

### WP11 — Close Tech Lead live-refresh correctness findings

**Findings:** N13–N17.

**Tasks**

1. Lift once at every live ingest boundary (fresh cook, older page, stream insert, peek merge and refresh result), or bind every affected row/carousel card to the canonical pool payload before viewer state can diverge.
2. Preserve the filling time-window fetcher when a refresh supersedes another refresh; close/cancel paths that are not recomposition must retain their current behavior.
3. Represent each included hashtag's starting resume point explicitly, including "no mark yet", so a first-page failure/timeout followed by scope advancement cannot skip the tag gap.
4. Propagate the remaining pantry timeout through the refresh MLT wrapper to the bridge/cancellable; a superseded or expired search must not continue with the 60-second default.
5. Journal an edit even when no current candidate matches, at least while a recomposition is open, so replay can correct a stale fetched payload.
6. Add executable regressions for every path and keep the fixed cap, protected rows, precedence and cancellation semantics unchanged.

**Acceptance**

- Fresh cook, older page, stream insert, peek merge and carousel card: favourite/bookmark/boost/translate, then empty refresh; every viewer-state field survives and rows share canonical payload identity.
- Two overlapping refreshes with a live filling window: the fetcher remains live or is re-armed; the held emission still commits atomically.
- First-page hashtag failure and timeout with a successful scope delta: the next pull still asks from the tag's original starting point and fetches the whole gap.
- Refresh MLT receives a finite remaining timeout and ends at the pantry deadline; supersession leaves no search request running.
- An edit of a post absent from the pool during a held refresh updates the fetched union and audit reconciliation.
- Existing N1–N12 regressions, audit self-test, Ruff and file-size remain green.

### WP12 — Close Tech Lead feedback and translation findings

**Findings:** N18, N19.

**Tasks**

1. Make `_reuse_row` preserve a translation when the shown body/warning text is unchanged, while clearing it when that text changes.
2. Make automatic stale-cache failure follow the UX checklist's no-message row, without hiding a manual-refresh failure or leaving the page in a stale loading state.
3. Add count-only translation and automatic-failure page regressions.

**Acceptance**

- A count-only newer payload keeps the same row and translation; a body/warning change clears it.
- Automatic stale-cache failure emits no unsolicited announcement/toast; manual failure still offers `Could not refresh this recipe` and `_Try Again`.
- Both behaviors pass under mutter and Xvfb where display-dependent.

### WP13 — Close final live-ingest and cache-resume edges

**Findings:** N20–N22.

**Tasks**

1. Canonicalize every stream status at the actual `_insert_streamed` landing boundary, including first-page holds and reply-filter queues, so landed rows use the candidate pool's payload.
2. Rebind carousel wrappers and cards to the canonical pool wrapper/`reblog` after a live edit without changing order or row identity.
3. Persist `hashtag_marks`, including explicit `None`, in candidate snapshot state; restore atomically with backward-compatible defaults and strict validation; include marks in the cache signature.
4. Add held/queue, carousel-edit, cache round-trip, mark-only save, malformed-mark and reopen-resume regressions.

**Acceptance**

- First-page-held and reply-filter-queued stream rows share pool identity and preserve favourite/bookmark/boost/translation through an empty refresh.
- A carousel card edited live remains the pool wrapper's inner object; engagement/translation survives refresh and the carousel row/order remain stable.
- A cache round trip preserves both `None` and textual hashtag marks; a mark-only change schedules a save; malformed marks change nothing; reopen resumes the tag from its stored starting point.
- N1–N21 regressions, audit self-test, Ruff, file-size and boundaries remain green.

### WP14 — Close deferred-visible protection and duplicate-inner carousel binding

**Findings:** N23, N24.

**Tasks**

1. Update the source's visible set at the final deferred-stream landing boundary, before any later candidate trim.
2. Add first-page-hold and reply-filter-queue regressions proving the landed id is visible to the source and remains a candidate when a later stream insert hits the 1,000 cap.
3. Reproduce and fix the two-wrapper/one-inner carousel edit by binding every matching card without reordering/deduplicating.

**Acceptance**

- Held/queued landed ids appear in `source.visible_ids` and survive an at-cap subsequent insert.
- Immediate inserts, viewer-state identity and cache scheduling remain green.
- N24 has a red-to-green duplicate-inner regression; every card stays canonical and keeps its own viewer state without reorder/dedupe.
- N1–N24 regressions, audit, Ruff, size and boundaries remain green.

## 4. Execution order and ownership

1. **Rebase:** complete; duplicate isolation commit dropped; stack implementations preserved.
2. **Dev Runtime:** WP1–WP6, WP10–WP14 and the WP8 bridge-shutdown fix. Owns runtime/cache modules and runtime tests; does not edit catalogues, docs, `CLAUDE.md`, `src/meson.build` or the pipeline test.
3. **Dev Integration:** WP7–WP8. Owns catalogues, docs, `CLAUDE.md`, `src/meson.build`, pipeline/bridge test split and boundary test updates; does not edit runtime modules.
4. **Dev Audit:** WP9. Owns the audit verifier/fixtures and coordinates any production record hunk with the runtime owner.
5. **QA Runtime:** independently reruns N1–N7 and N11–N24 probes and targeted runtime tests.
6. **QA Integration:** independently verifies N8–N10 and N12–N24, catalogues, docs, size, boundaries, the full audit self-test and the full suite.
7. **Tech Lead review:** compares the final diff against this plan and the original review findings; any residual returns to the owning dev agent.

### 4.1 Implementation status (2026-11-30)

**Runtime (WP1–WP6, and the WP8 shutdown hook): implemented; reported complete by the runtime agent.**

- WP1 strict raw persistence, WP2 the shown-new count, WP3 the early cancel, WP4 the journal suffix and gap check, WP5 the boost/original fan-out and WP6 the shared hashtag pager with the injected disk bound are in the runtime diff: `src/feedchef/{engine,refresh,storage}.py`, `src/feedchefbridge.py`, `src/feedchefpages.py`, `src/feedchefrefreshctl.py`, `src/feedchefrefreshjournal.py`, `src/feedchefrefreshsource.py` and `src/timelinedata.py`, with their tests. N9's `cancelled=shutting_down` hook is back on `fetch_trends`.
- N1–N7 now have executable regressions in `src/test-feedchef-refresh-regressions.py` (`feedchef refresh regressions`, 799 lines, registered with `test_env`, timeout 120). The engine package imports no `postcache`; `src/feedchef/stages.py` is 742 lines and `bench/feedchefaudit/evaluate.py` 789, both still under 800.

**Integration (WP7–WP8): implemented in this pass.**

- WP7: `babble-pot` and `babble-update-po` were regenerated from the final source. The template adds exactly the three refresh strings; the pre-rebase translations were restored from `backup/feedchef-refresh-pre-stack-rebase` with `msgmerge --compendium`, and the wrong fuzzy suggestions msgmerge offered were rejected rather than unfuzzied in place. Measured with `msgfmt --statistics` on 2026-11-30: 2390 translated, 0 fuzzy, 0 untranslated in each of `de`, `es`, `fr` and `pt_BR`; the First Load Window description translation is intact. The pt-BR manual label table was regenerated, and `Docs/localization.md`, `Docs/pt_BR/localization.md` and `po/README.md` carry the measured counts.
- WP8: `src/test-feedchef-pipeline.py` is 731 lines; the stack lifecycle block is `src/test-feedchef-bridge-review.py` (229) and both are registered with `fatal_test_env`. R14 (`src/feedchef/` imports no `postcache`) was added with synthetic-failure self-checks; it failed on the pre-fix `refresh.py:41` import and passes on the current tree. `CLAUDE.md` lists `feedchef bridge review` and `feedchef refresh regressions`; `feedchef audit privacy` is preserved.

**Audit (WP9): implemented and independently re-run by the audit agent.** N10 was a fixture identity error, not a verifier or production-record defect: three pre-stack fixtures used an account-key suffix different from `env.self_id`, so the stack's correct consistency check short-circuited evaluation. The fixtures now build engines with the same `<instance>#<self_id>` identity as the bridge. The full shipped self-test is green at **264/264**, including valid recompositions and every tamper refusal; no verifier check was weakened.

**Rebase regression repair: implemented and verified.** The four pre-existing failures are closed: Undo and recipe switching use must-exist updates; held window emissions restore the stack's epoch-aware `live()` check; imported pins use the stack's account-scoped `pin_entry`; report icons fall back to Babble's bundled chef icon under a stripped theme; and decision logs/tests pass the mandatory account key. Red proofs were captured on detached `574d5f8`; the four current tests pass 74/99/58/40 checks respectively, with related refresh, audit, window, timeline, boundary and isolation suites green.

**WP10: N11 implemented and independently verified; N12 product behavior verified but its test remains flaky.** The source now owns monotonic per-included-hashtag resume marks, passes a copy to the stateless engine, and commits marks only with an accepted recomposition; independent QA confirms a quiet-scope two-pull resumes at id 801 and retains all 1,000 posts, while cancel/failure/supersession preserve the prior mark and pool. For N12, the product always emits exactly one correct `35 new posts` message on the channel matching the position read when `_say_done` runs. The final test patch records that decision-time value before calling the original method and restores it in `finally`; it no longer re-reads the adjustment after the model swap. Independent runtime QA confirms 10/10 mutter and 5/5 Xvfb greens at 74 checks each, plus a negative control that forces the post-decision adjustment to zero.

**Independent integration QA (2026-11-30, pre-WP10): N8–N10 pass; full suite is blocked only by N12.** The run registered 185 tests and produced 183 OK / 1 FAIL / 1 documented skip twice; the sole failure was the N2 UI assertion. All four repaired tests, the 264-check audit self-test, catalogues, docs, size, boundaries and isolation passed. QA also regenerated the five catalogue files after finding stale source references/header dates; a final regeneration is required after WP10 changes source line numbers.

**Final independent runtime QA (2026-11-30): N1–N7 and N11 pass; N12's assertion remains flaky under mutter.** Xvfb passed 6/6; mutter passed 7/9, and all failures delivered the correct toast before the post-hoc position assertion failed. The full audit self-test remains 264/264 and static gates are green. The post-WP10 catalogue regeneration is complete.

**Final independent integration QA (2026-11-30, pre-final-N12-fix): N8–N11 pass.** The full 185-test suite produced **184 OK / 0 FAIL / 1 documented skip twice**. Repeated targeted mutter runs nevertheless exposed the N12 post-hoc position race (3/3 in that series), so the literal green runs are not accepted as stable until the decision-time assertion fix and rerun.

**Final independent integration QA (2026-11-30): PASS.** N12 passed 10/10 headless-mutter and 5/5 Xvfb runs at 74 checks each (1,110 `ok` lines, zero failures). N8–N11, the four repaired tests, the 264-check audit self-test and every static/integration gate passed. The full 185-test suite ran twice at **184 OK / 0 FAIL / 1 documented skip** (`streaming helpers`, secret service unavailable). QA changed no repository file.

**Tech Lead review (2026-11-30): REQUEST CHANGES.** The review accepted the rebase, preserved stack, N1–N12 evidence and static/full-suite results, but reproduced N13–N19 in the live refresh path. Those findings block merge; WP11/WP12 and fresh independent QA/Tech Lead review are required before gate 7.

**WP11/WP12 follow-up: implemented with red-to-green probes; independent verification pending.** Live ingest now canonicalizes pool/row payloads across cook, older page, stream, peek and carousel paths; recomposition cancellation preserves the filling window; every included hashtag keeps an explicit starting mark even when it is `None`; refresh and cook MLT bind the original cancel plus pantry deadline and pass a finite timeout; absent-target edits are journaled only when a recomposition can apply them; equal-text reuse preserves translation; and automatic stale-cache failure is quiet while manual failure keeps Try Again. A new `feedchef refresh viewerstate` entry point covers N13/N14/N19 and is registered; final catalogues remain 2390/0/0 with no translation changes. All original Tech Lead probes are reported green, including MLT supersession ending in 0.01s instead of surviving to its 3s deadline. The additional N17 precedence case is also implemented: every edit is retained for precedence, while reconciliation names it only after it touches a fetched/window/peek row or pool entry; an absent edit followed by a later stale window row now commits the edited payload and records the edit.

**Final independent runtime QA (2026-11-30): N13–N19 PASS.** The original Tech Lead probes and new regressions are green, including all five N17 precedence/audit cases, N13 viewerstate 19/19 on both displays, N14 window preservation, N15 first-page failure/timeout resume, N16 finite timeout plus old-cancel binding, N18 translation retention and N19 quiet automatic failure. N1–N12 remain green; audit is 264/264 and static gates pass.

**Final independent integration QA (2026-11-30): PASS.** N8–N19 and every static/integration gate pass. `feedchef refresh viewerstate` passed 5/5 mutter runs and `feedchef refresh ui` 5/5; the full 186-test suite ran twice at **185 OK / 0 FAIL / 1 documented skip**, including **41/41 Feed Chef tests**. Catalogues remain 2390/0/0 and QA changed no repository file. Tech Lead re-review is the remaining approval step.

**Final Tech Lead verdict (2026-11-30): APPROVE.** N23/N24 and all prior findings are independently verified; no blocker, major or minor finding remains. Gates 1–6 are met; gate 7 (commit and force-push with lease) is the remaining release step.

**WP14 follow-up: implemented with red-to-green evidence.** Deferred stream landing now calls `note_visible()` before any later trim. N24 was reproduced: two wrappers of one inner post left the second card stale; `bind_carousel_rows` now binds every wrapper/card in order without dedupe/reorder. Viewerstate has 40 checks, including at-cap deferred protection and duplicate-inner engagement/identity/translation.

**Final independent runtime QA (2026-11-30): N23–N24 PASS.** Product-path probes and viewerstate confirm deferred ids enter the visible set and survive an at-cap insert; both duplicate-inner cards stay canonical and the second keeps its own engagement/identity/translation. N1–N22 remain green; audit is 264/264 and static gates pass.

**Final independent integration QA (2026-11-30): PASS.** N8–N24 and all static/integration gates pass. Viewerstate passed 5/5 mutter runs at 40 checks and refresh UI 5/5 at 74; the full 186-test suite ran twice at **185 OK / 0 FAIL / 1 documented skip**, including **41/41 Feed Chef tests**. Tech Lead re-review is the remaining approval step.

**WP13 follow-up: implemented with red-to-green probes.** Stream statuses are canonicalized at the final `_insert_streamed` landing boundary, carousel wrappers/cards rebind to the pool wrapper's own `reblog` after edits, and hashtag marks (including `None`) are snapshot/restored atomically and included in the cache signature. Viewerstate now has 34 checks covering held/queue, carousel-edit, cache round-trip, mark-only save, malformed-state refusal and reopen resume.

**Final independent runtime QA (2026-11-30): N20–N22 PASS.** All original re-review probes are green; viewerstate passes 34/34 on mutter and Xvfb, N1–N19 remain green, audit is 264/264 and static gates pass.

**Final independent integration QA (2026-11-30): PASS.** N8–N22 and all static/integration gates pass. Viewerstate passed 5/5 mutter runs at 34 checks and refresh UI 5/5 at 74; the full 186-test suite ran twice at **185 OK / 0 FAIL / 1 documented skip**, including **41/41 Feed Chef tests**. A first attempt hit disclosed `/tmp` ENOSPC from stale test directories; after cleanup, both clean runs passed. Tech Lead re-review is the remaining approval step.

## 5. Required gates

1. Every N1–N24 proof is green on the fixed tree or superseded by a stronger registered regression.
2. No `bffe596` commit remains in the rebased history.
3. `active_tag()` exists and the experiment call path is intact.
4. No duplicate `_budgeted`, `_wait`, `update_recipe`, redaction or window-epoch implementation remains.
5. Full headless-mutter suite at 1280×1024 passes with only the documented secret-service skip; rerun after N13–N19 are fixed.
6. Ruff, `git diff --check`, file-size, module/API boundary, documentation, UI-string and all translation checks pass.
7. The final diff is committed on `feedchef-refresh-recomposition` and force-pushed with lease because the branch was rebased.

## 6. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Raw storage update drops unknown siblings | Preserve raw items; parse/mutate only the target; prove with invalid/no-id fixtures |
| Shown-new count diverges from audit history | Keep `delta.new`; add derived `new_shown`; test filtered and resurfaced cases |
| Journal grows during a very busy refresh | Never lose active suffix; compact after commit; fail visibly if a future hard bound is required |
| Boost/original rows diverge again | Update all matches and bind rows to canonical pool payloads; test fresh, restored and held-refresh paths |
| Hashtag paging duplicates scope work or cannot resume | Factor one pager; carry per-tag monotonic resume marks without moving the scope mark; prove a two-pull cap-resume case |
| UI feedback assertion depends on compositor geometry | Assert the surface required by the actual reader position, or reset the fixture to the top; run under Xvfb and mutter |
| Catalogue regeneration reintroduces fuzzy matches | Start from stack catalogues, restore known refresh translations, reject fuzzy/untranslated entries |
| Pipeline union exceeds size | Move the lifecycle block to its own test; keep both blocks registered |
| Merge keeps two implementations | Use the conflict map; grep for duplicate symbols; Tech Lead review against this plan |
| Audit verifier rejects valid merged records or accepts tampering | Run the full 264-check shipped CLI self-test, not only the smaller registered audit test; preserve every tamper refusal |
| Live rows diverge from pool payloads and revert viewer state | Lift/bind at every ingest boundary; prove favourite/boost/bookmark/translation survival for fresh, older, stream, peek and carousel paths |
| Refresh supersession or soft fetch failure silently loses work | Preserve the filling window, retain explicit hashtag start sentinels, propagate MLT timeout, and journal absent-target edits |
| Deferred stream/carousel paths bypass canonical identity or resume state is lost on reopen | Bind at the final insert/update boundary, rebind carousel inner payloads, and persist/validate/sign hashtag marks in cache state |

## 7. Change history

| Version | Date | Author | Change |
|---|---|---|---|
| 0.1 | 2026-11-29 | AI-assisted verification draft | Recorded the completed rebase, nine proven post-stack findings, WP1–WP8, ownership and release gates. |
| 0.2 | 2026-11-30 | AI-assisted verification | Recorded the implemented runtime and integration work (WP1–WP8, N9), the measured catalogue state (2390 translated, 0 fuzzy, 0 untranslated in each of the four), and the four pre-existing failures still under repair; no QA or full-suite success is claimed. |
| 0.3 | 2026-11-30 | AI-assisted verification | Added N10/WP9 after the full shipped audit self-test rejected valid recomposition records; assigned independent audit repair and made its 264-check green run a release gate. |
| 0.4 | 2026-11-30 | AI-assisted verification | Corrected three audit fixture account identities to match the merged stack's `env.self_id` rule; the full shipped self-test now passes 264/264 with every replay/evaluate tamper refusal intact. |
| 0.5 | 2026-11-30 | AI-assisted verification | Closed the four rebase-era UI/window failures with detached-HEAD red proofs: must-exist Undo/switch writes, epoch-aware held windows, account-scoped pins, bundled report-icon fallback, and account-keyed decision logs/tests. All targeted gates are green; full-suite QA is pending. |
| 0.6 | 2026-11-30 | Independent runtime QA | N1–N5 and N7 passed with executable probes. Added N11/N12 and WP10 for the reproduced hashtag page-cap resume gap and the Xvfb-only shown-count assertion; the current full-suite run is pre-residual-fix. |
| 0.7 | 2026-11-30 | Independent integration QA | N8–N10 passed. Two full-suite runs produced 183 OK / 1 FAIL / 1 documented skip, with only N12 failing; QA regenerated stale catalogue references and recorded the need for a final post-WP10 regeneration. |
| 0.8 | 2026-11-30 | AI-assisted implementation | WP10 added source-owned per-hashtag resume marks with accepted-commit/cancel/failure tests, plus deterministic top/scrolled shown-count UI cases. Targeted Xvfb/mutter, refresh-family, audit, Ruff and size gates are green; final independent QA and full-suite rerun are pending. |
| 0.9 | 2026-11-30 | Independent runtime QA | N1–N7 and N11 pass, including the real two-pull hashtag resume and cancel/failure/supersession controls. N12's product behavior is correct, but mutter resets the synthetic adjustment before the assertion re-reads it (2/9 failures); the test must capture the decision-time position. |
| 0.10 | 2026-11-30 | Independent integration QA | N8–N11 pass and the full suite produced 184 OK / 0 FAIL / 1 documented skip twice. Targeted mutter repeats still expose N12's post-hoc viewport assertion race, so final stability is not claimed until the decision-time test fix and rerun. |
| 0.11 | 2026-11-30 | AI-assisted implementation | N12's test now captures the viewport at `_say_done` decision time and restores the method in `finally`; dev verification reports 10/10 mutter and 5/5 Xvfb greens at 74 checks each. Independent final QA is pending. |
| 0.12 | 2026-11-30 | Independent runtime QA | N1–N7 and N11–N12 pass. N12 is stable at 10/10 mutter and 5/5 Xvfb runs (74 checks each), with a negative control; N10 remains 264/264 and static gates are green. Final integration/full-suite confirmation is pending. |
| 0.13 | 2026-11-30 | Independent integration QA | All gates pass: N12 10/10 mutter and 5/5 Xvfb; N8–N11 and static/integration checks green; full suite twice at 184 OK / 0 FAIL / 1 documented skip. Gates 1–6 are met; Tech Lead review and gate 7 remain. |
| 0.14 | 2026-11-30 | Independent Tech Lead review | REQUEST CHANGES: accepted the rebase and N1–N12 evidence, reproduced N13–N19 in live refresh paths, and assigned WP11/WP12 plus fresh QA/Tech Lead review before merge. |
| 0.15 | 2026-11-30 | AI-assisted implementation | WP11/WP12 fixed N13–N19 with original-probe red-to-green evidence and new viewer-state/transport/transaction/translation regressions. The refresh MLT helper now binds the original cancel and deadline; supersession ends the request in 0.01s. Independent QA and Tech Lead re-review are pending. |
| 0.16 | 2026-11-30 | AI-assisted implementation | Closed the N17 ordering edge: all edits participate in delete/edit/insert precedence, but reconciliation includes only edits that touched a fetched/window/peek row or pool entry. Added the absent-edit-then-later-stale-window regression; final independent QA is pending. |
| 0.17 | 2026-11-30 | Independent runtime QA | N13–N19 all PASS, including the final N17 precedence/audit split; N1–N12 remain green, audit 264/264 and static gates pass. Final integration/full-suite QA and Tech Lead re-review are pending. |
| 0.18 | 2026-11-30 | Independent integration QA | N8–N19 pass; viewerstate 5/5 and refresh UI 5/5 under mutter; full 186-test suite twice at 185 OK / 0 FAIL / 1 documented skip, including 41/41 Feed Chef. Tech Lead re-review remains. |
| 0.19 | 2026-11-30 | Independent Tech Lead re-review | REQUEST CHANGES: accepted N14–N19 and the five tested N13 paths, reproduced N20–N22 in held/queued stream, carousel-edit and cache-reopen paths, and assigned WP13 plus fresh QA/re-review. |
| 0.20 | 2026-11-30 | AI-assisted implementation | WP13 canonicalizes deferred stream landing, rebinds edited carousel cards, and persists/signs hashtag marks with strict atomic restore. Original re-review probes are reported green; independent QA, full-suite rerun and Tech Lead re-review are pending. |
| 0.21 | 2026-11-30 | Independent runtime QA | N20–N22 PASS; viewerstate 34/34 on mutter and Xvfb, original re-review probes green, N1–N19/audit/static gates remain green. Final integration/full-suite QA and Tech Lead re-review are pending. |
| 0.22 | 2026-11-30 | Independent integration QA | N8–N22 pass; viewerstate 5/5 at 34 checks and refresh UI 5/5 at 74; full 186-test suite twice at 185 OK / 0 FAIL / 1 documented skip, including 41/41 Feed Chef. A disclosed `/tmp` ENOSPC first attempt passed after stale-dir cleanup. Tech Lead re-review remains. |
| 0.23 | 2026-11-30 | Independent Tech Lead review | REQUEST CHANGES: accepted N20 payload/engagement, N21 edited-card and N22 cache persistence; reproduced N23 deferred-visible protection at the cap. N24 duplicate-inner carousel remains a code-reading candidate pending executable reproduction. Assigned WP14. |
| 0.24 | 2026-11-30 | AI-assisted WP14 implementation | N23 deferred landing now refreshes visible protection; N24 was reproduced and fixed by binding every duplicate-inner carousel card in order. Original probes are reported green; viewerstate is 40 checks. Independent QA/full-suite/Tech Lead re-review are pending. |
| 0.25 | 2026-11-30 | Independent runtime QA | N23–N24 PASS; product-path at-cap protection and duplicate-inner carousel probes green, viewerstate 40/40 on mutter/Xvfb, N1–N22/audit/static gates remain green. Final integration/full-suite QA and Tech Lead re-review are pending. |
| 0.26 | 2026-11-30 | Independent integration QA | N8–N24 pass; viewerstate 5/5 at 40 checks and refresh UI 5/5 at 74; full 186-test suite twice at 185 OK / 0 FAIL / 1 documented skip, including 41/41 Feed Chef. Tech Lead re-review remains. |
| 1.0 | 2026-11-30 | Independent Tech Lead approval | APPROVE: N23/N24 and N1–N22 independently reproduced, every release gate green, full suite twice at 186 tests / 185 OK / 0 FAIL / 1 documented skip with 41/41 Feed Chef. No blocker, major or minor finding remains. |
