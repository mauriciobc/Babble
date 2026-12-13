#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef: a short scope page is not the end of the timeline.

Display-free (GLib main loop only). Mastodon drops what it cannot show
after it picks a page (a deleted post, an undone boost, a post a filter
hides), so a home page asked for 40 often comes back with fewer. Feed Chef
read any page shorter than the limit as the end: the first cook of the
reader's home recipe kept 33 of 41 posts and the list never loaded
another page. Only an empty page, or one that does not move the cursor,
ends paging now: in the pantry, the source's older cooks and the time
window's backfill. A list restored from a snapshot written before this
asks once more."""

import copy
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures

import gi

gi.require_version('Gio', '2.0')

from gi.repository import GLib

from src.feedchef import decisionlog as logmod
from src.feedchef import network_reach as reachmod
from src.feedchef.engine import FeedEngine
from src.feedchef.pantry import build_pantry, scope_has_more
from src.feedchef.recipe import Modifier, default_recipe
from src.feedchefsource import COOK_COUNT, FeedChefSource

FeedEngine.page_pause = 0.0
NOW = datetime.now(timezone.utc)
TMP = tempfile.mkdtemp(prefix='feedchef-paging-')
reachmod.set_root(os.path.join(TMP, 'reach'))
logmod.set_root(os.path.join(TMP, 'logs'))
_next = [500000]


def post(author, age):
    """A post; ids go down as the scope goes back in time."""
    _next[0] -= 1
    return {
        'id': str(_next[0]),
        'created_at': (NOW - timedelta(minutes=age)).isoformat(),
        'content': '<p>a post about the weather today</p>',
        'spoiler_text': '', 'sensitive': False, 'language': 'en',
        'favourites_count': 1, 'reblogs_count': 0, 'replies_count': 0,
        'account': {'id': author, 'acct': author}, 'tags': [],
        'media_attachments': [],
    }


def short_page(size, first_age):
    """*size* posts (fewer than the 40 asked) by six people of their own,
    so the recipe's limit of three a person removes some of them."""
    return [post('p%d-%d' % (first_age, i % 6), first_age + i)
            for i in range(size)]


class Scope:
    """The home timeline: pages answered by max_id; a cursor past the last
    page answers an empty page, as Mastodon does."""

    def __init__(self, pages):
        self.pages = pages
        self.asked = []

    def __call__(self, max_id, count):
        self.asked.append((max_id, count))
        if max_id is None:
            return copy.deepcopy(self.pages[0])
        for index, page in enumerate(self.pages):
            if min(page, key=lambda p: int(p['id']))['id'] == max_id:
                if index + 1 < len(self.pages):
                    return copy.deepcopy(self.pages[index + 1])
        return []


def pulse_home():
    """The reader's recipe: most engaging first, freshness, trending and
    three posts a person."""
    recipe = default_recipe('Pulse Home')
    recipe.kitchen.modifiers = [
        Modifier(type='diversity', max_per_cluster=3,
                 diversity_dimensions=['author']),
        Modifier(type='freshness', decay_minutes=480),
        Modifier(type='trending', growth_threshold=2.2)]
    return recipe


def run_fetch(source, params):
    out = {}
    loop = GLib.MainLoop()

    def done(_source, result, *_args):
        try:
            out['items'] = source.finish(result)
        except GLib.Error as error:
            out['error'] = error.message
        loop.quit()

    source.fetch(params, done)
    GLib.timeout_add(10000, lambda: (out.setdefault('timeout', True),
                                     loop.quit(), False)[-1])
    loop.run()
    return out


# --- 1. the pantry's rule ------------------------------------------------

page = short_page(37, 1)
check('pantry: a page shorter than the limit still has more below it',
      build_pantry(pulse_home(), scope_posts=page, count=40).has_more)
check('pantry: an empty page is the end',
      not build_pantry(pulse_home(), scope_posts=[], count=40).has_more)
oldest = min(page, key=lambda p: int(p['id']))['id']
check('pantry: a page that does not move the cursor is the end',
      not scope_has_more([p for p in page if p['id'] == oldest], oldest)
      and scope_has_more(page, None))

# --- 2. the reader's home recipe pages on past a short first page --------

pages = [short_page(37, 1), short_page(38, 100), short_page(35, 200)]
scope = Scope(pages)
engine = FeedEngine(account_key='paging', self_account_id='me',
                    fetch_scope=scope, ui_idle=lambda cb: GLib.idle_add(cb))
source = FeedChefSource(engine, pulse_home())
first = run_fetch(source, {})
items = first.get('items') or []
check('source: the first page cooks with the limit per person (%d of 37)'
      % len(items), 0 < len(items) < 37 and scope.asked[0][1] == COOK_COUNT)
check('source: ... and keeps paging after a short first page',
      source.has_more and source.cursor is not None)
seen = {p['id'] for p in items}
older = run_fetch(source, {'max_id': 'x'})
second = older.get('items') or []
check('source: the next page loads (%d posts, none shown before)'
      % len(second),
      second and not seen & {p['id'] for p in second}
      and {p['id'] for p in second} <= {p['id'] for p in pages[1]})
third = run_fetch(source, {'max_id': 'x'}).get('items') or []
check('source: ... and the one after it', third
      and {p['id'] for p in third} <= {p['id'] for p in pages[2]})
check('source: more is still possible after a short last page',
      source.has_more)
end = run_fetch(source, {'max_id': 'x'})
check('source: an empty page then ends the timeline',
      end.get('items') == [] and not source.has_more)
asked = len(scope.asked)
run_fetch(source, {'max_id': 'x'})
check('source: ... and no page is asked for after it',
      len(scope.asked) == asked)

# --- 3. a list restored from before the fix asks once more ---------------

check('restore: a snapshot says only an empty page ended its scope',
      source.snapshot_state()['end_by'] == 'empty_page')
restored = FeedChefSource(engine, pulse_home())
restored.restore_state({'cursor': '12345', 'has_more': False})
check('restore: an older snapshot that stopped at a short page asks again',
      restored.has_more and restored.cursor == '12345')
restored.restore_state({'cursor': '12345', 'has_more': False,
                        'end_by': 'empty_page'})
check('restore: ... but a list that reached an empty page stays ended',
      not restored.has_more)
restored.restore_state({'cursor': None, 'has_more': False})
check('restore: ... and one with no cursor has nothing to ask for',
      not restored.has_more)
engine.shutdown()

sys.exit(1 if failures else 0)
