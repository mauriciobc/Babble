# SPDX-License-Identifier: GPL-3.0-or-later

"""Mechanical stand-ins for agent-facing prose that used to live in CLAUDE.md.

Each rule below is a function that takes source text and returns its
violations. It runs on the real tree and on a synthetic negative case that
must be reported, so every rule is proven able to fail. Failures are the
rule; the short labels are the documentation.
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


def sources():
    """(rel, text) for every src/ and plugins/ module the rules judge."""
    for base in (ROOT, REPO / 'plugins'):
        for path, rel in iter_py(base):
            yield rel, read(path)


def src_sources():
    for path, rel in iter_py(ROOT):
        yield rel, read(path)


def string_constants(tree):
    """(lineno, value) of every string literal, docstring statements skipped."""
    skip = {id(node.value) for node in ast.walk(tree)
            if isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in skip):
            yield node.lineno, node.value


def caught(rule, case, violations):
    check('%s catches %s' % (rule, case), bool(violations))


# --- SPDX headers (C48) -----------------------------------------------------

SPDX = 'SPDX-License-Identifier: GPL-3.0-or-later'


def spdx_violations(text):
    return [] if SPDX in text[:300] else ['no SPDX header in first 300 bytes']


for rel, text in sources():
    check('%s carries SPDX GPL-3.0-or-later' % rel, not spdx_violations(text))
caught('spdx', 'a module with no header',
       spdx_violations('import os\n'))
caught('spdx', 'a header past the first 300 bytes',
       spdx_violations('#' * 400 + '\n# ' + SPDX + '\n'))


# --- i18n import rule (C40) -------------------------------------------------

ALLOW_GETTEXT = {
    'src/i18n.py',      # the catalogue cache
    'src/plugin.py',    # public plugin.gettext re-export
}


def gettext_violations(text):
    hits = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == 'gettext' or alias.name.startswith('gettext.'):
                    hits.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.module == 'gettext':
            hits.append(node.lineno)
    return hits


for rel, text in sources():
    hits = gettext_violations(text)
    if rel in ALLOW_GETTEXT:
        check('%s may import stdlib gettext' % rel, True)
        continue
    check('%s does not import stdlib gettext' % rel, not hits,
          'lines %s' % hits if hits else '')
caught('gettext', 'import gettext', gettext_violations('import gettext\n'))
caught('gettext', 'from gettext import gettext',
       gettext_violations('from gettext import gettext as _\n'))
check('plugins are scanned by the gettext rule',
      any(rel.startswith('plugins/') for rel, _t in sources()))


# --- stylesheet ownership (C21) ---------------------------------------------

STYLE_LOAD = re.compile(
    r'''(?:load_from_path|load_from_file|load_from_resource)\s*\(\s*[^)]*style\.css''',
    re.I)


def style_violations(text):
    if 'CssProvider' not in text:
        return []
    return ['loads style.css'] if STYLE_LOAD.search(text) else []


for rel, text in src_sources():
    if 'CssProvider' in text:
        check('%s does not load style.css through CssProvider' % rel,
              not style_violations(text),
              'AdwApplication already loads the resource stylesheet')
caught('stylesheet', 'a CssProvider loading style.css',
       style_violations("p = Gtk.CssProvider()\n"
                        "p.load_from_path('src/style.css')\n"))


# --- media-policy key monopoly (inside C44) ---------------------------------

MEDIA_KEYS = (
    'autoplay-animated-media',
    'media-autoload',
    'remote-media',
    'inline-animated-media',
)
MEDIA_LITERALS = set(MEDIA_KEYS) | {'changed::%s' % k for k in MEDIA_KEYS}
# Any literal naming a key (a get/set/bind argument, a constant, a
# `changed::` signal) is a violation outside these modules. A key built
# from fragments or an f-string is out of scope: only whole literals count.
ALLOW_MEDIA_KEY = {
    'src/mediapolicy.py',   # the policy reads every gate key
    'src/preferences.py',   # Preferences binds and writes the switches
    'src/mediainline.py',   # inline_enabled() + changed:: signal only
    'src/remotemedia.py',   # writes the remembered choice after the dialog
}


def media_key_violations(text):
    return sorted({value for _line, value in string_constants(ast.parse(text))
                   if value in MEDIA_LITERALS})


for rel, text in src_sources():
    if rel in ALLOW_MEDIA_KEY:
        continue
    hits = media_key_violations(text)
    check('%s does not name media-policy keys' % rel, not hits,
          'keys %s' % hits if hits else '')
caught('media keys', 'a constant read later',
       media_key_violations("AUTOLOAD = 'media-autoload'\n"
                            "settings().get_string(AUTOLOAD)\n"))
caught('media keys', 'a changed:: signal',
       media_key_violations("s.connect('changed::remote-media', cb)\n"))
check('media keys ignore a docstring mention',
      not media_key_violations('def f():\n    """Reads media-autoload."""\n'))


# --- INTERFACE_LANGUAGES ↔ po/LINGUAS (C41) ---------------------------------

def interface_language_codes(text):
    """The language code of each INTERFACE_LANGUAGES tuple, or None."""
    for node in ast.parse(text).body:
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name)
                        and t.id == 'INTERFACE_LANGUAGES'
                        for t in node.targets)
                and isinstance(node.value, (ast.Tuple, ast.List))):
            codes = set()
            for elt in node.value.elts:
                if (isinstance(elt, ast.Tuple) and elt.elts
                        and isinstance(elt.elts[0], ast.Constant)):
                    codes.add(elt.elts[0].value)
            return codes
    return None


ui_codes = interface_language_codes(read(ROOT / 'preferences.py'))
check('INTERFACE_LANGUAGES is declared', ui_codes is not None)
ui_codes = set(ui_codes or ())
ui_codes.discard('en')  # English ships without a po/ entry
linguas = {
    line.strip()
    for line in (REPO / 'po' / 'LINGUAS').read_text(encoding='utf-8').splitlines()
    if line.strip() and not line.strip().startswith('#')
}
check('INTERFACE_LANGUAGES matches po/LINGUAS',
      ui_codes == linguas,
      'ui=%s linguas=%s' % (sorted(ui_codes), sorted(linguas)))
check('interface languages parse past translated display names',
      interface_language_codes(
          "INTERFACE_LANGUAGES = (\n"
          "    ('en', 'English'),  # comment\n"
          "    ('de', _('German')),\n"
          ")\n") == {'en', 'de'})
caught('interface languages', 'a missing declaration',
       interface_language_codes('X = 1\n') is None)


# --- InlineEmojiText IM pin (C45), source-level so no display is needed -----

def im_module_violations(text):
    pinned = ("set_property('im-module', 'gtk-im-context-simple')" in text
              or 'set_property("im-module", "gtk-im-context-simple")' in text)
    return [] if pinned else ['im-module is not pinned']


check("InlineEmojiText pins im-module to gtk-im-context-simple",
      not im_module_violations(read(ROOT / 'textemoji.py')))
caught('im-module', 'a class that never pins it',
       im_module_violations('class InlineEmojiText:\n    pass\n'))


# --- clock format sites (C34) -----------------------------------------------

# A display clock (time of day shown to a reader) belongs to statustext's
# format_time(). Only wire formats are exempt: an ISO-like date/time or a
# `T%H:%M` time that carries no display directive.
HOUR = re.compile(r'%[-_]?[IHkl]')
CLOCK_COMPANION = re.compile(r'%M|%p')
CLOCK_SHORTHAND = re.compile(r'%[RTXrc]')
DISPLAY_DIRECTIVE = re.compile(r'%[-_]?[bBaApecxXRTr]')
# The T form, or the space form only with seconds and a zone offset.
WIRE = re.compile(r'%Y-%m-%dT%H|T%H|%Y-%m-%d %H:%M:%S%[zZ]')
ALLOW_CLOCK = {
    'src/statustext.py',
    'src/scheduled.py',
    'src/composeschedule.py',
}


def clock_violations(text):
    hits = []
    for line, value in string_constants(ast.parse(text)):
        if '%' not in value:
            continue
        # %r, %c, %X and %T are also %-format conversions ('got %r'), so a
        # shorthand counts only when the string is a bare strftime format:
        # no letters outside its directives.
        bare = not re.search(r'[A-Za-z]', re.sub(r'%[-_]?[A-Za-z]', '', value))
        if not ((bare and CLOCK_SHORTHAND.search(value))
                or (HOUR.search(value) and CLOCK_COMPANION.search(value))):
            continue
        if DISPLAY_DIRECTIVE.search(value) or not WIRE.search(value):
            hits.append(line)
    return hits


for rel, text in src_sources():
    if rel in ALLOW_CLOCK:
        continue
    hits = clock_violations(text)
    check('%s has no raw display-clock format' % rel, not hits,
          'lines %s' % hits if hits else '')
caught('display clock', 'a day, month name and time',
       clock_violations("fmt = '%d %b %Y, %H:%M'\n"))
caught('display clock', 'a bare 24-hour time',
       clock_violations("fmt = '%H:%M'\n"))
caught('display clock', 'a 12-hour time with am/pm',
       clock_violations("fmt = '%I:%M %p'\n"))
caught('display clock', 'an hour with am/pm and no minutes',
       clock_violations("fmt = '%l %p'\n"))
caught('display clock', 'the %R shorthand', clock_violations("fmt = '%R'\n"))
caught('display clock', 'the %X shorthand', clock_violations("fmt = '%X'\n"))
caught('display clock', 'a time with seconds and no date',
       clock_violations("fmt = '%H:%M:%S'\n"))
caught('display clock', 'a space-separated date and time without a zone',
       clock_violations("fmt = '%Y-%m-%d %H:%M'\n"))
check('display clock lets a wire format pass',
      not clock_violations("fmt = '%Y-%m-%dT%H:%M:%S%z'\n")
      and not clock_violations("fmt = '%Y-%m-%dT%H:%M:%S'\n")
      and not clock_violations("fmt = 'T%H:%M'\n")
      and not clock_violations("fmt = '%Y-%m-%d %H:%M:%S%z'\n"))


# --- gi.require_version consistency (plan F4) ------------------------------

def require_versions(text):
    """Every literal ``gi.require_version(ns, version)`` pair in *text*."""
    found = []
    for node in ast.walk(ast.parse(text)):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == 'require_version'
                and len(node.args) >= 2
                and all(isinstance(arg, ast.Constant)
                        and isinstance(arg.value, str)
                        for arg in node.args[:2])):
            found.append((node.args[0].value, node.args[1].value))
    return found


def inconsistent_versions(pairs):
    """Namespaces pinned to more than one version by *pairs*."""
    by_namespace = {}
    for namespace, version in pairs:
        by_namespace.setdefault(namespace, set()).add(version)
    return {ns: sorted(vs) for ns, vs in by_namespace.items()
            if len(vs) > 1}


all_versions = []
for _rel, text in sources():
    all_versions += require_versions(text)
check('one gi.require_version version per namespace',
      not inconsistent_versions(all_versions),
      str(inconsistent_versions(all_versions)))
caught('require_version consistency', 'two versions of one namespace',
       inconsistent_versions(require_versions(
           "gi.require_version('Gtk', '4.0')\n"
           "gi.require_version('Gtk', '4.2')\n")))


# --- reachable production modules ------------------------------------------

def _module_name(rel):
    """Dotted name under src/ (e.g. 'src/feedchef/engine.py' ->
    'feedchef.engine', 'src/catchup/__init__.py' -> 'catchup')."""
    name = rel[len('src/'):-len('.py')].replace('/', '.')
    if name.endswith('.__init__'):
        return name[:-len('.__init__')]
    return name


def _strip_root(name):
    if name in ('babble', 'src'):
        return ''
    for prefix in ('babble.', 'src.'):
        if name.startswith(prefix):
            return name[len(prefix):]
    return name


def _module_imports(rel, text, known):
    """Every module in *known* that *rel* imports (including lazy imports
    inside functions and ``__getattr__``)."""
    is_src = rel.startswith('src/')
    if is_src:
        mod = _module_name(rel)
        if rel == 'src/__init__.py':
            pkg = ''
        elif rel.endswith('/__init__.py'):
            pkg = mod
        else:
            pkg = mod.rpartition('.')[0]
    else:
        pkg = ''

    targets = set()

    def add(name):
        if not name:
            return
        if name in known:
            targets.add(name)
        parts = name.split('.')
        for i in range(1, len(parts)):
            parent = '.'.join(parts[:i])
            if parent in known:
                targets.add(parent)

    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add(_strip_root(alias.name))
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ''
            if node.level > 0 and is_src:
                parts = pkg.split('.') if pkg else []
                up = node.level - 1
                if up:
                    parts = parts[:-up]
                if base:
                    parts.append(base)
                base = '.'.join(parts)
            else:
                base = _strip_root(base)
            add(base)
            for alias in node.names:
                if alias.name != '*':
                    add((base + '.' + alias.name) if base else alias.name)
    return targets


def unreachable_modules(module_sources, roots=('main', '__init__')):
    """Installed ``src/`` modules never reached by static imports from
    ``src/main.py`` (or from a plugin under ``plugins/``)."""
    prod = {_module_name(rel): rel for rel in module_sources
            if rel.startswith('src/')}
    edges = {mod: set() for mod in prod}
    queue = [r for r in roots if r in prod]
    for rel, text in module_sources.items():
        targets = _module_imports(rel, text, prod)
        if rel.startswith('src/'):
            edges[_module_name(rel)].update(targets)
        else:
            queue.extend(targets)
    reached = set()
    while queue:
        mod = queue.pop()
        if mod in reached:
            continue
        reached.add(mod)
        queue.extend(edges[mod] - reached)
    return sorted(rel for mod, rel in prod.items() if mod not in reached)


all_sources = dict(sources())
unreached = unreachable_modules(all_sources)
check('every production module under src/ is reachable from main',
      not unreached, ', '.join(unreached))
caught('reachable modules', 'an unimported module under src/',
       unreachable_modules({
           'src/main.py': 'from . import used\n',
           'src/used.py': '',
           'src/orphan.py': '',
       }))
check('reachable modules follows lazy __getattr__ and plugin imports',
      not unreachable_modules({
          'src/main.py': 'from . import pkg\n',
          'src/pkg/__init__.py': (
              'def __getattr__(name):\n'
              '    from .lazy import x\n'
              '    return x\n'
          ),
          'src/pkg/lazy.py': 'x = 1\n',
          'src/helper.py': '',
          'plugins/p/p.py': 'from babble import helper\n',
      }))


if failures:
    print('%d failure(s)' % failures)
    sys.exit(1)
print('all agent-convention checks passed')
