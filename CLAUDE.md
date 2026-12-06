# CLAUDE.md

Babble is a Mastodon client for GNOME: Python + PyGObject on GTK 4.24+ /
libadwaita 1.10+ (GNOME 51), libsoup 3, libsecret, libspelling 0.4+.
Meson builds it. Style: `ruff check src/` (`ruff.toml`). There is no
pytest suite; each check is a `src/test-*.py` registered in
`src/meson.build`.

## Commands

```sh
meson setup build
meson compile -C build
meson test -C build --list                # test names
meson test -C build '<name>'              # one test
GSETTINGS_SCHEMA_DIR=$PWD/build/data python3 build/src/babble
```

Most tests need a display and skip (exit 77) without one. Run the suite
under headless mutter at 1280x1024, as `AGENTS.md` shows. That file also
covers the Xvfb requirement (`thread profile render` and `oauth callback`
start their own Xvfb, so the `Xvfb` binary must be installed even under
mutter; they fail rather than skip without it), the env pins and hand-run isolation.

Behavioural rules live in those meson tests (file size, module boundary,
duplicate helpers, api boundary/registry/golden, agent conventions, ui
strings, style css, settings/state isolation, media\*, docs, …). Do not
restate them here — run the matching test after a change.

## Architecture (ownership map)

Picture: `Docs/diagrams/system-architecture.svg`.

| Area | Owns | Notes |
|------|------|-------|
| `main` / `window` | app, login, session, stream lifecycle | Template over `window.ui` |
| `navigation` / `sidebarhost` | places, pins, titles | Window only via `PlaceHost` callables |
| `streamrouter` | event → page | `ROUTES` table; no page/client held |
| `src/api/*` | every Mastodon path | UI never spells paths; transport stays in `mastodon.py` |
| toolkit (`pages`, `pagenav`, `feedback`, `linkrouting`, …) | shared UI plumbing | Take the smallest module; do not grow `pages.py` with feature code |
| timeline split | `timelinedata` / `timelinepage` / `statusrow` / … | No `timeline.py` |
| Feed Chef | `src/feedchef/` engine + root UI glue | Package is display-free |

On-demand docs: `PERFORMANCE.md` (timeline rendering), `MEMORY-LEAKS.md`
(leak hunts), `Docs/api-layer-plan.md`, `Docs/glossary.md` (media policy
terms), `Docs/documentation-policy.md` (formal docs are written in
English and mirrored under `Docs/pt_BR/`).

## Judgment calls automation cannot catch

- `weakconnect sites` does not judge whether an allowlisted connect is
  safe, and ignores strong non-signal callbacks (`set_draw_func`,
  `set_*_func`, `add_tick_callback`, `GLib.timeout_add`/`idle_add` with
  `self.x`). Use GObject weak refs (`connect_weak`/`weak_method`), never
  Python `weakref` on a widget; `timeline memory` is the behavioural net
  after timeline / notifications / profile / paged-view work.
- Put a read on a `RequestScope` when a newer one supersedes it or its page
  can be freed; writes and always-wanted reads go through `pages.call_api` /
  `PagedList.mutate_row_api`. A cached page keeps its answer when the reader
  navigates away. `request scope adoption` enforces the rest
  (exceptions: `src/requestscope-allowlist.json`).
- Tear media down only via `mediaengine.Engine.release()` (wait for
  `STOPPED`); engine events reach the owner by `owner._engine_event(...)`,
  never a closure capturing it (that leaked the stream). Gate load/play decisions through `mediapolicy`, not by
  reading the GSettings keys ad hoc. Inline GIFV engines use `gl=False`.
- Keep new `StatusRow` features lazy; mutate `StatusItem` + `changed`
  instead of replacing model rows.
- Formal Docs are bilingual EN + `Docs/pt_BR/` (`documentation` test).
  Working notes/plans stay English-only.
- Flathub: the local flatpak manifest is for development only. Never
  write or automate Flathub submission PRs, descriptions, or review
  replies (human-only policy).
- New GSettings keys go in `data/io.github.mauriciobc.Babble.gschema.xml`
  before any reader. New installable modules go on the
  `src/meson.build` `install_data` list (`file size rule` checks it).
- An account key is `(instance, id)` via `accounts.account_key`, never
  the bare id.
- Login OAuth scopes are `read write` only; admin scopes use the separate
  `authorize_admin` path. `register_app_async` and `get_authorize_url`
  must request the same scope string.
- Capability gates ask `client.is_supported(...)` with constants from
  `capabilities.py`, never raw version dict compares.
- First-load latency: measure the real window under headless mutter on
  the GPU path; do not treat bench `load_ms` as what a reader waits for.
  Report every run (spread is large).
