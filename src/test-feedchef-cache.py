#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The post cache of a Feed Chef recipe page, over a fake engine: the
restore off the main thread, a damaged snapshot that falls back to a cook,
what is never saved (an empty list, an A/B arm), what is forgotten (a
stream delete, Clear Audit Logs, a recipe delete) and the timer and write
that must not outlive the page. Exits 77 (skip) without a display."""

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

from src.testkit.feedchefkit import (  # noqa: E402
    Batch, Client, FakeEngine, bootstrap, check, failures, full_status as
    status, ids, install_ui_stubs, pump, pump_until, register_app,
    release_widgets)

_TMP = bootstrap('babble-feedchef-cache-')

from gi.repository import Adw, GLib  # noqa: E402

from src import (feedback, feedchefbuilder, feedchefexplain,  # noqa: E402
                 feedcheflist, feedchefpages, postcache)
from src.feedchef import decisionlog  # noqa: E402
from src.feedchef import storage as storagemod  # noqa: E402
from src.feedchef.recipe import Modifier, default_recipe  # noqa: E402

BUNDLES, app = register_app()
storagemod.set_root(os.path.join(_TMP, 'recipes'))
postcache.set_root(os.path.join(_TMP, 'posts'))
decisionlog.set_root(os.path.join(_TMP, 'logs'))

QUEUE = install_ui_stubs(
    engine='shared', lists=False, toasts=False).queue
# A delete is committed at once (the real one waits for an Undo toast).
feedback.deferred_action = lambda _anchor, _text, commit, _restore: commit()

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
check('save: the file holds the posts in order and the paging state',
      [p['id'] for p in found['posts']] == ['00003', '00002', '00001']
      and found['source']['cursor'] == '00001')
pump_until(lambda: not page.cache._writing)
check('save: the debounce source is gone once flushed', page.cache._debounce
      == 0)

# --- restore: the page loads while a worker reads ------------------------

QUEUE[:] = []
again = open_page(recipe, restore=True)
engine = FakeEngine.made[-1]
check('restore: the page shows loading until the worker answers',
      again.stack.get_visible_child_name() == 'loading'
      and again.cache.restoring)
check('restore: the posts land, with no cook',
      pump_until(lambda: ids(again) == ['00003', '00002', '00001'])
      and engine.calls == [] and not again.cache.restoring)
check('restore: a hit loads no follow list either', engine.preloads == 0)
QUEUE[:] = [Batch([status(9)])]
again.refresh()
pump_until(lambda: ids(again) == ['00009'])
check('restore: a refresh after a hit loads the follow list, once',
      engine.preloads == 1)
again.refresh()
pump_until(lambda: engine.calls and len(engine.calls) == 2)
check('restore: and not again for the next cook', engine.preloads == 1)

fresh_open = default_recipe('Miss')
store.save_recipe(fresh_open)
page = open_page(fresh_open, Batch([status(1)]), restore=True)
pump_until(lambda: ids(page) == ['00001'])
check('restore: a miss loads the follow list with its cook',
      FakeEngine.made[-1].preloads == 1)
page = open_page(fresh_open, Batch([status(1)]))
check('restore: a page that does not restore preloads at once',
      FakeEngine.made[-1].preloads == 1)

# A rename keeps the cache; an edit of the kitchen does not.
renamed = copy.deepcopy(recipe)
renamed.meta.name = 'A New Name'
check('restore: a rename keeps the cache',
      snapshot_of(renamed) is not None)
renamed.kitchen.modifiers = [Modifier(type='heat', percentile_threshold=75)]
check('restore: an edit of the recipe is a miss', snapshot_of(renamed)
      is None)

# --- a damaged snapshot falls back to a cook ------------------------------

for label, source in (
        ('scores that are not numbers',
         {'cursor': '5', 'scores': [['00001', 'high', None]]}),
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

# --- an old list looks for new posts at once -------------------------------

stale = default_recipe('Stale')
store.save_recipe(stale)
seed(stale, [status(1)], saved_at=time.time() - 3600)
QUEUE[:] = []
page = feedchefpages.FeedChefTimelinePage(client, account, stale,
                                          restore=True)
peeks = []
page.peek.on_auto_refresh = lambda: peeks.append(1)
window.set_content(page)
check('restore: a list older than the peek interval peeks right away',
      pump_until(lambda: peeks == [1]))
check('restore: and a save keeps its age',
      (page.cache.flush(), pump_until(lambda: not page.cache._writing),
       snapshot_of(stale)['saved_at'] < time.time() - 3000)[2])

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
from src import navigation  # noqa: E402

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
page.source._on_window_done(
    token, SimpleNamespace(cursor='00001', has_more=False), False)
check('window end: a window that ends asks for a save',
      page.cache._debounce != 0)
page.cache.flush()
pump_until(lambda: not page.cache._writing)
check('window end: the snapshot then says there is no more',
      snapshot_of(ended)['source']['has_more'] is False)

window.set_content(None)
FakeEngine.made.clear()
window.destroy()
pump()
release_widgets(globals())
if failures:
    print('%d failed' % len(failures))
sys.exit(1 if failures else 0)
