# SPDX-License-Identifier: GPL-3.0-or-later
"""A recipe page's post cache: restore on open, save while it is shown.

``postcache`` keeps the files; this controller (owned by the page, holding
it weakly, like the peek) decides when to read and write them, and keeps
all of that work off the main thread:

* **Restore.** A page opened with ``restore=True`` shows its loading page
  while a worker reads the snapshot. A hit fills the list without a
  request; a miss, a damaged file, or a snapshot the source cannot take
  starts the cook the page would have started anyway. A cook that starts
  meanwhile (a refresh, an edit of the recipe) wins: the answer is dropped.
* **Save.** Anything that changes the list (a page, a window emission, a
  stream delete, a merged peek) asks for a save, debounced to one a second;
  the page leaving the screen saves at once, which also catches what is
  not a change of the list (a favourite, a boost, an edit). The main thread
  only gathers references to the posts and the source's paging state; the
  worker encodes and writes. One write is in flight at a time, and a
  request that arrives meanwhile runs when it ends.
* **Nothing worth keeping is kept.** An empty list, a list past
  ``postcache.MAX_POSTS``, an error page and an A/B arm's page forget the
  snapshot instead of saving it.
"""

import logging
import time
from dataclasses import asdict
from functools import partial

from gi.repository import GLib

from . import accounts, backgroundwork, postcache
from .feedchef.smartmerge import PEEK_INTERVAL_S
from .feedchefcontroller import PageController, guarded
from .feedchefsource import viewer_hides
from .timelinedata import BoostCarouselItem
from .weakconnect import connect_weak, weak_method

_log = logging.getLogger('babble.feedchef')

# How long a change waits for another before the list is written.
DEBOUNCE_MS = 1000


def _write_job(key, posts, state, saved_at, epoch):
    """On the worker: encode and write one snapshot, then prune. A dict
    the main thread changed while it was being encoded raises RuntimeError
    or ValueError; that is tried once more."""
    account, recipe_id, fingerprint = key
    if postcache.epoch(account, recipe_id) != epoch:
        return None
    write = partial(postcache.save, account, recipe_id, fingerprint,
                    {'posts': posts, 'source': state}, saved_at=saved_at,
                    epoch=epoch)
    try:
        return write()
    except (RuntimeError, ValueError) as error:
        _log.debug('feedchef: cache encode failed (try 1): %s', error)
    try:
        return write()
    except (RuntimeError, ValueError) as error:
        _log.debug('feedchef: cache encode failed (try 2): %s', error)
        raise


class CacheController(PageController):
    """What ``FeedChefTimelinePage`` adds for the post cache (a controller
    the page owns, not a mixin)."""

    def __init__(self, page):
        super().__init__(page)
        # Bumped by every cook: the answer of a restore started before it
        # is dropped.
        self._generation = 0
        self._restore_generation = None
        self._closed = False
        # A save was asked for while the restore was out.
        self._wanted = False
        # What the last write (or the restore) held: see ``_signature``.
        self._last_signature = None
        # The age of a list restored from the cache, kept by every save
        # until a cook replaces the list.
        self._saved_at = None
        self._debounce = 0
        self._writing = False
        self._dirty = False
        # Set while the controller itself changes the list.
        self._quiet = False
        connect_weak(page.model, 'items-changed', self._on_items_changed)
        connect_weak(page, 'unmap', self.flush)
        # A window fetch that ends changes the paging with no new post.
        page.source.window_end_listener = weak_method(self.schedule)

    @property
    def restoring(self):
        return self._restore_generation is not None

    # Keys

    @staticmethod
    def _key(page):
        # The recipe's identity without its name and other metadata: a
        # rename keeps the cache, any other edit cooks afresh.
        data = asdict(page.recipe)
        data.pop('meta', None)
        return (accounts.account_key(page.account), page.recipe.id,
                postcache.fingerprint(data))

    # Restore

    @guarded
    def restore(self):
        """Read the snapshot on a worker. The page shows 'loading' until
        it answers."""
        page = self.owner
        key = self._key(page)
        self._restore_generation = self._generation
        page.stack.set_visible_child_name('loading')
        backgroundwork.run_in_thread(
            partial(postcache.load, *key),
            weak_method(self._on_restored))

    @guarded
    def _on_restored(self, snapshot, error):
        page = self.owner
        if self._restore_generation != self._generation or self._closed:
            # A cook started meanwhile (or the page was closed).
            return
        self._restore_generation = None
        if page.scope_closed or page._load_started:
            self._save_missed()
            page.refresh_ctl.load_ended()
            return
        if error is not None:
            _log.debug('feedchef: cache read failed: %s', error)
        applied = False
        if snapshot is not None:
            try:
                applied = self._apply(page, snapshot)
            except Exception as failure:
                # Valid JSON that is not a snapshot of this source: a
                # miss, and the file goes, so it cannot fail again.
                _log.debug('feedchef: cache snapshot unusable: %r', failure)
                page.model.clear()
        if not applied:
            if snapshot is not None:
                postcache.forget(*self._key(page)[:2])
            page.ensure_loaded()
            return
        page.refresh_ctl.load_ended()
        age = time.time() - self._saved_at
        if age > PEEK_INTERVAL_S:
            # The list is older than a peek interval: look for new posts
            # now instead of waiting for the timer.
            page.peek.on_auto_refresh()

    def _save_missed(self):
        """A save was asked for while the restore was out and nothing
        applies it now: ask again."""
        if self._wanted:
            self._wanted = False
            self.schedule()

    def _apply(self, page, snapshot):
        # The filters the reader has now: a rule added on another client
        # since the snapshot was written hides its posts as well.
        posts = [post for post in snapshot['posts']
                 if not viewer_hides(post)]
        if not posts:
            return False
        state = snapshot.get('source') or {}
        self._quiet = True
        try:
            page.source.restore_state(state)
            page.model.replace_ordered(posts)
        finally:
            self._quiet = False
        page.model.exhausted = not bool(
            page.source.cursor and state.get('has_more'))
        page.model.loading = False
        page._load_started = True
        self._saved_at = snapshot['saved_at']
        self._wanted = False
        self._last_signature = self._signature(page)
        page.stack.set_visible_child_name('list')
        page._sync_empty()
        page.focus_ctl.update_ui()
        return True

    # Save

    def cooking(self):
        """A cook starts: a restore still out no longer applies, and the
        list it makes is fresh."""
        self._generation += 1
        self._restore_generation = None
        self._saved_at = None
        self._last_signature = None
        self._save_missed()

    def refreshed(self):
        """A refresh merged new posts into the list: it is as fresh as
        a cook now, not as old as the snapshot it was restored from."""
        self._saved_at = None

    @staticmethod
    def _signature(page):
        """What a save would write that can change without the list
        changing (a favourite, a boost, an edit, the counts), so a page
        nobody touched is not written again when it is left."""
        rows = []
        for item in page.model:
            raw = getattr(item, 'raw', None) or {}
            inner = raw.get('reblog') or raw
            rows.append(tuple(
                (source.get(name) for source in (raw, inner)
                 for name in ('id', 'favourited', 'reblogged', 'bookmarked',
                              'edited_at', 'favourites_count',
                              'reblogs_count', 'replies_count'))))
        source = page.source
        return (source.cursor, source.has_more, source.stalled, tuple(rows))

    def _on_items_changed(self, *_args):
        if not self._quiet:
            self.schedule()

    @guarded
    def schedule(self, *_args):
        """Ask for a save in a second (one timer, however many changes)."""
        page = self.owner
        if self.restoring and not self._closed:
            # Not lost: asked again if the restore does not apply it.
            self._wanted = True
        if self._closed or self._debounce or self.restoring \
                or page.scope_closed:
            return
        self._debounce = GLib.timeout_add(
            DEBOUNCE_MS, weak_method(self._on_debounce))

    def _on_debounce(self):
        self._debounce = 0
        self.flush()
        return GLib.SOURCE_REMOVE

    def _cancel_debounce(self):
        if self._debounce:
            GLib.source_remove(self._debounce)
            self._debounce = 0

    @guarded
    def flush(self, *_args):
        """Save the list as it is now (or forget it, when it is not worth
        keeping)."""
        page = self.owner
        self._cancel_debounce()
        if self._closed or self.restoring or page.scope_closed \
                or not page._load_started:
            # Nothing was loaded or restored yet, so there is nothing to
            # say about the snapshot on disk.
            return
        if page.is_loading():
            # A cook or an older page is out: the list is half of what it
            # will be, and the good snapshot on disk must not go for it.
            # The page asks again when the page lands.
            return
        if self._writing:
            # Decided when the write in flight ends.
            self._dirty = True
            return
        key = self._key(page)
        source = page.source
        posts = []
        if source.cacheable and page.stack.get_visible_child_name() != 'error':
            for item in page.model:
                if isinstance(item, BoostCarouselItem):
                    posts.extend(item.wrappers)
                else:
                    posts.append(item.raw)
        if not posts or len(posts) > postcache.MAX_POSTS:
            self._last_signature = None
            postcache.forget(*key[:2])
            return
        signature = self._signature(page)
        if signature == self._last_signature:
            # Nothing changed since the last write: nothing to write.
            return
        self._last_signature = signature
        self._writing = True
        backgroundwork.run_in_thread(
            partial(_write_job, key, posts, source.snapshot_state(),
                    self._saved_at, postcache.epoch(*key[:2])),
            weak_method(self._on_written))

    def _on_written(self, _path, error):
        self._writing = False
        if error is not None:
            _log.debug('feedchef: cache write failed: %s', error)
            # Nothing was written: the next flush tries again.
            self._last_signature = None
        if self._dirty and not self._closed:
            self._dirty = False
            self.flush()

    def forget(self):
        """The cook failed: the snapshot of the list before it is no use."""
        self._cancel_debounce()
        self._last_signature = None
        page = self._owner()
        if page is not None:
            postcache.forget(*self._key(page)[:2])

    def close(self):
        """The page is closed or freed: no timer, no restore, no write."""
        self._closed = True
        self._restore_generation = None
        self._cancel_debounce()
