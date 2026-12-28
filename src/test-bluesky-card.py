#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A bridged Bluesky quote renders natively in the timeline from the
Mastodon card alone, and its thread page builds from an AppView fixture.

No network: the Bluesky module is replaced by recorders, and texture loads
are replaced so they can be completed by hand.  Exits 77 without a
display."""

import os
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import copy
import gc
import sys

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gdk, GLib, Gio, Gtk

if not os.environ.get('DISPLAY') \
        and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available')
    sys.exit(77)

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

import importlib.util

_spec = importlib.util.spec_from_file_location(
    'bskyfixtures', os.path.join(srcdir, 'test-bskyfixtures.py'))
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

Adw.init()

from src import bluesky, blueskycard, blueskythread
from src import (appsettings, linkrouting, mediacache, pagenav,
                 statusrow, timelinedata)
from src.mediabox import CardPreview

failures = []


def check(name, condition, detail=''):
    print(('ok - ' if condition else 'FAIL - ') + name
          + ('' if condition else ' %s' % (detail,)))
    if not condition:
        failures.append(name)


class _Client:
    token = None
    instance_info = None


# Recorders: any call into the Bluesky module is a network request.
calls = []


def _record(name):
    def recorder(*args, **kwargs):
        calls.append(name)
        return {'cancellable': None}
    return recorder


for _name in ('get_thread_async', 'resolve_handle_async', '_get_json'):
    setattr(bluesky, _name, _record(_name))

# Texture loads are held until the test completes them.
loads = []
avatar_loads = []
mediacache._TextureCache.load = classmethod(
    lambda cls, url, picture, cover=None: loads.append((url, picture)))
mediacache.AvatarCache.load = classmethod(
    lambda cls, avatar, account: avatar_loads.append((avatar, account)))
blueskycard._TextureCache.load = mediacache._TextureCache.load
blueskycard.AvatarCache.load = mediacache.AvatarCache.load


def texture(size=64):
    return Gdk.MemoryTexture.new(
        size, size, Gdk.MemoryFormat.R8G8B8A8,
        GLib.Bytes.new(bytes(size * size * 4)), size * 4)


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def text_of(view):
    buf = view.get_buffer()
    return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)


def height(widget, width=600):
    return widget.measure(Gtk.Orientation.VERTICAL, width)[1]


def bind(status):
    row = statusrow.StatusRow()
    item = timelinedata.StatusItem(copy.deepcopy(status))
    row.bind(item, _Client())
    return row, item


settings = appsettings.settings()
settings.set_boolean('bluesky-native', True)

# AC1: the live-shaped status.
row, item = bind(fx.STATUS)
card = row.card_box.get_first_child()
check('card box is visible', row.card_box.get_visible())
check('live status renders a BlueskyQuoteCard',
      isinstance(card, blueskycard.BlueskyQuoteCard), type(card))
labels = [w.get_label() for w in walk(card) if isinstance(w, Gtk.Label)]
check('card shows the author name', 'o que ta acontecendo aqui' in labels,
      labels)
check('card shows the handle', '@acordeitarde.bsky.social' in labels,
      labels)
check('card shows the description', fx.CARD['description'] in labels)
check('avatar is loaded from card.image',
      [a[1] for a in avatar_loads if a[1].get('avatar') == fx.CARD['image']],
      avatar_loads)
check('body has no RE: line', 'RE:' not in text_of(row.content),
      text_of(row.content))
check('body keeps the text', 'Orkut' in text_of(row.content))

# AC5: indicator and menu item.
check('bridged post shows the Bluesky indicator',
      row.bluesky_label is not None and row.bluesky_label.get_visible())


def menu_labels(menu):
    out = []
    for index in range(menu.get_n_items()):
        label = menu.get_item_attribute_value(index, 'label', None)
        if label is not None:
            out.append(label.get_string())
        link = menu.get_item_link(index, 'section')
        if link is not None:
            out += menu_labels(link)
    return out


entries = menu_labels(row._overflow._build_menu(item))
check('bridged post has View on Bluesky in its menu',
      'View on Blue_sky' in entries, entries)
mnemonics = [e.split('_', 1)[1][0].lower() for e in entries if '_' in e]
check('View on Blue_sky access key is unique in the menu',
      mnemonics.count('s') == 1, mnemonics)

native = copy.deepcopy(fx.STATUS)
native['account']['acct'] = 'someone@mastodon.social'
native['uri'] = 'https://mastodon.social/users/someone/statuses/1'
native_row, native_item = bind(native)
check('non-bridged post has no indicator',
      getattr(native_row, 'bluesky_label', None) is None
      or not native_row.bluesky_label.get_visible())
check('non-bridged post has no menu item',
      'View on Blue_sky' not in menu_labels(
          native_row._overflow._build_menu(native_item)))

# A changed emission keeps the card widget.
item.emit('changed')
check('a changed emission keeps the same card',
      row.card_box.get_first_child() is card)

# AC2: nothing so far touched Bluesky.
check('binding rows made no Bluesky call', calls == [], calls)

# The row height is final at bind time.
before = height(row)
for avatar, _account in avatar_loads:
    avatar.set_custom_image(texture())
check('row height unchanged after the avatar loads',
      height(row) == before, (before, height(row)))
wide = copy.deepcopy(fx.STATUS)
wide['card'].update(width=1200, height=630)
wide_row, _wide_item = bind(wide)
wide_card = wide_row.card_box.get_first_child()
check('a wide card image makes a picture card',
      isinstance(wide_card, blueskycard.BlueskyQuoteCard)
      and wide_card.data['picture'] == fx.CARD['image'])
before = height(wide_row)
for _url, picture in loads:
    picture.set_paintable(texture(300))
check('row height unchanged after the picture loads',
      height(wide_row) == before, (before, height(wide_row)))

# Posts that show attachments keep their line and get no card.
with_media = copy.deepcopy(fx.STATUS)
with_media['media_attachments'] = [
    {'id': '1', 'type': 'image', 'url': 'https://example.org/a.png'}]
media_row, _ = bind(with_media)
check('with attachments the RE: line stays',
      'RE:' in text_of(media_row.content))

# A quoted post whose author keeps it from readers who are not signed in:
# the card says why the post has no text, instead of repeating Bluesky's
# notice as if it were the text of the post.
hidden_row, _ = bind(fx.SIGNED_OUT_STATUS)
hidden_card = hidden_row.card_box.get_first_child()
check('the card is still a Bluesky card',
      isinstance(hidden_card, blueskycard.BlueskyQuoteCard))
hidden_labels = [w.get_label() for w in walk(hidden_card)
                 if isinstance(w, Gtk.Label)]
check('the card says the post is for signed-in readers',
      'Bluesky hides this post from people who are not signed in.'
      in hidden_labels, hidden_labels)
check('the notice is not shown as the text of the post',
      fx.SIGNED_OUT_NOTICE not in hidden_labels, hidden_labels)
check('the RE: line is still dropped',
      'RE:' not in text_of(hidden_row.content))

# A post that quotes a post that quotes another: the chain is drawn.
inner = fx.record('Inner post', rkey='3in')
middle = fx.record('Middle post', rkey='3mid',
                   embeds=[fx.quote_embed(inner)])
view = blueskythread.BlueskyPostView(
    fx.post('Outer post', embed=fx.quote_embed(middle)))
cards = [w for w in walk(view) if isinstance(w, blueskycard.BlueskyQuoteCard)]
previews = [w for w in walk(view)
            if isinstance(w, blueskycard.QuotePreview)]
check('the quoted post is a card', len(cards) == 1, len(cards))
check('the quote inside the quote is drawn', len(previews) == 1,
      len(previews))
texts = [w.get_label() for w in walk(view) if isinstance(w, Gtk.Label)]
check('the nested posts show their text',
      'Middle post' in texts and 'Inner post' in texts, texts)
check('the nested post is not a button inside the button',
      bool(previews)
      and not any(isinstance(w, Gtk.Button) for w in walk(previews[0])))

# The chain stops: a quote of a quote of a quote is not drawn.
third = fx.record('Third', rkey='3t')
second = fx.record('Second', rkey='3s', embeds=[fx.quote_embed(third)])
first = fx.record('First', rkey='3f', embeds=[fx.quote_embed(second)])
deep = blueskythread.BlueskyPostView(
    fx.post('Deep', embed=fx.quote_embed(first)))
deep_previews = [w for w in walk(deep)
                 if isinstance(w, blueskycard.QuotePreview)]
check('the chain stops at two quotes', len(deep_previews) == 2,
      len(deep_previews))

# The server's preview card is its crawler at work.  When it kept none,
# the quoted post is fetched from Bluesky, and the card waits for it.
asked = []
bluesky.get_post_async = lambda actor, rkey, callback: (
    asked.append((actor, rkey, callback)) or {'cancellable': None})
no_card = copy.deepcopy(fx.STATUS)
no_card['card'] = None
quote_row, _ = bind(no_card)
pending = quote_row.card_box.get_first_child()
check('a quote without a preview card waits for Bluesky',
      isinstance(pending, blueskycard.BlueskyQuoteCard)
      and pending.data.get('pending'), pending)
check('the RE: line is dropped while the quote is on its way',
      'RE:' not in text_of(quote_row.content))
check('the quoted post is asked for by its address',
      asked and asked[0][:2] == ('did:plc:6zulsu3flxsklsaoxdsx52h4',
                                 '3mzuxm3z6nk24'), asked)
check('the server\'s card is not asked for again',
      len(asked) == 1, asked)

before = height(quote_row)
asked[0][2](fx.post_view('The quoted post', name='Bob',
                          rkey='3mzuxm3z6nk24'), None)
filled = quote_row.card_box.get_first_child()
labels = [w.get_label() for w in walk(filled) if isinstance(w, Gtk.Label)]
check('the card shows the quoted post',
      'The quoted post' in labels, labels)
check('the card names the author of the quoted post',
      '@bob.bsky.social' in labels, labels)
check('the row does not move when the post arrives',
      height(quote_row) == before, (before, height(quote_row)))

# A late answer does not land on a row that has moved on to another post.
asked.clear()
other = copy.deepcopy(fx.STATUS)
other['id'] = '116000000000000002'
moved_row, _ = bind(no_card)
moved_row.bind(timelinedata.StatusItem(other), _Client())
asked[0][2](fx.post_view('Too late'), None)
labels = [w.get_label() for w in walk(moved_row.card_box)
          if isinstance(w, Gtk.Label)]
check('a late answer does not overwrite another post\'s card',
      'Too late' not in labels, labels)

# AC3: click with the setting on pushes the thread; off opens the link.
pushed, opened = [], []
real_push = blueskythread.push_bluesky_thread
blueskythread.push_bluesky_thread = lambda widget, actor, rkey: pushed.append(
    (actor, rkey))
linkrouting.open_link = lambda widget, uri, *a, **k: opened.append(uri)
card.emit('clicked')
check('click pushes the native thread',
      pushed == [('did:plc:6zulsu3flxsklsaoxdsx52h4', '3mzuxm3z6nk24')]
      and not opened, (pushed, opened))

settings.set_boolean('bluesky-native', False)
off_row, _ = bind(fx.STATUS)
off_card = off_row.card_box.get_first_child()
check('setting off gives a CardPreview',
      isinstance(off_card, CardPreview), type(off_card))
# A preview card's remote text can have a line longer than the column
# (a crawled quote's emoji run, a long URL). It wraps inside the column
# instead of setting the card's minimum width past COLUMN_WIDTH.
long_card = CardPreview({
    'title': 'x' * 200,
    'description': ' '.join([':blobcatdance:'] * 12),
    'url': 'https://example.org/post'})
card_min = long_card.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
check('a long preview card line keeps the card within the column',
      card_min < 100, card_min)
check('setting off keeps the RE: line', 'RE:' in text_of(off_row.content))
off_card.emit('clicked')
check('setting off opens the link',
      opened == [fx.QUOTED_URL] and len(pushed) == 1, (pushed, opened))
settings.set_boolean('bluesky-native', True)

# Toggling the setting rebuilds the card on the next bind.
check('card flips back with the setting',
      isinstance(bind(fx.STATUS)[0].card_box.get_first_child(),
                 blueskycard.BlueskyQuoteCard))

# AC4: a handle is resolved before any AppView post call.
import importlib
real = importlib.reload(bluesky)
sent = []


def fake_get_json(path, params, callback):
    sent.append((path, dict(params)))
    if path.endswith('resolveHandle'):
        GLib.idle_add(callback, {'did': 'did:plc:resolved'}, None)
    else:
        GLib.idle_add(callback, {'thread': fx.thread()}, None)
    return Gio.Cancellable.new()


real._get_json = fake_get_json
results = []
real.get_thread_async('alice.bsky.social', '3abc',
                      lambda thread, error: results.append((thread, error)))
context = GLib.MainContext.default()
for _ in range(50):
    context.iteration(False)
check('a handle is resolved first',
      [p.rsplit('.', 1)[-1] for p, _ in sent] == ['resolveHandle',
                                                   'getPostThread'], sent)
check('the thread call carries the DID, never the handle',
      sent[-1][1]['uri'] == 'at://did:plc:resolved/app.bsky.feed.post/3abc'
      and 'alice' not in sent[-1][1]['uri'], sent)
check('the thread call asks for depth and parent height',
      sent[-1][1]['depth'] == 6 and sent[-1][1]['parentHeight'] == 20)
check('the callback got the thread', results and results[0][1] is None)
sent.clear()
real.get_thread_async('did:plc:ubji6txf3gdzwztlt2zegzdi', '3abc',
                      lambda thread, error: None)
for _ in range(20):
    context.iteration(False)
check('a DID is not resolved', len(sent) == 1
      and sent[0][0].endswith('getPostThread'), sent)

# The thread page, with the Bluesky module faked.
bluesky.get_thread_async = lambda actor, rkey, callback: (
    callback(fx.thread(), None) or {'cancellable': None})
page = blueskythread.BlueskyThreadPage(fx.DID, fx.RKEY)
page.load()
views = [w for w in walk(page.thread_box)
         if isinstance(w, blueskythread.BlueskyPostView)]
check('thread page shows parent, focus and two replies', len(views) == 4,
      len(views))
check('thread page is on the list', page.stack.get_visible_child_name()
      == 'list')
chain = page.thread_box.get_first_child()
check('parent chain and focus share one card',
      chain.has_css_class('thread-card')
      and isinstance(chain.get_first_child(), blueskythread.BlueskyPostView)
      and chain.get_last_child().has_css_class('thread-focused'))
check('the nested reply is nested',
      any(w.has_css_class('thread-nested') for w in walk(page.thread_box)))
check('a notFoundPost reply is a notice',
      any(isinstance(w, Gtk.Label) and w.get_label() == 'Post not found'
          for w in walk(page.thread_box)))
counts = [w.get_label() for w in walk(page.thread_box)
          if isinstance(w, Gtk.Label) and 'likes' in w.get_label()]
check('the focused post shows its counts',
      counts and '1.5K likes' in counts[0], counts)

many = fx.node(fx.post('Focus', rkey='3f'), replies=[
    fx.node(fx.post('r%d' % n, rkey='3r%d' % n)) for n in range(70)])
bluesky.get_thread_async = lambda actor, rkey, callback: (
    callback(many, None) or {'cancellable': None})
big = blueskythread.BlueskyThreadPage(fx.DID, fx.RKEY)
big.load()
shown = [w for w in walk(big.thread_box)
         if isinstance(w, blueskythread.BlueskyPostView)]
check('replies are capped at 60 and a link follows',
      len(shown) == 61 and any(
          isinstance(w, Gtk.Button)
          and w.get_label() == 'More Replies on Bluesky'
          for w in walk(big.thread_box)), len(shown))

bluesky.get_thread_async = lambda actor, rkey, callback: (
    callback(None, 'HTTP 500') or {'cancellable': None})
failed = blueskythread.BlueskyThreadPage(fx.DID, fx.RKEY)
failed.load()
check('a failure shows the error state',
      failed.stack.get_visible_child_name() == 'error')
described = {
    bluesky.UNAVAILABLE: 'This post is unavailable on Bluesky.',
    bluesky.RATE_LIMITED: 'Bluesky is busy. Try again in a moment.',
    bluesky.FAILED: 'Bluesky did not answer. Check your connection and '
                    'try again.',
    'HTTP 500': 'Bluesky did not answer. Check your connection and '
                'try again.'}
for kind, text in described.items():
    check('error %r reads %r' % (kind, text[:24]),
          blueskythread.BlueskyThreadPage._describe(kind) == text)
check('no raw HTTP text is shown', all(
    'HTTP' not in blueskythread.BlueskyThreadPage._describe(k)
    for k in described))

# Memory: a page popped while its fetch is pending is freed.
pending = []
bluesky.get_thread_async = lambda actor, rkey, callback: (
    pending.append(callback) or {'cancellable': None})
page = blueskythread.BlueskyThreadPage(fx.DID, fx.RKEY)
page.load()
ref = page.weak_ref()
del page


def freed(ref, attempts=5):
    for _attempt in range(attempts):
        gc.collect()
        if ref() is None:
            return True
    return ref() is None


check('a thread page popped mid-fetch is freed', freed(ref))
pending[0](fx.thread(), None)  # a late reply must be a no-op
check('a late reply to a freed page is ignored', True)

row, item = bind(fx.STATUS)
row_ref, card_ref = row.weak_ref(), row.card_box.get_first_child().weak_ref()
del row, item
check('a row with a Bluesky card is freed', freed(row_ref))
check('its Bluesky card is freed', freed(card_ref))

# Item 4: moderation on the focused post and on a quoted record.
ext = {'$type': 'app.bsky.embed.external#view', 'external': {
    'uri': 'https://e.com', 'title': 'T', 'thumb': 'https://e.com/t.jpg'}}
video = {'$type': 'app.bsky.embed.video#view', 'thumbnail': 'https://v/p',
         'playlist': 'https://v/p.m3u8'}
loads.clear()
shown = blueskythread.BlueskyPostView(fx.post(
    'x', embed=ext, labels=[{'val': 'porn'}]))
check('a sensitive post shows no external thumbnail', not loads, loads)
video_view = blueskythread.BlueskyPostView(fx.post(
    'x', embed=video, labels=[{'val': 'porn'}]))
check('a sensitive post shows no video poster',
      not any(isinstance(w, Gtk.Overlay) for w in walk(video_view)))
plain_video = blueskythread.BlueskyPostView(fx.post('x', embed=video))
check('a plain post shows the video poster',
      any(isinstance(w, Gtk.Overlay) for w in walk(plain_video)))
record = {'$type': 'app.bsky.embed.record#viewRecord',
          'uri': 'at://did:plc:abc/app.bsky.feed.post/3q',
          'author': fx.author(), 'value': {'text': 'q'}, 'embeds': [],
          'labels': [{'val': '!hide'}]}
hidden = blueskythread.BlueskyPostView(fx.post('x', embed={
    '$type': 'app.bsky.embed.record#view', 'record': record}))
check('a withheld quoted post is a notice, not a card',
      not any(isinstance(w, blueskycard.BlueskyQuoteCard)
              for w in walk(hidden))
      and any(isinstance(w, Gtk.Label)
              and w.get_label() == 'Bluesky hides this post from people who '
              'are not signed in.'
              for w in walk(hidden)))

# Item 6: the page asks for nothing until it is on the stack.
requests = []
bluesky.get_thread_async = lambda actor, rkey, callback: (
    requests.append((actor, rkey)) or {'cancellable': None})
quiet = blueskythread.BlueskyThreadPage(fx.DID, fx.RKEY)
check('constructing a thread page sends nothing', requests == [])


class _Window:
    def __init__(self):
        self.navigation_view = Adw.NavigationView()
        self.navigation_view.add(Adw.NavigationPage(
            child=Gtk.Label(), title='Root', tag='root'))


fake = _Window()
blueskythread.push_bluesky_thread = real_push
launched = []
pagenav.window_of = lambda widget: fake
linkrouting.launch_external = lambda widget, uri: launched.append(uri)
first = blueskythread.push_bluesky_thread(Gtk.Label(), fx.DID, 'k1')
check('pushing a thread page sends one request',
      requests == [(fx.DID, 'k1')] and first is not None, requests)
again = blueskythread.push_bluesky_thread(Gtk.Label(), fx.DID, 'k1')
check('a page already on the stack sends no request',
      again is None and len(requests) == 1, requests)
pagenav.window_of = lambda widget: None
none = blueskythread.push_bluesky_thread(Gtk.Label(), fx.DID, 'k2')
check('with no window nothing is requested, the web page opens',
      none is None and len(requests) == 1
      and launched == ['https://bsky.app/profile/%s/post/k2' % fx.DID],
      (requests, launched))

# Item 7: the menu item with the setting off never contacts Bluesky.
settings.set_boolean('bluesky-native', False)
launched.clear()
blueskycard.view_on_bluesky(Gtk.Label(), fx.DID, fx.RKEY)
check('View on Bluesky with the setting off opens the web page',
      launched == ['https://bsky.app/profile/%s/post/%s' % (fx.DID, fx.RKEY)]
      and len(requests) == 1, launched)
settings.set_boolean('bluesky-native', True)

# Item 10: cancelling stops the whole chain, even a cache hit.
statechain = []
real2 = importlib.reload(bluesky)
real2._dids['bob.test'] = 'did:plc:bob'
real2._get_json = lambda *a: statechain.append(a) or Gio.Cancellable.new()
got = []
state = real2.get_thread_async('bob.test', '3k', lambda *a: got.append(a))
real2.cancel(state)
for _ in range(20):
    context.iteration(False)
check('a cancelled cache-hit chain sends and answers nothing',
      statechain == [] and got == [], (statechain, got))
state = real2.get_thread_async('did:plc:bob', '3k', lambda *a: got.append(a))
real2.cancel(state)
statechain[0][2]({'thread': fx.thread()}, None)
check('a cancelled request never calls back', got == [])
state = real2.get_thread_async('did:plc:bob', '3k', lambda *a: got.append(a))
statechain[-1][2](['not', 'a', 'dict'], None)
check('a non-dict reply is an error, not an exception',
      got and got[-1][0] is None and got[-1][1] is not None, got)
# An unavailable quoted post is asked for once; a busy answer is not kept.
real3 = importlib.reload(bluesky)
post_requests = []
reply = [(None, real3.UNAVAILABLE)]


def fake_post_json(path, params, callback):
    post_requests.append((path, dict(params)))
    GLib.idle_add(callback, *reply[0])
    return Gio.Cancellable.new()


real3._get_json = fake_post_json
post_got = []
for _ in range(2):
    real3.get_post_async('did:plc:gone', '3gone',
                         lambda *a: post_got.append(a))
    for _ in range(20):
        context.iteration(False)
check('an unavailable quoted post answers (None, UNAVAILABLE) each time',
      post_got == [(None, real3.UNAVAILABLE)] * 2, post_got)
check('an unavailable quoted post is requested once',
      len(post_requests) == 1, post_requests)
post_requests.clear()
post_got.clear()
reply[0] = (None, real3.RATE_LIMITED)
for _ in range(2):
    real3.get_post_async('did:plc:busy', '3busy',
                         lambda *a: post_got.append(a))
    for _ in range(20):
        context.iteration(False)
check('a rate-limited answer is not remembered',
      len(post_requests) == 2
      and post_got == [(None, real3.RATE_LIMITED)] * 2,
      (post_requests, post_got))
importlib.reload(bluesky)
bluesky.get_thread_async = lambda actor, rkey, callback: {'cancellable': None}

# Item 3: the post meta line stays with the Bluesky card, in a window.
window = Gtk.Window(default_width=600, default_height=500)
meta_row, _item = bind(fx.STATUS)
window.set_child(meta_row)
window.present()
for _ in range(200):
    context.iteration(False)
check('post meta is visible with the Bluesky card',
      meta_row.post_meta.get_visible() and meta_row.post_meta.get_mapped()
      and meta_row.post_meta.get_height() > 0
      and meta_row.post_meta.get_label().startswith('Public'),
      (meta_row.post_meta.get_label(), meta_row.post_meta.get_height()))
window.destroy()

check('only the thread page reached Bluesky',
      all(name == 'get_thread_async' for name in calls) or calls == [],
      calls)

if failures:
    print('%d failure(s)' % len(failures))
    sys.exit(1)
