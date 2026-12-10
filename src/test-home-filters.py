#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The home timeline's boost filter: the pure helper, the pages it applies
to, a page that filtering empties (which must not read as the end of the
timeline), and streamed posts. Exits 77 (skip) without a display."""

import os
# Never the user's real dconf: a test that builds a window restores the
# real stored account, and one that finds no keyring entry forgets it.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import gc
import sys

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gio, GLib, Gtk

if not os.environ.get('DISPLAY') \
        and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available for widget rendering')
    sys.exit(77)

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from src import appsettings, homefilters, timelinedata, timelinepage


failures = []


def check(name, condition):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s' % name)


def status(number):
    return {'id': '%05d' % number, 'content': '<p>post %d</p>' % number,
            'account': {'acct': 'user%d' % number, 'id': str(number)},
            'created_at': '2026-01-01T00:00:00.000Z'}


def boost(number, of):
    wrapper = status(number)
    wrapper['reblog'] = status(of)
    return wrapper


# The helper keeps originals, drops boosts, and leaves its input alone.
mixed = [status(9), boost(8, 1), status(7)]
kept = timelinedata.filter_boosts(mixed)
check('filter_boosts drops boosts only',
      [s['id'] for s in kept] == ['00009', '00007'])
check('filter_boosts leaves its input alone', len(mixed) == 3)
check('filter_boosts of nothing is nothing',
      timelinedata.filter_boosts([]) == [])

direct = dict(status(6), visibility='direct')
quoted = dict(status(5), quote={'quoted_status_id': '1'})
reply_post = dict(status(4), in_reply_to_id='2')
excluded = [status(9), direct, quoted, reply_post, boost(3, 1)]
check('Home exclusion helper removes only selected status types',
      [s['id'] for s in homefilters.filter_home_statuses(
          excluded, hide_boosts=True, hide_direct=True, hide_quotes=True,
          hide_replies=True)] == ['00009'])
check('Home exclusion helper preserves input when every filter is off',
      homefilters.filter_home_statuses(excluded) is excluded)

# The reply, quote and direct exclusions read the outer row only, matching
# the server: upstream Feed#from_redis applies its exclude_* predicates to
# the status row it fetched, and a boost wrapper carries neither
# in_reply_to_id nor quote, so a server with exclude_replies or
# exclude_quotes keeps boosts of replies and quotes. A self-reply is still
# a reply: the server's predicate (in_reply_to_id is nil OR equals the
# reader's account id, marked "TODO: beware" upstream) drops every status
# carrying in_reply_to_id in effect.
boosted_reply = boost(30, 40)
boosted_reply['reblog']['in_reply_to_id'] = '2'
boosted_quote = boost(32, 42)
boosted_quote['reblog']['quote'] = {'quoted_status_id': '1'}
boosted_plain = boost(34, 44)
check('a boost of a reply is kept when replies are hidden',
      not homefilters.home_status_hidden(boosted_reply, hide_replies=True))
check('a boost of a quote is kept when quotes are hidden',
      not homefilters.home_status_hidden(boosted_quote, hide_quotes=True))
check('a boost of a plain post stays with the other filters on',
      not homefilters.home_status_hidden(
          boosted_plain, hide_direct=True, hide_quotes=True,
          hide_replies=True))
check('a plain reply is hidden even when its author replies to themselves',
      homefilters.home_status_hidden(
          dict(status(4), in_reply_to_id='4'), hide_replies=True))
check('nested content does not trigger an unrelated exclusion',
      not homefilters.home_status_hidden(boosted_reply, hide_quotes=True)
      and not homefilters.home_status_hidden(boosted_quote, hide_replies=True)
      and all(not homefilters.home_status_hidden(
          s, hide_replies=True, hide_quotes=True, hide_direct=True)
          for s in (boosted_reply, boosted_quote, boosted_plain)))


class _Client:
    token = 'token'
    instance_info = None
    instance = 'https://example.org'

    def __init__(self, pages_, api_version=0):
        self.pages = list(pages_)
        self.params = []
        self.api_version = api_version

    def is_supported(self, minimum):
        return self.api_version >= minimum

    def rate_limited(self):
        return False

    def request_async(self, _method, _path, params=None, callback=None,
                      **_kw):
        if _path != '/timelines/home':
            return None
        self.params.append(dict(params or {}))
        callback(self, self.pages.pop(0) if self.pages else [])

    def request_finish(self, result):
        return result

    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


def home_page(client, hide_boosts, hide_direct=False, hide_quotes=False,
              hide_replies=False):
    settings = appsettings.settings()
    settings.set_boolean('hide-boosts-home', hide_boosts)
    settings.set_boolean('hide-direct-home', hide_direct)
    settings.set_boolean('hide-quotes-home', hide_quotes)
    settings.set_boolean('hide-all-replies-home', hide_replies)
    page = timelinepage.TimelinePage(client, mode='home', autoload=False)
    page.ensure_loaded()
    return page


def ids(page):
    return [page.model.get_item(i).raw['id']
            for i in range(page.model.get_n_items())
            if hasattr(page.model.get_item(i), 'raw')]


# New filters apply locally on older servers, to pages and streamed posts.
direct = dict(status(8), visibility='direct')
quoted = dict(status(7), quote={'quoted_status_id': '1'})
reply_post = dict(status(6), in_reply_to_id='2')
client = _Client([[status(9), direct, quoted, reply_post]], api_version=11)
page = home_page(client, False, hide_direct=True, hide_quotes=True,
                 hide_replies=True)
check('older servers still get locally filtered Home statuses',
      ids(page) == ['00009'])
check('older servers receive no unsupported exclusion parameters',
      not any(key.startswith('exclude_') for key in client.params[0]))
page.on_stream_update(direct)
page.on_stream_update(quoted)
page.on_stream_update(reply_post)
check('Home exclusions also filter streamed statuses',
      ids(page) == ['00009'])

# API 12 applies the same selected filters and keeps cursor params intact.
settings = appsettings.settings()
client = _Client([[status(9), direct, quoted, reply_post]], api_version=12)
page = home_page(client, True, hide_direct=True, hide_quotes=True,
                 hide_replies=True)
expected_exclusions = {
    'exclude_reblogs': 'true', 'exclude_direct': 'true',
    'exclude_quotes': 'true', 'exclude_replies': 'true'}
check('API 12 receives selected Home exclusions',
      all(client.params[0].get(key) == value
          for key, value in expected_exclusions.items()))
cursor_params = page._home_params({'max_id': '00051', 'limit': 40})
check('Home exclusions preserve reading-position cursor',
      cursor_params.get('max_id') == '00051'
      and cursor_params.get('limit') == 40
      and all(cursor_params.get(key) == value
              for key, value in expected_exclusions.items()))
for key in ('hide-direct-home', 'hide-quotes-home',
            'hide-all-replies-home'):
    settings.reset(key)

# Off: boosts stay.
page = home_page(_Client([[status(9), boost(8, 1)]]), False)
check('boosts are shown when the setting is off', len(ids(page)) == 2)

# On: the first page drops them.
page = home_page(_Client([[status(9), boost(8, 1), status(7)]]), True)
check('boosts are hidden on the first page',
      ids(page) == ['00009', '00007'])

# On: an older page of nothing but boosts moves the cursor instead of
# reading as the end of the timeline: the next page still lands.
client = _Client([[status(9)], [boost(6, 1), boost(5, 2)], [status(4)]])
page = home_page(client, True)
page.load_older()
check('paging went on past an all-boost older page', '00004' in ids(page))

# On: a refresh drops boosts too.
page = home_page(_Client([[status(9)], [boost(10, 1), status(11)]]), True)
page.refresh()
check('boosts are hidden on refresh', '00010' not in ids(page)
      and '00011' in ids(page))

# On: a streamed boost is not inserted, a streamed post is.
page = home_page(_Client([[status(9)]]), True)
page.on_stream_update(boost(12, 1))
page.on_stream_update(status(13))
check('a streamed boost is dropped', '00012' not in ids(page))
check('a streamed post is kept', '00013' in ids(page))

# Hiding replies from non-follows asks the server who the authors are.
# The real api.accounts.relationships_finish returns the first entry only
# (the profile page asks about one account), so the page has to read the
# whole list with relationships_all_finish; reading the first entry raised
# and left the page on "loading" forever.
def reply(number, author, parent=1):
    data = status(number)
    data['in_reply_to_id'] = '%05d' % parent
    data['account'] = {'acct': 'user%d' % author, 'id': str(author)}
    return data


class _RelationshipClient(_Client):
    def request_async(self, method, path, params=None, callback=None, **_kw):
        if path != '/accounts/relationships':
            return super().request_async(method, path, params=params,
                                         callback=callback, **_kw)
        callback(self, [{'id': i, 'following': i == '21'}
                        for i in params['id[]']])

    def request_finish(self, result):
        return result


appsettings.settings().set_boolean('hide-replies-non-follows', True)
client = _RelationshipClient([[status(9), reply(8, 21), reply(7, 22)]])
page = home_page(client, False)
check('a followed author reply is kept', '00008' in ids(page))
check('a reply from a stranger is hidden', '00007' not in ids(page))
check('the page left the loading state', not page.model.loading)
appsettings.settings().reset('hide-replies-non-follows')


# More unknown authors than one call takes: /accounts/relationships answers
# 40 ids a call, so a page of 45 strangers needs two, and an author past
# the first 40 must still be asked about (a followed one stays visible).
class _BatchedClient(_RelationshipClient):
    # Everyone but the first author. The server asks about a set, so which
    # 40 an unbatched lookup would pick is arbitrary: with all but one
    # followed, any author left unasked is a reply wrongly hidden.
    followed = {str(a) for a in range(102, 146)}

    def __init__(self, posts):
        super().__init__(posts)
        self.batches = []

    def request_async(self, method, path, params=None, callback=None, **_kw):
        if path != '/accounts/relationships':
            return super().request_async(method, path, params=params,
                                         callback=callback, **_kw)
        self.batches.append(list(params['id[]']))
        callback(self, [{'id': i, 'following': i in self.followed}
                        for i in params['id[]']])


appsettings.settings().set_boolean('hide-replies-non-follows', True)
authors = list(range(101, 146))                       # 45 distinct
client = _BatchedClient([[reply(200 - n, a) for n, a in enumerate(authors)]])
page = home_page(client, False)
asked = [i for batch in client.batches for i in batch]
check('45 unknown authors are asked about in batches of at most 40',
      client.batches and all(len(b) <= 40 for b in client.batches)
      and len(client.batches) == 2)
check('every one of them was asked about, once',
      sorted(asked) == sorted(str(a) for a in authors))
check('every followed author keeps their reply, whichever batch they were in',
      len(ids(page)) == 44)
check('the one stranger is hidden', '%05d' % 200 not in ids(page))
check('the page left the loading state (batched)', not page.model.loading)
appsettings.settings().reset('hide-replies-non-follows')


# The same filter, on the stream. A reply that comes off the stream has to
# be kept out of the timeline as well, and the only way to know whether the
# reader follows its author is to ask the server, as the paged path does.
# The post waits for the answer, and so do the posts behind it, so that the
# timeline keeps the order the posts arrived in.
class _HeldRelationships(_RelationshipClient):
    """A server that holds each /accounts/relationships answer."""

    def __init__(self, posts):
        super().__init__(posts)
        self.held = []

    def request_async(self, method, path, params=None, callback=None, **_kw):
        if path != '/accounts/relationships':
            return super().request_async(method, path, params=params,
                                         callback=callback, **_kw)
        self.held.append((list(params['id[]']), callback))

    def request_finish(self, result):
        # The real client raises the error it was handed; a fake that
        # returned it would hide the error path.
        if isinstance(result, GLib.Error):
            raise result
        return result

    def answer(self, index, following=(), error=False):
        if index >= len(self.held):
            # A scenario that never sent its lookup fails here, by name,
            # and the checks after it still run.
            check('lookup %d was sent before it was answered' % index, False)
            return
        ids_, callback = self.held[index]
        if error:
            callback(self, GLib.Error('lookup failed'))
        else:
            callback(self, [{'id': i, 'following': i in following}
                            for i in ids_])


def held_page(posts=None):
    client = _HeldRelationships([posts or [status(9)]])
    return client, home_page(client, False)


appsettings.settings().set_boolean('hide-replies-non-follows', True)
client, page = held_page()
page.on_stream_update(reply(10, 21))
check('a streamed reply waits for the server\'s answer',
      '00010' not in ids(page) and len(client.held) == 1)
page.on_stream_update(status(11))
page.on_stream_update(status(12))
check('the posts behind it wait too, so the order is kept',
      '00011' not in ids(page) and '00012' not in ids(page))
client.answer(0)
check('a reply from a stranger is dropped from the stream',
      '00010' not in ids(page))
check('the posts behind it land, in the order they arrived',
      [int(i) for i in ids(page)][:3] == [12, 11, 9])
check('nothing is left queued',
      not page._stream_pending and not page._stream_inflight)

client, page = held_page()
page.on_stream_update(reply(10, 21))
client.answer(0, following=('21',))
check('a streamed reply from someone the reader follows is kept',
      '00010' in ids(page))
page.on_stream_update(reply(11, 21))
check('and the next one needs no lookup: the author is known',
      '00011' in ids(page) and len(client.held) == 1)

client, page = held_page()
page.on_stream_update(boost(10, 1))
page.on_stream_update(status(11))
check('a streamed boost and a plain post are not asked about',
      not client.held and '00011' in ids(page))

# A lookup is out, and a reply by someone else arrives: its author is asked
# about next, and nothing lands before every author is known.
client, page = held_page()
page.on_stream_update(reply(10, 21))
page.on_stream_update(reply(11, 22))
check('the lookup asks about the author it knows about',
      len(client.held) == 1 and client.held[0][0] == ['21'])
client.answer(0, following=('21', '22'))
check('and the author that arrived while it was out is asked about next',
      len(client.held) == 2 and client.held[1][0] == ['22'])
check('the post queued behind the first still waits',
      '00010' in ids(page) and '00011' not in ids(page))
client.answer(1, following=('22',))
check('then both land, in order',
      [int(i) for i in ids(page)][:3] == [11, 10, 9])

# More authors than one call takes: sent in forties, landing once.
client, page = held_page()
for n in range(45):
    page._stream_pending.append(reply(300 + n, 400 + n))
page._ask_about_stream_authors()
check('streamed authors are asked about in batches of at most 40',
      len(client.held) == 1 and len(client.held[0][0]) == 40)
client.answer(0, following=('444',))
check('the next batch goes out when the first one is answered',
      len(client.held) == 2 and len(client.held[1][0]) == 5
      and '00344' not in ids(page))
client.answer(1, following=('444',))
check('a follow beyond the first 40 keeps its streamed reply',
      [i for i in ids(page) if i != '00009'] == ['00344'])

# A failed lookup drops the reply, as on the paged path.
client, page = held_page()
page.on_stream_update(reply(10, 21))
client.answer(0, error=True)
check('a streamed reply whose lookup failed is dropped',
      '00010' not in ids(page) and not page._stream_pending
      and not page._stream_inflight)
page.on_stream_update(status(11))
check('and the next post is not held up behind it', '00011' in ids(page))

# Superseded before the answer: nothing is inserted and nothing raises.
client, page = held_page()
page.on_stream_update(reply(10, 21))
page._stream_scope.begin()
raised = None
try:
    client.answer(0, following=('21',))
except Exception as error:
    raised = error
check('a superseded lookup raises nothing', raised is None)
check('and inserts nothing', '00010' not in ids(page))
check('and the queue is released',
      not page._stream_pending and not page._stream_inflight)
page.on_stream_update(reply(12, 21))
check('a later reply asks again', len(client.held) == 2)
client.answer(1, following=('21',))
check('and lands once that lookup is current', '00012' in ids(page))

# The page freed before the answer: nothing raises, nothing is inserted.
client, page = held_page()
page.on_stream_update(reply(10, 21))
model = page.model
page_ref = page.weak_ref()
del page
gc.collect()
raised = None
try:
    client.answer(0, following=('21',))
except Exception as error:
    raised = error
check('a lookup answered after its page was freed raises nothing',
      raised is None)
check('the page was freed', page_ref() is None)
check('and nothing reached its model',
      not any(hasattr(model.get_item(i), 'raw')
              and model.get_item(i).raw['id'] == '00010'
              for i in range(model.get_n_items())))

def content_of(page, number):
    for i in range(page.model.get_n_items()):
        item = page.model.get_item(i)
        if hasattr(item, 'raw') and item.raw['id'] == '%05d' % number:
            return item.raw['content']
    return None


# A held post that is deleted before the lookup answers must not land.
client, page = held_page()
page.on_stream_update(reply(10, 21))
page.on_stream_update(status(11))
page.on_stream_delete('00010')
page.on_stream_delete('00011')
client.answer(0, following=('21',))
check('held posts deleted before the answer never land',
      ids(page) == ['00009'])
check('and the queues are empty',
      not page._stream_pending and not page._stream_inflight)

# Deleted while still queued behind the lookup (not yet asked about).
client, page = held_page()
page.on_stream_update(reply(10, 21))
page.on_stream_update(reply(11, 22))
page.on_stream_delete('00011')
client.answer(0, following=('21',))
check('a post deleted while queued behind the lookup is dropped too',
      ids(page) == ['00010', '00009'] and len(client.held) == 1)

# A held boost whose original is deleted goes with it.
client, page = held_page()
page.on_stream_update(reply(10, 21))
page.on_stream_update(boost(11, 5))
page.on_stream_delete('00005')
client.answer(0, following=('21',))
check('a held boost of a deleted post is dropped',
      '00011' not in ids(page) and '00010' in ids(page))

# An edit while held: the edit wins.
client, page = held_page()
page.on_stream_update(reply(10, 21))
page.on_stream_update(status(11))
edited = status(11)
edited['content'] = '<p>EDITED</p>'
page.on_stream_status_update(edited)
client.answer(0, following=('21',))
check('a held post edited before it lands lands as edited',
      content_of(page, 11) == '<p>EDITED</p>')

# An edit that turns a held reply into a plain post: landing decides on the
# latest version, so a stranger's former reply is kept.
client, page = held_page()
page.on_stream_update(reply(10, 21))
page.on_stream_update(reply(11, 22))
page.on_stream_status_update(status(11))
client.answer(0, following=('21',))
check('a held reply edited into a plain post lands',
      '00011' in ids(page))

# And one that turns a plain post into a reply by someone nobody asked
# about: it goes to a lookup of its own and is not let through.
client, page = held_page()
page.on_stream_update(reply(10, 21))
page.on_stream_update(status(11))
page.on_stream_status_update(reply(11, 23))
client.answer(0, following=('21',))
check('a held post edited into a reply asks about its new author',
      len(client.held) == 2 and client.held[1][0] == ['23']
      and '00011' not in ids(page) and '00010' in ids(page))
client.answer(1)
check('and a stranger\'s edited reply is dropped',
      '00011' not in ids(page))

# Held, then the page starts catching up: nothing lands, the cursor stays.
for flag in ('_catching', '_resumed', '_resume_pending'):
    client, page = held_page()
    page.on_stream_update(reply(10, 21))
    cursor = page.model.newest_id
    setattr(page, flag, True)
    client.answer(0, following=('21',))
    check('held posts are dropped when %s is set by the answer' % flag,
          '00010' not in ids(page) and page.model.newest_id == cursor)
    setattr(page, flag, False)

# The filters are read again at landing.
client, page = held_page()
page.on_stream_update(reply(10, 21))
page._hide_replies_non_follows = False
client.answer(0)
check('a reply held while the filter was on lands once it is off',
      '00010' in ids(page))

# A burst lands in one update.
client, page = held_page()
calls = {'insert': 0, 'announce': 0}
real_insert = page.model.insert_new
real_announce = page._announce_new_posts


def counting_insert(statuses):
    calls['insert'] += 1
    return real_insert(statuses)


def counting_announce(count):
    calls['announce'] += 1
    return real_announce(count)


page.model.insert_new = counting_insert
page._announce_new_posts = counting_announce
page.on_stream_update(reply(10, 21))
page.on_stream_update(status(11))
page.on_stream_update(status(12))
client.answer(0, following=('21',))
check('three held posts land in arrival order',
      [int(i) for i in ids(page)][:4] == [12, 11, 10, 9])
check('with one insert and one announcement (%r)' % calls,
      calls == {'insert': 1, 'announce': 1})

# The queue is bounded: past the limit it is dropped and the page refreshes
# (min_id above what it shows), so the posts are fetched and not lost.
client, page = held_page()
page.STREAM_HOLD_LIMIT = 3
asked_before = len(client.params)
for n in range(5):
    page.on_stream_update(reply(10 + n, 21 + n))
check('past the limit the queue is dropped',
      not page._stream_pending)
check('and the page refreshes from what it shows',
      len(client.params) == asked_before + 1
      and client.params[-1].get('min_id') == '00009')
client.answer(0, following=('21',))
check('the lookup already out still lands its own post',
      ids(page)[:2] == ['00010', '00009'])

# Filter off: the reply lands without a lookup.
appsettings.settings().set_boolean('hide-replies-non-follows', False)
client, page = held_page()
page.on_stream_update(reply(10, 21))
check('with the filter off the reply lands without a lookup',
      '00010' in ids(page) and not client.held)
appsettings.settings().reset('hide-replies-non-follows')

# A page the filter left too short to scroll keeps asking for older posts:
# scrolling is what pages, and five posts fit on the screen.
def spin(milliseconds):
    loop = GLib.MainLoop()
    GLib.timeout_add(milliseconds, loop.quit)
    loop.run()


Adw.init()
older = [[status(100 - n)] for n in range(2, 8)]
client = _Client([[status(99), boost(98, 1), boost(97, 1)], *older])
page = home_page(client, True)
window = Gtk.Window(default_width=600, default_height=900)
window.set_child(page)
window.present()
spin(1500)
check('a short filtered page pages on by itself', len(client.params) > 3)
window.destroy()

# Reaching the bottom edge asks for older posts even when nothing scrolls.
client = _Client([[status(99)], [status(98)]])
page = home_page(client, False)
requests = len(client.params)
page._scrolled.emit('edge-reached', Gtk.PositionType.TOP)
check('the top edge asks for nothing', len(client.params) == requests)
page._scrolled.emit('edge-reached', Gtk.PositionType.BOTTOM)
check('reaching the bottom edge pages on',
      len(client.params) == requests + 1)

# Unfiltered, the same short first page does not trigger extra requests.
client = _Client([[status(99), status(98)], *older])
page = home_page(client, False)
window = Gtk.Window(default_width=600, default_height=900)
window.set_child(page)
window.present()
spin(800)
check('an unfiltered page makes no extra request', len(client.params) == 1)
window.destroy()

# Refresh must not lose posts. A fake server with Mastodon's real cursor
# semantics: since_id answers with the NEWEST page above the cursor (so the
# oldest posts are skipped when more than a page arrived), min_id with the
# page immediately above it. Verified against a live instance.
class _Server(_Client):
    def __init__(self, posts):
        super().__init__([])
        self.posts = list(posts)          # ascending ids

    def grow(self, posts):
        self.posts.extend(posts)

    def request_async(self, _method, _path, params=None, callback=None,
                      **_kw):
        if _path != '/timelines/home':
            return None
        params = dict(params or {})
        self.params.append(params)
        limit = int(params.get('limit', 20))
        if 'min_id' in params:
            above = [p for p in self.posts if int(p['id']) > int(params['min_id'])]
            out = above[:limit][::-1]
        elif 'since_id' in params:
            above = [p for p in self.posts if int(p['id']) > int(params['since_id'])]
            out = above[-limit:][::-1]
        elif 'max_id' in params:
            below = [p for p in self.posts if int(p['id']) < int(params['max_id'])]
            out = below[-limit:][::-1]
        else:
            out = self.posts[-limit:][::-1]
        callback(self, out)


appsettings.settings().reset('hide-replies-non-follows')
server = _Server([status(n) for n in range(1, 101)])
page = home_page(server, False)
server.grow([status(n) for n in range(101, 146)])      # 45 arrived meanwhile
page.refresh()
shown = [int(i) for i in ids(page)]
check('a refresh after 45 new posts leaves no gap',
      shown[:45] == list(range(145, 100, -1)))
check('the posts stay in server order', shown == sorted(shown, reverse=True))
check('a refresh asks min_id, never since_id',
      all('since_id' not in p for p in server.params))
check('it stops on a short page', len(server.params) == 4)

# Filters that empty a whole refresh page still move the cursor, and the
# chain ends instead of asking for the same page again.
server = _Server([status(n) for n in range(1, 21)])
page = home_page(server, True)
server.grow([boost(n, 500 + n) for n in range(21, 61)])  # 40 boosts
before = len(server.params)
page.refresh()
check('a fully filtered refresh terminates',
      len(server.params) - before == 3)
check('its cursor moved to the newest id the server sent',
      page.model.newest_id == '00060')
check('no boost got through', all(int(i) <= 20 for i in ids(page)))

# A relationship lookup that answers late. The Home reply filter asks who
# the authors of a page's replies are before the page may land, and the
# answer can arrive after something newer has taken the page's place (a
# refresh, an older page, a reload). These scenarios hold the answer until
# the test releases it, and pin what the paging guard in the _finish_*
# methods does with it: a superseded page is dropped, the busy flags and
# the bottom lock end clear, nothing is duplicated, the refresh chain ends.
# (A per-lookup generation counter used to sit around the lookup and was
# never incremented; these checks are why it was not needed.)
class _HeldClient(_Server):
    """A server whose /accounts/relationships answers wait for the test."""

    def __init__(self, posts):
        super().__init__(posts)
        self.held = []                     # [{'ids': [...], 'callback': f}]
        self.hold_timeline = False
        self.timeline_held = []            # [(callback, result, cancellable)]

    def release_timeline(self, index):
        callback, result, _cancellable = self.timeline_held[index]
        callback(self, result)

    def request_async(self, method, path, params=None, callback=None,
                      **_kw):
        if path != '/accounts/relationships':
            if self.hold_timeline and path == '/timelines/home':
                real = callback
                cancellable = _kw.get('cancellable')

                def callback(_client, result, _real=real, _c=cancellable):
                    self.timeline_held.append((_real, result, _c))
            return super().request_async(method, path, params=params,
                                         callback=callback, **_kw)
        self.held.append({'ids': list(params['id[]']), 'callback': callback})

    def request_finish(self, result):
        if isinstance(result, GLib.Error):
            raise result
        return result

    def answer(self, index, following=(), error=False):
        entry = self.held[index]
        if error:
            entry['callback'](self, GLib.Error('lookup failed'))
        else:
            entry['callback'](self, [
                {'id': i, 'following': i in following}
                for i in entry['ids']])

    def timeline_requests(self):
        return list(self.params)


def held_home(posts):
    appsettings.settings().set_boolean('hide-replies-non-follows', True)
    client = _HeldClient(posts)
    return client, home_page(client, False)


def plain(first, last):
    return [status(n) for n in range(first, last + 1)]


def flags_clear(page):
    return not page.model.loading and not page._loading_older \
        and not page._bottom_locked


def shown(page):
    return [int(i) for i in ids(page)]


# First page: while its lookup is out the model is loading, and nothing
# can supersede it (load, refresh and load_older all decline), so there is
# no stale first page to drop. The answer lands it and the page pages on.
client, page = held_home(plain(1, 58) + [reply(59, 22), reply(60, 21)])
check('first page: the lookup is out, the model is loading',
      len(client.held) == 1 and page.model.loading)
requests = len(client.timeline_requests())
page.load()
page.refresh()
page.load_older()
check('first page: load, refresh and load_older decline while it is out',
      len(client.timeline_requests()) == requests)
client.answer(0, following={'21'})
check('first page: the answer lands the followed reply, not the stranger',
      shown(page)[:3] == [60, 58, 57] and 59 not in shown(page))
check('first page: flags end clear', flags_clear(page))
# The filtered page is short, so it already topped itself up from the
# server (the strangers' lookup has been answered); one more is still
# possible.
requests = len(client.timeline_requests())
page.load_older()
check('first page: the page can page on afterwards',
      len(client.timeline_requests()) == requests + 1)

# First page, reloaded over a non-empty list: the reload's lookup is out,
# an older page (the reader at the bottom) takes its place and lands.
client, page = held_home(plain(1, 60))
client.grow([reply(61, 21), reply(62, 22)])
page.load()
check('reload: a lookup is out for the reload',
      len(client.held) == 1 and page.model.loading)
page.load_older()
check('reload: the older page went out and landed',
      21 in shown(page) and page.model.loading and not page._loading_older)
before = shown(page)
client.answer(0, following={'21'})
check('reload: the stale page is kept out of the model',
      shown(page) == before and 61 not in shown(page))
check('reload: flags end clear after the stale answer', flags_clear(page))
page.refresh()
check('reload: a refresh then completes the page normally',
      shown(page)[:2] == [61, 60] and 62 not in shown(page))
check('reload: the refresh left the flags clear', flags_clear(page))

# Older page: its lookup is out (flag set, bottom locked) when a refresh
# supersedes it. The stale answer drops the page, clears the flags, frees
# the lock, and the page can be asked for again.
client, page = held_home(plain(1, 38) + [reply(39, 21), reply(40, 22)]
                         + plain(41, 60))
check('older: the first page needs no lookup', not client.held)
page.load_older()
check('older: its lookup is out, flag set, bottom locked',
      len(client.held) == 1 and page._loading_older and page._bottom_locked)
client.grow([status(61)])
page.refresh()
check('older: a refresh took its place and landed',
      shown(page)[0] == 61 and page._loading_older and page._bottom_locked)
before = shown(page)
older_requests = [p for p in client.timeline_requests() if 'max_id' in p]
client.answer(0, following={'21'})
check('older: the stale page is kept out of the model',
      shown(page) == before)
check('older: flags end clear and the bottom lock is released',
      flags_clear(page))
page.load_older()
again = [p for p in client.timeline_requests() if 'max_id' in p]
check('older: the reader can page again, from the same cursor',
      len(again) == len(older_requests) + 1
      and again[-1]['max_id'] == '00041')
# Both authors were recorded by the stale answer (21 followed, 22 not), so
# the second try needs no new lookup and lands at once.
check('older: the second try needed no lookup', len(client.held) == 1)
check('older: the second try lands the followed reply only',
      39 in shown(page) and 40 not in shown(page) and flags_clear(page))
check('older: no duplicates', len(shown(page)) == len(set(shown(page))))

# Refresh, then a second refresh and an older page, then the first
# lookup answers. The refresh insert is idempotent; the cursor never
# goes backwards; the chain ends.
client, page = held_home(plain(1, 60))
client.grow(plain(61, 62) + [reply(63, 21), reply(64, 22)])
page.refresh()
check('refresh: a lookup is out, the model is not loading',
      len(client.held) == 1 and not page.model.loading)
page.refresh()                             # a second refresh, same page
check('refresh: the second refresh asked again with its own lookup',
      len(client.held) == 2)
page.load_older()                          # and an older page lands
older_len = len(shown(page))
client.answer(1, following={'21'})
after_second = shown(page)
check('refresh: the second answer landed the followed reply',
      64 not in after_second and 63 in after_second
      and 62 in after_second)
client.answer(0, following={'21'})
check('refresh: the late first answer adds nothing and duplicates nothing',
      shown(page) == after_second
      and len(shown(page)) == len(set(shown(page))))
check('refresh: newest_id is the newest the server sent',
      page.model.newest_id == '00064')
check('refresh: the chain ended and the flags are clear',
      page._refresh_chain == 0 and flags_clear(page))
# The fake server is deterministic: 40 posts are shown once the older page
# has landed, then 61, 62 and 63 join them; 64 is a stranger's reply.
check('refresh: the list is in server order',
      shown(page) == sorted(shown(page), reverse=True)
      and older_len == 40 and len(shown(page)) == 43)
sent = len(client.timeline_requests())
page.refresh()
check('refresh: the next refresh asks above the new cursor',
      client.timeline_requests()[-1].get('min_id') == '00064'
      and len(client.timeline_requests()) == sent + 1)

# A refresh that is a full page continues the chain; the late answer of a
# superseded refresh must not run the chain twice past the cap, and must
# end it.
client, page = held_home(plain(1, 20))
client.grow(plain(21, 38) + [reply(39, 21), reply(40, 22)])   # a full page
page.refresh()
page.refresh()
check('refresh chain: two lookups out for the same full page',
      len(client.held) == 2)
client.answer(0, following={'21'})
check('refresh chain: the stale first answer is ignored',
      39 not in shown(page) and 40 not in shown(page)
      and page._refresh_chain == 0)
client.answer(1, following={'21'})
check('refresh chain: the current answer lands and continues once',
      39 in shown(page) and 40 not in shown(page)
      and len(shown(page)) == len(set(shown(page))))
requests = len(client.timeline_requests())
check('refresh chain: it ended (cursor past the page, no request left)',
      page._refresh_chain == 0 and flags_clear(page)
      and page.model.newest_id == '00040')
check('refresh chain: a quiet server ends it with a short page',
      client.timeline_requests()[-1].get('min_id') == '00040'
      and requests == 4)   # first page, two refreshes, one chain step

# Two lookups answering in the opposite order from which they were sent.
# The fake answers differently for author 21 on purpose (a stranger to the
# second request, followed to the first request's late answer). That can only
# happen on a server if a follow or unfollow lands between the two lookups.
# The check pins that a late answer causes no duplicate and no hang, and that
# the relationship table takes the last answer to arrive; it does not claim
# that either answer is the right one.
client, page = held_home(plain(1, 60))
client.grow([reply(61, 21)])
page.refresh()                             # R1, lookup 0
page.refresh()                             # R2, lookup 1
client.answer(1, following=())            # R2 first: 21 is a stranger
check('opposite order: the later answer hid the reply',
      shown(page)[0] == 60 and page.model.newest_id == '00061')
client.answer(0, following={'21'})         # then R1 says 21 is followed
check('opposite order: the stale earlier refresh is ignored',
      shown(page)[0] == 60 and 61 not in shown(page) and page.model.newest_id == '00061'
      and len(shown(page)) == len(set(shown(page))))
check('opposite order: flags clear, chain ended',
      flags_clear(page) and page._refresh_chain == 0)

client, page = held_home(plain(1, 38) + [reply(39, 21), reply(40, 22)]
                         + plain(41, 60))
page.load_older()                          # older, lookup 0
client.grow([reply(61, 22)])
page.refresh()                             # refresh, lookup 1
client.answer(1, following={'22'})
check('opposite order: the refresh landed first',
      shown(page)[0] == 61)
client.answer(0, following={'21'})
check('opposite order: the older answer, late, is dropped cleanly',
      39 not in shown(page) and flags_clear(page))

# A failed late lookup, on each path: the page is filtered with what is
# known (strangers hidden) or dropped when superseded, and nothing hangs.
client, page = held_home(plain(1, 58) + [reply(59, 22), reply(60, 21)])
client.answer(0, error=True)
check('failed lookup, first page: lands with the strangers hidden',
      shown(page)[:2] == [58, 57] and flags_clear(page))

client, page = held_home(plain(1, 60))
client.grow([reply(61, 21)])
page.load()
page.load_older()
client.answer(0, error=True)
check('failed lookup, superseded reload: dropped, flags clear',
      61 not in shown(page) and flags_clear(page))

client, page = held_home(plain(1, 38) + [reply(39, 21), reply(40, 22)]
                         + plain(41, 60))
page.load_older()
client.answer(0, error=True)
check('failed lookup, older page: lands, strangers hidden, lock free',
      39 not in shown(page) and 38 in shown(page) and flags_clear(page))
page.load_older()
check('failed lookup, older page: the reader pages on',
      len(client.timeline_requests()) > 2)

client, page = held_home(plain(1, 38) + [reply(39, 21), reply(40, 22)]
                         + plain(41, 60))
page.load_older()
client.grow([status(61)])
page.refresh()
client.answer(0, error=True)
check('failed lookup, superseded older page: dropped, flags clear',
      38 not in shown(page) and flags_clear(page))

client, page = held_home(plain(1, 60))
client.grow([reply(61, 21), reply(62, 22)])
page.refresh()
client.answer(0, error=True)
check('failed lookup, refresh: lands, strangers hidden, chain ended',
      shown(page)[0] == 60 and 61 not in shown(page)
      and page.model.newest_id == '00062'
      and page._refresh_chain == 0 and flags_clear(page))

client, page = held_home(plain(1, 60))
client.grow([reply(61, 21)])
page.refresh()
page.refresh()
client.answer(1, following={'21'})
client.answer(0, error=True)
check('failed lookup, superseded refresh: nothing lost, no duplicate',
      shown(page)[0] == 61 and len(shown(page)) == len(set(shown(page)))
      and page._refresh_chain == 0 and flags_clear(page))

# The refresh chain must end by the path the refresh actually took. A
# refresh chain that has run (a full page continued it) and then ends on a
# short, non-empty page whose lookup answers late ends in
# _finish_refresh_loaded; the empty-page path resets the counter too, so
# only a short page with posts pins this one. _pull_done is the hook the
# pull-to-refresh spinner hangs on: it runs once per chain end.
client, page = held_home(plain(1, 20))
pulled = []
page._pull_done = lambda: pulled.append(True)
client.grow(plain(21, 40))                       # a full page, no replies
client.grow(plain(41, 42) + [reply(43, 21)] + plain(44, 45))   # short
page.refresh()
check('chain end: the full page continued the chain; the short page waits '
      'for its lookup',
      page._refresh_chain == 1 and len(client.held) == 1
      and shown(page)[0] == 40 and not pulled)
client.answer(0, following={'21'})
check('chain end: a short non-empty last page lands',
      shown(page)[:6] == [45, 44, 43, 42, 41, 40])
check('chain end: the chain ended (counter reset, spinner hook ran once)',
      page._refresh_chain == 0 and pulled == [True])
sent = len(client.timeline_requests())
client.grow([status(46)])
page.refresh()
check('chain end: the next refresh can start',
      len(client.timeline_requests()) == sent + 1
      and client.timeline_requests()[-1].get('min_id') == '00045'
      and shown(page)[0] == 46 and flags_clear(page))

# A refresh whose own response is superseded ends the chain too (the
# hook runs, the flags clear) instead of leaving a pull spinner running.
client, page = held_home(plain(1, 60))
pulled = []
page._pull_done = lambda: pulled.append(True)
client.hold_timeline = True
client.grow([status(61)])
page.refresh()                                   # response held
check('superseded refresh: its response is out, the model is loading',
      len(client.timeline_held) == 1 and page.model.loading and not pulled)
page.load_older()                                # takes its place
check('superseded refresh: its HTTP call was cancelled',
      client.timeline_held[0][2] is not None
      and client.timeline_held[0][2].is_cancelled())
check('superseded refresh: the older request owns its loading flag',
      page._loading_older and len(client.timeline_held) == 2)
client.release_timeline(0)                       # the stale refresh answers
check('superseded refresh: the stale page is dropped',
      61 not in shown(page))
check('superseded refresh: pending older request stays marked busy',
      page._loading_older and not page.model.loading)
client.release_timeline(1)                       # the older page now answers
check('superseded refresh: the chain ended (spinner hook ran once)',
      pulled == [True] and page._refresh_chain == 0)
check('superseded refresh: flags clear after the owned request ends',
      not page.model.loading and not page._loading_older)
appsettings.settings().reset('hide-replies-non-follows')

# Streamed posts that arrive while the first page is still out must not
# seed oldest_id or land under the page (they would invert order and make
# load_older ask max_id of the streamed id).
appsettings.settings().set_boolean('hide-boosts-home', False)
appsettings.settings().set_boolean('hide-replies-non-follows', False)
client = _HeldClient(plain(1, 5))
client.hold_timeline = True
page = timelinepage.TimelinePage(client, mode='home', autoload=False)
page.ensure_loaded()
check('stream-before-first: the first page is out on an empty list',
      len(client.timeline_held) == 1 and page.model.loading
      and page.model.get_n_items() == 0 and page.model.oldest_id is None)
page.on_stream_update(status(99))
check('stream-before-first: the streamed post is held, not inserted',
      page.model.get_n_items() == 0 and page.model.oldest_id is None
      and len(page._first_stream) == 1)
client.release_timeline(0)
check('stream-before-first: the first page owns oldest_id',
      page.model.oldest_id == '00001')
check('stream-before-first: the streamed post lands on top',
      ids(page)[0] == '00099' and ids(page)[-1] == '00001')
check('stream-before-first: oldest_id stays the first page\'s',
      page.model.oldest_id == '00001' and not page._first_stream)
# A delete while held drops the post before flush.
client = _HeldClient(plain(1, 3))
client.hold_timeline = True
page = timelinepage.TimelinePage(client, mode='home', autoload=False)
page.ensure_loaded()
page.on_stream_update(status(50))
page.on_stream_delete('00050')
client.release_timeline(0)
check('stream-before-first: a deleted held post never lands',
      '00050' not in ids(page) and not page._first_stream)
# A failed first page discards held streams.
client = _HeldClient([])
client.hold_timeline = True
page = timelinepage.TimelinePage(client, mode='home', autoload=False)
page.ensure_loaded()
page.on_stream_update(status(70))
# Force the held callback to raise a GLib.Error through finish.
held_cb, held_result, _c = client.timeline_held[0]
page._finish = lambda _result: (_ for _ in ()).throw(
    GLib.Error('offline', 'g-io-error-quark',
               int(Gio.IOErrorEnum.FAILED)))
held_cb(client, held_result)
check('stream-before-first: a failed first page discards the hold',
      not page._first_stream
      and page.stack.get_visible_child_name() == 'error')
appsettings.settings().reset('hide-boosts-home')
appsettings.settings().reset('hide-replies-non-follows')

# Only the home timeline is filtered.
appsettings.settings().set_boolean('hide-boosts-home', True)
public = timelinepage.TimelinePage(_Client([]), mode='public',
                                   autoload=False)
check('the public timeline is not filtered', not public._hide_boosts)

appsettings.settings().reset('hide-boosts-home')
if failures:
    print('%d failed' % len(failures))
    sys.exit(1)
