# SPDX-License-Identifier: GPL-3.0-or-later
"""A recipe page's post cache: restore on open, save while it is shown.

``postcache`` keeps the files; this controller (owned by the page, holding
it weakly, like the peek) decides when to read and write them, and keeps
all of that work off the main thread:

* **Restore.** A page opened with ``restore=True`` shows its loading page
  while a worker reads the snapshot. A hit fills the list and the source's
  candidate pool without a request (the visible posts plus the snapshot's
  hidden candidates, plan §8); a miss, a damaged file, or a snapshot the
  source cannot take starts the cook the page would have started anyway. A
  cook that starts meanwhile (an edit of the recipe) wins: the answer is
  dropped. A hit older than one peek interval recomposes at once (D2), the
  same refresh the pull starts, rather than offering a peek.
* **Save.** Anything that changes the list (a page, a window emission, a
  stream delete, a merged peek) asks for a save, debounced to one a second;
  the page leaving the screen saves at once, which also catches what is
  not a change of the list (a favourite, a boost, an edit). A recomposition
  invalidates a restore still out but keeps the age of the snapshot until
  its result is accepted; only then does the list count as fresh and get
  written. The main thread only gathers references to the posts and the
  source's paging state; the worker encodes and writes. One write is in
  flight at a time, and a request that arrives meanwhile runs when it ends.
* **Nothing worth keeping is kept.** An empty list, a list past
  ``postcache.MAX_POSTS``, an error page and an A/B arm's page forget the
  snapshot instead of saving it. A candidate pool past
  ``postcache.MAX_POSTS`` (a refresh keeps every post the reader can see,
  D3) skips the write without touching the last good snapshot and without
  evicting a visible candidate: the next save waits until it is back within
  the bound.
"""

import logging
import time
from dataclasses import asdict
from functools import partial

from gi.repository import GLib

from . import accounts, backgroundwork, postcache
from .entities import lift
from .feedchef.smartmerge import PEEK_INTERVAL_S
from .feedchefcontroller import PageController, guarded
from .feedchefsource import viewer_hides
from .timelinedata import BoostCarouselItem
from .weakconnect import connect_weak, weak_method

_log = logging.getLogger('babble.feedchef')

# How long a change waits for another before the list is written.
DEBOUNCE_MS = 1000


def _write_job(key, posts, state, entries, revision, pool, saved_at, epoch):
    """On the worker: encode and write one snapshot, then prune.

    The main thread captured *state* (scalars), *entries* (the hidden
    candidates) and *revision* (the pool generation they belong to) in one
    go (``snapshot_candidates_for_cache``); this worker only builds the
    payload the snapshot format wants and encodes it. A pool mutation that
    lands meanwhile bumps ``pool.revision``: the captured generation is
    still coherent and is what gets written, and it names itself in
    ``candidate_revision`` so a reader can tell which generation the count
    and the payloads came from — never a newer count with an older payload
    (finding F9). A status the main thread changed in place while it was
    being encoded raises RuntimeError or ValueError; the whole payload is
    built again from the same capture and tried once more."""
    account, recipe_id, fingerprint = key

    def write():
        if postcache.epoch(account, recipe_id) != epoch:
            return None
        if pool is not None and getattr(pool, 'revision', revision) != revision:
            _log.debug('feedchef: the candidate pool moved while the '
                       'snapshot was built; writing generation %d',
                       revision)
        payload = dict(state)
        payload['candidate_revision'] = revision
        payload['hidden_candidates'] = [
            {'status': status, 'origins': list(origins)}
            for status, origins in entries]
        return postcache.save(account, recipe_id, fingerprint,
                              {'posts': posts, 'source': payload},
                              saved_at=saved_at, epoch=epoch)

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
        age = time.time() - self._saved_at
        if age > PEEK_INTERVAL_S:
            # The list is older than a peek interval: recompose it with what
            # is newer now instead of offering a peek (D2). It keeps the
            # list, its cursor and its candidates on failure, and it says
            # nothing nobody asked for (finding F14).
            page.refresh(automatic=True)

    def _save_missed(self):
        """A save was asked for while the restore was out and nothing
        applies it now: ask again."""
        if self._wanted:
            self._wanted = False
            self.schedule()

    def _apply(self, page, snapshot):
        # The filters the reader has now: a rule added on another client
        # since the snapshot was written hides its posts as well. Each
        # post is lifted once here and shared with the pool below, so the
        # restored row and its candidate are one payload (finding F3).
        posts = [lift(post) for post in snapshot['posts']
                 if not viewer_hides(post)]
        if not posts:
            return False
        state = snapshot.get('source') or {}
        self._quiet = True
        try:
            # The visible posts seed the pool; the snapshot's hidden
            # candidates join them (plan §8). Both are the viewer-filtered
            # posts the model is about to show.
            page.source.restore_state(state, visible_statuses=posts)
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

    def recomposing(self):
        """A recomposition starts (plan T4.7): a restore still out no longer
        applies, but the list on disk is still the one the reader sees, so
        its age and signature stay. A failed, cancelled or superseded
        refresh must change no cache state at all (UX-R07, R15); only
        ``recomposed()`` makes the snapshot fresh."""
        self._generation += 1
        self._restore_generation = None
        self._save_missed()

    def recomposed(self):
        """An accepted recomposition: the list on screen is the new snapshot,
        so it is fresh and is written even when the rows look the same (the
        newer-than mark or the candidate pool changed). The write is
        scheduled, as every change is, so a quick second refresh coalesces
        into one file."""
        self._saved_at = None
        self._last_signature = None
        self._wanted = False
        self.schedule()

    @staticmethod
    def _signature(page, state=None, visible_ids=None):
        """What a save would write that can change without the visible rows
        changing: a favourite, a boost, an edit, the counts (the row
        signature), the newer-than mark, and the candidate pool's hidden
        half. The hidden half is its O(1) mutation revision, not a walk and
        a hash of every payload (finding F9): every pool mutation bumps it,
        including a hidden-only edit. A pool past the disk bound is part of
        the signature as well, so the flush that skips the write is retried
        once it fits.

        *state* is the tabulated ``snapshot_state`` of the same flush, when
        the caller has it; otherwise its scalars are read, never its hidden
        candidates."""
        rows = []
        for item in page.model:
            raw = getattr(item, 'raw', None) or {}
            inner = raw.get('reblog') or raw
            rows.append(tuple(
                (value.get(name) for value in (raw, inner)
                 for name in ('id', 'favourited', 'reblogged', 'bookmarked',
                              'edited_at', 'favourites_count',
                              'reblogs_count', 'replies_count'))))
        source = page.source
        if visible_ids is None:
            visible_ids = page._visible_wrapper_ids()
        if state is None:
            state = source.snapshot_state(visible_ids, include_hidden=False)
        count = int(state.get('candidate_count') or 0)
        revision = int(getattr(source.candidates, 'revision', 0) or 0)
        marks = state.get('hashtag_marks') or {}
        marks = tuple((tag, marks[tag]) for tag in sorted(marks))
        return (source.cursor, source.has_more, source.stalled,
                bool(source.cacheable), source.newest_scope_id,
                # A refresh that only advanced a hashtag's resume mark must
                # still be written (N22).
                marks, count,
                bool(state.get('overflow') or count > postcache.MAX_POSTS),
                revision, tuple(rows))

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
        if not source.cacheable or page.stack.get_visible_child_name() == 'error':
            # An experiment arm or an error page must not replace the
            # reader's last good snapshot.
            self._last_signature = None
            postcache.forget(*key[:2])
            return
        # The visible wrapper ids the snapshot's ``posts`` hold: the pool
        # writes them once and only the hidden candidates beside them
        # (plan §8.1). Tabulated once, and reused by the signature. The
        # hidden candidates and their revision are captured together here,
        # and only the JSON encoding happens on the worker (finding F9).
        visible_ids = page._visible_wrapper_ids()
        state, revision, entries = source.snapshot_candidates_for_cache(
            visible_ids)
        count = int(state.get('candidate_count') or 0)
        if count > postcache.MAX_POSTS or state.get('overflow'):
            # A refresh keeps every post the reader can see past the disk
            # bound (D3). The last good snapshot stays and no visible
            # candidate is evicted for the file; the next flush retries
            # once the pool is back within it. This check precedes the
            # visible-post cap: the model itself may be over 1,000.
            _log.debug('feedchef: %d candidates are past the cache bound; '
                       'not writing the snapshot', count)
            self._last_signature = None
            return
        posts = []
        for item in page.model:
            if isinstance(item, BoostCarouselItem):
                posts.extend(item.wrappers)
            else:
                posts.append(item.raw)
        if not posts or len(posts) > postcache.MAX_POSTS:
            self._last_signature = None
            postcache.forget(*key[:2])
            return
        signature = self._signature(page, state, visible_ids)
        if signature == self._last_signature:
            # Nothing changed since the last write: nothing to write.
            return
        self._last_signature = signature
        self._writing = True
        backgroundwork.run_in_thread(
            partial(_write_job, key, posts, state, entries, revision,
                    source.candidates, self._saved_at,
                    postcache.epoch(*key[:2])),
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
