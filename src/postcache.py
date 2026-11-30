# SPDX-License-Identifier: GPL-3.0-or-later
"""Private, expiring cache of posts a cooked timeline has already shown.

A Feed Chef cook is an expensive read: one scope page, plus up to three
hashtag pages, three searches and two trending requests, and a cold follow
list can add hundreds more. A reader who steps into Home and comes back
should not pay that again for posts already on screen. Each snapshot holds
the posts in kitchen order and the source's paging state, so a new page can
start from the old list without a request.

Snapshots are account- and recipe-scoped, expire after six hours, and live
in a 0700 directory with 0600 files under the user's cache directory (the
write path is Catch Up's, in ``privatefiles``). The recipe's fingerprint
leaves out its name and other metadata, so a rename keeps the cache and any
other edit cooks afresh. An empty list is never kept (it would show
"nothing" for six hours), and neither is a list past ``MAX_POSTS``: cutting
it would break the cursor that pages on from its end. The cache is best
effort: every failure to read or write it degrades to a cook.

A snapshot is version 2 (plan §8). Beside the visible posts in kitchen
order and the source's paging state, its ``source`` object may carry the
recomposition state as two optional members: ``newest_scope_id``, the
high-water mark a newer-than request starts from, and
``hidden_candidates``, the candidates the reader cannot see, each written
as ``{'status': …, 'origins': […]}`` like ``CandidatePool.snapshot()``. The
caller stores the visible posts once and writes only what is not on screen
to ``hidden_candidates``; this module does not compare the two lists, and
the pool does when it restores them. A version 1 snapshot, written before
recomposition existed, still loads: it has no candidate state, and the
first save after it writes version 2. The two optional members are checked
for the shape the candidate pool will take, and anything else is a miss
rather than a half-restored page.

No widgets: every function here is safe on a worker thread.
"""

import hashlib
import json
import os
import shutil
import threading
import time

from . import privatefiles

VERSION = 2
# What this build reads: 2 (its own) and 1 (written before recomposition,
# upgraded by the next save).
SUPPORTED_VERSIONS = (1, VERSION)
TTL_SECONDS = 6 * 60 * 60
# Catch Up's own cap: above it the list is forgotten, not truncated.
MAX_POSTS = 1000

_root = None
# Generations, so a write is discarded only when its own data was
# forgotten: everything (forget_all), one account (forget_account), one
# recipe of one account (forget). Bumped under a lock: a forget can run
# on a worker (save of an empty list).
_lock = threading.Lock()
_epoch = 0
_account_epochs = {}
_recipe_epochs = {}


def set_root(path):
    """Use *path* instead of the user cache directory (tests)."""
    global _root
    _root = path


def cache_root():
    return privatefiles.xdg_dir('cache', 'babble', 'post-cache',
                                root=_root or None)


def account_dir(account_key):
    return os.path.join(cache_root(), privatefiles.safe_name(account_key))


def epoch(account_key, recipe_id):
    """The generation of this snapshot's data: ``(everything, account,
    recipe)``, each moved by the forget of that scope. A write queued
    under one tuple, and not yet done, should not bring the snapshot back
    once the tuple has moved; another recipe's forget does not move it."""
    return _current(account_key, recipe_id)


def _current(account_key, recipe_id):
    with _lock:
        return (_epoch, _account_epochs.get(account_key, 0),
                _recipe_epochs.get((account_key, str(recipe_id or '')), 0))


def fingerprint(recipe_data):
    """A stable identity for the recipe a snapshot was cooked from. The
    caller leaves the recipe's ``meta`` out, so a rename keeps it."""
    blob = json.dumps(recipe_data, sort_keys=True, separators=(',', ':'),
                      default=str)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()


def _path(account_key, recipe_id):
    return os.path.join(account_dir(account_key),
                        privatefiles.safe_name(str(recipe_id or ''))
                        + '.json')


def _supported_version(value):
    """Whether *value* is a snapshot version this build reads.

    A boolean is not a version: ``True == 1`` in Python, and a JSON
    ``true`` would otherwise pass for version 1."""
    return (isinstance(value, int) and not isinstance(value, bool)
            and value in SUPPORTED_VERSIONS)


def _valid_id(value):
    """Whether *value* can be a status id or a high-water mark: a
    non-empty string, or an integer.

    A boolean or a float is not an id (JSON can hold them, a Mastodon id
    cannot), and neither is an empty string."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return False
    return value != ''


def _valid_hidden_candidate(entry):
    """Whether *entry* has the shape ``CandidatePool`` takes for one
    candidate this cache stores: ``{'status': …, 'origins': […]}``.

    Judged no further than this module can: a duplicate id, the candidate
    cap and what an origin means are the pool's rules when it restores,
    and this module must not import it. Feed Chef is an optional
    component, and the post cache is read even when it is switched off."""
    if not isinstance(entry, dict):
        return False
    status = entry.get('status')
    origins = entry.get('origins')
    return (isinstance(status, dict) and _valid_id(status.get('id'))
            and isinstance(origins, list)
            and all(isinstance(origin, str) and origin for origin in origins))


def _valid_source(source):
    """Whether a snapshot's ``source`` object is one this build can read.

    ``newest_scope_id`` and ``hidden_candidates`` are optional: version 2
    writes them, version 1 never did, and a session that has not had a
    successful scope delta has no high-water mark yet (``None``). When
    present they must be the shape the candidate pool will take, so a
    damaged candidate store is a miss and never reaches the source."""
    if not isinstance(source, dict):
        return False
    newest = source.get('newest_scope_id')
    if newest is not None and not _valid_id(newest):
        return False
    hidden = source.get('hidden_candidates')
    return hidden is None or (isinstance(hidden, list)
                              and all(_valid_hidden_candidate(entry)
                                      for entry in hidden))


def load(account_key, recipe_id, recipe_fp, now=None):
    """The fresh snapshot of this account/recipe, or None. An expired or
    mismatched one is dropped: keeping it would serve a list cooked from
    another recipe or a day ago. A damaged file, one with no posts, or one
    whose optional candidate state is not the shape the pool takes, is a
    miss as well. The version a snapshot was written as stays in the
    returned dict, so a caller can tell a version 1 list (no candidate
    state, so a refresh has no high-water mark yet) from a version 2
    one."""
    try:
        with open(_path(account_key, recipe_id), encoding='utf-8') as handle:
            snapshot = privatefiles.read_posts_layout(handle.read())
    except (OSError, ValueError, TypeError):
        return None
    if (not isinstance(snapshot, dict)
            or not _supported_version(snapshot.get('version'))
            or snapshot.get('fingerprint') != recipe_fp):
        return None
    posts = snapshot.get('posts')
    if not isinstance(posts, list) or not posts \
            or len(posts) > MAX_POSTS \
            or not all(isinstance(post, dict) and post.get('id')
                       for post in posts) \
            or not _valid_source(snapshot.get('source', {})):
        return None
    saved_at = snapshot.get('saved_at')
    if not isinstance(saved_at, (int, float)) or isinstance(saved_at, bool):
        return None
    if (now if now is not None else time.time()) - saved_at > TTL_SECONDS:
        forget(account_key, recipe_id)
        return None
    return snapshot


def save(account_key, recipe_id, recipe_fp, snapshot, saved_at=None,
         epoch=None):
    """Write *snapshot* (``posts`` and ``source``) atomically, with the
    cache metadata around it, as version 2, and return its path. An empty
    list, or one past ``MAX_POSTS``, is forgotten instead and None is
    returned. *saved_at* keeps the age of a list restored from the cache
    (saving it again must not make it look fresher). *epoch* is the
    :func:`epoch` the write was asked under: when something was forgotten
    since, the write is skipped (a cleared folder is not made again), or,
    if it was already done, undone, and None is returned. Raises OSError,
    and TypeError or ValueError for something JSON cannot hold. A
    ``source`` object with candidate state this build would not read back
    (see :func:`_valid_source`) raises ValueError before anything is
    written, so a damageable snapshot never replaces a good one."""
    posts = snapshot.get('posts') or ()
    if not posts or len(posts) > MAX_POSTS:
        forget(account_key, recipe_id)
        return None
    if 'source' in snapshot and not _valid_source(snapshot['source']):
        raise ValueError('the source state is not one this cache can read')
    meta = {'version': VERSION, 'fingerprint': recipe_fp,
            'saved_at': time.time() if saved_at is None else saved_at}
    rest = {key: value for key, value in snapshot.items()
            if key != 'posts' and key not in meta}
    text = privatefiles.dump_posts_layout(meta, rest, posts)
    if epoch is not None and epoch != _current(account_key, recipe_id):
        return None
    path = _path(account_key, recipe_id)
    try:
        privatefiles.private_dir(account_dir(account_key), cache_root())
        privatefiles.atomic_write_text(path, text)
    except OSError:
        if epoch is not None and epoch != _current(account_key, recipe_id):
            # rmtree took the folder from under the write: harmless.
            return None
        raise
    if epoch is not None and epoch != _current(account_key, recipe_id):
        try:
            os.unlink(path)
        except OSError:
            pass
        return None
    prune_expired(account_key)
    return path


def prune_expired(account_key, now=None):
    """Delete the account's files untouched for longer than the TTL (a
    recipe nobody opens again would otherwise stay for ever)."""
    cutoff = (now if now is not None else time.time()) - TTL_SECONDS
    directory = account_dir(account_key)
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        path = os.path.join(directory, name)
        try:
            if os.stat(path).st_mtime < cutoff:
                os.unlink(path)
        except OSError:
            pass


def forget(account_key, recipe_id):
    # The generation moves before the removal, so a write that finishes
    # meanwhile sees it.
    with _lock:
        key = (account_key, str(recipe_id or ''))
        _recipe_epochs[key] = _recipe_epochs.get(key, 0) + 1
    try:
        os.unlink(_path(account_key, recipe_id))
    except OSError:
        pass


def forget_account(account_key):
    """Remove every snapshot of an account when its login is removed."""
    with _lock:
        _account_epochs[account_key] = _account_epochs.get(account_key,
                                                           0) + 1
    shutil.rmtree(account_dir(account_key), ignore_errors=True)


def forget_all():
    """Remove every snapshot of every account (the audit logs were
    cleared, or Feed Chef was turned off)."""
    global _epoch
    with _lock:
        _epoch += 1
    shutil.rmtree(cache_root(), ignore_errors=True)
