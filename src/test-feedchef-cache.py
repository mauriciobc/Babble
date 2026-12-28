#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Post cache of a recipe page. Exits 77 (skip) without a display."""

import copy
import gc
import os
import sys
import time
from types import SimpleNamespace

# Never the user's real dconf, data, state or cache.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from src.testkit.feedchefkit import (
    Batch, Client, FakeEngine, bootstrap, check, failures, full_status as
    status, ids, install_ui_stubs, pump, pump_until, register_app,
    release_widgets)

_TMP = bootstrap('babble-feedchef-cache-')

from gi.repository import Adw, GLib

from src import (feedback, feedchefbuilder, feedchefcache, feedchefexplain,
                 feedcheflist, feedchefpages, feedchefsource, postcache)
from src.feedchef import candidates as candmod
from src.feedchef import decisionlog
from src.feedchef import stages
from src.feedchef import storage as storagemod
from src.feedchef.recipe import Modifier, default_recipe
from src.feedchef.refresh import RefreshResult

BUNDLES, app = register_app()
storagemod.set_root(os.path.join(_TMP, 'recipes'))
postcache.set_root(os.path.join(_TMP, 'posts'))
decisionlog.set_root(os.path.join(_TMP, 'logs'))
# Saves are flushed by hand: at its real second, an earlier page's timer can
# fire inside a section that counts writes. The last section sets it short.
feedchefcache.DEBOUNCE_MS = 10 * 60 * 1000

STUBS = install_ui_stubs(engine=None, lists=False, toasts=False)
QUEUE = STUBS.queue
# A delete is committed at once (the real one waits for an Undo toast).
feedback.deferred_action = lambda _anchor, _text, commit, _restore: commit()


class CacheEngine(FakeEngine):
    """A ``FakeEngine`` that also answers ``refresh_candidates``.

    *delta* joins the retained pool and is shown; *hidden* joins it without
    being shown; *order* is what the recomposition returns (the merged pool
    by default). ``newest`` moves the mark (None keeps the source's),
    ``hold`` keeps an answer for the test to release, and ``fail_refresh``
    makes it fail."""

    def __init__(self, queue=None, *, shared=False):
        super().__init__(queue, shared=shared)
        self.refresh_calls = []
        self.delta = []
        self.hidden = []
        self.order = None
        self.newest = None
        self.hold = False
        self.held = []
        self.fail_refresh = False

    def process_feed(self, recipe, *, max_id=None, on_done=None,
                     on_error=None, **_kwargs):
        """A cook whose raw posts are its scope items, as the real engine
        seeds the page's candidates."""
        self.calls.append(max_id)
        entry = self.queue.pop(0) if self.queue \
            else (Batch() if self.shared else ([], False, None))
        fail = self.fail
        self.fail = False
        if not isinstance(entry, Batch):
            entry = SimpleNamespace(
                items=entry[0], has_more=entry[1], cursor=entry[2],
                meta={}, logger=None)

        def deliver():
            if fail:
                on_error(RuntimeError('boom'))
            else:
                on_done(stages.FeedResult(
                    items=list(entry.items), next_page_max_id=None,
                    has_more=entry.has_more, scope_oldest_id=entry.cursor,
                    scope_items=list(entry.items), kitchen_meta=entry.meta,
                    logger=entry.logger))
            return GLib.SOURCE_REMOVE
        GLib.idle_add(deliver)
        return 'gen'

    def refresh_candidates(self, recipe, *, candidates, visible_ids=(),
                           newest_scope_id=None, cursor=None, has_more=False,
                           on_done=None, on_error=None, **_kwargs):
        call = SimpleNamespace(
            recipe=recipe, candidates=candidates,
            visible_ids=tuple(visible_ids), newest_scope_id=newest_scope_id,
            cursor=cursor, has_more=has_more, on_done=on_done,
            on_error=on_error)
        self.refresh_calls.append(call)
        if self.hold:
            self.held.append(call)
        else:
            self.answer_refresh(call)
        return 'gen'

    def answer_refresh(self, call):
        """Hand the source the RefreshResult this refresh would produce."""
        if self.fail_refresh:
            self.fail_refresh = False
            call.on_error(RuntimeError('scope down'))
            return
        for item in self.delta + self.hidden:
            call.candidates.upsert(item, 'scope')
        items = list(self.order) if self.order is not None \
            else call.candidates.ordered_statuses()
        newest = call.newest_scope_id if self.newest is None else self.newest
        result = stages.FeedResult(
            items=list(items), next_page_max_id=None,
            has_more=bool(call.has_more), scope_oldest_id=call.cursor,
            scope_items=list(self.delta),
            score_map={str(item.get('id') or ''): 1.0 for item in items},
            kitchen_meta={'heat_steps': [], 'fire': {'ids': []}},
            logger=SimpleNamespace(record={'schema': 2, 'posts': []}),
            author_counts={}, instance_counts={})
        call.on_done(RefreshResult(
            result=result, candidates=call.candidates,
            newest_scope_id=newest, deltas={'scope': len(self.delta)},
            candidate_count=len(call.candidates), cursor=call.cursor,
            has_more=bool(call.has_more)))

    def release(self, error=None):
        call = self.held.pop(0)
        if error is not None:
            call.on_error(error)
        else:
            self.answer_refresh(call)


feedchefpages.make_engine = lambda *_args, **_kwargs: CacheEngine(
    QUEUE, shared=True)

account = {'id': '1', 'acct': 'me', 'instance': 'https://example.org'}
KEY = feedchefpages.accounts.account_key(account)
store = feedchefbuilder.storage_for(account)
client = Client()
window = Adw.Window(default_width=900, default_height=700)
window.present()


def open_page(recipe, *batches, restore=False):
    QUEUE[:] = list(batches)
    page = feedchefpages.FeedChefTimelinePage(client, account, recipe,
                                              restore=restore)
    view = Adw.NavigationView()
    view.add(Adw.NavigationPage(title=recipe.meta.name, child=page))
    window.set_content(view)
    return page


def snapshot_of(recipe):
    """The snapshot on disk, read the way the page reads it."""
    page = SimpleNamespace(recipe=recipe, account=account)
    key = feedchefpages.CacheController._key(page)
    return postcache.load(*key)


def cached(recipe):
    return os.path.exists(postcache._path(KEY, recipe.id))


def seed(recipe, posts, source=None, saved_at=None):
    """Write a snapshot the way a page would have."""
    page = SimpleNamespace(recipe=recipe, account=account)
    key = feedchefpages.CacheController._key(page)
    postcache.save(*key, {'posts': posts, 'source': source or {
        'cursor': '777', 'has_more': True}}, saved_at=saved_at)


def seed_v1(recipe, posts, saved_at=None):
    """Write a version-1 snapshot: no candidate state at all."""
    page = SimpleNamespace(recipe=recipe, account=account)
    account_key, recipe_id, fingerprint = feedchefpages.CacheController._key(
        page)
    meta = {'version': 1, 'fingerprint': fingerprint,
            'saved_at': time.time() if saved_at is None else saved_at}
    postcache.privatefiles.private_dir(
        postcache.account_dir(account_key), postcache.cache_root())
    postcache.privatefiles.atomic_write_text(
        postcache._path(account_key, recipe_id),
        postcache.privatefiles.dump_posts_layout(meta, {}, posts))


# --- a save lands on a worker, with the cook state ----------------------

recipe = default_recipe('Saved')
store.save_recipe(recipe)
page = open_page(recipe, Batch([status(n) for n in (3, 2, 1)], True, '00001'))
pump_until(lambda: page.model.get_n_items() == 3)
check('save: a debounce timer is armed by the change, not a write',
      page.cache._debounce != 0 and not cached(recipe))
page.cache.flush()
check('save: flushing writes the list on a worker',
      page.cache._writing and pump_until(lambda: cached(recipe)))
found = snapshot_of(recipe)
check('save: posts, paging and score_model are stored',
      [p['id'] for p in found['posts']] == ['00003', '00002', '00001']
      and (found['source']['cursor'], found['source']['score_model']) == ('00001', 2))
pump_until(lambda: not page.cache._writing)
check('save: the timer is gone once flushed', page.cache._debounce == 0)

# --- restore: the page loads while a worker reads ------------------------

again = open_page(recipe, restore=True)
engine = FakeEngine.made[-1]
check('restore: the page shows loading until the worker answers',
      again.stack.get_visible_child_name() == 'loading'
      and again.cache.restoring)
check('restore: the posts land, with no cook',
      pump_until(lambda: ids(again) == ['00003', '00002', '00001'])
      and engine.calls == [] and not again.cache.restoring)
check('restore: a hit loads no follow list either', engine.preloads == 0)
# A refresh recomposes the restored pool in place; it does not replace the
# list with a first page.
engine.delta = [status(9)]
again.refresh()
check('restore: a refresh recomposes the restored candidates in place',
      pump_until(lambda: ids(again) == ['00003', '00002', '00001', '00009']))
check('restore: a refresh after a hit loads no follow list (nothing reads it)',
      engine.preloads == 0)
again.refresh()
pump_until(lambda: len(engine.refresh_calls) == 2)
check('restore: and not again for the next cook', engine.preloads == 0)

fresh_open = default_recipe('Miss')
store.save_recipe(fresh_open)
page = open_page(fresh_open, Batch([status(1)]), restore=True)
pump_until(lambda: ids(page) == ['00001'])
check('restore: a miss loads no follow list either (nothing reads it)',
      FakeEngine.made[-1].preloads == 0)
page = open_page(fresh_open, Batch([status(1)]))
check('restore: a page that does not restore preloads none either',
      FakeEngine.made[-1].preloads == 0)

# A rename keeps the cache; an edit of the kitchen does not.
renamed = copy.deepcopy(recipe)
renamed.meta.name = 'A New Name'
check('restore: a rename keeps the cache',
      snapshot_of(renamed) is not None)
renamed.kitchen.modifiers = [Modifier(type='heat', percentile_threshold=75)]
check('restore: an edit of the recipe is a miss', snapshot_of(renamed)
      is None)
bare = feedchefsource.FeedChefSource(SimpleNamespace(), recipe)
bare.restore_state({'scores': [['1', 9.0, None]]})
dropped = not bare.scores.ids()
bare.restore_state({'score_model': 2, 'scores': [['1', 1.5, 0.25]]})
check('score cache: no marker drops rows; a marked 3-field row returns',
      dropped and bare.scores.get('1') == 1.5
      and bare.scores.relevance('1') == 0.25)

for label, source in (
        ('scores of this model that are not numbers',
         {'cursor': '5', 'score_model': 2, 'scores': [['00001', 'high', None]]}),
        ('a page index that is not a number',
         {'cursor': '5', 'page_index': 'x'}),
        ('audits that are not a list', {'cursor': '5', 'audits': 7})):
    broken = default_recipe('Broken')
    store.save_recipe(broken)
    seed(broken, [status(1), status(2)], source)
    page = open_page(broken, Batch([status(9)], False, None), restore=True)
    check('damaged: %s gives a cook, not a crash' % label,
          pump_until(lambda page=page: ids(page) == ['00009'])
          and FakeEngine.made[-1].calls == [None])
    check('damaged: and the snapshot is forgotten (%s)' % label,
          not cached(broken))

# A file that is not JSON at all.
junk = default_recipe('Junk')
store.save_recipe(junk)
seed(junk, [status(1)])
with open(postcache._path(KEY, junk.id), 'w', encoding='utf-8') as handle:
    handle.write('{"posts": [')
page = open_page(junk, Batch([status(8)]), restore=True)
check('damaged: a file that is not JSON gives a cook',
      pump_until(lambda: ids(page) == ['00008']))

# A cook that starts while the restore is out wins.
quick = default_recipe('Quick')
store.save_recipe(quick)
seed(quick, [status(1), status(2)])
page = open_page(quick, Batch([status(7)]), restore=True)
page.cook()
check('restore: a cook started meanwhile wins over the answer',
      pump_until(lambda: ids(page) == ['00007'])
      and not page.cache.restoring)
pump(40)
check('restore: and the late answer changes nothing', ids(page)
      == ['00007'])

# --- an old list recomposes at once (D2), not a peek -----------------------

stale = default_recipe('Stale')
store.save_recipe(stale)
seed(stale, [status(1)], saved_at=time.time() - 3600)
QUEUE[:] = []
page = feedchefpages.FeedChefTimelinePage(client, account, stale,
                                          restore=True)
engine = FakeEngine.made[-1]
engine.hold = True
peeks = []
page.peek.on_auto_refresh = lambda: peeks.append(1)
window.set_content(page)
check('restore: a list older than the peek interval recomposes right away',
      pump_until(lambda: ids(page) == ['00001'])
      and pump_until(lambda: len(engine.refresh_calls) == 1))
check('restore: the recomposition starts from the restored candidates',
      [item['id'] for item in
       engine.refresh_calls[0].candidates.ordered_statuses()] == ['00001']
      and engine.refresh_calls[0].visible_ids == ('00001',))
check('restore: and it is not a peek', peeks == [] and page.source.peeked
      is None)
engine.delta = [status(2)]
engine.release()
check('restore: the accepted recomposition applies over the cached rows',
      pump_until(lambda: ids(page) == ['00001', '00002']))
page.cache.flush()
pump_until(lambda: not page.cache._writing)
check('restore: and its snapshot is fresh and candidate-aware',
      snapshot_of(stale)['saved_at'] > time.time() - 60
      and snapshot_of(stale)['source']['candidate_count'] == 2)

# --- nothing worth keeping ---------------------------------------------------

empty = default_recipe('Empty')
store.save_recipe(empty)
seed(empty, [status(1)])
page = open_page(empty, Batch([]), restore=False)
pump_until(lambda: page.model.get_n_items() == 0
           and page.stack.get_visible_child_name() == 'empty')
page.cache.flush()
check('empty: an empty cook forgets the snapshot, and saves none',
      pump_until(lambda: not cached(empty)))

variant = default_recipe('Variant')
store.save_recipe(variant)
page = open_page(variant, Batch([status(1), status(2)]))
pump_until(lambda: page.model.get_n_items() == 2)
page.cache.flush()
pump_until(lambda: cached(variant) and not page.cache._writing)
page.source._last_variant = 'B'
page.cache.flush()
check('variant: after an A/B arm nothing is saved, and the old list goes',
      not page.source.cacheable and not cached(variant))

errored = default_recipe('Errored')
store.save_recipe(errored)
seed(errored, [status(1)])
page = open_page(errored, Batch([status(1)]))
pump_until(lambda: page.model.get_n_items() == 1)
page.stack.set_visible_child_name('error')
page.cache.flush()
check('error: an error page forgets the snapshot', not cached(errored))

# --- what changes the list is saved ----------------------------------------

live = default_recipe('Live')
store.save_recipe(live)
page = open_page(live, Batch([status(n) for n in (3, 2, 1)]))
pump_until(lambda: page.model.get_n_items() == 3)
page.cache.flush()
pump_until(lambda: cached(live) and not page.cache._writing)
page.on_stream_delete('00002')
check('stream: a delete schedules a save', page.cache._debounce != 0)
page.cache.flush()
pump_until(lambda: not page.cache._writing)
check('stream: the deleted post is gone after reopening',
      [p['id'] for p in snapshot_of(live)['posts']] == ['00003', '00001'])
# A favourite is no change of the list: leaving the page saves it.
page.model.get_item(0).raw['favourited'] = True
window.set_content(None)
check('unmap: leaving the page saves at once',
      page.cache._writing or page.cache._dirty)
pump_until(lambda: not page.cache._writing)
check('unmap: the saved post carries the favourite',
      snapshot_of(live)['posts'][0].get('favourited') is True)

# Saves that arrive during a write run once it ends.
page.cache._writing = True
page.model.get_item(0).raw['bookmarked'] = True
page.cache.flush()
check('write: a request during a write marks the page dirty',
      page.cache._dirty)
page.cache._writing = False
page.cache._on_written(None, None)
check('write: and the write runs when the one in flight ends',
      page.cache._writing and not page.cache._dirty)
pump_until(lambda: not page.cache._writing)
check('write: and it holds what changed meanwhile',
      snapshot_of(live)['posts'][0].get('bookmarked') is True)

# An unchanged page is not written again when it is left.
writes = []
real_save = postcache.save
postcache.save = lambda *a, **k: (writes.append(1), real_save(*a, **k))[1]
try:
    page.cache.flush()
    pump(10)
    unchanged = len(writes)
    page.model.get_item(0).raw['reblogged'] = True
    page.cache.flush()
    pump_until(lambda: not page.cache._writing)
finally:
    postcache.save = real_save
check('unmap: a page nobody touched is not written again, a changed one is',
      unchanged == 0 and len(writes) == 1)

# A cook out (or an older page) never costs the good snapshot.
page.cache._last_signature = None
page.model.loading = True
page.cache.flush()
check('flush: nothing is saved or forgotten while a cook is out',
      cached(live) and not page.cache._writing)
page.model.loading = False

# --- Clear Audit Logs and a recipe delete -----------------------------------

seed(live, [status(1)])
cleared = SimpleNamespace(report=None, _show_empty=lambda: None,
                          toast=lambda _t: None)
feedchefexplain.KitchenReportDialog._clear_confirmed(cleared)
check('clear: Clear Audit Logs removes the cached lists', not cached(live)
      and not os.path.exists(postcache.cache_root()))
page = open_page(live, Batch([status(5)]), restore=True)
check('clear: reopening cooks again',
      pump_until(lambda: ids(page) == ['00005']))

doomed = default_recipe('Doomed')
store.save_recipe(doomed)
seed(doomed, [status(1)])
listing = feedcheflist.FeedChefListPage(client, account)
window.set_content(listing)
pump(30)
listing._on_delete(None, GLib.Variant.new_string(doomed.id))
check('delete: deleting the recipe forgets its snapshot',
      store.get_recipe_by_id(doomed.id) is None and not cached(doomed))
window.set_content(None)
page = open_page(doomed, Batch([status(6)]), restore=True)
check('delete: reopening the same recipe cooks again',
      pump_until(lambda: ids(page) == ['00006'])
      and FakeEngine.made[-1].calls == [None])

# Turning Feed Chef off removes every cached list.
from src import navigation

offed = default_recipe('Turned Off')
store.save_recipe(offed)
seed(offed, [status(1)])
navigation.forget_feed_chef_session()
check('off: turning Feed Chef off clears the cached lists',
      not cached(offed) and not os.path.exists(postcache.cache_root()))
page = open_page(offed, Batch([status(4)]), restore=True)
check('off: and a recipe opened after it cooks',
      pump_until(lambda: ids(page) == ['00004']))

# The reader's filters now: a hide rule drops a restored post.
hid = default_recipe('Hidden')
store.save_recipe(hid)
hidden = status(2)
hidden['filtered'] = [{'filter': {'filter_action': 'hide', 'title': 'x',
                                  'context': ['home']}}]
seed(hid, [status(1), hidden, status(3)])
page = open_page(hid, restore=True)
check('filters: a restored post a hide rule covers is dropped',
      pump_until(lambda: ids(page) == ['00001', '00003']))
everything = default_recipe('All Hidden')
store.save_recipe(everything)
seed(everything, [hidden])
page = open_page(everything, Batch([status(5)]), restore=True)
check('filters: a snapshot that is all hidden cooks instead',
      pump_until(lambda: ids(page) == ['00005']))

# A save asked while the restore is out is not lost.
late = default_recipe('Late')
store.save_recipe(late)
seed(late, [status(1)])
page = open_page(late, Batch([status(7)]), restore=True)
page.cache.schedule()
check('restore: a save asked meanwhile waits for the answer',
      page.cache._wanted and page.cache._debounce == 0)
page.cook()
check('restore: and is asked again when a cook wins',
      page.cache._debounce != 0 and not page.cache._wanted)
pump_until(lambda: ids(page) == ['00007'])
lost = default_recipe('Lost')
store.save_recipe(lost)
seed(lost, [status(1)])
page = open_page(lost, restore=True)
page.cache.schedule()
page._load_started = True
check('restore: and when the page was loaded by something else',
      pump_until(lambda: not page.cache.restoring)
      and page.cache._debounce != 0)

# Another recipe's forget, while this page's write is in flight, does not
# cost this page its snapshot.
bystander = default_recipe('Bystander')
store.save_recipe(bystander)
page = open_page(bystander, Batch([status(1), status(2)]))
pump_until(lambda: page.model.get_n_items() == 2)
real_write = postcache.privatefiles.atomic_write_text


def write_after_other_forget(path, text):
    postcache.forget(KEY, 'some-other-recipe')
    postcache.save(KEY, 'empty-one', 'x', {'posts': []})
    real_write(path, text)


postcache.privatefiles.atomic_write_text = write_after_other_forget
try:
    page.cache.flush()
    pump_until(lambda: not page.cache._writing)
finally:
    postcache.privatefiles.atomic_write_text = real_write
check('forget: another recipe being forgotten mid-write keeps this '
      'page\'s snapshot', cached(bystander))
window.set_content(None)
check('forget: and leaving the page does not need to write it again',
      cached(bystander) and page.cache._last_signature is not None)

# --- WP5: the candidate pool round-trips through the snapshot --------------

# A version 2 hit rebuilds the pool from the visible posts and the hidden
# candidates (plan §8.1), with the newer-than mark.
pooled = default_recipe('Pooled')
store.save_recipe(pooled)
seed(pooled, [status(3), status(2), status(1)],
     {'cursor': '00001', 'has_more': True, 'newest_scope_id': '00003',
      'hidden_candidates': [{'status': status(5), 'origins': ['hashtag']}],
      'candidate_count': 4, 'overflow': False})
page = open_page(pooled, restore=True)
pump_until(lambda: ids(page) == ['00003', '00002', '00001'])
entries = page.source.candidates.snapshot()
check('v2 restore: the hidden candidates join the pool with their origin',
      [entry['status']['id'] for entry in entries]
      == ['00003', '00002', '00001', '00005']
      and entries[3]['origins'] == ['hashtag']
      and entries[0]['origins'] == ['cache']
      and page.source.newest_scope_id == '00003')
page.cache.close()

# A version 1 hit seeds the pool from its visible posts and leaves the mark
# unknown, so the first refresh bootstraps from the newest page and the
# accepted result is written as version 2.
legacy = default_recipe('Legacy')
store.save_recipe(legacy)
seed_v1(legacy, [status(3), status(2)])
page = open_page(legacy, restore=True)
engine = FakeEngine.made[-1]
check('v1 restore: the visible posts seed the pool and the mark is unknown',
      pump_until(lambda: ids(page) == ['00003', '00002'])
      and [entry['status']['id']
           for entry in page.source.candidates.snapshot()]
      == ['00003', '00002']
      and page.source.newest_scope_id is None)
engine.newest = '00009'
engine.delta = [status(9)]
page.refresh()
check('v1 restore: the first refresh seeds the mark from its bootstrap',
      pump_until(lambda: ids(page) == ['00003', '00002', '00009']
                 and page.source.newest_scope_id == '00009'))
page.cache.flush()
pump_until(lambda: not page.cache._writing)
check('v1 restore: and the snapshot on disk is now version 2',
      snapshot_of(legacy)['version'] == 2
      and snapshot_of(legacy)['source']['newest_scope_id'] == '00009')
page.cache.close()

# An accepted refresh writes the visible posts once and the hidden
# candidates beside them, and makes the snapshot fresh.
merged = default_recipe('Merged')
store.save_recipe(merged)
page = open_page(merged, Batch([status(n) for n in (3, 2, 1)], True,
                               '00001'))
engine = FakeEngine.made[-1]
pump_until(lambda: page.model.get_n_items() == 3)
page.cache.flush()
pump_until(lambda: cached(merged) and not page.cache._writing)
engine.hold = True
engine.delta = [status(9)]
engine.hidden = [status(5)]
engine.newest = '00009'
page.refresh()
engine.order = [status(9), status(3), status(2)]
engine.release()
pump_until(lambda: ids(page) == ['00009', '00003', '00002'])
page.cache.flush()
pump_until(lambda: not page.cache._writing)
found = snapshot_of(merged)
hidden_ids = [entry['status']['id']
              for entry in found['source']['hidden_candidates']]
check('refresh: the snapshot writes the visible posts once',
      [post['id'] for post in found['posts']]
      == ['00009', '00003', '00002'] and hidden_ids == ['00001', '00005'])
check('refresh: no visible post is duplicated among the hidden candidates',
      not ({post['id'] for post in found['posts']} & set(hidden_ids)))
check('refresh: the mark, the count and a fresh age are written',
      found['version'] == 2
      and found['source']['newest_scope_id'] == '00009'
      and found['source']['candidate_count'] == 5
      and found['source']['overflow'] is False
      and found['saved_at'] > time.time() - 60)
page.cache.close()

# A refresh whose only change is the mark, or a candidate the kitchen left
# out, is still a change of the snapshot: the rows look the same.
markonly = default_recipe('Mark Only')
store.save_recipe(markonly)
page = open_page(markonly, Batch([status(n) for n in (3, 2, 1)], True,
                                 '00001'))
engine = FakeEngine.made[-1]
pump_until(lambda: page.model.get_n_items() == 3)
page.cache.flush()
pump_until(lambda: cached(markonly) and not page.cache._writing)
writes = []
real_save = postcache.save
postcache.save = lambda *a, **k: (writes.append(1), real_save(*a, **k))[1]
try:
    engine.hold = True
    engine.newest = '00009'
    page.refresh()
    engine.release()
    pump_until(lambda: not page.model.loading)
    page.cache.flush()
    pump_until(lambda: not page.cache._writing)
    engine.hidden = [status(5)]
    engine.order = [status(3), status(2), status(1)]
    page.refresh()
    engine.release()
    pump_until(lambda: not page.model.loading)
    page.cache.flush()
    pump_until(lambda: not page.cache._writing)
    check('refresh: a mark-only, then a candidate-only refresh is written',
          len(writes) == 2 and [entry['status']['id'] for entry in
                                snapshot_of(markonly)['source'][
                                    'hidden_candidates']] == ['00005']
          and [post['id'] for post in snapshot_of(markonly)['posts']]
          == ['00003', '00002', '00001']
          and snapshot_of(markonly)['source']['newest_scope_id'] == '00009')
    # The signature alone notices each: a later flush writes it.
    writes.clear()
    page.source.candidates.upsert(status(6), 'hashtag')
    page.cache.flush()
    pump_until(lambda: not page.cache._writing)
    check('flush: a hidden candidate alone changes the signature',
          len(writes) == 1
          and [entry['status']['id'] for entry in
               snapshot_of(markonly)['source']['hidden_candidates']]
          == ['00005', '00006'])
    writes.clear()
    page.source.newest_scope_id = '00077'
    page.cache.flush()
    pump_until(lambda: not page.cache._writing)
    check('flush: the mark alone changes the signature',
          len(writes) == 1
          and snapshot_of(markonly)['source']['newest_scope_id'] == '00077')
finally:
    postcache.save = real_save
page.cache.close()

# A failed refresh changes no cache state: the file, its age and the
# signature stay the ones the last good snapshot had (UX-R07, R15).
aged = default_recipe('Aged Failure')
store.save_recipe(aged)
seed(aged, [status(3), status(2)], saved_at=time.time() - 120)
page = open_page(aged, restore=True)
engine = FakeEngine.made[-1]
pump_until(lambda: ids(page) == ['00003', '00002'])
check('failure: a list younger than the peek interval opens unrefreshed',
      engine.refresh_calls == [] and page.cache._saved_at is not None)
before = snapshot_of(aged)
saved_at = page.cache._saved_at
signature = page.cache._last_signature
engine.hold = True
engine.delta = [status(9)]
page.refresh()
engine.release(error=RuntimeError('scope down'))
pump_until(lambda: not page.model.loading)
page.cache.flush()
pump(20)
check('failure: the prior snapshot, its age and its signature are kept',
      snapshot_of(aged) == before
      and page.cache._saved_at == saved_at
      and page.cache._last_signature == signature
      and not page.cache._writing)
# A pool past the disk bound is not written: the last good snapshot stays and
# no visible candidate is evicted for the file (D3).
overfull = default_recipe('Overfull')
store.save_recipe(overfull)
page = open_page(overfull, Batch([status(1), status(2)], False, None))
pump_until(lambda: page.model.get_n_items() == 2)
page.cache.flush()
pump_until(lambda: cached(overfull) and not page.cache._writing)
good = snapshot_of(overfull)
over = candmod.CandidatePool(cap=2000)
over.extend([status(1), status(2)]
            + [status(number) for number in range(100, 1100)], 'scope')
over.cap = candmod.DEFAULT_CAP
page.source.candidates = over
page.model.replace_ordered(over.ordered_statuses())
page.cache.flush()
pump(30)
check('overflow: nothing is written and the last good snapshot stays',
      len(over) == 1002 and '00001' in over and '00002' in over
      and not page.cache._writing and snapshot_of(overfull) == good)

# An A/B arm's recomposition is not the reader's recipe: nothing is saved.
armed = default_recipe('Armed')
store.save_recipe(armed)
page = open_page(armed, Batch([status(1), status(2)], False, None))
engine = FakeEngine.made[-1]
pump_until(lambda: page.model.get_n_items() == 2)
page.cache.flush()
pump_until(lambda: cached(armed) and not page.cache._writing)
arm = copy.deepcopy(armed)
page.source.planner = lambda: SimpleNamespace(recipe=arm,
                                              tag={'arm': 'B'})
engine.newest = '00009'
page.refresh()
pump_until(lambda: not page.model.loading)
check('variant: a recomposition of an arm is not the reader\'s list',
      not page.source.cacheable)
page.cache.flush()
check('variant: so its snapshot is forgotten, never written over',
      not cached(armed))
page.source.planner = None

# --- the timer and the write do not outlive the page ------------------------

closing = default_recipe('Closing')
store.save_recipe(closing)
page = open_page(closing, Batch([status(1), status(2)]))
pump_until(lambda: page.model.get_n_items() == 2)
timer = page.cache._debounce
check('close: a save is waiting on its timer', timer != 0)
page.close_requests()
check('close: closing the page removes the timer', page.cache._debounce == 0
      and GLib.MainContext.default().find_source_by_id(timer) is None)
page.cache.flush()
pump(40)
check('close: and a closed page writes nothing', not cached(closing))

busy = default_recipe('Busy')
store.save_recipe(busy)
page = open_page(busy, Batch([status(n) for n in range(1, 40)]))
pump_until(lambda: page.model.get_n_items() == 39)
page.cache.flush()
ref = page.weak_ref()
window.set_content(None)
page = None
for _ in range(5):
    gc.collect()
    pump(20)
check('close: a page with a write in flight is freed',
      ref() is None)
check('close: and the write still lands', pump_until(lambda: cached(busy)))

# A time window that ends with nothing new still changes the paging.
ended = default_recipe('Ended')
store.save_recipe(ended)
page = open_page(ended, Batch([status(2), status(1)], True, '00001'))
pump_until(lambda: page.model.get_n_items() == 2)
page.cache.flush()
pump_until(lambda: cached(ended) and not page.cache._writing)
check('window end: the snapshot first says there is more',
      snapshot_of(ended)['source']['has_more'] is True)
token = page.source._window_token = object()
page.source._window_running = True
feedchefcache.DEBOUNCE_MS = 10
page.source._on_window_done(token, SimpleNamespace(
    cursor='00001', has_more=False, stopped_reason='empty_page'), False)
check('window end: the timer it arms writes that there is no more',
      page.cache._debounce != 0 and pump_until(
          lambda: snapshot_of(ended)['source']['has_more'] is False))

window.set_content(None)
FakeEngine.made.clear()
window.destroy()
pump()
release_widgets(globals())
if failures:
    print('%d failed' % len(failures))
sys.exit(1 if failures else 0)
