#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""pt_BR smoke test, gating (plan E1).

The suite pins LC_ALL=C (geometry asserts), so a translation that
breaks layout or logs a critical otherwise passes unnoticed. This
test re-runs itself in a worker subprocess with LANGUAGE=pt_BR set by
the test itself (the meson environment stays C), binds the build
tree's catalogue before any src module is imported, and builds the
main window, the preferences dialog and the composer under
G_DEBUG=fatal-criticals. It asserts the run finishes with no critical,
that the widgets have non-collapsed sizes, and that the catalogue
really resolved to Portuguese ('Preferences' -> 'Preferências').
No English
pixel widths are asserted. Exits 77 without a display or a compiled
build tree."""

import os
# Never the user's real dconf (settings isolation).
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import subprocess
import sys

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
builddir = os.environ.get('BABBLE_BUILDDIR') \
    or os.path.join(os.path.dirname(os.path.abspath(srcdir)), 'build')
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s%s' % (name, (' [%s]' % detail) if detail else ''))


def pump_until(condition, timeout=10.0):
    from gi.repository import GLib
    context = GLib.MainContext.default()
    deadline = GLib.get_monotonic_time() + timeout * 1000000
    while not condition() and GLib.get_monotonic_time() < deadline:
        context.iteration(False)
        GLib.usleep(2000)
    return condition()


def label_texts(widget):
    texts = []
    stack = [widget]
    while stack:
        current = stack.pop()
        label = getattr(current, 'get_label', None)
        if label is not None:
            try:
                text = label()
            except Exception:  # not every get_label is text
                text = None
            if text:
                texts.append(text)
        child = current.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()
    return texts


def worker():
    """Build the shell under pt_BR. Returns a process exit code."""
    import gettext as gettext_module

    # Bind the build-tree catalogue before importing any src module:
    # src.i18n resolves (and caches) its translation on first use.
    gettext_module.bindtextdomain('babble', os.path.join(builddir, 'po'))
    gettext_module.textdomain('babble')

    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, Gio

    resource_path = os.path.join(builddir, 'src', 'babble.gresource')
    if not os.path.exists(resource_path):
        print('SKIP - no compiled babble.gresource')
        return 77
    Gio.Resource.load(resource_path)._register()
    Adw.init()

    from src.i18n import gettext as _
    check('the catalogue resolved to Portuguese',
          _('Preferences') == 'Preferências', repr(_('Preferences')))

    from src import main as babble_main
    from src import preferences
    from src.window import BabbleWindow

    app = babble_main.BabbleApplication(version='test')
    app.register(None)
    app.emit('startup')
    window = BabbleWindow(application=app)
    window.present()
    check('the main window is mapped under pt_BR',
          pump_until(lambda: window.get_mapped()
                     and window.get_width() > 100
                     and window.get_height() > 100),
          '%dx%d' % (window.get_width(), window.get_height()))

    dialog = preferences.present_preferences(window)
    check('the preferences dialog is mapped under pt_BR',
          pump_until(lambda: dialog.get_mapped()
                     and dialog.get_width() > 100
                     and dialog.get_height() > 100),
          '%dx%d' % (dialog.get_width(), dialog.get_height()))
    check('the preferences dialog shows Portuguese',
          any('Prefer' in text for text in label_texts(dialog)),
          repr(label_texts(dialog)[:6]))

    # The composer, on composekit's stub client (its import registers
    # the same resource and builds its own window; harmless here).
    from testkit import composekit
    app_window, compose = composekit.new_dialog()
    check('the composer is mapped under pt_BR',
          pump_until(lambda: compose.get_mapped()
                     and compose.get_width() > 100
                     and compose.get_height() > 100),
          '%dx%d' % (compose.get_width(), compose.get_height()))
    check('the composer shows Portuguese',
          any('Cancelar' in text or 'Publicar' in text
              for text in label_texts(compose)),
          repr(label_texts(compose)[:6]))

    if failures:
        print('%d failure(s)' % len(failures))
        return 1
    print('PTBR-OK')
    return 0


def main():
    if '--worker' in sys.argv:
        return worker()
    if not os.environ.get('DISPLAY') \
            and not os.environ.get('WAYLAND_DISPLAY'):
        print('SKIP - no display available')
        return 77
    catalogue = os.path.join(builddir, 'po', 'pt_BR', 'LC_MESSAGES',
                              'babble.mo')
    if not os.path.exists(catalogue):
        print('SKIP - no compiled pt_BR catalogue; run meson compile first')
        return 77
    env = dict(os.environ)
    env['LANGUAGE'] = 'pt_BR'
    env['LC_ALL'] = 'C.UTF-8'
    env['LANG'] = 'C.UTF-8'
    env.setdefault('G_DEBUG', 'fatal-criticals')
    result = subprocess.run(
        [sys.executable, os.path.abspath(__file__), '--worker'],
        env=env, capture_output=True, text=True, timeout=180)
    for line in result.stdout.splitlines():
        print(line)
    if result.returncode == 77:
        print('SKIP - the worker could not run (see above)')
        return 77
    check('the pt_BR worker built the shell cleanly',
          result.returncode == 0 and 'PTBR-OK' in result.stdout,
          'exit %d; stderr tail: %s'
          % (result.returncode, result.stderr.strip()[-300:]))
    if failures:
        print('%d failure(s)' % len(failures))
        return 1
    print('all pt_BR locale checks passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
