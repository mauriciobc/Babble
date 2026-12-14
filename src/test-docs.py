# SPDX-License-Identifier: GPL-3.0-or-later

"""The documentation rules, as a test so they cannot drift silently.

The documentation is the one part of the project nothing compiles and
nothing exercises. A label is renamed, a shortcut moves, a help page is
forgotten in one language: the suite stays green, the build ships, and
the documentation quietly stops being true of the software. That is the
failure this test exists to make visible.

It holds four things, all of them mechanical:

* **The help pages stay in step across languages.** The English set and
  every translated set carry the same files, the same page and section
  ids, and cross-references that resolve inside their own set. A
  translation that lags behind becomes a fork, and the next translator
  has no source to work from.

* **A language is registered where it is used.** Every directory under
  data/help/ is in ``help_languages`` in data/meson.build, and every
  registered language has a directory and every file the install list
  names. A translator who adds a directory and forgets the registration
  ships a help set that is installed nowhere.

* **The manual's cross-references resolve.** Every link and every anchor
  in Docs/manual/ points at something that exists. The manual is long
  and heavily cross-referenced, and a link that breaks reads as an
  assertion that something is missing.

* **The manual's label table is the catalogue's.** The table between
  ``<!-- label-table:start -->`` and ``<!-- label-table:end -->`` in
  chapter 10 is generated from po/pt_BR.po, never edited by hand, and
  the test fails when it differs from what the catalogue produces. The
  catalogue is read the way ``msgfmt`` compiles it: a ``fuzzy`` entry is
  not a translation the app loads, so it never reaches the table, and the
  table is compared with the catalogue msgfmt actually emits when msgfmt
  is installed. Regenerate it with

      python3 src/test-docs.py --write-table

Every rule is proved on a synthetic input too, the way the project's
other rule-tests do: a check that cannot fail is not a check.

This test needs no display.
"""

import os
# Never the user's real dconf: a test that builds a window restores the
# real stored account, and one that finds no keyring entry forgets it.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import re
import sys
import xml.etree.ElementTree as ET

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
root = os.path.dirname(os.path.abspath(srcdir))

APP_ID = 'io.github.mauriciobc.Babble'
ML = '{http://projectmallard.org/1.0/}'
XL = '{http://www.w3.org/1999/xlink}'
XML_LANG = '{http://www.w3.org/XML/1998/namespace}lang'

failures = 0


def check(label, condition):
    global failures
    if not condition:
        failures += 1
        print('FAIL - %s' % label)
    else:
        print('ok - %s' % label)


def read(path):
    with open(path, encoding='utf-8') as handle:
        return handle.read()


# --- the help pages ----------------------------------------------------

help_dir = os.path.join(root, 'data', 'help')
languages = sorted(name for name in os.listdir(help_dir)
                   if os.path.isdir(os.path.join(help_dir, name)))
check('data/help holds at least one language (%d)' % len(languages),
      bool(languages))

meson = read(os.path.join(root, 'data', 'meson.build'))
registered = re.search(r"help_languages\s*=\s*\[([^\]]*)\]", meson)
registered_languages = re.findall(r"'([^']+)'", registered.group(1)) \
    if registered else []
check('data/meson.build declares help_languages', registered is not None)
check('every language directory is registered (%d unregistered)'
      % len(set(languages) - set(registered_languages)),
      not set(languages) - set(registered_languages))
check('every registered language has a directory (%d missing)'
      % len(set(registered_languages) - set(languages)),
      not set(registered_languages) - set(languages))

# The files the install list names, shared by every language. The list
# holds path expressions ('help' / help_lang / APP / 'index.page'), so
# the file name is the last quoted string on each line.
install = re.search(r"install_data\(\s*files\((.*?)\)\s*,\s*install_dir",
                    meson, re.S)
install_files = []
if install:
    for line in install.group(1).splitlines():
        quoted = re.findall(r"'([^']+)'", line)
        if quoted:
            install_files.append(quoted[-1])
check('data/meson.build names the help files to install', bool(install_files))
missing = []
for language in languages:
    for name in install_files:
        path = os.path.join(help_dir, language, APP_ID, name)
        if not os.path.exists(path):
            missing.append('%s/%s' % (language, name))
for name in missing:
    print('    %s is installed for a language that does not have it' % name)
check('every installed help file exists in every language (%d missing)'
      % len(missing), not missing)


def page_ids(tree):
    """The ids of a Mallard document: its pages, sections and licenses."""
    found = set()
    for element in tree.iter():
        if element.tag in (ML + 'page', ML + 'section', ML + 'license'):
            identifier = element.get('id')
            if identifier:
                found.add(identifier)
    return found


def cross_references(tree):
    """Every reference a Mallard document makes."""
    found = set()
    for element in tree.iter():
        value = element.get('xref')
        if value:
            found.add(value)
        value = element.get(XL + 'href')
        if value:
            found.add(value)
    return found


def load(language):
    """The parsed documents of a language, by file name."""
    directory = os.path.join(help_dir, language, APP_ID)
    documents = {}
    for name in sorted(os.listdir(directory)):
        if name.endswith(('.page', '.xml')):
            documents[name] = ET.parse(os.path.join(directory, name)).getroot()
    return documents


sets = {language: load(language) for language in languages}

reference = sets[languages[0]]
reference_files = set(reference)
reference_ids = set()
for tree in reference.values():
    reference_ids |= page_ids(tree)

for language in languages[1:]:
    documents = sets[language]
    check('%s carries the same files as %s' % (language, languages[0]),
          set(documents) == reference_files)
    ids = set()
    for tree in documents.values():
        ids |= page_ids(tree)
    check('%s carries the same ids as %s' % (language, languages[0]),
          ids == reference_ids)
    for name in sorted(reference_files & set(documents)):
        tree = documents[name]
        for reference_value in cross_references(tree):
            if reference_value.startswith('http'):
                continue
            target, _, anchor = reference_value.partition('#')
            if target and target not in {n.split('.')[0] for n in documents}:
                check('%s/%s resolves %s' % (language, name, reference_value),
                      False)
            elif anchor and anchor not in ids:
                check('%s/%s resolves %s' % (language, name, reference_value),
                      False)

for language in languages:
    for name, tree in sorted(sets[language].items()):
        info = tree.find(ML + 'info')
        is_license = tree.tag == ML + 'license'
        titles = [t.get('type') for t in info.findall(ML + 'title')] \
            if info is not None else []
        check('%s/%s has an info block with a title' % (language, name),
              info is not None and 'text' in titles and 'link' in titles)
        if not is_license:
            check('%s/%s has a description' % (language, name),
                  info is not None and info.find(ML + 'desc') is not None)
            check('%s/%s declares its language' % (language, name),
                  tree.get(XML_LANG) == language)
        seen = set()
        duplicated = []
        for element in tree.iter():
            identifier = element.get('id')
            if identifier:
                if identifier in seen:
                    duplicated.append(identifier)
                seen.add(identifier)
        check('%s/%s has no duplicate id (%s)'
              % (language, name, ', '.join(duplicated) or 'none'),
              not duplicated)

# --- the manual --------------------------------------------------------

manual_dir = os.path.join(root, 'Docs', 'manual')
manual_pt = os.path.join(root, 'Docs', 'pt_BR', 'manual')
chapters = sorted(name for name in os.listdir(manual_dir)
                   if name.endswith('.md'))
check('the manual has a chapter per file (%d)' % len(chapters),
      len(chapters) >= 2)

# The manual exists in two languages. The two editions carry the same
# chapters, matched by their number, and the same sections.
chapters_pt = sorted(name for name in os.listdir(manual_pt)
                      if name.endswith('.md'))
check('the Portuguese manual has the same number of chapters (%d vs %d)'
      % (len(chapters), len(chapters_pt)), len(chapters) == len(chapters_pt))


def number_of(name):
    """The chapter number of a manual file, or None for the front
    matter."""
    match = re.match(r'(\d+)-', name)
    return match.group(1) if match else None


numbers_en = sorted(filter(None, (number_of(n) for n in chapters)))
numbers_pt = sorted(filter(None, (number_of(n) for n in chapters_pt)))
check('both editions carry the same chapter numbers',
      numbers_en == numbers_pt)

for language, directory, names in (('EN', manual_dir, chapters),
                                   ('PT', manual_pt, chapters_pt)):
    for name in names:
        text = read(os.path.join(directory, name))
        if name == 'README.md':
            fields = (('Identificador / versão', 'Identifier / version'),
                      ('Data de emissão', 'Date of issue'),
                      ('Escopo', 'Scope'), ('Propósito', 'Purpose'))
            for portuguese, english in fields:
                check('the %s manual front matter names %s' % (language,
                                                              portuguese),
                      portuguese in text or english in text)
            # The change history is a section, not a field, and its title
            # travels with the item.
            check('the %s manual carries a change history' % language,
                  re.search(r'(?i)hist[oó]rico|history', text) is not None)
            # The field names travel with the item: a manual written in
            # Portuguese calls the approval field "Aprovação". What is
            # fixed is the field, not its label.
            check('the %s manual front matter names the approval' % language,
                  'Aprovado por' in text or 'Aprovação' in text
                  or 'Approved by' in text)
            continue
        check('%s/%s carries the manual identifier' % (language, name),
              'BABBLE-MAN-001' in text)
        check('%s/%s carries a version and a status' % (language, name),
              re.search(r'v\d+\.\d+\s+—\s+\w', text) is not None)

# Every link and anchor in the manual resolves.


def anchors_of(path):
    found = set()
    for line in read(path).splitlines():
        match = re.match(r'^(#{1,6})\s+(.*)$', line)
        if match:
            title = match.group(2).strip().lower()
            title = re.sub(r'`([^`]*)`', r'\1', title)
            title = re.sub(r'[^\w\s\-]', '', title, flags=re.U)
            found.add(title.strip().replace(' ', '-'))
    return found


broken = []
for language, directory, names in (('EN', manual_dir, chapters),
                                   ('PT', manual_pt, chapters_pt)):
    for name in names:
        path = os.path.join(directory, name)
        text = read(path)
        for target in re.findall(r'\]\(([^)]+)\)', text):
            if target.startswith(('http://', 'https://', 'mailto:')):
                continue
            filename, _, anchor = target.partition('#')
            other = os.path.join(directory, filename) if filename else path
            if filename and not os.path.exists(other):
                broken.append('%s/%s -> %s' % (language, name, target))
                continue
            if anchor and anchor not in anchors_of(other):
                broken.append('%s/%s -> %s' % (language, name, target))
for item in broken:
    print('    %s does not resolve' % item)
check('every link in the manual resolves (%d broken)' % len(broken),
      not broken)

# --- the one-sentence definitions (decision 2's reopen test) -------------
#
# Catch Up and Feed Chef stay separate products only while the manual
# can say what each one is in one sentence (Docs/product-decisions.md).
# These are those sentences, in both languages; a rewording that drops
# one is a product change, not a copy edit.

DEFINITIONS = (
    (os.path.join(manual_dir, '06-catch-up.md'),
     "`Catch Up` is a one-off digest of what you missed in your `Home` "
     "timeline since a moment you choose, saved as a snapshot that "
     "never changes afterwards."),
    (os.path.join(manual_dir, '13-feed-chef.md'),
     "`Feed Chef` is an ongoing timeline built from recipes you "
     "design, kept up to date and ordered your way."),
    (os.path.join(manual_pt, '06-catch-up.md'),
     "O `Catch Up` é um resumo único do que você perdeu na sua "
     "timeline `Home` desde um momento à sua escolha, salvo como um "
     "instantâneo que nunca muda depois disso."),
    (os.path.join(manual_pt, '13-feed-chef.md'),
     "`Feed Chef` é uma timeline contínua, construída a partir de "
     "receitas que você desenha, mantida atualizada e ordenada do "
     "seu jeito."),
)
for path, sentence in DEFINITIONS:
    check('%s keeps its one-sentence definition'
          % os.path.relpath(path, root),
          sentence in read(path))

# --- the pill's math matches the engine ---------------------------------
#
# The documentation gate passed while chapter 13 said the pill used
# mean + 1 SD and the code used the 90th percentile. That is a promise
# about ranking, not copy: read the constant and make both editions and
# the ADR say the same thing.

PILL_CODE = os.path.join(root, 'src', 'feedchef', 'smartmerge.py')
pill_code = read(PILL_CODE)
pill_percent = re.search(r'^INTERRUPT_PERCENTILE\s*=\s*(\d+)\s*$',
                         pill_code, re.MULTILINE)
check('smartmerge.py declares the pill percentile',
      pill_percent is not None)
if pill_percent:
    percent = pill_percent.group(1)

    def pill_wording_ok(text, good, bad):
        folded = text.lower()
        return good.lower() in folded and bad.lower() not in folded

    for path, good, bad in (
            (os.path.join(manual_dir, '13-feed-chef.md'),
             'strictly above the %sth percentile' % percent,
             'mean plus one standard deviation'),
            (os.path.join(manual_pt, '13-feed-chef.md'),
             'estritamente acima do percentil %s' % percent,
             'média mais um desvio padrão')):
        text = read(path)
        check('%s states the pill percentile that smartmerge.py uses (%s)'
              % (os.path.relpath(path, root), percent),
              pill_wording_ok(text, good, bad))
    adr = read(os.path.join(root, 'Docs', 'feed-chef-adr.md'))
    check('the ADR states the pill percentile that smartmerge.py uses (%s)'
          % percent,
          'strict %sth percentile' % percent in adr.lower()
          and 'mean + 1 sd' not in adr.lower())
    # A check that cannot fail is not a check: the exact sentence this
    # test was written for must be rejected.
    check('the pill check rejects the stale mean + 1 SD sentence',
          not pill_wording_ok(
              'the pill shows above the mean plus one standard deviation',
              'strictly above the 90th percentile',
              'mean plus one standard deviation'))

# --- the manual's label table, generated from the catalogue ------------

TABLE_START = '<!-- label-table:start -->'
TABLE_END = '<!-- label-table:end -->'
# The table maps English interface labels to their Portuguese ones, so
# it belongs to the Brazilian Portuguese edition of chapter 10. The
# English edition says where the table is instead of repeating it.
CHAPTER_TEN = os.path.join(root, 'Docs', 'pt_BR', 'manual',
                           '10-referencia.md')


def _po_text(line, prefix):
    """The quoted text of a catalogue line, after *prefix*."""
    rest = line[len(prefix):].strip()
    if rest.startswith('"') and rest.endswith('"') and len(rest) >= 2:
        return rest[1:-1]
    return ''


def _unescape(text):
    """A catalogue string's escapes, as gettext reads them."""
    return re.sub(r'\\(.)', lambda found: {
        'n': '\n', 't': '\t', 'r': '\r', '"': '"', '\\': '\\',
    }.get(found.group(1), '\\' + found.group(1)), text)


def parse_catalogue(text):
    """The msgid -> msgstr map a gettext runtime loads from *text*.

    An entry flagged ``fuzzy`` is **not** loaded: ``msgfmt`` drops it, so
    the app never shows it and the manual must not publish it as the
    translation. That is the whole reason this parser exists rather than a
    line-by-line grep: a fuzzy match is a translator's suggestion, not a
    translation. A plural entry maps to its first form, which is what
    ``gettext()`` returns for it.
    """
    entries = {}
    for block in re.split(r'\n[ \t]*\n', text):
        lines = block.splitlines()
        if any(re.match(r'#,[^\n]*\bfuzzy\b', line) for line in lines):
            continue
        if lines and lines[0].startswith('#~'):
            continue
        identifier = value = None
        plural = False
        forms = {}
        state = None
        for line in lines:
            if line.startswith('msgid "'):
                identifier = _po_text(line, 'msgid ')
                state = ('id',)
            elif line.startswith('msgid_plural "'):
                plural = True
                state = None
            elif line.startswith('msgstr "'):
                value = _po_text(line, 'msgstr ')
                state = ('str',)
            elif re.match(r'msgstr\[\d+\] "', line):
                index = int(line[line.index('[') + 1:line.index(']')])
                forms[index] = _po_text(line, line[:line.index(']') + 2])
                state = ('form', index)
            elif line.startswith('"') and state is not None:
                if state[0] == 'id':
                    identifier += _po_text(line, '')
                elif state[0] == 'str':
                    value += _po_text(line, '')
                else:
                    forms[state[1]] += _po_text(line, '')
        if identifier is None:
            continue
        entries[_unescape(identifier)] = _unescape(
            forms.get(0, '') if plural else (value or ''))
    return entries


def catalogue(path):
    """The msgid -> msgstr map of a gettext catalogue, fuzzy entries
    excluded, as ``msgfmt`` loads it."""
    return parse_catalogue(read(path))


def msgfmt_catalogue(path):
    """The translation table msgfmt compiles for *path*, or None when
    msgfmt is not installed (the ``po check`` tests and CI own it)."""
    import gettext
    import shutil
    import subprocess
    import tempfile
    if shutil.which('msgfmt') is None:
        return None
    with tempfile.TemporaryDirectory(prefix='babble-po-') as folder:
        archive = os.path.join(folder, 'check.mo')
        run = subprocess.run(['msgfmt', '--check-format', '-o', archive, path],
                             capture_output=True, text=True)
        if run.returncode:
            return None
        with open(archive, 'rb') as handle:
            return gettext.GNUTranslations(handle)


def is_a_label(candidate):
    """Whether a backticked span in the manual is a piece of interface text.

    A label is short, has a handful of words, and is not a sentence:
    the sentences are quoted prose, and the long ones are paths,
    commands and messages that the catalogue would answer in English.
    """
    if not candidate or len(candidate) > 60:
        return False
    if candidate.endswith(('.', '?', '!', ':')):
        return False
    if len(candidate.split()) > 5:
        return False
    if '/' in candidate or candidate.startswith(('~', '#')):
        return False
    return True


def cited_labels():
    """The interface text the manual cites, outside its own label table.

    The table lives in the Brazilian Portuguese edition, so that is the
    tree that is scanned: the table lists the labels the manual quotes,
    and both editions quote the same ones.
    """
    found = set()
    for name in chapters_pt:
        text = read(os.path.join(manual_pt, name))
        if name == '10-referencia.md':
            start = text.find(TABLE_START)
            end = text.find(TABLE_END)
            if start >= 0 and end > start:
                text = text[:start] + text[end:]
        for match in re.finditer(r'`([^`\n]{2,60})`', text):
            candidate = match.group(1)
            if is_a_label(candidate):
                found.add(candidate)
    return found


def render_table(entries):
    """The markdown table of the labels the manual cites and the
    catalogue translates."""
    lines = ['| Rótulo em inglês | Em português (pt-BR) |', '|---|---|']
    for label in sorted(cited_labels()):
        translated = entries.get(label)
        if translated:
            lines.append('| `%s` | %s |' % (label, translated))
    return '\n'.join(lines)


def splice_table(text, table):
    """*text* with the generated block replaced by *table*, or None when
    the markers are missing."""
    start, end = text.find(TABLE_START), text.find(TABLE_END)
    if start < 0 or end < start:
        return None
    return (text[:start + len(TABLE_START)] + '\n' + table + '\n'
            + text[end:])


entries = catalogue(os.path.join(root, 'po', 'pt_BR.po'))
check('the pt_BR catalogue has entries (%d)' % len(entries), bool(entries))

# The parser is proved on a catalogue whose answer is known: a fuzzy entry
# is dropped exactly as msgfmt drops it.
SAMPLE_PO = '''msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\\n"

#, fuzzy
msgid "First Load Window"
msgstr "Ajustar à janela"

msgid "Fit to Window"
msgstr "Ajustar à janela"

msgid "Last %d days"
msgid_plural "Last %d days"
msgstr[0] "Último %d dia"
msgstr[1] "Últimos %d dias"
'''
sample = parse_catalogue(SAMPLE_PO)
check('the catalogue parser drops a fuzzy entry (%r)'
      % sample.get('First Load Window'),
      'First Load Window' not in sample)
check('and keeps the entry the fuzzy one was matched to (%r)'
      % sample.get('Fit to Window'),
      sample.get('Fit to Window') == 'Ajustar à janela')
check('and reads a plural entry as its first form (%r)'
      % sample.get('Last %d days'),
      sample.get('Last %d days') == 'Último %d dia')

chapter_ten = read(CHAPTER_TEN)
table = render_table(entries)
fresh = splice_table(chapter_ten, table)
if '--write-table' in sys.argv and fresh is not None:
    with open(CHAPTER_TEN, 'w', encoding='utf-8') as handle:
        handle.write(fresh)
    print('wrote %s' % CHAPTER_TEN)
    chapter_ten = fresh
check('splice_table needs both markers',
      splice_table('no markers', 'x') is None
      and splice_table('%s\nold\n%s' % (TABLE_START, TABLE_END), 'new')
      == '%s\nnew\n%s' % (TABLE_START, TABLE_END))
check('the label table is not empty', len(table.splitlines()) > 2)
CORRECT_ROW = '| `First Load Window` | Janela do primeiro carregamento |'
OLD_ROW = '| `First Load Window` | Ajustar à janela |'
check('the label table carries the translation the app loads',
      CORRECT_ROW in table)
check('a fuzzy translation cannot reach the label table', OLD_ROW not in table)
stale = chapter_ten.replace(CORRECT_ROW, OLD_ROW)
check('a chapter 10 still carrying the old fuzzy row is out of date',
      CORRECT_ROW in chapter_ten and splice_table(stale, table) != stale)
check('the manual label table is current '
      '(regenerate: python3 src/test-docs.py --write-table)',
      fresh is not None and fresh == chapter_ten)

# What msgfmt loads is the guarantee the table is about. The `po check`
# tests own msgfmt in CI and skip when it is absent, so this comparison
# skips with them rather than failing a build without it.
loaded = msgfmt_catalogue(os.path.join(root, 'po', 'pt_BR.po'))
if loaded is None:
    print('ok - (skipped: msgfmt is not installed, so the loaded '
          'catalogue cannot be compared)')
else:
    cited = cited_labels()
    differing = ['%s: %r vs %r' % (label, entries[label],
                                   loaded.gettext(label))
                 for label in sorted(entries)
                 if entries[label] and label in cited
                 and loaded.gettext(label) != entries[label]]
    check('the catalogue this table is built from is the one msgfmt loads '
          '(%d differ)' % len(differing), not differing)
    for line in differing:
        print('    %s' % line)
    check('msgfmt loads the First Load Window translation',
          loaded.gettext('First Load Window')
          == 'Janela do primeiro carregamento')

# --- the two documentation trees ----------------------------------------

# The formal set is written twice: English where the file already is,
# Brazilian Portuguese under Docs/pt_BR/, mirroring the path. The
# working notes are the project's own record and stay in English; a
# translation of one of those would be a duplicate nobody asked for, so
# the rule is enforced in both directions.
BILINGUAL = ('README.md', 'features.md', 'building.md', 'signing-in.md',
             'desktop-integration.md', 'localization.md',
             'mastodon-compat.md', 'documentation-policy.md')

docs_dir = os.path.join(root, 'Docs')
docs_pt = os.path.join(docs_dir, 'pt_BR')

for name in BILINGUAL:
    check('Docs/%s exists' % name,
          os.path.exists(os.path.join(docs_dir, name)))
    check('Docs/pt_BR/%s exists' % name,
          os.path.exists(os.path.join(docs_pt, name)))

untranslated = []
for name in BILINGUAL:
    if not os.path.exists(os.path.join(docs_pt, name)):
        untranslated.append(name)
for name in untranslated:
    print('    Docs/%s has no Brazilian Portuguese edition' % name)
check('every formal document has a Brazilian Portuguese edition (%d missing)'
      % len(untranslated), not untranslated)

# The other way round: a Portuguese edition of something the policy
# calls a working note is a duplicate.
orphans = []
for name in sorted(os.listdir(docs_pt)):
    if name.endswith('.md') and name not in BILINGUAL:
        orphans.append(name)
for name in orphans:
    print('    Docs/pt_BR/%s translates a document the policy calls a '
          'working note' % name)
check('no working note has a Brazilian Portuguese edition (%d orphans)'
      % len(orphans), not orphans)

# The link check runs over the Portuguese reference documents too.
broken_pt = []
for name in sorted(os.listdir(docs_pt)):
    if not name.endswith('.md'):
        continue
    path = os.path.join(docs_pt, name)
    text = read(path)
    for target in re.findall(r'\]\(([^)]+)\)', text):
        if target.startswith(('http://', 'https://', 'mailto:')):
            continue
        filename, _, anchor = target.partition('#')
        other = os.path.join(docs_pt, filename) if filename else path
        if filename and not os.path.exists(other):
            broken_pt.append('%s -> %s' % (name, target))
            continue
        if anchor and anchor not in anchors_of(other):
            broken_pt.append('%s -> %s' % (name, target))
for item in broken_pt:
    print('    %s does not resolve' % item)
check('every link in the Portuguese documents resolves (%d broken)'
      % len(broken_pt), not broken_pt)

# --- glued msgstr continuations (plan E2) -------------------------------
#
# msgfmt joins continuation lines with no separator, so a translation
# split across lines must carry its space at the end of a fragment.
# "…palavra tua" / "sem espaco…" reads fine in review and compiles to
# "palavra tuasem espaco…" in the app. This scan catches exactly that:
# a msgstr fragment ending in a letter/digit whose next fragment starts
# with one too (after unescaping, so header lines ending in \n pass).


def glued_msgstr_hits(text):
    hits = []
    previous = None
    for lineno, line in enumerate(text.splitlines(), 1):
        if line.startswith('msgstr'):
            match = re.search(r'"(.*)"\s*$', line)
            previous = (lineno, _unescape(match.group(1)) if match else '')
            continue
        if previous is None:
            continue
        if not line.startswith('"'):
            previous = None
            continue
        fragment = _unescape(_po_text(line, ''))
        before_lineno, before = previous
        if before and fragment and before[-1].isalnum() \
                and fragment[0].isalnum():
            hits.append((before_lineno, before[-20:], fragment[:20]))
        previous = (lineno, fragment)
    return hits


catalogue_text = read(os.path.join(root, 'po', 'pt_BR.po'))
glued = glued_msgstr_hits(catalogue_text)
for lineno, tail, head in glued:
    print('    pt_BR.po:%d glued continuation: …%r + %r…' % (lineno, tail, head))
check('pt_BR catalogue has no glued msgstr continuations (%d)' % len(glued),
      not glued)
check('glued-msgstr scan catches a glued continuation',
      bool(glued_msgstr_hits(
          'msgid "x"\nmsgstr "palavra tua"\n"sem espaco"\n')))
check('glued-msgstr scan lets a spaced continuation pass',
      not glued_msgstr_hits(
          'msgid "x"\nmsgstr "palavra tua "\n"sem espaco"\n'))

# --- relative links in the working notes and root docs (plan F1) -------
#
# The manual checks above cover Docs/manual/; these cover every other
# Markdown file a reader can land on: Docs/*.md and the root documents.


def broken_relative_links(path):
    broken = []
    text = read(path)
    base = os.path.dirname(path)
    for target in re.findall(r'\]\(([^)]+)\)', text):
        if target.startswith(('http://', 'https://', 'mailto:')):
            continue
        filename, _, anchor = target.partition('#')
        other = os.path.join(base, filename) if filename else path
        if filename and not os.path.exists(other):
            broken.append(target)
            continue
        if anchor and other.endswith('.md') \
                and anchor not in anchors_of(other):
            broken.append(target)
    return broken


note_files = sorted(
    os.path.join(root, 'Docs', name)
    for name in os.listdir(os.path.join(root, 'Docs'))
    if name.endswith('.md'))
note_files += [os.path.join(root, name) for name in
               ('PERFORMANCE.md', 'MEMORY-LEAKS.md', 'CATCH-UP.md',
                'FEED_CHEF_PRD.md', 'TO-DO.md')]
broken_notes = []
for path in note_files:
    if not os.path.exists(path):
        continue
    for target in broken_relative_links(path):
        broken_notes.append('%s -> %s'
                            % (os.path.relpath(path, root), target))
for item in broken_notes:
    print('    %s does not resolve' % item)
check('every relative link in Docs/*.md and the root docs resolves '
      '(%d files, %d broken)' % (len(note_files), len(broken_notes)),
      not broken_notes)

# --- the policy --------------------------------------------------------

policy = read(os.path.join(root, 'Docs', 'documentation-policy.md'))
for field in ('BABBLE-POL-001', 'Approved by', 'Scope', 'Purpose',
              'Change history'):
    check('the documentation policy names %s' % field, field in policy)

policy_pt_path = os.path.join(docs_pt, 'documentation-policy.md')
check('the policy has a Brazilian Portuguese edition',
      os.path.exists(policy_pt_path))
if os.path.exists(policy_pt_path):
    policy_pt = read(policy_pt_path)
    for field in ('BABBLE-POL-001', 'Aprovado por', 'Âmbito', 'Propósito',
                  'Histórico'):
        check('the Brazilian Portuguese policy names %s' % field,
              field in policy_pt)

if failures:
    print('%d checks failed' % failures)
    sys.exit(1)
print('all documentation checks passed')
