# AGENTS.md

Test harness for Babble. `CLAUDE.md` has the project context.

## Full suite

Run it under headless mutter, not Xvfb:

```sh
XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  meson test -C build -j4
```

`-j4` is the normal run: tests that construct the application each get
their own D-Bus session (`own bus wrapper` fails if one does not), and the
clipboard tests run alone. `-j1` is the fallback for chasing a flake.

- The monitor must be 1280x1024. `compose widgets` and `timeline memory`
  assert geometry and fail at smaller sizes (measured at 1024x768).
- Fallback display: `xvfb-run -a dbus-run-session -- meson test -C build -j1`.
- `thread profile render` and `oauth callback` start their own Xvfb at
  1280x1024. The `Xvfb` binary must be installed even under mutter; they
  fail rather than skip without it.
- Only `streaming helpers` is expected to skip under mutter (it needs a
  secret service).

## One test

```sh
meson test -C build -v '<name>'   # -v shows the ok/FAIL lines
```

Names are in `src/meson.build`. A test exits 77 (a Meson skip) with no
display (`DISPLAY` or `WAYLAND_DISPLAY`); `timeline render` and
`thread profile render` also skip without network. To run one headless,
wrap it in the mutter line above.

## Environment

`src/meson.build` pins `LANG=C`, `LC_ALL=C` and `GSK_RENDERER=cairo`
(translated strings change geometry; a GL renderer without a context
aborts the process) and `G_DEBUG=fatal-criticals` (any GTK critical fails
the test). A test that needs a translation sets `LANGUAGE` itself.

## Running a script by hand

Meson sets the isolation; a hand run does not. Select
`GSETTINGS_BACKEND=memory` before importing `gi`, and have any test that
builds a Feed Chef engine or page call `decisionlog.set_root(` or the
kit's `bootstrap(`. Otherwise the run touches the reader's real settings,
keyring account and audit logs. `settings isolation` and `state
isolation` check this.

The Feed Chef tests share `src/testkit/feedchefkit.py`; `test harness
hygiene` checks how scripts use it (no redefined helpers, the settings
line first, `release_widgets(globals())` for widget globals, and
`WAYLAND_DISPLAY` wherever `DISPLAY` is read). The widget-globals rule
covers Feed Chef kit importers only; other page tests do their own
teardown.

A new test is a standalone `src/test-*.py` printing `ok - …` / `FAIL - …`,
registered in `src/meson.build`.
