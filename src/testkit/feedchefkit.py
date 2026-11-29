# SPDX-License-Identifier: GPL-3.0-or-later
"""What the Feed Chef tests share: ``check`` and ``failures``, the prologue
(``bootstrap``), the main-loop helpers, the widget finders, a fake engine and
the stubs the page and builder tests install. Importing it builds no widget
and imports no Feed Chef module (the engine is imported when a fake cook
answers), so a test that needs no display can use ``check`` too. Import it
after the test has selected ``GSETTINGS_BACKEND=memory`` and put the source
tree on ``sys.path``. Never installed."""

import gc
import glob
import os
import sys
import tempfile
from types import SimpleNamespace

from gi.repository import GLib

failures = []


def check(name, condition):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s' % name)


def finish(summary=False):
    """End the test: exit 1 on any failed check, else 0."""
    if summary:
        print('%d failure(s)' % len(failures))
    sys.exit(1 if failures else 0)


def bootstrap(prefix, display=True):
    """Point XDG_DATA/STATE/CACHE_HOME at a new temporary folder (returned)
    and, for a test that builds widgets, exit 77 (skip) before any is built
    when there is no display. It also selects the Gtk 4 and Adw 1
    typelibs."""
    tmp = tempfile.mkdtemp(prefix=prefix)
    for name in ('DATA', 'STATE', 'CACHE'):
        os.environ['XDG_%s_HOME' % name] = os.path.join(tmp, name.lower())
    if display:
        import gi
        gi.require_version('Gtk', '4.0')
        gi.require_version('Adw', '1')
        if not os.environ.get('DISPLAY') \
                and not os.environ.get('WAYLAND_DISPLAY'):
            print('SKIP - no display available')
            sys.exit(77)
    return tmp


def register_app():
    """The real app's setup: the resource bundle registered and an
    application with the app id, which puts the bundled icons in the theme.
    Returns (bundles found, the application, which the test keeps)."""
    from gi.repository import Adw, Gio
    Adw.init()
    srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
    builddir = os.environ.get('BABBLE_BUILDDIR') or os.path.join(
        os.path.dirname(os.path.abspath(srcdir)), 'build')
    bundles = sorted(glob.glob(
        os.path.join(builddir, '**', 'babble.gresource'), recursive=True))
    if bundles:
        Gio.resources_register(Gio.Resource.load(bundles[0]))
    app = Adw.Application(application_id='io.github.mauriciobc.Babble',
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    return bundles, app


# --- the main loop -----------------------------------------------------------

def pump(iterations=30):
    context = GLib.MainContext.default()
    for _ in range(iterations):
        while context.iteration(False):
            pass
        GLib.usleep(2000)


def pump_until(condition, seconds=5.0):
    context = GLib.MainContext.default()
    deadline = GLib.get_monotonic_time() + int(seconds * 1e6)
    while not condition() and GLib.get_monotonic_time() < deadline:
        while context.iteration(False):
            pass
        GLib.usleep(2000)
    return condition()


def freed(ref, attempts=5, pumps=0):
    """A weak reference is dead: collect, and turn the loop *pumps* times
    between attempts when a release is deferred to it."""
    for _attempt in range(attempts):
        gc.collect()
        if pumps:
            pump(pumps)
        if ref() is None:
            return True
    return ref() is None


# --- widgets and posts -------------------------------------------------------

def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def find(widget, kind, predicate=lambda _w: True):
    return [w for w in descendants(widget)
            if isinstance(w, kind) and predicate(w)]


def release_widgets(namespace):
    """Drop every widget a test's globals still name, and collect. A page
    left to the interpreter's final collection is taken apart in an order
    Gtk can crash on; call it after the window is destroyed."""
    for name, value in list(namespace.items()):
        if hasattr(value, 'get_first_child'):
            namespace[name] = None
    gc.collect()
    pump()


def status(number, tags=(), text='post'):
    return {'id': '%05d' % number,
            'content': '<p>%s %s</p>' % (text, ' '.join(
                '#%s' % tag for tag in tags)),
            'tags': [{'name': tag} for tag in tags],
            'account': {'acct': 'user%d' % number, 'id': str(number)},
            'created_at': '2026-01-01T00:00:00.000Z'}


def full_status(number):
    """A post with a display name and a visibility, for the page tests."""
    return {'id': '%05d' % number,
            'content': '<p>post %d</p>' % number, 'tags': [],
            'account': {'acct': 'user%d' % number, 'id': str(number),
                        'display_name': 'User %d' % number},
            'visibility': 'public', 'created_at': '2026-01-01T00:00:00.000Z'}


def ids(page):
    return [page.model.get_item(i).status_id
            for i in range(page.model.get_n_items())]


class Client:
    token = None
    instance_info = None
    instance = 'https://example.org'

    def rate_limited(self):
        return False


# --- the fake engine ---------------------------------------------------------

class Logger:
    """The decision log of a fake page: a record, and the calls a merged
    or dropped peek makes of it."""

    def __init__(self, record):
        self.record = record
        self.shown = []
        self.discarded = False

    def mark_shown(self, merge, write=True):
        self.shown.append(merge)
        return True

    def writer(self):
        return lambda: None

    def discard(self):
        self.discarded = True


class Batch:
    """What one cook answers: the posts, and what the kitchen and the audit
    said about them. *logger* and *meta* replace the ones made from the
    rest. For a refresh (a peek with a head) *rescored* (scores, relevance,
    fire ids), *fresh_counts*, *overlap* (default 1) and *gap* (default False: page
    one reaches back to the list on screen) say what the engine's rescoring found; the
    default ranks every new post above the head."""

    def __init__(self, items=(), has_more=False, cursor=None, steps=(),
                 fire=(), by_reason=None, fetched=40, *, logger=None,
                 meta=None, rescored=None, fresh_counts=None, overlap=1,
                 gap=False):
        self.rescored = rescored
        self.fresh_counts = dict(fresh_counts or {})
        self.overlap = overlap
        self.gap = gap
        self.items = list(items)
        self.has_more = has_more
        self.cursor = cursor
        self.steps = list(steps)
        self.fire = list(fire)
        self.meta = meta if meta is not None else {
            'heat_steps': self.steps, 'fire': {'ids': self.fire}}
        self.logger = logger or Logger({
            'summary': {'raw_fetched': fetched,
                        'by_reason': by_reason or {}}, 'posts': []})


class FakeEngine:
    """Answers each cook with the next queued batch, on the main loop. A
    queue entry is a Batch or a plain ``(items, has_more, cursor)``.

    *shared*: the queue is the list the test refills (not a copy), and an
    empty one is answered with an empty Batch, not an empty plain page.
    *answer*: ``answer(recipe, max_id)`` gives the entry instead of the
    queue. ``fail`` makes the next cook an error."""

    made = []

    def __init__(self, queue=None, *, shared=False, answer=None):
        self.calls = []
        # What a refresh asked (a peek): its head, the ids left out and
        # whether it wanted fresh counts.
        self.peeks = []
        self.queue = queue if shared and queue is not None \
            else list(queue or [])
        self.shared = shared
        self.answer = answer
        self.fail = False
        self.cancelled = 0
        self.preloads = 0
        self.shutdown_called = False
        FakeEngine.made.append(self)

    def init_preload(self):
        self.preloads += 1

    def cancel(self):
        self.cancelled += 1

    def shutdown(self):
        self.shutdown_called = True

    def process_feed(self, recipe, *, max_id=None, on_done=None, **_kwargs):
        from src.feedchef.engine import FeedResult
        peek = _kwargs.get('peek')
        if peek:
            self.peeks.append({
                'head': _kwargs.get('head'), 'fetch_counts': _kwargs.get(
                    'fetch_counts'), 'exclude': set(
                        _kwargs.get('exclude') or ()),
                'author_counts': dict(_kwargs.get('author_counts') or {})})
        else:
            self.calls.append(max_id)
        if self.answer:
            entry = self.answer(recipe, max_id)
        elif self.queue:
            entry = self.queue.pop(0)
        else:
            entry = Batch() if self.shared else ([], False, None)
        fail = self.fail
        self.fail = False
        if not isinstance(entry, Batch):
            entry = SimpleNamespace(
                items=entry[0], has_more=entry[1], cursor=entry[2],
                meta={}, logger=None, rescored=None, fresh_counts={},
                overlap=1, gap=False)
        if fail:
            on_done = _kwargs['on_error']
            entry = RuntimeError('boom')

            def deliver():
                on_done(entry)
                return GLib.SOURCE_REMOVE
        else:
            def deliver():
                extra = {}
                if peek:
                    head = _kwargs.get('head')
                    extra = self._peek_fields(entry, head, _kwargs)
                on_done(FeedResult(
                    items=entry.items, next_page_max_id=None,
                    has_more=entry.has_more, scope_oldest_id=entry.cursor,
                    kitchen_meta=entry.meta, logger=entry.logger, **extra))
                return GLib.SOURCE_REMOVE
        GLib.idle_add(deliver)
        return 'fake'


def _peek_fields(entry, head, kwargs):
    """What the real engine adds to a peek's result: the cook's scores (the
    first new post highest), one rescoring over the head and the new posts
    when a head was given (the head keeps its order, the new posts rank
    above it unless the batch says otherwise), the fresh counts, the
    scope's overlap, and the session counts the peek ends with."""
    scores = {str(post['id']): 1000.0 - number
              for number, post in enumerate(entry.items)}
    fields = {'score_map': scores, 'overlap': getattr(entry, 'overlap', 1),
              'gap': getattr(entry, 'gap', False),
              'author_counts': dict(kwargs.get('author_counts') or {}),
              'instance_counts': dict(kwargs.get('instance_counts') or {})}
    if head is not None:
        found = getattr(entry, 'rescored', None)
        if found is None:
            every = {str(post['id']): 100.0 - number
                     for number, post in enumerate(head)}
            every.update(scores)
            from src.feedchef.rescoring import RescoreResult
            found = RescoreResult(every, None, [])
        fields['rescored'] = found
        fields['fresh_counts'] = dict(getattr(entry, 'fresh_counts', {}))
    return fields


FakeEngine._peek_fields = staticmethod(_peek_fields)


def install_ui_stubs(*, engine='copy', live=True, lists=True, toasts=True):
    """Patch what the page, list and builder tests answer themselves, after
    their imports. With *toasts* they are recorded (an Undo toast is
    answered by the test; a recorded Undo keeps its page alive, so a test
    that does not read them drops them); with *live* the builder's live
    count never runs; with *lists* the account's lists are left for the
    test to answer; *engine* ('copy' or 'shared', else None) makes pages
    cook with a FakeEngine over ``stubs.queue``. Returns the lists the
    stubs fill: ``toasts``, ``list_requests`` and ``queue``."""
    from src import feedback, feedchefbuilder, feedchefbuilderlive
    from src import feedchefpages
    # The engine is loaded now, as the tests did at their top, not at the
    # first cook: a library loaded later changed the order the process took
    # Gtk apart in at exit, and the page tests crashed there.
    import src.feedchef.engine  # noqa: F401
    stubs = SimpleNamespace(toasts=[], list_requests=[], queue=[])

    def fake_toast(_widget, text, undo=None, undo_label=None,
                   dismissed=None):
        stubs.toasts.append(SimpleNamespace(text=text, undo=undo,
                                            dismissed=dismissed))
        return stubs.toasts[-1]

    feedback.show_toast = fake_toast if toasts else (lambda *_a, **_k: None)
    if live:
        feedchefbuilderlive.make_live_cook = lambda _client, _account: \
            SimpleNamespace(request=lambda _recipe, _done, _error: None,
                            supersede=lambda: None, close=lambda: None)
    if lists:
        feedchefbuilder.pages.call_api = (
            lambda _widget, _client, _start, on_done, _heading,
            finish=None: stubs.list_requests.append(on_done))
    if engine:
        feedchefpages.make_engine = lambda *_args: FakeEngine(
            stubs.queue, shared=engine == 'shared')
    return stubs
