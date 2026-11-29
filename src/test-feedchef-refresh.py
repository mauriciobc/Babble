#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A refresh of a recipe's page in place: the list, the scroll, the cursor and
the session stay; the new posts are merged on one rescoring (at the top at
once, scrolled down behind the pill); the pull spinner waits for the answer;
a failure, a refused merge and a rate limit are toasts; the cases that cook
again (empty list, error page, running experiment, a gap); a refresh asked
for during a load or a cache restore; the states that must never stay set;
and a time window's emissions, which re-base a refresh instead of spoiling
it. Exits 77 (skip) without a display."""
import os
import sys

# Never the user's real dconf, data or state.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(srcdir)),
                                'bench'))
sys.path.insert(0, srcdir)

from src.testkit.feedchefkit import (  # noqa: E402
    Client, bootstrap, check, failures, pump, pump_until)

_TMP = bootstrap('babble-feedchef-peek-review-')

from datetime import timedelta  # noqa: E402

from gi.repository import Adw, Gtk  # noqa: E402

from feedchefaudit import fuzz  # noqa: E402
from src import (appsettings, feedback, sysstate)
from src.testkit import peekkit  # noqa: E402
from src.testkit.peekkit import FakeMonitor, status  # noqa: E402
from src.feedchef.rescoring import RescoreResult as RR  # noqa: E402
from src.feedchef import storage as storagemod  # noqa: E402
from src.feedchef import kitchen as kitchenmod  # noqa: E402
from src.feedchef.recipe import Modifier  # noqa: E402

cap_recipe = fuzz.default_recipe('caps')
cap_recipe.kitchen.modifiers = [Modifier(
    type='diversity', max_per_cluster=1, diversity_dimensions=['author'])]


def post(sid, author, fav=1, minutes=30):
    return {'id': sid, 'created_at': (
        fuzz.NOW - timedelta(minutes=minutes)).isoformat(),
        'content': '<p>a plain note about the weather today</p>',
        'spoiler_text': '', 'sensitive': False, 'language': 'en',
        'favourites_count': fav, 'reblogs_count': 0, 'replies_count': 0,
        'account': {'id': author}, 'tags': [], 'media_attachments': []}


Adw.init()
storagemod.set_root(os.path.join(_TMP, 'recipes'))
feedback.show_toast = lambda *_args, **_kwargs: None
monitor = FakeMonitor()
sysstate._monitor = monitor
settings = appsettings.settings()
account = {'id': '1', 'acct': 'me', 'instance': 'https://example.org'}
client = Client()
window = Gtk.Window(default_width=900, default_height=700)
window.present()


def make_page(first_posts=6):
    return peekkit.make_page(window, account, client, first_posts)



settings.set_boolean('feed-chef-enabled', True)

# --- a refresh in place: the list stays, the merge is ranked --------------

toasts = []
feedback.show_toast = lambda _w, text, **_k: toasts.append(text)


def fresh_page(first_posts=6):
    page, engine, view = make_page(first_posts)
    page.source._cursor = '00001'
    return page, engine, view


def watch(page):
    """What a refresh must never do: remove a row, show another page of
    the stack."""
    seen = {'removed': 0, 'stack': []}
    page.model.connect('items-changed', lambda _m, _p, removed, _a: seen
                       .__setitem__('removed', seen['removed'] + removed))
    page.stack.connect('notify::visible-child-name', lambda stack, _p: seen[
        'stack'].append(stack.get_visible_child_name()))
    return seen


page, engine, view = fresh_page()
source = page.source
seen = watch(page)
rows = [page.model.get_item(i) for i in range(6)]
cook_id, cursor, counts = (source._cook_id, source.cursor,
                           dict(source._author_counts))
new_counts = dict(counts, user100=1)
engine.peek_queue = [([status(100)], {'00100': 0.5}, new_counts, {
    'rescored': RR({'00001': 0.9, '00002': 0.8, '00003': 0.7, '00004': 0.6,
                  '00005': 0.2, '00006': 0.1, '00100': 0.5}, None,
                 ['00001']),
    'fresh_counts': {'00004': {'favourites_count': 9}}})]
page.pull_refresh()
check('refresh: the pull spinner stays while the merge is out',
      page.refresh_revealer.get_reveal_child()
      and page.refresh_spinner.get_spinning() and page.refresh_ctl.pending
      and not page.model.loading)
pump_until(lambda: not page.refresh_ctl.pending)
check('refresh: the merge ranked the new post with the ones on screen',
      [page.model.get_item(i).status_id for i in range(7)]
      == ['00001', '00002', '00003', '00004', '00100', '00005', '00006'])
check('refresh: the spinner stops when the merge lands',
      not page.refresh_revealer.get_reveal_child()
      and not page.refresh_spinner.get_spinning())
check('refresh: at the top the merge leaves the scroll at the top',
      page._scrolled.get_vadjustment().get_value() == 0.0)
check('refresh: never a clear, never the loading page',
      seen['removed'] == 0 and 'loading' not in seen['stack']
      and page.stack.get_visible_child_name() == 'list')
final = {page.model.get_item(i).status_id: page.model.get_item(i)
         for i in range(7)}
check('refresh: every row that was there is the same StatusItem',
      all(final[r.status_id] is r for r in rows))
check('refresh: the cursor and the cook are the session\'s, the counts '
      'continue it', source.cursor == cursor and source._cook_id == cook_id
      and source._author_counts == kitchenmod.tally_authors(
          [row.raw for row in final.values()]))
check('refresh: the head was asked with fresh counts, the peek asks for them',
      engine.peeks[-1]['fetch_counts'] is True
      and len(engine.peeks[-1]['head']) == 6)
check('refresh: the counts on screen are the fresh ones',
      rows[3].status['favourites_count'] == 9)
check('refresh: the Popular badge follows the rescoring',
      source.fire_ids == {'00001'})
check('refresh: the merge is a page of the cook with its record',
      source.cook_audits()[-1]['outcome']['status'] == 'shown')

# Scrolled down: held behind the pill, the reader keeps their place.
page, engine, view = fresh_page(20)
source = page.source
adjustment = page._scrolled.get_vadjustment()
adjustment.set_value(200.0)
pump()
engine.peek_queue = [([status(100), status(101)], {'00100': 0.5,
                                                   '00101': 0.4},
                      {'user100': 1, 'user101': 1})]
page.refresh()
pump_until(lambda: not page.refresh_ctl.pending)
check('refresh: scrolled down, the new posts wait behind the pill, '
      'counting every one', page.model.get_n_items() == 20
      and page.new_posts_revealer.get_reveal_child()
      and page.new_pill.get_label() == '2 New Posts'
      and abs(adjustment.get_value() - 200.0) < 1)
check('refresh: the held peek is the merge the pill takes',
      source.peeked is not None
      and source.peeked.request.survives_window)
page._on_new_pill_clicked(None)
check('refresh: the pill puts them in', page.model.get_n_items() == 22)

# A rerank that brings nothing new, at the top: same rows, new order.
page, engine, view = fresh_page()
source = page.source
rows = [page.model.get_item(i) for i in range(6)]
audits = len(source.cook_audits())
engine.peek_queue = [([], {}, dict(source._author_counts), {
    'rescored': RR({'00001': 0.1, '00002': 0.2, '00003': 0.3, '00004': 0.4,
                  '00005': 0.5, '00006': 0.9}, None, [])})]
page.refresh()
pump_until(lambda: not page.refresh_ctl.pending)
check('refresh: nothing new, the top is ranked again by the fresh scores',
      [page.model.get_item(i).status_id for i in range(6)]
      == ['00006', '00005', '00004', '00003', '00002', '00001']
      and all(r in [page.model.get_item(i) for i in range(6)]
              for r in rows))
check('refresh: a rerank leaves no audit record of a merge, and the '
      'peek page is discarded', len(source.cook_audits()) == audits
      and engine.loggers[-1].log
      and ('discard', 'fake-engine_0') in engine.loggers[-1].log)

# The list changed under the peek (a post on screen it did not rescore):
# asked again once, and only once.
unscored = {'rescored': RR({'00100': 0.5}, None, [])}


def covering(page, *new):
    """A rescoring that scored every post on screen and the new ones."""
    scores = {page.model.get_item(i).status_id: 0.1
              for i in range(page.model.get_n_items())}
    scores.update({sid: 0.5 for sid in new})
    return {'rescored': RR(scores, None, [])}


page, engine, view = fresh_page()
source = page.source
source.scores.clear()
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1},
                      unscored),
                     ([status(101)], {'00101': 0.5}, {'user101': 1},
                      covering(page, '00101'))]
page.refresh()
pump_until(lambda: not page.refresh_ctl.pending)
check('refresh: a list that changed under the peek asks again, once',
      len(engine.peeks) == 2 and '00101' in [
          page.model.get_item(i).status_id
          for i in range(page.model.get_n_items())])
page, engine, view = fresh_page()
source = page.source
source.scores.clear()
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1},
                      unscored),
                     ([status(101)], {'00101': 0.5}, {'user101': 1},
                      {'rescored': RR({'00101': 0.5}, None, [])})]
toasts.clear()
page.refresh()
pump_until(lambda: not page.refresh_ctl.pending)
pump(10)
check('refresh: and not a third time (the spinner ends)',
      len(engine.peeks) == 2 and page.model.get_n_items() == 6
      and not page.refresh_spinner.get_spinning())
check('refresh: a refresh the list changed under twice says it could not '
      'be done', toasts == ['Could not refresh this recipe'])

# It supersedes a timer peek in flight.
page, engine, view = fresh_page()
source = page.source
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1}),
                     ([status(101)], {'00101': 0.5}, {'user101': 1})]
page._on_auto_refresh()
page.refresh()
pump_until(lambda: not page.refresh_ctl.pending)
pump(10)
ids_now = [page.model.get_item(i).status_id
           for i in range(page.model.get_n_items())]
check('refresh: the engine is told to stop the peek it supersedes',
      engine.peek_cancels == 1)
check('refresh: it supersedes a timer peek in flight (that one is '
      'discarded, this one merged)', len(engine.peeks) == 2
      and '00101' in ids_now and '00100' not in ids_now
      and ('discard', 'fake-engine_0') in engine.loggers[0].log)

# A failure with posts on screen is a toast, not the error page.
page, engine, view = fresh_page()
engine.peek_error = RuntimeError('network down')
toasts.clear()
page.pull_refresh()
pump_until(lambda: not page.refresh_ctl.pending)
check('refresh: a failure with posts on screen is a toast, the list stays',
      toasts == ['Could not refresh this recipe']
      and page.stack.get_visible_child_name() == 'list'
      and page.model.get_n_items() == 6
      and not page.refresh_spinner.get_spinning())

# Cook afresh: the gap, a running experiment.
page, engine, view = fresh_page()
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1}, {
    'gap': True})]
engine.queue = [([status(200)], False, None, {'00200': 0.5},
                 {'user200': 1})]
calls = len(engine.calls)
page.refresh()
pump_until(lambda: [page.model.get_item(i).status_id
                    for i in range(page.model.get_n_items())] == ['00200'])
check('refresh: page one that reaches no post on screen is a gap, and the '
      'list is cooked again', len(engine.calls) == calls + 1
      and page.model.get_n_items() == 1)
page, engine, view = fresh_page()
page.experiment.running = lambda: True
engine.queue = [([status(300)], False, None, {'00300': 0.5},
                 {'user300': 1})]
calls = len(engine.calls)
page.refresh()
pump_until(lambda: page.model.get_n_items() == 1)
check('refresh: with an experiment running each refresh is a cook (a '
      'trial)', len(engine.calls) == calls + 1 and not engine.peeks)

# Rate limited: a toast, no work.
page, engine, view = fresh_page()
client.rate_limited = lambda: True
toasts.clear()
page.pull_refresh()
check('refresh: rate limited, it says so and does nothing',
      toasts == ['Try again later'] and not engine.peeks
      and not page.refresh_spinner.get_spinning()
      and len(engine.calls) == 1)
del client.rate_limited

# A load is out: one refresh when it lands.
page, engine, view = fresh_page()
page._loading_older = True
engine.peek_queue = [([status(400)], {'00400': 0.5}, {'user400': 1})]
page.refresh()
check('refresh: while an older page is out it waits (queued, no peek)',
      not engine.peeks and page.refresh_ctl.queued)
page._loading_older = False
page.refresh_ctl.load_ended()
pump_until(lambda: engine.peeks and not page.refresh_ctl.pending)
check('refresh: and runs when it lands', len(engine.peeks) == 1
      and '00400' in [page.model.get_item(i).status_id
                      for i in range(page.model.get_n_items())])

# --- the fix round: states that must never stay set ---------------------


def ids_of(page):
    return [page.model.get_item(i).status_id
            for i in range(page.model.get_n_items())]


# An older page starts while a refresh is out: the refresh is not lost, it
# runs when that page lands.
page, engine, view = fresh_page()
source = page.source
source._has_more = True
page.model.exhausted = False
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1}),
                     ([status(101)], {'00101': 0.5}, {'user101': 1})]
engine.queue = [([status(50)], False, '00050', {'00050': 0.1},
                 {'user50': 1})]
page.pull_refresh()
page.load_older()
pump_until(lambda: not page.refresh_ctl.pending
           and not page.refresh_ctl.queued and '00101' in ids_of(page)
           and '00050' in ids_of(page))
pump(10)
check('E1: an older page that starts while a refresh is out does not leave '
      'it pending', not page.refresh_ctl.pending
      and not page.refresh_spinner.get_spinning())
check('E1: the refresh runs once that page has landed',
      len(engine.peeks) == 2 and '00101' in ids_of(page)
      and '00050' in ids_of(page))
engine.peek_queue = [([status(102)], {'00102': 0.5}, {'user102': 1})]
page.refresh()
pump_until(lambda: '00102' in ids_of(page))
check('E1: and later refreshes still work', '00102' in ids_of(page))

# A refresh asked for while the cache restore is out runs when it ends.
page, engine, view = fresh_page()
page.cache._restore_generation = page.cache._generation
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1})]
page.refresh()
check('I1: a refresh asked for during a restore waits',
      page.refresh_ctl.queued and not engine.peeks)
page.cache._on_restored(None, None)
pump_until(lambda: '00100' in ids_of(page))
check('I1: the end of the restore runs it', '00100' in ids_of(page)
      and not page.refresh_ctl.pending)

# An empty page one, or one the recipe cut, is not a gap: the list stays.
page, engine, view = fresh_page()
engine.peek_queue = [([], {}, dict(page.source._author_counts))]
calls = len(engine.calls)
page.refresh()
pump_until(lambda: not page.refresh_ctl.pending)
check('I4: an empty page one rebuilds nothing (no gap)',
      len(engine.calls) == calls and page.model.get_n_items() == 6
      and page.stack.get_visible_child_name() == 'list')

# A timer tick leaves a held refresh alone.
page, engine, view = fresh_page(20)
source = page.source
adjustment = page._scrolled.get_vadjustment()
adjustment.set_value(200.0)
pump()
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1}),
                     ([status(101)], {'00101': 0.5}, {'user101': 1})]
page.refresh()
pump_until(lambda: not page.refresh_ctl.pending)
page._on_auto_refresh()
pump(10)
check('E2: a timer tick does not replace a held refresh',
      len(engine.peeks) == 1 and source.peeked is not None
      and source.peeked.request.owner is not None
      and source.peeked.order == ['00100'])

# The pill honours what the merge says: the list changed under the held
# peek, so the refresh is asked again.
page, engine, view = fresh_page(20)
source = page.source
adjustment = page._scrolled.get_vadjustment()
adjustment.set_value(200.0)
pump()
source.scores.clear()
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1}, {
    'rescored': RR({'00100': 0.5}, None, [])}),
    ([status(101)], {'00101': 0.5}, {'user101': 1}, covering(page, '00101'))]
page.refresh()
pump_until(lambda: not page.refresh_ctl.pending)
page._on_new_pill_clicked(None)
pump_until(lambda: '00101' in ids_of(page))
check('N2: a pill click on a merge that must be asked again asks again',
      len(engine.peeks) == 2 and '00101' in ids_of(page)
      and not page.new_posts_revealer.get_reveal_child()
      and not page.refresh_ctl.pending)

# A merge that is refused changes nothing on screen.
page, engine, view = fresh_page()
source = page.source
rows = [page.model.get_item(i) for i in range(6)]
changed = []
for row in rows:
    row.connect('changed', lambda r: changed.append(r.status_id))
likes = [row.status.get('favourites_count') for row in rows]
fire_before, scores_before = set(source.fire_ids), source.scores.entries()
toasts.clear()
# The new post has no score in the rescoring, which the check refuses.
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1}, {
    'rescored': RR({'00001': 0.9, '00002': 0.8, '00003': 0.7, '00004': 0.6,
                  '00005': 0.2, '00006': 0.1}, None, ['00001']),
    'fresh_counts': {'00004': {'favourites_count': 9}}})]
page.refresh()
pump_until(lambda: not page.refresh_ctl.pending)
check('R2: a refused merge at the top ends the spinner and says so',
      toasts == ['Could not refresh this recipe']
      and not page.refresh_spinner.get_spinning()
      and not page.refresh_ctl.pending)
check('N7: a refused merge changes nothing: counts, badges, cache, rows',
      ids_of(page) == ['00001', '00002', '00003', '00004', '00005',
                       '00006']
      and [row.status.get('favourites_count') for row in rows] == likes
      and source.fire_ids == fire_before and changed == []
      and source.scores.entries() == scores_before
      and '00100' not in source.scores)

# The Popular badge flips through the real rescoring: the fire ids are what
# kitchen.rescore says of the posts on screen and the new one.
page, engine, view = fresh_page(12)
source = page.source
rows = [page.model.get_item(i) for i in range(12)]
for number, row in enumerate(rows):
    # The post at the bottom turned out the most liked; the rest are flat.
    row.status['favourites_count'] = 500 if number == 11 else 1
newcomer = dict(status(100), favourites_count=1)
raws = [row.raw for row in rows]
real = kitchenmod.rescore([*raws, newcomer], page.recipe)
check('badge: the rescoring itself names the most engaging post',
      real[2] and '00012' in real[2])
flips = []
rows[11].connect('changed', lambda r: flips.append(r.status_id))
engine.peek_queue = [([newcomer], {'00100': 0.1}, {'user100': 1}, {
    'rescored': RR(*real)})]
page.refresh()
pump_until(lambda: not page.refresh_ctl.pending)
check('badge: the page took the fire ids of that rescoring, and the row '
      'that flipped was told', source.fire_ids == set(real[2])
      and flips == ['00012'])

# A snapshot written before the list stopped keeping the ids a refresh put
# on top still restores, and is written without them.
page, engine, view = fresh_page()
state = page.source.snapshot_state()
state['merged_peek_ids'] = ['00001']
page.source.restore_state(state)
check('snapshot: an old one that carries merged_peek_ids restores, and '
      'the key is not written again',
      'merged_peek_ids' not in page.source.snapshot_state()
      and page.source.cursor == state['cursor'])

# --- a time window emission and a refresh --------------------------------

from src.feedchef.engine import FeedResult  # noqa: E402


def emit(page, posts, scores=None):
    """A window emission as the source receives it."""
    source = page.source
    token = source._window_token = object()
    source._on_window_page(token, FeedResult(
        items=posts, next_page_max_id=None, has_more=False,
        score_map=scores or {p['id']: 0.4 for p in posts},
        scope_oldest_id='00001', kitchen_meta={}), 3)


# A refresh held behind the pill survives an emission and merges after it,
# with the session counts of the rows on screen.
page, engine, view = fresh_page(20)
source = page.source
adjustment = page._scrolled.get_vadjustment()
adjustment.set_value(200.0)
pump()
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1},
                      covering(page, '00100'))]
toasts.clear()
page.refresh()
pump_until(lambda: not page.refresh_ctl.pending)
emit(page, [status(300)])
check('R1: a held refresh survives a window emission',
      source.peeked is not None and page.has_window_pending)
page._on_new_pill_clicked(None)
pump(10)
rows_now = [page.model.get_item(i) for i in range(page.model.get_n_items())]
check('R1: it merges after the emission, with both on screen',
      '00100' in ids_of(page) and '00300' in ids_of(page)
      and page.model.get_n_items() == 22)
check('R1: the session counts are those of the rows on screen',
      source._author_counts == kitchenmod.tally_authors(
          [row.raw for row in rows_now]))
check('R1: the post the emission brought has the score its own cook gave '
      'it, so the merge needed no second peek',
      toasts == [] and len(engine.peeks) == 1)

# The pill counts what is still unseen: an emission that brought the very
# posts a held refresh found takes the pill away.
page, engine, view = fresh_page(20)
source = page.source
adjustment = page._scrolled.get_vadjustment()
adjustment.set_value(200.0)
pump()
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1})]
page.refresh()
pump_until(lambda: not page.refresh_ctl.pending)
check('pill: a held refresh shows it', source.peeked is not None
      and page.new_posts_revealer.get_reveal_child())
emit(page, [status(100)])
adjustment.set_value(0.0)
pump_until(lambda: not page.has_window_pending)
pump(10)
check('pill: the emission that brought those posts takes the held refresh '
      'and its pill away', source.peeked is None
      and not page.new_posts_revealer.get_reveal_child())

# A refresh in flight when the emission lands is not spoilt by it.
page, engine, view = fresh_page()
source = page.source
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1})]
toasts.clear()
page.refresh()
emit(page, [status(300)])
pump_until(lambda: not page.refresh_ctl.pending)
pump(10)
check('R1: a refresh in flight when an emission lands still merges, no '
      'toast, no second peek', '00100' in ids_of(page)
      and '00300' in ids_of(page) and toasts == []
      and len(engine.peeks) == 1)

# The timer's peek keeps today's rule: an emission makes it stale.
page, engine, view = fresh_page()
source = page.source
engine.peek_queue = [([status(100)], {'00100': 0.5}, {'user100': 1}),
                     ([status(101)], {'00101': 0.5}, {'user101': 1})]
page._on_auto_refresh()
pump_until(lambda: source.peeked is not None)
emit(page, [status(300)])
check('R1: a held timer peek is dropped by an emission',
      source.peeked is None)
page._on_auto_refresh()
emit(page, [status(301)])
pump(20)
check('R1: and one in flight lands stale and is dropped',
      source.peeked is None)

# An empty emission supersedes a held one and judges the empty page again.
page, engine, view = fresh_page(20)
adjustment = page._scrolled.get_vadjustment()
adjustment.set_value(200.0)
pump()
page._on_window_emission([status(91)])
check('R5: an emission is held behind the pill',
      page.has_window_pending and page.new_posts_revealer.get_reveal_child())
judged = []
original_sync = page._sync_empty
page._sync_empty = lambda: (judged.append(1), original_sync())[1]
page._on_window_emission([])
check('R5: an empty emission supersedes the held one, the pill goes and '
      'the empty page is judged again', not page.has_window_pending
      and not page.new_posts_revealer.get_reveal_child()
      and judged == [1] and page.model.get_n_items() == 20)
del page._sync_empty

print()
print('%d failure(s)' % len(failures) if failures else 'all passed')
sys.exit(1 if failures else 0)
