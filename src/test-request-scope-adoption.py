#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""How the app uses `RequestScope`, read with `ast` (no display).

Two rules, each proved on synthetic sources that must fail:

1. Writes are never cancelled, so no write takes a scope ticket. A call to
   `call_api(...)`, `send_api(...)` or `.mutate_row_api(...)` fails when
   an argument is a ticket. A ticket is a name bound from a scope or stack `begin()`,
   `start()` or `_begin_request()`, the bare name `ticket`, `self._ticket`,
   `self._refresh_ticket`, `<ticket>.cancellable`, `<ticket>.callback(...)`,
   and a name assigned from one of those (`cb = ticket.callback(h)`). A name
   that merely contains "token" or "ticket" is not one (`token=client.token`
   passes). The same holds for a call to an `src/api/*` `<name>_async` that
   sends a POST/PUT/PATCH/DELETE endpoint. Which functions write is read
   from the real modules: a function is a write when a global it
   references (`co_names`) is a registered `Endpoint` with a write verb, or a
   table of them (`ACTIONS`, `TOGGLES`, ...) holding one.

   Gaps, stated so nobody trusts more than this: a ticket smuggled through
   a variable the rules above do not trace (a tuple, a dict, an attribute
   other than the two named) is not seen; a write helper outside `src/api/`
   other than the three named is not known as a write (`duplicate
   helpers` fails a copy of one); an api
   function imported as `from .api.statuses import x` or reached as
   `import src.api.statuses` is not matched (only `from .api import mod`
   aliases are); and a direct `core.send(...)`/`core.send_path(...)` with a
   ticket is not seen. A verb cannot tell a write from a read: the
   admin `measures` and `dimensions` queries, and
   `POST /statuses/%s/translate`, are reads sent by POST (the admin ones
   are allowlisted below), and an OAuth scope cannot classify either
   (`DELETE /suggestions` carries `read`).

2. A class that owns a scope (assigns `RequestScope()` itself, not in a
   nested class, or calls `_paging_init`, which makes one) closes it from
   its own `do_dispose`, directly or through its own methods
   (`self.close_requests()`, `self._close_paging_scope()`,
   `self._scope.close()` and the other `self.<name>_scope.close()` the code
   uses, or a local `scope.close()`). A close inside a nested def is not
   credited. `StateStack` and `PagedList` own a scope and are held to the
   same rule: both close it in their own `do_dispose`. `do_unroot`,
   `do_unmap`, `do_hide` and `do_unrealize` never close, cancel or
   supersede a scope: a cached page is unrooted when the reader navigates
   away and must keep its answer. `pages.PagedPosts` is the one mixin that
   makes the scope for its subclasses (matched by file and class name);
   they are the owners checked.

Exceptions live in `src/requestscope-allowlist.json`, keyed without line
numbers (`file`, `where`, `rule`, `detail`, `reason`), sorted, unique; it
may only shrink and a stale entry fails.
"""
import os
# Never the user's real dconf.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import ast
import glob
import importlib
import json
import re
import sys

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from src.api import core  # noqa: E402

ALLOWLIST = os.path.join(srcdir, 'requestscope-allowlist.json')
FIELDS = ('file', 'where', 'rule', 'detail', 'reason')
WRITE_VERBS = ('POST', 'PUT', 'PATCH', 'DELETE')
WRITE_HELPERS = ('call_api', 'send_api', 'mutate_row_api')
TICKET_SOURCES = ('begin', 'start', '_begin_request')
TICKET_ATTRS = ('_ticket', '_refresh_ticket')
SCOPE_NAME = re.compile(r'scope|stack', re.I)
# What the code really closes with: self.<x>_scope / self._scope, or a
# local `scope` (pages.py), plus the two methods that do it.
SCOPE_RECEIVER = re.compile(r'^(self\.\w*_?scope|scope)$')
CLOSER_METHODS = ('close_requests', '_close_paging_scope')
LIFECYCLE_NO_CLOSE = ('do_unroot', 'do_unmap', 'do_hide', 'do_unrealize')
# (file, class) pairs that build a scope for their subclasses.
MIXINS = {('pages.py', 'PagedPosts')}

failures = 0


def check(name, condition, detail=''):
    global failures
    if condition:
        print('ok - %s' % name)
    else:
        failures += 1
        print('FAIL - %s%s' % (name, (': ' + detail) if detail else ''))


# -- which api functions write ------------------------------------------

def write_functions():
    """{(module, function name)} for every src/api `<name>_async` that
    references a write endpoint, read from the imported modules."""
    out = set()
    for path in sorted(glob.glob(os.path.join(srcdir, 'api', '*.py'))):
        name = os.path.basename(path)[:-3]
        if name.startswith('_') or name == 'core':
            continue
        mod = importlib.import_module('src.api.' + name)
        for attr, fn in vars(mod).items():
            code = getattr(fn, '__code__', None)
            if not attr.endswith('_async') or code is None:
                continue
            if any(_writes(getattr(mod, g, None)) for g in code.co_names):
                out.add((name, attr))
    return out


def _writes(value):
    if isinstance(value, core.Endpoint):
        return value.method in WRITE_VERBS
    if isinstance(value, dict):
        return any(_writes(v) for v in value.values())
    if isinstance(value, (tuple, list, set, frozenset)):
        return any(_writes(v) for v in value)
    return False


# -- rule 1 ---------------------------------------------------------------

def _ticketish(expr, tainted):
    """Whether *expr* is, or contains, a ticket."""
    for node in ast.walk(expr):
        if isinstance(node, ast.Name) and (
                node.id == 'ticket' or node.id in tainted):
            return True
        if (isinstance(node, ast.Attribute) and node.attr in TICKET_ATTRS
                and isinstance(node.value, ast.Name)
                and node.value.id == 'self'):
            return True
    return False


def _tainted_names(func):
    """Names bound from a scope's begin()/start(), then every name
    assigned from an expression that holds a ticket."""
    names = set()
    assigns = [n for n in ast.walk(func)
               if isinstance(n, ast.Assign)
               and all(isinstance(t, ast.Name) for t in n.targets)]
    for node in assigns:
        v = node.value
        if isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) \
                and v.func.attr in TICKET_SOURCES \
                and (v.func.attr == '_begin_request'
                     or SCOPE_NAME.search(ast.unparse(v.func.value))):
            names.update(t.id for t in node.targets)
    grew = True
    while grew:
        grew = False
        for node in assigns:
            if _ticketish(node.value, names):
                for t in node.targets:
                    if t.id not in names:
                        names.add(t.id)
                        grew = True
    return names


def _aliases(tree):
    """Local name -> src.api module name, for `from .api import x as y`."""
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) \
                and node.module in ('api', 'src.api') \
                and node.level in (0, 1):
            for a in node.names:
                out[a.asname or a.name] = a.name
    return out


def scan_writes(rel, source, writes):
    tree = ast.parse(source)
    aliases = _aliases(tree)
    found = []
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        tainted = _tainted_names(func)
        for call in ast.walk(func):
            if not isinstance(call, ast.Call):
                continue
            f = call.func
            if isinstance(f, ast.Name):
                name, mod = f.id, None
            elif isinstance(f, ast.Attribute):
                name = f.attr
                mod = aliases.get(f.value.id) if isinstance(
                    f.value, ast.Name) else None
            else:
                continue
            if not (name in WRITE_HELPERS
                    or (mod is not None and (mod, name) in writes)):
                continue
            args = list(call.args) + [k.value for k in call.keywords]
            if any(_ticketish(a, tainted) for a in args):
                found.append((rel, func.name, 'write-ticket', name))
    return sorted(set(found))


# -- rule 2 ---------------------------------------------------------------

def _walk_own(node):
    """Walk *node* without entering a nested def, lambda or class."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        n = stack.pop()
        yield n
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef,
                              ast.Lambda, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(n))


def _is_closer(call):
    f = call.func
    if not isinstance(f, ast.Attribute):
        return False
    recv = ast.unparse(f.value)
    if f.attr in CLOSER_METHODS:
        return recv == 'self'
    return f.attr == 'close' and bool(SCOPE_RECEIVER.match(recv))


def _cancels_scope(call):
    """A call in a lifecycle method that closes or supersedes a scope."""
    f = call.func
    if not isinstance(f, ast.Attribute):
        return False
    if _is_closer(call):
        return True
    return f.attr in ('begin', 'cancel') \
        and bool(SCOPE_RECEIVER.match(ast.unparse(f.value)))


def _methods(cls):
    return {n.name: n for n in cls.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _closes(cls, method, seen=None):
    """Whether *method* of *cls* closes a scope, following self.<m>() and
    ignoring anything inside a nested def."""
    seen = seen or set()
    if method.name in seen:
        return False
    seen.add(method.name)
    methods = _methods(cls)
    for call in _walk_own(method):
        if not isinstance(call, ast.Call):
            continue
        if _is_closer(call):
            return True
        f = call.func
        if (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                and f.value.id == 'self' and f.attr in methods
                and _closes(cls, methods[f.attr], seen)):
            return True
    return False


def _owns_scope(cls):
    """Own body only: a nested class's RequestScope() is its own."""
    for node in _walk_own_class(cls):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id == 'RequestScope':
                return True
            if isinstance(f, ast.Attribute) and f.attr == '_paging_init':
                return True
    return False


def _walk_own_class(cls):
    stack = list(cls.body)
    while stack:
        n = stack.pop()
        yield n
        if not isinstance(n, ast.ClassDef):
            stack.extend(ast.iter_child_nodes(n))


def scan_scopes(rel, source):
    tree = ast.parse(source)
    found = []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        methods = _methods(cls)
        if _owns_scope(cls) and (rel, cls.name) not in MIXINS:
            dispose = methods.get('do_dispose')
            if dispose is None or not _closes(cls, dispose):
                found.append((rel, cls.name, 'no-dispose-close',
                              'do_dispose'))
        for name in LIFECYCLE_NO_CLOSE:
            method = methods.get(name)
            if method is not None and any(
                    isinstance(c, ast.Call) and _cancels_scope(c)
                    for c in ast.walk(method)):
                found.append((rel, cls.name, 'lifecycle-cancel', name))
    return sorted(set(found))


# -- the source tree --------------------------------------------------------

def sources():
    out = []
    for path in sorted(glob.glob(os.path.join(srcdir, '**', '*.py'),
                                 recursive=True)):
        rel = os.path.relpath(path, srcdir)
        if os.path.basename(rel).startswith('test-') \
                or rel.startswith(('testkit', 'api' + os.sep)):
            continue
        with open(path, encoding='utf-8') as handle:
            out.append((rel, handle.read()))
    return out


def key(entry):
    return '%s :: %s :: %s :: %s' % tuple(entry[:4])


def synthetic(writes):
    def w(src):
        return scan_writes('x.py', src, writes)

    def s(src, rel='x.py'):
        return scan_scopes(rel, src)

    imp = "from .api import statuses as api_statuses\n"
    check('synthetic: a write api call with a ticket is caught', bool(w(
        imp + "def f(self):\n"
        "    ticket = self._scope.begin()\n"
        "    api_statuses.post_async(self.client, 'x', "
        "callback=ticket.callback(self.h), "
        "cancellable=ticket.cancellable)\n")))
    check('synthetic: a ticket under another name is caught', bool(w(
        "def f(self):\n"
        "    tok = self.stack.begin()\n"
        "    call_api(self, c, lambda cb: api_write("
        "cancellable=tok.cancellable), h, 'e')\n")))
    check('synthetic: a callback kept in a variable is caught', bool(w(
        "def f(self, ticket):\n"
        "    cb = ticket.callback(self.h)\n"
        "    call_api(self, c, start, cb, 'e')\n")))
    check('synthetic: send_api with a ticket callback is caught', bool(w(
        "def f(self):\n"
        "    ticket = self._scope.begin()\n"
        "    pages.send_api(c, start, finish, ticket.callback(self.h))\n")))
    check('synthetic: mutate_row_api with self._ticket is caught', bool(w(
        "def f(self, row):\n"
        "    self.mutate_row_api(row, self._ticket.callback(self.h), 1)\n")))
    check('synthetic: a write with token=client.token passes', not w(
        imp + "def f(self):\n"
        "    api_statuses.post_async(self.client, 'x', "
        "token=self.client.token, access_token=self.access_token)\n"
        "    call_api(self, c, start, self.h, 'e', token=client.token)\n"))
    check('synthetic: a write without a ticket passes', not w(
        imp + "def f(self):\n"
        "    api_statuses.post_async(self.client, 'x', callback=self.h)\n"
        "    call_api(self, c, start, self.h, 'e')\n"))
    check('synthetic: a read with a ticket passes', not w(
        "from .api import timelines as api_timelines\n"
        "def f(self):\n"
        "    ticket = self._scope.begin()\n"
        "    api_timelines.home_async(self.client, "
        "callback=ticket.callback(self.h), "
        "cancellable=ticket.cancellable)\n"))

    bad = ("class P:\n"
           "    def __init__(self):\n"
           "        self._scope = RequestScope()\n"
           "    def do_unmap(self):\n"
           "        self._scope.close()\n")
    got = s(bad)
    check('synthetic: do_unmap closing a scope is caught',
          any(e[2] == 'lifecycle-cancel' for e in got))
    check('synthetic: an owner with no do_dispose is caught',
          any(e[2] == 'no-dispose-close' for e in got))
    for hook in ('do_unroot', 'do_hide', 'do_unrealize'):
        check('synthetic: %s superseding a scope is caught' % hook, any(
            e[2] == 'lifecycle-cancel' for e in s(
                "class P:\n    def %s(self):\n"
                "        self.close_requests()\n"
                "        self._scope.begin()\n" % hook)))
    check('synthetic: close from do_dispose through a method passes',
          not s("class P:\n"
                "    def __init__(self):\n"
                "        self._scope = RequestScope()\n"
                "    def close_requests(self):\n"
                "        self._scope.close()\n"
                "    def do_dispose(self):\n"
                "        self.close_requests()\n"
                "    def do_unmap(self):\n"
                "        self.other()\n"))
    check('synthetic: a _paging_init owner with no close is caught',
          bool(s("class T:\n    def __init__(self):\n"
                 "        self._paging_init()\n")))
    check('synthetic: a close inside a nested def is not credited', bool(s(
        "class P:\n"
        "    def __init__(self):\n"
        "        self._scope = RequestScope()\n"
        "    def do_dispose(self):\n"
        "        def later():\n"
        "            self._scope.close()\n")))
    check("synthetic: a nested class's scope is not the outer class's",
          not s("class Outer:\n"
                "    class Inner:\n"
                "        def __init__(self):\n"
                "            self._scope = RequestScope()\n"
                "        def do_dispose(self):\n"
                "            self._scope.close()\n"))
    mixin = ("class PagedPosts:\n"
             "    def _paging_init(self):\n"
             "        self._scope = RequestScope()\n")
    check('synthetic: the PagedPosts mixin is exempt in pages.py only',
          not s(mixin, 'pages.py') and bool(s(mixin, 'other.py')))
    check('synthetic: a non-scope .close() is not a scope close', bool(s(
        "class P:\n"
        "    def __init__(self):\n"
        "        self._scope = RequestScope()\n"
        "    def do_dispose(self):\n"
        "        self.handle.close()\n")))


def load_allowlist():
    """The entries, with every structural problem reported as a FAIL."""
    with open(ALLOWLIST, encoding='utf-8') as handle:
        entries = json.load(handle)['entries']
    good, keys = [], []
    for i, e in enumerate(entries):
        missing = [f for f in FIELDS if not e.get(f)]
        check('allowlist entry %d has %s' % (i, ', '.join(FIELDS)),
              not missing, 'missing %s' % ', '.join(missing))
        if not missing:
            good.append(e)
            keys.append(key([e[f] for f in FIELDS]))
    check('allowlist keys are unique', len(set(keys)) == len(keys))
    check('allowlist is sorted by file, where, rule, detail',
          keys == sorted(keys))
    return {k: e for k, e in zip(keys, good, strict=True)}


def main():
    writes = write_functions()
    check('the api modules yield write functions (cannot pass by checking '
          'nothing)', len(writes) >= 30, str(len(writes)))
    check('a known write is a write', ('statuses', 'post_async') in writes
          or any(n.endswith('post_async') for _, n in writes))
    check('a known read is not a write',
          ('timelines', 'home_async') not in writes
          and ('instance', 'info_async') not in writes)
    synthetic(writes)

    found = []
    for rel, source in sources():
        found.extend(scan_writes(rel, source, writes))
        found.extend(scan_scopes(rel, source))
    entries = load_allowlist()
    found_keys = {key(f) for f in found}
    new = sorted(found_keys - set(entries))
    stale = sorted(set(entries) - found_keys)
    for line in new:
        print('FAIL - %s -- fix the call, or add an entry with a reason to '
              'src/requestscope-allowlist.json' % line)
    for line in stale:
        print('FAIL - stale allowlist entry, remove it from '
              'src/requestscope-allowlist.json: ' + line)
    check('no write takes a scope ticket and every scope owner closes it '
          'in do_dispose (outside the allowlist)', not new)
    check('no stale allowlist entry', not stale)
    print('allowlist: %d entr%s' % (len(entries),
                                    'y' if len(entries) == 1 else 'ies'))

    if failures:
        print('%d failure(s)' % failures)
        sys.exit(1)


main()
