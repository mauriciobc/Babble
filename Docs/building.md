# Building Babble

## Dependencies

| | |
|---|---|
| GTK | 4.24+ |
| libadwaita | 1.10+ (GNOME 51) |
| GtkSourceView | 5, with libspelling 0.4+ |
| libsoup | 3 |
| libsecret | for the token keyring |
| meson | 1.0+ |
| Python | 3, with PyGObject |
| Yelp | runtime, for F1 to show the help pages |

The GNOME 51 runtime does not ship libspelling, so the development Flatpak
manifest builds it from source. On a host, install it from your distribution
(`libspelling` / `libspelling-devel`).

Yelp is what handles the `help:` URI the F1 key hands out; it ships in the
GNOME 51 runtime, but a host install needs the distribution's `yelp`
package. Without it Babble opens the online documentation instead, so the
pages under `share/help/` stay a nicety rather than a requirement. An
uninstalled build takes that path for a second reason: the pages in
`data/` are not where a viewer looks, and `python3 build/src/babble` does
not install them.

## Building

```sh
meson setup build
meson compile -C build
meson test -C build
meson install -C build
```

`python3 build/src/babble` runs the uninstalled build. It is not executable
until installed, and it only works with the build directory directly inside
the source tree (it resolves `../../src`).

## Flatpak

The manifest at `build-aux/flatpak/io.github.mauriciobc.Babble.json` is a
local development manifest only — see [flathub.md](flathub.md).

```sh
flatpak-builder --user --install --force-clean \
    --install-deps-from=flathub \
    build-flatpak build-aux/flatpak/io.github.mauriciobc.Babble.json
flatpak run io.github.mauriciobc.Babble
```

CI builds this manifest on every push, so a renamed source URL or a moved
tarball fails there rather than on someone's machine.

## Releases

Pushing a `v*` tag runs `.github/workflows/release.yml`. It runs the test
suite, builds the downloads below, starts Babble from each native package and
from the AppImage, and attaches the files to a **draft** release. Nothing is
public until you publish the draft.

| File | Runs on | Built by |
|---|---|---|
| `.flatpak` (x86_64, aarch64) | Any distribution with Flatpak and Flathub | the manifest above |
| `.rpm` | Fedora 45 or later | `build-aux/release/packages.sh` |
| `.deb` | Ubuntu 26.10 or later, Debian testing | `build-aux/release/packages.sh` |
| `.pkg.tar.zst` | Arch Linux | `build-aux/release/packages.sh` |
| `.AppImage` | Distributions without GNOME 51 | `build-aux/release/appimage.sh` |

Before tagging, set the version in `meson.build` and add its `<release>`
entry to the metainfo: the release notes are that entry, and a tag that does
not match either one stops the workflow. A pull request that touches
`build-aux/release/` builds and checks the same files as workflow artifacts,
without a release.

The packages carry py3langid, segno and kmedoids inside
`/usr/share/babble`, because no distribution packages all three. When one of
them changes version, update `build-aux/release/requirements.txt` with the
Flatpak manifest. When a distribution moves to a newer Python, add its
kmedoids wheel there and its version to `packages.sh`; until then only the
taste clusters of Feed Chef are missing.

## Tests

`meson test -C build` runs everything: the meson tests plus the
desktop/metainfo/gschema/catalogue validators.

```sh
meson test -C build                        # everything
meson test -C build 'timeline memory'      # one test, by name
meson test -C build -v 'compose widgets'   # -v shows each test's ok/FAIL lines
xvfb-run -a meson test -C build            # headless
```

Each test is a standalone `src/test-*.py` printing `ok - …` / `FAIL - …`
lines. It exits 77 (a Meson skip) when there is no `DISPLAY`, or — for
`timeline render` and `thread profile render` — no network, since those two
fetch live public data from mastodon.social.

A new test is registered in `src/meson.build` with the same environment
pattern. **A new Python module must also be added to the `install_data` list
there**, or the installed app will not have it, and listed in
`po/POTFILES.in` if it contains translatable strings.

## Benchmarking and profiling

```sh
./autoresearch.sh    # timeline workload against a local fixture server
```

Judge smoothness by the main-thread figures (`main_ms`, `stall_max_ms`,
`stall_p99_ms`, `stalls_over_16ms`), not `cpu_ms`, which counts every thread.
`PERFORMANCE.md` records the baselines and why each optimization was made.

Memory: follow `MEMORY-LEAKS.md`. `python3 bench/memwatch.py --trim` launches
the uninstalled app and reports live objects, caches, textures and heap on
Enter. The app is single-instance, so quit any running copy first.
