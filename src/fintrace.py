# SPDX-License-Identifier: GPL-3.0-or-later
"""Trace GObject wrapper finalization off the main thread (BABBLE_FINTRACE=1).

A GObject wrapper collected on a worker thread can be the last reference the
process holds (a dropped callback chain that ends in a Gio.Task or a
Gtk.TextBuffer), and its C-side finalization then runs there — the crash class
behind the gtk_text_view_set_buffer teardown (gtktextlinedisplaycache.c:782).

``watch(obj, label)`` is called on the main thread right after construction;
it holds a GObject weak ref and records, when the wrapper is collected on a
thread other than the main one, the thread and a short stack. Records drain
through an idle callback on the main loop; anything off-main also prints one
line to stderr:

    fintrace: <label> finalized on <thread>

Inert unless ``BABBLE_FINTRACE=1``.
"""

from __future__ import annotations

import os
import sys
import threading
import traceback

from gi.repository import GLib

_enabled: bool | None = None
_main_ident: int | None = None
_records: list[dict] = []


def enabled() -> bool:
    """Read ``BABBLE_FINTRACE`` once; ``1`` turns the tracer on."""
    global _enabled, _main_ident
    if _enabled is None:
        _enabled = os.environ.get('BABBLE_FINTRACE') == '1'
        _main_ident = threading.main_thread().ident
    return _enabled


def watch(obj, label: str) -> None:
    """Record where *obj*'s wrapper is finalized. Main thread only; call
    right after construction. No-op unless the tracer is enabled."""
    if not enabled():
        return
    obj.weak_ref(_on_finalized, label)


def _on_finalized(label: str) -> None:
    """Weak-ref callback: runs on the finalizing thread."""
    ident = threading.get_ident()
    _records.append({
        'label': label,
        'thread': threading.current_thread().name,
        'ident': ident,
        'main': ident == _main_ident,
        'stack': traceback.format_stack(limit=8),
    })
    GLib.idle_add(_drain)


def _drain() -> bool:
    """Move records out on the main loop; report the off-main ones."""
    global _records
    records = _records
    if records:
        _records = []
        for record in records:
            if not record['main']:
                print('fintrace: %s finalized on %s'
                      % (record['label'], record['thread']),
                      file=sys.stderr, flush=True)
    return GLib.SOURCE_REMOVE


def drain() -> list[dict]:
    """Every record so far, oldest first; empties the store. Any thread."""
    records = _records[:]
    _records.clear()
    return records


def records() -> list[dict]:
    """Copy of the records so far; the store is untouched."""
    return list(_records)


def reset() -> None:
    """Forget everything recorded so far (tests)."""
    _records.clear()
