# Babble documentation

The [README](../README.md) is for people deciding whether to install Babble.
Everything else is here.

**This is the English edition.** A Brazilian Portuguese edition of the
formal set lives in [`pt_BR/`](pt_BR/README.md): [português (pt-BR)](pt_BR/README.md).

## For users

| | | |
|---|---|---|
| [The user manual](manual/README.md) | The complete guide: signing in, reading, writing, media, Catch Up, settings, plugins, troubleshooting | [pt-BR](pt_BR/manual/README.md) |
| [What Babble does](features.md) | The full feature list, and which server versions each needs | [pt-BR](pt_BR/features.md) |
| [Building and testing](building.md) | Dependencies, meson, the Flatpak manifest, the test suite | [pt-BR](pt_BR/building.md) |
| [Signing in](signing-in.md) | What Babble asks for, and how the browser hands the login back | [pt-BR](pt_BR/signing-in.md) |
| [Desktop integration](desktop-integration.md) | Every GNOME feature Babble uses, and what each needs | [pt-BR](pt_BR/desktop-integration.md) |

## For contributors

| | |
|---|---|
| [Localization](localization.md) | Languages, translation status, and how to add one | 
| [Mastodon API compatibility](mastodon-compat.md) | Where Babble gates on server capabilities, and why |
| [Mastodon 5.0 compliance audit](mastodon-5-compliance-audit.md) | A check of every endpoint, parameter, entity field, configuration key, stream event and capability gate against Mastodon up to 5.0, with the deviations it found and their fixes |
| [Improvement register](IMPROVEMENTS.md) | Open findings, decisions, and what was deferred |
| [Glossary of domain terms](glossary.md) | The domain terms the code and the tests are built around, so module and test names stay consistent; the manual's glossary is the one for users |
| [Profiling the running app](performance-profiling.md) | The scripted-UI baseline on `main`, how to record a comparison, and every finding so far |
| [GNOME review](gnome-review.md) | HIG, GTK4/libadwaita, architecture and packaging audit of one revision |
| [GTK 4/libadwaita UI patterns](gtk4-ui-patterns.md) | How eight GTK 4 apps (chosen for coverage, not popularity) build their UI, plus how Babble compares to them and to our internal skill |
| [UI proposals: implementation study](ui-proposals-implementation-study.md) | How to implement each proposal from that report, with spike results and the order to do them in |
| [UI proposals: task-level plan](ui-proposals-plan.md) | Work packages and tasks with files, acceptance criteria and order |
| [GNOME review remediation plan](gnome-review-remediation-plan.md) | Phased fixes for that audit |
| [Ranked timeline: design](timeline-algorithm.md) | A proposed ranked sidebar place: BYOTA and X's For You compared, the hypothesis, evaluation gates, and the boundary with Catch Up |
| [Ranked timeline: implementation plan](ranked-timeline-plan.md) | Slices, user stories and agent-ready tasks with acceptance criteria and a definition of done |
| [Feed Chef refresh recomposition: implementation plan](feed-chef-refresh-recomposition-plan.md) | Retain cached candidates, fetch newer deltas, rerank the combined timeline, and migrate the post cache |
| [Feed Chef refresh: verified review remediation plan](feed-chef-refresh-review-fix-plan.md) | Executable evidence, fix work packages, ownership and release gates for the PR #172 review findings |
| [Feed Chef refresh: post-stack fix plan](feed-chef-refresh-post-stack-fix-plan.md) | Rebase decisions and proven fixes for strict storage, shown-new counting, cancellation, journal integrity, boost edits, hashtag paging and integration size |
| [Feed Chef refresh: UX checklist](feed-chef-refresh-ux-checklist.md) | Required refresh states, accessibility, announcements, copy, and WP4 acceptance checks |
| [Feed Chef refresh: test plan](feed-chef-refresh-test-plan.md) | Traceable functional, cache, concurrency, audit, UI, performance, and regression verification |
| [Feed Chef cache volumetry study](feed-chef-volumetry.md) | Measured Mastodon arrival rates, cache coverage, six-hour TTL interaction, storage cost and cap recommendation — a decision record, with the live sampler deferred to a separate tool PR |
| [Feed Chef math review: fix plan](feed-chef-math-fix-plan.md) | Work packages, decisions and failing-first tests for the heat, Fire, window, modifier and optimizer findings of the 2026-12-08 math review |
| [Feed Chef pulse journal: Phase 1 plan](feed-chef-pulse-plan.md) | What the observe-only pulse journal records, its deviations from the adaptive-baseline PRD, its cost, and how to run the Phase 2 gate |
| [Roadmap](ROADMAP.MD) | What the project is betting on |

`CLAUDE.md` in the repository root is the working notes for AI agents
editing this codebase: commands, an ownership map, and the judgment rules
no test enforces. `AGENTS.md` covers the test harness.

## Reference documents at the repository root

| | |
|---|---|
| `PERFORMANCE.md` | Timeline baselines and why each optimization was made |
| `MEMORY-LEAKS.md` | The leak patterns found so far, and how to check for them |
| `CATCH-UP.md` | The Catch Up feature specification |

## How the documentation is governed

| | |
|---|---|
| [Documentation policy](documentation-policy.md) | What gets documented, who writes it, who approves it, and when it changes |

The policy is a formal item of its own, and the rules it says can be
checked mechanically are checked by `src/test-docs.py`, which runs with
the suite.

### The two languages

The formal set -- this index, the manual, and the six reference
documents above -- is written twice. The rule is one sentence:

> The English edition lives where the file already is. A Brazilian
> Portuguese edition lives beside it, under `Docs/pt_BR/`, mirroring the
> path exactly.

So a translation of `features.md` is `pt_BR/features.md`, and the manual's
chapters are `manual/NN-<english-slug>.md` and
`pt_BR/manual/NN-<portuguese-slug>.md`.

The documents under "For contributors" are the project's own working
notes: audits, plans, benchmarks and registers, whose audience is the
people doing the work. They stay in English, which is what the
[policy](documentation-policy.md) says about them.

English is the source. A change is made in English and translated, in
the same pull request.

## For translators

[po/README.md](../po/README.md).

The help pages are not translated through `po/`: a Mallard page is a
document of its own, so a translation is a translated page beside the
English one under `data/help/<lang>/`, added to `help_languages` in
`data/meson.build`. The two sets are kept in step -- the same files, the
same page and section ids -- and `src/test-docs.py` is what holds them
there.
