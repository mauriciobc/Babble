# SPDX-License-Identifier: GPL-3.0-or-later

"""A private Xvfb for the tests that need a real X11 window.

``start_xvfb()`` must run before ``import gi``: the display it finds goes
into ``DISPLAY``, and GDK reads that when it initialises. Test-only; never
installed.
"""

import atexit
import os
import subprocess

_xvfb = None


def _dies_with_us():
    # Runs in the child before exec: the kernel sends Xvfb SIGTERM when the
    # test process dies, however it dies (an exception, meson's timeout,
    # SIGKILL), so an Xvfb can never outlive the test.
    import ctypes
    import signal
    ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)


def _stop():
    if _xvfb is not None and _xvfb.poll() is None:
        _xvfb.terminate()
        try:
            _xvfb.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _xvfb.kill()
            _xvfb.wait()


atexit.register(_stop)


def start_xvfb():
    """Start an X server of this test's own and point DISPLAY at it.

    Xvfb picks the number itself (``-displayfd``): looking for a free one
    first let two tests that started together share a server, and the one
    that finished first took it away from the other."""
    global _xvfb
    if os.environ.get('BABBLE_KEEP_DISPLAY'):
        return
    reader, writer = os.pipe()
    _xvfb = subprocess.Popen(
        ['Xvfb', '-displayfd', str(writer), '-screen', '0', '1280x1024x24'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        pass_fds=(writer,), preexec_fn=_dies_with_us)
    os.close(writer)
    # Empty when Xvfb ended without a display: its end of the pipe closed.
    with os.fdopen(reader) as pipe:
        number = pipe.readline().strip()
    if number:
        os.environ['DISPLAY'] = ':' + number
