# SPDX-License-Identifier: GPL-3.0-or-later
"""Run plain-data work on a worker thread and hear of it on the main loop.

Shared by Catch Up (its fetch and store work) and Feed Chef's post cache.
"""

from gi.repository import Gio, GObject


def run_in_thread(work, done):
    """Call ``work()`` on a worker thread and ``done(value, error)`` on the
    main context with its return value, or ``None`` and the exception.
    *work* must touch plain data only: no widget, no GSettings."""

    def thread(task, _source, _data, _cancellable):
        try:
            outcome = (work(), None)
        except Exception as failure:  # handed to done()
            outcome = (None, failure)
        # Always return, or the task never calls back.
        task.return_value(GObject.Value(GObject.TYPE_PYOBJECT, outcome))

    def finished(_source, task, _data):
        _ok, outcome = task.propagate_value()
        done(*outcome)

    task = Gio.Task.new(None, None, finished, None)
    task.run_in_thread(thread)
