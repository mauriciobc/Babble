#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Run smoke.py on a private session bus under headless mutter, with an
# empty home, the way ci.yml runs the test suite. PYTHON picks the
# interpreter, so the one inside the AppImage can run it.
set -eu

XDG_RUNTIME_DIR=$(mktemp -d)
HOME=$(mktemp -d)
export XDG_RUNTIME_DIR HOME
export GDK_DEBUG=no-portals NO_AT_BRIDGE=1 GTK_A11Y=none LANG=C.UTF-8
[ -s /etc/machine-id ] || dbus-uuidgen > /etc/machine-id
exec timeout 120 dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  "${PYTHON:-python3}" "$(dirname "$0")/smoke.py" "$@"
