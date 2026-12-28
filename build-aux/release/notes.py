#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Release notes for GitHub, from the metainfo entry of the version in
meson.build.

    notes.py --version       print the version
    notes.py [--tag vX.Y.Z]  print the notes as Markdown; with --tag, fail
                             unless the tag names that version
"""

import argparse
import pathlib
import re
import sys
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[2]
METAINFO = ROOT / 'data' / 'io.github.mauriciobc.Babble.metainfo.xml.in'

INSTALL = """\
## Which file to download

| File | For |
|---|---|
| `.flatpak` | Any distribution with Flatpak and Flathub, x86_64 or aarch64 |
| `.rpm` | Fedora 45 or later |
| `.deb` | Ubuntu 26.10 or later, Debian testing |
| `.pkg.tar.zst` | Arch Linux |
| `.AppImage` | Other distributions, with nothing to install |

Everything but the Flatpak is x86_64 only. `SHA256SUMS` lists the checksums.
"""


def text(element):
    return ' '.join(''.join(element.itertext()).split())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--version', action='store_true')
    parser.add_argument('--tag')
    args = parser.parse_args()

    version = re.search(r"version: '([^']+)'",
                        (ROOT / 'meson.build').read_text()).group(1)
    if args.version:
        print(version)
        return
    if args.tag and args.tag != 'v' + version:
        sys.exit('tag %s does not match version %s in meson.build'
                 % (args.tag, version))
    release = ET.parse(METAINFO).find(
        './releases/release[@version="%s"]' % version)
    if release is None:
        sys.exit('%s has no release entry for %s' % (METAINFO.name, version))
    for block in release.find('description'):
        if block.tag == 'ul':
            print('\n'.join('- ' + text(item) for item in block))
        else:
            print(text(block))
        print()
    print(INSTALL, end='')


if __name__ == '__main__':
    main()
