#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Worker-thread GObject safety: the fintrace tracer, and the main-context
delivery the engine and the live cook fall back to when a caller gives none.

A GObject wrapper collected on a worker thread finalizes the C object there —
the crash class behind the gtk_text_view_set_buffer teardown. Assertions 1–3
need no display (widget construction without one is what the timeline memory
test already does); 4 needs none either (the engine builds no widgets).
"""

import gc
import os
# Never the user's real dconf: this test imports app modules.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys
import threading
from datetime import datetime, timezone

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import GLib  # noqa: E402

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))

from src.feedchef import decisionlog as logmod  # noqa: E402
from src.feedchef.engine import FeedEngine  # noqa: E402
from src.feedchef.livecook import LiveCook  # noqa: E402
from src.feedchef.recipe import default_recipe  # noqa: E402
from src import fintrace  # noqa: E402
from src import textemoji  # noqa: E402

import tempfile  # noqa: E402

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


os.environ['BABBLE_FINTRACE'] = '1'
# Read once here; enabled() caches it.
fintrace.enabled()

# --- 1. a main-thread release is silent --------------------------------------

fintrace.reset()
view = textemoji.InlineEmojiText()
fintrace.watch(view, 'silent-release')
del view
gc.collect()
pump_until(lambda: False, 0.2)
check('a widget released on the main thread records nothing',
      fintrace.records() == [])

# --- 2. a worker-thread release is caught ------------------------------------

fintrace.reset()
view = textemoji.InlineEmojiText()
fintrace.watch(view, 'worker-release')
holder = [view]  # the main thread's last reference


def drop_on_worker():
    local = holder.pop()  # the wrapper is finalized here, off-main
    del local


del view
thread = threading.Thread(target=drop_on_worker, daemon=True)
thread.start()
thread.join(5)
gc.collect()
pump_until(lambda: fintrace.records(), 5)
records = fintrace.records()
check('a wrapper finalized on a worker thread is caught, off-main',
      len(records) == 1 and records[0]['label'] == 'worker-release'
      and records[0]['main'] is False
      and records[0]['thread'] != 'MainThread')
check('the catch carries a stack to name the chain',
      bool(records and records[0]['stack']))
print('fintrace record: %s on %s' % (records[0]['label'],
                                     records[0]['thread']))

# --- 3. the engine's default delivery is the main thread ---------------------

fintrace.reset()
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

# --- 4. the live cook's default delivery is the main thread ------------------

fintrace.reset()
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
