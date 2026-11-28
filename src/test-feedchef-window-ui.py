#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef builder: the First Load Window spin row (0 off, 1..12 hours).

Needs a display. Exits 77 without one. Kept out of test-feedchef-builder.py
so that file stays under the 800-line rule."""

import os
import tempfile

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
_TMP = tempfile.mkdtemp(prefix='babble-feedchef-window-ui-')
for _name in ('DATA', 'STATE', 'CACHE'):
    os.environ['XDG_%s_HOME' % _name] = os.path.join(_TMP, _name.lower())

import glob  # noqa: E402
import sys  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import gi  # noqa: E402

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

if not os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available')
    sys.exit(77)

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from src import feedchefbuilder, feedchefbuilderlive, feedcheflist  # noqa: E402
from src import feedchefpages  # noqa: E402
from src.feedchef.recipe import default_recipe  # noqa: E402

failures = 0


def check(label, condition):
    global failures
    if condition:
        print('ok - %s' % label)
    else:
        failures += 1
        print('FAIL - %s' % label)


def pump(iterations=30):
    context = GLib.MainContext.default()
    for _ in range(iterations):
        while context.iteration(False):
            pass
        GLib.usleep(2000)


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def find(widget, kind, predicate=lambda _w: True):
    return [w for w in descendants(widget)
            if isinstance(w, kind) and predicate(w)]


class Client:
    token = None
    instance_info = None
    instance = 'https://example.org'


Adw.init()
BUILDDIR = os.environ.get('BABBLE_BUILDDIR') or os.path.join(
    os.path.dirname(os.path.abspath(srcdir)), 'build')
BUNDLES = sorted(glob.glob(os.path.join(BUILDDIR, '**', 'babble.gresource'),
                           recursive=True))
if BUNDLES:
    Gio.Resource.load(BUNDLES[0])._register()
app = Adw.Application(application_id='org.babble.Babble.TestWindowUi')
app.register()

feedchefbuilderlive.make_live_cook = lambda _client, _account: SimpleNamespace(
    cancel=lambda: None, shutdown=lambda: None, request=lambda *_a, **_k: None)
feedchefbuilder.pages.call_api = (
    lambda _widget, _client, _start, on_done, _heading, finish=None: None)
feedchefpages.make_engine = lambda *_args: None

account = {'id': '1', 'acct': 'me', 'instance': 'https://example.org'}
store = feedchefbuilder.storage_for(account)
client = Client()
window = Gtk.Window(default_width=900, default_height=700)
window.present()
window.set_child(feedcheflist.FeedChefListPage(client, account))


def open_builder(recipe):
    dialog = feedchefbuilder.FeedChefBuilderDialog(
        client, account, recipe, is_new=False)
    dialog.present(window)
    pump()
    return dialog


def header_button(dialog, label):
    return find(dialog.header, Gtk.Button,
                lambda b: b.get_label() == label)[0]


recipe = default_recipe('Windowed')
recipe.pantry.time_window_hours = 8
store.save_recipe(recipe)
dialog = open_builder(recipe)
adjustment = dialog.window.get_adjustment()
check('window ui: First Load Window is 0..12 by 1, recipe read back',
      dialog.window.get_title() == 'First Load Window'
      and (adjustment.get_lower(), adjustment.get_upper(),
           adjustment.get_step_increment()) == (0, 12, 1)
      and dialog.window.get_value() == 8)
dialog.window.set_value(0)
header_button(dialog, '_Save').emit('clicked')
pump()
check('window ui: 0 hours saves as no window',
      store.get_recipe_by_id(recipe.id).pantry.time_window_hours is None)
dialog = open_builder(store.get_recipe_by_id(recipe.id))
dialog.window.set_value(13)
check('window ui: the spin clamps to 12', dialog.window.get_value() == 12)
header_button(dialog, '_Save').emit('clicked')
pump()
check('window ui: 12 hours saves',
      store.get_recipe_by_id(recipe.id).pantry.time_window_hours == 12)

window.destroy()
pump()
sys.exit(1 if failures else 0)
