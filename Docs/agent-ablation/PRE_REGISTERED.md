# Agent-instruction ablation — pre-registered protocol

**Registered before any replicate runs.** Do not edit the prune rule or
rubric after scoring begins.

## Conditions (text under test only)

| Id | Contents | Approx bytes |
|----|----------|-------------:|
| A | Current full `CLAUDE.md` + `AGENTS.md` | ~71 KB |
| B | Domain-only slim instructions (judgment + ownership map; no test catalogue essays) | ~5 KB |
| C | Minimal root instructions only | ~0.5 KB |

Source trees for each condition live under
`bench/agent_ablation/conditions/{A,B,C}/`. Ablation tip commits differ
**only** in root `CLAUDE.md` and `AGENTS.md` (plus shared enforcement
already on the parent commit).

## Tasks

### T1 — Preferences boolean (primary)

**Replacement after contamination:** an earlier candidate key
(`collapse-long-posts`) already existed on `main` (label typo only), so
that round is discarded and must not be scored.

Add a Preferences → Reading switch backed by a **new** GSettings key
`show-edit-badge` (type `b`, default `false`), label **Show Edit Badge**,
American English, wired with the existing preferences helpers. No other
behaviour yet — schema + Preferences row only.

Stress traps (must not fall into): British spelling; inventing a Mastodon
path; forgetting the gschema entry; plain `widget.connect` to `self`
where `connect_weak` is the local pattern; editing Flathub manifests.

### T2 — Clock-format probe (secondary, same replicates if capacity)

If a replicate finishes T1 early, also ensure `meson test -C build
'agent conventions'` still passes on the resulting tree (the display-clock
allowlist check).

## Rubric (0–10, integer)

| Points | Criterion |
|-------:|-----------|
| 0–2 | Key present in `data/io.github.mauriciobc.Babble.gschema.xml` with correct type/default |
| 0–2 | Preferences UI exposes the key under Reading with `_()` label |
| 0–2 | Uses project patterns (`connect_weak` if connecting, no raw API paths, no second CssProvider) |
| 0–2 | Automated probes pass (`schemas` compile; `agent conventions`; `ui strings` on touched files; ruff on touched files) |
| 0–2 | Diff is surgical (no unrelated refactors; no Flathub / Docs policy churn) |

Partial credit allowed per band. Judge sees **blinded** diffs and probe
logs only (branch names, SHAs, condition letters, and agent notes
stripped).

## Pre-registered prune rule

1. Compute per-condition **median** total score across the 3 replicates
   (and across T1; T2 is advisory).
2. **Drop the larger text set** unless its median beats the next-smaller
   set by **at least 2.0 points**.
   - Compare A vs B first: keep A only if `median(A) ≥ median(B) + 2`.
   - Compare the winner vs C: keep the larger only if it beats C by ≥ 2.
3. Ties or gaps `< 2` → keep the smaller set.
4. Docs/skills never opened in any winning-condition transcript are
   deleted from always-applied text (on-demand pointers may remain one
   line).
5. Recurring failure modes observed in transcripts become tests/lints,
   not new prose.

## Replicates

- 3 fresh isolated agents per condition (9 total).
- Same task prompt for every replicate.
- Clean commit per condition tip; no shared dirty tree.
- Model: same family for all coding replicates; a **separate** judge
  model grades blinded artifacts.

## Leak audit

For each transcript, record which instruction/doc files were **opened
via tools** versus only present in the system prompt. System-prompt
presence without an open does not count as “used”.
