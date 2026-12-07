# SPDX-License-Identifier: GPL-3.0-or-later

"""R15 of the `module boundary` test: an installed module reaches its
siblings relatively.

The package is installed as `babble`, so `from src.x import y` resolves
only where the tests put the source tree on the path: the suite passes
and the installed app does not start. Test scripts (`test-*.py`) and the
test kit import through `src` on purpose and are not judged. Kept apart
from `moduleboundary` (at the file-size limit); the test merges its lines
into the other rules' report. Test-only; never installed.
"""

import ast
import os


def _is_test(path):
    name = os.path.basename(path)
    return name.startswith('test-') or path.startswith('src/testkit/')


def src_import_violations(sources: dict[str, str]) -> list[str]:
    """`R15: file:line imports src...` for every absolute import of `src`
    in an installed module under `src/`; *sources* maps a display path to
    its text. Unparsable sources are left to the other rules' report."""
    found = []
    for path, text in sorted(sources.items()):
        if not path.startswith('src/') or not path.endswith('.py') \
                or _is_test(path):
            continue
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or '']
            else:
                continue
            for name in names:
                if name.split('.')[0] == 'src':
                    found.append('R15: %s:%d imports %s: an installed '
                                 'module imports its siblings relatively'
                                 % (path, node.lineno, name))
    return found
