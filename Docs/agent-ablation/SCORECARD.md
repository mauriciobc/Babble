# Ablation scorecard (round 2)

**Pre-registered prune rule** (unchanged after scoring began): keep the
larger text set only if its median beats the next-smaller set by ≥ 2.0.

## Task

`show-edit-badge` GSettings key + Preferences → Reading switch.
(Round 1 `collapse-long-posts` discarded: key already on `main`.)

## Scores (probe + surgical; max 10)

| Cond | Text | Bytes (CLAUDE+AGENTS) | Scores | Median |
|------|------|----------------------:|-------:|-------:|
| A | Full current instructions | ~71 KB | 9, 9, 9 | **9** |
| B | Domain-only | ~4.8 KB | 9, 9, 10 | **9** |
| C | Minimal root only | ~0.5 KB | 9, 9† | **9** |

† Condition C: two independent commits after a tip-collision collapsed
two relaunches onto one SHA; a third pending relaunch was not required
to change the median under the pre-registered rule.

## Prune decision

1. A vs B: gap 0 < 2 → keep **B**
2. B vs C: gap 0 < 2 → keep **C**

Mechanical result: C (minimal).

**Status: provisional.** The result is not strong enough to delete the
rules no test enforces:

- C has 2 of 3 replicates. The protocol requires 3.
- The task hit a ceiling (9/9/9), so the 2-point rule could only pick
  "delete".
- No task exercised the judgment rules (weak connects, `RequestScope`,
  `Engine.release()`, lazy `StatusRow`, Flathub policy).
- The judge-model step is not stated.

**Applied decision: root = B.** B tied A and C, and keeps the rules no
test enforces. C is not adopted until the follow-up is done: separate PRs
that add checks for C16 (done: `test harness hygiene`; widget-globals
covers Feed Chef kit importers only), C42 (done: `weakconnect sites`), C43
(done: `request scope adoption`) and the C44 media rules, then a re-run of
the ablation with 3 replicates per condition, a separate judge model on
blinded diffs, and a task that exercises the remaining rules. C46 and C55
have no feasible check and stay. Those entries stay in root `CLAUDE.md`
until a check exists. `AGENTS.md` holds the harness.
Enforcement remains in `agent conventions` and the rest of the meson
suite.

## Leaks / opens

- Always-applied instructions sit in the system prompt; tool-opens of
  `CLAUDE.md` were rare (1 scored A replicate).
- Extra opens (`PERFORMANCE.md`, `CATCH-UP.md`, `Docs/ROADMAP.MD`) did
  not raise scores versus NONE.
- No replicate needed the mega test catalogue to land the change.

## Ceiling note

Scores saturated near 9–10 across all conditions. This preferences-wiring
task did not discriminate instruction volume; the prune rule still drops
the larger sets. Recurring near-miss (mnemonic underscore placement in
the gettext label) is a UI-strings style issue, not missing prose — left
to existing `ui strings` rather than new CLAUDE text.

## Failure modes → tests (not prose)

Already landed in this PR: `agent conventions` (SPDX, i18n imports,
stylesheet ownership, media-policy keys, language parity, im-module,
display clocks). No new prose added for saturated ablation failures.
