# SPDX-License-Identifier: GPL-3.0-or-later

"""A function copied into a second module fails; the copy is the bug.

An agent that needs `finish(client, result)` wrapped in a `GLib.Error`
handler sees only the module it is editing, writes the helper again, and
the next agent copies the nearest one. That is how `adminbase.send`,
`collectionbase._send_api` and `wrapped._finish_with` came to be three
copies of what is now `pages.send_api`, and why the `request scope
adoption` check, which knows write helpers by name, saw none of them.

The check reads every module under `src/` (not `test-*.py`, `testkit/` or
vendored code) and `plugins/` with `ast`, with no display and no `gi`.
Each `def` (top level, method or nested) whose body, without its
docstring, has at least `MIN_NODES` AST nodes is fingerprinted by its
arguments and body as `ast.dump` prints them, so names must match: a copy
whose variables were renamed is not caught. Two functions with one
fingerprint in two files are a duplicate. Two in one file are not: the
module already has one owner to fold them into.

`src/duplicate-helpers-allowlist.json` lists duplicates that stay, each
with a reason (an idiom GTK asks every class to write, or a body whose
names resolve to each module's own globals). The list may only shrink:
an entry with no matching duplicate fails.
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
ALLOWLIST = os.path.join(srcdir, 'duplicate-helpers-allowlist.json')
MIN_NODES = 20

failures = 0


def check(msg, ok):
    global failures
    print(('ok - ' if ok else 'FAIL - ') + msg)
    if not ok:
        failures += 1


def _body(func):
    body = func.body
    if body and isinstance(body[0], ast.Expr) \
            and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    return body


def fingerprints(rel, source):
    """(fingerprint, 'rel:qualified.name') for each large enough def."""
    found = []

    def walk(node, scope):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = scope + [child.name]
                body = _body(child)
                size = sum(1 for stmt in body for _ in ast.walk(stmt))
                if size >= MIN_NODES:
                    print_ = ast.dump(child.args) + '|' + '|'.join(
                        ast.dump(stmt) for stmt in body)
                    found.append((print_, '%s:%s' % (rel, '.'.join(name))))
                walk(child, name)
            elif isinstance(child, ast.ClassDef):
                walk(child, scope + [child.name])
            else:
                walk(child, scope)

    walk(ast.parse(source, rel), [])
    return found


def duplicates(sources):
    """Sorted member lists of every fingerprint seen in two files or more;
    *sources* maps a path relative to the repository to its text."""
    groups = collections.defaultdict(set)
    for rel, source in sources.items():
        for print_, where in fingerprints(rel, source):
            groups[print_].add(where)
    return sorted(sorted(members) for members in groups.values()
                  if len({m.split(':')[0] for m in members}) > 1)


def scanned(rel):
    parts = rel.split('/')
    name = parts[-1]
    if not name.endswith('.py'):
        return False
    if parts[0] == 'src':
        return not (name.startswith('test-') or 'testkit' in parts
                    or 'vendor' in parts)
    return parts[0] == 'plugins'


def tree_sources():
    sources = {}
    for top in ('src', 'plugins'):
        for dirpath, _dirs, files in os.walk(os.path.join(ROOT, top)):
            for name in files:
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, ROOT).replace(os.sep, '/')
                if scanned(rel):
                    with open(path, encoding='utf-8') as handle:
                        sources[rel] = handle.read()
    return sources


# --- self-checks on synthetic sources -------------------------------------

HELPER = '''
def send(client, start, finish, on_ok=None, on_error=None):
    """A docstring that differs between the copies."""
    def finished(_client, result, _data=None):
        try:
            data = finish(client, result)
        except GLib.Error as error:
            if on_error is not None:
                on_error(error)
            return
        if on_ok is not None:
            on_ok(data)

    return start(finished)
'''

found = duplicates({'src/a.py': HELPER,
                    'src/b.py': HELPER.replace('A docstring', 'Another')})
check('synthetic: a helper copied into a second module is caught',
      ['src/a.py:send', 'src/b.py:send'] in found)
check('synthetic: its nested callback is reported too',
      ['src/a.py:send.finished', 'src/b.py:send.finished'] in found)
check('synthetic: two copies in one module are not a duplicate',
      not duplicates({'src/a.py': HELPER + HELPER.replace('send', 'other')}))
check('synthetic: a short body is below the threshold',
      not duplicates({'src/a.py': 'def f(x):\n    return x + 1\n',
                      'src/b.py': 'def f(x):\n    return x + 1\n'}))
check('test scripts, testkit and vendored code are not scanned',
      not any(scanned(rel) for rel in (
          'src/test-x.py', 'src/testkit/x.py',
          'src/feedchef/vendor/vader/vadersentiment.py'))
      and scanned('src/pages.py') and scanned('plugins/x/x.py'))

# --- the tree -------------------------------------------------------------

with open(ALLOWLIST, encoding='utf-8') as handle:
    allowed = {tuple(entry['members']): entry['reason']
               for entry in json.load(handle)['entries']}
check('every allowlist entry gives a reason',
      all(reason.strip() for reason in allowed.values()))

real = duplicates(tree_sources())
for members in real:
    check('one function, not copies: %s (keep one and import it where '
          'the others are, as pages.send_api is; or allowlist it with a '
          'reason)' % ', '.join(members),
          tuple(members) in allowed)
for members in sorted(set(allowed) - {tuple(m) for m in real}):
    check('allowlist entry %s still matches a duplicate (delete it once '
          'the copy is gone)' % ', '.join(members), False)
print('# %d allowlisted duplicate(s)' % len(allowed))

sys.exit(1 if failures else 0)
