#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Every symbolic icon the interface names is one Babble or libadwaita
ships: a name the theme lacks draws the missing-image icon, silently."""

import os
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import pathlib
import re
import sys

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gio, Gtk

srcdir = pathlib.Path(os.environ.get('BABBLE_SRCDIR')
                      or pathlib.Path(__file__).resolve().parent)
builddir = pathlib.Path(os.environ.get('BABBLE_BUILDDIR')
                        or srcdir.parent / 'build')
bundle = builddir / 'src' / 'babble.gresource'
if not bundle.exists():
    print('SKIP - no compiled babble.gresource; run meson compile first')
    sys.exit(77)
if not Gtk.init_check():
    print('SKIP - no display')
    sys.exit(77)
Adw.init()
Gio.resources_register(Gio.Resource.load(str(bundle)))

# Tried first where another theme has them, each with a shipped fallback.
OPTIONAL = {'fire-symbolic', 'flame-symbolic', 'tag-symbolic'}

# Adwaita by name: the developer's icon theme must not hide a gap.
theme = Gtk.IconTheme(theme_name='Adwaita')
theme.set_resource_path(['/org/gtk/libgtk/icons', '/org/gnome/Adwaita/icons',
                         '/io/github/mauriciobc/Babble/icons'])

used = {}
for path in sorted([*srcdir.rglob('*.py'), *srcdir.rglob('*.ui')]):
    rel = path.relative_to(srcdir)
    if path.name.startswith('test-') or rel.parts[0] == 'testkit':
        continue
    for name in re.findall(r'''['">]([a-z0-9]+(?:-[a-z0-9]+)*-symbolic)['"<]''',
                           path.read_text(encoding='utf-8')):
        used.setdefault(name, str(rel))

missing = {name: where for name, where in used.items()
           if name not in OPTIONAL and not theme.has_icon(name)}
print('%d icon names read' % len(used))
ok = len(used) > 50 and not missing
print('%s - every icon the code names exists %s'
      % ('ok' if ok else 'FAIL', missing or ''))
sys.exit(0 if ok else 1)
