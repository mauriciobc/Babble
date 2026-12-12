# SPDX-License-Identifier: GPL-3.0-or-later
"""The decision log of a cook: its session, recipe and time, and the schema-2
audit record under ``audit`` (see ``audit``)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import defaultdict
from functools import partial
from typing import Any

from .. import privatefiles
from .audit import NULL, redact, sidecar_path

log = logging.getLogger('babble.feedchef')

_SAFE = re.compile(r'[^a-zA-Z0-9._-]+')
_root = None
# Clear Audit Logs bumps the generation under the lock: a logger made
# before it must not write again (a late flush, a writer job on the worker
# or a prune would bring a deleted log back).
_lock = threading.RLock()
_generation = 0
_generation_root: str | None = None
# The roots whose flat logs (from before the account folders) were removed.
_legacy_dropped: set[str] = set()


def _current_generation() -> int:
    """The log generation for the current root, recovered across
    restarts from the newest outcomes-g<N> or pulse-g<N> journal filename
    (and a
    ``<root>/generation`` marker if one is ever written). Without
    recovery the counter reset to 0 each process, so a journal written
    after a clear (generation 1) became unreadable — and prune-deleted
    — on the next start. No marker file is written: Clear Audit Logs
    leaves the folder empty, as its contract promises."""
    global _generation, _generation_root
    root = _root_dir()
    with _lock:
        if _generation_root == root:
            return _generation
        _generation_root = root
        stored = None
        try:
            with open(os.path.join(root, 'generation'),
                      encoding='utf-8') as handle:
                stored = int(handle.read().strip())
        except (OSError, ValueError):
            stored = None
        if stored is None:
            stored = 0
            for folder in [root] + [
                    os.path.join(root, name)
                    for name in _safe_listdir(root)
                    if name.startswith(_ACCOUNT_PREFIX)]:
                for name in _safe_listdir(folder):
                    marker = _journal_generation(name)
                    if marker is not None:
                        stored = max(stored, marker)
        _generation = stored
        return _generation


def _safe_listdir(path: str) -> list[str]:
    try:
        return os.listdir(path)
    except OSError:
        return []


# The journals kept beside the logs, by file prefix: the reader's actions
# and the pulse of each refresh. Both are named for the generation.
_JOURNALS = ('outcomes', 'pulse')


def _journal_generation(name: str) -> int | None:
    """The generation in a journal's file name, None for any other file."""
    for kind in _JOURNALS:
        prefix = kind + '-g'
        if name.startswith(prefix) and name.endswith('.jsonl'):
            try:
                return int(name[len(prefix):-len('.jsonl')])
            except ValueError:
                return None
    return None


def set_root(path: str | None) -> None:
    global _root
    _root = path


def _root_dir() -> str:
    if _root is not None:
        return _root
    try:
        from gi.repository import GLib
        base = GLib.get_user_state_dir()
    except Exception:
        base = os.path.expanduser('~/.local/state')
    return os.path.join(base, 'babble', 'feed_chef_logs')


_ACCOUNT_PREFIX = 'acct-'


def log_dir(account_key: str | None = None) -> str:
    """The folder the audit logs are kept in: the root, or the subfolder of
    one account (the key is hashed, so it never reaches a path). Logs
    written before the folders existed sit flat in the root and belong to
    no account."""
    root = _root_dir()
    if not account_key:
        return root
    digest = hashlib.sha256(account_key.encode('utf-8')).hexdigest()[:16]
    return os.path.join(root, _ACCOUNT_PREFIX + digest)


def _sanitize_recipe_id(recipe_id: str) -> str:
    cleaned = _SAFE.sub('_', recipe_id or 'unknown')
    return cleaned[:80] or 'unknown'


def _write_json(path: str, payload: Any) -> None:
    """Write *payload* as JSON readable by this user only (0600), through
    a temporary file so a reader never sees half of it."""
    # dumps, not dump: the one-shot encoder is the C one, several times
    # faster than the chunked one `dump` uses (the bytes are the same).
    privatefiles.atomic_write_text(path, json.dumps(
        payload, ensure_ascii=False, separators=(',', ':')) + '\n')


def _write_if(generation: int, path: str, payload: Any) -> bool:
    """``_write`` that does nothing once the logs were cleared since
    *generation*."""
    with _lock:
        return generation == _current_generation() and _write(path, payload)


def _write(path: str, payload: Any) -> bool:
    """``_write_json`` that only warns: the log observes the cook."""
    try:
        _write_json(path, payload)
    except OSError as error:
        log.warning('feedchef: could not mark the log: %s', error)
        return False
    return True


def _drop_legacy(root: str) -> None:
    """Remove, once per root and process, the logs that sit flat in *root*
    (written before each account had a folder): they belong to no account,
    health never reads them and no prune would reach them. Runs under the
    lock, on the thread that writes a log (the engine worker)."""
    if root in _legacy_dropped:
        return
    _legacy_dropped.add(root)
    for entry in os.listdir(root):
        full = os.path.join(root, entry)
        if _NAME.match(entry) and os.path.isfile(full):
            with contextlib.suppress(OSError):
                os.remove(full)


class FeedDecisionLogger:
    def __init__(self, recipe_id: str, audit=None,
                 cook_id: str | None = None,
                 account_key: str | None = None):
        self.recipe_id = recipe_id
        self.account_key = account_key
        # Read without the lock: a plain int read is atomic, and a logger
        # made while a clear runs is either before it (stopped) or after.
        self._generation = _current_generation()
        self.audit = NULL if audit is None else audit
        self.cook_id = cook_id or uuid.uuid4().hex[:12]
        self.timestamp = time.time()
        self.session_id = '%d_%s' % (int(time.time() * 1000),
                                     _sanitize_recipe_id(recipe_id))
        if self.audit.enabled:
            self.audit.identity['session_id'] = self.session_id
        # What went wrong in the cook (redacted): the audit says it when the
        # page failed.
        self.errors: list[str] = []
        # The schema-2 record of the last persist (None without an audit).
        self.record: dict[str, Any] | None = None
        self._payload: dict[str, Any] | None = None
        self._path: str | None = None

    def add_error(self, message: str) -> None:
        self.errors.append(redact(message))

    @property
    def generation(self) -> int:
        """The log generation this logger was made in."""
        return self._generation

    # False for a cook nobody may read later (the unsaved preview, the live
    # count): nothing of it is written.
    persistent = True

    def persist(self) -> str | None:
        """Write the log. The log observes the cook and never decides it:
        a folder that cannot be written is a warning, and the cook goes on."""
        if not self.persistent:
            return None
        try:
            return self._persist()
        except OSError as error:
            log.warning('feedchef: could not write the decision log: %s',
                        error)
            return None

    def _persist(self) -> str | None:
        # Build the record before taking the lock: it can be slow, and
        # Clear Audit Logs waits on the lock on the main thread.
        payload = {'session_id': self.session_id,
                   'recipe_id': self.recipe_id, 'timestamp': self.timestamp}
        record = self._record()
        if record is not None:
            payload['audit'] = record
        with _lock:
            if self._generation != _current_generation():
                return None
            return self._write_log(payload, record)

    def _write_log(self, payload: dict[str, Any],
                   record: dict[str, Any] | None) -> str | None:
        directory = log_dir(self.account_key)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        root = _root_dir()
        if directory != root:
            if os.stat(root).st_mode & 0o077:
                os.chmod(root, 0o700)
            _drop_legacy(root)
        if os.stat(directory).st_mode & 0o077:
            os.chmod(directory, 0o700)
        name = 'session_%s__c%s_%s.json' % (
            self.session_id, self.cook_id, uuid.uuid4().hex[:6])
        path = os.path.join(directory, name)
        # Block path traversal via recipe id already sanitized in session_id.
        canonical_dir = os.path.realpath(directory)
        canonical_path = os.path.realpath(path)
        if not canonical_path.startswith(canonical_dir + os.sep):
            name = 'session_%d_safe.json' % int(time.time() * 1000)
            path = os.path.join(directory, name)
        if record is not None:
            # Floats go out as repr: json writes them so, and they come
            # back bit for bit. The visible text goes to a private sidecar.
            _write_json(sidecar_path(path), self.audit.sidecar)
        _write_json(path, payload)
        if record is not None:
            self._payload, self._path = payload, path
        prune(directory, self._generation)
        return path

    def _record(self) -> dict[str, Any] | None:
        """The schema-2 record of this page, None when the audit is off or
        could not be built (it never stops the log)."""
        if not self.audit.enabled:
            return None
        if self.audit.ordered is None:
            self.audit.failed('; '.join(self.errors))
        try:
            self.record = self.audit.build()
        except Exception:
            log.debug('feedchef: audit record not built', exc_info=True)
            self.record = None
        return self.record

    def mark_cancelled(self) -> None:
        """The cook was cancelled after its record was written: the page
        was never shown, so the record must not read as a finished cook."""
        record = self.record
        if record is None or self._payload is None \
                or record['outcome']['status'] not in ('ok', 'peek'):
            return
        record['outcome'] = {'status': 'cancelled', 'error': ''}
        self.flush()

    def mark_shown(self, merge: dict[str, Any], write: bool = True) -> bool:
        """A peek whose posts were inserted: its outcome reads 'shown' and
        the record keeps the merge (see ``smartmerge.merge_record``). False
        when the record is not a peek or its file is gone."""
        record = self.record
        if record is None or self._payload is None \
                or record['outcome']['status'] != 'peek':
            return False
        record['outcome'] = {'status': 'shown', 'error': ''}
        record['merge'] = merge
        return self.flush() if write else True

    def writer(self):
        """A function that writes the record as it is now, to be run on
        the worker. It holds shallow copies made here, on the calling
        thread, so what the worker serializes is never changed by the
        page afterwards."""
        path, payload = self._path, self._payload
        if path is None or payload is None or self.record is None:
            return lambda: False
        return partial(_write_if, self._generation, path,
                       {**payload, 'audit': {**self.record}})

    def flush(self) -> bool:
        """Write the record as it is now, on the calling thread."""
        return self._path is not None and _write_if(
            self._generation, self._path, self._payload)

    def discard(self) -> None:
        """Delete this page's files: a peek nobody saw and a newer one
        replaced, so the folder does not fill with them."""
        if self._path is None or not self.persistent:
            return
        for path in (self._path, sidecar_path(self._path)):
            with contextlib.suppress(OSError):
                os.remove(path)
        self._path = None


# Retention, per account folder: the last cooks of each recipe, then a cap
# on the whole folder.
MAX_COOKS = 20
MAX_BYTES = 50 * 1024 * 1024
# A log, its text sidecar, or the temporary file of either mid-write.
_NAME = re.compile(r'^session_(\d+)[_](.+?)(?:__c([0-9a-f]+)_[0-9a-f]{6})?'
                   r'(\.text)?\.json(\.(?:[0-9a-f]{32}\.)?tmp)?$')
_PAGE = re.compile(r'(\.text)?\.json(\.(?:[0-9a-f]{32}\.)?tmp)?$')


def _cooks(directory: str) -> list[dict[str, Any]]:
    """Every cook in *directory*: its pages (a log, its sidecar and any
    temporary file each), the newest page's time, total size. A log from
    before the cook id existed is a cook of its own."""
    cooks: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in os.listdir(directory):
        match = _NAME.match(entry)
        full = os.path.join(directory, entry)
        if match is None or not os.path.isfile(full):
            continue
        recipe, cook = match.group(2), match.group(3) or entry
        row = cooks.setdefault((recipe, cook), {
            'recipe': recipe, 'pages': {}, 'mtime': (0.0, ''), 'size': 0})
        stat = os.stat(full)
        page = row['pages'].setdefault(_PAGE.sub('', entry), {
            'files': [], 'mtime': (0.0, ''), 'size': 0})
        page['files'].append(full)
        # The file name breaks a tie of the (coarse) modification time.
        page['mtime'] = max(page['mtime'], (stat.st_mtime, entry))
        page['size'] += stat.st_size
        row['mtime'] = max(row['mtime'], (stat.st_mtime, entry))
        row['size'] += stat.st_size
    return list(cooks.values())


def _by_recipe(directory: str, only=None) -> dict[str, list[dict[str, Any]]]:
    """The cooks of *directory* by recipe (of the recipes in *only*)."""
    found = defaultdict(list)
    for cook in _cooks(directory):
        if only is None or cook['recipe'] in only:
            found[cook['recipe']].append(cook)
    return found


def _remove_files(files: list[str]) -> int:
    """Remove *files*; how many could not be (one already gone is none)."""
    failed = 0
    for path in files:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as error:
            log.warning('feedchef: could not delete %s: %s', path, error)
            failed += 1
    return failed


def _remove(cook: dict[str, Any]) -> int:
    return sum(_remove_files(page['files']) for page in cook['pages'].values())


def _trim_pages(cook: dict[str, Any], limit: int) -> int:
    """Remove the oldest pages of one cook while it is over *limit*,
    keeping at least the newest page; the bytes left."""
    pages = sorted(cook['pages'].values(), key=lambda page: page['mtime'])
    total = cook['size']
    while total > limit and len(pages) > 1:
        oldest = pages.pop(0)
        total -= oldest['size']
        _remove_files(oldest['files'])
    return total


def prune(directory: str, generation: int | None = None) -> None:
    """Of one folder (an account's own: the limits are per account folder),
    keep the last ``MAX_COOKS`` cooks of each recipe (a busy recipe never
    evicts another one's history), then evict the oldest cooks overall
    while the folder is over ``MAX_BYTES``; the one cook left is trimmed
    page by page, oldest first. The newest page always stays. Does nothing
    when *generation* is given and the logs were cleared since."""
    with _lock:
        if generation is None or generation == _current_generation():
            _prune(directory)


def _prune(directory: str) -> None:
    _drop_outcomes(directory)
    kept = []
    for cooks in _by_recipe(directory).values():
        cooks.sort(key=lambda row: row['mtime'], reverse=True)
        for stale in cooks[MAX_COOKS:]:
            _remove(stale)
        kept.extend(cooks[:MAX_COOKS])
    kept.sort(key=lambda row: row['mtime'])
    total = sum(row['size'] for row in kept)
    # The current journals count toward the cap too (their own writers
    # trim them; counting them here keeps the folder's total honest when
    # cooks are evicted).
    for kind in _JOURNALS:
        try:
            total += os.path.getsize(os.path.join(
                directory, '%s-g%d.jsonl' % (kind, _current_generation())))
        except OSError:
            pass
    while total > MAX_BYTES and len(kept) > 1:
        oldest = kept.pop(0)
        total -= oldest['size']
        _remove(oldest)
    if kept and total > MAX_BYTES:
        _trim_pages(kept[0], MAX_BYTES)


# --- the reader-outcome journal -------------------------------------------------
# Explicit actions a reader took on posts a Feed Chef timeline showed
# (favourite/bookmark/boost toggled on), one JSON line each in the
# account's log folder: {epoch, post_id, action, cook_id, recipe_id,
# variant}. Local only, same folder and generation discipline as the
# audit logs: the file is named for the current generation, Clear
# Audit Logs deletes it with the logs, and prune removes stale
# generations. It exists so a recipe's effect on its reader can be
# measured from the reader's own actions, not only from engagement
# counts other people left on the posts.

def _outcome_path(account_key: str | None, generation: int,
                  kind: str = 'outcomes') -> str:
    return os.path.join(log_dir(account_key),
                        '%s-g%d.jsonl' % (kind, generation))


_JOURNAL_MAX_BYTES = 512 * 1024
_JOURNAL_KEEP_LINES = 2000
_JOURNAL_READ_TAIL = 1024 * 1024


def journal_action(account_key: str | None, entry: dict) -> None:
    """Append one reader action to the account's outcome journal.
    Never raises: the toggle already succeeded on the server, and the
    usual caller is the engine worker's background queue, whose
    failures are only debug-logged — so a write failure (full disk,
    permissions) is logged here, once per process, at warning level.
    The file is bounded: past ``_JOURNAL_MAX_BYTES`` it is rewritten
    keeping the newest ``_JOURNAL_KEEP_LINES`` actions, so a heavy
    reader's journal cannot grow without limit beside the capped
    audit logs."""
    _append('outcomes', account_key, entry, None, _JOURNAL_MAX_BYTES,
            _trim_outcomes)


# The pulse journal (``pulse.py``): one line per committed refresh, for
# every recipe of the account. Past 4 MiB it is rewritten with the newest
# lines that fit in 3 MiB, so a trim runs about once per 800 lines.
_PULSE_MAX_BYTES = 4 * 1024 * 1024
_PULSE_KEEP_BYTES = 3 * 1024 * 1024


def journal_pulse(account_key: str | None, entry: dict,
                  generation: int | None = None) -> None:
    """Append one pulse line, unless the logs were cleared since
    *generation* (the cook's): a refresh that began before Clear Audit
    Logs must not bring the journal back. Never raises."""
    _append('pulse', account_key, entry, generation, _PULSE_MAX_BYTES,
            _trim_pulse)


_warned: set[str] = set()


def _append(kind, account_key, entry, generation, max_bytes, trim) -> None:
    """Append *entry* to the account's *kind* journal of the current
    generation (none when *generation* is given and stale), trimming it
    with *trim* past *max_bytes*. A failure is logged once per kind."""
    try:
        with _lock:
            current = _current_generation()
            if generation is not None and generation != current:
                return
            directory = log_dir(account_key)
            os.makedirs(directory, mode=0o700, exist_ok=True)
            path = _outcome_path(account_key, current, kind)
            line = json.dumps(entry, ensure_ascii=False,
                              separators=(',', ':')) + '\n'
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                         0o600)
            try:
                os.write(fd, line.encode('utf-8'))
                oversized = os.fstat(fd).st_size > max_bytes
            finally:
                os.close(fd)
            if oversized:
                trim(path)
    except Exception:
        if kind not in _warned:
            _warned.add(kind)
            log.warning('feedchef: %s journal write failed', kind,
                        exc_info=True)


def _trim_pulse(path: str) -> None:
    """Keep the newest whole lines of *path* that fit in
    ``_PULSE_KEEP_BYTES``."""
    try:
        with open(path, 'rb') as handle:
            lines = handle.read().splitlines(keepends=True)
    except OSError:
        return
    kept, size = [], 0
    for line in reversed(lines):
        if size + len(line) > _PULSE_KEEP_BYTES:
            break
        kept.append(line)
        size += len(line)
    try:
        privatefiles.atomic_write_text(
            path, b''.join(reversed(kept)).decode('utf-8', 'replace'))
    except OSError:
        pass


def _trim_outcomes(path: str) -> None:
    try:
        with open(path, encoding='utf-8') as handle:
            lines = handle.readlines()
    except OSError:
        return
    kept = lines[-_JOURNAL_KEEP_LINES:]
    try:
        privatefiles.atomic_write_text(path, ''.join(kept))
    except OSError:
        pass


def read_actions(account_key: str | None) -> list[dict]:
    """The current generation's journal entries (bad lines skipped).
    Only the tail is read: the Kitchen Report opens this on the main
    thread, and a heavy reader's journal must not cost a full-file
    read to report on (the first partial line parses as bad and is
    skipped)."""
    with _lock:
        path = _outcome_path(account_key, _current_generation())
        try:
            with open(path, 'rb') as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(size - _JOURNAL_READ_TAIL
                            if size > _JOURNAL_READ_TAIL else 0)
                lines = handle.read().decode('utf-8', 'replace').splitlines()
        except OSError:
            return []
    actions = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get('post_id'):
            actions.append(entry)
    return actions


def _drop_outcomes(directory: str) -> None:
    """Delete stale-generation journals (outcomes and pulse) in
    *directory*."""
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        generation = _journal_generation(name)
        if generation is None:
            continue
        if generation != _current_generation():
            with contextlib.suppress(OSError):
                os.remove(os.path.join(directory, name))


def recent_cooks_many(recipe_ids, limit: int = MAX_COOKS, *,
                      account_key: str) -> dict[str, list[list[str]]]:
    """The log files of the last *limit* cooks of each recipe, oldest first:
    for each cook the files of its pages (the logs, not their text
    sidecars), oldest page first. The folder is read once, however many
    recipes are asked for; a folder that is not there has none. Only the
    account's own folder is read (the flat files of before the folders
    belong to nobody)."""
    found: dict[str, list[list[str]]] = {rid: [] for rid in recipe_ids}
    directory = log_dir(account_key)
    if not os.path.isdir(directory):
        return found
    wanted = {_sanitize_recipe_id(rid): rid for rid in recipe_ids}
    for name, cooks in _by_recipe(directory, wanted).items():
        cooks.sort(key=lambda row: row['mtime'])
        for cook in cooks[-limit:]:
            pages = sorted(cook['pages'].values(),
                           key=lambda page: page['mtime'])
            found[wanted[name]].append(
                [path for page in pages for path in page['files']
                 if path.endswith('.json')
                 and not path.endswith('.text.json')])
    return found


def clear(recipe_id: str | None = None) -> tuple[int, int]:
    """Delete every audit log and sidecar (or those of one recipe);
    ``(cooks removed, files that could not be deleted)``. Any clear, even
    of one recipe, stops every older logger (there is one generation; no
    production caller passes an id), so a logger made before it never
    writes again."""
    global _generation
    with _lock:
        _generation = _current_generation() + 1
        root = _root_dir()
        if not os.path.isdir(root):
            return 0, 0
        recipe = None if recipe_id is None else _sanitize_recipe_id(recipe_id)
        # The flat legacy files and every account's folder.
        folders = [root] + sorted(
            os.path.join(root, name) for name in os.listdir(root)
            if name.startswith(_ACCOUNT_PREFIX)
            and os.path.isdir(os.path.join(root, name)))
        removed = failed = 0
        for directory in folders:
            cooks = [cook for cook in _cooks(directory)
                     if recipe is None or cook['recipe'] == recipe]
            failed += sum(_remove(cook) for cook in cooks)
            removed += len(cooks)
            # The journals go with the logs (the generation was just
            # bumped, so every existing file is stale).
            _drop_outcomes(directory)
            if directory != root:
                with contextlib.suppress(OSError):
                    os.rmdir(directory)
    return removed, failed
