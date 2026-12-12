# Product decisions (ADR)

*Accepted 2026-12-08 (plan G). Nothing in the maintenance plan waits
on this page. Supersedes the 2026-10-20 framing in `Docs/ROADMAP.MD`.*

## Context

Babble carries three heavyweight optional surfaces behind settings:
Feed Chef (`feed-chef-enabled`, about 21.6k lines, roughly 13% of the
Python in `src/`), the Catch Up digest (`src/catchup/`, about 7.6k
lines) and the Bluesky bridge (`src/bluesky*.py` / `src/bsky*.py`,
about 1.4k lines). Maintenance effort should follow whether each is
core, opt-in or best-effort.

## Positioning

Babble is *a calm, native GNOME Mastodon client, with optional power
tools for people who feel overwhelmed by their timeline.* The core
stays plain and polished; heavy features are opt-in and easy to find.
The decisions below follow from that sentence; if the positioning
changes, revisit 1 and 2 first.

## Feature tiers

One policy covers decisions 1-3:

| Tier | Meaning | Support promise |
|------|---------|-----------------|
| Core | Part of a plain install | Tested on every change; regressions block release |
| Opt-in | Off until the user turns it on; zero cost when off (no loaded code, background work or network requests) | Tested on every change while it ships |
| Best-effort | Follows a format or service we do not control | Existing behaviour is tested on every change; new upstream changes are handled when time allows, with no promised fix date |

## Decisions

1. **`feed-chef-enabled` defaults to `false`.** *Tier: opt-in.*
   The Mastodon audience distrusts algorithms; a fresh install should
   not run ranking work or extra requests the user did not ask for,
   and a Feed Chef fault should not shape a first impression of the
   core client. Discovery moves from the default to offers to turn it
   on. Link discovery is already covered: opening a `babble://feedchef`
   link while Feed Chef is off shows a "Feed Chef is turned off" toast
   with a Turn On button (`src/main.py`, `_offer_feedchef`), which opens
   the waiting links once it is on. Not yet built: an offer at a natural
   moment for someone who never meets a link, such as after a long Home
   session or from Catch Up's empty state.
   *Migration:* changing a GSettings default switches off every user
   who never wrote the key. Before the default flips, a startup step
   writes `true` explicitly for any account that already has Feed Chef
   recipes or history.

2. **Catch Up and Feed Chef stay two products, each with a clearly
   separate job.** Catch Up answers *"what did I miss?"*: a one-off
   digest that ends in a "you're caught up" state and needs no setup.
   Feed Chef answers *"build feeds I keep"*: ongoing, configured with
   recipes. The engines stay separate (`src/catchup/rank*.py` and
   `src/feedchef/` are different pipelines by design). Follow-ups:
   - a shared vocabulary in the UI and the manual;
   - a link from Catch Up into Feed Chef (such as "turn this into a
     feed");
   - the two settings work the same way: today `hide-catch-up` only
     hides the page while `feed-chef-enabled` keeps the code from
     loading at all. Catch Up moves to a new `catch-up-enabled` key
     (default `true`; when off, nothing of Catch Up is loaded, fetched
     or prewarmed). A stored `hide-catch-up=true` migrates to
     `catch-up-enabled=false` at startup, and `hide-catch-up` is kept,
     deprecated, for one release, as `feed-chef-enabled`'s predecessor
     was.
   *Test that would reopen this:* if the user manual cannot explain
   the difference in one sentence each, fold them.

3. **Bluesky display is core; following upstream is best-effort.**
   `bluesky-native` stays on by default. The existing fixture tests
   (`bskyfixtures`, `bskytext`, `bluesky-card`) keep running on every
   change, because a broken bridged post in the timeline reads as a
   core bug. New upstream formats from the bridge are handled when time
   allows, with no promised fix date.

4. **The API floor stays at GNOME 51 (GTK 4.24 / libadwaita 1.10).**
   Most users install from Flathub, where Flatpak supplies the runtime,
   so the host distribution's version does not matter to them. Shims
   would only help distribution packagers and would double the test
   matrix. The floor is set by `Adw.Sidebar:prefix` (enforced by the
   `api floor` test), so going lower means reworking navigation, not
   adding a few small shims. *Revisit when* a distribution packager
   asks.

5. **The branch queue is handled by a rule, not case by case.** There
   are no open PRs; the queue is the remote branches (164 on
   2026-12-08: 105 merged into `main`, about 59 not).
   - Merged remote branches are deleted.
   - A branch with no PR and no commits for 3 weeks gets a bundle
     backup and is deleted. An idea worth keeping becomes an issue,
     not a branch.
   - Before deletion, each unmerged branch is checked with `git cherry`
     against `main`; a branch with unique work is named here before it
     goes.
   - Superseded groups: `cursor/collapse-long-posts*` (the preference
     shipped as `collapse-long-posts`), `cursor/show-edit-badge*`
     (confirm it shipped first), `cursor/ablation-*` and
     `ablation-round3` (keep the results somewhere permanent first),
     and the `fix/feedchef-review-*` branches (merged as #167-#172).
   - Still possibly live, decided individually:
     `fix/feedchef-redaction-records` and `test/parallel-suite-2`
     (PR #125).

## Follow-up work

- Feed Chef default flip with the explicit-`true` migration, plus the
  natural-moment offer from a Home session or Catch Up (decision 1;
  the `babble://feedchef` Turn On toast already covers links).
- Align the Catch Up and Feed Chef settings; add the Catch Up → Feed
  Chef link (decision 2).
- `git cherry` pass over the unmerged remote branches, then deletion
  under the rule above (decision 5). Deleting remote branches needs
  the maintainer's go-ahead on the resulting list.
