#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later

"""The GNOME API floor, enforced (plan C2).

``Docs/gnome-review.md`` swept the GIRs by hand and found zero
headroom: ``Adw.Sidebar:prefix`` is exactly 1.10. This test turns that
sweep into a repeatable check so a change cannot silently raise the
floor above GTK 4.24 / libadwaita 1.10:

* every ``Gtk.<Class>`` / ``Adw.<Class>`` the sources name (a call, a
  base class, a ``.ui`` object) must be at or below the floor;
* every member reached on a variable this file constructs from such a
  class (``box = Gtk.Box(...)`` then ``box.append(...)``), every enum
  member (``Gtk.Align.CENTER``), every signal name handed to a typed
  receiver's ``connect`` and every property a ``.ui`` file sets on a
  typed object must be at or below the floor, walking the GIR parent
  chain.

Coverage is deliberately the typed-receiver subset a sweep can prove;
a member reached through an untyped parameter is not judged. The GIR
files are the evidence (system ``gir-1.0`` directories), so a machine
without the -devel GIRs fails loudly rather than passing blind. The
parser and the usage scan are proved on synthetic GIR/source pairs.
Needs no display."""

import ast
import os
# Never the user's real dconf (settings isolation).
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys
import xml.etree.ElementTree as ET

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.abspath(srcdir))

CORE = '{http://www.gtk.org/introspection/core/1.0}'
FLOORS = {'Gtk': (4, 24), 'Adw': (1, 10)}
GIR_NAMES = {'Gtk': 'Gtk-4.0.gir', 'Adw': 'Adw-1.gir'}

failures = 0


def check(label, condition, detail=''):
    global failures
    if condition:
        print('ok - %s' % label)
    else:
        failures += 1
        print('FAIL - %s%s' % (label, (': ' + detail) if detail else ''))


def version_of(text):
    """'4.24' -> (4, 24); '1' -> (1, 0); None -> (0, 0)."""
    if not text:
        return (0, 0)
    parts = text.split('.')
    return (int(parts[0]), int(parts[1]) if len(parts) > 1 else 0)


def parse_gir(root):
    """{classes, enums, functions} of one GIR document, with versions."""
    classes, enums, functions = {}, {}, {}
    namespace = root.find(CORE + 'namespace')
    for node in namespace:
        name = node.get('name')
        since = version_of(node.get('version'))
        if node.tag == CORE + 'class':
            members = {}
            for member in node:
                if member.tag in (CORE + 'method', CORE + 'function',
                                  CORE + 'constructor', CORE + 'property',
                                  CORE + 'signal', CORE + 'field',
                                  CORE + 'virtual-method'):
                    members[member.get('name')] = max(
                        since, version_of(member.get('version')))
            classes[name] = {'version': since,
                             'parent': node.get('parent'),
                             'members': members}
        elif node.tag in (CORE + 'enumeration', CORE + 'bitfield'):
            enums[name] = {member.get('name'): max(
                since, version_of(member.get('version')))
                for member in node if member.tag == CORE + 'member'}
        elif node.tag == CORE + 'function':
            functions[name] = since
    return {'classes': classes, 'enums': enums, 'functions': functions}


def member_version(gir, classname, member, seen=()):
    """The since-version of *member* on *classname*, parents walked."""
    if classname in seen or classname not in gir['classes']:
        return None
    info = gir['classes'][classname]
    if member in info['members']:
        return info['members'][member]
    parent = info['parent']
    if parent:
        return member_version(gir, parent, member, seen + (classname,))
    return None


def find_gir(filename):
    """The GIR file *filename* in a system gir-1.0 directory, or None."""
    candidates = [os.environ.get('GIR_PATH', ''), '/usr/share/gir-1.0',
                  '/usr/local/share/gir-1.0', '/usr/lib/gir-1.0',
                  '/usr/lib64/gir-1.0']
    # Beside the typelibs gi loads: <prefix>/lib*/girepository-1.0
    # usually sits under the share/ that holds gir-1.0.
    try:
        import gi as _gi
        site = os.path.dirname(os.path.dirname(os.path.abspath(_gi.__file__)))
        candidates += [os.path.join(site, 'share', 'gir-1.0'),
                       os.path.join(os.path.dirname(site), 'share',
                                    'gir-1.0')]
    except Exception:  # the search below still runs without gi
        pass
    for directory in candidates:
        if directory:
            path = os.path.join(directory, filename)
            if os.path.exists(path):
                return path
    return None


class Scanner:
    """Violations of the floors in one Python source text."""

    def __init__(self, girs):
        self.girs = girs
        self.violations = []

    def judge(self, namespace, version, what):
        if version is not None and version > FLOORS[namespace]:
            self.violations.append(
                '%s is %s %d.%d (floor %s %d.%d)' % (
                    what, namespace, version[0], version[1], namespace,
                    FLOORS[namespace][0], FLOORS[namespace][1]))

    def class_of_call(self, node):
        """(namespace, class) a call constructs, or None."""
        func = node.func
        # Gtk.Box.new(...): a classmethod constructor on the class.
        target = func.value if isinstance(func, ast.Attribute) \
            and func.attr == 'new' and isinstance(func.value, ast.Attribute) \
            else func
        if (isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id in self.girs
                and target.attr in self.girs[target.value.id]['classes']):
            return target.value.id, target.attr
        return None

    def scan(self, text):
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                self.scan_body(node)
        self.scan_body(tree)
        return self.violations

    def scan_body(self, body):
        typed = {}
        # Assignments first, so uses above them in walk order still type.
        for node in ast.walk(body):
            targets = []
            value = None
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets, value = [node.target], node.value
            if isinstance(value, ast.Call):
                found = self.class_of_call(value)
                if found:
                    for target in targets:
                        if isinstance(target, ast.Name):
                            typed[target.id] = found
                        elif isinstance(target, ast.Attribute):
                            typed[ast.unparse(target)] = found
        for node in ast.walk(body):
            if isinstance(node, ast.Attribute):
                self.check_attribute(node, typed)
            elif isinstance(node, ast.Call):
                self.check_connect(node, typed)

    def check_attribute(self, node, typed):
        value = node.value
        # Gtk.<Class> / Adw.<Class> named directly.
        if isinstance(value, ast.Name) and value.id in self.girs:
            gir = self.girs[value.id]
            if node.attr in gir['classes']:
                self.judge(value.id, gir['classes'][node.attr]['version'],
                           '%s.%s' % (value.id, node.attr))
            return
        # Gtk.<Enum>.<member>.
        if (isinstance(value, ast.Attribute)
                and isinstance(value.value, ast.Name)
                and value.value.id in self.girs):
            gir = self.girs[value.value.id]
            if value.attr in gir['enums']:
                self.judge(value.value.id,
                           gir['enums'][value.attr].get(node.attr),
                           '%s.%s.%s' % (value.value.id, value.attr,
                                         node.attr))
            return
        # <typed receiver>.<member>.
        found = typed.get(ast.unparse(value)) if not isinstance(
            value, ast.Name) else typed.get(value.id)
        if found:
            namespace, classname = found
            self.judge(namespace,
                       member_version(self.girs[namespace], classname,
                                      node.attr),
                       '%s.%s.%s' % (namespace, classname, node.attr))

    def check_connect(self, node, typed):
        """Signal names handed to a typed receiver's connect()."""
        func = node.func
        if not (isinstance(func, ast.Attribute)
                and func.attr in ('connect', 'connect_after')
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            return
        receiver = func.value
        found = typed.get(receiver.id) if isinstance(receiver, ast.Name) \
            else typed.get(ast.unparse(receiver))
        if found:
            namespace, classname = found
            self.judge(namespace,
                       member_version(self.girs[namespace], classname,
                                      node.args[0].value),
                       '%s.%s signal %r'
                       % (namespace, classname, node.args[0].value))


def scan_ui(text, girs):
    """Violations from one .ui text: objects and their properties."""
    violations = []
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return violations
    for obj in root.iter('object'):
        cls = obj.get('class', '')
        for prefix, namespace in (('Gtk', 'Gtk'), ('Adw', 'Adw')):
            if cls.startswith(prefix) and namespace in girs:
                classname = cls[len(prefix):]
                gir = girs[namespace]
                if classname in gir['classes']:
                    version = gir['classes'][classname]['version']
                    if version > FLOORS[namespace]:
                        violations.append(
                            '%s in .ui is %s %d.%d (floor %d.%d)' % (
                                cls, namespace, version[0], version[1],
                                FLOORS[namespace][0],
                                FLOORS[namespace][1]))
                    for prop in obj.iter('property'):
                        got = member_version(gir, classname,
                                             prop.get('name', ''))
                        if got is not None and got > FLOORS[namespace]:
                            violations.append(
                                '%s:%s in .ui is %d.%d (floor %d.%d)' % (
                                    cls, prop.get('name'), got[0], got[1],
                                    FLOORS[namespace][0],
                                    FLOORS[namespace][1]))
                break
    return violations


def synthetic_checks():
    xml = ('<repository xmlns="http://www.gtk.org/introspection/core/1.0" '
           'xmlns:c="http://www.gtk.org/introspection/c/1.0" version="1.2">'
           '<namespace name="Gtk" version="4.0">'
           '<class name="Widget" parent="Object" version="4.0">'
           '<method name="show" version="4.0"/></class>'
           '<class name="Box" parent="Widget" version="4.0">'
           '<method name="append" version="4.0"/>'
           '<method name="newfangled" version="4.99"/>'
           '<property name="spacing" version="4.0"/>'
           '<signal name="clicked" version="4.0"/></class>'
           '<enumeration name="Align" version="4.0">'
           '<member name="CENTER" version="4.0"/>'
           '<member name="FUTURE" version="4.99"/></enumeration>'
           '</namespace></repository>')
    gir = parse_gir(ET.fromstring(xml))
    girs = {'Gtk': gir}
    check('the synthetic GIR parses the parent chain',
          member_version(gir, 'Box', 'show') == (4, 0))
    bad = Scanner(girs).scan(
        'box = Gtk.Box()\n'
        'box.newfangled()\n'
        'x = Gtk.Align.FUTURE\n')
    check('a member above the floor is caught', len(bad) >= 2, str(bad))
    good = Scanner(girs).scan(
        'box = Gtk.Box()\n'
        'box.append(1)\n'
        'box.show()\n'
        'x = Gtk.Align.CENTER\n')
    check('members at the floor pass', good == [], str(good))
    check('the Gtk floor is GTK 4.24', FLOORS['Gtk'] == (4, 24))
    check('the Adw floor is libadwaita 1.10', FLOORS['Adw'] == (1, 10))


def main():
    synthetic_checks()
    girs = {}
    for namespace, filename in GIR_NAMES.items():
        path = find_gir(filename)
        check('%s GIR is installed (%s)' % (namespace, filename),
              path is not None)
        if path is not None:
            girs[namespace] = parse_gir(ET.parse(path).getroot())
    if len(girs) != len(GIR_NAMES):
        print('%d failure(s)' % failures)
        return 1
    # The contact point that makes this the review's sweep: the highest
    # API the review found, exactly at the floor.
    sidebar = girs['Adw']['classes'].get('Sidebar')
    check('Adw.Sidebar:prefix is in the GIR at the 1.10 floor',
          sidebar is not None
          and member_version(girs['Adw'], 'Sidebar', 'prefix') == (1, 10))

    violations = []
    for base in (srcdir, os.path.join(ROOT, 'plugins')):
        for dirpath, dirs, names in os.walk(base):
            dirs[:] = [d for d in dirs
                       if d not in ('testkit', '__pycache__')]
            for name in sorted(names):
                if name.startswith('test-'):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, ROOT)
                if name.endswith('.py'):
                    with open(path, encoding='utf-8') as fh:
                        found = Scanner(girs).scan(fh.read())
                elif name.endswith('.ui'):
                    with open(path, encoding='utf-8') as fh:
                        found = scan_ui(fh.read(), girs)
                else:
                    continue
                violations += ['%s: %s' % (rel, item) for item in found]
    for item in violations:
        print('FAIL - %s' % item)
    check('no used Gtk/Adw API is above the floor (%d violations)'
          % len(violations), not violations)
    if failures:
        print('%d failure(s)' % failures)
        return 1
    print('all API floor checks passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
