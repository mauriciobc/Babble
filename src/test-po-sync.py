# SPDX-License-Identifier: GPL-3.0-or-later

"""The translation catalogues match the source, as a test.

Three PRs in one week (#192, #199, #201) added user-visible strings and
pasted their translation into po/pt_BR.po by hand without regenerating
po/babble.pot. msgfmt accepts such a catalogue, so the "po check" tests
stayed green while German, Spanish and French showed those 12 strings in
English and pt_BR carried entries the template did not have.

So, in order:

1. babble.pot holds exactly what xgettext extracts from POTFILES.in
   (when xgettext is installed, as in CI; without it, at least every
   literal passed to _()/ngettext() in a listed Python file).
2. Every catalogue in LINGUAS has exactly the template's messages.
3. None of them is fuzzy or untranslated: po/README.md promises complete
   catalogues, and a fuzzy entry is shown to nobody.

The fix for a failure is always the same:

    meson compile -C build babble-pot babble-update-po

then translate what is empty or fuzzy.
"""

import ast
import os
# Never the user's real dconf (the settings isolation test asks it of
# every test, even one that reads no settings).
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import subprocess
import sys
import tempfile

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
root = os.path.dirname(srcdir)
po_dir = os.path.join(root, 'po')
xgettext = sys.argv[1] if len(sys.argv) > 1 else ''

failures = 0


def check(label, condition):
    global failures
    if not condition:
        failures += 1
        print('FAIL - %s' % label)
    else:
        print('ok - %s' % label)


def parse(path):
    """{(msgctxt, msgid, msgid_plural): (msgstrs, fuzzy)}, header and
    obsolete (#~) entries left out."""
    entries = {}
    fields = {}
    fuzzy = False
    last = None

    def flush():
        nonlocal fields, fuzzy
        if 'msgid' in fields:
            key = (fields.get('msgctxt'), fields['msgid'],
                   fields.get('msgid_plural'))
            strs = [v for k, v in sorted(fields.items())
                    if k.startswith('msgstr')]
            entries[key] = (strs, fuzzy)
        fields = {}
        fuzzy = False

    with open(path, encoding='utf-8') as handle:
        for line in handle:
            line = line.strip()
            if not line:
                flush()
            elif line.startswith('#~'):
                continue
            elif line.startswith('#,'):
                fuzzy = fuzzy or 'fuzzy' in line
            elif line.startswith('#'):
                continue
            elif line.startswith('"'):
                fields[last] += ast.literal_eval(line)
            else:
                keyword, _space, value = line.partition(' ')
                if keyword in ('msgid', 'msgctxt') and 'msgstr' in fields:
                    flush()
                fields[keyword] = ast.literal_eval(value)
                last = keyword
    flush()
    entries.pop((None, '', None), None)
    return entries


def listed():
    with open(os.path.join(po_dir, 'POTFILES.in'), encoding='utf-8') as f:
        return [line.strip() for line in f
                if line.strip() and not line.startswith('#')]


def show(keys, limit=10):
    for key in sorted(keys, key=lambda k: k[1])[:limit]:
        print('    %r' % key[1][:90])
    if len(keys) > limit:
        print('    ... and %d more' % (len(keys) - limit))


pot = parse(os.path.join(po_dir, 'babble.pot'))
template = set(pot)

if xgettext:
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, 'fresh.pot')
        subprocess.run(
            [xgettext, '--from-code=UTF-8', '-k_', '-kN_', '-kC_:1c,2',
             '-kNC_:1c,2', '-f', os.path.join(po_dir, 'POTFILES.in'),
             '-D', root, '-o', out],
            check=True, capture_output=True)
        fresh = set(parse(out))
    show(fresh - template)
    check('babble.pot has every string xgettext extracts (%d new)'
          % len(fresh - template), fresh <= template)
    show(template - fresh)
    check('babble.pot has no string the source dropped (%d stale)'
          % len(template - fresh), template <= fresh)
else:
    print('# xgettext not found: checking the Python literals only')
    ids = {key[1] for key in pot} | {key[2] for key in pot if key[2]}
    missing = set()
    for name in listed():
        if not name.endswith('.py'):
            continue
        with open(os.path.join(root, name), encoding='utf-8') as module:
            tree = ast.parse(module.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) \
                    and isinstance(node.func, ast.Name) \
                    and node.func.id in ('_', 'gettext', 'ngettext'):
                count = 2 if node.func.id == 'ngettext' else 1
                for arg in node.args[:count]:
                    if isinstance(arg, ast.Constant) \
                            and isinstance(arg.value, str) \
                            and arg.value not in ids:
                        missing.add((None, arg.value, None))
    show(missing)
    check('babble.pot has every Python string (%d new)' % len(missing),
          not missing)

with open(os.path.join(po_dir, 'LINGUAS'), encoding='utf-8') as f:
    languages = f.read().split()
for lang in languages:
    catalogue = parse(os.path.join(po_dir, lang + '.po'))
    absent = template - set(catalogue)
    extra = set(catalogue) - template
    show(absent)
    check('%s.po has every template message (%d absent)'
          % (lang, len(absent)), not absent)
    show(extra)
    check('%s.po has nothing the template lacks (%d extra)'
          % (lang, len(extra)), not extra)
    open_ = {key for key, (strs, fuzzy) in catalogue.items()
             if key in template and (fuzzy or not all(strs))}
    show(open_)
    check('%s.po is complete (%d fuzzy or untranslated)'
          % (lang, len(open_)), not open_)

if failures:
    print('%d checks failed; run meson compile -C build babble-pot '
          'babble-update-po, then translate' % failures)
    sys.exit(1)
print('all po sync checks passed')
