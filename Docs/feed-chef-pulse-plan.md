# Feed Chef pulse journal: Phase 1 plan

Working note. Phase 1 of the approved PRD
*Feed Chef PRD v2.1: adaptive baseline, measure first* (Claude Doc, approved
2026-12-12 after three technical-lead review rounds). Phase 1 measures; it
changes no ranking and keeps `ENGINE_REV` at 17.

## What ships

| Piece | Where |
| --- | --- |
| Line builder and sampling decision | `src/feedchef/pulse.py` (new, display-free, on the `install_data` list) |
| Named journals `outcomes` and `pulse` | `src/feedchef/decisionlog.py` |
| Pass-through of the delta | `stages.cook` / `stages.recompose` / `refresh._rank_union` take `delta=pulse.Delta(...)`; only the live `refresh.recompose` supplies it |
| Explicit first-page mode | `engine.process_feed(..., mode=)`; the feed source passes `cook.mode` at hop 0 |
| Commit-time write | `FeedChefSource._absorb_result` calls `pulse.commit(engine, result)` |
| Analysis tool | `bench/feedchef_pulse.py` (stdlib, not installed) |
| Tests | `src/test-feedchef-pulse.py` (`feedchef pulse` in `src/meson.build`) |
| User-facing text | Clear Audit Logs dialog body (4 catalogues), `Docs/features.md`, manual chapter 13, both editions |

`kitchen.py`, `feedchefrefreshsource.py` (800/800) and the ranking path are
not touched.

## Deviations from the PRD text

- **`delta` instead of `new_ids`.** The PRD names the keyword `new_ids`. The
  code passes one frozen `pulse.Delta(ids, scope_ids, truncated)`, because the
  line needs the scope part (`new_scope`, `new_tag`) and the truncation flag as
  well as the ids, and one object keeps `stages`/`refresh` to a single extra
  keyword.
- **`hot.head5` is a v1 field.** The headroom report (PRD §3.6, item 4) needs,
  per cook, the threshold that would make 5% of the page hot. That cannot be
  recovered from `tags` (which counts tags, not posts), so the line carries it:
  the best-tag heat reached by the top 5% of the posts (nearest rank), over all
  n, with the same rule as `hot.local`.
- **`hot.local` is null when `theta` is null.** With no trending modifier, or a
  non-finite threshold, nothing can be hot; null keeps "no threshold" apart
  from "nothing hot".

## Cost

Measured with `pulse.entry` on synthetic pages (worker thread, after the page
is shown):

| n | new posts | time |
| --- | --- | --- |
| 1000 | 0 | 4.1 ms |
| 1000 | 40 | 4.8 ms |
| 1000 | 200 | 11.6 ms |
| 120 | 120 (first page) | 4.7 ms |

Tokenisation of the new posts dominates. The PRD target (< 5 ms at n = 1000)
holds for ordinary deltas, not for a 200-post delta; that case is rare and runs
off the main thread. A line is about 1.2 KB with 40 tokens.

## Running the gate

1. Use the app normally for at least 7 days.
2. Find the journal: `pulse-g<N>.jsonl` in the account folder under the
   Feed Chef audit-log directory (*Open Logs Folder* in the Kitchen Report).
3. Run `python3 bench/feedchef_pulse.py pulse-g<N>.jsonl --recipe <id>`.
   Section 1 says whether the gate is readable (7 days, 5 samples in every
   waking hour).
4. Read the decision against PRD §3.7: the level check (section 3, share of
   recompositions outside [2%, 15%], with section 4's p90/p10 < 2), 2a
   (section 4: p90/p10 ≥ 2 and ≥ 30% of cooks with θ more than 1.5× off) and
   2b (section 6, v2.1 rule: 0.5–5 bursts per day, median ≤ 3 h, and at least
   14 of the top 20 tokens judged real topics by hand).
5. Commit the tool output and the decision under `reports/`.

## Acceptance

- The six test groups of PRD §3.5 pass in `src/test-feedchef-pulse.py`.
- Existing Feed Chef tests pass unchanged (refresh, refresh transaction,
  pipeline, optimizer, steps, audit).
- `ruff check src/`, `file size` and `documentation` pass.
