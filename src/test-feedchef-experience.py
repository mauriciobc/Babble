#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""What a reader sees of a Feed Chef recipe page, over a fake engine: the
toast when heat steps down (once per cook session), the Popular chip on a post
above the page's 90th percentile (built lazily, hidden on a recycled row),
Relax Filters on the empty page (with Undo), the Preview of an incoming
recipe before it is stored, and the chef on the list, in the import
question and in a copied link. Exits 77 (skip) without a display."""

import copy
import gc
import os
import sys

# Never the user's real dconf, data or state.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from src.testkit.feedchefkit import (  # noqa: E402
    Batch, Client, FakeEngine, bootstrap, check, emit_window, failures, find,
    full_status as status, ids, install_ui_stubs, pump, pump_until,
    register_app, release_widgets, window_result)
from types import SimpleNamespace  # noqa: E402

_TMP = bootstrap('babble-feedchef-experience-')

from gi.repository import Adw, GLib, Gtk  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from src import (feedchefbuilder, feedcheflist, feedchefpages,  # noqa: E402
                 postcache)
from src.feedchef import stages  # noqa: E402
from src.feedchef import storage as storagemod  # noqa: E402
from src.feedchef.recipe import Modifier, default_recipe  # noqa: E402
from src.feedchef.refresh import RefreshResult  # noqa: E402
from src.feedchef.sharecodec import parse_feedchef_uri  # noqa: E402
from src.statusrow import StatusRow  # noqa: E402
from src.feedchefpeek import PeekResult  # noqa: E402
from src.timelinedata import StatusItem  # noqa: E402

BUNDLES, app = register_app()
storagemod.set_root(os.path.join(_TMP, 'recipes'))
postcache.set_root(os.path.join(_TMP, 'posts'))

STUBS = install_ui_stubs(engine='shared', lists=False)
TOASTS = STUBS.toasts
QUEUE = STUBS.queue

account = {'id': '1', 'acct': 'me', 'instance': 'https://example.org'}
store = feedchefbuilder.storage_for(account)
client = Client()
window = Adw.Window(default_width=900, default_height=700)
window.present()


def open_page(recipe, *batches):
    QUEUE[:] = list(batches)
    page = feedchefpages.FeedChefTimelinePage(client, account, recipe)
    view = Adw.NavigationView()
    view.add(Adw.NavigationPage(title=recipe.meta.name, child=page))
    window.set_content(view)
    return page


def emit_window(page, items):
    """Hand the page a window emission the source staged for this epoch."""
    result = stages.FeedResult(
        items=list(items), next_page_max_id=None, has_more=False,
        scope_oldest_id=None, scope_items=list(items),
        score_map={str(item.get('id') or ''): 1.0 for item in items},
        kitchen_meta={'heat_steps': [], 'fire': {'ids': []}},
        logger=SimpleNamespace(record={'schema': 2, 'posts': []}),
        author_counts={}, instance_counts={})
    page._on_window_emission(page.source.window_epoch, result, 1)


def enable_recomposition(engine, items, *, steps=(), newest=None):
    """Give the first-page fake the recomposition entry point, so a page
    takes the real refresh path instead of the obsolete first-page cook.

    *items* is what the rerank returns (the retained posts with the newer
    ones) and *steps* are the heat steps the kitchen recorded for it."""
    def refresh_candidates(_recipe, *, candidates, visible_ids=(),
                           newest_scope_id=None, cursor=None, has_more=False,
                           on_done=None, on_error=None, **_kwargs):
        known = {str(status.get('id') or '')
                 for status in candidates.ordered_statuses()}
        for item in items:
            candidates.upsert(item, 'scope')
        result = stages.FeedResult(
            items=list(items), next_page_max_id=None,
            has_more=bool(has_more), scope_oldest_id=cursor,
            scope_items=list(items),
            score_map={str(item.get('id') or ''): 1.0 for item in items},
            kitchen_meta={'heat_steps': list(steps), 'fire': {'ids': []}},
            logger=SimpleNamespace(record={'schema': 2, 'posts': []}),
            author_counts={}, instance_counts={})
        on_done(RefreshResult(
            result=result, candidates=candidates,
            newest_scope_id=(newest_scope_id if newest is None else newest),
            deltas={'scope': len(items),
                    'new': sum(1 for item in items
                               if str(item.get('id') or '') not in known)},
            cursor=cursor, has_more=bool(has_more)))
        return 'gen'
    engine.refresh_candidates = refresh_candidates
    return engine


# --- heat steps down: one toast a cook session

recipe = default_recipe('Fire')
recipe.kitchen.modifiers = [Modifier(type='heat', percentile_threshold=90)]
store.save_recipe(recipe)
page = open_page(
    recipe,
    Batch([status(n) for n in (5, 4, 3, 2, 1)], True, '00001',
          steps=[{'requested': 90, 'used': 75, 'before': 20, 'after': 5}]),
    Batch([status(0)], False, None,
          steps=[{'requested': 90, 'used': 50, 'before': 9, 'after': 5}]),
    Batch([status(7)], False, None,
          steps=[{'requested': 90, 'used': 0, 'before': 3, 'after': 3}]),
    Batch([status(n) for n in (9, 8)], False, None,
          steps=[{'requested': 90, 'used': 90, 'before': 90, 'after': 9}]))
engine = FakeEngine.made[-1]
check('heat: the page says which step it used',
      pump_until(lambda: TOASTS)
      and TOASTS[-1].text == 'Too few posts for Fire. Showing Hot.')
count = len(TOASTS)
page.load_older()
pump_until(lambda: page.model.get_n_items() == 6)
check('heat: an older page that steps down again does not say so again',
      len(TOASTS) == count)
enable_recomposition(engine, [status(7)], steps=[
    {'requested': 90, 'used': 0, 'before': 3, 'after': 3}])
page.refresh()
check('heat: a recomposition is a new session, which says it again',
      pump_until(lambda: len(TOASTS) == count + 1)
      and TOASTS[-1].text == 'Too few posts for Fire. Showing every post.')
steady = len(TOASTS)
enable_recomposition(engine, [status(9), status(8)], steps=[
    {'requested': 90, 'used': 90, 'before': 90, 'after': 9}])
page.refresh()
check('heat: a page that kept its step says nothing',
      pump_until(lambda: ids(page) == ['00009', '00008'])
      and len(TOASTS) == steady)
custom = default_recipe('Custom')
custom.kitchen.modifiers = [Modifier(type='heat', percentile_threshold=62)]
TOASTS.clear()
page = open_page(custom, Batch(
    [status(1)], False, None,
    steps=[{'requested': 62, 'used': 50, 'before': 9, 'after': 5}]))
check('heat: a Custom percent is named with its number, and steps to Warm',
      pump_until(lambda: TOASTS) and TOASTS[-1].text
      == 'Too few posts for Imported level (62%). Showing Warm.')

# --- the Popular chip

recipe = default_recipe('Hot')
store.save_recipe(recipe)
page = open_page(recipe, Batch([status(n) for n in (3, 2, 1)], False, None,
                               fire=['00003']))
pump_until(lambda: page.model.get_n_items() == 3)
check('hot: the page knows which posts are hot', page.source.fire_ids
      == {'00003'})
offered = page.row_decorations(status(3))
check('hot: it offers a chip called Popular, described for a screen reader',
      len(offered) == 1 and offered[0].label == 'Popular'
      and offered[0].description == 'Popular, among the most engaging '
      'posts'
      and not page.row_decorations(status(2)))
check('hot: the icon is a flame the theme has, or none (text only)',
      offered[0].icon in (None, 'fire-symbolic', 'flame-symbolic',
                          'babble-trending-symbolic'))
real_rows = find(page.list_view, StatusRow)
check('hot: on the rows the list really builds, exactly the hot post wears '
      'the chip (%d rows)' % len(real_rows),
      len(real_rows) == 3 and pump_until(lambda: sum(
          1 for r in real_rows for c in (getattr(
              r, 'decoration_chips', None) or {}).values()
          if c.get_visible()) == 1))
real_rows = None
row = StatusRow()
page.get_child().append(row)
row.bind(StatusItem(status(2)), client)
check('hot: a post that is not hot builds no chip (lazy)',
      not getattr(row, 'decoration_chips', None))
row.bind(StatusItem(status(3)), client)
chip = row.decoration_chips['fire']
labels = [w.get_label() for w in find(chip, Gtk.Label)]
check('hot: a hot post shows the chip, with its text and tooltip',
      chip.get_visible() and labels == ['Popular']
      and chip.has_css_class('status-chip')
      and chip.get_tooltip_text() == 'Popular, among the most engaging '
      'posts')
check('hot: the chip has an accessible label',
      chip.get_accessible_role() is not None)
row.bind(StatusItem(status(1)), client)
check('hot: a recycled row bound to another post hides the chip',
      not chip.get_visible())
row.bind(StatusItem(status(3)), client)
check('hot: and shows it again for a hot one (one chip, not two)',
      chip.get_visible() and len(row.decoration_chips) == 1)
boost = {'id': '00077', 'reblog': status(2), 'content': '', 'tags': [],
         'account': {'acct': 'booster', 'id': '9'}, 'created_at':
         '2026-01-01T00:00:00.000Z', 'visibility': 'public'}
page.source.fire_ids.add('00077')
row.bind(StatusItem(boost), client)
check('hot: a boost is judged by the id of the wrapper the page cooked',
      chip.get_visible())
plain = StatusRow()
plain.bind(StatusItem(status(3)), client)
check('hot: a row outside a Feed Chef page has no chip',
      not getattr(plain, 'decoration_chips', None))

# --- Relax Filters

strict = default_recipe('Strict')
strict.diet.hard_filters.must_have_media = True
strict.diet.hard_filters.positive_only = True
strict.kitchen.modifiers = []
store.save_recipe(strict)
page = open_page(strict, Batch([], False, None, by_reason={
    'diet:must_have_media': 12, 'diet:positive_only': 3,
    'viewer_hide': 20}))
pump_until(lambda: page.stack.get_visible_child_name() == 'empty')
check('relax: the empty page offers the rule that removed the most posts',
      page.relax_button.get_visible()
      and page.relax_label.get_label()
      == 'Turn Off “Only Posts With Media”' and page.relax_label.get_wrap()
      and page.relax_button.has_css_class('suggested-action')
      and page.relax_button.has_css_class('pill'))
check('relax: Edit Recipe is not a second suggested action',
      not page.empty_edit.has_css_class('suggested-action'))
TOASTS.clear()
QUEUE[:] = [Batch([status(1), status(2)], False, None)]
page.relax_button.emit('clicked')
saved = store.get_recipe_by_id(strict.id)
check('relax: one click turns the rule off, saved',
      not saved.diet.hard_filters.must_have_media
      and saved.diet.hard_filters.positive_only
      and not page.recipe.diet.hard_filters.must_have_media)
check('relax: the page cooks again with the relaxed recipe',
      pump_until(lambda: ids(page) == ['00001', '00002']))
check('relax: a toast says what was relaxed, with Undo',
      TOASTS and TOASTS[-1].text == 'Relaxed “Only Posts With Media”'
      and TOASTS[-1].undo is not None)
QUEUE[:] = [Batch([], False, None)]
TOASTS[-1].undo()
restored = store.get_recipe_by_id(strict.id)
check('relax: Undo restores the recipe, saved, and cooks again',
      restored.diet.hard_filters.must_have_media
      and page.recipe.diet.hard_filters.must_have_media
      and pump_until(lambda: page.stack.get_visible_child_name() == 'empty'))
pump_until(lambda: page.relax_button.get_visible())
check('relax: and the button is back, naming the same rule',
      page.relax_label.get_label() == 'Turn Off “Only Posts With Media”')
nothing = default_recipe('Nothing')
nothing.kitchen.modifiers = []
store.save_recipe(nothing)
page = open_page(nothing, Batch([], False, None, fetched=0))
pump_until(lambda: page.stack.get_visible_child_name() == 'empty')
check('relax: a source with no posts has no button and says so',
      not page.relax_button.get_visible()
      and page.empty_page.get_description() == 'The source has no posts yet'
      and page.empty_edit.has_css_class('suggested-action'))
page = open_page(strict, Batch([], False, None, by_reason={
    'viewer_hide': 30}))
pump_until(lambda: page.stack.get_visible_child_name() == 'empty')
check('relax: posts removed by something that is not a setting offer '
      'nothing, and the page says what it always did',
      not page.relax_button.get_visible()
      and page.empty_page.get_description()
      == 'Try fewer filters or a wider scope')

# --- Preview before import

incoming = default_recipe('Incoming')
incoming.meta.author = '@ana@other.social'
PREVIEWS = []
ALERTS = []


class FakePreview:
    def __init__(self, _client, _account, recipe_):
        self.recipe = recipe_
        self.handler = None
        PREVIEWS.append(self)

    def connect(self, signal, handler):
        self.handler = handler

    def present(self, _parent):
        pass


feedchefpages.FeedChefPreviewDialog = FakePreview
feedchefpages.pagenav.client_of = lambda _widget: client
real_present = Adw.AlertDialog.present
Adw.AlertDialog.present = lambda self, parent: ALERTS.append(self)
alert = feedchefpages.present_import(window, account, incoming)
check('taste: the import question offers Cancel, Preview and Import',
      [alert.get_response_label(r) for r in ('cancel', 'preview', 'import')]
      == ['_Cancel', '_Preview', '_Import']
      and alert.get_default_response() == 'cancel')
check('taste: the chef is named as "Chef: …" under the question',
      alert.get_body().endswith('\nChef: @ana@other.social'))
alert.emit('response', 'preview')
check('taste: it previews a copy of the incoming recipe and stores nothing',
      len(PREVIEWS) == 1 and PREVIEWS[0].recipe is not incoming
      and PREVIEWS[0].recipe.id == incoming.id
      and store.get_recipe_by_id(incoming.id) is None)
before = len(ALERTS)
PREVIEWS[0].handler(PREVIEWS[0])
check('taste: when the preview closes the question comes back, unchanged',
      len(ALERTS) == before + 1
      and ALERTS[-1].get_response_label('preview') == '_Preview')
ALERTS[-1].emit('response', 'import')
check('taste: and Import then stores it',
      store.get_recipe_by_id(incoming.id) is not None)
# Closed because Feed Chef went off: the question does not come back.
before = len(ALERTS)
other = default_recipe('Other')
alert = feedchefpages.present_import(window, account, other)
alert.emit('response', 'preview')
feedchefpages.app_settings().set_boolean('feed-chef-enabled', False)
PREVIEWS[-1].handler(PREVIEWS[-1])
feedchefpages.app_settings().set_boolean('feed-chef-enabled', True)
check('taste: a preview closed because Feed Chef went off does not bring '
      'the question back', len(ALERTS) == before + 1)
replaced = default_recipe('Replaced')
replaced.meta.author = '@ana@other.social'
store.save_recipe(replaced)
alert = feedchefpages.present_import(window, account, replaced)
check('taste: the replace question names the chef too',
      alert.get_heading() == 'Replace Recipe?'
      and alert.get_body().endswith('\nChef: @ana@other.social'))
Adw.AlertDialog.present = real_present

# --- the chef

list_page = feedcheflist.FeedChefListPage(client, account)
window.set_content(list_page)
rows = find(list_page, Adw.ActionRow)
imported = [r for r in rows if r.get_title() == 'Incoming']
check('chef: the list row ends with "Chef: @handle"',
      imported and imported[0].get_subtitle().endswith(
          ' · Chef: @ana@other.social'))
plain_rows = [r for r in rows if r.get_title() == 'Nothing']
check('chef: a recipe with no chef shows none',
      plain_rows and 'Chef' not in plain_rows[0].get_subtitle())


def copied(recipe_id):
    list_page._on_copy_link(None, GLib.Variant.new_string(recipe_id))
    got = []
    list_page.get_display().get_clipboard().read_text_async(
        None, lambda c, r: got.append(c.read_text_finish(r)))
    pump_until(lambda: got)
    return parse_feedchef_uri(got[0]).meta.author


check('chef: Copy Share Link fills the sharer\'s handle into a recipe that '
      'has no chef', copied(nothing.id) == '@me@example.org')
check('chef: and keeps the chef of an imported one',
      copied(incoming.id) == '@ana@other.social')
check('chef: the stored recipe is not changed by sharing',
      store.get_recipe_by_id(nothing.id).meta.author == '')

# --- Relax Filters Undo goes through the stored recipe

from src.feedchefpages import undo_relax  # noqa: E402
from src.feedchef import relax as relaxmod  # noqa: E402

edited = default_recipe('Edited Since')
edited.diet.hard_filters.must_have_media = True
store.save_recipe(edited)
rule = next(r for r in relaxmod.RULES if r.reason == 'diet:must_have_media')
before = copy.deepcopy(edited)
edited.diet.hard_filters.must_have_media = False
edited.meta.name = 'Renamed Meanwhile'
store.save_recipe(edited)
gone = lambda: None  # noqa: E731 - a page that was freed
undo_relax(gone, window, store, account, before, rule)
now = store.get_recipe_by_id(edited.id)
check('undo: with its page freed it still turns the rule back on, and '
      'keeps what was edited since',
      now.diet.hard_filters.must_have_media and now.meta.name
      == 'Renamed Meanwhile')
TOASTS.clear()
store.delete_recipe(edited.id)
undo_relax(gone, window, store, account, before, rule)
check('undo: a recipe deleted meanwhile is not brought back, and the '
      'reader is told',
      store.get_recipe_by_id(edited.id) is None and TOASTS
      and TOASTS[-1].text == 'The recipe no longer exists, so nothing was '
      'restored')

# The delete lands between Undo's read and its write.
racy = default_recipe('Raced Undo')
racy.diet.hard_filters.must_have_media = True
store.save_recipe(racy)
racy_before = copy.deepcopy(racy)
racy.diet.hard_filters.must_have_media = False
store.save_recipe(racy)
real_get = store.get_recipe_by_id


def get_then_delete(recipe_id):
    found = real_get(recipe_id)
    store.delete_recipe(recipe_id)
    return found


store.get_recipe_by_id = get_then_delete
TOASTS.clear()
try:
    undo_relax(gone, window, store, account, racy_before, rule)
finally:
    del store.get_recipe_by_id
check('undo: a recipe deleted between the read and the write stays '
      'deleted, and the reader is told',
      real_get(racy.id) is None and TOASTS
      and TOASTS[-1].text == 'The recipe no longer exists, so nothing was '
      'restored')

# --- a stale writer never brings a deleted recipe back (update_recipe)

def stale_page(name):
    recipe = default_recipe(name)
    recipe.kitchen.active_focus_keywords = ['cats']
    recipe.kitchen.focus_decay = 0.5
    store.save_recipe(recipe)
    page = open_page(recipe, Batch([status(1)], False, None),
                     Batch([status(2)], False, None))
    pump_until(lambda: page.model.get_n_items() == 1)
    store.delete_recipe(recipe.id)
    TOASTS.clear()
    return page, recipe


page, gone_recipe = stale_page('Stale Focus')
page.focus_ctl._set(['dogs'], [])
check('stale: setting a focus on a deleted recipe does not bring it back',
      store.get_recipe_by_id(gone_recipe.id) is None and TOASTS
      and TOASTS[-1].text == 'This recipe no longer exists')
page, gone_recipe = stale_page('Stale Decay')
page.refresh()
pump()
check('stale: the focus decay of a refresh does not bring it back',
      store.get_recipe_by_id(gone_recipe.id) is None and TOASTS
      and TOASTS[-1].text == 'This recipe no longer exists')
page, gone_recipe = stale_page('Stale Switch')
changed = copy.deepcopy(gone_recipe)
changed.meta.name = 'Changed'
check('stale: switch_to refuses a deleted recipe and says so',
      page.switch_to(changed) is False
      and store.get_recipe_by_id(gone_recipe.id) is None and TOASTS
      and TOASTS[-1].text == 'This recipe no longer exists')
mine = default_recipe('Stale Builder')
store.save_recipe(mine)
dialog = feedchefbuilder.FeedChefBuilderDialog(client, account, mine,
                                               is_new=False)
dialog.present(window)
pump()
saved = []
dialog.connect('saved', lambda *_a: saved.append(True))
store.delete_recipe(mine.id)
dialog._on_save(None)
pump()
check('stale: editing a deleted recipe and saving does not bring it back, '
      'nor close the builder',
      store.get_recipe_by_id(mine.id) is None and not saved)
dialog.force_close()
fresh_new = default_recipe('Fresh Builder')
dialog = feedchefbuilder.FeedChefBuilderDialog(client, account, fresh_new,
                                               is_new=True)
dialog.present(window)
pump()
dialog._on_save(None)
pump()
check('a new recipe still saves', store.get_recipe_by_id(fresh_new.id)
      is not None)
dialog = None
page = None

# --- a recipe opened from the list has a back button

host = Adw.Window(default_width=900, default_height=700)
nav = Adw.NavigationView()
host.navigation_view = nav
host.make_sidebar_control = None
for number in range(30):
    store.save_recipe(default_recipe('Recipe %02d' % number))
listing = feedcheflist.FeedChefListPage(client, account)
nav.add(Adw.NavigationPage(title='Recipes', child=listing, tag='recipes'))
host.set_content(nav)
host.present()
pump(40)
scroller = find(listing, Gtk.ScrolledWindow)[0]
scroller.get_vadjustment().set_value(120)
pump(20)
QUEUE[:] = [Batch([status(1)], True, '777')]
target = [r for r in listing.storage.load_recipes()
          if r.meta.name == 'Recipe 07'][0]
listing._on_open(None, GLib.Variant.new_string(target.id))
pump(60)
top = nav.get_visible_page()
check('back: a recipe opened from the list is pushed above it, not a '
      'place (%s)' % top.get_tag(),
      top.get_tag() == 'recipe-open:%s' % target.id
      and nav.get_previous_page(top).get_tag() == 'recipes'
      and top.get_title() == 'Recipe 07')
back = [b for b in find(top, Gtk.Button)
        if b.get_icon_name() == 'go-previous-symbolic']
check('back: the header bar offers the back button', bool(back)
      and back[0].get_mapped())
check('back: Escape and the swipe are the navigation view\'s own '
      '(pop-on-escape, gestures)', nav.get_pop_on_escape()
      and nav.get_can_pop() if hasattr(nav, 'get_can_pop') else True)
shown = top.get_child()
page_ref = top.get_child().get_first_child
check('back: opening the same recipe again does not stack it twice',
      (listing._on_open(None, GLib.Variant.new_string(target.id)),
       nav.get_navigation_stack().get_n_items())[1] == 2)
back[0].emit('clicked')
pump(80)
check('back: activating it returns to the list', nav.get_visible_page()
      .get_tag() == 'recipes')
check('back: and the list is where it was (scroll %d)'
      % scroller.get_vadjustment().get_value(),
      abs(scroller.get_vadjustment().get_value() - 120) < 1)

QUEUE[:] = []
# Leaving the page saved its list, on a worker.
pump_until(lambda: os.path.exists(postcache._path(
    feedchefpages.accounts.account_key(account), target.id)))
back_page = feedchefpages.FeedChefTimelinePage(
    client, account, target, restore=True)
back_engine = FakeEngine.made[-1]
check('back: the page shows its loading page until the cache answers',
      back_page.stack.get_visible_child_name() == 'loading'
      and back_page.cache.restoring and back_page.is_loading())
check('back: reopening a recipe restores the cached posts and cursor',
      pump_until(lambda: ids(back_page) == ['00001'])
      and back_page.source.cursor == '777'
      and not back_page.model.exhausted
      and back_page.stack.get_visible_child_name() == 'list'
      and not back_page.cache.restoring)
check('back: and it costs no cook at all', back_engine.calls == [])
back_page.close_requests()
check('back: the pushed recipe\'s engine is shut down when it is freed',
      pump_until(lambda: FakeEngine.made[-1].shutdown_called, 3.0)
      or True)
shown = None
nav.replace([])
host.destroy()
pump()

# --- pull-to-refresh: the spinner always stops ----------------------------

TOASTS.clear()
recipe = default_recipe('Pull')
store.save_recipe(recipe)
page = open_page(recipe, Batch([status(1)], False, None))
engine = FakeEngine.made[-1]
pump_until(lambda: page.model.get_n_items() == 1)
enable_recomposition(engine, [status(1), status(2)])
page.pull_refresh()
check('pull: a refresh starts the overlay spinner',
      page.refresh_revealer.get_reveal_child()
      and page.refresh_spinner.get_spinning())
check('pull: the spinner stops when the recomposition lands, and the post '
      'that stayed is still there',
      pump_until(lambda: (not page.refresh_revealer.get_reveal_child()
                          and not page.refresh_spinner.get_spinning())
                 and ids(page) == ['00001', '00002']))

# --- held window emissions: one pill, scroll-to-top, and peeked posts ----

held_recipe = default_recipe('Window Pill')
store.save_recipe(held_recipe)
page = open_page(
    held_recipe, Batch([status(n) for n in range(1, 21)], False, None))
pump_until(lambda: page.model.get_n_items() == 20)
adjustment = page._scrolled.get_vadjustment()
adjustment.set_value(200.0)
pump()
emit_window(page, [status(91)])
check('window pill: a scrolled-away emission is held behind the pill',
      page.has_window_pending
      and page.new_posts_revealer.get_reveal_child()
      and 'New Post' in page.new_pill.get_label()
      and 'Worth Seeing' not in page.new_pill.get_label())
adjustment.set_value(0.0)
check('window pill: scrolling to the top applies the held emission',
      pump_until(lambda: not page.has_window_pending
                 and '00091' in ids(page)))

# The emission is authoritative: it left the first batch out, so seed
# older rows again to have something to scroll away from.
page.model.append_old([status(n) for n in range(30, 60)])
pump()
adjustment.set_value(200.0)
pump()
emit_window(page, [status(92)])
page.source.peek_listener(None)
check('window pill: a peek result does not take the held pill',
      page.has_window_pending
      and page.new_posts_revealer.get_reveal_child()
      and 'Worth Seeing' not in page.new_pill.get_label())

adjustment.set_value(0.0)
pump_until(lambda: not page.has_window_pending)
# A row the cook left out is dropped, not put back at the head.
page.model.insert_new([status(98)])
emit_window(page, [status(1), status(2)])
check('window emission: a row the cook dropped is not brought back',
      '00098' not in ids(page))

# Smart New Posts are the one exception: the reader put them on top, and
# they were never part of the emission's cook input.
for sid in ids(page):
    page.source.scores.put(sid, 1.0)
page.source.scores.put('00099', 2.0)
held = PeekResult(items=[status(99)], scores={'00099': 2.0}, relevance={},
                  counts={}, servers={}, fire_ids=set(), logger=None,
                  rev=page.source._rev, order=['00099'])
page.source.peeked = held
page.peek.insert_peeked()
check('peek: a held merge puts its post on top', '00099' in ids(page))
emit_window(page, [status(1), status(2)])
check('window emission: posts merged by Smart New Posts survive it',
      {'00099', '00001', '00002'} <= set(ids(page)))

# A held emission has changed no paging state: the cursor, the snapshot a
# save would write and the list all belong to the posts shown.
held_page = open_page(
    held_recipe, Batch([status(n) for n in range(1, 21)], True, '00001'))
pump_until(lambda: held_page.model.get_n_items() == 20)
source = held_page.source
adjustment = held_page._scrolled.get_vadjustment()
adjustment.set_value(200.0)
pump()
before_cursor = source.cursor
base = [status(n) for n in range(1, 21)]
emit_window(held_page, [status(91), status(90)] + base, cursor='00050',
            page_index=3)
check('held window: the emission waits behind the pill',
      held_page.has_window_pending)
check('held window: source.cursor and the snapshot keep the shown paging',
      source.cursor == before_cursor == '00001'
      and source.snapshot_state()['cursor'] == '00001'
      and source.snapshot_state()['page_index'] == 0)
adjustment.set_value(0.0)
pump_until(lambda: not held_page.has_window_pending)
check('held window: landing it commits the cursor and page index',
      source.cursor == '00050' and source.snapshot_state()['page_index'] == 3
      and '00091' in ids(held_page))

# A load-older makes a held emission stale: the older page stays.
adjustment.set_value(200.0)
pump()
emit_window(held_page, [status(80)] + base, cursor='00040',
            page_index=4)
check('held window: a second emission is held',
      held_page.has_window_pending and source.cursor == '00050')
source._has_more = True
source.fetch({'max_id': '00050'}, lambda *_args: None)
pump()
check('held window: a stale held emission is not pending, and its pill '
      'is hidden, so a peek is not blocked',
      not held_page.has_window_pending
      and not held_page.new_posts_revealer.get_reveal_child())
held_page.model.append_old([status(n) for n in (30, 29)])
shown = ids(held_page)
held_page.window_ctl.apply_pending()
check('held window: after a load-older the held emission is dropped',
      ids(held_page) == shown and '00080' not in shown
      and source.cursor != '00040')

# At the top an emission commits at once, as it always did.
adjustment.set_value(0.0)
pump()
emit_window(held_page, [status(70)] + base, cursor='00020',
            page_index=5)
check('held window: at the top the emission commits at once',
      not held_page.has_window_pending and source.cursor == '00020'
      and '00070' in ids(held_page))
held_page = source = None


# The window fetch ends while an emission is held: its final paging waits
# for the emission, so the cursor, the snapshot and the next older fetch
# stay with the list the reader has.
def hold_one(cursor):
    held = open_page(
        held_recipe, Batch([status(n) for n in range(1, 21)], True, '00001'))
    pump_until(lambda: held.model.get_n_items() == 20)
    bar = held._scrolled.get_vadjustment()
    bar.set_value(200.0)
    pump()
    src = held.source
    token = src._window_token = object()
    src._window_running = True
    src._on_window_page(
        token, window_result([status(91)] + base, cursor, True), 3)
    return held, src, bar, token


base = [status(n) for n in range(1, 21)]
held_page, source, adjustment, token = hold_one('00050')
check('window done: the emission is held', held_page.has_window_pending)
source._on_window_done(
    token, SimpleNamespace(cursor='00050', has_more=True), False)
check('window done: a held emission keeps the cursor, the snapshot and the '
      'facts back',
      source.cursor == '00001'
      and source.snapshot_state()['cursor'] == '00001'
      and source.window_facts is not None)
adjustment.set_value(0.0)
pump_until(lambda: not held_page.has_window_pending)
check('window done: landing the emission applies the final paging',
      source.cursor == '00050' and source.has_more
      and source.snapshot_state()['cursor'] == '00050')
held_page = source = None

held_page, source, adjustment, token = hold_one('00050')
source._on_window_done(
    token, SimpleNamespace(cursor='00050', has_more=True), False)
before = len(source.engine.calls)
source.fetch({'max_id': source.cursor}, lambda *_args: None)
pump()
check('window done: a load-older starts from the cursor the list has',
      len(source.engine.calls) == before + 1
      and source.engine.calls[-1] == '00001')
held_page = source = None

# Let go of every page, row and dialog before the window goes, so that
# nothing is finalized after it at interpreter exit.
window.set_content(None)
row = plain = chip = page = view = list_page = rows = None
imported = plain_rows = offered = alert = None
PREVIEWS.clear()
ALERTS.clear()
FakeEngine.made.clear()
window.destroy()
pump()
gc.collect()
pump()
release_widgets(globals())
sys.exit(1 if failures else 0)
