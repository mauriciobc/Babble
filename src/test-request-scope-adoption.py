#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""How the app uses `RequestScope`, read with `ast` (no display).

Two rules, each proved on synthetic sources that must fail:

1. Writes are never cancelled, so no write takes a scope ticket. A call to
   `call_api(...)` or `.mutate_row_api(...)` fails when an argument is a
   ticket (`ticket.cancellable`, `ticket.callback(...)`, a name bound from
   a scope's `begin()`/`start()`). So does a call to an `src/api/*`
   `<name>_async` that sends a POST/PUT/PATCH/DELETE endpoint and is given
   such an argument. Which functions write is read from the real modules:
   a function is a write when a global it references (`co_names`) is a
   registered `Endpoint` with a write verb, or a table of them (`ACTIONS`,
   `TOGGLES`, ...) holding one. A function that sends through a table that
   mixes reads and writes counts as a write (the conservative reading).
   Gap: a ticket smuggled through an intermediate variable that is not
   bound from `begin()`/`start()`/`_begin_request()` and is not named
   `ticket`/`token` is not seen, and a write helper outside `src/api/`
   that is not `call_api`/`mutate_row_api` is not known as a write.

2. A class that owns a scope (assigns `RequestScope()` or calls
   `_paging_init`, which makes one) closes it from its own `do_dispose`,
   directly or through its own methods (`close_requests`,
   `_close_paging_scope`, `<scope>.close()`). `do_unroot`, `do_unmap` and
   `do_hide` never close, cancel or supersede a scope: a cached page is
   unrooted when the reader navigates away and must keep its answer.
   `PagedPosts` is the one mixin that makes the scope for its subclasses;
   they are the owners checked.

Existing exceptions live in `src/requestscope-allowlist.json`, keyed
without line numbers; it may only shrink and a stale entry fails.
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
WRITE_VERBS = ('POST', 'PUT', 'PATCH', 'DELETE')
WRITE_HELPERS = ('call_api', 'mutate_row_api')
TICKET_SOURCES = ('begin', 'start', '_begin_request')
TICKET_NAME = re.compile(r'ticket|token', re.I)
SCOPE_NAME = re.compile(r'scope|stack', re.I)
CLOSERS = ('close_requests', '_close_paging_scope')
LIFECYCLE_NO_CLOSE = ('do_unroot', 'do_unmap', 'do_hide', 'do_unrealize')
# Classes that build a scope for their subclasses; the subclasses are the
# owners. Each exception is a mixin, named with its reason.
MIXINS = {'PagedPosts': 'mixin: _paging_init makes the scope, '
                        'TimelinePage and NotificationsPage close it'}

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

def _ticket_names(func):
    """Names bound in *func* from a scope/stack `begin()`/`start()`."""
    names = set()
    for node in ast.walk(func):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            f = node.value.func
            if isinstance(f, ast.Attribute) and f.attr in TICKET_SOURCES:
                recv = ast.unparse(f.value)
                if f.attr == '_begin_request' or SCOPE_NAME.search(recv):
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            names.add(t.id)
    return names


def _is_ticketish(expr, tainted):
    for node in ast.walk(expr):
        if isinstance(node, ast.Name) and (
                node.id in tainted or TICKET_NAME.search(node.id)):
            return True
        if isinstance(node, ast.Attribute) and (
                TICKET_NAME.search(node.attr)
                or (node.attr in ('cancellable', 'callback')
                    and _is_ticketish(node.value, tainted))):
            return True
    return False


def _aliases(tree):
    """Local name -> src.api module name, for `from .api import x as y`."""
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in ('api', 'src.api') \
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
        tainted = _ticket_names(func)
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
            is_write = name in WRITE_HELPERS or (
                mod is not None and (mod, name) in writes)
            if not is_write:
                continue
            args = list(call.args) + [k.value for k in call.keywords]
            if any(_is_ticketish(a, tainted) for a in args):
                found.append((rel, func.name, 'write-ticket', name))
    return sorted(set(found))


# -- rule 2 ---------------------------------------------------------------

def _is_closer(call):
    f = call.func
    if not isinstance(f, ast.Attribute):
        return False
    if f.attr in CLOSERS:
        return True
    return f.attr == 'close' and bool(SCOPE_NAME.search(ast.unparse(f.value)))


def _cancels_scope(call):
    f = call.func
    if not isinstance(f, ast.Attribute):
        return False
    if _is_closer(call):
        return True
    recv = ast.unparse(f.value)
    return f.attr in ('begin', 'cancel') and bool(SCOPE_NAME.search(recv))


def _closes(cls, method, seen=None):
    """Whether *method* of *cls* closes a scope, following self.<m>()."""
    seen = seen or set()
    if method.name in seen:
        return False
    seen.add(method.name)
    methods = {n.name: n for n in cls.body
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for call in ast.walk(method):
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
    for node in ast.walk(cls):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id == 'RequestScope':
                return True
            if isinstance(f, ast.Attribute) and f.attr in (
                    'RequestScope', '_paging_init'):
                return True
    return False


def scan_scopes(rel, source):
    tree = ast.parse(source)
    found = []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        methods = {n.name: n for n in cls.body
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        if _owns_scope(cls) and cls.name not in MIXINS \
                and cls.name not in ('StateStack', 'PagedList'):
            dispose = methods.get('do_dispose')
            if dispose is None or not _closes(cls, dispose):
                found.append((rel, cls.name, 'no-dispose-close', 'do_dispose'))
        # StateStack and PagedList are owners too; they are held to the same.
        if cls.name in ('StateStack', 'PagedList'):
            dispose = methods.get('do_dispose')
            if dispose is None or not _closes(cls, dispose):
                found.append((rel, cls.name, 'no-dispose-close', 'do_dispose'))
        for name in LIFECYCLE_NO_CLOSE:
            method = methods.get(name)
            if method is None:
                continue
            for call in ast.walk(method):
                if isinstance(call, ast.Call) and _cancels_scope(call):
                    found.append((rel, cls.name, 'lifecycle-cancel', name))
                    break
    return sorted(set(found))


# -- the source tree --------------------------------------------------------

def sources():
    out = []
    for path in sorted(glob.glob(os.path.join(srcdir, '**', '*.py'),
                                 recursive=True)):
        rel = os.path.relpath(path, srcdir)
        base = os.path.basename(rel)
        if base.startswith('test-') or rel.startswith(('testkit', 'api' + os.sep)):
            continue
        with open(path, encoding='utf-8') as handle:
            out.append((rel, handle.read()))
    return out


def key(entry):
    return '%s :: %s :: %s :: %s' % entry


def main():
    writes = write_functions()
    check('the api modules yield write functions (cannot pass by checking '
          'nothing)', len(writes) >= 30, str(len(writes)))
    check('a known write is a write',
          ('statuses', 'toggle_async') in writes
          or any(n.endswith('post_async') for _, n in writes))
    check('a known read is not a write',
          ('timelines', 'home_async') not in writes
          and ('instance', 'info_async') not in writes)

    # Synthetic negatives and a positive.
    bad_write = (
        "from .api import statuses as api_statuses\n"
        "def f(self):\n"
        "    ticket = self._scope.begin()\n"
        "    api_statuses.post_async(self.client, 'x', "
        "callback=ticket.callback(self.h), cancellable=ticket.cancellable)\n")
    check('synthetic: a write api call with a ticket is caught',
          bool(scan_writes('x.py', bad_write, writes)))
    bad_helper = (
        "def f(self, t):\n"
        "    token = self.stack.begin()\n"
        "    call_api(self, c, lambda cb: g(cancellable=token.cancellable),"
        " h, 'e')\n")
    check('synthetic: call_api with a ticket is caught',
          bool(scan_writes('x.py', bad_helper, writes)))
    bad_row = (
        "def f(self, row):\n"
        "    self.mutate_row_api(row, self._ticket.callback(self.h), 1)\n")
    check('synthetic: mutate_row_api with a ticket is caught',
          bool(scan_writes('x.py', bad_row, writes)))
    good_write = (
        "from .api import statuses as api_statuses\n"
        "def f(self):\n"
        "    api_statuses.post_async(self.client, 'x', callback=self.h)\n"
        "    call_api(self, c, start, self.h, 'e')\n")
    check('synthetic: a write without a ticket passes',
          not scan_writes('x.py', good_write, writes))
    good_read = (
        "from .api import timelines as api_timelines\n"
        "def f(self):\n"
        "    ticket = self._scope.begin()\n"
        "    api_timelines.home_async(self.client, "
        "callback=ticket.callback(self.h), cancellable=ticket.cancellable)\n")
    check('synthetic: a read with a ticket passes',
          not scan_writes('x.py', good_read, writes))

    owner_bad = (
        "class P:\n"
        "    def __init__(self):\n"
        "        self._scope = RequestScope()\n"
        "    def do_unmap(self):\n"
        "        self._scope.close()\n")
    got = scan_scopes('x.py', owner_bad)
    check('synthetic: do_unmap closing a scope is caught',
          any(e[2] == 'lifecycle-cancel' for e in got))
    check('synthetic: an owner with no do_dispose is caught',
          any(e[2] == 'no-dispose-close' for e in got))
    unroot_bad = (
        "class P:\n"
        "    def do_unroot(self):\n"
        "        self.close_requests()\n"
        "        self._scope.begin()\n")
    check('synthetic: do_unroot superseding a scope is caught',
          any(e[2] == 'lifecycle-cancel'
              for e in scan_scopes('x.py', unroot_bad)))
    owner_good = (
        "class P:\n"
        "    def __init__(self):\n"
        "        self._scope = RequestScope()\n"
        "    def close_requests(self):\n"
        "        self._scope.close()\n"
        "    def do_dispose(self):\n"
        "        self.close_requests()\n"
        "    def do_unmap(self):\n"
        "        self.other()\n")
    check('synthetic: close from do_dispose through a method passes',
          not scan_scopes('x.py', owner_good))
    paging_bad = (
        "class T:\n"
        "    def __init__(self):\n"
        "        self._paging_init()\n")
    check('synthetic: a _paging_init owner with no close is caught',
          bool(scan_scopes('x.py', paging_bad)))

    # The real tree.
    found = []
    for rel, source in sources():
        found.extend(scan_writes(rel, source, writes))
        found.extend(scan_scopes(rel, source))
    with open(ALLOWLIST, encoding='utf-8') as handle:
        data = json.load(handle)
    entries = {}
    for e in data['entries']:
        check('allowlist entry has a reason: %s' % e['scope'],
              bool(e.get('reason')))
        entries[key((e['file'], e['scope'], e['rule'], e['detail']))] = e
    found_keys = {key(f) for f in found}
    new = sorted(found_keys - set(entries))
    stale = sorted(set(entries) - found_keys)
    for line in new:
        print('FAIL - not on the allowlist: ' + line)
    for line in stale:
        print('FAIL - stale allowlist entry, remove it: ' + line)
    check('no write takes a scope ticket and every scope owner closes it '
          'in do_dispose (outside the allowlist)', not new)
    check('no stale allowlist entry', not stale)
    print('allowlist: %d entr%s' % (len(entries),
                                    'y' if len(entries) == 1 else 'ies'))

    if failures:
        print('%d failure(s)' % failures)
        sys.exit(1)


main()
