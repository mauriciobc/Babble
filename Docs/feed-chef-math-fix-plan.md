# Feed Chef math review: fix plan

Working note (English only, per `Docs/documentation-policy.md` §3.4).
Written 2026-12-08 (corrected the same day after the #193 and #194
reviews) from the Feed Chef math report and its verification
pack (`evidence/feedchef-review/`, git-ignored; `proof_checks.py` 24/24).
Finding ids (A1–A4, B–E, S1–S5) are the report's. Line numbers are as of
`09c1995` and will drift.

## 0. Summary

| Id | Finding | Severity | Work package | Estimate |
|---|---|---|---|---|
| B | Refresh heat cut hides every new post once ≥ (100−P)% of the pool is on screen | Reader-visible | WP1 | 2–4 h |
| C | Fire (90%) never runs on a 40-post page | Reader-visible | WP1 | 1–3 h |
| E | A finished time-window backfill restarts on every refresh | Reader-visible, network | WP1 | 3–6 h |
| A1–A4 | A/B optimizer cannot measure "more engagement" | Feature broken | WP3 (stopgap) + WP4 | 0.5 d + 3–6 d |
| D | Minimum Buzz slider is inert on recent tags | UI control has no effect | WP2 | 0.5–1 d |
| S1 | Connections bonus depends on hidden modifier order | Inconsistent | WP2 | 0.5–1 d |
| S2 | "Tone: Neutral" above "Removed: Read as negative"; spoiler ignored by language guess | Inconsistent | WP2 | 2–3 h |
| S3 | Low band and health alert misfire on normal feeds | False alarm | WP2 | 0.5–1 d |
| S4 | Linear fade zeroes older engaged posts | Ranking quality | WP2 | 3–6 h |
| S5 | Clustering caps at 5 groups | Disclosed limit | none | — |

Total: about 7–12 working days. Order: **WP1 → WP3 → WP2 → WP4**. WP1
and WP3 are independent and can run in parallel worktrees.

## 1. Ground rules for every work package

- **Failing test first.** Each fix lands with a meson test that fails on
  `main` and passes after. Port the matching case from
  `evidence/feedchef-review/proof_checks.py`; do not track `evidence/`.
- **Delivery model.** Dev, QA and Tech Lead subagents in
  `isolation: worktree`; the main session owns acceptance.
- **Real run before ready.** WP1 and WP2 change what a reader sees: run
  the dev build with a refresh-heavy session and read the log
  (`feedchef:` lines, contract errors) before calling the PR ready.
- **Baselines move on purpose.** When an outcome or golden number
  changes, the PR body lists old → new and says why. The `feedchef
  outcome gate` test compares the twelve seeded worlds with
  `bench/feedchefaudit/outcome-baseline.json`; it fails on any movement
  beyond tolerance or on an `ENGINE_REV` bump without a baseline update.
  Regenerate with `bench/feedchef_audit.py outcome --write-baseline` and
  paste that diff. Also run `outcome --field-shaped` and `field` and
  paste both tables when the change is reader-facing.
- **Docs.** `Docs/manual/13-feed-chef.md` and
  `Docs/pt_BR/manual/13-feed-chef.md` change together (`documentation`
  test); new UI strings go through `po/` (scan for glued msgstr).
- **Gates.** `ruff check src/`, the Feed Chef suites
  (`meson test -C build --list | grep -i feedchef`), `contract`,
  `feedchef audit`, `file size rule`, `ui strings`, `documentation`; then
  `gh pr checks` before "ready"; `ruff check bench/` too when the bench
  changes.
- **Stored data stays readable** (added after the #193 and #194
  reviews). A change to what a stage means bumps `ENGINE_REV`
  (`src/feedchef/auditconst.py`), and every reader of stored records
  (replay, `quality`, `history`, `health`, the optimizer) keeps the old
  rule for older revisions. A change to how a value is interpreted
  never rewrites the stored recipe: recipe hashes and experiment
  identities must survive an upgrade unchanged.
- **Tests of a removed field.** When a record field stops being read,
  grep the suites for fixtures that still set it; a check built on a
  field nothing reads passes whatever the code does.

## 2. WP1: refresh and heat correctness (B, C, E)

One PR, branch `fix/feedchef-refresh-math`. Estimate 1–1.5 days.

### 2.1 B — heat cut counts the protected posts

**Where.** `src/feedchef/kitchen.py:238` `apply_heat`;
`src/feedchef/contract.py:~560` `heat_violations` (`heat_count`, the
`protected_kept` rule); `src/feedchef/stages.py:~766` (guard overrun);
`src/feedchef/heat.py` `used` / `left_after` when the step is chosen.

**Cause.** `hide = floor(P × total / 100)` uses every post, protected
included, then all of it falls on the unprotected ones. With 10 of 40
protected under Hot, `hide = 30 = len(unprotected)`: every new post goes,
whatever its score. The docstring states this as the design (D6 in
`Docs/feed-chef-refresh-recomposition-plan.md`), so the contract encodes
it too.

**Decision.** On a recomposition the cut judges the *new* posts only:
`n' = len(unprotected)`, `hide = hidden_count(P, n')`. The protected posts
are neither counted nor hidden. This matches the manual's promise ("hide
the least engaging" of what arrived) and keeps the reader's screen
stable. Rejected alternative: rank protected and new together and only
skip protected victims — it still lets a weak screen push out strong new
posts.

**Changes.**
1. `apply_heat`: compute `candidates` first; `hide =
   heatmod.hidden_count(P, len(candidates))`. Keep "never all of them".
2. The step-down (`heat.used`) runs on `n'` too, so Fire's fallback
   reads the posts it will actually cut.
3. `contract.heat_violations`: `heat_count` becomes "hid exactly
   floor(P_used × n'/100) of the n' unprotected posts". Drop the
   `protected_kept` overrun allowance; the row records `judged = n'`
   instead.
4. `stages.py` guard: remove the `protected_kept > kept_protected` check
   (no overrun to police); assert instead that no protected post was hidden.
5. Update the `apply_heat` docstring and the D6 note in the
   recomposition plan (one line pointing here).

**Tests.** In the `feedchef contract` / refresh suites:
- 40 posts, 10 protected at score 0, 30 new at score 10 000, Hot →
  `floor(0.75 × 30) = 22` hidden, the 8 strongest new posts kept, all 10
  protected kept. (Fails today: 30 hidden.)
- 0 protected → identical output to today (non-refresh path unchanged).
- All protected → nothing hidden, no contract error.
- A tampered row claiming the old count is flagged `heat_count`.

**Risk.** Audit records written before the change carry
`protected_kept`; the replay/tamper checks in `feedchef_audit.py
self-test` must accept both shapes (read old rows by the old rule, keyed
on a record version) or the self-test fails on stored history.

### 2.2 C — Fire on a 40-post page

**Where.** `src/feedchef/heat.py:24` `MIN_LEFT`;
`src/feedchefrefreshsource.py:60` `COOK_COUNT`;
`src/feedchef/templates.py:229` (Viral).

**Cause.** `floor(0.9 × 40) = 36` leaves 4 < `MIN_LEFT = 5`, so every
page of n ≤ 40 steps down to Hot (`used(90, 41) = 90`, `used(90, 40) = 75`).

**Decision.** Set `MIN_LEFT = 4`. Fire then leaves 4 of 40, which is what
"Fire" means; a page of 39 or fewer still steps down and says so. The
alternative (cook 50 per page, or cut over the whole window pool) costs
network or a pipeline change for one step; not worth it now.

**Changes.** `MIN_LEFT = 4`; the module docstring; the manual's Heat
table (both languages) if it names five; any test pinning `MIN_LEFT`.

**Tests.** `used(90, 40) == 90`, `left_after(90, 40) == 4`;
`used(90, 39) == 75`; an outcome check that `heat-90` ≠ `heat-75` on the
12-world corpus. After 2.1 lands, also: a recomposition with 5 new posts
under Fire steps down (n' small), with the toast.

### 2.3 E — the finished window restarts

**Where.** `src/feedchefsource.py:457` `_maybe_start_window`, `:583`
`_on_window_done`; caller `src/feedchefrefreshsource.py:668`;
stop reasons in `src/feedchef/window.py:164,180`.

**Cause.** The guard checks "running", "engine has a window" and the 5 s
burst guard, but not "already reached the cutoff". After
`stopped_reason == 'hit_cutoff'` the cursor sits past the cutoff and each
refresh > 5 s later fetches 40 more posts older than the window.

**Decision.** A window is *complete* when it stopped on `hit_cutoff` or
`empty_page` for the current recipe and cook session. Complete windows
never restart; a window that was cancelled, failed, or never started still
gets its backfill (the case the comment protects).

**Changes.**
1. `_on_window_done`: set `self._window_complete = facts.stopped_reason in
   ('hit_cutoff', 'empty_page') and not cancelled`.
2. `_maybe_start_window`: return early when `_window_complete`.
3. Reset `_window_complete` wherever a new cook session starts (recipe
   change, `_keep_audit` with a new `cook_id` on a non-OLDER mode) and
   when the recipe's `time_window_hours` changes.
4. Rewrite the docstring line "or one whose fetch already ended" to
   "one whose fetch was cut short".

**Tests.** In the refresh/source suite with a faked transport:
- window runs to `hit_cutoff`; refresh at +10 s → `start_window` not
  called, cursor unchanged. (Fails today.)
- window cancelled mid-way; refresh at +10 s → restarts.
- recipe edited (new session) after completion → starts again.

**Real run.** 8 h window recipe, five refreshes a minute apart; the log
shows one window fetch, not six.

## 3. WP3: optimizer stopgap (A1–A4)

Small PR, branch `fix/feedchef-experiment-stopgap`. Estimate 2–4 h.
Lands before WP4 so the feature stops making claims it cannot back.

**Decided 2026-12-09: option 1.** The experiment feature stays off
until WP4 (5b) lands; the nDCG design is rejected (§5.2). Options were:
1. **Stop proposing experiments** (`feedchefexperiment` never offers a
   new one; running ones end as `aborted` with a toast). Existing
   history is kept. Cheapest and honest.
2. Keep proposing but relabel: "Try this change for a few refreshes"
   without the engagement promise, and never auto-revert.
3. Leave as is until WP4.

**Changes for option 1.** A gate in the proposal path
(`src/feedchef/optimizer.py` propose / `src/feedchefexperiment.py`
offer), behind a module constant so WP4 flips it back; adjust the
`feedchef optimizer` tests that expect proposals; manual note in both
languages.

## 4. WP2: modifier math and reporting (D, S1–S4)

One PR, branch `fix/feedchef-modifier-math`, after WP1 merges (S1 and S4
move the same outcome numbers). Estimate 2.5–4 days.

### 4.1 D — Minimum Buzz slider

**Where.** `src/feedchef/kitchen.py:~175` `local_tag_heat` noise filter;
`:~205` `trending_factor`; `src/feedchefmodifiers.py:383–401` slider.

**Cause.** The fixed noise filter (≥ 2 real authors, or 1 with heat ≥
1.5) already admits only tags with heat > 1.0, above the slider's whole
0.10–1.00 range, for tags under 12 h old. A server-trending tag is boosted
only after passing that filter. Trending is multiplicative, so a post
with no engagement gets nothing.

**Decision.**
1. Re-range the slider so it actually discriminates: map `10..100` to
   heat `1.0..5.0` (a tag two fresh authors make ≈ 2; a busy one ≥ 4).
   **Never rewrite the stored value** (corrected after the #194 review):
   `recipe_to_dict` must emit an unchanged recipe byte for byte, or
   `recipe_hash` and `optimizer.identity` change on upgrade, which aborts
   running experiments as "edited" and stops kept ones from being
   undone. Keep `growth_threshold` as written and convert only where it is
   read (`buzz_threshold`, used by `kitchen.trending_factor` and the
   builder): a value ≤ 1.0 reads as `v × 4 + 1`. Widen the schema range
   to 0–5 in `recipeschema.py:96` so new values validate.
2. A tag in `server.trending_hashtags` passes the noise filter with one
   real author.
3. A post that carries a hot tag gets its **base** score lifted to at
   least 1.0 before any multiplier runs, outside the per-modifier loop
   (corrected after the #194 review: lifting at the trending modifier's
   place in the list undoes a freshness fade listed before it, which
   brings back the order dependence S1 removes). Then multipliers apply
   as usual, so a fresh post on a hot tag can rise and an old one still
   fades. Same for `sentiment_boost`? No — leave it; the
   report only shows it is inert at zero, which is defensible for tone.
4. Fix the UI comment "30 ≈ one recent distinct author".

**Tests.** Two-author tag heat ≈ 1.99: passes at slider 20, fails at 40;
lone author on a server-trending tag passes; a zero-engagement post on a
hot tag scores > 0; a stored `growth_threshold = 0.3` reads as 2.2 while
`recipe_to_dict` and `recipe_hash` of that recipe are unchanged; the
same score for `[freshness, trending]` and `[trending, freshness]` on an
old post with a hot tag.

### 4.2 S1 — Connections order

**Where.** `src/feedchef/kitchen.py:578–608` `_score_posts`;
`src/feedchefmodifiers.py:265`.

**Decision.** Additive bonuses are applied after every multiplier,
whatever their position. Order then never matters, which is what a reader
expects from a list with no reorder control.

**Changes.** In `_score_posts`, run the multiplicative steps, then add
the additive ones. Update the comment ("The recipe's order is kept") and
the builder subtitle ("Added to the score at this modifier's place in the
recipe" → "Added after the other modifiers"), plus `po/`.

**Tests.** `conn→fade` and `fade→conn` give the same score (50 for an
expired followed post at base 0). Outcome numbers for recipes with both
modifiers move; record them.

**Superseded by revision 14** (PR #199). The bonus no longer sits after
the multipliers: the stored points become extra reactions (25 points =
1) inside the engagement log, `ln(1 + base + bonus) + 0.5`, so it fades
with the post like the rest of its engagement. Order still never matters.

### 4.3 S2 — tone and spoiler

**Where.** `src/feedchef/contract.py:204–211` `_positive`;
`src/feedchef/auditreport.py:35,174–178`; `src/feedchef/langguess.py:78`.

**Changes.**
1. Move `NEUTRAL_BAND = 0.05` to `sentiment.py`; `_positive` keeps posts
   with `score > -NEUTRAL_BAND` (neutral is not negative);
   `auditreport` imports the constant.
2. `visible_text` prepends `spoiler_text` (cleaned) to the content, as
   `sentiment.score_status` does.

**Tests.** Score −0.04: kept by Only Positive, reads Neutral; −0.06:
removed, reads Negative. A post whose spoiler is Portuguese and body is a
link guesses `pt`.

**Audit mirror** (added after the #194 review). The language gate now
reads content plus spoiler, but `auditbuild` records `text_len` from the
content only, so `bench/feedchefaudit/evaluate.py`'s check for posts
without a whole sidecar text reports a false violation. Record the length
of the text the gate reads (`len(langguess.visible_text(status))`) in the
facts, or treat that case as unverifiable; add a self-test case with a
short body and a long content warning.

### 4.4 S3 — Low band and health alert

**Where.** `src/feedchef/quality.py:201–211` `distribution`;
`src/feedchef/health.py:29` `ALERT_BELOW`, `MOSTLY_LOW_PCT`.

**Decision.**
1. Bands relative to the page's 90th percentile, not its maximum (one
   viral post no longer flattens the rest). When the 90th percentile is
   0 but the maximum is above 0 (fewer than ~10% of posts engaged), fall
   back to the maximum, so an engaged post is never banded Low.
2. Recalibrate `ALERT_BELOW`, **inside the reachable range** (corrected
   after the #194 review; the earlier "e.g. 0.45" was wrong). A kitchen
   page that shows posts scores at least 0.5: validity is 1 by
   construction and relevance counts it again (`quality.state_of`). So
   any line ≤ 0.5 can never fire for a cook that shows posts. Put it
   between 0.5 and the un-heated field mean (0.518), e.g. 0.51, and
   document that derivation next to the constant; or rescale the score
   so its floor is 0 and then calibrate. Revisit after WP4.

**Tests.** 39 × 50 + one 250 → not mostly Low, no `mostly_low` alert;
one engaged post among 19 at zero → that post is not Low; a genuinely
dead feed (all zeros) still alerts `zero_scores`; a 0.518 feed does not
alert; ten cooks at 0.505 do alert `low_score`.

### 4.5 S4 — linear fade zero cutoff

**Where.** `src/feedchef/kitchen.py:~100–113`; `_fallback_needed`
(`:548`); `src/feedchef/contract.py:379,399` (the fade promise);
`src/feedchef/quality.py:155` (the report's mirror).

**Decision.** Always floor the freshness factor at `FRESHNESS_FLOOR`
(0.2), not only when the page-wide fallback trips. Old engaged posts then
rank below fresh ones with equal engagement but above fresh posts with
none. This removes `_fallback_needed`'s page-wide branch (simpler), and
the `fresh_fallback` contract rule collapses to "factor ≥ floor".

**Tests.** Age > decay, engagement 30 → score 6 (not 0); outcome
`freshness-6h` top-10 engagement sits between chronological (16.49) and
engagement (35.19). Contract and audit mirror agree (`quality._scored`
uses the same floor).

**Old records** (added after the #194 review). Bump `ENGINE_REV` to 12.
`quality._assess_stages` applies the always-on floor only to records of
revision ≥ 12; older ones keep the old rule (floor when trending is on
or the record's `fresh_fallback` is set), or their quality is inflated
over what the kitchen showed. `history.analyze` reads `fresh_fallback`
on old records and per-post `fresh_floor` on new ones, and
`src/test-feedchef-quality-ui.py` is rewritten to build its fixture
with `fresh_floor` flags and to wait (`pump_until`) before its negative
check.

**Superseded by revision 14** (PR #199). The linear fade and its 0.2
floor are gone for new cooks: freshness is the hyperbolic
`(1 + age/τ)^-1.5`, with `τ` set so a post keeps half its weight at half
the fade-out, and no floor. Revisions 12 and 13 still read with the
linear fade raised to 0.2 in the quality report and the contract, and
older records keep the conditional floor described here.

## 5. WP4: optimizer redesign (A1–A4)

Revised 2026-12-09 after the final review of the whole math work. The
first design (public-engagement nDCG, option 5a) was built on
`feat/feedchef-optimizer-v2` (`36c03d7`) and is **rejected**; see 5.2.
Branch kept for its verdict and sampling code; the measure is replaced.
Estimate 3–5 d from that branch.

### 5.1 What is wrong

- **A1** Each arm is scored with its own fade (`quality._assess_stages`
  takes `fresh_mods(snapshot)` of the arm's recipe), so a longer fade
  wins on identical posts.
- **A2** `recipe_score` averages a set; ordering changes are invisible.
- **A3** `REWARD_AT = 0.75` needs mean quality ≈ 50; field feeds score
  ≈ 0.52, so both arms get 0 wins and every experiment reverts. The
  win/loss is absolute, not a comparison.
- **A4** Arms run on refreshes whose visible set is protected, so both
  arms mostly score the same posts.

### 5.2 Rejected: public-engagement nDCG (5a)

The first design scored each arm by the nDCG of its shown posts' raw
public engagement. The final review showed the measure cannot work:

1. **The yardstick is what some arms optimise.** nDCG against raw
   engagement rewards whichever arm sorts closer to pure engagement. A
   longer or removed fade, a trending boost, a connection bonus: each
   proposal's direction decides its verdict before any cook runs ("fade
   6 h → 12 h" is always kept, "fresher" always reverted). A1 was moved,
   not fixed. No tuning of k, margin or sample size changes this.
2. **It ignores which posts were shown.** The ideal ordering was built
   from the same top-k the arm showed, so an arm that buries the page's
   best post at rank 15 under ten weak, well-ordered posts scores 1.0.
3. **Boosts read as new.** The reward matched entries by content id;
   `recomposition.protected_ids` holds wrapper ids, so protected boosts
   counted as new posts and both arms again scored the same screen (A4).
4. **Failed cooks spent trials.** Removing the `score is None` guard
   made failed, cancelled and empty cooks count as skips, so a few
   failures pushed an experiment to inconclusive.

(3) and (4) are bugs; (1) and (2) are the measure. Any measure computed
from the posts' own public counts has the same flaw as (1), because the
kitchen's modifiers are functions of those counts.

### 5.3 Design (5b): the reader's own actions

1. **Measure.** `optimizer.reader_rate`: the reader's favourites,
   bookmarks, boosts and replies on posts an arm showed, per post shown,
   within a fixed window after the cook (proposal: until the next
   refresh, capped at 30 min). This is the one signal no modifier
   optimises, and it is what the UI promises ("keep it only if the
   posts it shows get more engagement", the experiment page's own
   promise).
2. **Attribution.** Each shown post carries the arm's variant tag (the
   record already has it). A reader action on a post is credited to the
   arm of the cook that showed it first; a post both arms showed is
   credited to neither (it cannot discriminate).
3. **Only new posts.** Population = shown posts whose **wrapper id** is
   not in `recomposition.protected_ids` (the same id `apply_heat` and
   `refresh.py` use). Tested with boosts.
4. **Verdict.** Relative and paired, as decided (§8 of the note): keep B
   when its rate beats A's by a margin **and** it wins a majority of
   paired cooks; ties revert. Margin and minimum samples are set from
   the reader's own base rate, since a reader who favourites once a day
   gives few samples: proposal MIN_ARM 4 cooks with ≥ 1 action across
   both arms, trial budget 20, inconclusive → revert.
5. **No sample vs. nothing to score.** `score_of` returns a distinct
   "no sample" (too few new posts, no reader action window yet) that
   counts against the budget, and None (failed, cancelled, empty, not
   this cook) that does not.
6. **Privacy.** Reader actions stay in the local audit store, like the
   rest of the log; nothing leaves the device. The Kitchen Report shows
   the per-arm rates.
7. **Plumbing.** Status actions (`favourite`, `bookmark`, `reblog`,
   reply sent) already pass through the status action path; add a
   Feed Chef listener that records `(status id, action, time)` for the
   active Feed Chef place only. No new network calls.

### 5.4 Changes

`src/feedchef/optimizer.py` (`reader_rate` wired, `score_of` sample
kinds, population by wrapper id, verdict), the status action path (a
listener, owned by Feed Chef glue, not `statusrow`), `src/feedchefexperiment.py`
(copy, the WP3 gate flipped back), manual both languages, `po/`.
Merge the latest `fix/feedchef-modifier-math` first: the branch predates
`2dbe9da`/`dad487c` and would otherwise bring back the old hot-tag lift
and the duplicated `_floored`.

### 5.5 Tests

- An arm whose fade is longer, with identical reader actions, does not
  win (A1 regression: the measure does not read the recipe).
- A refresh whose new posts are all boosts of protected ones gives no
  sample (A4, wrapper ids).
- A failed or empty cook does not spend a trial; a cook with too few new
  posts does.
- A post shown by both arms credits neither.
- Arms with no reader actions after the budget end inconclusive and
  revert.
- Real run: a few refreshes with an experiment on the dev build,
  favourite two posts, read the log for the attribution.

## 6. Out of scope

- **S5** clustering cap (`cluster.group_count`, max 5): disclosed in the
  builder; revisit only if readers ask for longer clustered pages.
- Changing `COOK_COUNT`.

## 7. Tracking

| WP | PR | Status |
|---|---|---|
| WP1 B/C/E | #193 | Merged |
| WP3 stopgap | — | Option 1 decided; experiments stay off until WP4 |
| WP2 D/S1–S4 | #194 | Review fixes in (`dad487c`); before merge: CI re-run (`media inline`), PR description, one untranslated string |
| WP2 follow-ups | — | Not started: refresh step-down toast (MIN_LEFT over protected + kept, `kitchen.py:695`); server-trending tags still need one real author; units marker for `growth_threshold` in (0, 1.0]; delete `carries_hot_tag` and the unused `new_ids` branch |
| WP4 nDCG (5a) | `feat/feedchef-optimizer-v2` `36c03d7` | Rejected (§5.2); do not land |
| WP4 reader signal (5b) | — | Not started; after #194 merges |
