# SPDX-License-Identifier: GPL-3.0-or-later
"""What an imported recipe may hold, field by field.

A recipe is text from a stranger (a share link, a file). ``recipe_from_dict``
reads it leniently (``bool('false')`` is True, a number for a list raises
late), so this module checks the shape first and the reader gets a message,
not a recipe that cannot cook. Standard library only: ``recipe`` imports it.

A field that is None (or absent) is never an error, and means its default:
``recipe_from_dict`` maps None to the dataclass default (``include_self`` and
``enable_fuzzy_matching`` are True), and ``recipe_to_dict`` writes None for
the optional ones. The checks that carry a message of their own (a cap, a
heat percent, the window and the list id) stay in ``recipe``.
"""

from __future__ import annotations

import math
from typing import Any


def is_whole(value) -> bool:
    """An ``int`` that is not a ``bool`` (a recipe is imported text)."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value) -> bool:
    """An ``int`` or ``float`` that is not a ``bool``; it may be infinite."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# The values the engine and the builder know (kept in step with
# ``recipeedit.SCOPES`` and ``cluster.STRATEGIES``; the recipe test asserts it).
SCOPES = ('home', 'local', 'federated', 'list')
SORTS = ('score', 'chronological')
STRATEGIES = ('best_score', 'most_recent', 'centroid', 'centroid_then_score')
MAX_MINUTES = 10 * 365 * 24 * 60
MAX_HOURS = 10 * 365 * 24
# The builder offers nine modifier kinds; a recipe needs at most a
# handful of each. 64 is generous headroom that still bounds the work
# an imported recipe can ask the kitchen to do per post.
MAX_MODIFIERS = 64

# kind: bool | str | str-list | num-list | whole | number | enum.
# (kind, low, high) for a number, (kind, allowed) for an enum, and for
# str/str-list a length cap: a recipe is text from a stranger and the
# share link's own size cap is not the only entry a future file import
# would have — a list of ten thousand blocked words must be refused
# here, not discovered as ten thousand regexes per post in the diet.
_FIELDS: dict[tuple[str, ...], tuple] = {
    ('id',): ('str', 200),
    # Name and author are truncated to one displayed line by
    # ``plain_text`` on import, so a long legacy name reads (truncated)
    # rather than refusing the recipe; the cap here only bounds abuse.
    ('meta', 'name'): ('str', 10000),
    ('meta', 'icon'): ('str', 100),
    ('meta', 'author'): ('str', 10000),
    ('meta', 'version'): ('whole', 0, 1000000),
    ('pantry', 'scope'): ('enum', SCOPES),
    ('pantry', 'hashtags_include'): ('str-list', 50, 100),
    ('pantry', 'hashtags_exclude'): ('str-list', 50, 100),
    ('pantry', 'fetch_strategy'): ('str', 100),
    ('pantry', 'network_reach', 'enabled'): ('bool',),
    # The engine only tests ``>= 1``; 10 is an arbitrary sanity bound.
    ('pantry', 'network_reach', 'max_degrees'): ('whole', 0, 10),
    ('pantry', 'network_reach', 'include_self'): ('bool',),
    ('pantry', 'network_reach', 'include_unknown'): ('bool',),
    ('diet', 'hard_filters', 'must_have_media'): ('bool',),
    ('diet', 'hard_filters', 'must_have_alt_text'): ('bool',),
    ('diet', 'hard_filters', 'no_sensitive_media'): ('bool',),
    ('diet', 'hard_filters', 'positive_only'): ('bool',),
    ('diet', 'hard_filters', 'min_content_length'): ('whole', 0, 100000),
    ('diet', 'min_content_length'): ('whole', 0, 100000),
    ('diet', 'keyword_blocklist'): ('str-list', 500, 100),
    ('kitchen', 'base_sort'): ('enum', SORTS),
    ('kitchen', 'active_focus_keywords'): ('str-list', 100, 100),
    ('kitchen', 'active_focus_weights'): ('num-list', 100),
    ('kitchen', 'active_focus_hashtags'): ('str-list', 50, 100),
    ('kitchen', 'focus_decay'): ('number', 0.0, 1000.0),
    ('kitchen', 'active_focus_strength'): ('number', 0.0, 1000.0),
    ('kitchen', 'enable_fuzzy_matching'): ('bool',),
}

# The parameters a modifier carries, whatever its type (the dataclass keeps
# them all); the ranges are what the engine and the builder's rows assume.
_MODIFIER_FIELDS: dict[str, tuple] = {
    'type': ('str', 100),
    'decay_minutes': ('number', 0, MAX_MINUTES),
    'bonus_score': ('number', -1000000, 1000000),
    'similarity_threshold': ('number', 0.0, 1.0),
    'cluster_strategy': ('enum', STRATEGIES, True),
    'diversity_dimensions': ('str-list', 10, 50),
    # The builder writes 0.1 to 1.0 (its 10 to 100 percent).
    'sentiment_boost': ('number', 0.0, 1.0),
    'time_window_hours': ('number', 0, MAX_HOURS),
    # The builder writes 1.4 to 5.0 (heat units; its 10 to 100 buzz
    # scale); a stored recipe may still hold an old slider value of
    # 0.1 to 1.0, which the kitchen and the builder coerce at READ
    # time (never on load or save, so the stored form is stable).
    'growth_threshold': ('number', 0.0, 5.0),
}


def _name(path) -> str:
    return '.'.join(path)


def _check(path: str, value: Any, spec: tuple) -> None:
    kind = spec[0]
    if kind == 'bool':
        if not isinstance(value, bool):
            raise ValueError('%s must be true or false' % path)
    elif kind == 'str':
        if not isinstance(value, str):
            raise ValueError('%s must be text' % path)
        if len(spec) > 1 and len(value) > spec[1]:
            raise ValueError('%s is too long (at most %d characters)'
                             % (path, spec[1]))
    elif kind == 'enum':
        if len(spec) > 2 and isinstance(value, str):
            value = value.lower()  # Java's enum names are upper case
        if value not in spec[1]:
            raise ValueError('%s must be one of: %s'
                             % (path, ', '.join(spec[1])))
    elif kind in ('str-list', 'num-list'):
        if not isinstance(value, list):
            raise ValueError('%s must be a list' % path)
        if len(spec) > 1 and len(value) > spec[1]:
            raise ValueError('%s has too many entries (at most %d)'
                             % (path, spec[1]))
        want = (lambda item: isinstance(item, str)) if kind == 'str-list' \
            else (lambda item: is_number(item) and math.isfinite(item))
        if not all(want(item) for item in value):
            raise ValueError('%s must be a list of %s' % (
                path, 'text' if kind == 'str-list' else 'numbers'))
        if kind == 'str-list' and len(spec) > 2 and \
                any(len(item) > spec[2] for item in value):
            raise ValueError('%s has an entry that is too long '
                             '(at most %d characters)' % (path, spec[2]))
    else:
        low, high = spec[1], spec[2]
        ok = is_whole(value) if kind == 'whole' else \
            is_number(value) and math.isfinite(value)
        if not ok or not low <= value <= high:
            raise ValueError('%s needs a %s from %s to %s' % (
                path, 'whole number' if kind == 'whole' else 'number',
                low, high))


def _section(data: dict[str, Any], path: tuple[str, ...]) -> Any:
    node: Any = data
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def check_schema(data: dict[str, Any]) -> None:
    """Raise ValueError (with a message the reader can act on) for the first
    field of imported *data* that has the wrong kind or is out of range."""
    for parent in (('pantry', 'network_reach'), ('diet', 'hard_filters')):
        node = _section(data, parent)
        if node is not None and not isinstance(node, dict):
            raise ValueError('%s must be an object' % _name(parent))
    for path, spec in _FIELDS.items():
        value = _section(data, path)
        if value is not None:
            _check(_name(path), value, spec)
    mods = _section(data, ('kitchen', 'modifiers'))
    if mods is None:
        return
    if not isinstance(mods, list):
        raise ValueError('kitchen.modifiers must be a list')
    if len(mods) > MAX_MODIFIERS:
        raise ValueError('kitchen.modifiers has too many entries '
                         '(at most %d)' % MAX_MODIFIERS)
    for mod in mods:
        if not isinstance(mod, dict):
            raise ValueError('every modifier must be an object')
        for name, spec in _MODIFIER_FIELDS.items():
            if mod.get(name) is not None:
                _check('the "%s" modifier\'s %s'
                       % (mod.get('type') or 'unnamed', name),
                       mod[name], spec)
