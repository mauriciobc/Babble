#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check that an installed Babble starts and has what it needs.

    smoke.py babble        start this command
    smoke.py --libraries   load every library, plugin loader and module it
                           uses; BABBLE_DATADIR says where it is installed
                           (default /usr/share/babble)

Run inside a session bus and a display (release.yml uses headless mutter).
"Started" means the main window answers on the session bus, so a crash or a
missing library fails here and not on a reader's machine.
"""

import os
import subprocess
import sys
import tempfile
import time

APP_ID = 'io.github.mauriciobc.Babble'
TYPELIBS = {
    'Gtk': '4.0', 'Adw': '1', 'Soup': '3.0', 'Secret': '1',
    'GtkSource': '5', 'Spelling': '1', 'Peas': '2', 'WebKit': '6.0',
    'GnomeDesktop': '4.0', 'Gly': '2', 'GlyGtk4': '2', 'Gst': '1.0',
    'GstApp': '1.0', 'GstPlay': '1.0', 'GstPbutils': '1.0',
    'GstVideo': '1.0',
}
ELEMENTS = ('playbin3', 'souphttpsrc', 'gtk4paintablesink', 'glsinkbin')


def check_libraries():
    import importlib
    import gi
    # As the launcher does; the plugins import babble.
    datadir = os.environ.get('BABBLE_DATADIR', '/usr/share/babble')
    sys.path.insert(1, datadir)
    for name, version in TYPELIBS.items():
        gi.require_version(name, version)
        importlib.import_module('gi.repository.' + name)
    from gi.repository import Gst, Peas
    Gst.init(None)
    missing = [e for e in ELEMENTS if not Gst.ElementFactory.find(e)]
    if missing:
        sys.exit('missing GStreamer elements: ' + ', '.join(missing))
    engine = Peas.Engine.new()
    engine.enable_loader('python')
    engine.add_search_path(datadir + '/plugins', None)
    engine.rescan_plugins()
    if not engine.get_n_items():
        sys.exit('libpeas finds no plugin')
    if not engine.load_plugin(engine.get_item(0)):
        sys.exit('the libpeas Python loader does not work')
    for name in ('numpy', 'py3langid', 'kmedoids', 'segno'):
        importlib.import_module(name)
    print('ok - libraries, plugins and Feed Chef modules')


def call(dest, path, method, *args):
    """The printed answer of a session bus call, '' when it fails."""
    return subprocess.run(
        ['gdbus', 'call', '--session', '--timeout', '2', '--dest', dest,
         '--object-path', path, '--method', method, *args],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True).stdout


def window_answers():
    # Ask who owns the name first: calling the application while nobody
    # does makes the bus start a second copy from its service file.
    owned = call('org.freedesktop.DBus', '/org/freedesktop/DBus',
                 'org.freedesktop.DBus.NameHasOwner', APP_ID)
    return 'true' in owned and bool(
        call(APP_ID, '/' + APP_ID.replace('.', '/') + '/window/1',
             'org.gtk.Actions.List'))


def check_start(command):
    with tempfile.TemporaryFile('w+') as log:
        app = subprocess.Popen(command, stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 40
            started = False
            while time.monotonic() < deadline and app.poll() is None:
                if window_answers():
                    started = True
                    break
                time.sleep(0.5)
            time.sleep(3)  # a crash just after the first frame counts too
            alive = app.poll() is None
        finally:
            app.terminate()
            try:
                app.wait(10)
            except subprocess.TimeoutExpired:
                app.kill()
                app.wait()
        log.seek(0)
        output = log.read()
    print(output)
    if not started or not alive or 'Traceback' in output:
        sys.exit('FAIL - %s did not start cleanly' % command[0])
    print('ok - the main window opened')


if __name__ == '__main__':
    if sys.argv[1] == '--libraries':
        check_libraries()
    else:
        check_start(sys.argv[1:])
