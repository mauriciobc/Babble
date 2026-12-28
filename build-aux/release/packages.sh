#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Build the .rpm, .deb and Arch package into <outdir>, for x86_64.
# Runs in a fedora:45 container (see .github/workflows/release.yml).
#
# Babble is pure Python, so one installed tree serves all three formats.
# The Feed Chef modules go beside the app's own, in a directory the launcher
# already puts on sys.path; the compiled one (kmedoids) names its Python in
# its file name, so the builds for several Pythons share the directory.
set -eu

out=$(realpath -m "$1")
src=$(realpath "$(dirname "$0")/../..")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
NFPM=2.49.2
NFPM_SHA256=494554fc9105c0bcea5c5e8e6cb9b4ac155ff5b22f27501c9e9e8d8803ca1c15

meson setup "$work/build" "$src" --prefix=/usr
DESTDIR="$work/stage" meson install -C "$work/build"
# meson wrote the path of Fedora's own Python, which need not exist elsewhere.
sed -i '1s|.*|#!/usr/bin/python3|' "$work/stage/usr/bin/babble"

modules="$work/stage/usr/share/babble"
for python in 3.13 3.14 3.15; do
  python3 -m pip download --quiet --no-deps --require-hashes \
    --only-binary=:all: --python-version "$python" \
    --platform manylinux_2_28_x86_64 --platform any \
    -d "$work/wheels" -r "$src/build-aux/release/requirements.txt"
done
for wheel in "$work"/wheels/*.whl; do
  python3 -m zipfile -e "$wheel" "$modules"
done
install -Dm644 "$src/LICENSE" "$work/stage/usr/share/licenses/babble/LICENSE"

curl -fsSL -o "$work/nfpm.tar.gz" \
  "https://github.com/goreleaser/nfpm/releases/download/v$NFPM/nfpm_${NFPM}_Linux_x86_64.tar.gz"
echo "$NFPM_SHA256  $work/nfpm.tar.gz" | sha256sum -c -
tar -xzf "$work/nfpm.tar.gz" -C "$work" nfpm

VERSION=$(python3 "$src/build-aux/release/notes.py" --version)
export VERSION
mkdir -p "$out"
cd "$work"
for format in rpm deb archlinux; do
  ./nfpm package -f "$src/build-aux/release/nfpm.yaml" -p "$format" -t "$out/"
done
