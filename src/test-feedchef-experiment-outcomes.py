#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# ruff: noqa: F403, F405
"""What the reader is told about an A/B experiment (the gate is on): one
message for each way it ends (kept, not better, inconclusive, expired, an
earlier version's), held until the page has a window, the banner between
the last trial and the verdict, and the per-arm figures of the Kitchen
Report (computed on the worker). Exits 77 (skip) without a display."""

import os
import sys
import time

# Never the user's real dconf, data or state.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(srcdir)),
                                'bench'))
sys.path.insert(0, srcdir)

from src.testkit.feedchefkit import bootstrap, finish

bootstrap('babble-feedchef-outcomes-')

from feedchefaudit.uikit import *

KEPT = 'Change kept: you reacted clearly more to the posts it showed'
NOT_BETTER = 'Change not kept: you didn’t react to its posts more'
INCONCLUSIVE = ('Change not kept: too few favorites, boosts or bookmarks '
                'to tell')
EXPIRED = ('Experiment ended: it couldn’t finish within a week. Your '
           'recipe is unchanged.')
UPGRADE = ('An experiment from an earlier version of Babble was stopped. '
           'Your recipe is unchanged.')
FINISHING = 'Experiment finishing: waiting for your last reactions'
ALL = (KEPT, NOT_BETTER, INCONCLUSIVE, EXPIRED, UPGRADE)

check('the gate is on by default', optimizer.PROPOSALS_ENABLED is True)

history.analyze = watch('analyze', stub_analyze)
THREADS['figures'] = []
optimizer.figures = watch('figures', optimizer.figures)
RUN = [0]


def told():
    return [t.text for t in TOASTS if t.text in ALL]


def run_state(recipe, done=20, last_ago=3600, started_ago=7200):
    """A running experiment with *done* trials in its log, the last one
    *last_ago* seconds ago, six new posts per cook."""
    RUN[0] += 1
    now = time.time()
    state = optimizer.accept(optimizer.propose(
        recipe, advice.recommend(recipe, SYN)), now - started_ago)
    for n in range(done):
        arm = 'AB'[n % 2]
        at = now - last_ago - (done - 1 - n) * 60
        posts = tuple('r%d-%d-%d' % (RUN[0], n, i) for i in range(6))
        state = optimizer.record_result(
            state, {'id': arm, 'seed': state['seed'], 'n': n},
            optimizer.Sample(optimizer.COUNTED, arm, 'cook%d' % n, at, posts),
            now)
    return state


def react(state, arm, count):
    """The reader favourites *count* of the posts *arm* showed."""
    posts = [(row['at'], post) for row in state['log']
             if row['arm'] == arm for post in row['exposed']]
    for at, post in posts[:count]:
        logmod.journal_action(ACCOUNT_KEY, {
            'epoch': at + 5, 'post_id': post, 'action': 'favourite',
            'recipe_id': 'opt-1'})


def seed(state):
    reset()
    storage.save_recipe(make_recipe())
    found = storage.get_recipe_by_id('opt-1')
    storage.save_optimizer('opt-1', state, require_recipe=True)
    del CALLS[:]
    return found


def open_with(state):
    found = seed(state)
    return open_page(found)


def ended(page):
    pump_until(lambda: optimizer.phase(page.experiment.opt_state)
               != optimizer.RUNNING)
    settle()
    pump(10)


def base_state(**kwargs):
    return run_state(make_recipe(), **kwargs)


# --- 1. one message for each outcome, once --------------------------------------

state = base_state()
react(state, 'B', 8)
page = open_with(state)
ended(page)
check('kept: its own message, with Undo, once',
      optimizer.phase(page.experiment.opt_state) == optimizer.KEPT
      and told() == [KEPT]
      and [t for t in TOASTS if t.text == KEPT][0].undo is not None)
page = None

state = base_state()
react(state, 'A', 8)
page = open_with(state)
ended(page)
check('not better: its own message, once',
      optimizer.phase(page.experiment.opt_state) == optimizer.REVERTED
      and page.experiment.opt_state['outcome'] == 'not better'
      and told() == [NOT_BETTER])
page = None

state = base_state()
react(state, 'B', 2)
page = open_with(state)
ended(page)
check('inconclusive: its own message, once',
      page.experiment.opt_state['outcome'] == 'inconclusive'
      and told() == [INCONCLUSIVE])
page = None

state = base_state(done=3, started_ago=8 * 24 * 3600, last_ago=60)
page = open_with(state)
ended(page)
check('expired: its own message, once, and no "recipe was changed" one',
      page.experiment.opt_state['outcome'] == 'expired'
      and told() == [EXPIRED]
      and not any('ended because' in t.text for t in TOASTS))
page = None

# An experiment of the earlier measure: stopped, told once per sidecar.
old = {**base_state(done=0), 'v': 2,
       'arms': {'A': {'n': 0, 'wins': 0}, 'B': {'n': 0, 'wins': 0}},
       'result': None}
page = open_with(old)
pump(10)
check('upgrade: its own message on the first open',
      page.experiment.opt_state['outcome'] == 'upgrade'
      and told() == [UPGRADE])
page = None
window.set_child(None)
pump(5)
found = storage.get_recipe_by_id('opt-1')
page = open_page(found)
pump(10)
check('upgrade: not said again when the same recipe is opened again',
      told() == [UPGRADE]
      and storage.load_optimizer('opt-1')['outcome'] == 'upgrade')
page = None

# --- 2. a verdict while the page has no window ------------------------------------

state = base_state()
react(state, 'B', 8)
found = seed(state)
BRAIN['fn'] = lambda recipe, variant, max_id, peek: make_record(
    len(CALLS), 'real', variant)
loose = feedchefpages.FeedChefTimelinePage(Client(), account, found)
pump_until(lambda: loose.model.get_n_items() > 0
           and optimizer.phase(loose.experiment.opt_state)
           != optimizer.RUNNING)
settle()
pump(10)
check('no window: the verdict is made and nothing is shown yet',
      optimizer.phase(loose.experiment.opt_state) == optimizer.KEPT
      and not told())
window.set_child(loose)
pump_until(lambda: told())
pump(10)
check('no window: shown on the first map, once',
      told() == [KEPT])
window.set_child(None)
pump(5)
window.set_child(loose)
pump(10)
check('no window: not shown again when the page is mapped again',
      told() == [KEPT])
ref = loose.weak_ref()
window.set_child(None)
loose = None
del TOASTS[:]   # a recorded toast names its page
check('no window: the page (and the map handler) do not keep it alive',
      freed(ref))

# --- 3. the banner between the last trial and the verdict -------------------------

state = base_state(last_ago=60)
page = open_with(state)
banner = page.experiment.experiment_banner
check('finishing: the budget spent, the verdict waiting for the window: '
      'the banner says so',
      optimizer.phase(page.experiment.opt_state) == optimizer.RUNNING
      and banner.get_revealed() and banner.get_title() == FINISHING)
page = banner = None

state = base_state(done=4, last_ago=60)
page = open_with(state)
check('finishing: a budget not spent still counts the trials',
      page.experiment.experiment_banner.get_title().startswith(
          'Experiment running ('))
page = None

# --- 4. the Kitchen Report's per-arm figures --------------------------------------


def report_rows(page):
    page.report_button.emit('clicked')
    pump_until(lambda: dialogs(feedchefexplain.KitchenReportDialog))
    dialog = dialogs(feedchefexplain.KitchenReportDialog)[-1]
    pump_until(lambda: find(dialog, Adw.ActionRow,
                            lambda r: r.get_title() == 'Your Recipe'), 8)
    settle()
    return dialog, {r.get_title(): r.get_subtitle()
                    for r in find(dialog, Adw.ActionRow)}


def words(arm):
    n, m = arm['actions'], arm['exposed']
    return 'Reacted to %d post%s of %d new post%s' % (
        n, '' if n == 1 else 's', m, '' if m == 1 else 's')


state = base_state(done=6, last_ago=60)
react(state, 'A', 1)
react(state, 'B', 3)
page = open_with(state)
pump_until(lambda: optimizer.done(page.experiment.opt_state) >= 6)
settle()
del THREADS['figures'][:]
dialog, rows = report_rows(page)
mine = optimizer.figures(
    page.experiment.opt_state, logmod.read_actions(ACCOUNT_KEY))
del THREADS['figures'][-1:]
check('report: a running experiment shows both arms\' reacted posts '
      'and new posts (%s)' % rows,
      rows.get('Your Recipe') == words(mine['A'])
      and rows.get('With the Change') == words(mine['B'])
      and mine['A']['actions'] == 1 and mine['B']['actions'] == 3)
check('report: the figures were computed on the worker, never the main '
      'thread',
      THREADS['figures'] and all(t is not MAIN for t in THREADS['figures']))
check('report: no p value or statistics are shown',
      not any(w in ' '.join(filter(None, rows.values())).lower()
              for w in ('p value', 'p-value', 'significan')))
dialog.force_close()
pump(5)
page = None

state = base_state()
react(state, 'A', 1)
react(state, 'B', 8)
page = open_with(state)
ended(page)
result = page.experiment.opt_state['result']
dialog, rows = report_rows(page)
check('report: a finished experiment shows both arms and the outcome in '
      'plain words (%s)' % rows,
      rows.get('Your Recipe') == words(result['A'])
      and rows.get('With the Change') == words(result['B'])
      and result['B']['actions'] == 8 and result['A']['actions'] == 1
      and any(KEPT == value for value in rows.values()))
dialog.force_close()
pump(5)
page = None

history.analyze = real_analyze
for _name, _value in list(globals().items()):
    if _value is not window and _value is not TOASTS and (
            isinstance(_value, Gtk.Widget) or hasattr(_value, 'widget')
            or isinstance(_value, list)
            and any(hasattr(item, 'widget') for item in _value)):
        globals()[_name] = None
del TOASTS[:]
window.set_child(None)
window.destroy()
pump()
finish(summary=True)
