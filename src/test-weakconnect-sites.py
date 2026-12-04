# SPDX-License-Identifier: GPL-3.0-or-later

"""A plain signal connect to a method of self, as a test the list only shrinks.

`weakconnect.connect_weak` / `weak_method` exist because
`emitter.connect('signal', self.method)` makes a reference cycle through C
that Python's collector cannot see. This test reads every module under
`src/` (not `test-*.py`, not `testkit/`) and `plugins/` with `ast`, with no
display and no `gi`, and finds each *site*: a `.connect(...)` or
`.connect_after(...)` call, inside a method of a class, one of whose
handler arguments (everything after the signal name) is

  * `self.<name>`, a bound method (or any attribute) of self, or
  * a lambda, a nested function defined in that method, or a
    `functools.partial(...)` whose body or arguments mention `self`.

Not a site: `self.connect(...)` (and `super().connect(...)`) on self
itself, which forms no cycle; `connect_weak(...)` and `weak_method(...)` (plain
names, not `.connect`); and `context.connect(emitter, signal, cb)` /
`extension.connect(...)` of a plugin, whose emitter expression ends in
`context` or `extension`: that is the scoped API, which holds a GObject's
method weakly (`plugin boundary` governs how plugins connect).

Short-lived emitters (a Gtk list-item factory's `setup`/`bind`, a dialog
that dies with its owner, a one-shot Gio.Task) are not exempt by rule: they
sit in `src/weakconnect-allowlist.json` with a reason, so the decision is
visible and reviewable. Most entries say "baseline: predates the check"
because nobody has judged them yet; converting one to `connect_weak` and
deleting its entry is the normal way to pay the debt down.

The allowlist key has no line numbers: (file, scope, emitter, signal,
handler), where scope is the dotted class / method / nested function path
and the three text fields are `ast.unparse`. Two identical keys are one
entry with `count`.

  (a) a site not on the list fails: a new plain connect;
  (b) an entry with no matching site (or a `count` above the real one)
      fails: the list cannot rot;
  (c) the remaining count is printed.

`BABBLE_WEAKCONNECT_PRUNE=1` removes only stale entries and prints each; it
never adds, and normal mode never writes the file.

The scanner is a function over (relative path, source), so the self-checks
feed it synthetic sources.
"""

import ast
import collections
import json
import os
# Never the user's real dconf (settings isolation).
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.abspath(srcdir))
ALLOWLIST = os.path.join(srcdir, 'weakconnect-allowlist.json')
CONNECTS = ('connect', 'connect_after')

failures = 0


def check(ok, msg):
    global failures
    print(('ok - ' if ok else 'FAIL - ') + msg)
    if not ok:
        failures += 1


def _mentions_self(node):
    return any(isinstance(n, ast.Name) and n.id == 'self'
               for n in ast.walk(node))


def _is_self_like(node):
    """`self` or `super()`: connecting on self itself forms no cycle."""
    if isinstance(node, ast.Name):
        return node.id == 'self'
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == 'super')


def _is_plugin_scope(node):
    """A plugin's `context` / `extension`: `connect(emitter, signal, cb)`
    there is the scoped API, which holds a GObject's method weakly."""
    text = ast.unparse(node)
    return text.split('.')[-1] in ('context', 'extension')


def _handler_text(arg, nested):
    """Text of a handler argument that holds self, or None."""
    if (isinstance(arg, ast.Attribute) and isinstance(arg.value, ast.Name)
            and arg.value.id == 'self'):
        return ast.unparse(arg)
    if isinstance(arg, ast.Lambda) and _mentions_self(arg):
        return ast.unparse(arg)
    if isinstance(arg, ast.Name) and arg.id in nested:
        return 'closure ' + arg.id
    if isinstance(arg, ast.Call) and _mentions_self(arg):
        name = ast.unparse(arg.func)
        if name.split('.')[-1] == 'partial':
            return ast.unparse(arg)
    return None


def scan_source(path, source):
    """Sites of one module as a Counter of (file, scope, emitter, signal,
    handler) keys."""
    sites = collections.Counter()
    tree = ast.parse(source)

    def visit(node, scope, in_class, nested):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, scope + [child.name], True, set())
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inner = set()
                if in_class and scope:
                    # Nested defs of this method that mention self.
                    for sub in ast.walk(child):
                        if (isinstance(sub, (ast.FunctionDef,
                                             ast.AsyncFunctionDef))
                                and sub is not child
                                and _mentions_self(sub)):
                            inner.add(sub.name)
                visit(child, scope + [child.name],
                      in_class, nested | inner)
            else:
                if (isinstance(child, ast.Call) and in_class
                        and isinstance(child.func, ast.Attribute)
                        and child.func.attr in CONNECTS
                        and not _is_self_like(child.func.value)
                        and not _is_plugin_scope(child.func.value)
                        and len(child.args) >= 2):
                    for arg in child.args[1:]:
                        handler = _handler_text(arg, nested)
                        if handler is not None:
                            sites[(path, '.'.join(scope),
                                   ast.unparse(child.func.value),
                                   ast.unparse(child.args[0]),
                                   handler)] += 1
                            break
                visit(child, scope, in_class, nested)

    visit(tree, [], False, set())
    return sites


def source_files():
    out = []
    for base in (srcdir, os.path.join(ROOT, 'plugins')):
        for dirpath, dirs, names in os.walk(base):
            dirs[:] = [d for d in dirs
                       if d not in ('testkit', '__pycache__', 'build')]
            for name in names:
                if name.endswith('.py') and not name.startswith('test-'):
                    out.append(os.path.join(dirpath, name))
    return sorted(out)


def scan_tree():
    sites = collections.Counter()
    for full in source_files():
        rel = os.path.relpath(full, ROOT)
        with open(full, encoding='utf-8') as fh:
            sites.update(scan_source(rel, fh.read()))
    return sites


def load_allowlist(path):
    with open(path, encoding='utf-8') as fh:
        data = json.load(fh)
    return data['entries'] if isinstance(data, dict) else data


def key_of(entry):
    return (entry['file'], entry['scope'], entry['emitter'],
            entry['signal'], entry['handler'])


def compare(sites, entries):
    """(new, stale): keys the list lacks, and (key, surplus) it over-claims."""
    listed = collections.Counter()
    for entry in entries:
        listed[key_of(entry)] += entry.get('count', 1)
    new = sorted(k for k in sites if sites[k] > listed.get(k, 0))
    stale = sorted((k, listed[k] - sites.get(k, 0))
                   for k in listed if listed[k] > sites.get(k, 0))
    return new, stale


def prune(entries, sites):
    """Entries with the stale surplus removed, and the removals."""
    kept, removed = [], []
    left = collections.Counter(sites)
    for entry in entries:
        key = key_of(entry)
        want = entry.get('count', 1)
        have = min(want, left[key])
        left[key] -= have
        if have == want:
            kept.append(entry)
        elif have > 0:
            kept.append(dict(entry, count=have))
            removed.append((key, want - have))
        else:
            removed.append((key, want))
    return kept, removed


def synthetic_checks():
    def n(src):
        return sum(scan_source('x.py', src).values())

    cls = 'class W:\n    def build(self):\n        %s\n'
    check(n(cls % "self.button.connect('clicked', self.on_click)") == 1,
          'a plain connect to self.method is a site')
    check(n(cls % "self.button.connect_after('clicked', self.on_click)") == 1,
          'connect_after counts too')
    check(n(cls % "connect_weak(self.button, 'clicked', self.on_click)") == 0,
          'connect_weak is not a site')
    check(n(cls % "self.connect('x', self.m)") == 0,
          'self.connect on self itself is not a site')
    check(n(cls % "super().connect('x', self.m)") == 0,
          'super().connect is not a site')
    check(n(cls % "self.button.connect('clicked', lambda *a: self.go())") == 1,
          'a lambda capturing self is a site')
    check(n(cls % "self.button.connect('clicked', lambda *a: 1)") == 0,
          'a lambda not capturing self is not a site')
    check(n(cls % "self.b.connect('c', functools.partial(self.go, 1))") == 1,
          'a partial holding self is a site')
    check(n(cls % "self.context.connect(self.b, 'c', self.go)") == 0
          and n(cls % "extension.connect(self.b, 'c', self.go)") == 0,
          "a plugin's context/extension connect is the scoped API")
    check(n(cls % "self.b.connect('c', weak_method(self.go))") == 0,
          'a weak_method handler is not a site')
    check(n('class W:\n    def build(self):\n        def cb(*a):\n'
            '            self.go()\n        self.b.connect("c", cb)\n') == 1,
          'a nested closure over self is a site')
    check(n('def f(obj):\n    obj.b.connect("c", obj.go)\n') == 0,
          'a function outside a class is not a site')
    check(n('class W:\n    def build(self, o):\n        o.connect("c", f)\n')
          == 0, 'a handler without self is not a site')

    site = scan_source('x.py', cls % "self.b.connect('c', self.m)")
    entry = dict(zip(('file', 'scope', 'emitter', 'signal', 'handler'),
                     next(iter(site)), strict=True), reason='r')
    check(compare(site, [entry]) == ([], []), 'a listed site passes')
    new, _ = compare(site, [])
    check(len(new) == 1, 'an unlisted site fails')
    _, stale = compare(collections.Counter(), [entry])
    check(len(stale) == 1, 'a stale allowlist entry is reported')
    _, stale = compare(site, [dict(entry, count=2)])
    check(len(stale) == 1, 'a count above the real one is reported')


def main():
    synthetic_checks()
    sites = scan_tree()
    entries = load_allowlist(ALLOWLIST)
    if os.environ.get('BABBLE_WEAKCONNECT_PRUNE') == '1':
        kept, removed = prune(entries, sites)
        for key, count in removed:
            print('pruned: %s x%d' % (' | '.join(key), count))
        if removed:
            with open(ALLOWLIST, 'w', encoding='utf-8') as fh:
                json.dump({'entries': kept}, fh, indent=1)
                fh.write('\n')
        entries = kept
    new, stale = compare(sites, entries)
    for key in new:
        print('FAIL - new plain connect to a method of self: %s'
              % ' | '.join(key))
    for key, extra in stale:
        print('FAIL - stale allowlist entry (x%d): %s'
              % (extra, ' | '.join(key)))
    check(not new, 'every plain connect to self is on the allowlist')
    check(not stale, 'the allowlist has no stale entry')
    print('info - %d sites allowlisted' % sum(sites.values()))
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
