# Feed Chef refresh — UX checklist for WP4

| | |
|---|---|
| **Status** | Working note (not a formal item; no identification block, English only, per [documentation policy](documentation-policy.md) §3.4–3.5) |
| **Date** | 2026-11-29 |
| **Owner** | UX contributor for the refresh recomposition |
| **Applies to** | WP4 (source and page integration) of [the implementation plan](feed-chef-refresh-recomposition-plan.md) |
| **Approved UX semantics** | Manual refresh and stale-cache reopen recompose; the five-minute Smart New Posts timer stays a peek; the committed candidate cap stays 1,000 and only visible rows alone may overflow in memory rather than be evicted; posts visible when refresh starts cannot be removed by heat, grouping or diversity, though hard diet/reach/viewer filters still apply; an empty delta still recomposes; a failed refresh keeps the current list; grouping is capped at 500 posts; stale-cache recomposition is quiet |
| **Companion documents** | [Feed Chef ADR](feed-chef-adr.md), [manual chapter 13](manual/13-feed-chef.md) and its [pt-BR edition](pt_BR/manual/13-feed-chef.md), [help reading page](../data/help/C/io.github.mauriciobc.Babble/reading.page) and its [pt-BR edition](../data/help/pt_BR/io.github.mauriciobc.Babble/reading.page) |
| **Scope** | The refresh surface of `FeedChefTimelinePage` as the reader meets it: what stays on screen, what the page says, where focus and scroll go, and what assistive technology hears. It does not review the ranking pipeline, the cache format, the audit record, or the recipe builder. |

Two kinds of item appear below:

- **Required** — WP4 is not done until it holds, and the acceptance check in the
  row is written into a test.
- **Nice to have** — improves the result, blocks nothing, and may ship later
  without breaking a documented promise.

A row marked *evidence to attach* asks the implementer for something the reviewer
cannot see in a diff (a screenshot, an Orca transcript, a measured duration).

## 1. What the page does today

Read from the tree on 2026-11-29, before WP4. This is the baseline the findings
in section 2 are made against.

| Behaviour | Where | What it does |
|---|---|---|
| Pull at the top | `src/timelinepage.py:641-658` (`_on_overshoot`, `pull_refresh`) | Starts the overlay spinner, then calls `refresh()`. |
| Mouse wheel up at the top | `src/timelinepage.py:723-745` (`_RefreshGesture`) | Calls `pull_refresh()` on every scroll event while at the top. |
| **Ctrl+R**, **F5** | `src/main.py:205`, `src/windowplaces.py:385-398` | `win.reload` calls `refresh()` on the visible page. No spinner, because the spinner lives in `pull_refresh` only. |
| Main menu | `src/window.ui:588-591` | `Reload` is deliberately absent: the header-bar buttons and accelerators are the only front doors. |
| A refresh | `src/feedchefpages.py:432-450` | Fades the focus, saves the recipe, calls `cook()`. |
| A cook | `src/feedchefpages.py:460-472` | `model.clear()`, resets paging flags, `load()` — the list is emptied and rebuilt. |
| The spinner | `src/timelinepage.py:213-229` | `Gtk.Spinner`, 24×24, class `card`, in a revealer at the top centre of the overlay; `can_target=False`, so it does not swallow clicks. |
| The pill | `src/timelinepage.py:201-211`, `src/feedchefpeek.py:373-383` | Revealer at the top centre, 6 px from the top; label `%d New Post Worth Seeing`. |
| Every five minutes | `src/feedchefpeek.py:292-305` | The page's poll timer becomes a peek: newer posts are offered behind the pill; the page is not recomposed. |
| Reopening from cache | `src/feedchefcache.py:145-153` | Restores the saved list; when it is older than 300 s, calls `peek.on_auto_refresh()` — a peek, not a recomposition. |
| A failed cook | `src/feedchefpages.py:189-206`, `src/timelinepage.py:391-427` | Switches the stack to the full error page (`Could Not Load This Recipe`). |
| Loading page | `src/feedchefpages.py:159-164`, `:474-481` | `Cooking Your Timeline`, with stage hints (`Gathering posts…`, `Applying your diet…`, `Seasoning…`). |
| New-posts announcement | `src/timelinepage.py:334-362` | `%d new post` / `%d new posts`, spoken, throttled to one per interval. |

## 2. HIG review of the current refresh UI

Severity: **Blocker** (breaks an approved behaviour or the documented promise),
**Should fix** (visible defect or accessibility gap), **Nice** (polish).

| # | Severity | Finding | Evidence | Rule | Fix |
|---|---|---|---|---|---|
| F1 | Blocker | A refresh destroys the list: rows are removed and rebuilt, so scroll position, screen-reader focus and every expanded/content-warning state in view are lost, and the reader sees the loading page for a moment. | `src/feedchefpages.py:460-472` (`model.clear()`), `:432-450` | Approved UX-R01/UX-R06; HIG feedback: preserve context, show progress near the content | R1, R4, R7, R8 |
| F2 | Blocker | A failed refresh replaces the whole timeline with the error page. The reader loses the posts they were reading because the network failed, and the error page's only action is `Try Again`, which restarts everything. | `src/feedchefpages.py:189-206`; `src/timelinepage.py:391-427` (`set_visible_child_name('error')`) | HIG feedback: a toast for a recoverable error; UX-R07 | R14, R15 |
| F3 | Should fix | Only the pull shows progress. **Ctrl+R** and **F5** start a full cook with no visible or spoken feedback until the list is replaced. | `src/timelinepage.py:646-658` vs `src/windowplaces.py:385-398` | HIG spinners: place the indicator near the related element and show it for the operation | R2, R3 |
| F4 | Should fix | A refresh says nothing to assistive technology: no announcement when it starts, none when it finishes, and `Gtk.Spinner` carries no label. | `src/timelinepage.py:213-229`, `:646-658` | HIG accessibility: each element announced, names accurate; announcements for news with no focus change (the app already has `feedback.announce`) | R3, R11, R22 |
| F5 | Should fix | The spinner and the new-posts pill are both centred at the top of the overlay (6 px and 12 px), so a visible pill is covered by the spinner when a refresh starts. | `src/timelinepage.py:201-229` | HIG layout: one message at a time in the same region | R2, R5 |
| F6 | Should fix | A wheel-up at the top starts a refresh on every scroll event; the only guard is a load already in flight (`model.loading`). With recomposition each pull costs a full cook and supersedes the previous one. | `src/timelinepage.py:646-652`, `:737-745` | HIG pointer/touch: no action storms; UX-R12 | R4 |
| F7 | Should fix | No feedback when a refresh brings nothing new: the spinner disappears and the page looks unchanged. | `src/timelinepage.py:646-658` | HIG feedback: acknowledge what happened | R10, R11 |
| F8 | Should fix | Opening a list older than five minutes checks only for newer posts (a peek), so posts an earlier heat cut or grouping hid never come back and the "old cached + new" promise is not kept on open. | `src/feedchefcache.py:145-153` | Approved D2 | R18, R19 |
| F9 | Should fix | The focus fades and is saved *before* the cook runs, so a refresh that fails leaves the recipe with a fainter focus while the list is unchanged. | `src/feedchefpages.py:432-450` (`decay_focus`, `storage.save_recipe`) | UX-R07 (a failed refresh changes nothing); ADR deviation 23 | R6, R15 |
| F10 | Should fix | A held peek and a pending time-window emission are not cleared when a refresh starts, so a stale result can overwrite the recomposed list or relabel the pill. | `src/feedchefpages.py:460-472` (clears the window only), `src/feedchefpeek.py:346-360` | UX-R12, plan T4.6 | R5 |
| F11 | Nice | The spinner is a `Gtk.Spinner`; the HIG lists `AdwSpinner` (libadwaita ≥ 1.6; this tree ships 1.10). | `src/timelinepage.py:215` | HIG spinners | N2 |
| F12 | Nice | There is no visible refresh control: a pointer-only reader has the pull gesture and nothing else, and the main menu intentionally has no `Reload`. | `src/window.ui:588-591` | HIG: every action has a visible front door where it is a primary action | N1 |
| F13 | Nice | The spinner appears instantly and may flash for a fast recomposition. | `src/timelinepage.py:650-651` | HIG spinners: "show after a delay if duration varies" | N3 |

The current UI is sound where it already does the right thing, and WP4 must not
regress it: the spinner does not block input (`can_target=False`), the pill is a
real button with a label, the error page has `Try Again`, the empty page offers
`Edit Recipe`, and the stage hints give the loading page something to say.

## 3. Required behaviour for WP4

Every item names its acceptance check. "State" below means: visible order and
membership, older cursor and `has_more`, person/server counts, scores, audits,
the cached snapshot and the recipe's focus.

### A. While the refresh runs

**R1 — The list stays.**
A refresh must not call `model.clear()`, must not `stack.set_visible_child_name('loading')` on a non-empty list, and must not rebuild rows. The page stays on `list` (or on `empty`, when the reader started from an empty page).

*Acceptance:* with 3 posts loaded and a delayed answer, the 3 rows are still
mapped and the visible stack page is `list` for the whole refresh; the model's
item count never drops to 0. *Evidence:* test + a screenshot mid-refresh.

**R2 — One visible progress indicator, for every trigger.**
The overlay spinner is shown for a pull, for **Ctrl+R**, for **F5**, and for the
automatic recomposition of a stale cached list (R18). It is the only indicator:
one spinner, one revealer, no second one in the header. It is above the list,
does not block pointer input, and is placed so it cannot sit on top of the pill
(hide the pill for the duration, R5). It is hidden and stopped when the refresh
ends — success, failure, cancellation, supersede, and page disposal all end it.

*Acceptance:* a table-driven test triggers each path and asserts
`refresh_revealer.get_reveal_child() and refresh_spinner.get_spinning()` while
the answer is held, and neither afterwards. A test holds an answer, closes the
page, and asserts the spinner is stopped.

**R3 — A reader-requested refresh is announced when it starts.**
`feedback.announce(page, _('Refreshing posts'))` at the moment a manual request
starts, at `MEDIUM` priority, once per refresh (not once per source fetch). Do
not route this through the new-posts throttle: it answers a direct action. The
automatic stale-cache recomposition (R18) is quiet and makes no start
announcement.

*Acceptance:* a recorder collecting `announce()` receives exactly one
`Refreshing posts` per manual refresh, none for the automatic stale-cache
recomposition, and none when the page is not mapped.

**R4 — Repeated triggers coalesce.**
While a recomposition is in flight, the pull gesture and the wheel-at-top
controller do not start another one. An explicit **Ctrl+R**/**F5** may supersede
(R17), but the pull must not: a wheel spin at the top is one click of intent, not
a queue of cooks.

*Acceptance:* three `pull_refresh()` calls in a row with the answer held produce
one recomposition request; three `refresh()` calls produce at most the
supersede behaviour of R17. A refresh started while the first cook is still out
supersedes it (R17) and never leaves two spinners.

**R5 — Held results and the pill are cleared when the refresh starts.**
Invalidate the held peek and any pending window emission (plan T4.6), hide the
new-posts revealer and reset the pill count, so no stale result can apply over
the recomposed list and the spinner has the top of the list to itself.

*Acceptance:* with a held peek pill visible, a refresh starts and the pill is
hidden; a window emission that arrives afterwards is dropped, and the list is the
recomposition's.

**R6 — The focus fades as part of the transaction.**
The faded focus is what the worker ranks with, and the banner shows the faded
state only when the result lands. A failed or cancelled refresh leaves the focus,
its saved recipe and the banner exactly as they were (F9).

*Acceptance:* a recipe with `focus_decay < 1` and a failing refresh keeps its
weights and its banner text; the same recipe with a successful refresh has the
decayed weights, the saved recipe and the banner in step.

### B. When the refresh succeeds

**R7 — One update, no blink.**
Apply the result with `model.replace_ordered()` in a single model change: matching
`StatusItem` objects are reused, changed payloads are updated in place, and no
row is destroyed and rebuilt for a post that stayed. In particular the list must
not visibly empty and refill.

*Acceptance:* a probe records the `StatusItem` objects before and after; every
surviving post keeps its object, the model emits one splice (or a bounded number
of splices) for a pure reorder, and `get_n_items()` never passes through 0.
*Evidence:* the object-identity test and a screen recording of one refresh.

**R8 — The reader keeps their place.**
Refresh must not call `scroll_to_top()`, must not `grab_focus()` on the list or
the page, and must not close the row's expanded state. The scroll adjustment
keeps its value; a focused row that survives keeps focus.

*Acceptance:* scrolled to 200 px with focus on a surviving row, a refresh ends
and the adjustment is still 200 px with focus on the same row. When the focused
post is removed by a hard filter, focus moves to a valid widget, never to
nothing.

**R9 — Posts that were on screen are not lost.**
A post visible at refresh start survives heat, similarity grouping and the
person/server caps. The diet, `Only People I Follow` and the viewer's own filters
still remove a post when they reject it, and the list may therefore shrink, but
only for those reasons.

*Acceptance:* refresh with new posts that would push old ones out at `Fire` heat
with grouping and a per-person cap of 1: every old visible id remains. Change the
recipe's blocklist so it rejects one of them, refresh, and only that one goes.

Deliberate consequence, not a bug: a refresh may bring back a post that an
earlier heat cut, grouping or person cap had hidden, because the funnel now runs
over all retained candidates. Nothing in the page may assume the list only grows.

**R10 — An empty delta still recomposes.**
No newer posts is not a no-op: the retained candidates are ranked again (a faded
focus, a changed recipe or an experiment arm can reorder them) and the list is
applied. A manual refresh tells the reader nothing newer arrived (`No new
posts`, R11); the automatic stale-cache recomposition stays quiet. The
newer-than mark does not move.

*Acceptance:* a fake engine returning an empty delta with retained posts whose
order changes by the recipe produces the new order, with no new request carrying
`min_id` afterwards.

**R11 — Exactly one completion message.**
One message per refresh, chosen so that a screen reader hears it once:

| Outcome | Reader at the top (≤ 24 px) | Reader scrolled down |
|---|---|---|
| Genuinely new posts actually shown (`delta.new_shown > 0`) | announcement: `%d new post` / `%d new posts` (reused string) | toast: `%d new posts` (the toast announces itself) |
| No genuinely new candidates (empty delta, all new posts filtered, or only retained hidden posts resurfaced) | toast: `No new posts` | toast: `No new posts` |
| Failure | toast: `Could not refresh this recipe`, button `_Try Again` | same |
| Automatic stale-cache recomposition | no message | no message |

A toast is used where a visible acknowledgement matters (nothing changed, or the
change is off screen); the announcement is used where the change is already in
view. Never both for one refresh. `delta.new` remains the fetched-candidate audit
count; `delta.new_shown` is the reader-facing intersection with the final shown
rows, so filtered posts and retained hidden posts resurfacing are not announced
as new.

*Acceptance:* a recorder of announcements and a collector of toasts are asserted
per row of the table; the total number of spoken completion messages is 1 for
each manual-refresh row and 0 for the automatic stale-cache row (the test counts
a toast as one).

**R12 — The page state follows the result.**
After a successful apply: `_sync_empty()` runs (a list the hard filters emptied
shows `No Matching Posts`, not an empty list under a stale header), the pill count
is 0 and the revealer hidden, the heat-fallback toast still fires at most once per
cook session, and the cache save is scheduled (debounced as today).

*Acceptance:* a refresh that rejects every post through the blocklist shows the
empty page with `Edit Recipe`; the cache write is requested once after the apply.

**R13 — Paging state is not disturbed.**
The older cursor and `has_more` are the ones the page had; `Load Older Posts`
after a refresh asks with the same `max_id` as before it. Only the newest-scope
mark advances, and only when the scope delta succeeded.

*Acceptance:* an older page, a refresh, then an older page: the second older
request carries the same cursor as the first refresh-time cursor. Plan AC-06.

### C. When it fails, is cancelled, or is superseded

**R14 — Failure never destroys a list.**
On a scope failure (including its deadline) a page that has rows keeps them: the rows and the stack page stay exactly as they were, and the reader sees a toast
`Could not refresh this recipe` with `_Try Again`; the toast's button starts a
new refresh. Do not switch to the error page while there is a list to keep, and
do not show the follow-list error page for a refresh. With no rows on screen (a
recipe whose diet matched nothing), the error page with `Try Again` is the honest
state, since there is nothing to preserve.

*Acceptance:* a failing engine on a page with rows leaves all ids, the cursor, the
counts, the saved snapshot and the focus unchanged,
`stack.get_visible_child_name() == 'list'`, and one toast with a `_Try Again`
action. The same failure on an empty page shows the error page, stops the
spinner, and adds no toast on top of it.

**R15 — State is untouched on every non-success.**
Failure, cancellation and supersede write nothing: candidates, high-water mark,
counts, scores, audits, focus, cache snapshot and the pill. The recipe is not
saved either (R6).

*Acceptance:* snapshot the page and source state before a failing/cancelled
refresh and compare after; every field is equal.

**R16 — Soft failures still land.**
When only an included hashtag or the More Like This search fails, the successful
sources are recomposed, the soft failure reaches the cook's log, and the reader
sees a normal successful refresh — no toast, no announcement naming the hashtag.

*Acceptance:* a hashtag fetch raising still applies the scope delta; the log holds
one `refresh:hashtag:` entry; the toast count is 0 for that refresh.

**R17 — Supersede is silent for the loser.**
A second explicit refresh cancels the first; only the newest result applies, no
toast or announcement is produced for the cancelled one, the spinner stays up
across the hand-over, and no half-applied model change is visible.

*Acceptance:* a slow answer superseded by a fast one: the fast order is the final
list, the spinner was continuously visible, and exactly one completion message
was spoken for the pair. Plan AC-11.

### D. Opening a recipe again

**R18 — A stale cached list recomposes on open.**
When the saved list is more than five minutes old, opening the recipe starts a
quiet recomposition (not a peek) as soon as the snapshot is on screen. The
spinner may show (R2), but no start announcement, completion announcement or
toast is made for an action the reader did not request. A list five minutes old
or newer opens as it is, and the five-minute timer takes over.

*Acceptance:* a snapshot written six minutes ago opens, shows the cached rows,
and issues a recomposition whose request carries `min_id`; a snapshot written one
minute ago opens with no request.

**R19 — The open has two honest states, not three.**
The page shows its loading page while the file is read (as today). On a hit it
shows the cached rows, then the refresh spinner over them (R2). It must not fall
back to `Cooking Your Timeline` after the rows are visible.

*Acceptance:* a hit test asserts the sequence `loading` → `list` (rows present) →
spinner → `list` (recomposed), with the full-screen loading page never shown after
the rows appear.

### E. Bounds the reader may meet

**R20 — The bounds are silent.**
A refresh considers at most 1,000 retained candidates (posts not on screen are
evicted first, the oldest first) and groups at most 500 posts. Neither bound may
produce a toast, an error page or a visibly truncated list; the only visible
effect is that a very large recipe keeps its newest 1,000 candidates.

*Acceptance:* a 1,200-candidate refresh applies and shows the recipe's normal
result; the audit record names the cap and the grouping limit; no reader-facing
message is produced. *Evidence:* one screenshot of a large-recipe refresh.

### F. Keyboard and assistive technology

**R21 — Every refresh trigger has a keyboard path.**
**Ctrl+R** and **F5** work with focus in the list, in the header buttons, on the
empty page and on the error page. The pull gesture is an extra, never the only
way. The toast's `_Try Again` is reachable with **Tab**/**Shift+Tab** and
**Alt+T** (access key), and **Escape** dismisses the toast without changing the
list.

*Acceptance:* a keyboard-only pass over the four focus starting points; the toast
button's access key is read back from its label.

**R22 — Screen-reader announcements are exact.**
For a manual refresh: start `Refreshing posts` (R3), completion one message
(R11). For the automatic stale-cache recomposition: no spoken outcome. The
spinner is decorative and must not be exposed as a named control that competes
with an announcement; the pill keeps its name (`%d New Post Worth Seeing`); the
toast announces itself and must not be announced a second time by the page.

*Acceptance:* an Orca transcript for one pull and one **Ctrl+R**, one failure, one
empty delta, and one scrolled success. *Evidence:* the transcript attached to the
PR.

### G. Visual environment

**R23 — The refresh holds in every supported rendering.**

| Check | What must hold |
|---|---|
| Narrow window (360×294, and the window at its narrowest with the sidebar expanded) | The spinner stays centred over the list, the pill does not collide with it, the toast wraps to two lines without clipping, `_Try Again` remains reachable |
| Large text (1.5× and 2×) | The toast grows and wraps, the spinner keeps its size, no label is cut |
| Dark style | The spinner is visible against the list background (it carries `.card` today — verify contrast, do not rely on the class) |
| High contrast | The spinner is visible and the toast keeps its border; check with `prefers-contrast: more` |
| Reduced motion | A rotating spinner is acceptable as functional progress; if the style disables animation, a static `Refreshing…` label replaces it (N4) |

*Acceptance:* screenshots for the narrow, large-text, dark and high-contrast
cases, each mid-refresh and after a failure toast. *Evidence:* attached to the PR.

## 4. Nice to have

| # | Item | Why it is worth doing | Why it can wait |
|---|---|---|---|
| N1 | A refresh button in the recipe header (`view-refresh-symbolic`, tooltip and accessible label `Refresh`), which becomes the spinner while a refresh runs | Gives pointer-only readers a visible front door and puts the indicator where the action is (HIG header-bar pattern) | The gesture and the accelerators exist; the header already carries two icon buttons, and a third is a design decision |
| N2 | `Adw.Spinner` instead of `Gtk.Spinner` | Matches the HIG's listed widget and libadwaita's theming, including high contrast | The current spinner is legible and non-blocking |
| N3 | Reveal the spinner after about 400 ms and keep it for at least 300 ms | Avoids a flash on fast recompositions (HIG: show after a delay when the duration varies) | Timing polish; it also changes the timing the existing pull-spinner test asserts |
| N4 | Static `Refreshing…` label under reduced motion | One fewer piece of motion | A spinner is functional progress, not decoration |
| N5 | Keep the same *post* at the top of the viewport rather than the same pixel offset when the order changes | The reader returns to the same content, not to whatever moved under them | Preserving the offset already satisfies "does not jump to the top" |
| N6 | Announce the focus clearing when a refresh drops it (`Your focus has faded`, or the banner's state spoken) | A screen-reader reader otherwise loses the focus without knowing | The banner is visible; the fade is documented in the ADR, not the manual |
| N7 | Say how old the list is (`Updated 5 minutes ago`) when a cached list opens | Makes the "old cached + new" model legible | Out of the refresh surface proper; belongs with the Kitchen Report or the header |
| N8 | Right-to-left pass over the spinner, pill and toast | Nothing in the code assumes LTR, but nothing tests it either | No shipped RTL language today |

## 5. Copy that will need translation

The strings below are the contract between this checklist and the
implementation. If the implementation words them differently, the manual chapter
(which quotes `Could not refresh this recipe`) must change in the same PR.

| Source string | Where | Kind | Plural | New? | Translator comment |
|---|---|---|---|---|---|
| `Refreshing posts` | refresh start announcement | announcement | no | **new** | Spoken by screen readers when a recipe timeline starts recomposing. No ellipsis, no period. |
| `Could not refresh this recipe` | failure toast title | toast title | no | **new** | The heading of a toast; the list is unchanged and the toast carries `Try Again`. |
| `_Try Again` | failure toast button | action label | no | reused (`src/pages.py`) | The underscore is the access key. |
| `No new posts` | completion toast when nothing was added | toast title | no | **new** | Sentence case; says that the refresh found nothing newer. |
| `%d new post` / `%d new posts` | completion announcement at the top | announcement | yes | reused (`src/timelinepage.py`) | Already carries the "spoken by screen readers when posts arrive" comment. |
| `%d new posts` (toast use) | completion toast when scrolled down | toast title | yes | reused, **new context** | Add a translators comment for the toast use if a second catalogue entry is made; prefer reusing the existing entry. |
| `%d New Post Worth Seeing` / `%d New Posts Worth Seeing` | the five-minute peek's pill | button label | yes | reused (`src/feedchefpeek.py`) | Unchanged by WP4; listed because the refresh must not replace this label with the generic `%d New Posts`. |
| `No new posts` (pt-BR suggestion) | — | — | no | suggestion | `Nenhuma publicação nova` — the catalogue, not this note, is authoritative. |
| `Could not refresh this recipe` (pt-BR suggestion) | — | — | no | suggestion | `Não foi possível recarregar esta receita` — matches `Could not save the recipe` → `Não foi possível salvar a receita`. |
| `Refreshing posts` (pt-BR suggestion) | — | — | no | suggestion | `Recarregando publicações`. |

Rules that apply to all of them (`ui strings`): no `...` (use `…` only where
input follows), no British spellings, no generic `OK`/`Yes`/`No`/`Done`, and a
`# Translators:` comment above each one in the source.

## 6. Tests and commands the reviewer should see green

The implementation PR owns the tests; this section is what the checklist asks
for, mapped to the plan. The independent test plan
([feed-chef-refresh-test-plan.md](feed-chef-refresh-test-plan.md), §7.15) allocates
the `FC-UI-*` IDs to these checks: this table states the UX intent, that one the
assertions. Two consequences worth naming: R3 and R11 settle the product decision
`FC-UI-07` was blocked on (manual refresh announces the start, then exactly one
completion message), R18 makes the automatic stale-cache recomposition quiet,
and R14 holds `FC-UI-11`'s empty-page exception.

| Check | Plan reference | Type |
|---|---|---|
| Old rows stay mapped mid-refresh; stack stays `list` | UX-R01 | UI test |
| Spinner for pull, Ctrl+R, F5 and stale reopen; always stops | §11.3 | UI test |
| Manual refresh: one announcement at start and one completion message per outcome; stale reopen: none | UX-R07, §11.3 | UI test with recorders |
| Single-splice apply; `StatusItem` identity preserved; no item count of 0 | UX-R06 | UI test |
| Scroll offset and focus preserved | §11.3 | UI test |
| Old visible posts survive heat/grouping/person caps; hard filters still remove | AC-13, UX-R13 | pipeline + UI test |
| Empty delta recomposes; manual refresh says `No new posts`, stale reopen is quiet | AC-03 | UI test |
| Scope failure leaves list/state and toasts `Try Again` | AC-04, UX-R07 | UI test |
| Hashtag/MLT failure still applies the rest | AC-05 | pipeline test |
| Superseded refresh: newest wins, one message | AC-11 | UI test |
| Older cursor unchanged across a refresh | AC-06 | pipeline + UI test |
| Stale cached list recomposes quietly on open; fresh one does not | AC-07, D2 | UI test |
| 1,000 candidates and 500 grouped posts apply silently | UX-R11, D3, D4 | pipeline test |

Commands (the suite runs under headless mutter; the Feed Chef aggregate run needs
a larger timeout or a split):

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

Existing tests that encode the old behaviour and must be updated in the same
change, not left to fail:

- `src/test-feedchef-ui.py:411-412` — "refresh: the engine is asked again and the
  list is replaced".
- `src/test-feedchef-cache.py:117-119` — `again.refresh()` replaces the restored
  list with the new page.
- `src/test-feedchef-experience.py:421-435` — the pull spinner's start/stop,
  which must become the all-triggers test of R2.
- `src/test-feedchef-peek.py:346-354` — the peek timer, which must not fire
  during a recomposition.

## 7. Documentation this change touches

Written in this change:

- `Docs/manual/13-feed-chef.md` — new section 13.4, the pill bullet, the cached
  list bullet, the summary row, sections renumbered to 13.7.
- `Docs/pt_BR/manual/13-feed-chef.md` — the same sections, in the same order.
- `data/help/C/io.github.mauriciobc.Babble/reading.page` — the Feed Chef refresh
  paragraph and the reload paragraph, which the English page was missing.
- `data/help/pt_BR/io.github.mauriciobc.Babble/reading.page` — the same two
  additions; the page also had a `search` section the English page lacks (a
  pre-existing drift, left alone here).
- `Docs/pt_BR/manual/10-referencia.md` — the generated label table, regenerated
  because chapter 13 now cites `Group Similar Posts`, `Load Older Posts` and
  `Only People I Follow` (`python3 src/test-docs.py --write-table`). The three
  added rows are the whole diff.

Still required, outside this change's ownership:

- `Docs/feed-chef-adr.md` deviation 11 ("A refresh cooks again and replaces the
  list in kitchen order") and deviation 18 must describe recomposition; the ADR
  is the behaviour source of truth and now contradicts the manual.
- `Docs/features.md` and `Docs/pt_BR/features.md`: the Feed Chef list should say
  that a refresh keeps the posts you have. The six-hour paragraph stays true.
- `Docs/manual/10-reference.md`: the Feed Chef messages table should gain
  `Could not refresh this recipe` and `No new posts`; the limits table should
  name the 1,000-post and 500-post bounds of a refresh (chapter 13 states them
  today, which is the wrong chapter for a limit).
- `Docs/manual/02-reading.md:84-91` says reloading has four ways and that they
  "all do the same thing", including `Reload` in the main menu. The menu has no
  `Reload` (`src/window.ui:588-591`), and `Automatic Refresh` does not drive a
  recipe timeline. This is a pre-existing inaccuracy that the refresh text now
  makes more visible.
- `Docs/manual/README.md` and its pt-BR edition: the revision-history entry for
  this change. Chapter 13 keeps its identification version at v1.1 (the
  project's practice is to move chapter versions with the manual at release;
  chapter 2 kept v1.0 through a content change), so the release entry is what
  records it.
- `Docs/README.md`: the index row for this checklist (the plan's row is already
  there).

## 8. Open blockers and decisions

| # | Blocker | Owner |
|---|---|---|
| B1 | R11's exact strings do not exist in the code or the catalogue yet. The manual quotes `Could not refresh this recipe`; if WP4 words it differently, both editions of chapter 13 must be corrected in the same PR. | WP4 implementer |
| B2 | ADR deviation 11 still says a refresh replaces the list, and deviation 18 says a refresh keeps the session. Both need the recomposition wording. | ADR owner |
| B3 | The generated label table in the pt-BR chapter 10 was regenerated here because the doc test demands it; it is a three-row mechanical diff in a document this change does not otherwise own. | Maintainer review |
| B4 | The four tests listed in section 6 assert the old behaviour; they must change with the code, not after it. | WP4 implementer |
| B5 | The `No new posts` toast and the `%d new posts` toast reuse or duplicate the announcement string. Decide whether a second catalogue entry is warranted before adding translator comments in two places. | WP4 implementer + translator |
| B6 | No screenshots, Orca transcript or animation timing could be produced in this pass (no interactive session). R23 and R22 are specified but unverified. | Reviewer before merge |

## 9. HIG references used

- [Spinners](https://developer.gnome.org/hig/patterns/feedback/spinners.html) — `AdwSpinner`, placement near the content, one at a time, delay for variable durations.
- [Progress and feedback](https://developer.gnome.org/hig/patterns/feedback/) — a toast for a recoverable error, a status page for a page that has nothing to show.
- [Writing style](https://developer.gnome.org/hig/guidelines/writing-style.html) — header case for labels, sentence case for explanations, no `OK`/`Done`, ellipsis only before input.
- [Typography](https://developer.gnome.org/hig/guidelines/typography.html) — `…`, curly quotes, no em dashes in UI strings.
- [Keyboard](https://developer.gnome.org/hig/guidelines/keyboard.html) — standard accelerators, access keys, focus order.
- [Accessibility](https://developer.gnome.org/hig/guidelines/accessibility.html) — names and roles, announcements for news without a focus change, high contrast, large text, screen-reader-only operation.
- [Pointer and touch](https://developer.gnome.org/hig/guidelines/pointer-touch.html) — every pointer action has a keyboard path; no hover-only or chording actions.
