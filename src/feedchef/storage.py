# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-account FeedRecipe persistence (mashdon FeedRecipeStorage semantics).

Corrupt JSON → empty list on read. A save or delete never overwrites an
unreadable file: it is first renamed to ``<name>.corrupt-<unix-ts>`` (Java
wipes it). Upsert keeps insertion
order (dict insertion order). Lock per account key.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

from .. import privatefiles
from .recipe import (
    FeedRecipe, recipe_from_dict, recipe_to_dict, validate_for_save,
)

log = logging.getLogger('babble.feedchef')

_account_lock = privatefiles.KeyedLocks()
_root = None


def set_root(path: str | None) -> None:
    """Tests: redirect the storage root."""
    global _root
    _root = path


def _dir() -> str:
    return privatefiles.xdg_dir('data', 'babble', 'feed-chef', root=_root)


def _path(account_key: str) -> str:
    return os.path.join(_dir(), privatefiles.safe_name(account_key)
                        + '.json')


def _optimizer_path(account_key: str) -> str:
    """The A/B optimizer's sidecar: apart from the recipes, so a recipe's
    file, its hash and its share link never carry it."""
    return os.path.join(_dir(), 'optimizer',
                        privatefiles.safe_name(account_key) + '.json')


class FeedRecipeStorage:
    def __init__(self, account_key: str):
        if not account_key:
            raise ValueError('account_key is required')
        self.account_key = account_key
        self._lock = _account_lock(account_key)

    def load_recipes(self) -> list[FeedRecipe]:
        with self._lock:
            path = _path(self.account_key)
            if not os.path.isfile(path):
                return []
            try:
                with open(path, 'r', encoding='utf-8') as handle:
                    raw = json.load(handle)
            except (OSError, ValueError, TypeError) as error:
                log.error('feedchef: corrupt recipes for %s: %s',
                          self.account_key, error)
                # Do not rewrite an empty list over the bad file.
                return []
            if not isinstance(raw, list):
                log.error('feedchef: recipes root is not a list for %s',
                          self.account_key)
                return []
            recipes = []
            for item in raw:
                if not isinstance(item, dict) or not item.get('id'):
                    continue
                try:
                    recipes.append(recipe_from_dict(item))
                except Exception as error:
                    log.error('feedchef: skip bad recipe: %s', error)
            return recipes

    def get_recipe_by_id(self, recipe_id: str) -> FeedRecipe | None:
        for recipe in self.load_recipes():
            if recipe.id == recipe_id:
                return recipe
        return None

    def _read_raw(self) -> list[Any]:
        """The stored items as they are, for a writer (call under the lock,
        after ``_quarantine_corrupt``). Unlike ``load_recipes`` it never
        pretends: a read error, text that does not parse or a root that is
        not a list raises, so a write cannot replace what it could not
        read. An item that is not a recipe this version reads is kept."""
        path = _path(self.account_key)
        if not os.path.isfile(path):
            return []
        with open(path, 'r', encoding='utf-8') as handle:
            raw = json.load(handle)
        if not isinstance(raw, list):
            raise ValueError('the recipes file is not a list')
        return raw

    @staticmethod
    def _is(item: Any, recipe_id: str) -> bool:
        return isinstance(item, dict) and item.get('id') == recipe_id

    def _upsert(self, recipe: FeedRecipe, must_exist: bool) -> bool:
        recipe = validate_for_save(recipe)
        with self._lock:
            self._quarantine_corrupt()
            items = self._read_raw()
            present = any(self._is(item, recipe.id) for item in items)
            if must_exist and not present:
                return False
            payload = recipe_to_dict(recipe)
            out, placed = [], False
            for item in items:
                if not self._is(item, recipe.id):
                    out.append(item)
                elif not placed:
                    out.append(payload)
                    placed = True
            if not placed:
                out.append(payload)
            self._write(out)
            return True

    def save_recipe(self, recipe: FeedRecipe) -> None:
        self._upsert(recipe, must_exist=False)

    def update_recipe(self, recipe: FeedRecipe) -> bool:
        """Save *recipe* only while it still exists: False when it was
        deleted meanwhile (a stale writer must not bring it back)."""
        return self._upsert(recipe, must_exist=True)

    # The four fields a refresh's focus fade writes, and nothing else.
    FOCUS_FIELDS = ('active_focus_strength', 'active_focus_weights',
                    'active_focus_keywords', 'active_focus_hashtags')

    def update_recipe_focus(self, recipe_id: str,
                            **focus: Any) -> FeedRecipe | None:
        """Write only the focus of *recipe_id*, on the raw items.

        A refresh fades the focus of the recipe as it is stored *now*: the
        target item is parsed alone and every sibling is written back
        exactly as it was, so a recipe this version cannot read (corrupt,
        unknown or newer) is neither dropped nor rewritten (finding N1).
        Only the four focus fields are taken; the file is read raw, so an
        unreadable root or an unreadable target raises and nothing is
        written (there is no write to guard with a backup). Returns the
        stored recipe, or None when it was deleted meanwhile.
        """
        unknown = set(focus) - set(self.FOCUS_FIELDS)
        if unknown:
            raise TypeError('not a focus field: %s'
                            % ', '.join(sorted(unknown)))
        with self._lock:
            items = self._read_raw()
            index = next((position for position, item in enumerate(items)
                          if self._is(item, recipe_id)), None)
            if index is None:
                return None
            try:
                recipe = recipe_from_dict(items[index])
                kitchen = recipe.kitchen
                for name, value in focus.items():
                    setattr(kitchen, name, value)
                recipe = validate_for_save(recipe)
            except Exception as error:
                log.error('feedchef: cannot read the focus target of %s: %s',
                          self.account_key, error)
                raise
            out = list(items)
            out[index] = recipe_to_dict(recipe)
            self._write(out)
            return recipe

    def delete_recipe(self, recipe_id: str) -> bool:
        with self._lock:
            self._quarantine_corrupt()
            items = self._read_raw()
            kept = [item for item in items if not self._is(item, recipe_id)]
            if len(kept) == len(items):
                return False
            self._write(kept)
            try:
                self.save_optimizer(recipe_id, None)
            except OSError as error:
                # The recipe is gone, which is what was asked; an orphan
                # experiment is ended by the identity check when loaded.
                log.warning('feedchef: could not forget the experiment of '
                            'a deleted recipe: %s', error)
            return True

    # -- the A/B optimizer's state (see feedchef.optimizer) ---------------

    def _optimizer_states(self) -> dict[str, Any]:
        try:
            with open(_optimizer_path(self.account_key), 'r',
                      encoding='utf-8') as handle:
                raw = json.load(handle)
        except (OSError, ValueError, TypeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def load_optimizer(self, recipe_id: str) -> dict[str, Any] | None:
        """The experiment of a recipe, or None: no file, an unreadable one,
        or a state that is not valid (it ends the experiment, nothing
        else)."""
        from . import optimizer
        with self._lock:
            state = self._optimizer_states().get(recipe_id)
        return optimizer.validate(state)

    def save_optimizer(self, recipe_id: str,
                       state: dict[str, Any] | None,
                       require_recipe: bool = False) -> bool:
        """Keep the experiment of a recipe (None: forget it), private to
        the user. With *require_recipe* a state is kept only while the
        recipe exists (a deleted recipe leaves no sidecar behind); False
        when it was not."""
        with self._lock:
            if state is not None and require_recipe and not any(
                    r.id == recipe_id for r in self.load_recipes()):
                return False
            states = self._optimizer_states()
            if state is None:
                if states.pop(recipe_id, None) is None:
                    return True
            else:
                states[recipe_id] = state
            path = _optimizer_path(self.account_key)
            privatefiles.private_dir(os.path.dirname(path))
            # Private from its creation (never a moment at the umask's
            # mode), and replaced atomically.
            privatefiles.atomic_write_text(
                path, json.dumps(states, ensure_ascii=False,
                                 separators=(',', ':')) + '\n')
            return True

    def _quarantine_corrupt(self) -> None:
        """Keep an unreadable recipes file before a write replaces it."""
        path = _path(self.account_key)
        if not os.path.isfile(path):
            return
        # Only text that does not parse, or parses to a non-list, is
        # corrupt; an OSError on the read propagates (the file may be fine).
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                raw = json.load(handle)
            if isinstance(raw, list):
                return
        except (ValueError, TypeError):
            pass
        backup = '%s.corrupt-%d' % (path, int(time.time()))
        n = 1
        while os.path.exists(backup):
            backup = '%s.corrupt-%d-%d' % (path, int(time.time()), n)
            n += 1
        try:
            os.replace(path, backup)
        except OSError as error:
            # Without a backup the write that follows would destroy the
            # file: the save fails and the file stays as it is.
            log.error('feedchef: could not keep corrupt file %s: %s',
                      path, error)
            raise
        try:
            os.chmod(backup, 0o600)
        except OSError as error:
            log.warning('feedchef: could not restrict %s: %s', backup, error)
        log.error('feedchef: unreadable recipes for %s kept as %s',
                  self.account_key, backup)

    def _write(self, payload: list[dict[str, Any]]) -> None:
        privatefiles.private_dir(_dir())
        privatefiles.atomic_write_text(
            _path(self.account_key),
            json.dumps(payload, ensure_ascii=False, indent=2) + '\n')
