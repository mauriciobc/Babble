# Feed Chef refresh recomposition — test and verification plan

| | |
|---|---|
| **Title** | Feed Chef refresh recomposition — test and verification plan |
| **Identifier / version** | `BABBLE-QAP-REFRESH-001` — v1.0 — approved |
| **Date** | 2026-11-30 |
| **Author** | QA contributor (independent verification), for the Babble maintainer |
| **Approved by** | Independent Tech Lead re-review, 2026-11-30; the pull request is the approval record |
| **Software baseline** | PR #172 rebased onto merged `main` `1317aec` at 2026-11-30: fixed candidate bound, visible-row admission, restore identity, concurrent reconciliation, multi-page scope/hashtag deltas with per-tag resume, cancellation/deadlines, recipe/window transactions, cache-cost reduction, audit redaction/integrity, translations and boundary gates. All post-stack regressions are registered. N1–N24 pass independent runtime and integration QA. **41/41 Feed Chef tests pass; the full 186-test suite is 185 passed / 1 documented skip; the audit self-test is 264 checks.** Independent Tech Lead re-review approved the final result. |
| **References** | [Implementation plan](feed-chef-refresh-recomposition-plan.md) (`BABBLE-PLN-FC-REFRESH-001`), [verified review remediation plan](feed-chef-refresh-review-fix-plan.md) (`BABBLE-PLN-FC-REFRESH-REVIEW-001`), [post-stack fix plan](feed-chef-refresh-post-stack-fix-plan.md) (`BABBLE-PLN-FC-REFRESH-POSTSTACK-001`), [Feed Chef ADR](../feed-chef-adr.md), [Timeline pipeline](../timeline-pipeline.md), [Documentation policy](../documentation-policy.md), `CLAUDE.md`, `AGENTS.md`, `MEMORY-LEAKS.md`, `PERFORMANCE.md` |
| **Scope** | Independent verification of the refresh/recomposition change: candidate pool, newer-than ingestion, full-funnel recomposition, protected-visible semantics, source/page/cache integration, model application, A/B trials, peek/window interaction, stream edits/deletes, audit/replay/evaluation, UI states, performance, optional-dependency absence, memory and the full suite. |
| **Purpose** | Give the implementation work packages a stable, traceable set of tests with exact assertions, so "done" is a command and a printed line, not a reading of the diff. |
| **Traceability** | §8 maps every UX-R and AC of the implementation plan, and every decision D1–D7, to test IDs. §9 audits the first-wave tests. §10 names requirements that have no viable test. |

## 1. How to read this plan

### 1.1 Test IDs

IDs are stable. They are allocated by area, never renumbered, and never reused after
deletion (a retired test leaves its ID retired):

```text
FC-<AREA>-<NN>

CAND   candidate pool (pure unit)
WIRE   newer-than request shape (bridge + engine)
RC     recomposition engine and deltas
PROT   protected-visible semantics (heat, clustering, diversity, hard filters)
GUARD  ordinary guard non-regression
CLUST  D4 clustering bound
PAGE   cursor / has_more / count / mark invariants
OVR    approved overflow policy (visible never evicted, disk skipped over 1,000)
VOL    cache volumetry decision record (Docs/feed-chef-volumetry.md; live sampler deferred)
CANCEL cancellation, supersession, page close
CACHE  cache v2 shape, v1 migration, source snapshot/restore
AB     A/B experiment interaction
PEEK   Smart New Posts interaction
WIN    time-window interaction
STREAM streamed edit/delete
MODEL  TimelineModel.replace_ordered and row identity
AUDIT  audit record, replay, validation, evaluation
UI     page states: spinner, focus, announcement, error, empty, a11y
PERF   performance gates
DEP    optional-dependency absence
MEM    memory and leak behaviour
REG    suite, boundary, documentation, release regression
POST   post-stack rebase remediation (N1–N12)
```

A test ID names one test *entry point* and one fixture; a single ID may print several
`ok - …` lines. When a check is better as part of the existing Meson test, the owner
file is that test and the ID is a block inside it.

### 1.2 Columns

| Column | Meaning |
|---|---|
| **Trace** | `UX-Rnn`, `AC-nn`, `Dn` from the implementation plan, or `—` for harness hygiene. A bare `§n` is a section of the implementation plan; a section of *this* document is written `this §n` |
| **Layer** | `unit` (no display, no loop), `engine` (real engine/stages, no display), `source` (real source, fake engine), `page` (real page, fake engine, display), `ui` (real widgets/geometry), `audit`, `perf`, `harness` |
| **Fixture** | The named fixture from §6 (F1…F10) or an existing test-kit object |
| **Exact assertions** | What must be true, in terms of values and symbols, not "works" |
| **Owner file** | The file likely to own it; a new file is marked `(new)` |
| **Status** | `green` (ran and passed in this review), `planned`, `in progress` (the named WP is landing it and the test is not yet evidence), `blocked` (cannot pass until a named WP lands), `red` (expected to fail on the current tree), `manual` |
| **Flake** | Code from §1.3 |

### 1.3 Flake-risk codes

| Code | Risk | Mitigation required |
|---|---|---|
| **Fl1** | CPU timing on a shared runner | `time.process_time`, one warm-up, median of 5, print every sample; strict gate only on the reference environment (§12.3), CI uses the smoke bound |
| **Fl2** | Optional dependency present/absent | Never install/uninstall in a test: run a subprocess with a `sys.meta_path` blocker (the pattern `test-feedchef-candidates.py` uses for `gi`), plus a control subprocess |
| **Fl3** | Main-loop delivery vs. worker | `pump_until(condition, seconds)` and events/barriers; never `sleep(n)` and assert |
| **Fl4** | Display, geometry, locale | Mandated headless mutter at 1280×1024, `LANG=C`, `GSK_RENDERER=cairo`; no test may set its own size |
| **Fl5** | Background fetch/MLT threads | `threading.Event` releases and a final `engine.shutdown()`; assert thread names and join where the test owns the thread |
| **Fl6** | Filesystem, clock, TTL, epoch | `XDG_*_HOME` from `bootstrap()`; explicit `saved_at`; never the real cache or dconf |
| **Fl7** | Live network | Forbidden in every test here: `Client`/`_TimelineClient` fakes only; a live request is a defect |
| **Fl8** | GObject finalization and exit crash | `release_widgets(globals())` for page tests, `freed(weakref)` for freed-page checks; a crash at exit is a failure, not flake |

## 2. What is being verified

The change is correct only if a refresh:

1. keeps the candidates it already had (`D1`, `UX-R01`);
2. asks for posts newer than the scope high-water mark, plus the newer pages of up to
   three included hashtags and a rerun of More Like This (`UX-R02`, `D2`);
3. deduplicates by wrapper status id and lets the newer payload win (`UX-R03`);
4. runs diet, reach, viewer filters, kitchen and guard over the union (`UX-R04`);
5. leaves the older cursor and `has_more` exactly where they were (`UX-R05`);
6. reuses `StatusItem`s and updates changed payloads in place (`UX-R06`);
7. changes nothing on failure or cancellation (`UX-R07`);
8. round-trips through the cache and migrates v1 (`UX-R08`, `AC-12`);
9. records exactly one A/B trial per accepted refresh (`UX-R09`);
10. follows streamed edits/deletes into candidates (`UX-R10`);
11. enforces and reports its caps (`UX-R11`);
12. does not change first load, older pages, peeks, windows or Smart New Posts
    behaviour outside the agreed triggers (`UX-R12`, `D2`);
13. protects the posts visible at refresh start from heat, clustering and diversity
    while hard filters stay authoritative (`UX-R13`, `D6`, `AC-13`).

The QA position at final post-stack status: items 1–13 and findings N1–N12 are green
at the layers this plan assigns them. The current entry points report
`feedchef refresh` 66 checks, `feedchef refresh ui` 74, `feedchef refresh state` 43
and the full shipped audit self-test 264, including protected heat, D4-partial,
reconciled records and tamper refusals. The exact start/completion feedback,
candidate signature, overflow disk skip, per-hashtag resume and old-contract test
updates are covered.

The repeated-refresh growth policy is now fixed: the committed pool keeps the 1,000-candidate cap and only visible rows alone may overflow. The 938-line live volumetry harness was removed from this PR; the measured study remains as a decision record and the sampler is deferred to a separate shared-client tool change. Performance/memory/visual evidence that is manual by design remains listed in §9 and §12.

## 3. Mandated environment and commands

### 3.1 Environment

| | |
|---|---|
| Display | headless mutter, Wayland, no X11, one virtual monitor at **1280×1024** |
| Renderer | `GSK_RENDERER=cairo` (pinned by `src/meson.build`) |
| Locale | `LANG=C`, `LC_ALL=C` (pinned); a test that needs a translation sets `LANGUAGE` itself |
| Settings | `GSETTINGS_BACKEND=memory`, set by every `src/test-*.py` before `gi` |
| Network | none in these tests; the only network tests are the pre-existing `timeline render` and `thread profile render` |
| Optional modules | `numpy`, `kmedoids`, `py3langid`, `segno` installed for the reference run (`E7`); absence is simulated (`FC-DEP`) |

### 3.2 Commands

```sh
# 1. Lint (must be clean; no test covers style)
ruff check src/feedchef src/feedchef*.py

# 2. Every Feed Chef test, the mandated way (add -v for ok/FAIL lines)
XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  meson test -C build 'feedchef*' -j1

# 3. One test while developing
XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  meson test -C build -v 'feedchef refresh' -j1

# 4. The rules that catch this change's most likely mistakes
XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  meson test -C build 'module boundary' 'file size rule' 'api boundary' \
    'ui strings' 'settings isolation' 'documentation' -j1

# 5. Full suite (release gate); takes more than two minutes on the reference box
XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  meson test -C build -j1 --timeout-multiplier 3

# 6. Portuguese catalogue check (the `po check <lang>` family)
XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  meson test -C build 'po check pt_BR' -j1

# 7. Audit CLI self-test (also registered as 'feedchef audit')
python3 bench/feedchef_audit.py self-test

```

Xvfb is a fallback only (`xvfb-run -a dbus-run-session -- meson test …`), and it is
not acceptable evidence for geometry tests. `thread profile render` and `oauth
callback` spawn their own Xvfb, so the `Xvfb` binary must exist even under mutter.

### 3.3 What a failure looks like

Every test prints `ok - …` or `FAIL - …` and exits non-zero on any failure. A Meson
"OK" with a `FAIL -` line is a test bug and must be fixed before the result is used.
A process abort, a Gtk critical under `G_DEBUG=fatal-criticals`, or a crash at exit
is a failure.

## 4. Pass, skip and quarantine policy

### 4.1 Expected result on the reference environment

| Suite | Expected |
|---|---|
| `meson test -C build 'feedchef*'` | **41/41 OK, 0 failed**, including bridge-review, post-stack regressions and viewer-state entry points |
| Full suite | **185 passed / 1 documented skip** out of 186 (`streaming helpers`, which needs a secret service), 0 failed; network-dependent tests skip with 77 when network is absent |
| New tests in this plan | 0 failed on release; `in progress` tests become `green`, never silently skipped |
| Optional dependencies | with all four installed, no test may skip; a skipped `feedchef cluster`/`feedchef langguess` is a non-reference environment, not a pass |

### 4.2 Skips

* Exit 77 is allowed only for: no display (`DISPLAY` and `WAYLAND_DISPLAY` both absent),
  no compiled `babble.gresource`, no secret service (`streaming helpers`), and no
  network (`timeline render`, `thread profile render`).
* A test may print `SKIP - …` and continue for a **simulated** optional dependency
  (`FC-DEP`), but the simulated case must still print at least one `ok -` proving the
  degraded path, and the control must run in the same test.
* A new test that exits 77 for any other reason is a defect in the test.

### 4.3 Quarantine

A `red` test may be merged only as a deliberate, adjacent-to-the-bug regression test
that names its work package in the `check()` label (for example
`FAIL - FC-CACHE-15 … (green (WP4 reviewed))`), and only if it is listed in §7 with status
`red` and in §11 under a defect candidate. It must be green before release; there is
no "known failure" budget at the release gate.

### 4.4 During the work packages

WP1–WP7 review remediation and the post-stack N1–N12 fixes are implemented and
independently verified. Final runtime QA passes N1–N7 and N11–N12; N12 is stable at
10/10 mutter and 5/5 Xvfb runs. Final integration QA passes N8–N11, the 264-check
audit self-test and every static gate. The full headless suite ran twice at
**184 passed / 1 documented skip**, including **40/40 Feed Chef tests**. Tech Lead
then reproduced N13–N19 in live refresh paths; WP11/WP12 closed them and fresh
independent runtime/integration QA now passes every case. The full 186-test suite
ran twice at **185 passed / 1 documented skip**, including **41/41 Feed Chef
tests**. Tech Lead re-review then reproduced N20–N22 in held/queued stream,
carousel-edit and cache-reopen paths; WP13 closed them and fresh independent
runtime/integration QA now passes every case, including viewerstate 34/34 and the
full suite twice at 185 passed / 1 documented skip. Final Tech Lead review then
reproduced N23 in deferred-visible protection and N24 in duplicate-inner carousel
binding; WP14 closed both and fresh independent runtime/integration QA passes
viewerstate 40/40 and the full suite twice at 185 passed / 1 documented skip.
Independent Tech Lead re-review approved the final result. Manual performance/memory/UI evidence remains in §12.

## 5. Test-data rules

1. IDs are strings, but at least one case per area must use a numeric id and one a
   non-numeric id (`'abc'`), because pagination and the high-water mark are
   numeric-aware.
2. At least one case per area uses a boost wrapper; the wrapper id is the candidate
   id, never the boosted post's id.
3. `created_at` is fixed (`2026-01-01T00:00:00.000Z`) unless the test is about
   freshness.
4. Counts are distinctive (`fav=100` vs `fav=0`) so a payload-update assertion cannot
   pass by coincidence.
5. Every test that writes uses `XDG_*_HOME` from `bootstrap()` and an explicit
   `saved_at`; no test reads the maintainer's cache.
6. No test asserts on translated text except the translation test; geometry tests run
   under `LANG=C`.

## 6. Fixtures and harness changes

Existing fixtures are reused; the table also names the small additions the new tests
need. Harness files are shared property: the QA plan proposes the contract, and the
owner of `src/testkit/` implements it.

| ID | Fixture | Where | What it provides |
|---|---|---|---|
| **F1** | `status()` / `status(status_id, **fields)` | test-local (candidates, refresh) | raw payloads with distinctive counts |
| **F2** | `make_engine(newer=…, newer_hashtag=…, search=…, scope=…)` | `src/test-feedchef-refresh.py` | real `FeedEngine` with injected delta fetches and call recording (`calls['scope'/'newer'/'hashtag'/'search']`) |
| **F3** | `CandidatePool` + `pool_of()` | `src/feedchef/candidates.py`, test-local helper | ordered candidate store |
| **F4** | `Batch`, `FakeEngine`, `install_ui_stubs`, `pump`, `pump_until`, `ids`, `release_widgets` | `src/testkit/feedchefkit.py` | page-level fakes; `RefreshEngine` (a holding `refresh_candidates` fake) lives in `test-feedchef-refresh-ui.py` and **should move into the kit** so `feedchef cache`/`ui`/`experience` can answer a recomposition (below) |
| **F5** | `seed(recipe, posts, source)`, `snapshot_of(recipe)` | `src/test-feedchef-cache.py` | write/read a real snapshot |
| **F6** | `register_app()`, `Adw.Window(900×700)`, `Adw.NavigationView` | `src/testkit/feedchefkit.py` + test | real page in a real window |
| **F7** | `synthetic(n, start=1, author_every=…)` | new, test-local in perf/refresh tests | deterministic 1,000-post generator; must not allocate widgets |
| **F8** | `blocked_subprocess(*modules)` | pattern in `test-feedchef-candidates.py`; reusable helper proposed in the kit | a subprocess in which selected modules raise `ImportError` |
| **F9** | `Recorder`, `build_record`, `Loaded`, `replay`, `evaluate` | `src/feedchef/audit.py`, `bench/feedchefaudit/` | audit outcome oracles |
| **F10** | `memwatch`/`memprobe`, `tracemalloc`, `freed(weakref)` | `bench/`, `MEMORY-LEAKS.md`, kit | leak evidence |
| **F11** | `LocalHTTPServer` (test-local) | new volumetry test | a loopback `http.server` that answers a scripted sequence (200 list, 429 with `Retry-After`, 422, invalid JSON, close) and records method, path, query and headers |
| **F12** | `synthetic_snapshot(kind, posts, source=…)` | new volumetry test | writes a version-1 Catch Up or version-2 Feed Chef snapshot with fixed `created_at`, `saved_at` and distinctive secret-shaped text/handles for the privacy assertions |

### 6.1 Required harness additions (blocking for page tests)

`FakeEngine` in `src/testkit/feedchefkit.py` answers only `process_feed`, so no page
test can answer a recomposition today. The contract the QA tests need:

```python
class FakeEngine:
    refresh_queue: list[RefreshBatch]      # replaced, not consumed, by shared mode
    recompose_calls: list[dict]            # recipe, candidates snapshot, visible_ids,
                                           # newest_scope_id, cursor, has_more, count,
                                           # variant, page_index, cook_id
    def refresh_candidates(...):           # delivers from GLib.idle_add, like the real one
    def refresh_candidates_sync(...):      # raises instead of on_error
    refresh_fail: bool                     # next recomposition errors
```

`RefreshBatch` carries `items`, `has_more`, `cursor`, `newest_scope_id`, `deltas`,
`candidate_count`, `evictions`, `soft_errors`, `meta`, `logger`, mirroring
`refresh.RefreshResult`. WP4 built this locally as `RefreshEngine` in
`test-feedchef-refresh-ui.py` (it holds `refresh_calls`, a held answer and a
`result`); it belongs in `src/testkit/feedchefkit.py` so `feedchef cache`, `feedchef
ui` and `feedchef experience` can use it instead of falling back to `cook()`.

## 7. Test catalogue

### 7.1 Candidate pool (`FC-CAND`)

Owner: `src/test-feedchef-candidates.py` (registered as `feedchef candidates`,
display-free, `test_env`, timeout 60). It imports `src.postcache` only to compare the
cap.

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-CAND-01 | — | unit | F3, AST of `candidates.py` | `candidates.py` imports only `sys.stdlib_module_names`; a subprocess with a `gi`-blocking `sys.meta_path` imports `CandidatePool`, extends `[{'id':'2'},{'id':'1'}]`, round-trips a snapshot, discards `'2'`, and prints `no-gi-ok` | same | green (verified) | Fl2 |
| FC-CAND-02 | D3 | unit | F3 | new pool: `len==0`, `cap==DEFAULT_CAP==1000==postcache.MAX_POSTS`, `ordered_statuses()==[]`, `snapshot()==[]`, `evict()==[]`; rejected caps `0,-1,True,1.5,'10',None` each raise `CandidateError`; `CandidateError` is a `ValueError` | same | green | — |
| FC-CAND-03 | UX-R03 | unit | F1/F3 | `extend([3,1,2])` keeps fetch order (not id order), returns `[]`, `len==3`, membership works; `ordered_statuses()` returns a new list each call; snapshot is JSON-stable and `[{'status':…,'origins':['scope']}]` | same | green | — |
| FC-CAND-04 | UX-R03 | unit | F1/F3 | `upsert(id 1, fav=99)` replaces the payload in place, keeps position `[3,1,2]`, returns no eviction; a second origin unions to `['hashtag','scope']`; a repeated origin is not duplicated | same | green | — |
| FC-CAND-05 | UX-R03 | unit | F1/F3 | a batch `[a(old), b, a(new)]` keeps the first position and the last payload, one origin, `[a,b]`; a batch with one unusable status (`{'id':''}`) raises and stores nothing, not even the good first entry | same | green | — |
| FC-CAND-06 | UX-R03 | unit | F1 | rejected candidates: `None, 'x', [], {}, {'id':''}, {'id':None}, {'id':True}, {'id':1.5}, {'id':[]}`; rejected origins: `'', None, 3`; a bad origin on a batch changes nothing | same | green | — |
| FC-CAND-07 | UX-R10 | unit | F3 | `discard('2') is True` and order `[3,1]`; a second discard, `''`, `None`, unknown id are `False`; integer `3` discards text `'3'` | same | green | — |
| FC-CAND-08 | UX-R02 | unit | F1/F3 | `id_key(v) == timelinebase.id_key(v)` for `None,'','10','9','0012',12,3.5,'abc','ABC','0',0,True`; `newest_scope_id` of `['9','10']` is `'10'`; non-numeric sorts after numeric (`'abc'` beats `'999'`); missing/empty ids are skipped; empty page/None is `None`; the mark is `max(ids, key=id_key)` | same | green | — |
| FC-CAND-09 | UX-R03 | unit | F1 | two boosts of post `500` are candidates `9002`,`9001`; `'500' not in pool`; `hidden_statuses({'9002'})==['9001']`; a wrapper payload update replaces `reblog.content`; the boosted post can be a candidate and is hidden apart from its wrappers | same | green | — |
| FC-CAND-10 | UX-R08 | unit | F3 | `hidden_statuses` keeps pool order and wrapper keys, treats a single string as one id (not characters), and `hidden_snapshot(visible)` returns only hidden entries with sorted origins; `hidden_snapshot([]) == snapshot()` | same | green | — |
| FC-CAND-11 | UX-R08 | unit | F3 | JSON round-trip `restore(json.loads(json.dumps(snapshot)))` equals the snapshot; restore **replaces** (an old `'9'` is gone); empty snapshot is valid; a tuple is accepted; the snapshot is a new list of new entry dicts and the pool is unaffected by mutating it | same | green | — |
| FC-CAND-12 | UX-R08 | unit | F3 | 15 malformed snapshots are refused atomically (`not a list`, `None`, entry not a dict, missing `status`/`origins`, status not a dict, no/empty/bool/float id, origins not a list, non-string/empty origin, duplicate id, a good entry before the bad one); a snapshot past the cap is refused; one exactly at the cap restores; after a refusal a good snapshot still applies | same | green | — |
| FC-CAND-13 | UX-R11, D3 | unit | F3 | default cap holds 1,000; inserting `1001` into a pool of `1000..1` evicts `'1'` (the oldest id, even though inserted last); hidden evicted before visible; visible kept when it has the oldest id; a direct `evict()` with every candidate visible still cuts the oldest visible (the pool mechanism; the source lifts the cap before a refresh merge, so this is **not** the policy path — see FC-OVR); a batch reports every eviction in order; `'01'`/`'1'` evicted in insertion order; replacing a payload at the cap evicts nothing | same | green | — |
| FC-CAND-14 | UX-R01, D5 | unit | F3 | 200 seeded mixed operations keep: len ≤ cap, eviction count `max(0, before+added-cap)`, no duplicate evictions, insertion order, JSON stability, sorted origins, the visible/hidden split, `hidden_snapshot` agreement, mark correctness, and a restore round-trip every 20 steps | same | green | — |
| FC-CAND-15 | AC-01/02/03, D5 | unit | F3 | old `[3,2,1]` + delta `[9,8,1(fav=20)]`: membership `{1,2,3,8,9}`, order `[3,2,1,9,8]`, `'1'.favourites_count==20`, mark `'9'`, hidden `[9,8]`, `None`/`[]` delta changes nothing | same | green | — |
| FC-CAND-16 | UX-R03, D1 | unit | F3 | the pool does **not** copy payloads: `ordered_statuses()[0] is payload`; a snapshot's `status` is the same object; mutating the snapshot's status mutates the pool (the documented no-copy contract). This pins the contract the source must respect | same | planned — **decision needed**: if copying is preferred, this test must instead assert isolation | — |
| FC-CAND-17 | UX-R11, D3 | unit | F3 | `evict()` cuts hidden candidates before visible ones, oldest first within each group, and reports the ids in removal order; two ids the key sorts equally keep insertion order. This is the pool's internal cut only: the approved policy boundary is `FC-OVR`, where the source lifts the cap so a refresh never reaches this cut with a visible post to lose | same | green | — |
| FC-CAND-18 | UX-R11, D3 | unit | F3 | when the pool is cut at the cap with both hidden and visible candidates, the hidden ones go first and no visible one is removed while a hidden one remains; the returned list has no duplicate and `len(pool) == cap`; `cap` is propagated to a clone made by `CandidatePool(cap=pool.cap)` | same | planned | — |

### 7.2 Newer-than request shape (`FC-WIRE`)

Owner: `src/test-feedchef-pipeline.py` (registered as `feedchef pipeline`,
display-free, `fatal_test_env`, timeout 60). Existing checks already cover most of
this; the table records the coverage and the additions.

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-WIRE-01 | UX-R02 | unit | `feedchefbridge._params` | `_params(None,40,'123') == {'limit':'40','min_id':'123'}`; `_params('100',40) == {'limit':'40','max_id':'100'}`; `_params('100',40,'123')` raises `ValueError`; an empty `min_id` sends nothing | same | green (verified) | — |
| FC-WIRE-02 | UX-R02 | unit | `_TimelineClient` + `fetch_scope_for` | home → `GET /timelines/home {'limit':'40','min_id':'500'}`; local → `/timelines/public` + `local:'true'`; federated → `/timelines/public` (no `local`); list `42` → `/timelines/list/42`; each returns the client's posts | same | green | Fl7 |
| FC-WIRE-03 | UX-R02 | unit | `make_engine` + `_TimelineClient` | `engine.newer_scope('500',40)` hits `/timelines/home` with `min_id`; `newer_scope(None,40)` sends **no** cursor (bootstrap); `fetch_scope(None,40)` sends no cursor; `fetch_scope('400',40)` sends `max_id` only | same | green | — |
| FC-WIRE-04 | UX-R02 | unit | as FC-WIRE-03 | `engine.newer_hashtag('gnome','500',25)` → `GET /timelines/tag/gnome {'limit':'25','min_id':'500'}`; `fetch_hashtag('gnome',25)` → no `min_id`; a list scope keeps `/timelines/list/42` with `min_id` | same | green | — |
| FC-WIRE-05 | UX-R02, AC-04 | engine | `FeedEngine(fetch_scope=…, fetch_newer_scope=None)` | `newer_scope('500',40)` raises `ScopeFetchError`; `newer_hashtag('gnome','500',40) == []` (soft) | same | green | — |
| FC-WIRE-06 | UX-R02 | unit | `_TimelineClient` | `fetch_scope_for(client, 'home', None, None, 40, min_id='500')` raises `ValueError` **before** any `request_async` call (assert `client.calls == []`); the same through `fetch_scope_for` for `'list'` | same | planned | — |
| FC-WIRE-07 | UX-R02, T2.4 | engine/transport | F2 + a hung scope transport and a 0.5s pantry budget | the request carries a `Gio.Cancellable`; cancel/deadline ends the wait and fetch thread in under 1s; a deadline-cut scope records `scope_truncated == 1` and keeps the newest fetched mark; MLT stays inside the same budget and a cut answer is not cached | `src/test-feedchef-refresh-transport.py` | green (independently verified) | Fl5 |
| FC-WIRE-08 | UX-R02 | harness | `src/golden/api-requests.json` | `api golden` records the recompose refresh request as the same `GET` with `min_id` and no `max_id`; the golden file is updated in the same PR and the diff contains no other request change | `src/test-api-golden.py` owner + golden file | planned | Fl7 |

### 7.3 Recomposition engine (`FC-RC`)

Owner: `src/test-feedchef-refresh.py` (display-free, registered as
`feedchef refresh`, green; final aggregate count in §9). It imports the real
`FeedEngine`, `refresh`, `stages`, `kitchen`, `contract`.

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-RC-01 | D5, UX-R02 | engine | `refresh.advance_mark` | empty delta keeps `'9'`; `None` stays `None`; a delta of `8` keeps `'9'`; `8,10` → `'10'`; `None` + `4,5` → `'5'` | same | green (verified) | — |
| FC-RC-02 | AC-01, UX-R01 | engine | F2 | old `[3,2,1]` + delta `[9,2(fav=100),8]`: ranked set `{1,2,3,8,9}`, exact order `['2','9','8','1','3']` for the fixed fixture; `calls['scope'] == []` (no first page); `calls['newer'] == [('3',40)]` | same | green | — |
| FC-RC-03 | AC-02, UX-R03 | engine | F2 | the item for id `2` in `result.result.items` and in `result.candidates.ordered_statuses()` has `favourites_count == 100`; the input pool still has `2` | same | green | — |
| FC-RC-04 | AC-06, UX-R05 | engine | F2 | `result.result.scope_oldest_id == '1'`, `next_page_max_id == '1'`, `has_more is True`, `result.cursor == '1'`, `result.has_more is True` | same | green | — |
| FC-RC-05 | UX-R02 | engine | F2 | `result.newest_scope_id == '9'` (only from the scope delta); `result.deltas == {'scope':3,'hashtag':0,'focus':0,'retained':3,'new':2,'updated':1}`; `candidate_count == 5`; `evictions == []` | same | green | — |
| FC-RC-06 | UX-R13 | engine | F2 | `kitchen_meta['recomposition']` has `mode == CookMode.RECOMPOSE`, `retained==3`, `candidate_count==5`, `newest_scope_id=='9'`, `cursor=='1'`, `has_more is True`, `cluster_limit == kitchen.CLUSTER_LIMIT == 500` | same | green | — |
| FC-RC-07 | AC-13 | engine | F2 | `result.result.guard['dropped'] == {}` and `guard['protected'] == 3`; the audit `record['recomposition']` has `retained==3`, `delta['scope']==3`, `protected==3`; `record['schema'] == 2`; `validate.structure(record) == []` | same | green | — |
| FC-RC-08 | UX-R07 | engine | F2 | after a recomposition the *input* pool snapshot is byte-identical (same order, same payloads); the worker's pool is a different object (`result.candidates is not pool`) | same | green | — |
| FC-RC-09 | AC-03, D1/D5 | engine | F2 | empty delta + a blocklist that rejects one retained post still recomposes (`ids == ['1','3']`), `deltas['scope']==0`, `new==0`, `newest_scope_id=='3'`, the rejected post remains a candidate (`'2' in result.candidates`), `candidate_count==3` | same | green | — |
| FC-RC-10 | AC-04 | engine | F2 + `broken_newer` | the sync call raises `ScopeFetchError` whose text contains `'scope down'`; `pool.snapshot()` is unchanged; the async call invokes `on_error` with `ScopeFetchError` and `on_done` never runs | same | green | — |
| FC-RC-11 | UX-R02 | engine | F2, four includes | only the first three included hashtags are asked (`[('a','1',40),('b','1',40),('c','1',40)]`); their posts are merged (`{'11','12','13'} <= ranked`); `deltas['hashtag']==3` | same | green | — |
| FC-RC-12 | AC-05 | engine | F2 with raising hashtag + search | the scope success still recomposes (`'3'` present, `deltas['scope']==1`); `soft_errors` contains `hashtag:gnome:…` and `focus:…`; `guard['dropped']=={}`; no exception | same | green | — |
| FC-RC-13 | AC-05 | engine | F2 returning `[{'id':''}]` | a malformed hashtag payload is soft: the page holds `['1']` and `soft_errors` starts with `hashtag:` | same | green | — |
| FC-RC-14 | UX-R02 | engine | F2, focus keywords | More Like This is rerun with the query only (`calls['search']==['coffee']`, every entry a `str`), its post is merged (`'7' in ranked`), `deltas['focus']==1` | same | green | — |
| FC-RC-15 | UX-R04, T3.3 | engine | F2, diversity max 1 per author | the union `[4(x),3(y)]` + `[2(x),1(y)]` ranks to `['1','2']` and `author_counts == {'x':1,'y':1}`; the input order is untouched — diversity is applied once, from empty counts | same | green | — |
| FC-RC-16 | UX-R02, AC-06 | engine | F2, `cursor=None, has_more=False` | the result carries `cursor is None` and `has_more is False`; a recomposition never invents a cursor | same | planned | — |
| FC-RC-17 | UX-R02 | engine | F2, `newest_scope_id=None` (v1 bootstrap) | the engine part is testable now: the scope client is called with `min_id None`; the mark becomes the newest id of the fetched page; the retained candidates remain in the union and are ranked; `deltas['retained']` is the pre-merge count. The page part is green (WP5 reviewed) (the source must pass `None` from a v1 snapshot) | same | engine part `planned`; page part `green (WP5 reviewed)` | Fl2 |
| FC-RC-18 | UX-R02 | engine | F2, `count=25` | `calls['newer']==[('3',25)]` and every hashtag call has `count==25`; the count is the recomposition's, not the source's 40 | same | planned | — |
| FC-RC-19 | UX-R03 | engine | F2, scope `[9,9,10]` | intra-page duplicate ids are deduplicated in the pool; `new + updated == len(delta)` and `candidate_count == retained + distinct new`; the duplicate counts as `updated` (documented behaviour) | same | planned | — |
| FC-RC-20 | AC-04, UX-R07 | engine | F2, scope `[{'id':''}]` | a malformed **scope** payload raises `CandidateError` (hard) and the input pool is unchanged; a malformed hashtag/focus payload is soft (`FC-RC-13`) | same | planned | — |
| FC-RC-21 | UX-R07 | engine | F2 + injected `hide` | a viewer filter (`hide=lambda s: s['id']=='2'`) removes `2` from the page but keeps it a candidate (`D1`); `deltas['retained']` still counts it; the guard drops nothing | same | planned (viewer-filter over retained candidates is in the plan §11.2 and missing) | — |
| FC-RC-22 | D5, §5.1.4 | engine | F2, focus recipe | an empty delta with a fading focus still ranks by the *new* focus weights (assert the order equals the order of the same posts cooked by `process_feed_sync` with the faded recipe); the mark does not move | same | planned | — |
| FC-RC-23 | UX-R11 | engine | F2 + `pool(cap=4)` | `result.evictions == ['3','4']`, `candidate_count==4`, pool ids `{1,2,5,6}`; the metadata `evicted == 2` and `candidate_count == 4` | same | green | — |
| FC-RC-24 | UX-R11, D3/D6 | engine | F2 + 1,000 visible at cap + 5 new | the approved overflow: `candidate_count == 1005`, `evictions == []`, every one of the 1,000 old ids is in `items`, `candidate_cap == 1000`, `pool_cap >= 1005`, and `overflow is True`; the engine never evicts a retained post to make room. See `FC-OVR-01` for the full policy matrix | same | green (verified, 64-check run) | — |
| FC-RC-25 | UX-R07 | engine | F2, `gather_deltas` cancel event | a `cancel` set during the scope fetch raises `InterruptedError` and delivers no `RefreshResult`; no error is reported as a page failure | same | planned (only the async path is covered today) | Fl5 |
| FC-RC-26 | UX-R09 | engine | F2, `variant={'id':'B',…}` | `record['variant'] == tag`, `record['page_index'] == 0`, `record['hop'] == 0`, and the recomposition's `mode` is `RECOMPOSE`; a `page_index=3` recomposition records `variant` absent (not a trial) | same | planned | — |
| FC-RC-27 | UX-R08, §6.1 | engine | F2 | `result.result.scope_items == union payloads` in deterministic order, `hashtag_posts == []` and `more_like_this == []` (a recomposition must not look like a first-page gather to the window); the `recomposition` facts are the only delta description | same | planned — **design decision**: the window/replay path may need the real per-source lists | — |

### 7.4 Protected-visible semantics (`FC-PROT`)

Owner: `src/test-feedchef-refresh.py` (existing blocks) plus `src/feedchef/contract.py`
unit checks in the same file.

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-PROT-01 | AC-13, D6 | engine | F2, heat 50, 7 protected weak + 3 strong | every protected id survives; result set is exactly `1..7`; last heat row `{'requested':50,'used':50,'before':10,'after':7,'protected_kept':2}`; `guard['protected']==7`, `dropped=={}` | same | green | — |
| FC-PROT-02 | UX-R12 | engine | F2 ordinary `process_feed_sync` with the same posts | ordinary heat cut yields `6..10`, row is exactly `{'requested':50,'used':50,'before':10,'after':5}` with **no** `protected_kept`; `guard` has no `'protected'` key | same | green | — |
| FC-PROT-03 | AC-13 | engine | F2, similarity max 1, 3 protected + 9 strong | when the grouping runs: `cluster['status']=='ok'`, `cluster['input']==12`, `clustered==12`, protected all present, `protected_kept==3`, `len(items)==4`; when kmedoids is absent: every post passes and `status=='unavailable'` | same | green | Fl2 |
| FC-PROT-04 | AC-13 | engine | F2, diversity author+instance max 1 | kept set is exactly `{'4','1','2','3'}`; `5` and `6` are cut; `guard['dropped']=={}`, `guard['protected']==3`; protected posts count toward both caps | same | green | — |
| FC-PROT-05 | AC-13, D6 | engine | F2, blocklist `spam` | a protected post the diet rejects is absent from the page and present in the candidates; the other protected post remains | same | green | — |
| FC-PROT-06 | AC-13 | unit | `contract.heat_violations` | rows `[{requested:50,used:50,before:10,after:7,protected_kept:2}]`: ordinary call (no `protected`) → `['heat_count']`; `protected={'1','2'}` → `[]`; a claimed `protected_kept=2` with `after=8` and `protected={'1'}` → `['heat_count']` | same | green | — |
| FC-PROT-07 | AC-13 | unit | `contract.list_violations` | cluster: ordinary flags the second post past the cap; `ListFacts(groups=…, protected={'2'})` → `{}`; instance: ordinary flags the second host; protected → `{}` | same | green | — |
| FC-PROT-08 | §5.1.6 | engine | F2, guard arithmetic | a heat row claiming `protected_kept` greater than the protected posts actually kept produces `dropped['heat_count'] == 1`; the page still returns the unprotected survivors | same | planned | — |
| FC-PROT-09 | §5.1.2 | engine | F2, reach = follows, protected includes an unfollowed author | the protected post is removed by reach before the kitchen; `guard['protected']` counts only protected posts in the result; the audit shows a `reach` removal, not a ranking cut | same | planned | Fl5 |
| FC-PROT-10 | §5.1.2 | engine | F2 + `hide` | a protected post hidden by the viewer filter is removed from the page, remains a candidate, and is **not** counted in `guard['protected']` | same | planned | — |
| FC-PROT-11 | UX-R13 | engine | F2, boost wrappers | a protected carousel/boost wrapper (the wrapper id is in `visible_ids`) survives heat/cluster; the boosted post's id alone does not protect the wrapper; the wrapper is still a candidate | same | planned — boost protection is not covered anywhere | — |
| FC-PROT-12 | UX-R13 | engine | F2, 600 protected of 620 | `cluster['input']==620`, `limit==500`, `clustered==500`, `ungrouped==120`; **all 620** survive (the 100 protected outside the subset pass ungrouped); `protected_kept` counts only those spared inside the subset | same | planned — the existing test has 10 protected and cannot catch this | Fl2 |
| FC-PROT-13 | D4 | engine | F2, similarity, ordinary cook | an ordinary cook's `meta['cluster']` has no `input`/`limit`/`clustered`/`ungrouped`/`protected_kept`; it groups every post, as before | same | planned — pins that D4 is recomposition-only | — |
| FC-PROT-14 | AC-13 | engine | F2, heat 90, all posts protected | no post is hidden (`after == before`), `protected_kept == heat.hidden_count(used,before)`, the guard accepts the row, and the result is unchanged in membership | same | planned | — |
| FC-PROT-15 | UX-R12 | unit | `kitchen.diversity_pass` / `kitchen.apply_heat` | an ordinary call with no `protected_ids` gives the same lists and `removed` maps as before the change (compare against a literal expected map); the recomposition call only adds protection, it does not reorder kept posts | `src/test-feedchef-cluster.py` + refresh test | planned | — |
| FC-PROT-16 | AC-13, plan §5.1.7 | audit | F9 | `recomposition.protected_ids` is the sorted list of protected wrapper ids **present in the combined input**; `protected` equals `len(protected_ids)`; an id missing from the input, a duplicate, or a count that disagrees is refused by `validate.consistency`; the engine test also pins the list for a boost wrapper | `src/test-feedchef-refresh.py` + `bench/feedchefaudit/validate.py` | engine half green (verified); validation half green (WP6 reviewed) | — |

### 7.5 Ordinary guard non-regression (`FC-GUARD`)

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-GUARD-01 | UX-R12 | unit | `contract.heat_violations` | no `protected` argument behaves exactly as before for a valid row, a skipped fallback, a made-without-need fallback and a wrong count | `src/test-feedchef-contract.py` | planned (the new optional argument is currently covered only by the refresh test) | — |
| FC-GUARD-02 | UX-R12 | unit | `contract.ListFacts` default | `ListFacts()` has `protected is None`; `list_violations` with no facts still flags cluster/instance caps | same | planned | — |
| FC-GUARD-03 | UX-R12 | engine | contract fuzz (existing) | the existing `feedchef contract` fuzz is unchanged and still reports `guard dropped == {}` for every generated page; add an explicit assertion that its engine calls never pass `protected`/`cluster_limit` | `src/test-feedchef-contract.py` | planned | — |
| FC-GUARD-04 | UX-R12 | engine | `test-feedchef-promises.py` broken-stage cases | the guard still drops a post a stage breaks, with the same promise id and logger line, when the page is ordinary | `src/test-feedchef-promises.py` | planned | — |
| FC-GUARD-05 | UX-R12 | engine | F2 + deliberate stage bug | with `protected` set, a post that breaks a **hard** promise (diet/reach/viewer/order/freshness) is still dropped; protection exempts only the ranking caps (`heat_count`, `cluster_cap`, `instance_cap`, `author_cap`), never `follow`, `viewer_filter`, `order`, `freshness` | `src/test-feedchef-refresh.py` | planned | — |

### 7.6 D4 clustering bound (`FC-CLUST`)

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-CLUST-01 | D4 | engine | F2, 620 posts, spy on `cluster.run` | `len(seen_ids)==500`; `cluster['limit']==500`, `input==620`, `clustered==500`, `ungrouped==120`; `kitchen.CLUSTER_LIMIT == 500 == refresh.kitchenmod.CLUSTER_LIMIT` | refresh test | green | Fl5 |
| FC-CLUST-02 | D4 | engine | F2, 10 protected near the end | the first 10 ids handed to `cluster.run` are exactly the protected set, in page order; the 11th is the first unprotected page-order post | refresh test | green | — |
| FC-CLUST-03 | D4 | engine | F2, 620 posts, clustering | every protected survives; a post outside the subset survives ungrouped (`'620' in kept`); `candidate_count==620`; no `cluster_cap` removal of an ungrouped post | refresh test | green | Fl2 |
| FC-CLUST-04 | D4 | engine | F2, exactly 500 and 501 posts | at 500 the grouping sees 500 and `ungrouped==0`; at 501 it sees 500 and `ungrouped==1`; the bound is `<=`, not `<` | refresh test | planned | Fl2 |
| FC-CLUST-05 | UX-R12 | engine | ordinary cook with 620 posts | an ordinary cook hands all 620 to `cluster.run` (no subset) — D4 is a recomposition rule | `src/test-feedchef-cluster.py` | planned | Fl2 |

### 7.7 Cursor, `has_more`, counts, mark (`FC-PAGE`)

The engine part is testable now; the source part is green (WP4 reviewed).

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-PAGE-01 | AC-06, UX-R05 | engine | F2 | recomposition with `cursor='1', has_more=True` returns the same pair even when the union is 1,000 posts and the kitchen keeps 15; `cursor` never becomes the union's oldest id | refresh test | green | — |
| FC-PAGE-02 | AC-06 | engine | F2, all posts hard-filtered | `result.items == []`, `cursor == '1'`, `has_more is True`; a caller must not compute `next_page_max_id` from an empty page | refresh test | planned | — |
| FC-PAGE-03 | UX-R05 | source | F4 + F5 | after an accepted recomposition, `source.cursor` and `source.has_more` equal their pre-refresh values, and the next `fetch({'max_id': cursor})` calls `fetch_scope(cursor, 40)` with the **same** cursor | `src/test-feedchef-cache.py` (or new `test-feedchef-refresh-source.py`) | green (WP4 reviewed) | Fl3 |
| FC-PAGE-04 | UX-R04 | engine | F2, two authors, diversity | `author_counts` and `instance_counts` are recomputed from the union, not merged with the session's; a session count of `{'x':1}` cannot make a second `x` post disappear | refresh test | green | — |
| FC-PAGE-05 | UX-R07 | source | F4, failing recomposition | `source.cursor`, `has_more`, `author_counts`, `instance_counts`, `scores`, `shown`, `fire_ids`, `last_audit` and the snapshot on disk are all unchanged; the visible model is unchanged | F4/F5 | green (WP4 reviewed) | Fl3 |
| FC-PAGE-06 | UX-R11 | engine | F2, pool cap 4 | `candidate_count == len(result.candidates) == 4`; `deltas['retained'] + deltas['new'] == before_eviction_count`; `len(evictions) == before + new - cap` (when positive) | refresh test | green | — |
| FC-PAGE-07 | UX-R02, §9 | engine | F2, two refreshes | refresh 1 mark `'9'`; refresh 2 whose scope returns only `8` keeps `'9'`; a server returning an older id never moves the mark back; `mark` is monotonic under `candidates.id_key` | refresh test | planned | — |
| FC-PAGE-08 | §9 | engine | F2, scope returns `[9]` but the diet rejects it | the mark advances to `'9'` (`result.newest_scope_id == '9'`) even though `items` does not contain `9` | refresh test | planned | — |
| FC-PAGE-09 | D3/D6, UX-R11 | source/page | F4 + 1,000 visible @ cap | the overflow is carried by the source: after an over-cap result, `len(source.candidates) == 1001` and the oldest visible id is still there; `snapshot_state()['candidate_count'] == 1001` and `['overflow'] is True`; a later refresh ranks the whole pool. Persistence is covered by `FC-OVR-07/08` | `src/test-feedchef-refresh-ui.py` | green (pool/snapshot and the disk-skip half, now in `feedchef cache`) | Fl3 |
| FC-PAGE-10 | UX-R09, §6.4 | source | F4 | an accepted recomposition resets the cook session (`cook_id` new, `page_index == 0`, `author_counts == {}` before, recomputed after) and keeps `stalled`; a failed one changes none of them | F4 | green (WP4 reviewed) | Fl3 |
| FC-PAGE-11 | UX-R07 | engine | F2, `has_more=True, cursor=None` | the result reports `has_more` exactly as passed, but a source that ANDs it with the cursor reports `False`; the test pins that a recomposition with no cursor must not claim more pages | refresh test | planned | — |
| FC-PAGE-12 | AC-06 | page | F4 + F5 | after `page.refresh()` lands, `page.load_older()` (or a scroll to the end) sends `max_id` equal to the pre-refresh cursor and the older page appends below the recomposed list without duplication | `src/test-feedchef-refresh-ui.py` (new) | green (WP4 reviewed) | Fl3 |

### 7.8 Cancellation and supersession (`FC-CANCEL`)

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-CANCEL-01 | AC-11, UX-R07 | engine | F2, slow scope fetch + `engine.cancel()` | no `on_done`, no `on_error`, `done == [] and errors == []`; the released fetch result is discarded | refresh test | green | Fl5 |
| FC-CANCEL-02 | AC-11 | engine | F2, two overlapping refreshes | only the second `on_done` runs; the first never does; the second result contains the second delta (`'9'`), not the first (`'99'`) | refresh test | green | Fl5 |
| FC-CANCEL-03 | AC-11 | engine | F2 + deferred `ui_idle` (queue the callback, do not call it) | cancel **after** the worker's `cancel.is_set()` check but **before** the queued idle runs: the idle must re-check and not deliver. Today `refresh_candidates` wraps `on_done` without a re-check, so this is expected red | refresh test | green (the idle re-checks `cancel`; DEF-03 closed) | Fl3 |
| FC-CANCEL-04 | AC-11 | source | F4, two refreshes | the superseded `Gio.Task` is answered exactly once (`return_error_if_cancelled` or a silent drop), the newer page applies, and `source._active` is the newer cook only | F4 | green (WP4 reviewed) | Fl3 |
| FC-CANCEL-05 | UX-R07 | page | F4/F6, `page.refresh()` then `page.close_requests()` | the page is freed (`freed(weakref.ref(page))`), no toasts/error page are shown by the late answer, and no `feedchef-refresh` thread remains after `engine.shutdown()` | `src/test-feedchef-refresh-ui.py` | green (WP4 reviewed) | Fl8 |
| FC-CANCEL-06 | AC-11 | page | F4, recompose held, then a recipe edit/cook | the recompose result is dropped; the new cook's list is shown; `page.source.cook_audits()` has no cancelled recomposition record | `src/test-feedchef-refresh-ui.py` | green (supersede/drop covered) | Fl3 |
| FC-CANCEL-07 | UX-R05 | engine | F2, cancel during the MLT stagger | `InterruptedError`, no result, and the pantry's `_mlt_cache` is not left holding a partial query set (assert cache keys unchanged) | refresh test | planned | Fl5 |
| FC-CANCEL-08 | — | harness | F2 + `engine.shutdown()` during a refresh | `shutdown()` returns; no unhandled exception is logged at `ERROR` (capture the `babble.feedchef` logger); the executor is shut down; a late fetch raises only inside the worker | refresh test | planned | Fl5 |

### 7.9 Cache v1/v2 and source state (`FC-CACHE`)

Owner: `src/test-postcache.py` (v2 format, display-free, registered) and
`src/test-feedchef-cache.py` (controller, display, registered) — or a new
`test-feedchef-refresh-cache.py` to keep the integration cases together.

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-CACHE-01 | UX-R08 | unit | `postcache.save/load` | `VERSION == 2`; the file's `version == 2`; `posts` holds the visible post once; `source.hidden_candidates` holds only the hidden entry; a load returns `version == 2` and the same `source` | `src/test-postcache.py` | green (verified) | Fl6 |
| FC-CACHE-02 | AC-12 | unit | raw v1 file | a `version:1` snapshot loads with `version == 1`, its posts and source; a v1 with no `source` loads; a stale v1 is a miss and is removed | same | green | Fl6 |
| FC-CACHE-03 | AC-12 | unit | v1 file + save | the first save after a v1 hit writes version 2, keeps `saved_at` (the list's age), and the file reloads as 2 | same | green | Fl6 |
| FC-CACHE-04 | UX-R08 | unit | raw files | versions `0,3,'2',True` are misses; `newest_scope_id` values `True,False,1.5,'',[],{}` are misses; absent, `None`, text and integer marks load | same | green | Fl6 |
| FC-CACHE-05 | UX-R08 | unit | raw files | `hidden_candidates` that is not a list, text, bare statuses, non-dict entries, missing status/origins, bad status/id, bool/float id, non-list origins, non-string/empty origin, a good entry before a bad one: each is a miss; empty list, `None`, a numeric id with empty origins, extra members and a boost wrapper load | same | green | Fl6 |
| FC-CACHE-06 | UX-R08 | unit | save | saving a source with a boolean mark or a damaged hidden entry raises `ValueError` and leaves the previous good snapshot intact | same | green | Fl6 |
| FC-CACHE-07 | D7 | unit | save/load | TTL, `forget`, `forget_account` and `epoch` behave the same for v1 and v2 | same | green | Fl6 |
| FC-CACHE-08 | UX-R08, D1 | source | F5 + F3 | `source.snapshot_state()` includes `newest_scope_id`, `hidden_candidates` (the pool's `hidden_snapshot(visible ids)`), `candidate_count` and `overflow`; it does **not** repeat visible posts; at the cap `candidate_count == 1000`, `overflow is False`, and an over-cap pool reports `overflow is True` | `src/test-feedchef-refresh-ui.py` | green (verified in that file; not yet registered) | Fl3 |
| FC-CACHE-09 | AC-07, D1 | source | F5 | `restore_state()` rebuilds the pool from the visible posts (origin `cache`) plus `hidden_candidates`; a v1 snapshot yields a pool of the visible posts and `newest_scope_id is None`; the pool is usable for a refresh without a request | same | green (verified in that file) | Fl3 |
| FC-CACHE-10 | UX-R08 | source | damaged source dict | a malformed candidate state (bad origins, duplicate id, pool over cap, visible id with no payload) raises **before** mutating any state; the page falls back to a cook and the file is forgotten (no half-restored page) | same | green (the source refuses/trims before mutating; the page falls back to a cook) | Fl6 |
| FC-CACHE-11 | UX-R08 | source | v2 snapshot | a visible id that also appears in `hidden_candidates` is not counted twice; the restored pool has unique ids and `len(pool) <= cap`; `postcache.load` may pass it and the pool must reject or dedupe with the visible payload winning | same | planned (no explicit test yet) | Fl6 |
| FC-CACHE-12 | UX-R08 | unit | 1,000 candidates, 1,000 visible | snapshot's `posts` + hidden total is exactly the visible list (no hidden), and the JSON is at most ~500 KB (plan §10.2); with 950 visible + 50 hidden the total is 1,000 | `src/test-postcache.py` | planned | Fl6 |
| FC-CACHE-13 | AC-12 | page | F4/F5 | a v1 restore then `page.refresh()`: the scope call has **no** `min_id`, the union of the retained posts and the fetched page is ranked, the result keeps the visible posts (subject to hard filters), and the next save writes version 2 | `src/test-feedchef-cache.py` | green (WP5 reviewed) | Fl3 |
| FC-CACHE-14 | UX-R08 | page | F4/F5 | a v2 restore then refresh: the scope call has `min_id == newest_scope_id`; the hidden candidates take part in ranking; the saved snapshot after the refresh carries the new mark and candidates | same | green (WP4/WP5 reviewed) | Fl3 |
| FC-CACHE-15 | UX-R11 | page | F5, signature spy | a refresh that changes only candidate state (mark and hidden posts; visible list and counts identical) still writes the snapshot. Today `CacheController._signature` compares rows, `cursor`, `has_more`, `stalled` only, so this is expected red | `src/test-feedchef-cache.py` | green (signature covers mark, hidden pool and overflow; DEF-05 closed) | Fl6 |
| FC-CACHE-16 | AC-08 | page | F4/F5 | after an A/B arm's page or recomposition, `source.cacheable is False`, the previous normal snapshot is unchanged, and no arm page is written | `src/test-feedchef-cache.py` | planned (existing test covers a cook, not a refresh) | Fl6 |
| FC-CACHE-17 | T4.7 | page | F5, restore held then refresh | a restore that answers after a recomposition started is dropped (`_restore_generation`); it cannot overwrite the recomposed list | `src/test-feedchef-cache.py` | green (WP4 reviewed) | Fl3 |
| FC-CACHE-18 | UX-R07 | page | F5 + failing recomposition | the last good snapshot is still loadable and unchanged after a failed refresh; a subsequent reopen restores it | same | green (failure keeps the prior snapshot) | Fl6 |
| FC-CACHE-19 | AC-09/10 | page | F5 + stream delete/edit | the saved snapshot after a stream delete does not contain the hidden candidate; after an edit the hidden candidate carries the edited payload; `newest_scope_id` is unchanged | same | green (WP4/WP5 reviewed) | Fl3 |
| FC-CACHE-20 | D1 | page | F5, a hidden candidate that a new hard filter rejects | on restore it remains a candidate (not visible), and it can re-enter the visible list if the filter is relaxed and a refresh runs | same | planned (no explicit test yet) | Fl6 |
| FC-CACHE-21 | UX-R11, D3 | page | F5, over-cap pool | **superseded by the approved overflow policy**: the disk cache is not written while `candidate_count > 1000`, so a snapshot never carries an in-memory overflow; the model-only-row question is no longer a cap question. The persistence assertions live in `FC-OVR-07/08` | same | withdrawn (replaced by FC-OVR-07/08; the visible-model ordering bug is DEF-17) | — |
| FC-CACHE-22 | UX-R11, D3 | page | F5, 1,002-row visible model + over-cap pool | the flush checks `candidate_count`/`overflow` **before** `len(posts) > MAX_POSTS`: it does not call `postcache.forget`, leaves the last good snapshot byte-identical, writes nothing, and leaves `_last_signature is None`; the 1,002-row model is not truncated for the file | `src/test-feedchef-cache.py` | green (DEF-17 regression) | Fl6 |

### 7.10 A/B experiments (`FC-AB`)

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-AB-01 | AC-08, UX-R09 | engine | F2 + `variant` + optimizer state | the whole union is ranked by the arm's recipe: `record['recipe']['id']` is the arm's, every candidate was scored with it, and `record['variant']['id'] == 'B'` (or A) | `src/test-feedchef-refresh.py` | planned | — |
| FC-AB-02 | AC-08 | engine | as above | exactly one record with `page_index==0 and hop==0 and outcome=='ok' and variant==tag`; a second page of the same refresh (page_index>0) has no variant | refresh test | planned | — |
| FC-AB-03 | AC-08, §9 | unit | `optimizer.record_result` | calling it twice with the same tag: the first changes state (`log` grows by 1), the second returns the same object (`new is state`), log unchanged; a stale `tag.n` is rejected | `src/test-feedchef-optimizer.py` | planned (collision risk explicitly named in §9) | — |
| FC-AB-04 | AC-08 | page | F4 + experiment fixture | two refreshes superseding each other: the optimizer's trial log grows by exactly 1; the superseded page's record is `cancelled`/never scored | `src/test-feedchef-experiment-ui.py` | planned | Fl3 |
| FC-AB-05 | AC-08 | page | F5 | an arm's recomposition is not written to the user's cache (`source.cacheable` false); the normal recipe's snapshot is byte-identical before/after | `src/test-feedchef-cache.py` | planned | Fl6 |
| FC-AB-06 | D2 | page | F4 | a recipe edit during an experiment ends it and the next refresh cooks the reader's recipe (no `variant`); a peek and an older page never consume a trial | `src/test-feedchef-experiment-ui.py` | planned | Fl3 |

### 7.11 Peek and window interactions (`FC-PEEK`, `FC-WIN`)

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-PEEK-01 | T4.6, UX-R12 | source | F4 + `peekkit` | a held peek is invalidated when a recomposition starts: `source._peek_token is None`, `source.peeked is None`, `source._rev` incremented, `peek_listener(None)` called | `src/test-feedchef-peek.py` | green (the refresh path invalidates a held peek) | Fl3 |
| FC-PEEK-02 | T4.6 | page | F4 + `PeekEngine` | a peek result that lands after the recomposition applied is dropped (`rev` mismatch) and its logger is discarded; the recomposed list is unchanged | same | green (registered `feedchef refresh ui`) | Fl3 |
| FC-PEEK-03 | D2 | page | F4, merged peek then refresh | `merged_peek_ids` is empty after an accepted refresh; a peek row absent from the candidates does not come back; a peek row present in the candidates is ranked normally | same | green (registered `feedchef refresh ui`) | Fl3 |
| FC-PEEK-04 | D2 | page | F4 + timer | while a recomposition is in flight, `peek.on_auto_refresh()` returns without calling `source.peek` (page `is_loading()` is true during it); after it lands the 5-minute timer remains armed and unchanged | same | green (registered `feedchef refresh ui`) | Fl3 |
| FC-WIN-01 | T4.6 | page | F4 + window fixture | a pending window emission is cleared when a recomposition starts (`window_ctl.pending is None`) and its token no longer applies; a late emission does not replace the recomposed list | `src/test-feedchef-refresh-ui.py` | planned (no explicit case yet) | Fl3 |
| FC-WIN-02 | T4.6 | page | as above | `page.has_window_pending is False` after a refresh; the new-posts pill is not showing a stale window count | same | green (registered `feedchef refresh ui`) | Fl3 |
| FC-WIN-03 | UX-R12 | engine | F2 + window fetch spy | a recomposition does not start a second time-window fetch (`source._window_running`/token unchanged or reset, never duplicated); a window emission landing before the refresh is either applied first or dropped, never interleaved | same | planned (no explicit window-fetch test) | Fl5 |
| FC-WIN-04 | UX-R12 | page | F4 | after a refresh, scrolling to the top applies no stale emission and the reading position does not jump (assert `vadjustment.get_value()` within the pre-refresh value ± 1 row) | same | planned (no focus-row/accessible-name assertion yet) | Fl4 |

### 7.12 Streamed edit and delete (`FC-STREAM`)

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-STREAM-01 | AC-09, UX-R10 | page | F4/F5 | `page.on_stream_delete('00002')` removes `2` from the visible model **and** from `source.candidates` (`'2' not in pool`); a later refresh cannot bring it back | `src/test-feedchef-refresh-ui.py` | green (WP4 reviewed) (pool removal) | Fl3 |
| FC-STREAM-02 | AC-09 | page | F4/F5 | after the delete, `source.scores.get('2') is None`, `source.fire_ids` has no `2`, `source.shown` has no `2`, and the next snapshot's `posts + hidden` has no `2` | same | green (registered `feedchef refresh ui`) | Fl3 |
| FC-STREAM-03 | AC-10, UX-R10 | page | F4/F5 | `page.on_stream_status_update(edited)` updates the candidate payload; a refresh over the union uses the edited payload (assert `favourites_count`/`content`/`edited_at` in the ranked item) and the row keeps its `StatusItem` identity | same | green (registered `feedchef refresh ui`) | Fl3 |
| FC-STREAM-04 | AC-10 | page | F4/F5 | an edit of a **hidden** candidate updates the pool only (no visible row created); a later refresh that lets it through shows the edited payload | same | green (registered `feedchef refresh ui`) | Fl3 |
| FC-STREAM-05 | AC-09 | page | F4, boost wrapper and boosted id | deleting the boosted post's id removes the wrapper row and both ids from the pool; deleting the wrapper id removes only that timeline entry; semantics match `TimelineModel.remove_status` | same | green (boost delete/update covered by `feedchef refresh ui`) | — |
| FC-STREAM-06 | UX-R10 | page | F4, refresh held then a stream event | the stream event is applied after the landing (not lost, not overwritten): final list reflects both; no duplicate row | same | green (registered `feedchef refresh ui`) | Fl3 |

### 7.13 Model application (`FC-MODEL`)

Owner: `src/test-timeline.py` (existing checks; owner of `TimelineModel`).

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-MODEL-01 | UX-R06 | unit | `TimelineModel` | `replace_ordered` keeps every `StatusItem` object identity and emits `changed` only for rows whose payload differs (`rebound == [plain, boost]` for a changed plain and boost, not the unchanged third) | same | green (verified) | — |
| FC-MODEL-02 | UX-R06 | unit | as above | the updated row's `content`, `favourite_count`, `favourited` and `raw['edited_at']` are the new values; `ui['expanded']`, `ui['filter_shown']`, `ui['source_tag']` survive; `translation` is `None` | same | green | — |
| FC-MODEL-03 | UX-R06 | unit | as above | a boost keeps booster/inner split: `is_boost`, `boost_line == 'Other'`, `status_id == '00900'`, outer `favourites_count == 5`, inner `content`, `favourite_count == 7`, `ids() == {'00900','00060'}`; `insert_new` still dedupes | same | green | — |
| FC-MODEL-04 | UX-R06 | unit | `BoostCarouselItem` | a reused carousel is the same object, takes the new boosts and wrappers, emits `changed` once, and `insert_new` dedupes against the refreshed `wrapper_ids()` | same | green | — |
| FC-MODEL-05 | UX-R06 | unit | payload identity | `replace_ordered([same_dict])` emits no `changed` and performs no splice; two equal-but-distinct dicts are payload-equal and also do not rebind | same | planned | — |
| FC-MODEL-06 | UX-R06 | unit | field removal | replacing `{'id','content','poll'}` with `{'id','content'}` removes `poll` from `raw` (whole-payload replacement, not merge) | same | planned — pins the "full payload" contract | — |
| FC-MODEL-07 | UX-R06 | unit | type change | a plain post becoming a boost (or the reverse) is a new item, not a reused `StatusItem`; the old row is removed | same | planned | — |
| FC-MODEL-08 | UX-R06 | unit | 1,000 rows, identical order | `replace_ordered` of the same order makes zero splices (`items-changed` count 0) and no `changed` emissions | same | planned | Fl1 |

### 7.14 Audit, replay and evaluation (`FC-AUDIT`)

Owner: `src/test-feedchef-audit.py` (record, display-free), `src/test-feedchef-audit-ui.py`
(Kitchen Report), `bench/feedchefaudit/selfcases.py` + `selfcheck.py`.

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-AUDIT-01 | UX-R13, §6.1, FC-OVR | audit | F9 | the record has a top-level `recomposition` object with `mode == 'recompose'`, `retained`, `delta` (scope/hashtag/focus/retained/new/updated), `candidate_count`, `candidate_cap`, `pool_cap`, `disk_cap`, `overflow`, `persistable`, `previous_scope_id`, `newest_scope_id`, `protected`, `protected_ids`, `cursor`, `has_more`, `cluster_limit`, `evicted`, `evicted_ids`, `soft_errors`, the deterministic `input` (id + origins per post) and `origin_counts`; all count fields are `int`, ids are strings, `soft_errors` a list of `str`, and `input` covers the combined candidates in order | `src/test-feedchef-refresh.py` | green (verified; 64-check run) | — |
| FC-AUDIT-02 | §6.5 | audit | F9 | `schema == 2`, `engine_rev == auditconst.ENGINE_REV` (5) and unchanged; `validate.structure(record) == []`; `validate.consistency(record) == []` for a default-recipe recomposition | same | green | — |
| FC-AUDIT-03 | T6.2 | audit | F9, v2 restore | a post retained from a v2 cache keeps origin `cache`; a post the refresh scope fetched has `scope`; a hashtag candidate has `hashtag`; a focus candidate has `focus`; the union's per-post origins are in `recomposition.input[]` with `origin_counts`; a retained post that the scope delta also returned says both origins (`cache` + `scope`). A post that came from an earlier scope cook is `scope`, which is accurate, not a false label | refresh test + `auditbuild` owner | engine half green (verified: `cache` origin kept); full record/UI green (WP6 reviewed) | — |
| FC-AUDIT-04 | T6.2 | audit | F9 | `recomposition.input` is the exact union in deterministic order and `sources` groups it by origin; `summary.raw_fetched == len(slots)`; `summary.pantry_in == selected + sum(by_reason)`; a retained post is distinguishable from a delta post | same | green (verified) | — |
| FC-AUDIT-05 | T6.3 | audit | F9 + `replay.replay` | a protected heat recomposition record replays **identical** (`Result.status == 'identical'`) through `_run_recomposition`, with the same order, scores, guard result, `cursor_out`, `has_more`, `newest_scope_id`, `protected_ids` and overflow facts; a record with no `input`, an input that is not every post, or a duplicate id raises `LogError`, not a mismatch | refresh test + `bench/feedchefaudit/replay.py` | green (verified `replay: identical`; 264-check self-test) | Fl2 |
| FC-AUDIT-06 | T6.3 | audit | existing records | every existing page/peek/window record still replays identically (the self-test's 40 seeds, `peek_cases`, `new_cases`, `heat_cases`) | `selfcheck` / `feedchef audit` | green (existing) | Fl2 |
| FC-AUDIT-07 | T6.4, FC-OVR | audit | tampered records | `validate` rejects: missing `recomposition`, `mode` not `'recompose'`, negative/float counts, `newest_scope_id` not a scalar, `candidate_count` not the input length, `protected_ids` not in the input or duplicated, `protected` not its length, `overflow`/`persistable` disagreeing with the caps, `pool_cap < candidate_count`, `evicted` not the ids it removed, `origin_counts` not the per-origin tally, unknown `soft_errors` type; each fails with a stable message, not a traceback | `bench/feedchefaudit/selfcases.py` + `validate.py` | green (264 self-test checks) | — |
| FC-AUDIT-08 | T6.4 | audit | F9 + `evaluate` | a protected heat recomposition passes `evaluate` (`overall() == 'PASS'`) with `heat`, `removal_reasons`, `cluster`, `order`, `promises`, `guard` and `record` all PASS. A 620-post D4-partial record also PASSes: the evaluator expects `min(count, 500)` clustered entries and `count - expected` ungrouped entries, and allows a protected post past a cap only when the record's `protected_kept`/`protected_ids` justify it | `bench/feedchefaudit/evaluate.py` + `clustereval.py` | green (verified probes: protected heat `overall PASS`; D4 partial `cluster PASS`, `record PASS`) | Fl2 |
| FC-AUDIT-09 | T6.1 | ui | F6 + Kitchen Report | the report distinguishes a recomposition from a first-page cook: retained/delta/candidate counts, the newer mark, the protected count and the cap/eviction status are readable; `Why This Post` on a retained post does not call it newly fetched | `src/test-feedchef-audit-ui.py` | planned (the report does not show the facts yet) | Fl4 |
| FC-AUDIT-10 | §10.2 | audit | F9, 1,000 candidates | audit capture p95 stays ≤5 ms per page (the existing gate) with a recomposition over 1,000 candidates; the record size is bounded and no text is duplicated in the sidecar | `src/test-feedchef-audit.py` | planned | Fl1 |
| FC-AUDIT-11 | UX-R07 | audit | F9, cancelled refresh | the record is `outcome.status == 'cancelled'`, has no `outputs.order` and no post with `rank >= 0`; `validate.consistency` accepts it | refresh test | planned | — |
| FC-AUDIT-12 | §6.5 | audit | old record | an old schema-2 record (engine rev 5) still loads and evaluates; `replay` without `--force` refuses a bumped `ENGINE_REV` with a clear message, and `--force` replays | `feedchef audit` self-test | planned | — |
| FC-AUDIT-13 | T7.3 | audit | CLI | `python3 bench/feedchef_audit.py self-test` exits 0 with **264 `ok -` checks**, including protected heat, D4-partial evaluate/replay, partial-record verdicts (`--allow-partial`), tamper cases and the recomposition record; `show`, `evaluate` and `replay` on a recomposition log exit 0 | `bench/feedchefaudit/selfcheck.py` | green (verified: 264 ok, exit 0) | Fl2 |

### 7.15 Page states: spinner, focus, announcement, error, empty, a11y (`FC-UI`)

Owner: `src/test-feedchef-refresh-ui.py` (display, `fatal_test_env`, timeout 90),
reusing `feedchefkit` and `peekkit`. It has 72 checks and is registered as `feedchef
refresh ui` (`fatal_test_env`, timeout 90); it keeps `feedchef ui` reviewable and stops
the existing refresh assumptions from being silently rewritten.

The start/completion contract is the [UX checklist](../feed-chef-refresh-ux-checklist.md)
R3/R11/R22 and §5; these are the exact strings and the only messages allowed:

| Moment | Condition | Signal | Exact string |
|---|---|---|---|
| Start | every trigger (pull, Ctrl+R, F5, stale reopen), once per refresh, page mapped | `feedback.announce(page, …)`, `MEDIUM` | `Refreshing posts` |
| Completion | genuinely new posts actually shown, reader at the top (≤ 24 px) | announcement | `%d new post` / `%d new posts` (reused) |
| Completion | genuinely new posts actually shown, reader scrolled down | toast | `%d new posts` (reused entry, toast context) |
| Completion | no genuinely new posts shown (empty delta, all new filtered, or only retained hidden posts resurfaced) | toast | `No new posts` |
| Completion | failure (scope/deadline) with rows | toast + `_Try Again` button | `Could not refresh this recipe` |
| Completion | failure with no rows | error page + `Try Again` | the existing error-page copy, no toast |

Rules: one start announcement and exactly one completion message per refresh (a toast
counts as one and announces itself); the start is not throttled by the new-posts
interval; supersede speaks once for the pair; a soft hashtag/MLT failure produces no
toast and no announcement naming the tag; the peek pill keeps `%d New Post Worth
Seeing` and is hidden while the refresh spinner is up.

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-UI-01 | UX-R01, checklist R2 | page | F4/F6 | the one overlay spinner is shown for **every** trigger: pull, **Ctrl+R**, **F5** and the stale-cached-list reopen; with the answer held, `refresh_revealer.get_reveal_child()` is True and `refresh_spinner.get_spinning()` is True while the old ids are still shown; afterwards neither is (success, failure, cancellation, supersede, disposal); `_pull_done` ran exactly once per refresh and the pill is hidden while the spinner is up | `src/test-feedchef-refresh-ui.py` | green (one spinner for the shared `refresh()` path) | Fl3 |
| FC-UI-02 | UX-R01 | page | F4/F6 | a refresh never shows the full-screen `loading` page and never calls `TimelineModel.clear()` (monkeypatch `clear` to count): `cleared == []`, `stack.get_visible_child_name() == 'list'` throughout; the first load still shows `loading` | same | green (registered `feedchef refresh ui`) | Fl3 |
| FC-UI-03 | UX-R06 | page | F4/F6 | the ids visible at refresh start keep their `StatusItem` objects (`is` identity) and row widgets; the model's `items-changed` signals are minimal splices (no signal with `position=0, removed=n` for the whole list) | same | green (identity covered by `feedchef refresh ui`) | Fl4 |
| FC-UI-04 | AC-02 | page | F4/F6 | an updated duplicate shows the new counts/text in the same row after the refresh; the row's expanded/CW state survives; no duplicate row | same | green (payload update covered by `feedchef refresh ui`) | Fl4 |
| FC-UI-05 | AC-04, checklist R14/R15 | page | F4 + `refresh_fail` | a scope failure keeps the list (`ids` unchanged), leaves `stack` on `list`, and shows exactly one toast titled `Could not refresh this recipe` with the action `_Try Again` (access key read back from the label); the button starts a new refresh; no error page while rows exist; no raw exception/traceback; `source.cursor`/`has_more`/counts/focus/snapshot unchanged; with **no** rows the error page with `Try Again` is shown and no toast is added | `src/test-feedchef-refresh-ui.py` | green (exact `Could not refresh this recipe` + `_Try Again`; DEF-13 closed) | Fl3 |
| FC-UI-06 | D5, checklist R6 | page | F4, focus recipe | a **successful** refresh fades the weights, saves the recipe, and the fake engine's `recompose_calls[-1]['recipe']` has the faded weights, with the banner in step; a **failed/cancelled** refresh leaves the weights, the saved recipe and the banner exactly as they were (the fade is part of the transaction, not applied before the answer) | `src/test-feedchef-refresh-ui.py` | green (the fade commits only with an accepted result) | Fl3 |
| FC-UI-07 | a11y, checklist R3/R11/R22 | page | F4 + `feedback.announce` spy + `TOASTS` | **start**: exactly one `Refreshing posts` announcement at `MEDIUM` per refresh, at the moment the request starts, not once per source fetch, not through the new-posts throttle, and none when the page is not mapped. **completion**: exactly one message per the checklist table — top (≤24 px) and genuinely new posts actually shown: `%d new post` / `%d new posts` announcement; scrolled down and genuinely new posts shown: `%d new posts` toast; no genuinely new posts shown: `No new posts` toast; failure: `Could not refresh this recipe` toast. A toast counts as one spoken message and is not announced a second time by the page; supersede speaks one message for the pair; a soft hashtag/MLT failure produces no toast and no announcement naming the tag | `src/test-feedchef-refresh-ui.py` | green (exact start/completion matrix; DEF-13 closed) | Fl3 |
| FC-UI-08 | AC-03 | page | F4, recomposition returns `[]` | the empty page is shown with the correct variant: `paused` only when `source.stalled and items==0`; "Load Older Posts" is visible when the cursor survives; the page does not hop into older pages automatically (no `process_feed(max_id=…)` call) | same | green (registered `feedchef refresh ui`) | Fl3 |
| FC-UI-09 | a11y | page | F4/F6 | keyboard focus stays on the focused row after the refresh when that row survives; if it was removed by a hard filter, focus moves to the list (not to a freed widget); the focused row's accessible name reflects the new payload, with no stale count | same | planned (no focus-row/accessible-name assertion yet) | Fl4 |
| FC-UI-10 | §11.3 | ui | F6, 360 px wide / large text / dark / high contrast | the refresh state renders without ellipsis breakage or overflow: the header and focus banner keep their height, the spinner fits, and no label is clipped (assert measured widths ≤ allocation); run in the four modes via `Adw.StyleManager`/`Gtk.Settings` | same | manual/automation gap (§10.1) | Fl4 |
| FC-UI-11 | AC-04 | page | F4, recomposition fails with no rows (empty restored page) | the error page is shown with a retry action (there is no list to preserve); the spinner is stopped; the toast is not used in addition | same | green (registered `feedchef refresh ui`) | Fl3 |
| FC-UI-12 | UX-R12 | page | F4/F6 | a second `pull_refresh()` while one is in flight is ignored (one recomposition call, one spinner); a pull while a first load is out is refused as today | same | green (registered `feedchef refresh ui`) | Fl3 |
| FC-UI-13 | UX-R12 | page | F6, scrolled window | a refresh at a non-zero scroll position does not jump to the top (`scroll_to_top` is not called; spy) and the `vadjustment` value changes by no more than the inserted rows above the viewport would require; the reader's top-most visible post is still visible | same | planned (no focus-row/accessible-name assertion yet) | Fl4 |
| FC-UI-14 | T7.6, checklist §5 | harness | `ui strings`, `po check pt_BR` | the new strings are exactly `Refreshing posts`, `Could not refresh this recipe` and `No new posts`, plus the reused `_Try Again`, `%d new post` / `%d new posts` and `%d New Post Worth Seeing` / `%d New Posts Worth Seeing`; each has a `# Translators:` comment, uses `…` only where input follows, has no generic label or British spelling, is in `po/POTFILES.in`, and the pt-BR catalogue compiles | `src/test-ui-strings.py` + `po/` | green (the new strings are in `po/POTFILES.in` and the catalogue) | — |
| FC-UI-15 | T6.1 | ui | F6 | `Why This Post` on a retained post opens the recomposition record (not "no audit") and the Kitchen Report's page count includes the refresh once | `src/test-feedchef-audit-ui.py` | planned (the report does not show the facts yet) | Fl4 |
| FC-UI-16 | UX-R07 | page | F4/F6 | a page closed during a refresh is freed (`freed(weakref.ref(page))`), shows no toast/error, and its cache controller has no debounce timer left (`page.cache._debounce == 0`); `release_widgets(globals())` at the end | same | green (the close path is covered) | Fl8 |
| FC-UI-17 | AC-07, D2, checklist R18/R19 | page | F5, snapshots 1 and 6 minutes old | a snapshot older than 300 s opens, shows its cached rows, then starts a **recomposition** whose request carries `min_id` (not a peek); a snapshot 300 s old or newer opens with no request; the visible sequence is `loading` → `list` (rows present) → spinner → `list` (recomposed); the full-screen `Cooking Your Timeline` page is never shown after the rows appear | `src/test-feedchef-cache.py` | green (a stale hit recomposes; not a peek) | Fl3 |
| FC-UI-18 | checklist R21 | page | F6 + focus in list/header/empty/error | **Ctrl+R** and **F5** refresh from all four focus starting points (never only the pull); the toast's `_Try Again` is reachable with **Tab**/**Shift+Tab** and **Alt+T**, and **Escape** dismisses the toast without changing the list | `src/test-feedchef-refresh-ui.py` | planned (the shared path is covered; no accelerator-specific test) | Fl4 |
| FC-UI-19 | checklist R4/R11/R17 | page | F4, held first answer then a fast second | repeated pull/wheel triggers while a refresh is in flight produce one request; an explicit Ctrl+R/F5 may supersede; the spinner stays continuously visible across the hand-over, only the newest order is applied, no toast/announcement is produced for the loser, and exactly one completion message is spoken for the pair | `src/test-feedchef-refresh-ui.py` | green (supersede: one visible spinner, one message) | Fl3 |
| FC-UI-20 | checklist R20, UX-R11 | page | F6, 1,200-candidate refresh | a refresh over more than 1,000 candidates applies the recipe's normal result with no toast, no error page and no visibly truncated list; every post visible at start is still there (overflow, not truncation); the audit names `candidate_cap`, `pool_cap`, `disk_cap` and `cluster_limit`; the grouping sees at most 500 | `src/test-feedchef-refresh-ui.py` | planned (no explicit case yet) | Fl3 |

### 7.16 Performance gates (`FC-PERF`)

Owner: a new `src/test-feedchef-refresh-perf.py` (display-free, `test_env`,
timeout 180) plus the existing benchmark harness. Measurement: one warm-up, five
runs, `time.process_time()` for CPU, median reported with every sample.

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-PERF-01 | §10.2 | perf | F7, 1,000 candidates, no clustering, audit off | median CPU of `refresh_candidates_sync` ≤ 50 ms; prints all five samples and the median | new perf file | planned | Fl1 |
| FC-PERF-02 | §10.2 | perf | 1,000 `StatusItem`s, `replace_ordered` | median main-thread time ≤ 25 ms; the model holds 1,000 items and reuses every item | `src/test-timeline.py` (perf block) or perf file | planned | Fl1 |
| FC-PERF-03 | §10.2, D4 | perf | 500 candidates + similarity | median CPU ≤ 250 ms; `cluster['clustered'] == 500`; skipped with a printed `SKIP` when kmedoids is absent | perf file | planned | Fl1/Fl2 |
| FC-PERF-04 | D4 | perf | 1,000 + similarity | the 1,000-cluster path is unreachable: `cluster['clustered'] <= 500` and `ungrouped == 500`; no timing assertion (the path is blocked by construction) | perf file | planned | Fl2 |
| FC-PERF-05 | §10.2 | perf | 1,000 candidates snapshot | JSON encode + `postcache` write ≤ 500 KB for the synthetic fixture, excluding sidecars; encode runs off the main thread (thread name asserted) | perf file / postcache test | planned | Fl1/Fl6 |
| FC-PERF-06 | §10.2 | perf | F2 + `_TimelineClient` | no network call and no `postcache.save` runs on the main thread during a refresh: record `threading.current_thread().name` in the fake client and in `save`; assert neither is `MainThread` | perf file + cache test | planned | Fl5 |
| FC-PERF-07 | §10.2 | page | F6 + `bench/feedchef_bench.py` | after the refresh path lands, the stall report (`main_ms`, `stall_max_ms`, `stall_p99_ms`, `stalls_over_16ms`) is recorded for a refresh cycle and compared with the pre-change baseline; no gate threshold is invented here — the numbers go to `PERFORMANCE.md` | `bench/feedchef_bench.py` extension | manual | Fl1/Fl4 |
| FC-PERF-08 | UX-R11 | engine | F2, 1,000 retained + 80 delta | merge cost ≤ 20 ms CPU (proposed; no plan gate exists) and `candidate_count` never exceeds the cap; the gate is advisory until the maintainer accepts a number | perf file | planned | Fl1 |

### 7.17 Optional-dependency absence (`FC-DEP`)

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-DEP-01 | E7, D4 | unit/engine | F8: subprocess with `numpy`+`kmedoids` blocked | a 620-post recomposition with similarity completes; `cluster['status'] == 'unavailable'` with a non-empty `reason`; no post is cut (`set(ids(result.items)) == set(ids(result.candidates))` on a default recipe); protected posts all survive; no exception, exit 0 | `src/test-feedchef-refresh.py` or new `test-feedchef-refresh-optional.py` | planned | Fl2 |
| FC-DEP-02 | E7 | unit/engine | F8: `py3langid` blocked | a recomposition with a language filter completes; the diet's language rule degrades with a recorded reason; the page is not empty because of an import error | same | planned | Fl2 |
| FC-DEP-03 | E7 | unit | F8: `segno` blocked | the share/QR path degrades (control subprocess imports and renders); the refresh path never imports `segno` | `src/test-feedchef-live.py` | green (existing pattern) / planned for refresh | Fl2 |
| FC-DEP-04 | — | unit | F8 | a control subprocess (no blocker) reports `cluster['status'] == 'ok'` for the same fixture; the blocked and control results differ only in grouping, proving the blocker actually worked | same | planned | Fl2 |
| FC-DEP-05 | — | unit | `deps.get` spy | `refresh.py` imports no optional module at load; a recomposition on a worker never calls `deps.get` on the main thread (the logger warning is absent) | `src/test-feedchef-refresh.py` | planned | — |

### 7.18 Memory and leaks (`FC-MEM`)

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-MEM-01 | UX-R11, D3 | page/engine | F4 + 1,000 candidates, 52 refresh cycles | no refresh evicts a visible candidate; committed `len(pool) <= 1000` and `pool.cap == 1000` after every cycle; only hidden ids are evicted; snapshots resume after every fitting refresh; `len(source._audits) <= 10`. A separate tracemalloc assertion (<200 KB per warmed-up cycle) remains planned | `test-feedchef-refresh-state.py`, `test-feedchef-refresh-lifecycle.py` | green for cap/snapshot; memory trace planned | Fl8 |
| FC-MEM-02 | UX-R07 | page | F6, 10 refreshes then close | the page is freed; `gc` counts for `StatusItem` return to the pre-refresh count; no `feedchef-refresh` thread survives `engine.shutdown()` | same | planned | Fl8 |
| FC-MEM-03 | UX-R06 | page | F6, same ids, 10 refreshes | the number of live `StatusItem` objects is constant (rows reused); the number of `StatusRunRow` widgets does not grow with cycles | same | planned | Fl8 |
| FC-MEM-04 | — | engine | F2, two refreshes | the first `RefreshResult`'s `candidates` pool is freed after the second refresh and a `gc.collect()` (`freed(weakref.ref(first.candidates))`); a Future must not retain the previous pool forever | refresh test | planned | Fl8 |
| FC-MEM-05 | MEMORY-LEAKS S2 | manual | `bench/memwatch.py --trim` | 10 refresh cycles at the top of a recipe page: RSS and Python counts plateau after warm-up; no per-cycle growth; attach the probe output to the release record | manual | manual | Fl1/Fl8 |

### 7.19 Suite, boundaries, documentation (`FC-REG`)

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-REG-01 | T0.2 | harness | full suite | documented headless mutter 1280×1024: **185 passed / 1 documented skip** out of 186 (`streaming helpers`), 0 failed; Feed Chef sub-gate **41/41** | — | green (verified twice) | Fl4 |
| FC-REG-02 | T1.2, T7.1 | harness | `file size rule` | `feedchef/refresh.py`, `feedchefrefreshsource.py` and `feedchefrefreshjournal.py` are installed; every module/test is under the limit or declared; no stale entry | `src/meson.build` | green (verified) | — |
| FC-REG-03 | T7.2 | harness | `meson.build` | `feedchef refresh`, `refresh ui`, `refresh state`, `refresh transport`, `refresh transaction`, `refresh lifecycle` and `cache cost` are registered with the documented environments/timeouts | `src/meson.build` | green (DEF-15 closed; remediation tests registered) | — |
| FC-REG-04 | UX-R12 | harness | `module boundary` | no load-time `gi` in `src/feedchef/` (R13); optional Feed Chef imports are enforced (R12); every bench source is checked for direct HTTP/Authorization paths (R4) with explicit reviewed exceptions; no import cycle | `src/test-module-boundary.py` | green (verified) | — |
| FC-REG-05 | — | harness | `api boundary` | no new call site outside `src/api/`/`src/mastodon.py`; `fetch_newer_scope` goes through `api_timelines` as the existing scope fetch does | `src/test-api-boundary.py` | green for the bridge path; planned for any new source call | — |
| FC-REG-06 | T7.6 | harness | `ui strings` | every new string passes the generic-label/British/`…` rules and is translated | `src/test-ui-strings.py` | green (verified) | — |
| FC-REG-07 | T7.5 | harness | `documentation` + all `po check` | English and pt-BR manual/help agree; fuzzy catalogue entries cannot reach the manual label table; the index names the implementation, QA and remediation plans | `src/test-docs.py`, `po/` | green (verified) | — |
| FC-REG-08 | UX-R12 | harness | all `feedchef*` tests | all existing, bridge-review and post-stack regression entry points stay green, including ordinary-cook assertions; no test is weakened to make the change pass. **Verified: 41/41, 0 failed** | owners of those files | green (verified) | Fl2 |
| FC-REG-09 | T7.5 | harness | `Docs/README.md`, ADR, UX checklist/manual | ADR deviations 11/23/26 and the module boundary describe the reviewed behavior; the index lists implementation, QA and remediation plans; stale reopen is quiet, audit `delta.new` keeps the fetched-candidate count, and the completion count uses `delta.new_shown` | docs owner | green (verified) | — |

### 7.20 Approved overflow policy (`FC-OVR`)

The maintainer replaced the D3-vs-D6 conflict with an explicit policy (2026-11-29):

> A refresh never evicts a post that was visible when it started or a row it is
> about to return. The committed `CandidatePool` keeps the fixed 1,000-candidate
> cap: hidden candidates are evicted oldest-first. Only protected visible rows
> alone may exceed 1,000 in memory; disk persistence is skipped while that
> visible-only overflow holds. A temporary ranking union may be larger, but its
> raised cap is never committed to the source.

These tests are the policy. The old `FC-CAND-17`/`FC-RC-24`/`FC-PAGE-09` rows are
rewritten to point here; the former blocker is closed as `G1` in §10.0.

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-OVR-01 | D3/D6, AC-01/AC-13 | engine | F2, 1,000 visible + 5 new | `candidate_count == 1005`, `evictions == []`, `set(old_ids) <= set(items)`, `candidate_cap == 1000`, `pool_cap >= 1005`, `overflow is True`, `persistable is False`; the newest mark advances from the scope delta | `src/test-feedchef-refresh.py` | green (verified in the 64-check run) | — |
| FC-OVR-02 | D3, UX-R11 | engine | F2, pool cap 4 + 2 new | `candidate_count == 6`, `evictions == []`, all six ranked, `candidate_cap == 4`, `pool_cap == 6`, `overflow is True`, `persistable is True` (6 ≤ the disk cap); an overflowing pool is not automatically unpublishable | same | green (verified) | — |
| FC-OVR-03 | D3/D6 | source | F4, over-cap `RefreshResult` | after `_on_recomposed`: `len(source.candidates) == 1001`, the oldest visible id is still there, `snapshot_state()['candidate_count'] == 1001`, `['overflow'] is True`, and `hidden_candidates == []` | `src/test-feedchef-refresh-ui.py` | green (registered as `feedchef refresh ui`) | Fl3 |
| FC-OVR-04 | D3/D6 | source | F4, over-cap pool + streamed insert | `remember_candidate` adds one (`len == before + 1`) and evicts no visible candidate; the oldest survives | same | green in that file | Fl3 |
| FC-OVR-05 | D3/D6 | source | F4, over-cap pool | the worker copy taken by `recompose()` holds every candidate of the over-cap pool (`len(copied) == 1001`, oldest present), so the merge cannot silently drop one | same | green in that file | Fl3 |
| FC-OVR-06 | D3, UX-R08 | source | F4/F5 | exactly 1,000 → `overflow is False`; restore at the cap drops **hidden** candidates oldest-first and keeps every visible post; visible posts alone past the cap are refused (`CandidateError`), never cut | same | green in that file | Fl6 |
| FC-OVR-07 | D3, UX-R11 | page | F5, over-cap source + spy on `postcache.save` | while `snapshot_state()['candidate_count'] > 1000`, `cache.flush()` does **not** call `postcache.save`, does not `forget` the snapshot, and the previous good file is byte-identical; the skip is not destructive and a later flush is still possible | `src/test-feedchef-cache.py` | green (the overflow check precedes the visible-post cap; DEF-14 closed) | Fl6 |
| FC-OVR-08 | D3, UX-R08 | page | F5, over-cap then back under | after hidden candidates are trimmed back under 1,000, the next flush writes a version-2 snapshot with the new mark and hidden candidates; the earlier skip is not sticky | `test-feedchef-refresh-state.py`, `test-feedchef-refresh-lifecycle.py` | green (52/52 snapshot resumption) | Fl6 |
| FC-OVR-09 | D3, UX-R11 | source | F3/F4, cap reached with hidden + visible | when the pool is cut at the cap (cook/stream/peek ingest or refresh commit), hidden candidates are evicted first, oldest first, and no visible or returned candidate is removed while a hidden one remains | `test-feedchef-candidates.py`, `refresh state`, `refresh lifecycle` | green (verified) | — |
| FC-OVR-10 | D3, UX-R11 | engine/page | F2/F4, 52 refreshes over a full pool | no refresh evicts a visible post; after every cycle `len(pool) <= 1000`, `pool.cap == 1000`, evictions contain only hidden ids, and a fitting snapshot is written with a newer `saved_at`; the pre-overflow snapshot is not frozen | `test-feedchef-refresh-state.py`, `test-feedchef-refresh-lifecycle.py` | green (independently verified) | Fl3 |
| FC-OVR-11 | UX-R11, §6.1 | audit | F9, ranked/committed overflow and reconciled records | ranked-input caps/flags and committed count/flags are separately derived; both trims are simulated and `evicted_ids` checked; reconciliation removed/inserted ids and disjointness are validated; coherent cap, committed-count, fake-eviction and reconciliation tamper fails library and shipped CLI | `bench/feedchefaudit/validate.py`, `recompositioncases.py`, `committedcases.py` | green (264-check audit self-test) | — |
| FC-OVR-12 | checklist R20, UX-R11 | page | F6, 1,200-candidate refresh | the reader sees the recipe's normal list: no toast, no announcement, no error page, no truncated list; the visible posts are all kept even though the union is past 1,000; the audit names `candidate_cap`, `pool_cap`, `disk_cap` and `cluster_limit`, and says `persistable is False`; the grouping still sees at most 500 | `src/test-feedchef-refresh-ui.py` | planned (no explicit case yet) | Fl3 |

### 7.21 Cache volumetry (`FC-VOL`)

The measured study is [`BABBLE-STUDY-FC-VOL-001`](../feed-chef-volumetry.md). The
938-line live sampler was removed from this PR because it was unrelated to the
refresh implementation and opened its own HTTP/token path. Its measured results
remain the sizing decision record; a future tool PR must route through
`src/mastodon.py`, register offline tests and obey benchmark boundary R4.

> **500 is the normal high-volume target; 1,000 is the hard upper bound** (candidate
> pool default and `postcache.MAX_POSTS`). **The six-hour TTL bounds disk reopen
> coverage** to `min(cap-derived span, 6 h)`, however large the cap. **No fixed cap
> guarantees 24 hours of a federated burst**: the reported 155 posts/hour burst
> exhausts 1,000 in about 6.5 hours and would need about 3,720 for 24 hours.

The tool-specific IDs are retired from this PR, not forgotten; their assertions
move with the deferred sampler. The recommendation itself remains documented
and reviewed.

| ID | Trace | Layer | Fixture | Exact assertions | Owner | Status | Flake |
|---|---|---|---|---|---|---|---|
| FC-VOL-01 | UX-R11, study §2.1 | unit/CLI | deferred sampler | aggregate-only output and no secret/path leakage | deferred tool PR | retired from this PR | Fl6 |
| FC-VOL-02 | UX-R08, study §2.1/§6 | unit | deferred sampler | v1/v2 snapshot classification and damaged-input handling | deferred tool PR | retired from this PR | Fl6 |
| FC-VOL-03 | D3/D7, study §2.2/§6 | unit | deferred sampler | cap/TTL arithmetic and effective persisted coverage | deferred tool PR | retired from this PR | Fl6 |
| FC-VOL-04 | study §3.3 | unit | deferred sampler | shared-client 429/Retry-After behavior | deferred tool PR | retired from this PR | Fl7 |
| FC-VOL-05 | study §3.4 | unit | deferred sampler | shared-client 422/network/JSON failures | deferred tool PR | retired from this PR | Fl7 |
| FC-VOL-06 | study §2.1 | unit | deferred sampler | client-owned bearer header and no token leakage | deferred tool PR | retired from this PR | Fl7 |
| FC-VOL-07 | study §3.3/§5 | unit | deferred sampler | deterministic rate math against the recorded baselines | deferred tool PR | retired from this PR | Fl1 |
| FC-VOL-08 | study §1/§2.1 | CLI | deferred sampler | parseable aggregate JSON and exit-code contract | deferred tool PR | retired from this PR | Fl6 |
| FC-VOL-09 | UX-R11, study §1 | harness | `Docs/feed-chef-volumetry.md` | the recommendation remains 500 target / 1,000 upper bound / six-hour TTL / no 24-hour burst guarantee | documentation review | documented; no live tool in this PR | — |

### 7.22 Post-stack rebase remediation (`FC-POST`)

These cases were added after PR #172 was rebased onto merged `main` `1317aec`.
Each row traces to a reproduced finding in the
[post-stack fix plan](feed-chef-refresh-post-stack-fix-plan.md).

| ID | Requirement | Level | Area | Fixture | Assertion | Test | Status | Flake |
|---|---|---|---|---|---|---|---|---|
| FC-POST-01 | N1 strict raw focus persistence | unit/integration | storage | valid + invalid + id-less raw siblings; invalid target/root; blank name; concurrent edit/delete | only the target is parsed/validated; siblings survive value-for-value; invalid input writes nothing; missing target returns `None`; save/delete preserve siblings | `feedchef refresh regressions` | green (independent QA) | — |
| FC-POST-02 | N2 shown-new completion count | engine/page/source | refresh/UI/audit | 40 fetched, 5 filtered, 35 shown; retained-hidden resurface; new post deleted during held refresh | `delta.new` stays fetched history; `delta.new_shown` and the record equal genuinely new ids in final committed rows; UI reports 35 on the correct reader-position channel, then 0 for a deleted new post | `feedchef refresh regressions`, `refresh ui`, `refresh state` | green (independent QA) | Fl3/Fl4 |
| FC-POST-03 | N3 early cancellation | engine | refresh | preset cancel; cancel after queueing before worker; mid-flight cancel | preset/queued cancel calls no stage, scope, hashtag or MLT and delivers nothing; mid-flight behavior remains prompt and non-committing | `feedchef refresh regressions`, `feedchef refresh` | green (independent QA) | Fl5 |
| FC-POST-04 | N4 journal integrity | source | journal | held refresh + delete + edit + 600 inserts; forced gap; hard-cap flag | active suffix is gapless and complete; delete/edit/inserts reconcile; stale result is refused on gap/overflow; retry starts from live state | `feedchef refresh regressions`, `feedchef refresh state` | green (independent QA) | Fl3 |
| FC-POST-05 | N5 boost/original edit fan-out | model/page/source | timeline/refresh | boost + original fresh, restored and held-refresh; translations; engagement then empty refresh | every row/pool entry gets the edit; translations invalidate; returned rows share canonical pool payloads; viewer state survives | `feedchef refresh regressions`, `refresh state`, `refresh ui`, `timeline`, `undo actions` | green (independent QA) | Fl3/Fl8 |
| FC-POST-06 | N6 hashtag paging | engine/transport | refresh | 100-post scope and hashtag gaps; later soft failure; page cap | each hashtag pages to the end like scope; earlier pages survive a later soft failure; truncation is recorded; scope mark is unchanged | `feedchef refresh regressions`, `feedchef refresh transport` | green (independent QA, including N11 resume) | Fl5 |
| FC-POST-07 | N7 engine/persistence boundary | static/subprocess | module boundary | synthetic import spellings; real engine import with `postcache` blocked | R14 rejects every direct/function-body import under `src/feedchef/`; the real engine imports no `postcache`; injected disk cap stays 1,000 | `module boundary`, `feedchef refresh regressions` | green (independent QA) | — |
| FC-POST-08 | N8 catalogue/docs/size integration | generated/static | i18n/docs/suite | merged source + pre-rebase compendium; 906-line pipeline union | four catalogues are complete; refresh/builder strings load; manual table/counts match; pipeline is split and registered; every file stays under 800 | `documentation`, `ui strings`, `po check *`, `file size rule`, `feedchef pipeline` | green (independent QA; final regeneration complete) | — |
| FC-POST-09 | N9 shutdown cancellation | integration | bridge/window | blocked trends wait + `engine.shutdown()` | shutdown releases the wait promptly; stale held emissions are not pending; both bridge blocks pass | `feedchef bridge review`, `feedchef pipeline`, `feedchef window` | green (independent QA) | Fl5 |
| FC-POST-10 | N10 full audit integrity | integration/CLI | audit | ordinary/overflow/protected/D4/real/reconciled records and coherent tamper cases | full shipped self-test passes 264/264; valid records replay/evaluate; every tamper is still refused | `feedchef audit`, `bench/feedchef_audit.py self-test` | green (independent QA) | Fl2 |
| FC-POST-11 | N11 hashtag truncation resume | engine/source | refresh | quiet scope + 1,000-post hashtag over the 20-page cap; cancel/failure control | first pull keeps 1–800 and its per-tag mark; second pull resumes at 801 and keeps all 1,000; scope mark unchanged; cancel/failure commits no mark | `feedchef refresh state`, `feedchef refresh`, `feedchef refresh transport` | green (independent QA) | Fl5 |
| FC-POST-12 | N12 compositor-stable shown-count UI proof | page/UI | refresh feedback | 40 fetched / 35 shown with reader at top and scrolled; Xvfb and mutter 1280×1024 | top reader hears `35 new posts`; scrolled reader gets the toast; assertion captures the decision-time position; both compositors pass repeatedly | `feedchef refresh ui` | green (independent QA: mutter 10/10, Xvfb 5/5) | Fl4 |
| FC-POST-13 | N13 live-ingest payload identity | page/source/model | viewer state | fresh cook, older page, stream insert, peek merge and carousel; engage/translate then empty refresh | rows and pool share canonical payloads; favourite/bookmark/boost/translation survive every ingest path | new/expanded lifecycle, cache, peek and timeline tests | green (independent runtime + integration QA) | Fl3/Fl8 |
| FC-POST-14 | N14 refresh supersession preserves filling window | page/source | window lifecycle | two overlapping refreshes with a live window fetcher and held emission | fetcher remains live or restarts; no window cancel; emission/paging commit atomically | new/expanded refresh transaction/lifecycle test | green (independent runtime + integration QA) | Fl3/Fl5 |
| FC-POST-15 | N15 first-page hashtag failure resume | engine/source | hashtag marks | first-page failure and timeout while scope advances; second pull | explicit starting point survives, including begin-at-None; second pull fetches the full tag gap | new/expanded refresh/state/transport tests | green (independent runtime + integration QA) | Fl5 |
| FC-POST-16 | N16 refresh MLT transport deadline | engine/transport | pantry budget | slow real bridge search with finite pantry timeout; supersession | search receives finite timeout and ends at deadline; no request outlives refresh | new/expanded refresh transport test | green (independent runtime + integration QA) | Fl5 |
| FC-POST-17 | N17 absent-target edit journal | source | journal | held refresh fetches a post absent from pool; off-screen edit; edit followed by a later stale window row | edit is journaled, outranks later stale copies, updates fetched/window union, and is recorded only when applied | `feedchef refresh transaction`, `refresh state` | green (independent runtime + integration QA) | Fl3 |
| FC-POST-18 | N18 equal-text translation retention | model | translation | count-only newer payload and changed body/warning | same row keeps translation for equal shown text; changed text clears it | new/expanded timeline/refresh UI test | green (independent runtime + integration QA) | — |
| FC-POST-19 | N19 automatic failure feedback | page/UI | stale-cache refresh | automatic recomposition failure and manual failure | automatic path emits no unsolicited message; manual path still offers error + Try Again | new/expanded refresh lifecycle/UI test | green (independent runtime + integration QA) | Fl3/Fl4 |
| FC-POST-20 | N20 held/queued stream identity | page/source | stream ingest | first-page hold and reply-filter queue; engage/translate then refresh | landed row is the pool payload; all viewer state survives | expanded `feedchef refresh viewerstate` | green (independent runtime + integration QA) | Fl3/Fl8 |
| FC-POST-21 | N21 carousel edit identity | page/model/source | boost carousel | live edit of a boosted card; engage/translate then refresh | card remains the pool wrapper's inner object; carousel row/order and viewer state survive | expanded `feedchef refresh viewerstate` | green (independent runtime + integration QA) | Fl3/Fl8 |
| FC-POST-22 | N22 cache-persisted hashtag marks | source/cache | resume state | snapshot/restore with None/text marks; mark-only save; malformed state; reopen | marks round-trip and sign the cache; malformed state is atomic; reopen resumes without a gap | expanded cache/refresh-state tests | green (independent runtime + integration QA) | Fl6 |
| FC-POST-23 | N23 deferred-visible protection | page/source | stream landing | first-page hold and reply-filter queue at candidate cap; later stream insert | landed id enters `source.visible_ids` and remains a candidate after the at-cap insert | expanded `feedchef refresh viewerstate` | green (independent runtime + integration QA) | Fl3/Fl8 |
| FC-POST-24 | N24 duplicate-inner carousel binding | page/model/source | carousel edit | two boost wrappers of one inner post; edit and engage second card; refresh | every matching card is canonical and keeps its own viewer state, order and count | expanded `feedchef refresh viewerstate` | green (independent runtime + integration QA) | Fl3/Fl8 |

## 8. Traceability matrix

### 8.1 Requirements

| Requirement | Tests |
|---|---|
| UX-R01 retain the candidate set | FC-RC-02, FC-RC-09, FC-PAGE-03, FC-UI-01, FC-UI-02 |
| UX-R02 newer-than ingestion | FC-WIRE-01…08, FC-RC-01, FC-RC-05, FC-RC-11, FC-RC-14, FC-PAGE-07, FC-PAGE-08 |
| UX-R03 dedupe, newer payload wins | FC-CAND-03…05, FC-CAND-09, FC-RC-03, FC-RC-19, FC-MODEL-05 |
| UX-R04 full funnel over the union | FC-RC-15, FC-RC-21, FC-PROT-09, FC-PROT-10, FC-REG-08 |
| UX-R05 older cursor unchanged | FC-RC-04, FC-RC-16, FC-PAGE-01…03, FC-PAGE-12, FC-CANCEL-07 |
| UX-R06 identity and in-place payload | FC-MODEL-01…08, FC-UI-03, FC-UI-04, FC-STREAM-03 |
| UX-R07 failure/cancel changes nothing | FC-RC-08, FC-RC-10, FC-RC-20, FC-RC-25, FC-PAGE-05, FC-CANCEL-01…08, FC-UI-05, FC-UI-11, FC-CACHE-18 |
| UX-R08 cache round-trip and migration | FC-CAND-10…12, FC-CACHE-01…14, FC-CACHE-17, FC-RC-17, FC-VOL-02/03 |
| UX-R09 one A/B trial | FC-AB-01…06, FC-RC-26 |
| UX-R10 stream edits/deletes | FC-STREAM-01…06, FC-CACHE-19, FC-CAND-07 |
| UX-R11 explicit, enforced, observable caps | FC-CAND-02, FC-CAND-13, FC-CAND-14, FC-CAND-17, FC-OVR-01…12, FC-CACHE-22, FC-PAGE-06, FC-PAGE-09, FC-PERF-05, FC-AUDIT-01, FC-MEM-01, FC-VOL-09 |
| UX-R12 no ordinary regression | FC-GUARD-01…05, FC-PROT-02, FC-PROT-13, FC-PROT-15, FC-PEEK-01…04, FC-WIN-01…04, FC-UI-12, FC-UI-13, FC-REG-01…09 |
| UX-R13 protected-visible semantics | FC-PROT-01…16, FC-GUARD-05, FC-AUDIT-03, FC-AUDIT-08, FC-OVR-01/03/04 |

### 8.2 Acceptance scenarios

| Scenario | Tests |
|---|---|
| AC-01 old+new recomposition | FC-RC-02, FC-CAND-15, FC-OVR-01, FC-UI-02 |
| AC-02 updated duplicate | FC-RC-03, FC-UI-04, FC-MODEL-02 |
| AC-03 empty delta | FC-RC-09, FC-PAGE-02, FC-UI-08, FC-PAGE-07 |
| AC-04 scope delta fails | FC-RC-10, FC-PAGE-05, FC-UI-05, FC-UI-11 |
| AC-05 soft hashtag/MLT failure | FC-RC-12, FC-RC-13, FC-WIRE-07 |
| AC-06 older pages then refresh | FC-RC-04, FC-PAGE-01, FC-PAGE-03, FC-PAGE-12 |
| AC-07 reopen from cache then refresh | FC-CACHE-09, FC-CACHE-14, FC-RC-17 |
| AC-08 A/B arm | FC-AB-01…06, FC-CACHE-16 |
| AC-09 streamed delete | FC-STREAM-01, FC-STREAM-02, FC-STREAM-05, FC-CACHE-19 |
| AC-10 streamed edit | FC-STREAM-03, FC-STREAM-04, FC-MODEL-02 |
| AC-11 supersede a refresh | FC-CANCEL-01…06, FC-RC-25 |
| AC-12 v1 cache | FC-CACHE-02, FC-CACHE-03, FC-CACHE-13, FC-RC-17 |
| AC-13 protected old posts | FC-PROT-01…16, FC-GUARD-05, FC-AUDIT-08, FC-OVR-01/03/04/10 |

### 8.3 Decisions

| Decision | Tests |
|---|---|
| D1 all fetched candidates | FC-CAND-10, FC-CAND-16, FC-RC-09, FC-RC-21, FC-CACHE-08, FC-CACHE-20 |
| D2 triggers | FC-PEEK-01…04, FC-WIN-01…04, FC-CACHE-13, FC-AB-06 |
| D3 1,000 candidates, visible first | FC-CAND-13, FC-CAND-17, FC-OVR-01…12, FC-CACHE-22, FC-PAGE-06, FC-PAGE-09, FC-VOL-09 |
| D4 clustering 500 | FC-CLUST-01…05, FC-PERF-03, FC-PERF-04, FC-DEP-01 |
| D5 empty delta recomposes | FC-RC-01, FC-RC-09, FC-RC-22, FC-PAGE-07 |
| D6 protected old visible | FC-PROT-01…16, FC-GUARD-05, FC-AUDIT-08, FC-OVR-01/03/04/09 |
| D7 six-hour TTL | FC-CACHE-07, FC-CACHE-13, FC-VOL-09 |

## 9. Audit of the first-wave tests

### 9.1 What exists and what it proves

| File / test | Registered | Checks | Proven | Holes |
|---|---|---|---|---|
| `src/test-feedchef-candidates.py` / `feedchef candidates` | yes | 76, green | pool ordering, upsert/origins, boost keys, snapshot/restore, malformed snapshots, cap/eviction, seeded invariants, refresh shape | no source/cache integration, no payload-copy contract (FC-CAND-16), no `evict()` order parity under a mixed pool (FC-CAND-18); the overflow policy is at the source boundary (FC-OVR) |
| `src/test-feedchef-refresh.py` / `feedchef refresh` | **yes** | green; final count in §12 | engine union/order/payload, mark, cursor carry, hard/soft failures, MLT, counts, heat/cluster/diversity protection, D4 spy, ranked-input and committed-pool facts, origins, protected ids, audit facts, cancel/supersede, optional constant | deadline and hung-transport behavior moved to `feedchef refresh transport`; no viewer/reach protection, boost protection, >500 protected, A/B trial or UI here |
| `src/test-feedchef-refresh-ui.py` / `feedchef refresh ui` | **yes** | 72, green | page keeps the list and rows mid-refresh, spinner/start announcement, exact completion matrix (`No new posts`, `%d new posts`, `Could not refresh this recipe` + Try Again), failure state, supersede, focus transaction, experiment arm, stream edit/delete/insert, snapshot/restore (v1 and v2), overflow source state, worker copy | no accelerator-specific or focus-row/scroll assertion (FC-UI-09/13/18); the 1,200-candidate page case is not explicit (FC-OVR-12) |
| `src/test-feedchef-pipeline.py` / `feedchef pipeline` | yes | green | `_params`, min_id on home/local/federated/list, engine delegation, no-mark bootstrap, missing newer fetch | multi-page gap/deadline/cancel behavior is in `feedchef refresh transport`; no golden record (FC-WIRE-08) |
| `src/test-postcache.py` / `post cache` | yes | green | v2 shape, v1 load/upgrade, mark validation, hidden-shape validation, save refusal, TTL/epoch | source snapshot/restore is covered in `refresh lifecycle`; the real 1,000-candidate flush path is covered in `cache cost` |
| `src/test-timeline.py` / `timeline render` | yes (needs network) | +2 blocks, green | payload update in place, view state kept, boost split, carousel swap | no whole-payload removal (FC-MODEL-06), no type change (FC-MODEL-07), no zero-splice assertion (FC-MODEL-08), no 1,000-row timing (FC-PERF-02) |
| `src/test-feedchef-cache.py` / `feedchef cache` | yes | green; file remains at the 800-line limit | restore/save/damaged/variant/stream delete/unmap; stale hit recomposes; mark-only and candidate-only refreshes write; overflow skips the write and keeps the last snapshot; visible-model-over-1,000 ordering regression | explicit repeated-refresh back-under/save-resumption is in `refresh state`/`refresh lifecycle` |
| `src/test-feedchef-ui.py` / `feedchef ui` | yes | green | builder, focus, menu, recomposes the retained list with the newer posts, keeps a surviving `StatusItem` | updated for the recomposition; no remaining old-contract assertion |
| `src/test-feedchef-experience.py` / `feedchef experience` | yes | green | heat toast, pull spinner, refreshed with a recomposition-capable engine | updated; no remaining old-contract assertion |
| `src/test-feedchef-audit.py` / `feedchef audit record` | yes | green; audit self-test **264 checks** | schema, replay, cost, privacy and tamper cases for first pages/peeks/windows/recompositions; deterministic committed-pool/reconciliation/eviction validation; protected cap overrun only by protected rows | the UI report (`FC-AUDIT-09`) remains a manual evidence item |
| `src/test-feedchef-optimizer.py` / `feedchef optimizer` | yes | green | planner, arms, verdict | no concurrent/superseded trial case (FC-AB-03/04) |
| `src/test-feedchef-peek.py`, `peek-review` | yes | green | peek cache/threshold/merge/timer/audit; a refresh invalidates a held peek; merged rows enter the fixed-cap pool | held refresh/window precedence is covered in `refresh state`/`refresh lifecycle` |
| `src/test-feedchef-window.py` | yes | green | window fetch/emissions; refresh keeps the filling fetcher | held-emission paging and failed-refresh no-gap behavior are covered in `refresh transaction`/`refresh lifecycle` |
| `src/test-feedchef-optional.py` | yes | green | Feed Chef off imports nothing, live on/off | no refresh-specific optional path (FC-DEP) |
| `Docs/feed-chef-volumetry.md` / study only | n/a | `BABBLE-STUDY-FC-VOL-001` v1.1 | measured arrival rates, cap/TTL coverage and storage evidence | live sampler removed from this PR; FC-VOL-01…08 retired to a deferred shared-client tool PR |
| `src/test-feedchef-refresh-state.py` / `feedchef refresh state` | yes | green; independently verified | fixed cap over 52 refreshes, snapshot resumption, older/peek/stream admission, journal precedence, boost deletion, audit/result/snapshot agreement, held window emission, at-cap replay race | no known core hole |
| `src/test-feedchef-refresh-transport.py` / `feedchef refresh transport` | yes | green; independently verified | 100-post gap, page cap/continuation, cancellable bridge, hung deadline, kickoff failure, quit, MLT budget/cache | production 60s timeout is not slept through; the scaled proof plus cancellable path is the evidence |
| `src/test-feedchef-refresh-transaction.py` / `feedchef refresh transaction` | yes | green; independently verified | recipe delete/edit/failure, field-level focus update, window continuity/backfill and held-emission commit | no known core hole |
| `src/test-feedchef-refresh-lifecycle.py` / `feedchef refresh lifecycle` | yes | green; independently verified | real restore identity/viewer state, hidden resurfacing, 52 page refreshes, stream race/reconciliation, held window no-gap, quiet stale open, delta count | translation is session state, not persisted across reopen |
| `src/test-feedchef-cache-cost.py` / `feedchef cache cost` | yes | green; independently verified | O(1) main-thread signature, zero hidden fingerprint calls, worker snapshot and coherent generation under mutation | raw timings are environment-specific; structural no-fingerprint assertion is the portable gate |

The original remediation added five registered entry points; the post-stack pass added `feedchef bridge review` and `feedchef refresh regressions`. Independent QA A ran 23 targeted entry points with 0 failures, found and closed the at-cap replay race (`DEF-32`), and re-verified it with the four original probes plus six targeted entry points (6/6 OK). Independent QA B passed 11/11 audit/i18n/boundary tests and 264/264 audit self-test checks. Final post-stack runtime QA passes N1–N7 and N11–N19; integration QA passes N8–N19, including N12 at 10/10 mutter and 5/5 Xvfb, viewerstate 5/5 mutter, and the N17 precedence/audit split. The full 186-test headless suite ran twice at **185/185 runnable tests** with **1 documented skip**, including **41/41 Feed Chef tests**. No reviewed residual remains; Tech Lead re-review is pending.

### 9.2 Holes that matter most at final status

1. **The live volumetry sampler is deferred**, not missing from this PR by accident. The measured study remains; FC-VOL-01…08 move to a separate shared-client tool change.
2. **Repeated-refresh growth is closed**: the committed cap stays 1,000 and `FC-OVR-10` runs 52 cycles with snapshot resumption.
3. **Performance, memory and visual evidence remain manual** (FC-PERF, FC-MEM, FC-UI-10): the five performance numbers, the memwatch cycles and the four-mode screenshots/Orca transcripts are recorded by protocol, not asserted by the suite. The cache-cost path now has an automated structural and timing gate.
4. **A few refinements are still planned, not defects**: keyboard/accelerator and focus-row/scroll assertions (FC-UI-09/13/18) and the explicit 1,200-candidate page case (FC-OVR-12).

## 10. Requirements without a viable automated test

These are called out for a maintainer decision. A requirement with no viable test is
not waived; it needs either a narrower wording or a manual evidence protocol.

### 10.0 Resolved since v0.1

| # | Item | Resolution | Tests |
|---|---|---|---|
| G1 | `D3` vs `D6`/`AC-13` at the cap | **Maintainer approved overflow semantics (2026-11-29), tightened after review**: a refresh never evicts a post visible when it started or a row it will return; the committed cap stays 1,000; hidden candidates are evicted first; only visible rows alone may overflow in memory and skip disk. The blocker is closed and replaced by the policy matrix | FC-OVR-01…12, FC-CAND-17/18, FC-PAGE-09, FC-RC-24 |
| G1b | Repeated-refresh growth (`D3`) | **Resolved by review remediation**: the raised union cap is temporary only; the source commits the fixed 1,000 cap and trims hidden candidates while protecting visible/returned rows. `FC-OVR-10` runs 52 cycles and asserts the bound plus snapshot resumption | Closed; see FC-OVR-10 and FC-MEM-01 |
| G2 | `AC-13` / plan §5.1.7 "records the protected IDs" | **Resolved**: `recomposition.protected_ids` is in the record (sorted, validated against the input and the count), and `validate.consistency` refuses an id that is not in the combined input | FC-PROT-16, FC-AUDIT-01/07, FC-OVR-11 |
| G14 | Start/completion feedback and copy were unspecified | **Resolved by the [UX checklist](../feed-chef-refresh-ux-checklist.md) R3/R11/R22 and §5**: `Refreshing posts` at start; exactly one completion message per outcome; `Could not refresh this recipe` + `_Try Again` on failure; `No new posts` when nothing arrived; no double announcement | FC-UI-05/07/14/19, FC-UI-17 |
| G16 | The cap and TTL had no measured sizing evidence | **Measured by [`BABBLE-STUDY-FC-VOL-001`](../feed-chef-volumetry.md)**: 500 is the normal high-volume target, 1,000 the hard upper bound; the six-hour TTL bounds disk reopen to `min(cap-derived span, 6 h)`; no fixed cap guarantees 24 h of a federated burst (about 155 posts/h exhausts 1,000 in about 6.5 h; 24 h needs about 3,720) | FC-VOL-09 decision record; live sampler deferred |

### 10.1 Remaining product/specification questions

| # | Item | Why it cannot be tested as written | Options |
|---|---|---|---|
| G3 | `UX-R02` "other active recipe sources" | "Active" is undefined (included hashtags? the time window? a followed tag?). Only scope + 3 hashtags + MLT are implemented | Define it as scope + up to three `hashtags_include` + MLT, and say so in the plan and the manual |
| G4 | `UX-R11` "observable" | No metrics, counter, log line or UI surface is specified. `FC-AUDIT-01` observes `evicted`/`candidate_count` only in the audit record | Define "observable" as the audit facts plus a `DEBUG` log line; test the facts, not a number nobody sees |
| G5 | `UX-R10` "recipe changes update or invalidate retained candidates" | The current design invalidates the cache on a fingerprint change and starts a fresh cook; it does not update candidates. No refresh-path behaviour is defined | Either amend UX-R10 to "invalidate", or specify which edits keep the pool (e.g. a heat threshold) and test that |
| G6 | "A newer payload wins" (UX-R03) | Implemented as **last merged wins** (scope → hashtag → focus). A stale hashtag payload can overwrite a fresher scope payload | Specify source precedence or compare timestamps/`edited_at`; `FC-RC-19`/`FC-RC-03` can pin either |
| G7 | v1/bootstrap and long-gap completeness (AC-12) | **Resolved by review remediation**: scope deltas loop `min_id` until a short/empty page, deadline or page cap; truncation is recorded and the next pull continues from the newest fetched id. A 100-post gap is fetched in one pull under the normal budget | Closed; see `feedchef refresh transport` and FC-WIRE-07 |
| G8 | plan §12 "keep version-2 readers for one release" | A downgrade test needs two builds; not viable in one tree | Record it as a release-process check: the previous tag's `post cache` test must load a v2 file (manual, with a fixture file committed under `tests/` or the release notes) |

### 10.2 Not viable as an automated gate today

| # | Item | Why | Evidence instead |
|---|---|---|---|
| G9 | plan §10.2 "no main-thread network/disk work" | No hook exists; a fake client can assert its own thread (FC-PERF-06), but the real transport's thread cannot be observed without instrumenting `MastodonClient` | FC-PERF-06 for the boundaries we own, plus a manual trace of the real refresh (the `CLAUDE.md` first-load method) |
| G10 | plan §11.3 narrow/large-text/dark/high-contrast | There is no screenshot or layout harness for the recipe page; `ui` tests assert a few geometry values under `LANG=C` | Manual matrix in the release record (four modes, one screenshot each), plus FC-UI-10's measured widths if the owner accepts a geometry assertion |
| G11 | D4 "do not accept 749 ms at 1,000" | The 1,000-cluster path is unreachable by construction; measuring it would test code that cannot run in production | FC-PERF-04 (structural) + a recorded benchmark of the 500 path (FC-PERF-03) |
| G12 | plan §12 real-account verification | Needs an account and a server; not a test | Release checklist step (plan §12.3) with the four network/latency numbers recorded |
| G13 | `bench/feedchef_bench.py` refresh stall gate | The bench measures a cook, not a recomposition, and thresholds are machine-specific | Extend the bench to perform a refresh and record `main_ms`/stalls; compare, do not gate (FC-PERF-07) |

## 11. Defect candidates found during this review

These were found by executable probes and generated-artifact checks. v0.7 closes the PR #172 review findings below; QA A and QA B independently reran the proof commands and release gates, and the final aggregate full suite passed.

### 11.1 Open

No open defect candidates remain in this plan. The live volumetry sampler is deferred to a separate tool PR, and manual performance/visual evidence remains in §12 rather than as a code defect.

### 11.2 Resolved since v0.1

| # | Was | Resolution | Evidence / test |
|---|---|---|---|
| DEF-02 | A recomposition record replayed as a mismatch (`score.fire differs`) because replay cooked a first page with no protection | WP6 added `_run_recomposition` (recorded combined input + the recomposition entry point) | Local probe: `replay: identical`; FC-AUDIT-05 |
| DEF-04 | Every retained post was audited as `origin: 'scope'` | The record now carries per-post origins in `recomposition.input[]` and `origin_counts`; a v2-cache post keeps `cache` and a post the delta also returned says both | `feedchef refresh` 64-check run; FC-AUDIT-03 |
| DEF-06 | Model-only visible posts could make `posts + hidden` exceed the candidate cap on disk | Withdrawn: the approved policy bounds persistence by `candidate_count`, and an over-cap pool is not written at all | FC-OVR-07/08 |
| DEF-07 | `feedchef/refresh.py` was missing from `install_data`; `file size rule` failed | The file is installed (`src/meson.build:272`) and `file size rule` is green | FC-REG-02 |
| DEF-08 | `test-feedchef-refresh.py` was not registered, so its checks never ran in CI (54 then; 64 today) | `feedchef refresh` is registered (`test_env`, timeout 120); final aggregate count is in §9 | FC-REG-03 |
| DEF-09 | The cap could evict a post visible at refresh start (D3 vs D6) | Maintainer approved overflow, then review tightened it: visible/returned posts are never evicted; the committed cap stays 1,000; only visible rows alone may overflow and skip disk; hidden candidates go first | FC-OVR-01…12, FC-CAND-17/18, FC-PAGE-09 |
| DEF-10 | A recomposition delivered through `_on_done` would hop into older pages on an empty union | WP4 added a separate `_on_recomposed` (and `_apply_recomposition`) that carries the cursor and `has_more` without the empty-hop path | `src/test-feedchef-refresh-ui.py` failure/empty cases; FC-PAGE-02, FC-UI-08 |
| DEF-01 | `evaluate` rejected a protected heat page (`heat`, `removal_reasons`) and a D4-partial page (`cluster`, `record`) | **WP6 implemented/reviewed**: the evaluator is protection- and D4-aware (`clustereval.py`, `protected_kept`/`protected_ids` checks); the expanded audit self-test has **264 checks** including both cases. Verified probes: protected heat `overall PASS`; 620-post D4 partial `cluster PASS`, `record PASS`; replay `identical` | FC-AUDIT-08, FC-AUDIT-13 |
| DEF-11 | The evaluator could not judge a D4-partial grouping (ungrouped posts had no `cluster` key), so a stage could pass ungrouped posts unchecked | **WP6 implemented/reviewed**: `evaluate._check_cluster` now expects `min(count, 500)` clustered and `count - expected` ungrouped, and verifies `protected_kept`; the contract guard's ungrouped exemption remains intentional and is covered by the independent evaluator oracle | FC-AUDIT-08, FC-CLUST-03/05 |
| DEF-03 | Supersession had a race between the worker's cancel check and the queued `ui_idle` callback | **Fixed**: `refresh_candidates` re-checks `cancel` inside the dispatched callback for both success and error, and marks a cancelled record instead of delivering it | FC-CANCEL-03 |
| DEF-05 | `CacheController._signature` ignored candidate state and `newest_scope_id` | **Fixed, then optimized in review**: the signature includes the mark, count, overflow and the pool's O(1) mutation revision; hidden payloads are captured/encoded on the worker, so mark-only and hidden-only changes still write without main-thread fingerprinting | FC-CACHE-15, `feedchef cache cost` |
| DEF-12 | Three old tests encoded the refresh-replaces-list contract and passed only with a fake engine without `refresh_candidates` | **Fixed**: `feedchef cache`, `feedchef ui` and `feedchef experience` now use refresh-capable fakes and assert recomposition/in-place identity | FC-REG-08 |
| DEF-13 | The page lacked the exact UX feedback/copy: `Refresh failed`, no start announcement, no `No new posts`, no spinner for Ctrl+R/F5, stale-cache peek | **Fixed**: `feedchefrefreshctl` emits the exact manual-refresh matrix; stale reopen recomposes quietly with no unsolicited announcement/toast; audit `deltas['new']` keeps the fetched count and the completion count uses `deltas['new_shown']` | FC-UI-01/05/07/17/19, `feedchef refresh lifecycle` |
| DEF-14 | Disk persistence was not skipped while the pool overflowed | **Fixed**: `CacheController.flush` checks `candidate_count`/`overflow` before the visible-post cap, keeps the last good snapshot and sets no signature, so a later flush retries | FC-OVR-07 |
| DEF-15 | `test-feedchef-refresh-ui.py` was not registered | **Fixed**: `feedchef refresh ui` is registered (`fatal_test_env`, timeout 90); final aggregate count is in §9 | FC-REG-03 |
| DEF-17 | The cache flush checked the visible-post cap before the candidate overflow, so a visible model over 1,000 forgot the snapshot instead of skipping the write | **Found and fixed**: the overflow check now precedes `len(posts) > MAX_POSTS`; the regression opens a 1,002-row model, flushes, and asserts the last good snapshot is unchanged and nothing is written | FC-CACHE-22 |
| DEF-16 | The 938-line volumetry harness had no registered test and bypassed the shared client | **Closed by scope correction**: the harness is removed from this PR; the measured study remains and FC-VOL-01…08 are retired to a deferred shared-client tool PR | FC-VOL-09; benchmark R4 |
| DEF-18 | Every refresh raised the committed candidate cap; hidden candidates grew 1030 → 1230 and disk saves froze | **Fixed**: the union cap is temporary; the committed cap stays 1,000, hidden candidates are trimmed, and snapshots resume. The former growth assertions were replaced | FC-OVR-10, FC-MEM-01; `feedchef refresh state`/`lifecycle` |
| DEF-19 | Older-page and Smart New Posts rows could be absent from the pool and vanish on refresh; a stream insert at visible overflow could be evicted | **Fixed**: incoming shown ids are protected during ingest; older/peek/stream admission trims hidden candidates back to the fixed cap | `feedchef refresh state`, `feedchef refresh lifecycle` |
| DEF-20 | JSON restore gave the row and pool different lifted objects, so engagement and translation reverted | **Fixed**: visible and hidden snapshot statuses are lifted once and shared; real restore/refresh/snapshot tests cover all three engagement flags and translation survival for the session | `feedchef refresh lifecycle` |
| DEF-21 | Stream delete/edit/insert and stale window copies during refresh were overwritten; boost wrappers could resurrect | **Fixed**: a compact journal replays with delete > edit > insert precedence, boost-family deletion and additive audit reconciliation | `feedchef refresh state`, `feedchef refresh lifecycle` |
| DEF-22 | One `min_id` page returned the oldest 40 of a long gap | **Fixed**: scope deltas loop to short/empty/deadline/page cap, record truncation and continue without skipping | `feedchef refresh transport`; FC-WIRE-07 |
| DEF-23 | Hung refresh/MLT fetches ignored cancel/deadline/quit and cut MLT could poison its cache | **Fixed**: cancellable sliced bridge waits, thread-bound cancel, pantry-wide deadline, account-scoped MLT and no cut caching; observed cancel 0.10s, quit 0.26–0.31s, deadline 0.50s | `feedchef refresh transport` |
| DEF-24 | A fading refresh could resurrect a deleted recipe or overwrite concurrent edits | **Fixed**: existence-checked, field-level focus update under the storage lock; delete/edit/failure paths restore the committed page state | `feedchef refresh transaction` |
| DEF-25 | Refresh cancelled a filling time window; held emissions could advance paging without landing rows | **Fixed**: refresh keeps the fetcher, emissions stage until applied, and invalidating a held emission leaves committed paging untouched | `feedchef refresh transaction`, `feedchef refresh lifecycle` |
| DEF-26 | Cache save fingerprinted every hidden candidate on the main thread | **Fixed**: O(1) revision signature plus worker-side coherent generation capture; measured 0.04–0.05ms and zero hidden fingerprint calls | `feedchef cache cost` |
| DEF-27 | PyGObject source glue lived in the engine package; R12 was not enforced and R4 missed dotted HTTP imports | **Fixed**: glue moved to `feedchefrefreshsource.py`; R12/R13 enforced; all bench sources are checked with reviewed exceptions | `module boundary`, `file size rule` |
| DEF-28 | Audit soft errors leaked secrets and coherent cap/eviction edits could replay identically | **Fixed**: record-build redaction including Digest/quoted auth; ranked and committed facts and both trims are derived, so coherent cap, committed-count and fake-eviction tamper cases are rejected | audit privacy/self-test and CLI replay/evaluate |
| DEF-29 | “First Load Window” regressed to a fuzzy duplicate of “Fit to Window” in the pt_BR manual | **Fixed**: four translations restored; fuzzy entries are excluded from the generated label table; documentation and `po check` are green | `documentation`, `po check *` |
| DEF-30 | Stale reopen emitted unsolicited feedback and resurfaced hidden posts were counted as new | **Fixed**: automatic recomposition is quiet; completion count uses `deltas['new_shown']` | `feedchef refresh lifecycle` |
| DEF-31 | New tests were absent from `CLAUDE.md`; unrelated network harness inflated the PR | **Fixed**: all new entry points, including bridge review and post-stack regressions, are documented; the harness is removed and its study retained as a decision record | `CLAUDE.md`, `Docs/README.md`, FC-VOL-09 |
| DEF-32 | At the cap, a stream/window replay during refresh can evict a worker-returned candidate; the row is shown once and lost on the next refresh | **Fixed and independently re-verified**: all returned rows and incoming batch ids are protected before replay, replay lifts the cap, and one final trim is the only cut. The four original probes and six targeted entry points pass; 1001/1001 and 1002/1002 applied rows remain candidates | `qa_pool_model_race*.py`, `qa_page_pool_loss.py`; `feedchef refresh state`/`lifecycle` |

## 12. Release exit criteria

### 12.1 Functional gate

All of the following, on the reference environment, in one recorded run:

1. `ruff check src/feedchef src/feedchef*.py` clean.
2. `meson test -C build 'feedchef*' -j1` passes **41/41** registered Feed Chef
   tests, including `feedchef bridge review`, `feedchef refresh regressions`,
   `feedchef refresh viewerstate`, `feedchef refresh state`, `transport`,
   `transaction`, `lifecycle` and `cache cost`.
3. Every applicable `green`/`planned` ID in §7 is green; no `red` ID remains.
   Retired/deferred IDs are explicitly out of this PR's scope, and `G1b` is closed
   by the fixed-cap policy.
4. The full documented headless suite passes: **185 passed / 1 documented
   skip** out of 186 (`streaming helpers`), 0 failed.
5. `module boundary`, `file size rule`, `api boundary`, `api golden`, `ui strings`,
   `settings isolation`, `documentation`, `po check pt_BR` all OK. The exact strings
   `Refreshing posts`, `Could not refresh this recipe` and `No new posts` are in the
   catalogue and translated; no refresh state says `Refresh failed`.
6. The audit self-test (`feedchef audit`) exits 0 with **264 `ok -` checks**,
   including privacy, protected heat, D4-partial evaluate/replay, coherent
   ranked/committed-cap, fake-eviction and reconciliation tamper cases; replay
   of an original real recomposition log reports `identical`.
7. `evaluate` of the same log reports `PASS` (no `heat`, `removal_reasons`, `cluster`
   or `record` failure), for both a protected heat page and a 620-post D4-partial page.
8. The overflow policy holds end to end: a full 1,000-visible pool refreshed with new
   posts loses no visible post, ranks the union, skips the disk write, and leaves the
   last persistable snapshot intact. Fifty-two mixed refreshes stay at the fixed cap
   and resume writes. The audit records ranked-input and committed-pool facts plus
   any reconciliation delta (`FC-OVR-01…12`).
9. Manual refresh feedback matches the UX checklist: one `Refreshing posts` at
   start and exactly one completion message (`%d new posts`, `No new posts`, or
   `Could not refresh this recipe` + `_Try Again`). A stale cached recomposition is
   quiet. Audit `delta.new` remains the fetched-candidate count; the reader-facing count is `delta.new_shown`, the genuinely new ids in the final shown rows, not a visible-set difference.
10. The volumetry study's recommendation remains recorded: 500 normal high-volume
    target, 1,000 upper bound, six-hour TTL bounds disk reopen, and no fixed cap
    guarantees 24 h for a federated burst. The live sampler is deferred (`FC-VOL-09`).
11. The visible-model-over-1,000 regression is green: a 1,002-row model with an
    over-cap pool flushes without writing and leaves the last good snapshot intact
    (`DEF-17`).
12. The at-cap replay regression is green (`DEF-32`): a stream insert or applied
    window emission during a full-pool refresh never evicts a worker-returned row;
    every applied row remains a candidate and survives the next empty refresh.

### 12.2 Non-functional gate

1. `feedchef cache cost` proves zero hidden-pool fingerprint calls and a sub-5ms
   main-thread decision for 1,000 candidates, with raw samples printed. The other
   strict FC-PERF numbers remain reference-environment/manual evidence.
2. FC-PERF-07's refresh stall report remains planned; it is not claimed as a
   completed gate in this PR.
3. FC-MEM-01's fixed-cap/snapshot portion passes. Refresh-specific object-count,
   widget-count and memwatch traces (FC-MEM-02/03/05) remain planned/manual.
4. `feedchef optional` proves the feature-off import path; the broader simulated
   optional-dependency matrix (FC-DEP-01…05) remains planned where not already
   covered by existing tests.
5. No new GSettings key; no new translation left in English; the pt-BR manual and
   help are in step.

### 12.3 Reference environment for the strict numbers

The strict gates (FC-PERF-01/02/03/05, FC-AUDIT-10) are signed off only on the
maintainer's reference container, with the four optional modules installed, no other
load, and the five samples printed. CI may run the same tests with a 3× smoke bound
and must print the numbers; a CI pass is not evidence for the strict gate.

### 12.4 Manual gates (recorded, not automated)

1. Real account: first load, three older pages, manual refresh, reopen from cache,
   refresh again (plan §12.3) — record request counts, refresh latency, row churn and
   cache size.
2. The four display modes (narrow, large text, dark, high contrast) for the refresh
   states (FC-UI-10).
3. The memwatch 10-cycle trace (FC-MEM-05).
4. A downgrade check with the previous release's `post cache` test reading a v2 file
   (G8).

## 13. Flake register

| ID | Known flake | Mitigation in this plan |
|---|---|---|
| Fl1 | absolute CPU gates | process_time, warm-up, median of 5, printed samples, strict only on the reference box, 3× CI bound |
| Fl2 | optional modules | subprocess import blockers + control; never install/uninstall; `feedchef cluster` skip is a non-reference environment |
| Fl3 | worker↔main-loop races | `pump_until` with generous deadlines, events/barriers, no fixed sleeps in new tests; the `waiting(0.1/0.3)` calls in the registered `test-feedchef-refresh.py` must be replaced with event-driven waits before it is treated as flake-free |
| Fl4 | geometry/locale/renderer | mandated mutter 1280×1024, `LANG=C`, `GSK_RENDERER=cairo`; no test changes the window size |
| Fl5 | background fetch/MLT threads | explicit events, `engine.shutdown()`, thread-name assertions, a final join where the test owns the thread |
| Fl6 | cache TTL/epoch/clock | explicit `saved_at`, `XDG_*_HOME` temp, no wall-clock boundary tests |
| Fl7 | network | forbidden; fakes only; `api golden` records at `_spawn` with no network |
| Fl8 | GObject teardown | `release_widgets(globals())`, `freed(weakref)`, one page per window, no page left in a module global |

A test that fails only under a different monitor size, locale or renderer is an
environment defect, not a product defect; the run is invalid and must be repeated
under the environment in this §3.1.

## 14. Change history

| Version | Date | Author | Change |
|---|---|---|---|
| 0.1 | 2026-11-29 | QA contributor (independent verification) | Initial QA plan: 20 test areas with stable IDs, exact assertions, fixtures, owners, flake codes, traceability for UX-R01–R13 / AC-01–AC-13 / D1–D7, an audit of the first-wave tests (31/31 Feed Chef OK, refresh test unregistered, `refresh.py` not installed), twelve defect candidates with probe evidence, and release exit criteria. |
| 0.2 | 2026-11-29 | QA contributor (independent verification) | WP3 review closed: `feedchef/refresh.py` installed and `feedchef refresh` registered (33/33 Feed Chef + file-size + module-boundary green). Maintainer approved overflow semantics; the D3-vs-D6 blocker is replaced by the FC-OVR policy matrix (visible never evicted, in-memory over 1,000, disk skipped over 1,000, hidden first when cut). WP4 source/page and WP6 audit/replay recorded as in progress; `test-feedchef-refresh-ui.py` (53 checks) exists but is unregistered. UX checklist exact start/completion strings and feedback adopted; protected ids now in the audit record; defects split into open and resolved. |
| 0.3 | 2026-11-29 | QA contributor (independent verification) | WP6 implemented/reviewed: 160 audit self-test checks, protected-heat and D4-partial evaluate/replay green; DEF-01 and DEF-11 closed. Added the FC-VOL area for `bench/feedchef_volumetry.py` and `Docs/feed-chef-volumetry.md` (aggregate-only output, v1/v2 parsing, cap/TTL math, 429/422/network handling, token header-only, five tag rates within 1.5%, recommendation consistency). Recorded the measured recommendation: 500 normal high-volume target, 1,000 upper bound, six-hour TTL bounds disk reopen, no fixed cap guarantees a 24 h federated burst. `FC-VOL-01…09` are planned; the tool is not yet registered as a test. |
| 0.4 | 2026-11-29 | QA contributor (independent verification) | Final implementation status: WP4 and WP5 implemented/reviewed; WP6 already reviewed. **32/32 Feed Chef tests pass; full suite 175 passed / 1 documented skip.** Closed DEF-03 (supersession idle re-check), DEF-05 (candidate signature), DEF-12 (old-contract tests), DEF-13 (exact UX feedback/copy), DEF-14 (overflow disk skip) and DEF-15 (refresh UI registration). Recorded the visible-model-over-1,000 flush-ordering bug and its regression as DEF-17. DEF-16 (volumetry unregistered) and G1b (repeated-refresh growth policy) remain open. |
| 0.5 | 2026-11-29 | AI-assisted review remediation; independent QA in progress | Added executable proof and remediation for DEF-18…DEF-32: fixed cap and snapshot resumption, visible-row admission, restore identity, concurrent/window reconciliation, long-gap paging, cancellation/deadlines/quit, recipe/window transactions, cache-cost reduction, audit privacy/integrity (264 self-test checks), translation/boundary fixes, quiet stale reopen, delta-based count, test catalogue and volumetry-harness removal. Closed G1b and DEF-16 by policy/scope correction. QA A closed DEF-32; QA B and final full-suite counts pending. |
| 0.6 | 2026-11-29 | Independent QA A/B | QA A passed 23 targeted entry points, found and closed DEF-32, then passed the four original replay probes plus 6/6 targeted tests. QA B passed 11/11 audit/i18n/boundary tests and 264/264 audit self-test checks, including real wide/reconciled records and shipped-CLI tamper cases. Corrected the volumetry study's stale module/integration wording. Final aggregate full-suite run pending. |
| 0.7 | 2026-11-29 | Final independent verification | The documented headless-mutter full suite passed **181 tests with 1 documented skip**, including **37/37 Feed Chef tests**. All reviewed defects are closed; remaining manual performance/memory/visual evidence and the deferred live volumetry sampler are explicitly out of this PR's automated gate. |
| 0.8 | 2026-11-30 | Post-stack independent QA | Added FC-POST-01…12 for N1–N12 after the `1317aec` rebase. Final runtime QA passes N1–N7/N11–N12; integration QA passes N8–N12, catalogues 2390/0/0, audit self-test 264/264, N12 10/10 mutter + 5/5 Xvfb, and the full suite twice at **184 passed / 1 documented skip**, including **40/40 Feed Chef tests**. |
| 0.9 | 2026-11-30 | Independent Tech Lead review | REQUEST CHANGES: added red/pending FC-POST-13…19 for live-ingest identity, window supersession, first-page hashtag failure, MLT deadline, absent-target edit, equal-text translation and automatic-failure feedback. The v0.8 counts remain the pre-follow-up baseline, not the final release result. |
| 0.10 | 2026-11-30 | AI-assisted follow-up implementation | N13–N19 fixes and regressions landed, including original-cancel MLT binding and the absent-edit/later-window precedence split. Independent QA has passed N13–N16/N18–N19 and the fetched-union N17 case; final precedence, integration/full-suite and Tech Lead re-review are pending. |
| 0.11 | 2026-11-30 | Final independent QA | N1–N19 pass. Viewerstate 5/5 and refresh UI 5/5 under mutter; audit 264/264; catalogues 2390/0/0; full 186-test suite twice at 185 passed / 1 documented skip, including 41/41 Feed Chef. Tech Lead re-review is pending. |
| 0.12 | 2026-11-30 | Independent Tech Lead re-review | REQUEST CHANGES: added red/pending FC-POST-20…22 for held/queued stream identity, carousel-edit identity and cache-persisted hashtag marks. The v0.11 counts remain the accepted baseline, not the final release result. |
| 0.13 | 2026-11-30 | AI-assisted WP13 implementation | N20–N22 fixes and 15 new viewerstate checks landed: deferred stream canonicalization, carousel rebinding, and cache-persisted/signed hashtag marks with atomic validation. Independent QA/full-suite/Tech Lead re-review are pending. |
| 0.14 | 2026-11-30 | Independent runtime QA | N20–N22 PASS; viewerstate 34/34 on mutter and Xvfb, all original re-review probes green, N1–N19/audit/static gates remain green. Final integration/full-suite QA and Tech Lead re-review are pending. |
| 0.15 | 2026-11-30 | Final independent QA | N1–N22 pass; viewerstate 5/5 at 34 checks and refresh UI 5/5 at 74 under mutter; audit 264/264; catalogues 2390/0/0; full 186-test suite twice at 185 passed / 1 documented skip, including 41/41 Feed Chef. Tech Lead re-review is pending. |
| 0.16 | 2026-11-30 | Independent Tech Lead review | REQUEST CHANGES: accepted N20–N22, reproduced N23 deferred-visible protection at the cap, and recorded N24 duplicate-inner carousel as an unconfirmed candidate requiring executable reproduction. Assigned WP14. |
| 0.17 | 2026-11-30 | AI-assisted WP14 implementation | N23 deferred-visible protection fixed; N24 reproduced and fixed by binding every duplicate-inner carousel card in order. Original probes are reported green; viewerstate is 40 checks. Independent QA/full-suite/Tech Lead re-review are pending. |
| 0.18 | 2026-11-30 | Independent runtime QA | N23–N24 PASS; product-path at-cap protection and duplicate-inner carousel probes green, viewerstate 40/40 on mutter/Xvfb, N1–N22/audit/static gates remain green. Final integration/full-suite QA and Tech Lead re-review are pending. |
| 0.19 | 2026-11-30 | Final independent QA | N1–N24 pass; viewerstate 5/5 at 40 checks and refresh UI 5/5 at 74; audit 264/264; catalogues 2390/0/0; full 186-test suite twice at 185 passed / 1 documented skip, including 41/41 Feed Chef. Tech Lead re-review is pending. |
| 1.0 | 2026-11-30 | Independent Tech Lead approval | APPROVE: N1–N24 and every release gate verified, including N23/N24 product-path probes, viewerstate 40 checks, audit 264/264 and both full-suite runs at 185 OK / 0 FAIL / 1 documented skip. |
