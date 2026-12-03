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
meson test -C build                       # or meson test -C build '<name>'
GSETTINGS_SCHEMA_DIR=$PWD/build/data python3 build/src/babble
```

Behavioural rules live in those meson tests (file size, module boundary,
api boundary/registry/golden, agent conventions, ui strings, style css,
settings/state isolation, media\*, docs, …). Do not restate them here —
run the matching test after a change. List names with
`meson test -C build --list`.

Headless suite (CI):

```sh
XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  meson test -C build -j1
```

Monitor size must be 1280×1024. `thread profile render` and
`oauth callback` spawn their own Xvfb. Env pins (`LANG=C`, `LC_ALL=C`,
`GSK_RENDERER=cairo`, `G_DEBUG=fatal-criticals`) come from
`src/meson.build`.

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
(leak hunts), `Docs/api-layer-plan.md`, `Docs/documentation-policy.md`,
`Docs/glossary.md` (media policy terms).

## Judgment calls automation cannot catch

- Prefer `weakconnect.connect_weak` / `weak_method` when a widget connects
  a signal on something it owns to one of its own methods. Plain
  `connect` makes a C-level cycle. Run `timeline memory` after timeline /
  notifications / profile / paged-view work.
- Cancel reads through `RequestScope` (`begin`/`start`/`close` in
  `do_dispose`, never `do_unmap`). **Writes are never cancelled** and
  never take a scope ticket. Prefer `pages.call_api` /
  `PagedList.mutate_row_api` for writes and always-wanted reads.
- Tear media down only via `mediaengine.Engine.release()` (wait for
  `STOPPED`). Gate load/play decisions through `mediapolicy`, not by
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
