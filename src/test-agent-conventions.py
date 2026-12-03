# SPDX-License-Identifier: GPL-3.0-or-later

"""Mechanical stand-ins for agent-facing prose that used to live in CLAUDE.md.

Each check below replaces a convention that was only written as unstructured
text. Failures are the rule; the short labels are the documentation.
"""

import ast
import os
import re
import sys
from pathlib import Path

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

ROOT = Path(os.environ.get('BABBLE_SRCDIR')
            or os.path.dirname(os.path.abspath(__file__))).resolve()
REPO = ROOT.parent
failures = 0


def check(label, condition, detail=''):
    global failures
    if condition:
        print('ok - %s' % label)
        return
    failures += 1
    if detail:
        print('FAIL - %s: %s' % (label, detail))
    else:
        print('FAIL - %s' % label)


def iter_py(base, skip_vendor=True):
    for path in sorted(base.rglob('*.py')):
        rel = path.relative_to(REPO).as_posix()
        if skip_vendor and '/vendor/' in rel:
            continue
        if path.name.startswith('test-') or '/testkit/' in rel:
            continue
        yield path, rel


def read(path):
    return path.read_text(encoding='utf-8')


# --- SPDX headers (C48) -----------------------------------------------------

SPDX = 'SPDX-License-Identifier: GPL-3.0-or-later'
for path, rel in list(iter_py(ROOT)) + list(iter_py(REPO / 'plugins')):
    head = read(path)[:300]
    check('%s carries SPDX GPL-3.0-or-later' % rel,
          SPDX in head)


# --- i18n import rule (C40) -------------------------------------------------

ALLOW_GETTEXT = {
    'src/i18n.py',      # the catalogue cache
    'src/plugin.py',    # public plugin.gettext re-export
}
for path, rel in iter_py(ROOT):
    tree = ast.parse(read(path), filename=rel)
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == 'gettext' or alias.name.startswith('gettext.'):
                    hits.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.module == 'gettext':
            hits.append(node.lineno)
    if rel in ALLOW_GETTEXT:
        check('%s may import stdlib gettext' % rel, True)
        continue
    check('%s does not import stdlib gettext' % rel, not hits,
          'lines %s' % hits if hits else '')


# --- stylesheet ownership (C21) ---------------------------------------------

STYLE_LOAD = re.compile(
    r'''(?:load_from_path|load_from_file|load_from_resource)\s*\(\s*[^)]*style\.css''',
    re.I)
for path, rel in iter_py(ROOT):
    text = read(path)
    if 'CssProvider' not in text:
        continue
    check('%s does not load style.css through CssProvider' % rel,
          STYLE_LOAD.search(text) is None,
          'AdwApplication already loads the resource stylesheet')


# --- media-policy key monopoly (inside C44) ---------------------------------

MEDIA_KEYS = (
    'autoplay-animated-media',
    'media-autoload',
    'remote-media',
    'inline-animated-media',
)
# Who may *read* a gate key for a decision. Preferences may read/write for
# the UI. mediainline.inline_enabled reads the inline switch for lifecycle.
# remotemedia may *write* a remembered choice after the dialog.
ALLOW_MEDIA_KEY_READ = {
    'src/mediapolicy.py',
    'src/preferences.py',
    'src/mediainline.py',  # inline_enabled() + changed:: signal only
}
ALLOW_MEDIA_KEY_WRITE = {
    'src/preferences.py',
    'src/remotemedia.py',
}
GETTER = re.compile(
    r'''\.get_(?:boolean|string|int|double|value)\(\s*['"](%s)['"]'''
    % '|'.join(re.escape(k) for k in MEDIA_KEYS))
SETTER = re.compile(
    r'''\.set_(?:boolean|string|int|double|value)\(\s*['"](%s)['"]'''
    % '|'.join(re.escape(k) for k in MEDIA_KEYS))
CHANGED = re.compile(
    r'''['"]changed::(%s)['"]''' % '|'.join(re.escape(k) for k in MEDIA_KEYS))

media_read_ok = True
media_write_ok = True
for path, rel in iter_py(ROOT):
    text = read(path)
    if not any(k in text for k in MEDIA_KEYS):
        continue
    # Docstring mentions do not count: only call-like / signal forms.
    gets = GETTER.findall(text) + CHANGED.findall(text)
    sets = SETTER.findall(text)
    if gets and rel not in ALLOW_MEDIA_KEY_READ:
        media_read_ok = False
        check('%s does not read media-policy keys' % rel, False,
              'keys %s' % sorted(set(gets)))
    if sets and rel not in ALLOW_MEDIA_KEY_WRITE:
        media_write_ok = False
        check('%s does not write media-policy keys' % rel, False,
              'keys %s' % sorted(set(sets)))
check('media-policy key reads stay in the allowlist', media_read_ok)
check('media-policy key writes stay in the allowlist', media_write_ok)


# --- INTERFACE_LANGUAGES ↔ po/LINGUAS (C41) ---------------------------------

prefs = read(ROOT / 'preferences.py')
langs = re.search(r'INTERFACE_LANGUAGES\s*=\s*\((.*?)\)\s*\n\n', prefs, re.S)
check('INTERFACE_LANGUAGES is declared', langs is not None)
ui_codes = set()
if langs:
    ui_codes = set(re.findall(r'''\(\s*['"]([A-Za-z_]+)['"]''', langs.group(1)))
    ui_codes.discard('en')  # English ships without a po/ entry
linguas = {
    line.strip()
    for line in (REPO / 'po' / 'LINGUAS').read_text(encoding='utf-8').splitlines()
    if line.strip() and not line.strip().startswith('#')
}
check('INTERFACE_LANGUAGES matches po/LINGUAS',
      ui_codes == linguas,
      'ui=%s linguas=%s' % (sorted(ui_codes), sorted(linguas)))


# --- InlineEmojiText IM pin (C45), source-level so no display is needed -----

textemoji = read(ROOT / 'textemoji.py')
check("InlineEmojiText pins im-module to gtk-im-context-simple",
      "set_property('im-module', 'gtk-im-context-simple')" in textemoji
      or 'set_property("im-module", "gtk-im-context-simple")' in textemoji)


# --- clock format sites (C34) -----------------------------------------------

# Ban *display* clock strftime patterns (time-of-day shown to a reader).
# ISO wire formats that also contain %H:%M are fine.
CLOCK_PAT = re.compile(
    r'''['"](?:[^'"]*?%[-_]?[IHkl][^'"]*%M[^'"]*(?:%p)?|%[-_]?[IHkl]:%M(?:\s*%p)?)['"]''')
ISOISH = re.compile(r'%Y|%m|%d|%z|%Z|T%')
ALLOW_CLOCK = {
    'src/statustext.py',
    'src/scheduled.py',
    'src/composeschedule.py',
}
clock_ok = True
for path, rel in iter_py(ROOT):
    if rel in ALLOW_CLOCK:
        continue
    hits = []
    for i, line in enumerate(read(path).splitlines(), 1):
        if line.lstrip().startswith('#'):
            continue
        for match in CLOCK_PAT.finditer(line):
            if ISOISH.search(match.group(0)):
                continue
            hits.append(i)
            break
    if hits:
        clock_ok = False
        check('%s has no raw display-clock format' % rel, False,
              'lines %s' % hits)
check('display-clock formats stay in the allowlist', clock_ok)


if failures:
    print('%d failure(s)' % failures)
    sys.exit(1)
print('all agent-convention checks passed')
