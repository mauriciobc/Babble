# Maintenance plan v3

*Evidence-led maintenance: fix what is known, measure only what is not.*

Status: Active, drafted 2026-12-08 against `main` at 4ff6352. Working note
(English only; see `Docs/documentation-policy.md` section 3.4).

This plan supersedes the v2.1 draft. It keeps every goal of v2.1. Where an
item rested on a false or stale premise, it is re-aimed at what the item was
trying to achieve. The **Intent → v3** table at the end maps each v2.1 idea
to where it went.

## Principles

- Meson tests are the only enforcement plane. The 800-line limit stays. No
  big-bang reorganization. No telemetry. Flathub work is human-only
  (`Docs/flathub.md`).
- Decisions follow evidence. Where the evidence already exists (the GIR
  sweep in `Docs/gnome-review.md`, the known flake list, the
  `feedchef.deps` simulations), use it instead of measuring again.
- Heavy features sit behind a setting and cost nothing when off.
  `feed-chef-enabled` already does this. Flags are fine; the open question
  is which defaults they have.
- Nothing in this plan blocks anything else. Each track ships on its own.

---

## Track 0: Safe ground (do first, about a day)

### 0.1 Workspace cleanup without losing work

*Goal: reclaim disk space and reduce confusion with zero risk to unfinished
work.*

- Delete `.eval-accounts.md`. Its accounts are gone, so the file only holds
  stale credentials.
- Take an inventory of the worktrees (16 on 2026-12-08). For each, record
  its **owner** (another tool's worktree directory, `.claude/worktrees/`, or
  a hand-made `Babble-*` checkout), lock state, `git status` (dirty or
  untracked files), any git-excluded proof folders, and running processes.
- Back up three things, not just refs: `git bundle create … --all`, a
  tarball of each worktree's untracked and excluded files, and
  `git stash list`.
- Delete branches only if they are merged into `main`, by hand (175 local
  branches; 343 refs including remotes and tags). Never touch a worktree
  owned by another tool, a locked one, or a live one.
- Build dirs: remove unreferenced `build*` dirs, using `sudo` or a
  container for the `nobody`-owned ones. Root trace files (`babble.syscap`
  at 433 MB, `babble.perf.data*`) are gitignored laptop clutter: delete or
  archive them.
- The inventory script lives in a git-excluded tools folder, not in
  `tools/`. Laptop state stays out of shipped code.

### 0.2 Test baselines from data that already exists

*Goal: know where test time and flakiness go before optimizing.*

- Pull job and step timings for the last ~30 CI runs
  (`gh run view --json jobs`). This answers whether setup or the suite
  dominates.
- Add `actions/upload-artifact` for `build/meson-logs/testlog.json` and
  `ci.log` in `.github/workflows/ci.yml`. Per-test durations from then on.
- Keep a **flake ledger** in this file, starting from the known cases:
  `plugin panel`, `media progressive`, `compose transactions`,
  `navigation window`. Add a new entry only when a CI failure passes on
  rerun. A short list beats a computed rate that has no source data.
- The AST import classification of the tests moves to Track B, where it
  decides the migration order and any display-free CI lane.

---

## Track A: Defect queue

*The bugs and flakes that are already known. Re-check each item against
`main` before starting; the open-work notes may be stale (the `explore.py`
freed-page bug, for one, was fixed in #177).*

| # | Item | Notes |
|---|------|-------|
| A1 | DEF-20: a post streamed during Home's first load lands at the bottom and sets `oldest_id` | User-visible |
| A2 | `PagedPosts.close_requests()` does not close `TimelinePage._stream_scope` | Small fix plus a test |
| A3 | DEF-11 twin: `timelinepage` / `notificationctrl` catch only `GLib.Error` around `_finish` | Recorded in `Docs/IMPROVEMENTS.md` |
| A4 | A dropped `ProfilePage` is freed only by cyclic GC (cycle not located) | `timeline memory`-style test |
| A5 | Abandoned scheduled replacement keeps the original; abandoned thread post drops the saved draft | Compose correctness |
| A6 | GStreamer teardown deadlock: record it as a known bug, or attempt a fix within a set run budget | Maintainer's call |
| A7 | `plugin panel` hang (about 1 in 5 runs historically) | Its own investigation |
| A8 | Inline GIFV (`gl=False`) loop on an unseekable source has no direct test | Test only |

Rank these by user impact. A1, A4 and A5 come before the flakes.

---

## Track B: Test harness

*Goal of v2.1's pytest pilot: less boilerplate and better failure output,
without fragmenting the suite.*

### B1 Standardize on stdlib `unittest`, run one file at a time by Meson

Why `unittest` rather than pytest:

- The exit-77 skip contract survives unchanged. A pytest file-level skip
  exits 0, so Meson would record a pass and CI's unexpected-skip check
  would stop seeing it.
- No new dependency and no plugin autoload drift between machines.
- Files still run by hand (`python3 src/test-x.py`).
- Plain `setUp` and helper calls are easier to grep than name-injected
  fixtures.
- pytest can still run `unittest.TestCase` files locally for `-k`
  selection and nicer output, once the import of hyphenated `test-*.py`
  filenames is confirmed to work. Meson and CI do not depend on it.

Steps:

- Add a `testkit` base providing the display check (`sys.exit(77)`), the
  `GSETTINGS_BACKEND=memory` preamble, and shared assertion helpers. This
  replaces the 104 local `check()` definitions.
- Prove it on two files first: one display-free (e.g.
  `test-catchup-rank-pipeline.py`) and one GTK. The skip check must still
  report SKIP, and the CI skip parser must still pass.
- After that, convert files **when they are touched**. No sweep.
- `test-test-hygiene.py`: accept the new style. Once most files have
  moved, forbid new local `check()` definitions.

### B2 Use the migration as the seam for the size problems

- `PENDING_TEST_SPLITS` (`test-home-filters.py` at 1,016 lines,
  `test-paged-list.py` at 1,067): split them during their conversion.
- The pile-up at 800 lines: on 2026-12-08 ten files sit at exactly 800
  lines and seven more at 797–799, mostly Feed Chef tests. Treat this as
  the signal that lines are being trimmed to fit. When one of these is next
  touched, split it along a real seam (conversion to `unittest` usually
  provides one) or declare an `EXCEPTIONS` entry in
  `src/test-file-size.py` with its seam named. Trimming comments or asserts
  to fit is not allowed.

### B3 Display-free CI lane, only if 0.2 shows a need

Run the AST classification of `src/test-*.py` and the `bench/` targets:
pure Python / `gi` without GTK / GTK / Xvfb / WebKit. Split out a lane that
runs before mutter only if container or display setup clearly dominates the
job time. Keep `-j4` and the `is_parallel: false` pins as they are.

---

## Track C: Distribution and platform

*Goal: confidence that what CI builds actually works in the sandbox, and a
deliberate API floor.*

### C1 Interactive Flatpak checklist

CI already builds and lints the manifest. What it cannot test, against
`build-aux/flatpak/io.github.mauriciobc.Babble.json`:

1. OAuth loopback and the `babble://oauth/callback` handoff
2. Portals: file chooser, screenshot/share, background notifications
3. Composer spellchecking (`libspelling` and runtime dictionaries)
4. GStreamer playback, with and without the codec extensions
5. The WebKit column inside bubblewrap
6. A `finish-args` least-privilege review

Use the maintainer's own account, read-only, and do not post. Write the
results up as a repeatable checklist to run before releases.

### C2 API floor: enforce it rather than re-audit it

`Docs/gnome-review.md` already holds a GIR sweep with zero headroom
(`Adw.Sidebar:prefix` is exactly 1.10). Turn that sweep into a repeatable
script or Meson test, so a future change cannot silently raise the floor.
Whether to stay on GNOME 51 or shim for older runtimes is decided in G4.

### C3 Optional-dependency degradation

*Goal: non-Flatpak installs and broken dependencies degrade cleanly.* Only
Feed Chef uses `numpy`, `py3langid`, `kmedoids` and `segno`, so Catch Up is
out of scope. The Flatpak bundles all four, so this covers dev, distro and
broken-update cases. Extend the existing in-process simulation
(`deps._modules[name] = None`, as `test-feedchef-langguess.py` and
`test-feedchef-builder.py` already do) into one test that knocks out each
dependency in turn and asserts Feed Chef degrades without errors. This
replaces a separate CI job with a cheaper, gating test.

---

## Track D: Security and robustness

Existing tested protections stay as they are: OAuth PKCE and `https://`
enforcement, the keyring wrapper, the ephemeral WebKit session, Feed Chef
audit redaction, and the third-party license records.

- **D1 Keyring and OAuth cleanup.** Confirm that account removal and
  failed logins leave no token or client secret behind, against
  `test-account-store.py` and `test-oauth-callback.py`.
- **D2 Plugin trust model.** `BABBLE_PLUGIN_PATH` is not a trust boundary:
  whoever can set it can also set `PYTHONPATH`. Its goal (knowing what code
  gets loaded) is still worth meeting. Document the trust model: plugins
  are local code, none are auto-loaded remotely, and the variable is a
  developer hook. Confirm that a user-dir plugin shadowing a shipped one is
  intended. Decide whether the Flatpak build should ignore the variable.
- **D3 WebKit navigation.** `classify_navigation` in `webcolumnnav.py`
  already handles `about:`/`data:`/`blob:`. Add test cases for it
  (top-level vs frame, new window) so it stays correct.
- **D4 Weakconnect allowlist justification.** *Goal: every allowlisted
  connect has a stated reason it is safe.* Use the existing `reason` field
  instead of a schema change. Rewrite the 29 `"baseline: predates the
  check"` reasons (of 40 entries) with a lifetime rationale: dialog-lived,
  transient, page-lived or app-lived. Fix the ones that cannot be
  justified; `streaming.py`, `window.py` and `profileheader.py` are the
  likely candidates. Then make `test-weakconnect-sites.py` reject new
  `baseline` reasons.

---

## Track E: Localization

*Goal: catch translation breakage. pt_BR is a primary interface language.*

- **E1** Add a **gating** test that sets `LANGUAGE=pt_BR` itself (as the
  locale note in `src/meson.build` asks) and builds the main window and key
  dialogs under `G_DEBUG=fatal-criticals`. It asserts zero criticals and
  non-collapsed sizes, with no English pixel widths. Keep it narrow enough
  to be stable from day one; a non-gating test would rot. The geometry
  suites stay pinned to `LC_ALL=C`.
- **E2** Add a glued-msgstr check: a static scan of `po/pt_BR.po` for words
  glued across continuation lines, which `msgfmt` and review both miss.

---

## Track F: Docs and small tooling

- **F1** Extend `src/test-docs.py`: check relative links across all
  `Docs/*.md` and the root docs (`PERFORMANCE.md`, `MEMORY-LEAKS.md`,
  `CATCH-UP.md`, `FEED_CHEF_PRD.md`, `TO-DO.md`). Enforced, not a one-time
  audit.
- **F2** Archive superseded plans one topic cluster per PR, with redirect
  stubs where they are linked. The bilingual policy is unchanged.
- **F3** Optional: a `--write` mode for the `install_data` list, inside
  delimited markers in `src/meson.build`, with non-`.py` entries preserved.
  No configure-time globbing.
- **F4** Optional: fold a `gi.require_version` consistency check (one
  version per namespace) into an existing static test, not a new one.
- Typing and Ruff: annotate new pure APIs as written; enable at most one
  new Ruff rule at a time, only where churn is minimal. No coverage
  targets.
- Catch Up (`src/catchup/rank*.py`) and Feed Chef (`src/feedchef/`) stay
  separate ranking pipelines.

---

## Track G: Product decisions (ADR, not a gate)

*Goal: align maintenance effort with direction.* One page, written by the
maintainer, superseding the 2026-10-20 framing in `Docs/ROADMAP.MD`:

1. Should `feed-chef-enabled` default to `false`?
2. Catch Up vs Feed Chef: two products, or does one fold into the other?
   The ranking engines stay separate either way.
3. Bluesky tier (`src/bluesky*.py`): core, gated, or optional.
4. The API floor (from C2): stay on GNOME 51, or shim.
5. The open-PR queue.

---

## Health snapshot

No targets and no monthly ritual. Update these when a track finishes:

- CI job time split (setup vs suite) and the slowest 10 tests
- Flake ledger length
- Files at 795+ lines and `PENDING_TEST_SPLITS`
- Allowlist entries still on the `baseline` reason
- Files still defining a local `check()`
- Broken doc links

## Suggested order

1. Track 0 (both parts)
2. A1 / A4 / A5, alongside the B1 proof on two files
3. C1 Flatpak checklist
4. G ADR, whenever ready, since nothing waits on it
5. Everything else as it gets touched

## Non-goals

- No rewrite or big-bang directory reorganization.
- No single canonical build directory; per-worktree `build-*` dirs stay.
- No telemetry.
- No Flathub submission automation.

---

## Intent → v3

| v2.1 idea | What it was after | Where it went |
|---|---|---|
| Workspace audit + bundle | Reclaim space safely | 0.1, with fuller backups and ownership checks |
| testlog upload, p50/p95, flake rate | Know time and flake costs | 0.2 timings + flake ledger |
| AST import classification | Know which tests need what | B3, for migration order and CI lane |
| Product ADR, Option A/B | Focus the effort | G1–G2, as a feature-flag default question |
| Bluesky tier | Bound core scope | G3 |
| Flatpak runtime checklist | Sandbox works for real | C1, unchanged |
| API floor audit | Don't drift above GNOME 51 | C2, enforcing the existing sweep |
| Pytest pilot | Less boilerplate, better output | B1, as `unittest` |
| `lifetime` field | Justified allowlist entries | D4, via the `reason` field |
| pt_BR smoke test | Translation safety | E1, gating, plus E2 |
| Pending splits with owner/date | Don't let them linger | B2, split during conversion |
| Don't churn 800-line files | Avoid busywork | B2, split at real seams on touch |
| Optional-deps CI job | Graceful degradation | C3, in-process gating test |
| Plugin path hardening | Know what code loads | D2, trust model doc |
| WebKit nav audit | Safe navigation | D3, test cases |
| Keyring cleanup | No credential leftovers | D1, unchanged |
| require_version check | Consistent GI versions | F4, folded into an existing test |
| install_data `--write` | Less manual list upkeep | F3 |
| Link audit | Trustworthy docs | F1, enforced |
| Monthly metrics | Health over time | Snapshot updated per track |
| (missing) | Actual bugs | Track A |
