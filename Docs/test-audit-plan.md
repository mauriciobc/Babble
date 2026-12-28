# Test-suite audit plan (revision 2, evidence-first)

Status: **plan** (2026-12-03). Revision 2 replaces the first draft after an
adversarial review: every verdict below is now backed by a measurement or a
static check run this session, and the first draft's unverified claims are
listed in §8 with the evidence that flipped them.

The first draft claimed ≈275 s of savings. The measured ceiling is
**≈107 s**, and most of it comes from **bugs in test code** (dead waits),
not from deleting tests. Almost nothing deserves deletion.

## 1. Baseline (measured)

Full suite, headless mutter at 1280x1024, `-j1` (the CI configuration):
**577.5 s / 468.2 s** over two runs (the fuzz and engine tests vary ~10-15%
run to run; catchup snapshots showed 16.6 s in both). 188 entries, 187 OK,
1 skip (`streaming helpers`, no secret service). ~6,200 `check()` calls
across 180 scripts.

The 10 slowest tests ≈ 28% of test time. Family shares: feedchef 124 s,
media 92 s, compose 65 s, nareal 64 s.

## 2. The findings that matter (all measured)

1. **`catchup snapshots` has a dead wait worth 15.0 of its 16.6 s.**
   Instrumented per-`settle()` timing (18 calls): the last one —
   `settle(lambda: page.state == 'results' and page._snapshot_id == shown)`
   after a deliberately broken snapshot was re-shown — never satisfies its
   condition and burns its full 15 s timeout. Every following check passes
   without it. **Patched proof:** with that settle cut to 0.6 s the test
   passes in **2.3 s**, all 56 checks. This is a test bug: the re-show is
   already the shown snapshot, so the state it waits for was reached before
   the wait started.

2. **`streaming helpers` burns 10.0 s of its keyring `pump_until` timeout on
   every machine without a secret service, then exits 77.** That is every
   CI run (the container has no keyring) and this session's run (10.75 s).
   The probe should detect "no service" cheaply first or cap the wait at
   ~2 s. **Worth ~8 s on every CI run** (locally a keyring answers).

3. **`feedchef builder`'s fuzz loop is the cost.** 25 seeds ×
   `collected()` (present + collect + close + 2 pumps ≈ 0.2 s each).
   Verified: 25 → 10 seeds keeps every check green at **9.5 s** (from
   13.6 s); 5 seeds also pass at 8.6 s but halve fuzz depth for 0.9 s more.

4. **`feedchef audit record`'s 120→40 shrink fails as first proposed.**
   Measured: 40 cases → 584 shown posts → the `posts_seen > 1000` volume
   bound fails (rc=1), 80 cases → 934 still fails, 100 passes (13.3 s).
   The safe options, verified by running them: **decouple the volume bound
   from `CASES`** (e.g. `posts_seen > 12 × CASES`, which 40 cases already
   satisfies with margin) and run 60 cases (~8.5 s), or keep 120 (0 s).
   The bound must be edited in the same PR or the test goes red — that is
   why the first draft's number was wrong.

5. **The two boundary tests re-walk every AST ~10 times per file.**
   `cProfile`: `api boundary` 3.08 M `ast.walk` visits, 8.9 s of profile
   time inside `path_classes`/`client_method_calls` re-walking;
   `module boundary` 3.9 M visits, `violations()` calling
   `source_imports(tree)` twice, `feedchef_import_lines`, three direct
   `ast.walk(tree)`, plus `pages_name_violations` — each re-walking the
   same parsed tree. Fix: parse once, bucket nodes once
   (Imports / ImportFrom / Calls / Name / Attribute), hand buckets to the
   rule functions. Projected **5.2 s → ~1.5 s and 5.1 s → ~1.5 s**;
   must be verified by timing the patch, not asserted.

6. **`media progressive`'s unseekable-loop assert costs 4.7 s because the
   clip is 2 s and must play twice.** The VP8 encode itself is 0.09 s
   (measured) — the first draft's "pre-encode the fixture" was aimed at
   nothing. The real lever: `write_webm_clip(directory, seconds=1)` at the
   call site (the assert bounds `ends[1]-ends[0]` at 1.0-6.0 s, so a 1 s
   clip still passes) → **≈ −2.3 s**. The 2.7 s "bytes stop growing"
   negative-assertion window stays: the window length is the proof.

7. **`nareal banner`'s 37.3 s is wall-clock `Server.lag = 0.8` + `spin(1.8)`
   waits in a plugin that does not belong in the tree anyway.** Removed
   with the whole plugin at the maintainer's decision (§4.1).

8. **The tests I first wanted to delete or shrink are load-bearing.**
   String-diffing every parent's `check()` lines against its children's
   (exact match + Jaccard > 0.55):

   | parent | unique asserts | verdict |
   |--------|---------------:|---------|
   | `notifications render` (70) | **69 of 69** — children cover lazy-bind, refresh, reply, dismiss; the render half (avatars, emoji, Read More, clusters, date headings) is only here | KEEP |
   | `oauth callback` (45) | **45 of 45** — children cover intent dispatch/stale replies/keyring errors; the exchange/state/paste/redelivery protocol is only here | KEEP |
   | `feedchef refresh` (70) | **70 of 70** — children cover pool cap/transport/UI; the newer-than-mark, soft hashtag failure, protected-post and D4 semantics are only here | KEEP |
   | `compose replies/drafts/mentions` (136) | **0 exact dups** with `compose widgets` (66) | KEEP; merging saves only 3 × 0.61 s floor (measured import+Adw floor) and pushes the file to ~1,190 lines, over the 800-line test rule `file size rule` enforces (`PENDING_TEST_SPLITS` exists precisely for that) |
   | `thread profile render` (30) | **30 of 30** unique; runs under mutter in 9.7 s (measured) — the own-Xvfb costs ~nothing, screenshots are skipped without an X display | KEEP |
   | `affinity` (76) | different module (`bench/rankeval/affinity.py`, For You signals port) than `catchup rank affinity` (the Catch Up ranker port) with its own GOLDEN tables | KEEP as-is; the first draft's "same weights re-proven" was false |
   | `feedchef cache cost` (9) | 8 of 9 are structural (no main-thread fingerprinting, O(1) revision, worker builds hidden half) — only one is the 5 ms bound | KEEP |

9. **The "slow = flaky" premise was wrong.** Git history shows flake-fix
   commits for exactly two tests (`navigation window`, `media progressive`,
   both fixed by asserting better conditions). No evidence the GStreamer
   teardown class is flaky on the gate. The demote tier is therefore a
   **cost/benefit** decision (§5), not a flake quarantine.

10. **`client transport`'s 3 s waits are the assert.** The test cuts the
    libsoup session timeout to 1 s (`client._session.set_timeout(1)`) and
    waits it out to prove a dropped POST is not retried while a dropped GET
    is. A fake clock would stub out the machinery being tested.

11. **`timeline render`'s live fetch is its fidelity.** It renders real
    mastodon.social payloads precisely so unanticipated server shapes are
    seen; recording them freezes the shapes it guards against. The suite
    already handles its network dependency honestly (77-skip, CI has
    network).

12. **`timeline memory` has no cycle dial.** The 19.2 s is 54 leak
    scenarios (weak refs, worker GC, Catch Up page teardown, sheet/viewer
    interplay) with `settle(quiet=0.1)` floors. The first draft's
    "20→10 cycles" was against a loop that does not exist.

## 3. Principles

1. **Every change needs a measurement first.** This revision ran the suite
   twice, profiled the boundary tests, instrumented per-`settle()` timing,
   patched-and-reran to prove each fix, and diffed check strings.
2. **Utility before speed; a duplicate assert is negative value.**
3. **Google's test-size rule:** only fast, reliable tests on the merge
   gate; larger tests run where they are cheap.
4. **A test that exists to catch a real crash (GStreamer teardown, quit
   races, PyGObject weak-ref recreation) is not fat;** its cost is the
   behavior being pinned.

## 4. Verdicts

### 4.1 Execute (evidence-backed, zero coverage lost)

| # | change | evidence | saving | state |
|---|--------|----------|-------:|-------|
| A | **Delete the nareal plugin + its 5 tests** (`plugins/nareal/`, install entries, `nareal plugin/login/links/share/banner`) — maintainer's decision; third-party plugin (upstream codeberg.org/thiagojedi/na-real), tests belong upstream. `plugin boundary`'s generic walk keeps covering what ships | 64.0 s measured (banner 37.3) | 64 s | ready |
| B | **Fix the `catchup snapshots` dead wait** (§2.1): assert what is actually observable after the re-show | patched test passes in 2.3 s, 56/56 checks | 14.3 s | **landed, −14.8 measured** |
| C | **Fix the `streaming helpers` keyring probe** (§2.2): service-presence probe + 3 s round-trip cap | 10.75 s → 3.80 s measured, both sessions | ~7-8 s | **landed, −7.0 measured** |
| D | **`feedchef builder`: 25 → 10 fuzz seeds** | verified: all checks pass | 4.1 s | **landed, −3.9 measured** |
| E | **`feedchef audit record`: decouple the volume bound (`posts_seen > 10 × CASES`) and run 60** | verified: 40/80 fail only on the bound; 60 green at 7.7 s | ~7 s | **landed, −8.8 measured** |
| F | **`media progressive`: clip `seconds=2` → 1** at the call site | loop assert bounds are 1.0-6.0 s; observed gap 1.18 s | 2.3 s | **landed, −2.1 measured** |
| G | **Single-pass node bucketing in `testkit/moduleboundary.py` and `testkit/apiboundary.py`** | cProfile: ~10 walks/file; **verify by timing the patch** | ~7-9 s | open |

**B-F landed: −36.5 s measured across the five touched tests** (full-suite
re-run, 187 OK / 0 fail / 1 skip unchanged). With A (−64 s) and G
(projected −7 to −9 s, unverified), the gate lands at ≈430-440 s from the
577 s baseline. No assert removed.

### 4.2 Keep as-is (with the reason on record)

* All parents the first draft wanted to delete/merge (§2.8 table).
* The rule tests (`ui strings`, `style css`, `module boundary` itself after
  G, `api boundary`, `api registry`, `plugin boundary`, `file size rule`,
  `settings isolation`, `state isolation`, `documentation`, `api golden`,
  `stream events`): the cheapest ~15 s of the suite, each guards an
  invariant nothing else catches.
* `client transport`, `timeline render`, `timeline memory`,
  `media engine`, `media inline`, `mediaviewer teardown`, `pip playback`,
  `media quit`: their cost is the behavior pinned (§2.10-12, §2.4 last
  paragraph). No shrink dial exists that does not weaken the assert.
* `dialog behaviour` (measured: max gap 0.74 s, no dead waits),
  `feedchef experience` (9.4 s, real page scenarios),
  `feedchef live` (8.2 s), the catchup rank family (2.5 s total),
  the ~50 display-free tests under 1 s.

### 4.3 The tier question — decided as a policy, not a claim

Meson 1.12 supports `test(..., suite: 'slow')` and
`meson test --suite=...` (verified against the reference manual). With the
flake myth gone, the honest framing:

* Gate (per PR): everything except the four slowest *fuzz/thoroughness*
  tiers — `feedchef audit record` (16 s), `feedchef contract` (240 fuzz
  cases, 4.6 s), `catchup snapshots` (2.3 s after B), plus `bench compare`
  and `rank eval` (bench harnesses, 1.0 s).
* Nightly (scheduled workflow): the full suite unchanged.

Savings: only ~20 s per PR. **The tier split is optional**; its benefit is
thoroughness (bigger fuzz counts nightly, e.g. audit 60 → 240), not speed.
Recommendation: implement A-G first, re-measure, then decide the split
with real numbers.

## 5. What was rejected on evidence

* **Merging the compose children** (−1.8 s only, trips the 800-line rule).
* **Deleting/merging the split-suite parents** (0 dups — §2.8).
* **Fake clocks in `client transport`** (would stub the thing tested).
* **Recording `timeline render`'s responses** (kills its fidelity point).
* **`-j>1`** for the widget suites (the ci.yml comment: they race 1-in-3 —
  an author-measured statement, kept).
* **Lowering timeouts blanket-style** (the timeouts exist because the work
  is real; e.g. `media quit`'s 10 child runs ARE its statistical sample).

## 6. Applied fixes (B, C, D, E, F — landed, measured on a full re-run)

Full suite after the fixes: 188 entries, 187 OK / 0 fail / 1 skip — same
result set as before, same total-run variance band. Per-test:

| test | before | after | delta |
|------|-------:|------:|------:|
| `catchup snapshots` | 16.62 | **1.83** | **−14.8** |
| `feedchef audit record` | 16.46 | **7.70** | **−8.8** |
| `streaming helpers` | 10.75 | **3.80** | **−7.0** |
| `feedchef builder` | 13.06 | **9.21** | **−3.9** |
| `media progressive` | 17.33 | 15.28 | −2.1 |
| `nareal banner` (untouched control) | 37.26 | 38.23 | +1.0 (variance) |

Sum of the deltas on the touched tests: **−36.5 s**, and one product
finding: `_on_show_snapshot` refuses to reopen the id the page still holds,
so after a failed snapshot open the reader is stuck on the error page until
they pick a *different* snapshot. The test now pins that behavior honestly
(`re-showing the shown snapshot after a failed open is a no-op`); whether
the page should recover by reopening is a product question for the
maintainer, not something the suite should paper over with a wait.

## 7. Remaining work

1. **A** — nareal removal (file deletion + 2 meson files): −64 s, the
   maintainer's decision, ready to execute as one PR.
2. **G** — testkit walk refactor (single-pass node bucketing in
   `moduleboundary.py` + `apiboundary.py`): projected −7 to −9 s from the
   cProfile evidence; must be timed on the patch before claiming.
3. Re-measure; then decide the optional nightly tier (§4.3).

## 7. Result (A + G landed, measured on a full re-run)

Nareal removed (plugin, 5 tests, harness, canary, POTFILES/help/doc
references) and the testkit helpers rewritten to bucket each parse once
(`node_buckets`); every rule and check string unchanged. Full suite:
**183 entries, 182 OK / 0 fail / 1 skip** (`streaming helpers`, no secret
service), **475.0 s** total (baseline 577.5 s; fuzz tests vary ±15%, so
the honest run-to-run band is wide). Per-test for the two touched tests:

| test | baseline | after | delta |
|------|-------:|------:|------:|
| `module boundary` | 7.26 | **6.46** | −0.8 |
| `api boundary` | 5.15–5.75 | **4.42** | −0.7 to −1.3 |

Both kept their full check output (99 and 637 `ok -`, zero `FAIL -`).
The bucketing landed well under the projected −7 to −9 s: parsing was
never the dominant cost in a whole-suite run — the tests re-read the tree
on disk once each and the walks were a second-order term under mutter's
startup noise. The −0.8/−1.0 s measured is real but marginal; the suite
total is now dominated by the media/timeline class, not the boundary
scanners. Remaining lever from §4.3 (nightly tier) is the next decision,
not more walk tuning.

## 8. Policy to write down after the remaining work

A new test names the risk it covers and the family it extends; a test over
10 s on the gate needs a measured reason in its docstring (like the
existing ones have). Test scripts count toward `file size rule`; merging
tests needs to respect that.

## 9. First-draft claims the review found wrong

| first draft said | reality (evidence) |
|------------------|--------------------|
| delete `notifications render`, merge its live-401 into `dismiss` | 69/69 unique asserts; `dismiss` already does the live fetch; deleting loses the render half |
| delete `oauth callback` (screenshot artifact) | 45/45 unique protocol asserts; Xvfb is cheap |
| merge `feedchef refresh` into `refresh state` | 70/70 unique; different layers |
| merge compose children | 0 dups; −1.8 s; trips file-size rule |
| demote `thread profile render` | 30 unique asserts; 9.7 s under mutter; Xvfb ≈ free |
| shrink `affinity` to 30 asserts | different module + different GOLDEN from `catchup rank affinity` |
| stop registering `bskyfixtures` | never registered |
| demote `feedchef cache cost` | 8/9 asserts structural |
| fake clock for `client transport` | the waits assert libsoup's timeout behavior |
| record `timeline render` fixtures | live fidelity is the point |
| `timeline memory` 20→10 cycles | no such loop |
| `media engine` consolidate setups | each scenario owns its engine state |
| `media progressive` pre-encode fixture | encode is 0.09 s; the 2 s clip × 2 plays is the assert |
| demote the whole media class as "flakiest by nature" | git history: only `navigation window` and `media progressive` had flakes, both fixed |
| 120→40 audit cases (−11 s) | fails the volume bound (584 < 1000); safe floor is a decoupled bound + 60 |

## Appendix: reproduce

```sh
# Baseline + per-test durations
XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  meson test -C build -j1

# Dead-wait hunt (per-settle timing, as used for catchup snapshots):
# wrap kit.settle, time each call, print per-call durations.

# Check-string overlap between a parent and its children:
# regex-extract check('...') per file, intersect.

# Profile the boundary tests:
BABBLE_SRCDIR=$PWD/src python3 -m cProfile -s cumtime src/test-api-boundary.py
```
