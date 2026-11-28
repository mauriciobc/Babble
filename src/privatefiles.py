# SPDX-License-Identifier: GPL-3.0-or-later
"""Private files on disk, shared by Catch Up's snapshots and Feed Chef's
post cache.

No widgets and no GTK, so every function is safe on a worker thread. A
cache of posts holds followers-only and direct posts, so its directories
are ``0700`` and its files ``0600``, written to a temporary name of their
own in the same directory and renamed over the target: a reader never sees
half a file, and two writers never share a temporary.

The posts layout is plain JSON with the metadata keys first, then
``"posts"`` with one post per line, then the rest. A reader that wants only
the head parses a few hundred bytes, and one that wants the posts parses
them a line at a time, so the interpreter gets to run other threads (the
main loop) between posts instead of holding the GIL for one
multi-megabyte ``json.loads``.
"""

import json
import os
import secrets
import threading
import urllib.parse

POSTS_OPEN = ', "posts": [\n'
# No trailing comma: the writer only adds ", " when something follows the
# posts, so a snapshot with no other keys still ends in a valid "]}".
POSTS_CLOSE = '\n]'


def safe_name(key):
    """*key* as one file name: percent-encoded, so two keys never collide
    and nothing in it can climb out of the directory."""
    return urllib.parse.quote(key or '', safe='') or '_'


def xdg_dir(kind, *parts, root=None):
    """*root* when given (a test's), else *parts* under the user's ``'data'``
    or ``'cache'`` directory (GLib's, or the default when GLib is absent)."""
    if root is not None:
        return root
    try:
        from gi.repository import GLib
        base = (GLib.get_user_data_dir() if kind == 'data'
                else GLib.get_user_cache_dir())
    except Exception:
        base = os.path.expanduser('~/.local/share' if kind == 'data'
                                  else '~/.cache')
    return os.path.join(base, *parts)


class KeyedLocks:
    """One re-entrant lock per key, made on first use."""

    def __init__(self):
        self._locks = {}
        self._guard = threading.Lock()

    def __call__(self, key):
        with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = self._locks[key] = threading.RLock()
            return lock


def private_dir(path, root=None):
    """Create *path* (and *root*, which holds it, first) as ``0700``."""
    if root is not None:
        os.makedirs(root, mode=0o700, exist_ok=True)
        # makedirs leaves an existing directory alone, and applies the
        # umask to a new one.
        os.chmod(root, 0o700)
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)


def atomic_write_text(path, text):
    """Write *text* to *path* through a unique ``0600`` temporary file in
    the same directory and ``os.replace`` it into place. The temporary
    goes away on any failure. Raises OSError."""
    temporary = '%s.%s.tmp' % (path, secrets.token_hex(16))
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def dump_posts_layout(meta, rest, posts):
    """The text of a file holding *meta* (a dict, written first), *posts*
    (one per line) and *rest* (a dict, written after them)."""
    # Both halves drop their braces, and the tail is only appended when
    # there is one, so the file is always valid JSON.
    head = json.dumps(meta)[1:-1].rstrip(', ')
    tail = json.dumps(rest)[1:-1].rstrip(', ')
    lines = ',\n'.join(json.dumps(post) for post in posts)
    return ('{' + head + POSTS_OPEN + lines + POSTS_CLOSE
            + (', ' + tail if tail else '') + '}')


def split_posts_layout(text):
    head, found, rest = text.partition(POSTS_OPEN)
    if not found:
        raise ValueError('not a posts layout')
    return head, rest


def read_posts_layout(text):
    """The dict written by :func:`dump_posts_layout`, or any JSON object
    with a ``posts`` list. Raises ValueError."""
    try:
        head, rest = split_posts_layout(text)
        body, found, tail = rest.rpartition(POSTS_CLOSE)
        if not found:
            raise ValueError('truncated')
        snapshot = json.loads(head + '}')
        # Files written before the marker lost its trailing comma still
        # carry ", " here; a JSON member starts with '"', so stripping it
        # cannot eat anything of the value.
        snapshot.update(json.loads('{' + tail.lstrip(', ') + '}'))
        # One post at a time: other threads run between the calls.
        snapshot['posts'] = ([json.loads(line.rstrip(','))
                              for line in body.split('\n')]
                             if body else [])
    except ValueError:
        snapshot = json.loads(text)
    return snapshot
