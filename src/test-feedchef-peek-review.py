#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Smart New Posts, the review round: the cache never evicts the scores of
posts in the list, a window with an unscored post is refused, a peek of
nothing new makes no pill, a recipe page covered by a pushed page does not
peek, the setting alone starts and stops the timer, boost grouping, the
model's head-only diff, and the logs of peeks (discarded when cancelled,
written from copies, a note when a shown peek was never marked). Exits 77
(skip) without a display."""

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

import copy  # noqa: E402
import threading  # noqa: E402
from datetime import timedelta  # noqa: E402

from gi.repository import Adw, Gtk  # noqa: E402

from feedchefaudit import evaluate as evalmod  # noqa: E402
from feedchefaudit import fuzz  # noqa: E402
from feedchefaudit.records import Loaded, expand, load  # noqa: E402
from src import (appsettings, feedback, feedchefpeek, sysstate)
from src.statusrun import StatusRunRow  # noqa: E402
from src.testkit import peekkit  # noqa: E402
from src.testkit.peekkit import FakeMonitor, status  # noqa: E402
from src.feedchef import smartmerge  # noqa: E402
from src.feedchef.rescoring import RescoreResult as RR  # noqa: E402
from src.feedchef import decisionlog as logmod  # noqa: E402
from src.feedchef import storage as storagemod  # noqa: E402
from src.feedchef.engine import FeedEngine  # noqa: E402
from src.feedchef import kitchen as kitchenmod  # noqa: E402
from src.feedchef.recipe import Modifier, default_recipe  # noqa: E402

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


# --- review round: eviction, scoreless windows, covered pages, ... --------

settings.set_boolean('feed-chef-enabled', True)

# QA1: three pages of 40 and a peek; the list's scores are never evicted.
recipe = default_recipe('Evict')
shown_ids = set()
cache = smartmerge.ScoreCache(keep=shown_ids.__contains__)
posts120 = [status(n) for n in range(1, 121)]
for index, item in enumerate(posts120):
    shown_ids.add(item['id'])
    cache.put(item['id'], 2.0 - index * 0.01)
check('evict: the scores of every post in the list are still cached (%d)'
      % len(cache), len(cache) == 120 and all(
          p['id'] in cache for p in posts120))
newcomer = status(500)
shown_ids.add('00500')
cache.put('00500', 5.0)
merged = smartmerge.merge_head(recipe, posts120, [newcomer], cache)
mids = [p['id'] for p in merged]
check('evict: the old top 50 keep their relative order after the merge',
      mids[:51] == ['00500'] + [p['id'] for p in posts120[:50]]
      and mids[51:] == [p['id'] for p in posts120[50:]])
stale = smartmerge.ScoreCache()
for index, item in enumerate(posts120):
    stale.put(item['id'], 2.0 - index * 0.01)
check('evict: a cache with no keep still forgets the oldest (the bug)',
      len(stale) == 100 and '00001' not in stale)
check('evict: ids no longer shown are evicted when the cache is full',
      (lambda c: ([c.put('x%d' % n, 1.0) for n in range(120)],
                  len(c) == 100 and 'x0' not in c)[1])(
          smartmerge.ScoreCache(keep=lambda sid: False)))
unscored = smartmerge.merge_violations(
    recipe, before=[p['id'] for p in posts120], inserted=['00500'],
    after=mids, peek_order=['00500'],
    statuses={p['id']: p for p in [*posts120, newcomer]}, cache=stale)
check('evict: a merge whose window has an unscored post is refused',
      'merge_unscored' in unscored)

# QA1 on the page: scores of three pages stay while a peek lands.
page, engine, view = make_page()
source = page.source
for number in range(7, 125):
    source.shown.add('%05d' % number)
    source.scores.put('%05d' % number, 0.01)
check('evict: the source keeps what the list shows past 100 entries',
      all(('%05d' % n) in source.scores for n in range(1, 125)))

# Pill: nothing visible has a score, so no pill.
source.scores.clear()
engine.peek_queue = [([status(70)], {'00070': 9.0}, {'user70': 1})]
page._on_auto_refresh()
pump_until(lambda: source.peeked is not None)
pump(10)
check('pill: with no visible post that has a score there is no pill',
      not page.new_posts_revealer.get_reveal_child())
source.refuse_peek()

# QA3: a peek of posts the list already has: no pill, the peek is dropped.
page, engine, view = make_page()
source = page.source
engine.peek_queue = [([status(1), status(2)], {'00001': 9.0, '00002': 9.0},
                      {'user1': 1})]
page._on_auto_refresh()
pump_until(lambda: engine.loggers and any(
    ('discard', 'fake-engine_0') in each.log for each in engine.loggers))
pump(10)
check('peek: posts the list already has make no pill and the peek is '
      'dropped', not page.new_posts_revealer.get_reveal_child()
      and source.peeked is None)

# The announcement says what the pill says.
announced = []
feedback.announce = lambda _widget, text: announced.append(text)
engine.peek_queue = [([status(80), status(81)],
                      {'00080': 0.99, '00081': 0.98}, {'user80': 1})]
page._on_auto_refresh()
pump_until(lambda: page.new_posts_revealer.get_reveal_child())
check('pill: the announcement is the label (%s)' % announced[-1:],
      announced and announced[-1] == page.new_pill.get_label()
      == '2 New Posts Worth Seeing')
check('pill: the count is of posts the list would take',
      page._pill_count == 2)
page._on_new_pill_clicked(None)

# The rows the list reports on screen.
rows = feedchefpeek._visible_rows(page.list_view)
check('rows: the shells under the list are found (%d)' % len(rows),
      rows and all(isinstance(r, StatusRunRow) for r in rows)
      and any(r.get_mapped() for r in rows))
check('rows: the viewport statistics read their posts',
      len(page.peek.visible_scores()) >= 1)

# QA4: a page pushed over the recipe covers it.
page, engine, view = make_page()
check('covered: the timer runs while the page is the visible one',
      page._auto_refresh_id != 0 and feedchefpeek.paused_by(page) == '')
other = Adw.NavigationPage(title='Other', child=Gtk.Label(label='other'))
view.push(other)
pump(20)
check('covered: a page pushed over it removes the timer (%s)'
      % feedchefpeek.paused_by(page), page._auto_refresh_id == 0)
page._on_auto_refresh()
check('covered: a tick while covered peeks at nothing', engine.peeks == [])
view.pop()
pump(20)
check('covered: popping brings the timer back', page._auto_refresh_id != 0)

# Nit 5: the setting alone starts and stops the timer.
settings.set_boolean('feed-chef-enabled', False)
check('setting: turning Feed Chef off removes the timer at once',
      page._auto_refresh_id == 0)
settings.set_boolean('feed-chef-enabled', True)
check('setting: turning it on while the page is visible starts it',
      page._auto_refresh_id != 0)

# TL1: boost grouping makes carousel rows; the merge must not raise.
page, engine, view = make_page()
page.model.group_boosts_enabled = True
boosted = []
for number in range(200, 212):
    post_ = status(number)
    if number % 3 == 0:
        post_['reblog'] = status(number + 1000)
    boosted.append(post_)
engine.peek_queue = [(boosted, {p['id']: 0.99 for p in boosted},
                      {'user200': 1})]
page._on_auto_refresh()
pump_until(lambda: page.new_posts_revealer.get_reveal_child()
           or page.source.peeked is not None)
pump(10)
held_before = page.source.peeked is not None
before_n = page.model.get_n_items()
try:
    page._on_new_pill_clicked(None)
    raised = ''
except Exception as error:  # the bug: KeyError from a carousel row
    raised = repr(error)
check('boosts: a peek with a boosts carousel does not raise (%s)' % raised,
      not raised)
check('boosts: a window with a carousel row (no score) is refused whole',
      held_before and page.model.get_n_items() == before_n
      and page.source.peeked is None)

# TL2: only the head window is diffed; the tail is never touched.
from src.timelinedata import TimelineModel  # noqa: E402
model = TimelineModel()
model.append_old([status(n) for n in range(1, 71)])
tail_before = [model.get_item(i) for i in range(50, 70)]
splices = []
model.connect('items-changed', lambda _m, pos, rem, add: splices.append(
    (pos, rem, add)))
fresh_ = model.unseen([status(900)])
model.merge_head(fresh_, lambda items: items[::-1], 50)
check('model: only the window is announced (%s)' % splices[:3],
      splices and all(pos + rem <= 50 for pos, rem, _a in splices))
check('model: the rows beyond the window are the same objects, in place',
      [model.get_item(i + 1) for i in range(50, 70)] == tail_before)

# Nit 6 / TL3 / TL4: the logs, with the real engine.
logmod.set_root(os.path.join(_TMP, 'logs-review'))
review_world = {'scope': [post('q1', 'b1', 4), post('q2', 'b2', 3)]}
engine = FeedEngine(
    account_key='h#1', self_account_id='me',
    fetch_scope=lambda max_id, count: list(review_world['scope']),
    fetch_trends=lambda: kitchenmod.ServerTrendContext(
        trending_hashtags={}, trending_status_ids=set()),
    fetch_following_page=lambda max_id: ([], None))
engine.clock = lambda: fuzz.NOW
review_first = engine.process_feed_sync(
    cap_recipe, count=40, cook_id='cr', page_index=0)
review_dir = os.path.join(_TMP, 'logs-review')
files_before = set(os.listdir(review_dir))
review_world['scope'] = [post('q3', 'b3', 9)]
cancelled = threading.Event()
engine.process_feed(
    cap_recipe, count=40, on_done=lambda r: None,
    on_error=lambda e: None, author_counts=review_first.author_counts,
    cook_id='cr', page_index=1001, peek=True, exclude=frozenset(),
    hide=lambda s: engine.cancel() or False)
engine.run_background(cancelled.set)
cancelled.wait(10)
check('discard: a peek cancelled while it cooks leaves no log or sidecar '
      '(%s)' % sorted(set(os.listdir(review_dir)) - files_before),
      set(os.listdir(review_dir)) == files_before)
engine.shutdown()
ran = threading.Event()
engine.run_background(ran.set)
check('discard: work for a shut-down engine still runs (a thread does it)',
      ran.wait(5))

review_world['scope'] = [post('q3', 'b3', 9), post('q4', 'b4', 8)]
engine2 = FeedEngine(
    account_key='h#1', self_account_id='me',
    fetch_scope=lambda max_id, count: list(review_world['scope']),
    fetch_trends=lambda: kitchenmod.ServerTrendContext(
        trending_hashtags={}, trending_status_ids=set()),
    fetch_following_page=lambda max_id: ([], None))
engine2.clock = lambda: fuzz.NOW
got = threading.Event()
box = {}
engine2.process_feed(
    cap_recipe, count=40, on_done=lambda r: (box.update(r=r), got.set()),
    on_error=lambda e: got.set(), author_counts=review_first.author_counts,
    cook_id='cr', page_index=1002, peek=True, exclude=frozenset())
got.wait(10)
res = box['r']
logger = res.logger
statuses_r = {p['id']: p for p in res.items}
cache_r = smartmerge.ScoreCache()
for sid, score in res.score_map.items():
    cache_r.put(sid, score)
merge_r = smartmerge.merge_record(
    cap_recipe, inserted=[p['id'] for p in res.items],
    after=[p['id'] for p in res.items], statuses=statuses_r, cache=cache_r)
check('logger: marked shown in memory without writing',
      logger.mark_shown(merge_r, write=False))
write = logger.writer()
logger.record['late'] = 'changed after the copy was taken'
logger.record['merge'] = {'window': 1}
write()
written = load(logger._path).record
check('logger: the worker writes the copy taken before the page moved on',
      written['outcome']['status'] == 'shown'
      and 'late' not in written and written['merge']['window'] == 50)
engine2.shutdown()
engine2._reach_executor.shutdown(wait=True)

# TL4: a peek whose posts were shown but whose log still says peek.
pages_r = [load(path) for path in expand([review_dir])]
peek_pages = [p for p in pages_r if p.record['outcome']['status'] == 'peek'
              or p.record['page_index'] == 1002]
mark = next(p for p in peek_pages if p.record['page_index'] == 1002)
unmarked = copy.deepcopy(mark.record)
unmarked['outcome'] = {'status': 'peek', 'error': ''}
unmarked.pop('merge', None)
unmarked['outputs']['author_counts_out'] = {'b1': 1, 'b3': 1, 'b4': 1}
unmarked['params']['author_counts_in'] = {'b1': 1}
later = copy.deepcopy(review_first.logger.record)
later['page_index'] = 1
later['params']['author_counts_in'] = {'b1': 1, 'b3': 1, 'b4': 1}
note_tally = evalmod.Tally()
evalmod._note_unmarked_peeks(note_tally, [
    Loaded(mark.path, {'audit': unmarked}, unmarked, None),
    Loaded(mark.path, {'audit': later}, later, None)])
check('audit: a peek whose posts look shown but is not marked is noted '
      '(%s)' % note_tally.notes, len(note_tally.notes) == 1)
plain_tally = evalmod.Tally()
evalmod._note_unmarked_peeks(plain_tally, [
    Loaded(mark.path, {'audit': unmarked}, unmarked, None)])
check('audit: a peek nobody built on is not noted',
      not plain_tally.notes)

# --- a merge on one rescoring pass: counts, order, Popular, record -------

page, engine, view = make_page()
source = page.source
rows_before = [page.model.get_item(i) for i in range(6)]
changes = []
for row in rows_before:
    row.connect('changed', lambda r: changes.append(r.status_id))
# The clock and the counts moved the order of the top: post 6 now leads, and
# post 3 was liked a lot; the new post 100 lands between.
fresh_scores = {'00001': 0.1, '00002': 0.2, '00003': 0.3, '00004': 0.4,
                '00005': 0.5, '00006': 0.9, '00100': 0.45}
engine.peek_queue = [([status(100)], {'00100': 0.05}, {'user100': 1}, {
    'rescored': RR(fresh_scores, None, ['00006']),
    'fresh_counts': {'00003': {'favourites_count': 42,
                               'reblogs_count': 0}}})]
page._on_auto_refresh()
pump_until(lambda: source.peeked is not None)
check('rescore merge: the timer peek passes the head of the list, no '
      'counts fetch', engine.peeks[-1]['head'] is not None
      and len(engine.peeks[-1]['head']) == 6
      and engine.peeks[-1]['fetch_counts'] is False)
rows_before[2].translation = {'content': '<p>traduzido</p>'}
check('rescore merge: the merge is made', page.peek.insert_peeked()
      == 'merged')
order = [page.model.get_item(i).status_id for i in range(7)]
check('rescore merge: the head is ordered by the rescored values (%s)'
      % order, order == ['00006', '00005', '00100', '00004', '00003',
                         '00002', '00001'])
check('rescore merge: every row that was there is the same StatusItem',
      all(page.model.get_item(order.index(r.status_id)) is r
          for r in rows_before))
check('rescore merge: the counts on screen were updated in place',
      rows_before[2].status['favourites_count'] == 42
      and changes.count('00003') == 1)
check('rescore merge: a translation survives a counts update',
      rows_before[2].translation == {'content': '<p>traduzido</p>'})
check('rescore merge: the Popular badge follows the rescoring, and only '
      'the row whose badge flipped is told', source.fire_ids == {'00006'}
      and changes.count('00006') == 1 and '00005' not in changes)
check('rescore merge: the cache holds the fresh score of every head post',
      all(source.scores.get(sid) == value
          for sid, value in fresh_scores.items()))
check('rescore merge: the merge is a shown page of the cook',
      engine.loggers[-1].record['outcome']['status'] == 'shown')
check('item: update_counts emits only on a difference',
      (lambda item: (item.update_counts({'favourites_count': 42}),
                     changes.append('x'))[0] is False)(rows_before[2])
      and changes.count('00003') == 1)

# A post on screen the rescoring never saw (the list changed under the
# peek): the merge is refused and the caller asked to try again.
page, engine, view = make_page()
source = page.source
source.scores.clear()
engine.peek_queue = [([status(101)], {'00101': 0.3}, {'user101': 1}, {
    'rescored': RR({'00001': 0.1, '00101': 0.3}, None, [])})]
page._on_auto_refresh()
pump_until(lambda: source.peeked is not None)
check('rescore merge: a post on screen with no rescored score refuses the '
      'merge and asks again', page.peek.insert_peeked() == 'retry'
      and source.peeked is None and page.model.get_n_items() == 6)

# A peek made with no head (an engine of the older kind) still merges on
# the cache.
page, engine, view = make_page()
source = page.source
engine.peek_queue = [([status(102)], {'00102': 5.0}, {'user102': 1})]
page._on_auto_refresh()
pump_until(lambda: source.peeked is not None)
check('rescore merge: without a rescoring the cache of the cook is used',
      source.peeked.rescored is None
      and page.peek.insert_peeked() == 'merged'
      and page.model.get_item(0).status_id == '00102')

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
