#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The launcher runs the copy it belongs to: the build tree's runs the
source tree even when Babble is installed too, the installed one runs
pkgdatadir. Needs no display."""

import os
# Never the user's real dconf, whatever the launcher under test reads.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

srcdir = pathlib.Path(os.environ.get('BABBLE_SRCDIR') or os.getcwd())
builddir = pathlib.Path(os.environ.get('BABBLE_BUILDDIR') or os.getcwd())
built = builddir / 'src' / 'babble'
if not built.exists():
    print('SKIP - no configured launcher; run meson setup first')
    sys.exit(77)

failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s :: %s' % (name, detail))


PROBE = ('import runpy, sys; g = runpy.run_path(sys.argv[1]); import babble; '
         'print(babble.__file__); print(g["_bundle"])')


def loads(launcher):
    """The package and the bundle *launcher* picks, without starting it."""
    done = subprocess.run([sys.executable, '-c', PROBE, str(launcher)],
                          capture_output=True, text=True, timeout=30)
    lines = done.stdout.split()
    return [pathlib.Path(line) for line in lines] or done.stderr


with tempfile.TemporaryDirectory() as tmp:
    root = pathlib.Path(tmp)
    installed = root / 'share' / 'babble'
    (installed / 'babble').mkdir(parents=True)
    (installed / 'babble' / '__init__.py').write_text('')
    (installed / 'babble.gresource').write_bytes(b'')
    text = re.sub(r"^pkgdatadir = .*$", 'pkgdatadir = %r' % str(installed),
                  built.read_text(), flags=re.M)

    tree = root / 'tree'
    (tree / 'src').mkdir(parents=True)
    shutil.copy(srcdir / '__init__.py', tree / 'src')
    (tree / 'build' / 'src').mkdir(parents=True)
    (tree / 'build' / 'src' / 'babble').write_text(text)
    (tree / 'build' / 'src' / 'babble.gresource').write_bytes(b'')
    got = loads(tree / 'build' / 'src' / 'babble')
    check('the build tree runs its own source and bundle',
          got == [tree / 'src' / '__init__.py',
                  tree / 'build' / 'src' / 'babble.gresource'], got)

    (root / 'bin').mkdir()
    (root / 'bin' / 'babble').write_text(text)
    got = loads(root / 'bin' / 'babble')
    check('the installed launcher runs the installed copy',
          got == [installed / 'babble' / '__init__.py',
                  installed / 'babble.gresource'], got)

if failures:
    print('%d failure(s): %s' % (len(failures), ', '.join(failures)))
    sys.exit(1)
print('all launcher checks passed')
