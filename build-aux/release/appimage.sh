#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Build the AppImage into <outdir> from the Arch package <package>.
# Runs as root in an archlinux container: installing the package brings in
# GTK, WebKit, GStreamer and Python, and quick-sharun bundles what it finds
# in /usr, glibc included, so the result runs on distributions without
# GNOME 51.
set -eu

package=$(realpath "$1")
out=$(realpath -m "$2")
work=$(mktemp -d)
QUICK_SHARUN=8372ea406476c6be097500fa8f45ec4dd25a629b
QUICK_SHARUN_SHA256=42a8f55991c144a30b627ffe7036c177f45268c04b2d143923d2751b05bc2ecd

pacman -Syu --noconfirm --needed \
  base-devel curl wget strace patchelf file zsync squashfs-tools dbus \
  xorg-server-xvfb mesa gst-libav glib-networking
pacman -U --noconfirm "$package"
cd "$work"
curl -fsSL -o quick-sharun \
  "https://raw.githubusercontent.com/pkgforge-dev/Anylinux-AppImages/$QUICK_SHARUN/useful-tools/quick-sharun.sh"
echo "$QUICK_SHARUN_SHA256  quick-sharun" | sha256sum -c -
chmod +x quick-sharun

VERSION=$(pacman -Q babble | sed 's/.* //; s/-[0-9]*$//')
export VERSION
export ARCH=x86_64
export OUTPATH="$out"
export OUTNAME="Babble-$VERSION-x86_64.AppImage"
# Lets AppImage updaters find the next release; needs the .zsync file that
# lands beside the AppImage to be published with it.
export UPINFO='gh-releases-zsync|mauriciobc|Babble|latest|Babble-*-x86_64.AppImage.zsync'
export DESKTOP=/usr/share/applications/io.github.mauriciobc.Babble.desktop
export ICON=/usr/share/icons/hicolor/scalable/apps/io.github.mauriciobc.Babble.svg
export DEPLOY_PYTHON=1 DEPLOY_GTK=1 GTK_DIR=gtk-4.0 DEPLOY_LOCALE=1
export DEPLOY_GSTREAMER=1 DEPLOY_LIBPEAS=1 DEPLOY_OPENGL=1
# Accept Arch's own Mesa, which brings LLVM: larger, but it avoids the
# unpinned rebuilds the tool suggests in its place.
export I_WANT_FAT_APPIMAGE=1
mkdir -p "$out"

# Python opens these by name at run time (introspection, numpy), so the
# tool cannot see them from the launcher.
./quick-sharun /usr/bin/babble /usr/lib/libgirepository* \
  /usr/lib/libpeas-2.so* /usr/lib/libwebkitgtk-6.0.so* \
  /usr/lib/libglycin-2.so* /usr/lib/libglycin-gtk4-2.so* \
  /usr/lib/libgtksourceview-5.so* /usr/lib/libspelling-1.so* \
  /usr/lib/libsecret-1.so* /usr/lib/libsoup-3.0.so* \
  /usr/lib/libgnome-desktop-4.so* /usr/lib/libgstplay-1.0.so* \
  /usr/lib/libgstpbutils-1.0.so* /usr/lib/libgstapp-1.0.so* \
  /usr/lib/libcblas.so* /usr/lib/libblas.so* /usr/lib/liblapack.so*

# The launcher holds the install prefix; in the bundle that is AppDir.
for name in pkgdatadir localedir; do
  sed -i "s|^$name = '/usr/|$name = os.environ['SHARUN_DIR'] + '/|" AppDir/bin/babble
  grep -q "^$name = os.environ" AppDir/bin/babble
done
[ -d AppDir/share/babble ] || cp -R /usr/share/babble AppDir/share/

./quick-sharun --make-appimage
