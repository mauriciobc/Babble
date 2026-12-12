#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# ruff: noqa: F403, F405
"""The kill switch: the gate ``optimizer.PROPOSALS_ENABLED`` is on in the
app, and these cases force it off. Then the report offers no experiment,
``propose_experiment`` asks nothing, a stored running experiment ends as
aborted on the next cook with one toast and the reader's recipe, and a
kept one still restores through ``stop_experiment``. With the gate forced
on again the offer is back. Exits 77 (skip) without a display."""

import os
import sys

# Never the user's real dconf, data or state.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(srcdir)),
                                'bench'))
sys.path.insert(0, srcdir)

from src.testkit.feedchefkit import bootstrap, finish

bootstrap('babble-feedchef-paused-')

from feedchefaudit.uikit import *

PAUSED = ('Experiments are paused while Babble improves how it measures '
          'them. Your recipe is unchanged.')

history.analyze = watch('analyze', stub_analyze)


def fresh_page():
    reset()
    storage.save_recipe(make_recipe())
    found = storage.get_recipe_by_id('opt-1')
    storage.save_optimizer('opt-1', None)
    del CALLS[:]
    return open_page(found), stored(found)


def open_report(page):
    page.report_button.emit('clicked')
    pump_until(lambda: dialogs(feedchefexplain.KitchenReportDialog))
    dialog = dialogs(feedchefexplain.KitchenReportDialog)[-1]
    pump_until(lambda: find(dialog, Gtk.Label,
                            lambda w: w.get_label() == 'No Suggestions'
                            or w.get_label() == 'Suggestions'))
    settle()
    return dialog


def offers(dialog):
    return find(dialog, Gtk.Button, lambda b: b.get_label() == 'Try…') \
        or find(dialog, Gtk.Widget, lambda w: isinstance(w, Adw.ActionRow)
                and w.get_title() == 'Try a Change')


def alerts():
    return [a for top in Gtk.Window.list_toplevels()
            for a in descendants(top) if isinstance(a, Adw.AlertDialog)]


check('the gate is on by default; these cases switch it off',
      optimizer.PROPOSALS_ENABLED is True)
optimizer.PROPOSALS_ENABLED = False

# --- 1. no offer, no dialog ---------------------------------------------------

page, original = fresh_page()
dialog = open_report(page)
check('paused: the report has no Try a Change row and no Try button',
      not offers(dialog))
dialog.force_close()
pump(5)
page.experiment.propose_experiment(advice.recommend(page.recipe, SYN))
pump(10)
check('paused: propose_experiment asks nothing',
      page.experiment.proposal_alert is None and not alerts()
      and optimizer.phase(page.experiment.opt_state) == optimizer.OFF
      and not any('nothing to try' in t.text for t in TOASTS))
page = None

# --- 2. a stored running experiment ends on the next cook ----------------------

page, original = fresh_page()
running = optimizer.accept(optimizer.propose(
    page.recipe, advice.recommend(page.recipe, SYN)))
storage.save_optimizer('opt-1', running, require_recipe=True)
del CALLS[:], TOASTS[:]
page.refresh()
pump_until(lambda: CALLS)
pump_until(lambda: page.model.get_n_items() > 0)
settle()
check('running: the next cook saves it as aborted, plans no variant and '
      'leaves the recipe the reader\'s own',
      optimizer.phase(page.experiment.opt_state) == optimizer.ABORTED
      and storage.load_optimizer('opt-1')['phase'] == 'aborted'
      and all(c.variant is None for c in CALLS)
      and stored(page.recipe) == original
      and stored(storage.get_recipe_by_id('opt-1')) == original)
check('running: the reader is told once, and no banner shows',
      [t.text for t in TOASTS].count(PAUSED) == 1
      and not page.experiment.experiment_banner.get_revealed())
page.refresh()
pump_until(lambda: len(CALLS) > 1)
settle()
check('running: a later cook says nothing more and still has no variant',
      [t.text for t in TOASTS].count(PAUSED) == 1
      and all(c.variant is None for c in CALLS))
page = None

# --- 3. a kept experiment can still be undone ----------------------------------

reset()
base = make_recipe()
kept = {**optimizer.accept(optimizer.propose(
    base, advice.recommend(base, SYN))), 'phase': optimizer.KEPT}
changed = optimizer.result_recipe(kept, base)
storage.save_recipe(changed)
storage.save_optimizer('opt-1', kept, require_recipe=True)
del CALLS[:]
page = open_page(storage.get_recipe_by_id('opt-1'))
check('kept: the stored kept experiment loads, and the recipe is the '
      'changed one',
      optimizer.phase(page.experiment.opt_state) == optimizer.KEPT
      and stored(page.recipe) != stored(base))
page.experiment.stop_experiment()
pump(10)
settle()
check('kept: stopping it restores the reader\'s earlier recipe',
      stored(page.recipe) == stored(base)
      and stored(storage.get_recipe_by_id('opt-1')) == stored(base)
      and optimizer.phase(page.experiment.opt_state) == optimizer.OFF
      and TOASTS[-1].text == 'Experiment stopped; change undone')
page = None

# --- 4. forced on, the offer is back -------------------------------------------

optimizer.PROPOSALS_ENABLED = True
try:
    page, original = fresh_page()
    dialog = open_report(page)
    check('forced on: the report offers a change', offers(dialog))
    dialog.force_close()
    pump(5)
    page.experiment.propose_experiment(advice.recommend(page.recipe, SYN))
    pump(10)
    check('forced on: propose_experiment asks',
          page.experiment.proposal_alert is not None)
    page.experiment.proposal_alert.force_close()
    page = None
finally:
    optimizer.PROPOSALS_ENABLED = False

history.analyze = real_analyze
finish(summary=True)
