# SPDX-License-Identifier: GPL-3.0-or-later
"""The test scripts keep the harness's own rules (no display needed).

``settings isolation`` and ``state isolation`` already check the memory
settings backend before ``gi`` and the audit log root. This test reads
every ``src/test-*.py`` with ``ast`` and checks five rules they do not:

kit-redefinition
    A script that imports ``feedchefkit`` (any spelling) does not define,
    at module level, a function or class the kit exports (every public
    top-level ``def``/``class`` of ``src/testkit/feedchefkit.py``).
widget-globals
    A script that keeps a GTK widget in a module global ends by calling
    ``release_widgets(globals())`` at module level, after the last such
    global is made. This is enforced for Feed Chef kit importers only,
    because ``release_widgets`` is the kit's; the other page tests do their
    own teardown. "Keeps a widget in a module global" means an assignment
    at module level (inside ``if``/``try``/``with``/``for`` blocks too,
    never inside a ``def`` or ``class``), or an assignment to a name a
    function declares ``global``, whose value is a call of
    ``Gtk.<Name>(...)``/``Adw.<Name>(...)`` (or ``.new(...)`` on one) where
    ``<Name>`` is not in ``NOT_WIDGETS`` (objects that are not widgets and
    that ``release_widgets`` would not drop). Page and dialog classes of
    Babble are not recognised: the rule is conservative on purpose.
display-guard
    Any read of ``DISPLAY`` (``os.environ.get('DISPLAY')``,
    ``os.environ['DISPLAY']`` or ``'DISPLAY' in os.environ``), wherever it
    sits, needs ``'WAYLAND_DISPLAY'`` in the same function, or in the same
    module-level statement, since headless mutter sets only the latter. A
    script that launches Xvfb (a call whose argv starts with the literal
    ``'Xvfb'``, or ``start_xvfb``) or assigns ``os.environ['DISPLAY']``
    itself is exempt: it reads the ``DISPLAY`` it set. Merely mentioning
    Xvfb in a docstring does not exempt a script.
kit-order
    A script that imports ``feedchefkit`` sets ``GSETTINGS_BACKEND`` (an
    ``os.environ.setdefault(...)`` or ``os.environ[...] =``) on a line
    before the kit import, which imports ``gi``. This partly overlaps
    ``settings isolation``, which only compares the line with a ``gi``
    import; this rule adds the kit import (which imports ``gi`` itself, so
    the regex there cannot see it) and fails a kit importer with no such
    line at all.
base-order
    A script that imports the unittest base (``testkit.base``, plan B1)
    imports it before any ``gi`` import: the base sets
    ``GSETTINGS_BACKEND`` at import, and a ``gi`` import first would
    read the user's real settings before it could run.

``src/test-hygiene-allowlist.json`` lists violations that already existed:
each entry names a script, a rule and a reason. The list may only shrink:
an entry with no matching violation fails.
"""

import ast
import glob
import json
import os
import sys

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR', os.path.dirname(__file__))
failures = []

KIT_PATH = os.path.join(srcdir, 'testkit', 'feedchefkit.py')
ALLOWLIST = os.path.join(srcdir, 'test-hygiene-allowlist.json')
RULES = ('kit-redefinition', 'widget-globals', 'display-guard', 'kit-order',
         'base-order')
# Gtk/Adw constructors that do not make a widget.
NOT_WIDGETS = {
    'CssProvider', 'Settings', 'IconTheme', 'TextBuffer', 'TextTag',
    'TextTagTable', 'Adjustment', 'Application', 'StringList', 'FileFilter',
    'ListStore', 'SingleSelection', 'NoSelection', 'SignalListItemFactory',
    'EventControllerKey', 'EventControllerMotion', 'EventControllerFocus',
    'EventControllerScroll', 'GestureClick', 'GestureDrag', 'GestureLongPress',
    'Shortcut', 'ShortcutController', 'KeyvalTrigger', 'CallbackAction',
    'MediaFile', 'Expression', 'PropertyExpression', 'ConstantExpression',
    'CustomSorter', 'CustomFilter', 'SliceListModel', 'FilterListModel',
    'SortListModel', 'TreeListModel', 'FlattenListModel', 'MapListModel',
    'StyleManager', 'Builder', 'Accessible', 'UriLauncher', 'FileLauncher',
    'FileDialog', 'ColorDialog', 'FontDialog', 'PrintOperation', 'Clipboard',
}


def parse(text):
    return ast.parse(text)


def kit_names(text):
    """The public top-level function and class names the kit defines."""
    return {node.name for node in parse(text).body
            if isinstance(node, (ast.FunctionDef, ast.ClassDef))
            and not node.name.startswith('_')}


def kit_import_line(tree):
    """Line of the first import of the Feed Chef kit, or None."""
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ''
            if module.endswith('feedchefkit') or any(
                    alias.name == 'feedchefkit' for alias in node.names):
                lines.append(node.lineno)
        elif isinstance(node, ast.Import):
            if any(alias.name.endswith('feedchefkit')
                   for alias in node.names):
                lines.append(node.lineno)
    return min(lines) if lines else None


def check_kit_redefinition(tree, exported):
    if kit_import_line(tree) is None:
        return []
    return ['redefines kit helper %s' % node.name for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.ClassDef))
            and node.name in exported]


def _is_widget_call(value):
    """Gtk.X(...), Adw.X(...) or Gtk.X.new(...) with X a widget class."""
    if not isinstance(value, ast.Call):
        return False
    func = value.func
    if isinstance(func, ast.Attribute) and func.attr == 'new':
        func = func.value
    return (isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id in ('Gtk', 'Adw')
            and func.attr not in NOT_WIDGETS)


def _module_level(body):
    """Statements outside any def or class, nested blocks included."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            continue
        yield node
        for field in ('body', 'orelse', 'finalbody'):
            yield from _module_level(getattr(node, field, None) or [])
        for handler in getattr(node, 'handlers', None) or []:
            yield from _module_level(handler.body)


def _assign_targets(node):
    if isinstance(node, ast.Assign):
        return node.targets
    if isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        return [node.target]
    return []


def widget_global_lines(tree):
    """Lines that bind a widget to a module global (see the docstring)."""
    lines = [node.lineno for node in _module_level(tree.body)
             if _is_widget_call(getattr(node, 'value', None))
             and any(isinstance(t, ast.Name) for t in _assign_targets(node))]
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        declared = {name for node in ast.walk(func)
                    if isinstance(node, ast.Global) for name in node.names}
        for node in ast.walk(func):
            if _is_widget_call(getattr(node, 'value', None)) and any(
                    isinstance(t, ast.Name) and t.id in declared
                    for t in _assign_targets(node)):
                lines.append(node.lineno)
    return lines


def release_line(tree):
    """Line of the module-level ``release_widgets(globals())``, or None."""
    for node in _module_level(tree.body):
        call = node.value if isinstance(node, ast.Expr) else None
        if (isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id == 'release_widgets'
                and len(call.args) == 1
                and isinstance(call.args[0], ast.Call)
                and isinstance(call.args[0].func, ast.Name)
                and call.args[0].func.id == 'globals'):
            return node.lineno
    return None


def check_widget_globals(tree):
    if kit_import_line(tree) is None:
        return []
    lines = widget_global_lines(tree)
    if not lines:
        return []
    released = release_line(tree)
    if released is None:
        return ['keeps widgets in module globals (line %d) and never calls '
                'release_widgets(globals())' % min(lines)]
    if released < max(lines):
        return ['calls release_widgets(globals()) at line %d, before a '
                'widget global is made at line %d' % (released, max(lines))]
    return []


def _constants(node):
    return {n.value for n in ast.walk(node)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def _is_display_key(node):
    return isinstance(node, ast.Constant) and node.value == 'DISPLAY'


def starts_own_xvfb(tree):
    """The script launches Xvfb, uses ``start_xvfb`` or sets DISPLAY."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(
                alias.name == 'start_xvfb' for alias in node.names):
            return True
        if isinstance(node, ast.Call):
            func = node.func
            if (isinstance(func, ast.Name) and func.id == 'start_xvfb') or (
                    isinstance(func, ast.Attribute)
                    and func.attr == 'start_xvfb'):
                return True
            argv = node.args[0] if node.args else None
            if (isinstance(argv, (ast.List, ast.Tuple)) and argv.elts
                    and isinstance(argv.elts[0], ast.Constant)
                    and argv.elts[0].value == 'Xvfb'):
                return True
        if (isinstance(node, ast.Subscript) and _is_display_key(node.slice)
                and isinstance(node.ctx, ast.Store)):
            return True
    return False


def _display_reads(tree):
    """Nodes that read DISPLAY: ``.get('DISPLAY')``, ``['DISPLAY']`` and
    ``'DISPLAY' in ...``."""
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and node.args
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == 'get' and _is_display_key(node.args[0])):
            yield node
        elif (isinstance(node, ast.Subscript)
                and isinstance(node.ctx, ast.Load)
                and _is_display_key(node.slice)):
            yield node
        elif (isinstance(node, ast.Compare) and _is_display_key(node.left)
                and any(isinstance(op, (ast.In, ast.NotIn))
                        for op in node.ops)):
            yield node


def check_display_guard(tree):
    if starts_own_xvfb(tree):
        return []
    scope_of = {}
    for top in tree.body:
        scopes = [top]
        for node in ast.walk(top):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scopes.append(node)
        # Innermost scope wins: assign outer scopes first.
        for scope in scopes:
            for node in ast.walk(scope):
                scope_of[node] = scope
    found = []
    for read in _display_reads(tree):
        scope = scope_of.get(read)
        if scope is None or 'WAYLAND_DISPLAY' not in _constants(scope):
            found.append('reads DISPLAY without WAYLAND_DISPLAY in the '
                         'same function or statement (line %d)' % read.lineno)
    return found


def backend_line(tree):
    lines = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == 'setdefault' and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == 'GSETTINGS_BACKEND'):
            lines.append(node.lineno)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if (isinstance(target, ast.Subscript)
                        and isinstance(target.slice, ast.Constant)
                        and target.slice.value == 'GSETTINGS_BACKEND'):
                    lines.append(node.lineno)
    return min(lines) if lines else None


def check_kit_order(tree):
    imported = kit_import_line(tree)
    if imported is None:
        return []
    backend = backend_line(tree)
    if backend is None:
        return ['imports the kit and never sets GSETTINGS_BACKEND itself']
    if backend > imported:
        return ['sets GSETTINGS_BACKEND (line %d) after the kit import '
                '(line %d)' % (backend, imported)]
    return []


def base_import_line(tree):
    """Line of the first import of the unittest base, or None."""
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ''
            if module.endswith('testkit.base') or (
                    module.endswith('testkit')
                    and any(alias.name == 'base' for alias in node.names)):
                lines.append(node.lineno)
        elif isinstance(node, ast.Import):
            if any(alias.name.endswith('testkit.base')
                   for alias in node.names):
                lines.append(node.lineno)
    return min(lines) if lines else None


def gi_import_line(tree):
    """Line of the first ``import gi`` / ``from gi...``, or None."""
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name == 'gi'
                   or alias.name.startswith('gi.') for alias in node.names):
                lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            if (node.module or '').split('.')[0] == 'gi':
                lines.append(node.lineno)
    return min(lines) if lines else None


def check_base_order(tree):
    """The unittest base (plan B1) sets GSETTINGS_BACKEND at import, so
    a script using it must import it before gi; importing gi first
    would read the user's real settings before the base could run."""
    imported = base_import_line(tree)
    if imported is None:
        return []
    gi_line = gi_import_line(tree)
    if gi_line is not None and gi_line < imported:
        return ['imports gi (line %d) before testkit.base (line %d), '
                'which sets GSETTINGS_BACKEND' % (gi_line, imported)]
    return []


def violations(text, exported):
    """{rule: [message, ...]} for one script's source."""
    tree = parse(text)
    return {'kit-redefinition': check_kit_redefinition(tree, exported),
            'widget-globals': check_widget_globals(tree),
            'display-guard': check_display_guard(tree),
            'kit-order': check_kit_order(tree),
            'base-order': check_base_order(tree)}


def check(label, condition):
    if condition:
        print('ok - ' + label)
    else:
        failures.append(label)
        print('FAIL - ' + label)


def flagged(text, exported=frozenset({'check', 'Client'})):
    return {rule for rule, found in violations(text, exported).items()
            if found}


with open(KIT_PATH, encoding='utf-8') as f:
    EXPORTED = kit_names(f.read())
check('the kit exports the helpers the rules rely on',
      {'check', 'finish', 'bootstrap', 'pump', 'freed', 'find', 'status',
       'Client', 'FakeEngine', 'install_ui_stubs',
       'release_widgets'} <= EXPORTED)

# Synthetic negatives and positives: each rule can fail and can pass.
KIT = 'from src.testkit.feedchefkit import finish\n'
BACKEND = "import os\nos.environ.setdefault('GSETTINGS_BACKEND', 'memory')\n"
check('a redefined kit helper is flagged',
      flagged(BACKEND + KIT + 'def check(a, b):\n    pass\n')
      == {'kit-redefinition'})
check('a helper defined without the kit is not flagged',
      not flagged('def check(a, b):\n    pass\n'))
check('a kit import that defines only its own helpers is not flagged',
      not flagged(BACKEND + KIT + 'def mine():\n    pass\n'))
K = BACKEND + KIT
check('a module-level widget with no release is flagged',
      flagged(K + 'win = Gtk.Window()\n') == {'widget-globals'})
check('a widget made in a function through a global is flagged',
      flagged(K + 'def build():\n    global win\n    win = Adw.Dialog.new()\n')
      == {'widget-globals'})
check('a widget inside a module-level if is flagged',
      flagged(K + 'if True:\n    box = Gtk.Box(orientation=1)\n')
      == {'widget-globals'})
check('release_widgets(globals()) after the widget passes',
      not flagged(K + 'win = Gtk.Window()\nrelease_widgets(globals())\n'))
check('release_widgets(globals()) before the widget is flagged',
      flagged(K + 'release_widgets(globals())\nwin = Gtk.Window()\n')
      == {'widget-globals'})
check('release_widgets with another argument does not count',
      flagged(K + 'win = Gtk.Window()\nrelease_widgets({})\n')
      == {'widget-globals'})
check('a widget global in a script without the kit is not held to it',
      not flagged('win = Gtk.Window()\n'))
check('a widget local to a function is not a global',
      not flagged(K + 'def build():\n    win = Gtk.Window()\n'
                  '    return win\n'))
check('a Gtk object that is not a widget is not flagged',
      not flagged(K + 'css = Gtk.CssProvider()\n'))
check('a script that launches Xvfb may test DISPLAY alone',
      not flagged("subprocess.Popen(['Xvfb', ':99'])\n"
                  "if not os.environ.get('DISPLAY'):\n    pass\n"))
check('a script that assigns DISPLAY itself may test it alone',
      not flagged("os.environ['DISPLAY'] = ':99'\n"
                  "if not os.environ.get('DISPLAY'):\n    pass\n"))
check('a docstring that mentions Xvfb does not exempt a DISPLAY-only guard',
      flagged('"""Runs under Xvfb."""\n'
              "if not os.environ.get('DISPLAY'):\n    pass\n")
      == {'display-guard'})
check("'DISPLAY' in os.environ alone is flagged",
      flagged("ok = 'DISPLAY' in os.environ\n") == {'display-guard'})
check('os.environ[DISPLAY] read alone is flagged',
      flagged("x = os.environ['DISPLAY']\n") == {'display-guard'})
check('an if-expression on DISPLAY alone is flagged',
      flagged("x = 1 if os.environ.get('DISPLAY') else 2\n")
      == {'display-guard'})
check('a DISPLAY read kept in a variable, tested later, is flagged',
      flagged("skip = not os.environ.get('DISPLAY')\nif skip:\n    pass\n")
      == {'display-guard'})
check('DISPLAY and WAYLAND_DISPLAY in one function pass',
      not flagged("def has_display():\n"
                  "    a = os.environ.get('DISPLAY')\n"
                  "    return a or os.environ.get('WAYLAND_DISPLAY')\n"))
check('WAYLAND_DISPLAY in another function does not cover a read',
      flagged("def a():\n    return os.environ.get('DISPLAY')\n"
              "def b():\n    return os.environ.get('WAYLAND_DISPLAY')\n")
      == {'display-guard'})
check('DISPLAY alone in a guard is flagged',
      flagged("if not os.environ.get('DISPLAY'):\n    pass\n")
      == {'display-guard'})
check('DISPLAY with WAYLAND_DISPLAY passes',
      not flagged("if not os.environ.get('DISPLAY') \\\n"
                  "        and not os.environ.get('WAYLAND_DISPLAY'):\n"
                  "    pass\n"))
check('a script that never tests DISPLAY is not flagged',
      not flagged('x = 1\n'))
check('the backend after the kit import is flagged',
      flagged(KIT + BACKEND) == {'kit-order'})
check('no backend line with the kit import is flagged',
      flagged(KIT) == {'kit-order'})
check('the backend before the kit import passes',
      not flagged(BACKEND + KIT))
check('gi before the unittest base is flagged',
      flagged('import gi\nfrom testkit.base import BabbleTestCase\n')
      == {'base-order'})
check('the unittest base before gi passes',
      not flagged('from testkit.base import BabbleTestCase\nimport gi\n'))
check('the kit imported as a module is recognised',
      flagged('from src.testkit import feedchefkit\n') == {'kit-order'})

# The real scripts, less what the allowlist excuses.
allowed = {}
if os.path.exists(ALLOWLIST):
    with open(ALLOWLIST, encoding='utf-8') as f:
        allowed = {(e['script'], e['rule']): e['reason']
                   for e in json.load(f)['entries']}
check('every allowlist entry names a rule and gives a reason',
      all(rule in RULES and reason.strip()
          for (_script, rule), reason in allowed.items()))
seen = set()
scripts = sorted(glob.glob(os.path.join(srcdir, 'test-*.py')))
for path in scripts:
    name = os.path.basename(path)
    with open(path, encoding='utf-8') as f:
        found = violations(f.read(), EXPORTED)
    for rule, messages in found.items():
        if not messages:
            continue
        if (name, rule) in allowed:
            seen.add((name, rule))
            continue
        for message in messages:
            check('%s: %s (%s)' % (name, message, rule), False)
check('the allowlist holds no entry without a violation',
      not (set(allowed) - seen))
for script, rule in sorted(set(allowed) - seen):
    print('FAIL - stale allowlist entry %s %s' % (script, rule))
check('the scripts were found', len(scripts) > 100)

sys.exit(1 if failures else 0)
