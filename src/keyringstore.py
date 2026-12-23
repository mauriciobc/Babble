# SPDX-License-Identifier: GPL-3.0-or-later
"""Secret Service storage: the one place secrets reach the keyring.

The transport in ``mastodon`` and the OAuth calls in ``clientoauth`` call
in here, and everything here goes through libsecret's ``password_*``
calls, never ``Secret.Service``. Those pick the store: the session keyring,
or in a Flatpak with the secret portal an encrypted file of the app's own.
``Secret.Service`` is always the session keyring, so a login written with
it cannot be read back there.
"""

import os
import queue
import threading

import gi

gi.require_version('Secret', '1')

from gi.repository import Gio, GLib, GObject, Secret
SECRET_SCHEMA = Secret.Schema.new('io.github.mauriciobc.Babble',
                                  Secret.SchemaFlags.NONE,
                                  {
                                      'instance': Secret.SchemaAttributeType.STRING,
                                      'kind': Secret.SchemaAttributeType.STRING,
                                  })

# (task, operation) pairs for the one thread that calls libsecret.
_calls = queue.SimpleQueue()
_worker = None

# What a Flatpak is told about its own sandbox.
FLATPAK_INFO = '/.flatpak-info'
SECRET_SERVICE = 'org.freedesktop.secrets'

def permission_command(info=FLATPAK_INFO):
    """The command that lets this Flatpak use the session keyring, or None
    when there is nothing to grant.

    The Flatpak ships without that permission: with the secret portal
    libsecret keeps an encrypted file and never needs it. On a desktop
    without the portal libsecret turns to the session keyring instead,
    and the sandbox answers as if no keyring were running.
    """
    if not os.path.exists(info):
        return None
    sandbox = GLib.KeyFile()
    try:
        sandbox.load_from_file(info, GLib.KeyFileFlags.NONE)
        app_id = sandbox.get_string('Application', 'name')
    except GLib.Error:
        return None
    try:
        if sandbox.get_string('Session Bus Policy',
                              SECRET_SERVICE) in ('talk', 'own'):
            return None
    except GLib.Error:
        pass  # no policy for it: not granted
    return 'flatpak override --user --talk-name=%s %s' % (
        SECRET_SERVICE, app_id)

def _work():
    while True:
        task, operation = _calls.get()
        # Worker thread: the keyring only, no widget or GSettings access.
        try:
            value = operation(task.get_cancellable())
        except GLib.Error as failure:
            task.return_error(failure)
        except Exception as failure:  # the thread must outlive a bad call
            task.return_error(GLib.Error(
                str(failure), 'mastodon-keyring-error-quark', 0))
        else:
            task.return_value(GObject.Value(GObject.TYPE_PYOBJECT, (value,)))
        del task, operation  # not kept while waiting for the next call

def _run(operation, callback, cancellable):
    """Run the blocking *operation(cancellable)* on the keyring thread,
    then *callback(value, error)* on the main loop.

    A chain of async D-Bus calls on the main loop needs one loop iteration
    per step (the service, its session, the lookup), and at launch each of
    those waited behind a first-frame redraw: the token, and with it the
    first request, arrived 130-580 ms after the window was up, for a lookup
    that takes 7 ms. A thread finishes while the window is still being
    built and hands the result over in a single dispatch.

    One thread, so that calls never overlap: libsecret 0.21.8's file store
    can deadlock when they do (GNOME/libsecret#118). And a thread of our
    own, not ``Gio.Task.run_in_thread``: that store writes its file on the
    same GLib pool, which calls waiting for their turn would fill.
    """
    global _worker

    def done(_source, task, _data):
        try:
            _ok, (value,) = task.propagate_value()
        except GLib.Error as failure:
            callback(None, failure)
            return
        callback(value, None)

    if _worker is None:
        _worker = threading.Thread(target=_work, name='keyring', daemon=True)
        _worker.start()
    _calls.put((Gio.Task.new(None, cancellable, done, None), operation))

def store_secret_async(instance, kind, payload, callback=None,
                       cancellable=None):
    """Write *payload* to the keyring without blocking the main loop.

    *callback* receives None once the entry is stored, or the GLib.Error
    that stopped it. A keyring that will not take the secret is not a
    transport failure, but the caller has to learn about it: an account
    recorded without a recoverable token is an account that silently
    signs the user out on the next start.
    """
    attributes = {'instance': instance, 'kind': kind}
    _run(lambda token: Secret.password_store_sync(
             SECRET_SCHEMA, attributes, Secret.COLLECTION_DEFAULT,
             'Babble: %s' % instance, payload, token),
         _error_only(callback), cancellable)

def load_secret_async(instance, kind, callback, cancellable=None):
    """Read a keyring entry without blocking the main loop.

    *callback* is ``callback(value, error=None)``, called on the main
    loop. ``value`` is the secret text, or None when the entry is absent.
    A keyring that cannot be read (locked, missing service, D-Bus
    failure) is not an absence: *error* is the ``GLib.Error`` and *value*
    is None. Every callback takes both arguments.
    """
    attributes = {'instance': instance, 'kind': kind}
    _run(lambda token: Secret.password_lookup_sync(
             SECRET_SCHEMA, attributes, token),
         callback, cancellable)

def clear_secret_async(instance, kind, callback=None, cancellable=None):
    """Remove a keyring entry without blocking the main loop.

    *callback* receives None, or the GLib.Error that stopped it. An
    entry that will not delete leaves a live token behind, so the caller
    is told rather than left to assume the removal took. An entry that
    was not there is not an error.
    """
    attributes = {'instance': instance, 'kind': kind}
    _run(lambda token: Secret.password_clear_sync(
             SECRET_SCHEMA, attributes, token),
         _error_only(callback), cancellable)

def _error_only(callback):
    """*callback(error)* as the callback :func:`_run` expects."""
    def done(_value, error):
        if callback is not None:
            callback(error)
    return done
