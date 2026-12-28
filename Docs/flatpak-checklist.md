# Flatpak interactive checklist

*Run before a release, by hand, with the maintainer's own account.
CI builds and lints the manifest (`build-aux/flatpak/io.github.mauriciobc.Babble.json`);
it cannot do any of this. Read-only: do not post. See
`Docs/flathub.md` for the submission rules and `Docs/maintenance-plan.md`
plan C1 for why this list exists.*

Build or install the release candidate, sign in, and work through the
list. Record pass/fail per item in the release notes.

## 1. OAuth loopback and the `babble://oauth/callback` handoff

- [ ] Start a fresh sign-in from inside the sandbox; the browser opens.
- [ ] Approving returns through the loopback listener and lands signed
      in -- no paste-code step needed.
- [ ] Re-run with the loopback port occupied: the `babble://` handoff
      (or the paste-code fallback) still completes the sign-in.
- [ ] Sign-in failure (wrong password) leaves no account behind.

## 2. Portals

- [ ] File chooser: attach an image to a draft from the portal picker.
- [ ] Screenshot/share: share a post through the portal dialog.
- [ ] Background notifications arrive while the window is closed.

## 3. Composer spellchecking

- [ ] The composer flags a misspelling (libspelling + a runtime
      dictionary are actually loaded inside the sandbox).
- [ ] Switching the interface language to pt_BR keeps checking with a
      Portuguese dictionary.

## 4. GStreamer playback

- [ ] A video plays in the viewer and inline GIFVs loop, with the
      codecs-extra extension installed.
- [ ] Without codecs-extra, H.264 shows the missing-codec message
      instead of a black tile or a crash (WebM still plays).

## 5. WebKit column

- [ ] Open an external link: the web column loads inside bubblewrap
      with no sandbox errors in the log.
- [ ] A plugin panel page loads and its script runs on its own origin.

## 6. `finish-args` least-privilege review

Current arguments (reviewed 2026-12-08, plan C1) -- confirm each is
still needed; drop any that is not. None grants host filesystem or
session-bus access:

| Argument | Why |
|---|---|
| `--share=ipc` | X11 shared memory, for `fallback-x11` |
| `--share=network` | the Mastodon APIs themselves |
| `--socket=wayland`, `--socket=fallback-x11` | display; fallback for XWayland-only paths |
| `--device=dri` | GL rendering |
| `--socket=pulseaudio` | media audio |

Not granted, on purpose: `--talk-name=org.freedesktop.secrets`. With the
secret portal, libsecret keeps logins in an encrypted file and never uses
it. On a desktop without the portal, Babble shows the `flatpak override`
command that grants it (`keyringstore.permission_command`).

Also confirm: `BABBLE_PLUGIN_PATH` is ignored in the sandbox
(plan D2), and no plugin is fetched automatically.
