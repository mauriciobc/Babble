# SPDX-License-Identifier: GPL-3.0-or-later
"""Catch Up snapshots on disk (CATCH-UP.md section 7).

No widgets: only ``GLib`` for the cache directory, so the account store can
delete an account's snapshots without importing the Catch Up page, and every
function here is safe to run on a worker thread.

A snapshot is ``<cache>/babble/catch-up/<account key>/<id>.json``. The
directory is ``0700`` and the files ``0600``: they hold followers-only and
direct posts. Files are written to a temporary name in the same directory and
renamed over the target, so a reader never sees half a file.

The file is plain JSON, laid out so that it can be read in pieces. The
metadata keys come first, then ``"posts"`` with one post per line, then the
rest. ``read_meta`` parses only the head (a few hundred bytes), which is what
lists the "Previous catch-ups" without loading three snapshots of up to a
thousand posts each, and ``read_snapshot`` parses a post at a time, so the
interpreter gets to run other threads (the main loop) between posts instead of
holding the GIL for one multi-megabyte ``json.loads``.
"""

import json
import os
import shutil
import uuid

from gi.repository import GLib

from .. import privatefiles
from ..privatefiles import POSTS_OPEN as _POSTS_OPEN

VERSION = 1
KEEP = 3

# Keys written first, in this order. ``count`` and ``oldest_at`` are
# derived; the others describe the run.
META_KEYS = ('version', 'id', 'account', 'start_at', 'end_at', 'period',
             'stopped', 'count', 'oldest_at')

_META_PEEK = 8192

_root = None


def set_root(path):
    """Use *path* instead of the user cache directory (tests)."""
    global _root
    _root = path


def cache_root():
    return _root or os.path.join(GLib.get_user_cache_dir(), 'babble',
                                 'catch-up')


def safe_name(account_key):
    """*account_key* as one file name: percent-encoded, so two keys never
    collide and nothing in it can climb out of the directory."""
    return privatefiles.safe_name(account_key)


def account_dir(account_key):
    return os.path.join(cache_root(), safe_name(account_key))


def new_id():
    return str(uuid.uuid4())


def snapshot_path(account_key, snapshot_id):
    # An id comes from a file name or from this module; keep it a name.
    return os.path.join(account_dir(account_key),
                        os.path.basename(snapshot_id) + '.json')


def _dump(snapshot):
    meta = {key: snapshot.get(key) for key in META_KEYS if key in snapshot}
    rest = {key: value for key, value in snapshot.items()
            if key not in meta and key != 'posts'}
    return privatefiles.dump_posts_layout(meta, rest,
                                          snapshot.get('posts', ()))


def write_snapshot(snapshot):
    """Save *snapshot* (a dict with ``account`` and ``id``) atomically and
    return its path. Raises OSError."""
    root = cache_root()
    directory = account_dir(snapshot['account'])
    privatefiles.private_dir(directory, root)
    path = snapshot_path(snapshot['account'], snapshot['id'])
    privatefiles.atomic_write_text(path, _dump(snapshot))
    return path


def read_meta(path):
    """The metadata of the snapshot at *path* (a dict), without its posts.
    Raises OSError or ValueError."""
    with open(path, encoding='utf-8') as handle:
        text = handle.read(_META_PEEK)
    head, found, _rest = text.partition(_POSTS_OPEN)
    if found:
        meta = json.loads(head + '}')
    else:
        # Written by something else, or the head outgrew the peek.
        meta = read_snapshot(path)
        meta.pop('posts', None)
    return meta


def read_snapshot(path):
    """The whole snapshot at *path*. Raises OSError or ValueError."""
    with open(path, encoding='utf-8') as handle:
        text = handle.read()
    snapshot = privatefiles.read_posts_layout(text)
    if not isinstance(snapshot, dict) \
            or not isinstance(snapshot.get('posts'), list) \
            or snapshot.get('version') != VERSION:
        raise ValueError('unsupported snapshot')
    return snapshot


def list_snapshots(account_key):
    """``[(path, meta)]`` for the account, newest ``end_at`` first. A file
    that cannot be read is skipped."""
    directory = account_dir(account_key)
    try:
        names = [name for name in os.listdir(directory)
                 if name.endswith('.json')]
    except OSError:
        return []
    found = []
    for name in names:
        path = os.path.join(directory, name)
        try:
            meta = read_meta(path)
        except (OSError, ValueError):
            continue
        if meta.get('version') != VERSION or not meta.get('id'):
            continue
        found.append((path, meta))
    found.sort(key=lambda entry: (entry[1].get('end_at') or '',
                                  entry[1]['id']), reverse=True)
    return found


def prune(account_key, keep=KEEP):
    """Delete all but the *keep* newest snapshots; returns the metas kept."""
    found = list_snapshots(account_key)
    for path, _meta in found[keep:]:
        try:
            os.unlink(path)
        except OSError:
            pass
    return [meta for _path, meta in found[:keep]]


def delete_snapshot(account_key, snapshot_id):
    try:
        os.unlink(snapshot_path(account_key, snapshot_id))
    except OSError:
        pass


def delete_account(account_key):
    """Remove every snapshot of the account (it was removed)."""
    shutil.rmtree(account_dir(account_key), ignore_errors=True)
