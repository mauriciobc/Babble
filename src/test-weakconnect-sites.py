# SPDX-License-Identifier: GPL-3.0-or-later

"""A plain signal connect to a method of self, as a test the list only shrinks.

`weakconnect.connect_weak` / `weak_method` exist because
`emitter.connect('signal', self.method)` makes a reference cycle through C
that Python's collector cannot see. This test reads every module under
`src/` (not `test-*.py`, not `testkit/`) and `plugins/` with `ast`, with no
display and no `gi`, and finds each *site*: a `.connect(...)` or
`.connect_after(...)` call, inside a method of a class, one of whose
handler arguments (everything after the signal name) is

  * an attribute chain rooted at `self` (`self.m`, `self.page.m`), or a
    bare `self` passed as user data, or
  * a lambda, a nested function defined in that method, or a
    `functools.partial(...)` whose body or arguments mention `self`.

Not a site: `self.connect(...)` (and `super().connect(...)`) on self
itself, which forms no cycle; `connect_weak(...)` and `weak_method(...)` (plain
names, not `.connect`); and, only in `plugins/**` and `src/plugin.py`, a
call whose emitter expression's last dotted segment is exactly `context`
or `extension`: that is the scoped API, which holds a GObject's method
weakly (`plugin boundary` governs how plugins connect). In the app the
same spelling is a site. Out of scope: strong callbacks that are not
signals (`set_draw_func`, `add_tick_callback`, `GLib.timeout_add`...).

Short-lived emitters (a Gtk list-item factory's `setup`/`bind`, a dialog
that dies with its owner, a one-shot Gio.Task) are not exempt by rule: they
sit in `src/weakconnect-allowlist.json` with a reason, so the decision is
visible and reviewable. Every reason states the emitter's lifetime
(dialog-lived, transient, page-lived, app-lived, ...); the old
"baseline: predates the check" placeholder is rejected here (plan D4).
Converting one to `connect_weak` and deleting its entry is still the
normal way to pay the debt down.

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
import tempfile

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.abspath(srcdir))
ALLOWLIST = os.path.join(srcdir, 'weakconnect-allowlist.json')
CONNECTS = ('connect', 'connect_after')
KEY_FIELDS = ('file', 'scope', 'emitter', 'signal', 'handler')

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


def _in_plugin_code(path):
    return path.replace(os.sep, '/').startswith('plugins/') \
        or path.replace(os.sep, '/') == 'src/plugin.py'


def _is_plugin_scope(path, node):
    """A plugin's `context` / `extension`: `connect(emitter, signal, cb)`
    there is the scoped API, which holds a GObject's method weakly. Only in
    plugin code; in the app the same spelling is a plain connect."""
    text = ast.unparse(node)
    return _in_plugin_code(path) \
        and text.split('.')[-1] in ('context', 'extension')


def _attr_root(node):
    while isinstance(node, ast.Attribute):
        node = node.value
    return node


def _handler_text(arg, nested):
    """Text of a handler argument that holds self, or None."""
    if isinstance(arg, ast.Name) and arg.id == 'self':
        return 'self'
    if (isinstance(arg, ast.Attribute)
            and isinstance(_attr_root(arg), ast.Name)
            and _attr_root(arg).id == 'self'):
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
                        and not _is_plugin_scope(path, child.func.value)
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


def write_entries(path, entries):
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump({'entries': entries}, fh, indent=1)
        fh.write('\n')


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
    ctx = cls % "self.context.connect('changed', self.m)"
    check(n(ctx) == 1, 'context.connect in the app is a site')
    check(sum(scan_source('plugins/x/y.py', ctx).values()) == 0
          and sum(scan_source('src/plugin.py', ctx).values()) == 0
          and sum(scan_source('plugins/x/y.py', cls
                  % "extension.connect(self.b, 'c', self.go)").values()) == 0,
          "a plugin's context/extension connect is the scoped API")
    check(sum(scan_source('plugins/x/y.py', cls
              % "self.contexts.connect('c', self.m)").values()) == 1,
          'the plugin exemption needs the exact segment context/extension')
    check(n(cls % "self.b.connect('c', self.page.m)") == 1,
          'a handler chain rooted at self.page is a site')
    check(n(cls % "self.b.connect('c', other.m, self)") == 1,
          'a bare self passed as user data is a site')
    check(n('def f():\n    class W:\n        def build(self):\n'
            '            self.b.connect("c", self.m)\n') == 1,
          'a class nested in a function is scanned')
    two = cls % "self.b.connect('c', self.m)\n        self.b.connect('c', self.m)"
    twice = scan_source('x.py', two)
    check(sum(twice.values()) == 2 and len(twice) == 1,
          'two identical connects are one key with count 2')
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
    new, _ = compare(twice, [entry])
    check(len(new) == 1, 'the second identical connect fails against one entry')
    check(compare(twice, [dict(entry, count=2)]) == ([], []),
          'count 2 covers two identical connects')

    # Prune, on a temp copy: removes stale surplus, never adds, keeps order
    # and reasons.
    keys = [dict(entry, handler='self.a', reason='ra'),
            dict(entry, handler='self.b', count=2, reason='rb'),
            dict(entry, handler='self.gone', reason='rg')]
    live = collections.Counter({
        key_of(keys[0]): 1, key_of(keys[1]): 1,
        key_of(dict(entry, handler='self.new')): 1})
    kept, removed = prune(keys, live)
    check([e['handler'] for e in kept] == ['self.a', 'self.b']
          and kept[1]['count'] == 1 and kept[1]['reason'] == 'rb'
          and kept[0]['reason'] == 'ra',
          'prune drops the stale entry, reduces the count, keeps order '
          'and reasons')
    check(sorted(r[1] for r in removed) == [1, 1]
          and all('self.new' not in e['handler'] for e in kept),
          'prune reports the removals and never adds')
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = os.path.join(tmp, 'allow.json')
        write_entries(tmp_path, keys)
        write_entries(tmp_path, prune(load_allowlist(tmp_path), live)[0])
        check(len(load_allowlist(tmp_path)) == 2,
              'prune rewrites a temp copy')


def main():
    synthetic_checks()
    sites = scan_tree()
    entries = load_allowlist(ALLOWLIST)
    if os.environ.get('BABBLE_WEAKCONNECT_PRUNE') == '1':
        kept, removed = prune(entries, sites)
        for key, count in removed:
            print('pruned: %s x%d' % (' | '.join(key), count))
        if removed:
            write_entries(ALLOWLIST, kept)
        entries = kept
    new, stale = compare(sites, entries)
    for key in new:
        print('FAIL - new plain connect to a method of self: %s\n'
              '  use weakconnect.connect_weak / weak_method, or add an entry '
              'with a reason to src/weakconnect-allowlist.json:\n  %s'
              % (' | '.join(key), json.dumps(dict(
                  zip(KEY_FIELDS, key, strict=True), reason='<why>'))))
    for key, extra in stale:
        print('FAIL - stale allowlist entry (x%d): %s\n'
              '  a renamed or moved site shows as one new plus one stale: '
              'delete the stale entry or run BABBLE_WEAKCONNECT_PRUNE=1'
              % (extra, ' | '.join(key)))
    check(not new, 'every plain connect to self is on the allowlist')
    check(not stale, 'the allowlist has no stale entry')
    # Plan D4: every entry states a lifetime rationale. A "baseline"
    # reason is the pre-audit placeholder and may not come back.
    baseline = [e for e in entries
                if str(e.get('reason', '')).startswith('baseline')]
    for entry in baseline:
        print('FAIL - placeholder allowlist reason: %s | %s'
              % (' | '.join(key_of(entry)), entry.get('reason', '')))
    check(not baseline,
          'no allowlist entry carries a baseline reason (%d)'
          % len(baseline))
    print('info - %d sites allowlisted' % sum(sites.values()))
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
