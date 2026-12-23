#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Worker results land on the main context: what the engine and the live
cook fall back to when a caller gives no delivery of its own.

A GObject wrapper collected on a worker thread finalizes the C object there,
the crash class behind the gtk_text_view_set_buffer teardown. Needs no
display: the engine builds no widgets.
"""

import os
# Never the user's real dconf: this test imports app modules.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys
import threading
from datetime import datetime, timezone

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import GLib

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))

from src.feedchef import decisionlog as logmod
from src.feedchef.engine import FeedEngine
from src.feedchef.livecook import LiveCook
from src.feedchef.recipe import default_recipe

import tempfile

# The engine writes its decision log under its root; a cook here must not
# touch the reader's folders (state isolation).
TMP = tempfile.mkdtemp(prefix='worker-refs-')
logmod.set_root(os.path.join(TMP, 'logs'))

failures = []


def check(name, condition):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s' % name)


def pump_until(condition, seconds=5.0):
    """Pump the default context until *condition* holds or *seconds* pass."""
    context = GLib.MainContext.default()
    deadline = GLib.get_monotonic_time() + int(seconds * 1e6)
    while not condition() and GLib.get_monotonic_time() < deadline:
        while context.iteration(False):
            pass
        GLib.usleep(2000)
    return condition()


# --- 1. the engine's default delivery is the main thread ---------------------

engine = FeedEngine(account_key='worker-refs#1', self_account_id='me',
                    fetch_scope=lambda max_id, count: [])
idents = {}


def on_engine_done(_result):
    idents['done'] = threading.get_ident()


def on_engine_error(error):
    idents['error'] = repr(error)


engine.process_feed(default_recipe(), count=10,
                    on_done=on_engine_done, on_error=on_engine_error)
check('the engine delivered its callback on the main thread',
      pump_until(lambda: idents, 5) and 'done' in idents
      and idents.get('done') == threading.main_thread().ident)
engine.shutdown()

# --- 2. the live cook's default delivery is the main thread ------------------

made = []


def make_engine(recipe):
    engine = FeedEngine(account_key='worker-refs#2', self_account_id='me',
                        fetch_scope=lambda max_id, count: [])
    engine.audit = False
    engine.clock = lambda: datetime.now(timezone.utc)
    made.append(engine)
    return engine


cook = LiveCook(make_engine)
answers = {}
recipe = default_recipe('Live')
recipe.kitchen.modifiers = []


def on_cook_done(count):
    answers['count'] = count
    answers['ident'] = threading.get_ident()


def on_cook_error(error):
    answers['error'] = repr(error)


cook.request(recipe, on_done=on_cook_done, on_error=on_cook_error)
check('the live cook delivered its answer on the main thread',
      pump_until(lambda: answers, 10) and 'count' in answers
      and answers['ident'] == threading.main_thread().ident
      and answers['count'].fetched == 0)
cook.close()
for engine in made:
    engine.shutdown()

# --- report -------------------------------------------------------------------

print('%d failure(s)' % len(failures))
sys.exit(1 if failures else 0)
