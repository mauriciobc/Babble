# Feed Chef PR #172 — verified review remediation plan

| | |
|---|---|
| **Title** | Feed Chef refresh recomposition — verified remediation of PR #172 review findings |
| **Identifier / version** | `BABBLE-PLN-FC-REFRESH-REVIEW-001` — v1.0 — approved |
| **Date** | 2026-11-30 |
| **Author** | AI-assisted verification and remediation plan for the Babble maintainer |
| **Approved by** | Independent Tech Lead re-review, 2026-11-30; PR #172 and its follow-up commits are the approval record |
| **Software baseline** | `feedchef-refresh-recomposition` rebased onto merged `main` `1317aec`, with WP11–WP14 follow-up fixes |
| **References** | [PR #172](https://github.com/mauriciobc/Babble/pull/172), [refresh implementation plan](feed-chef-refresh-recomposition-plan.md), [refresh test plan](feed-chef-refresh-test-plan.md), [post-stack fix plan](feed-chef-refresh-post-stack-fix-plan.md), [Feed Chef ADR](../feed-chef-adr.md), PRs #166–#171, `CLAUDE.md`, `AGENTS.md` |
| **Scope** | Only defects demonstrated on the baseline: candidate retention, visible-row integrity, restore identity, concurrent updates, paging, cancellation, recipe/window transactions, cache cost, audit integrity, translations, UX feedback, module boundaries, tests and housekeeping. |
| **Purpose** | Turn the Tech Lead findings into an evidence-led implementation plan. No finding is accepted from code reading alone; each accepted item has an executable reproduction or generated-artifact check and a regression gate. |

## 1. Proof standard and baseline

The current suite is green while the defects below reproduce. Therefore a green existing test is not evidence that a finding is false.

A finding is **confirmed** only when at least one of the following was observed on `bffe596`:

1. a real page/source/engine/cache/controller probe fails the stated invariant;
2. a real audit/replay/validation command accepts a record it should reject;
3. a measured main-thread operation exceeds the stated cost;
4. an AST/import/generated-artifact comparison demonstrates the structural or documentation defect.

Temporary probes live under `/tmp/opencode` and are not the deliverable. Before changing production code, the dev agents must convert the relevant probes into registered regression tests and demonstrate that they fail on the baseline. Hypotheses that cannot be reproduced are not to be implemented.

Two reviewer sub-claims need precise wording:

- The snapshot is not served after six hours. `postcache.load()` rejects and removes it. The confirmed failure is that the surviving pre-overflow snapshot freezes, ages out, and the current session is never persisted.
- `src/feedchef/refreshtask.py` imports `gi` (`Gio`, `GLib`, `GObject`), not `Gtk`/`Adw`. The confirmed boundary defect is load-time PyGObject in the display-free engine package and the absence of a rule that enforces the documented boundary.

## 2. Verified findings

| ID | Reviewer finding | Verdict | Proof | Required outcome |
|---|---|---|---|---|
| F1 | Pool cap ratchets on every refresh; hidden candidates grow without bound; disk saves stop | Confirmed | P01 | Committed pool cap stays fixed; hidden candidates are trimmed; saves resume; visible-only overflow remains the sole exception |
| F2a | Older page at cap is evicted before it is marked visible | Confirmed | P02 | Every accepted older-page row is a candidate before it can be evicted |
| F2b | Smart New Posts merged rows never enter the pool | Confirmed | P03 | Every merged peek row is a candidate and survives an empty-delta refresh |
| F3 | Restored favourites, boosts, bookmarks and translation revert on refresh | Confirmed | P04 | Restored rows and pool share one lifted payload; local viewer state survives the refresh; newer real edits still replace it. Translation remains session UI state, not a persisted cache field. |
| F4a | Stream delete/edit/insert during refresh is lost | Confirmed | P05 | Live mutations win over the refresh snapshot in both model and pool |
| F4b | Held window emission advances paging before rows land; failed refresh can leave a gap | Confirmed state divergence; exact load-older manifestation varied | P06 | Window paging commits atomically with applied rows; invalidating a held emission never advances committed paging |
| F5 | One `min_id` page returns the oldest 40 of a long gap | Confirmed | P07 | One pull reaches the newest available scope post, bounded by deadline/page cap; partial progress is recorded |
| F6a | Refresh transport ignores cancel/close/quit | Confirmed | P08, P09 | Every fetch carries a cancellable and ends promptly on cancel/shutdown |
| F6b | More Like This ignores the pantry deadline and can cache a cut answer | Confirmed | P08 | MLT runs inside the budget; cut answers are not cached; cache is account-scoped |
| F7 | Refresh can resurrect a deleted recipe and overwrite concurrent edits | Confirmed | P10 | Deleted recipes stay deleted; only focus fields are atomically updated on the current stored recipe |
| F8 | Refresh cancels a filling time window and never restarts it | Confirmed | P11 | Refresh preserves the fetcher or restarts it from committed state; only real stop conditions end it |
| F9 | Cache save fingerprints the whole pool on the main thread | Confirmed | P12 | No O(pool) JSON/hash work per flush; hidden changes still trigger persistence |
| F10 | PyGObject module in engine package; boundary gate absent | Partially confirmed wording, fully confirmed defect | P18 | Move source/UI glue out of `src/feedchef/`; enforce no load-time `gi` there and enforce existing R12 |
| F11 | Audit error strings are not redacted | Confirmed, broader than the one-line claim | P13 | Every persisted error string is redacted, including `soft_errors` and Digest/quoted authorization values |
| F12 | Edited cap record can excuse overflow and replay identically | Confirmed | P14 | Caps and derived flags are code/input facts; coherent cap edits fail validation/replay |
| F13 | Wrong “First Load Window” translation is published | Confirmed | P15 | Correct non-fuzzy translations; manual table is generated from what `msgfmt` actually loads |
| F14 | Old saved list emits unsolicited refresh feedback | Confirmed | P16 | Automatic stale-cache recomposition is quiet; manual refresh keeps its feedback contract |
| F15 | New-post count includes retained hidden posts resurfacing | Confirmed | P17 | Message count uses the shown-new set; audit `delta.new` remains fetched-candidate history and `delta.new_shown` records the reader-facing count (post-stack decision) |
| F16 | Tests miss the reviewed cases and assert pool growth | Confirmed | P01–P11, P19 | Regressions cover every confirmed defect; growth assertions are replaced by bound/invariant assertions |
| F17 | New tests are missing from `CLAUDE.md` | Confirmed | P19 | Test catalogue includes all newly registered tests |
| F18 | 938-line volumetry harness is unrelated and bypasses `src/mastodon.py` | Confirmed facts; removal is the review decision | P20 | Remove the live harness from this PR; retain the measured study as a decision record and fix the benchmark boundary gate |
| F32 | At the cap, a stream/window change replayed during refresh can evict a candidate the refresh is about to return | Confirmed by independent QA | P21 | Protect all returned rows and each incoming batch before replay upserts; only the final trim may cut, and every applied row remains a candidate |

## 3. Evidence ledger

The commands below were run against baseline `bffe596` during verification. Outputs are condensed to the observed failing facts; temporary scripts remain available for this session, and paths to the removed volumetry harness are historical evidence rather than commands to rerun on the fixed tree.

### P01 — pool ratchet

```sh
python3 /tmp/opencode/probe1_cap.py
```

Observed:

```text
start: len=1000 cap=1000 visible=30 hidden=970
after refresh  1: len=1005 cap=1005 hidden=975 evicted=0
after refresh 46: len=1230 cap=1230 hidden=1200 evicted=0
snapshot overflow flag: True
```

The real-page variant also reproduced hidden `1030 → 1230`, one disk write only, a frozen first-cook snapshot on reopen, and TTL expiry.

### P02 — older page evicted before visibility

```sh
python3 /tmp/opencode/probe2_older.py
```

Observed:

```text
after ingest: len=1000 kept_older_page=0/40
visible after note_visible: 70 in pool: 30
refresh result rows: 1000; visible older-page rows missing: 40
```

### P03 — peek merge absent from pool

```sh
python3 /tmp/opencode/probe2b_peek.py
```

Observed:

```text
after merge: candidates=['2','1'] merged_peek_ids=['50']
peeked post is a candidate: False
refresh rows=['2','1'] -> merged peek row 50 kept: False
```

### P04 — restore identity and viewer-state loss

```sh
BABBLE_SRCDIR=$PWD/src GSETTINGS_SCHEMA_DIR=$PWD/build/data \
  GSK_RENDERER=cairo LANG=C LC_ALL=C xvfb-run -a dbus-run-session -- \
  python3 /tmp/opencode/probe3c_page_restore.py
```

Observed:

```text
restored: item.raw is pool copy=False
after reader acts: favourited=True bookmarked=True reblogged=True translation=True
after refresh: favourited=False bookmarked=False reblogged=False translation=False
snapshot after refresh: stale un-engaged copy written
```

### P05 — concurrent stream lost update

```sh
python3 /tmp/opencode/probe4_concurrent.py
BABBLE_SRCDIR=$PWD/src GSETTINGS_SCHEMA_DIR=$PWD/build/data \
  GSK_RENDERER=cairo LANG=C LC_ALL=C xvfb-run -a dbus-run-session -- \
  python3 /tmp/opencode/probe4c_page_concurrent.py
```

Observed:

```text
during refresh: delete applied, insert shown, edit shown
after refresh: deleted post resurrected; insert lost; edit lost
```

### P06 — held window emission and failed refresh

```sh
BABBLE_SRCDIR=$PWD/src GSETTINGS_SCHEMA_DIR=$PWD/build/data \
  GSK_RENDERER=cairo LANG=C LC_ALL=C xvfb-run -a dbus-run-session -- \
  python3 /tmp/opencode/probe5_window_vs_refresh.py
```

Observed:

```text
held emission: pending=True cursor=00060 has_more=True held rows shown=0/20
refresh start: pending=False window_token=None
after failed refresh: rows unchanged; cursor=00060; held rows still absent
```

The exact `load_older` manifestation depended on model exhaustion in the synthetic window; the committed invariant failure—paging ahead of applied rows—was deterministic.

### P07 — long-gap paging

```sh
python3 /tmp/opencode/probes/failing/f1_one_page_gap.py
```

Observed:

```text
request=[{'limit':'40','min_id':'100'}]
FAIL - newest post 200 is in the list
FAIL - newer-than mark is 200 (got 140)
FAIL - all 101..200 are present
```

The fake transport implements the repository's live-verified Mastodon `min_id` semantics: the page immediately above the cursor, oldest first.

### P08/P09 — cancellation, MLT budget and quit

```sh
python3 /tmp/opencode/probes/failing/f2_cancel_and_mlt.py
s=$(date +%s%N); timeout 70 python3 /tmp/opencode/probes/failing/f2c_quit.py; \
  e=$(date +%s%N)
```

Observed:

```text
scope request cancellable: None
cancelled fetch ended after 2.99s (test timeout shortened to 3s; production 60s)
0.5s MLT budget ended after 3.02s
process elapsed after shutdown: 5.13s (test timeout shortened to 5s)
```

### P10 — recipe resurrection and overwrite

```sh
python3 /tmp/opencode/probes/failing/f3_deleted_recipe.py
```

Observed:

```text
FAIL - update_recipe exists
FAIL - recipe deleted meanwhile stays deleted
FAIL - edit stored meanwhile survives
```

### P11 — time-window stall

```sh
python3 /tmp/opencode/probes/failing/f4_time_window.py
```

Observed:

```text
window filling before pull: True
pull cancels window: False
backfill starts after pull: 0
window stop reason: cancelled
```

The temporary test's restart assertion must be corrected: keeping the same fetcher alive is acceptable and preferred.

### P12 — main-thread cache cost

```sh
python3 /tmp/opencode/probes/probe_a3.py
python3 /tmp/opencode/probes/probe_a4.py
```

Observed:

```text
real _signature, 40 visible + 960 hidden: 20.59..24.08ms, median 21.19ms
real page flush: 23.76..24.15ms; unchanged second flush still recomputes
```

### P13 — audit secret leak

```sh
python3 /tmp/opencode/probes/probe_b.py
```

Observed:

```text
soft_errors persist SECRET123, SECRET7 and my-private-focus
persisted log contains SECRET123 and the private query
```

### P14 — coherent audit cap tamper

```sh
python3 /tmp/opencode/probes/probe_c2.py
```

Observed:

```text
edited replay exit=0: identical
edited evaluate exit=0: no FAIL
```

### P15 — translation artifact mismatch

```sh
grep -n -A3 'msgid "First Load Window"' po/pt_BR.po
grep -n 'First Load Window' Docs/pt_BR/manual/10-referencia.md
msgfmt --check-format -o /tmp/opencode/pt_BR-check.mo po/pt_BR.po
BABBLE_SRCDIR=$PWD/src python3 src/test-docs.py
```

Observed: fuzzy `Ajustar à janela`, same wrong manual row, `msgfmt` drops the fuzzy translation, and `test-docs.py` passes.

### P16/P17 — unsolicited feedback and wrong count

```sh
python3 /tmp/opencode/probes/probe_f_engine.py
# probe_ef.py under Xvfb, as in P04
```

Observed:

```text
deltas.new == 0; retained hidden post 5 is ranked
stale open, no gesture: announcements=['Refreshing posts']; toasts=['No new posts']
manual refresh with only a resurfaced retained post: '1 new post'
```

### P18 — module boundary

```sh
REPO=$PWD python3 /tmp/opencode/probe_feedchef_gi.py
BABBLE_SRCDIR=$PWD/src python3 src/test-module-boundary.py
```

Observed: blocking `gi` breaks `refreshtask` and `refresh`; the boundary suite passes because no Feed Chef `gi` rule exists. R12 is self-tested but omitted from `RULES`.

### P19 — tests and catalogue

Executable searches showed no regression for the six core cases, no `translation` case, and no stream event during a held refresh. `CLAUDE.md` does not name `feedchef candidates`, `feedchef refresh`, or `feedchef refresh ui`.

### P20 — volumetry transport

```sh
wc -l bench/feedchef_volumetry.py
python3 /tmp/opencode/probe_volumetry_auth.py
```

Observed: 938 lines; direct `urllib.request`; loopback request carried `Authorization: Bearer SECRET-TOKEN`; no shared client, test registration or boundary coverage.

### P21 — replay can evict a returned row at the cap

```sh
python3 /tmp/opencode/qa_pool_model_race.py
python3 /tmp/opencode/qa_pool_model_race_allvisible.py
python3 /tmp/opencode/qa_pool_model_window.py
# qa_page_pool_loss.py under the documented mutter harness
```

Observed page-level:

```text
before: rows=40 pool=1000 cap=1000
after commit: rows=1001 pool=1000 shown-but-not-candidate=['00001']
second empty refresh: rows=1000; 00001 lost
```

The replay upsert protected only the pre-refresh visible set, so it evicted a hidden candidate already present in the worker's returned rows before the final trim could protect them.

## 4. Remediation work packages

### WP1 — Fixed candidate bound and visible-row admission

**Findings:** F1, F2a, F2b.

**Tasks**

1. Keep any oversized union as a temporary ranking input only. Never commit its raised cap to the source.
2. After ranking, trim the committed pool to the original fixed cap:
   - protect `visible_ids ∪ ids(result.items)`;
   - evict hidden candidates oldest-first;
   - if protected rows alone exceed the cap, keep them in memory, mark overflow and skip disk persistence;
   - commit `cap == DEFAULT_CAP` and recompute count/overflow/persistability from the committed pool.
3. Ingest first/older/window page batches with the page's shown ids included in the protected set. The source must never evict a row it is about to return.
4. In `SourcePeek.commit_merge`, ingest `held.items` with origin `peek` and protect inserted ids.
5. Replace assertions that celebrate 1001/1005/1050 growth with bound, eviction, save-resumption and visible-preservation assertions.

**Acceptance**

- Fifty-two refreshes over a full pool with 30 visible rows keep `len(pool) <= 1000`, `cap == 1000`, evict only hidden ids, and continue writing snapshots whose `saved_at` advances.
- A 40-row older page loaded at cap remains 40/40 in the pool and survives an empty-delta refresh.
- A merged peek row remains 1/1 in the pool and survives an empty-delta refresh.
- Every id in the model is in the candidate pool after an accepted first page, older page, window emission or peek merge, except when a hard filter intentionally removes it.

### WP2 — Restore identity and concurrent reconciliation

**Findings:** F3, F4a, F4b.

**Tasks**

1. Lift snapshot statuses once at the cache boundary and share those objects between the restored model and candidate pool. Hidden candidates must use the same typed representation when they later surface.
2. Add a source mutation sequence/journal for stream insert/edit/delete and window emissions. Record the sequence at refresh start.
3. On refresh commit, reconcile the suffix in order:
   - delete removes the id from pool and final rows;
   - edit replaces the payload in pool and final rows;
   - insert adds the payload to pool and final rows using normal stream ordering;
   - live mutations win over the refresh snapshot.
   Before the first replay upsert, protect `cook.visible_ids ∪ current visible ids ∪ wrapper ids of every worker-returned row`; protect each incoming insert/peek/window batch's own ids too. No replay upsert may cut a returned row before the single final trim.
4. Clear/compact the journal after commit; a later empty-delta refresh must preserve the reconciled state. Deletes outrank edits and stale window/peek copies for the whole transaction, including boost wrappers.
5. Record the accepted reconciliation as additive audit metadata (`deleted`, `edited`, `inserted`, `removed`), with `removed` naming every actual candidate id removed. The ranked `posts` list remains the worker's input; the reconciliation delta is authoritative for later live changes.
6. Port PR #170's `window_epoch`/`commit_window` transaction. `_on_window_page` stages paging/counts/candidates; `WindowController.apply` commits them with the model. Refresh snapshots only committed paging.
7. Invalidating a pending emission must either leave committed paging untouched or fold the emission into the refresh transaction. It must never drop rows while keeping their advanced cursor.

**Acceptance**

- Real JSON restore → favourite/bookmark/boost/translate → empty refresh preserves all four pieces of state. The next snapshot/reopen round-trips the three engagement flags; translation is intentionally not claimed as a persisted cache field.
- Held refresh + delete/edit/insert leaves delete absent, edit current and insert present in both model and pool; a second refresh keeps that state. A later stale window/peek copy cannot undo a delete or edit, including a boost family.
- At the cap, a stream insert or applied window emission during refresh never evicts a worker-returned row: every applied row is a candidate and survives the next refresh (`P21`).
- Held window emission + failed/cancelled refresh leaves every emission id visible or fetchable below the committed cursor; no paging gap.
- A genuinely newer server edit still replaces the payload and invalidates a translation of changed text.

### WP3 — Complete delta paging and end-to-end cancellation

**Findings:** F5, F6a, F6b; related #167/#168/#170 regressions.

**Tasks**

1. Replace the single scope request with a cancellable `min_id` loop until a short/empty page, deadline or explicit page cap. Deduplicate ids while counting.
2. Advance the high-water mark only through fetched pages. Record page count and truncation when the budget/cap stops the loop so the next pull continues.
3. Port the relevant #167 bridge fix: a kickoff failure ends the wait immediately.
4. Port #170's bridge/engine/pantry lifecycle: `Gio.Cancellable` reaches the transport; waits use short slices; cancel/shutdown ends waits; MLT accepts the pantry deadline; cut searches are logged and not cached.
5. Port #168's account key into the More Like This cache key.
6. Separate cook/peek cancellation from window cancellation so a refresh does not set `window.cancel`.

**Acceptance**

- A 100-post gap returns ids 101–200 and mark 200 in one pull under the normal budget.
- A page-cap/deadline truncation records partial progress and resumes without skipping ids.
- A hanging local transport receives a non-null cancellable; cancel ends the fetch in under 0.2s; `engine.shutdown()` allows the test process to exit in under 1s.
- A 0.5s MLT budget ends the refresh in under 1s; no cut answer is cached; another account cannot read the cached result.

### WP4 — Recipe and time-window transactions

**Findings:** F7, F8; #166/#169/#170 behavior to preserve.

**Tasks**

1. Port #169's existence-checked recipe update. Add an atomic field-level focus update under the storage lock; never write the whole stale refresh snapshot.
2. On commit, re-read the current recipe, apply only `active_focus_strength`, `active_focus_weights`, `active_focus_keywords` and `active_focus_hashtags`, and write while the recipe still exists.
3. If the recipe was deleted, keep it deleted, restore the page's committed recipe and show the existing “This recipe no longer exists” path.
4. Preserve a filling time-window fetcher across refresh. Keep its token/running/facts and use WP2's epoch transaction. If preservation is impossible, restart from committed cursor with accumulated posts and a refresh-storm guard.
5. Do not clear `window_facts` or `_window_running` merely because a recomposition starts.

**Acceptance**

- Delete between refresh start and landing: recipe stays deleted.
- Edit name/blocklist during refresh: edit survives while focus decay lands.
- Filling window + refresh: the same fetcher remains live or a real restart occurs; stop reason is never `cancelled`; the window ends only by cutoff/empty/max-pages/error/timeout/page close.
- Cached-open window recipes eventually start their backfill or have an explicit, tested reason not to.

### WP5 — UX truthfulness and cache cost

**Findings:** F9, F14, F15.

**Tasks**

1. Thread an `automatic`/`quiet` trigger from stale-cache restore through `page.refresh()` and `RefreshController.recompose()`. Keep the visual spinner if useful, but do not announce or toast an outcome nobody requested.
2. Expose the accepted recomposition deltas on the source. Keep `deltas['new']` as fetched-candidate audit history and use `deltas['new_shown']` for the completion count. A retained hidden candidate resurfacing is a reorder, not a new post; a fetched candidate removed by ranking or hard filters is not shown.
3. Replace per-hidden-status fingerprinting with an O(1) candidate revision token for hidden payload/origin changes. Visible rows remain covered by their scalar row signature.
4. Move hidden snapshot construction/JSON encoding to the worker. The main thread may collect visible row references and scalar paging state, but must not walk/hash the whole pool.
5. Preserve write epochs, overflow skip, last-good snapshot behavior and A/B/error exclusions.

**Acceptance**

- One-hour-old snapshot opens with no unsolicited announcement or toast.
- `delta.new == 0` with a resurfaced hidden post never says “1 new post”; `delta.new_shown` counts only genuinely new ids in the final shown rows.
- A hidden-only candidate change still schedules a write.
- No `postcache.fingerprint()` call walks hidden candidates on the main thread. QA records before/after timing for 1,000 candidates; target is under 5ms for the main-thread flush decision on the reference box.

### WP6 — Audit redaction and integrity

**Findings:** F11, F12; #167/#171 behavior to preserve.

**Tasks**

1. Redact `soft_errors` where recomposition metadata is built, before the record reaches any writer.
2. Restore #167's quoted-key/value and full Authorization redaction, including Digest values. Keep the existing URL-query and Bearer handling.
3. Treat `candidate_cap`, `pool_cap`, `disk_cap`, `overflow` and `persistable` as derived ranked-input facts. Recompute them from input plus current code constants; do not copy exemption-justifying fields from the record.
4. Validate the additive committed-pool facts separately. Derive the worker and source trims from input order, `protected_ids`, ranked output, reconciliation and the fixed cap; do not trust `evicted_ids`. The committed set is `(input - derived_evictions - removed) | inserted`, with committed overflow/persistability derived from its size. `removed` includes boost wrappers; reconciliation buckets are disjoint in their final precedence.
5. Include the derived facts in replay's stable comparison and validation. A coherent edit that raises a cap, changes committed count/flags, erases a removed/inserted id, or adds a fake eviction to excuse overflow must fail.
6. Port any relevant #171 verifier comparisons needed to keep post order/identity checks intact.

**Acceptance**

- Secret-shaped soft errors never appear in memory records or persisted files.
- Digest and quoted authorization values are absent from both failed-cook and soft-error paths.
- Editing `candidate_cap`/`overflow`, `disk_cap`, committed count/flags, a fake eviction, or reconciliation removed/inserted ids makes validation/evaluation/replay fail; the original record remains identical.
- A real recomposition with more candidates than shown rows validates: shown post ids are an ordered subset of the full input, not a same-size set. Legacy records without derivable committed facts fail closed.

### WP7 — Module boundaries, translations, tests and housekeeping

**Findings:** F10, F13, F16, F17, F18.

**Tasks**

1. Move `src/feedchef/refreshtask.py` to a root source module such as `src/feedchefrefreshsource.py`; update imports and Meson installation.
2. Add and enforce a Feed Chef boundary rule: no load-time `gi` import in `src/feedchef/*.py` (existing lazy/guarded uses may be allow-listed). Add R12 to `RULES`.
3. Fix R4's dotted-import matcher and apply the benchmark transport rule to all bench sources, not only two named files.
4. Restore the four “First Load Window” translations from #167 and remove fuzzy flags. Make `test-docs.py` ignore fuzzy entries when generating the manual label table, matching `msgfmt` behavior; regenerate the table.
5. Remove `bench/feedchef_volumetry.py` from this PR. Keep `Docs/feed-chef-volumetry.md` as a measured decision record, remove commands that depend on the deleted harness, and state that the live sampler is deferred to a separate tool PR that must use `src/mastodon.py`.
6. Replace misleading growth assertions and add all WP1–WP6 regressions. Register new standalone tests in `src/meson.build`; do not grow `src/test-feedchef-cache.py` beyond its current 800-line ceiling.
7. Update `CLAUDE.md` with every new test name and the new module/boundary rules. Index this plan in `Docs/README.md`.

**Acceptance**

- `module boundary`, `api boundary`, `file size rule`, `documentation`, all `po check` tests and `ui strings` pass with the new rules enforced.
- The manual's label table contains the real non-fuzzy translation and matches the catalogue the app loads.
- No new or unreviewed bench source opens its own HTTP transport or constructs its own Authorization header. The two pre-existing non-Mastodon/loopback exceptions are named with reasons in the rule.
- `CLAUDE.md` names every newly registered test.
- The PR no longer contains the 938-line live volumetry harness.

## 5. Sequence and dependencies

1. **Proof conversion:** dev agents add failing regressions first and record red output.
2. **WP1 + WP2:** establish pool/model/paging invariants before lifecycle work.
3. **WP3 + WP4:** port cancellation, paging, recipe and window transactions on top of the reconciled state.
4. **WP5:** UX and cache-cost changes after state semantics are stable.
5. **WP6 + WP7:** audit/i18n/boundary/housekeeping can proceed in parallel with core work because file ownership is disjoint.
6. **Independent QA:** rerun the original proofs, new regressions, targeted suites and full headless suite.
7. **Main-session integration:** resolve conflicts, update the master test plan/ADR/change history, run final gates, commit and push.

## 6. Roles and file ownership

### Dev A — core recomposition and lifecycle

Owns production core and its tests:

- `src/feedchef/candidates.py`, `refresh.py`, `refreshtask.py` and its replacement root modules `feedchefrefreshsource.py`/`feedchefrefreshjournal.py`;
- `src/feedchefsource.py`, `feedchefpages.py`, `feedchefpeek.py`, `feedchefrefreshctl.py`, `feedchefcache.py`;
- `src/feedchefbridge.py`, `feedchefwindowctl.py`, `timelinedata.py`;
- `src/feedchef/engine.py`, `kitchen.py`, `pantry.py`, `stages.py`, `storage.py`, `window.py`;
- core Feed Chef tests and `src/meson.build` registrations for new core tests.

Must not edit audit CLI code, catalogues, manuals, `CLAUDE.md`, `Docs/`, or benchmark-boundary harnesses.

### Dev B — audit, i18n, boundaries and housekeeping

Owns:

- `src/feedchef/audit.py`, `bench/feedchefaudit/*`;
- `src/test-docs.py`, `src/test-module-boundary.py`, `src/testkit/moduleboundary.py`;
- `po/*`, `Docs/pt_BR/manual/10-referencia.md`, `Docs/feed-chef-volumetry.md`, `Docs/README.md`;
- `CLAUDE.md`;
- deletion of `bench/feedchef_volumetry.py`.

Must not edit core production modules, core tests or `src/meson.build`.

### QA A and QA B

Independent read-only verification. They may create temporary probes under `/tmp/opencode`, but must not modify repository files. QA A covers WP1–WP5; QA B covers WP6–WP7. Any failure returns to the owning dev agent with the exact command and observed output.

## 7. Test strategy and release gates

### Entry criteria

- Baseline is `bffe596`; worktree is clean.
- Every accepted finding has a registered red regression before its production fix.
- Prior PR commits are used as references, not merged wholesale.

### Required gates

1. All original proof scripts either pass their asserted invariant or are superseded by a stronger registered regression with recorded red/green output.
2. Fifty-two-refresh pool test proves fixed cap, hidden eviction, visible preservation and snapshot resumption.
3. Restore, stream race, at-cap replay, held-window, 100-post gap, cancellation, quit, MLT budget, recipe delete/edit and window-continuity tests pass.
4. Cache benchmark records raw before/after numbers and proves no hidden-pool fingerprinting on the main thread.
5. Audit secret, coherent-cap, committed-count, fake-eviction and reconciliation-tamper tests pass through both library and shipped CLI paths.
6. Translation artifacts match `msgfmt`; no fuzzy entry reaches the manual label table.
7. Full suite under documented headless mutter at 1280x1024 passes with only the documented secret-service skip.
8. Ruff, `git diff --check`, file-size, module/API boundary, documentation, UI-string and all translation checks pass.

## 8. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Porting #170 reintroduces unrelated changes | Port focused hunks by behavior and commit reference; do not merge unreviewed branches wholesale |
| Mutation replay changes ranking/order | Define live-event precedence explicitly; use existing stream ordering; test second refresh and window interaction |
| Fixed trim drops a row the page will show | Protect `visible_ids ∪ ids(result.items)` before trimming; test older pages, peeks and deltas at cap |
| Lifting once changes object-identity assumptions | Add real JSON restore tests and verify model/pool identity plus normal live-cook behavior |
| Preserving the window fetcher creates emission races | Use #170's epoch/commit transaction and test held, failed, cancelled and successful refresh paths |
| O(1) revision misses a mutation | Visible rows remain in the row signature; hidden payloads change only through pool APIs; add hidden-only write test |
| Removing volumetry tool reduces reproducibility | Keep the measured study and decision; defer the live sampler to a separate shared-client tool PR |
| Test files hit the 800-line limit | Add standalone scenario modules and register them; do not append to the already-full cache test |
| Timing tests flake | Use deterministic events plus generous bounds; record raw measurements; structural no-fingerprint assertion backs the performance gate |

## 9. Handoff

After QA passes, update:

- `Docs/feed-chef-refresh-test-plan.md` with new IDs, red/green evidence and closed defects;
- `Docs/feed-chef-refresh-recomposition-plan.md` progress/change history;
- `Docs/feed-chef-adr.md` where the fixed cap, reconciliation or window transaction changes a recorded decision;
- PR #172 description with the remediation summary and final verification.

Then commit on `feedchef-refresh-recomposition` and push. No merge is performed by this plan.

## 10. Change history

| Version | Date | Author | Change |
|---|---|---|---|
| 0.1 | 2026-11-29 | AI-assisted verification draft | Recorded executable proofs for all Tech Lead findings, corrected two over-broad sub-claims, and defined WP1–WP7 with dev/QA ownership and release gates. |
| 0.2 | 2026-11-29 | AI-assisted implementation/QA update | Core and audit/i18n/boundary remediation implemented. Independent QA A passed 23 targeted entry points, found F32/DEF-32 at the cap, and closed it after the replay-protection fix with four original probes plus 6/6 targeted tests. Audit QA and final full-suite verification pending. |
| 0.3 | 2026-11-29 | Independent QA A/B | QA A closed F32/DEF-32 with the four original probes and 6/6 targeted tests. QA B passed 11/11 audit/i18n/boundary tests and 264/264 audit self-test checks, including real wide/reconciled records and shipped-CLI tamper cases. All reviewed findings are closed; final aggregate full-suite verification pending. |
| 0.4 | 2026-11-29 | Final verification | The documented headless-mutter full suite passed **181 tests with 1 documented skip**, including **37/37 Feed Chef tests**. Ruff, file-size, module/API boundary, documentation, UI-string and translation gates pass. The remediation is ready for maintainer approval and repository handoff. |
| 0.5 | 2026-11-30 | Post-stack rebase and independent QA | Rebased onto `1317aec`, dropped duplicate `bffe596`, preserved the merged stack and closed N1–N12 with executable proofs. `delta.new` remains fetched audit history and `new_shown` is the reader-facing count. Final catalogues are 2390/0/0, audit self-test 264/264, N12 10/10 mutter + 5/5 Xvfb, and the full suite twice at 184 passed / 1 documented skip (40/40 Feed Chef). |
| 0.6 | 2026-11-30 | Independent Tech Lead review | REQUEST CHANGES: reproduced N13–N19 in live refresh paths. The v0.5 counts are the accepted pre-follow-up baseline; live-ingest identity, window supersession, hashtag first-failure resume, MLT deadline, absent-target edits, translation retention and automatic-failure feedback remain open. |
| 0.7 | 2026-11-30 | Follow-up implementation and runtime QA | N13–N19 are fixed and independently green, including the absent-edit/later-window precedence split and original-cancel MLT binding. The v0.5 counts remain the pre-follow-up baseline; final integration/full-suite QA and Tech Lead re-review are pending. |
| 0.8 | 2026-11-30 | Final independent QA | N1–N19 pass; viewerstate 5/5 and refresh UI 5/5 under mutter; audit 264/264; catalogues 2390/0/0; full 186-test suite twice at 185 passed / 1 documented skip, including 41/41 Feed Chef. Tech Lead re-review is pending. |
| 0.9 | 2026-11-30 | Independent Tech Lead re-review | REQUEST CHANGES: accepted N14–N19 and the five tested N13 paths, reproduced N20–N22 in held/queued stream, carousel-edit and cache-reopen paths, and required WP13 plus fresh QA/re-review. |
| 0.10 | 2026-11-30 | AI-assisted WP13 implementation | N20–N22 fixes and 15 new viewerstate checks landed: deferred stream canonicalization, carousel rebinding, and cache-persisted/signed hashtag marks. Original probes are reported green; independent QA/full-suite/Tech Lead re-review are pending. |
| 0.11 | 2026-11-30 | Independent runtime QA | N20–N22 PASS; viewerstate 34/34 on mutter and Xvfb, all original re-review probes green, N1–N19/audit/static gates remain green. Final integration/full-suite QA and Tech Lead re-review are pending. |
| 0.12 | 2026-11-30 | Final independent QA | N1–N22 pass; viewerstate 5/5 at 34 checks and refresh UI 5/5 at 74; audit 264/264; catalogues 2390/0/0; full 186-test suite twice at 185 passed / 1 documented skip, including 41/41 Feed Chef. Tech Lead re-review is pending. |
| 0.13 | 2026-11-30 | Independent Tech Lead review | REQUEST CHANGES: accepted N20–N22, reproduced N23 deferred-visible protection at the cap, and recorded N24 duplicate-inner carousel as an unconfirmed candidate requiring executable reproduction. Assigned WP14. |
| 0.14 | 2026-11-30 | AI-assisted WP14 implementation | N23 deferred-visible protection fixed; N24 reproduced and fixed by binding every duplicate-inner carousel card in order. Original probes are reported green; viewerstate is 40 checks. Independent QA/full-suite/Tech Lead re-review are pending. |
| 0.15 | 2026-11-30 | Final independent QA | N1–N24 pass; viewerstate 5/5 at 40 checks and refresh UI 5/5 at 74; audit 264/264; catalogues 2390/0/0; full 186-test suite twice at 185 passed / 1 documented skip, including 41/41 Feed Chef. Tech Lead re-review is pending. |
| 1.0 | 2026-11-30 | Independent Tech Lead approval | APPROVE after WP14: N1–N24 and every release gate verified; viewerstate 40 checks, audit 264/264, catalogues 2390/0/0, and full suite twice at 185 OK / 0 FAIL / 1 documented skip with 41/41 Feed Chef. |
