# AGENTS.md

Babble: GNOME Mastodon client (Python / PyGObject / Meson). Domain
guidance: `CLAUDE.md`. Harness details that agents get wrong:

```sh
XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  meson test -C build -j1
```

- Virtual monitor **must** be 1280×1024 (`compose widgets`, `timeline memory`).
- `thread profile render` and `oauth callback` spawn their own Xvfb.
- New tests: standalone `src/test-*.py` (`ok`/`FAIL`), registered in
  `src/meson.build` with `test_env` / `fatal_test_env`.
- New modules: also on the `install_data` list (`file size rule`).
