# SPDX-License-Identifier: GPL-3.0-or-later
"""FeedRecipe model — JSON field names match mashdon ``@SerializedName``.

Behaviour SoT: mashdon ``FeedRecipe.java`` (master @ 23277cd). Fields the
Java engine ignores are still stored so round-trips stay lossless.
"""

from __future__ import annotations

import copy
import math
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any


def _norm_tag(tag: str) -> str:
    text = (tag or '').strip()
    if text.startswith('#'):
        text = text[1:]
    return text.lower()


def normalize_hashtags(tags: list[str] | None) -> list[str]:
    return [_norm_tag(tag) for tag in (tags or ()) if _norm_tag(tag)]


@dataclass
class RecipeMeta:
    name: str = 'Untitled Recipe'
    icon: str = 'PIZZA'
    author: str = ''
    version: int = 1


@dataclass
class NetworkReachConfig:
    enabled: bool = False
    max_degrees: int | None = None  # None = filter off (Java), not unlimited
    include_self: bool = True
    include_unknown: bool = False


@dataclass
class PantryConfig:
    scope: str = 'home'  # home | local | federated | list
    list_id: str | None = None
    hashtags_include: list[str] = field(default_factory=list)
    hashtags_exclude: list[str] = field(default_factory=list)
    fetch_strategy: str = 'mix'  # persisted; engine ignores
    # How far back the first-load backfill reaches, in hours: the fast
    # path shows the newest page at once and the rest is fetched in the
    # background (``feedchef.window``). None means no backfill (Moshidon
    # gates on ``timeWindowHours != null``); 1 to 12 enables it.
    time_window_hours: int | None = None
    network_reach: NetworkReachConfig = field(default_factory=NetworkReachConfig)


def window_hours(value) -> int | None:
    """A recipe's ``pantry.time_window_hours`` as the engine reads it: a
    whole number from 1 to 12, else None. Never raises: a recipe is
    imported text (PRD §3; out-of-range or not a number means no
    window)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1 <= value <= 12 else None


@dataclass
class HardFilters:
    must_have_media: bool = False
    must_have_alt_text: bool = False
    no_sensitive_media: bool = False
    min_content_length: int = 0
    positive_only: bool = False


@dataclass
class DietConfig:
    hard_filters: HardFilters = field(default_factory=HardFilters)
    keyword_blocklist: list[str] = field(default_factory=list)
    # Legacy root field; cleared by migrate_recipe.
    min_content_length: int | None = None


@dataclass
class Modifier:
    type: str = ''
    decay_minutes: int | None = None
    bonus_score: int | None = None
    percentile_threshold: int | None = None
    similarity_threshold: float | None = None
    max_per_cluster: int | None = None
    cluster_strategy: str | None = None
    diversity_dimensions: list[str] | None = None
    sentiment_boost: float | None = None
    time_window_hours: int | None = None  # dead on Java trending path
    growth_threshold: float | None = None


@dataclass
class KitchenConfig:
    base_sort: str = 'score'  # chronological | score
    modifiers: list[Modifier] = field(default_factory=list)
    active_focus_keywords: list[str] | None = None
    active_focus_weights: list[float] | None = None
    # Multiplies every focus weight on a refresh (focus.decay_focus); 1.0
    # or more: the focus never fades.
    focus_decay: float = 1.0
    # How much of the focus is left (1.0 when it is set): multiplied by
    # focus_decay on each refresh, and the whole focus (hashtags too) clears
    # when it falls under 0.1 (focus.decay_focus).
    active_focus_strength: float = 1.0
    enable_fuzzy_matching: bool = True  # v1 treats as off for synonyms
    active_focus_hashtags: list[str] | None = None


@dataclass
class FeedRecipe:
    id: str = ''
    meta: RecipeMeta = field(default_factory=RecipeMeta)
    pantry: PantryConfig = field(default_factory=PantryConfig)
    diet: DietConfig = field(default_factory=DietConfig)
    kitchen: KitchenConfig = field(default_factory=KitchenConfig)

    def inert_modifiers(self) -> list[str]:
        """Modifier types the kitchen does not apply (see
        ``INERT_WITHOUT_GAP``). Similarity grouping and the focus sort are
        not among them: the first needs the optional ``kmedoids`` package,
        which the builder checks (``feedchef.deps``), and the kitchen says
        when it could not run."""
        return sorted({mod.type for mod in self.kitchen.modifiers
                       if mod.type in INERT_WITHOUT_GAP})


def max_per(value) -> int:
    """A cap (``max_per_cluster``) as the engine reads it: a whole number
    of 1 or more, 1 when it is missing, not a number, infinite or under 1.
    Never raises: a recipe is imported text. (validate_for_import is
    stricter and rejects such a value.)"""
    try:
        return max(1, int(value if value is not None else 1))
    except (TypeError, ValueError, OverflowError):
        return 1


def default_recipe(name: str = 'New Recipe') -> FeedRecipe:
    """Mashdon builder default: home scope + diversity max 3 author."""
    return FeedRecipe(
        id=str(uuid.uuid4()),
        meta=RecipeMeta(name=name or 'New Recipe'),
        pantry=PantryConfig(scope='home'),
        diet=DietConfig(),
        kitchen=KitchenConfig(
            base_sort='score',
            modifiers=[Modifier(
                type='diversity',
                max_per_cluster=3,
                diversity_dimensions=['author'],
            )],
        ),
    )


def migrate_recipe(data: dict[str, Any]) -> dict[str, Any]:
    """In-memory migrate matching ``FeedRecipe.migrate()``."""
    recipe = copy.deepcopy(data) if data else {}
    diet = recipe.get('diet')
    if not isinstance(diet, dict):
        return recipe
    hard = diet.get('hard_filters')
    if hard is None:
        diet['hard_filters'] = hard = {}
    legacy = diet.get('min_content_length')
    if legacy is not None and int(hard.get('min_content_length') or 0) == 0:
        hard['min_content_length'] = int(legacy)
        diet['min_content_length'] = None
    recipe['diet'] = diet
    return recipe


def _reach_from(raw: dict | None) -> NetworkReachConfig:
    raw = raw or {}
    return NetworkReachConfig(
        enabled=bool(raw.get('enabled', False)),
        max_degrees=raw.get('max_degrees'),
        include_self=bool(raw.get('include_self', True)),
        include_unknown=bool(raw.get('include_unknown', False)),
    )


def _modifier_from(raw: dict) -> Modifier:
    return Modifier(
        type=str(raw.get('type') or ''),
        decay_minutes=raw.get('decay_minutes'),
        bonus_score=raw.get('bonus_score'),
        percentile_threshold=raw.get('percentile_threshold'),
        similarity_threshold=raw.get('similarity_threshold'),
        max_per_cluster=raw.get('max_per_cluster'),
        cluster_strategy=raw.get('cluster_strategy'),
        diversity_dimensions=raw.get('diversity_dimensions'),
        sentiment_boost=raw.get('sentiment_boost'),
        time_window_hours=raw.get('time_window_hours'),
        growth_threshold=raw.get('growth_threshold'),
    )


def _strength(value) -> float:
    try:
        number = float(value if value is not None else 1.0)
    except (TypeError, ValueError):
        return 1.0
    return number if math.isfinite(number) else 1.0


def recipe_from_dict(data: dict[str, Any] | None) -> FeedRecipe:
    data = migrate_recipe(data or {})
    meta_raw = data.get('meta') or {}
    pantry_raw = data.get('pantry') or {}
    diet_raw = data.get('diet') or {}
    hard_raw = diet_raw.get('hard_filters') or {}
    kitchen_raw = data.get('kitchen') or {}
    recipe = FeedRecipe(
        id=str(data.get('id') or ''),
        meta=RecipeMeta(
            name=str(meta_raw.get('name') or 'Untitled Recipe'),
            icon=str(meta_raw.get('icon') or 'PIZZA'),
            author=str(meta_raw.get('author') or ''),
            version=int(meta_raw.get('version') or 1),
        ),
        pantry=PantryConfig(
            scope=str(pantry_raw.get('scope') or 'home'),
            list_id=pantry_raw.get('list_id'),
            hashtags_include=normalize_hashtags(
                pantry_raw.get('hashtags_include')),
            hashtags_exclude=normalize_hashtags(
                pantry_raw.get('hashtags_exclude')),
            fetch_strategy=str(pantry_raw.get('fetch_strategy') or 'mix'),
            time_window_hours=window_hours(
                pantry_raw.get('time_window_hours')),
            network_reach=_reach_from(pantry_raw.get('network_reach')),
        ),
        diet=DietConfig(
            hard_filters=HardFilters(
                must_have_media=bool(hard_raw.get('must_have_media')),
                must_have_alt_text=bool(hard_raw.get('must_have_alt_text')),
                no_sensitive_media=bool(hard_raw.get('no_sensitive_media')),
                min_content_length=int(hard_raw.get('min_content_length') or 0),
                positive_only=bool(hard_raw.get('positive_only')),
            ),
            keyword_blocklist=[
                str(word).strip().lower()
                for word in (diet_raw.get('keyword_blocklist') or ())
                if str(word).strip()
            ],
            min_content_length=diet_raw.get('min_content_length'),
        ),
        kitchen=KitchenConfig(
            base_sort=str(kitchen_raw.get('base_sort') or 'score'),
            modifiers=[
                _modifier_from(item)
                for item in (kitchen_raw.get('modifiers') or ())
                if isinstance(item, dict)
            ],
            active_focus_keywords=kitchen_raw.get('active_focus_keywords'),
            active_focus_weights=kitchen_raw.get('active_focus_weights'),
            focus_decay=float(kitchen_raw.get('focus_decay')
                              if kitchen_raw.get('focus_decay') is not None
                              else 1.0),
            active_focus_strength=_strength(
                kitchen_raw.get('active_focus_strength')),
            enable_fuzzy_matching=bool(
                kitchen_raw.get('enable_fuzzy_matching', True)),
            active_focus_hashtags=(
                normalize_hashtags(kitchen_raw.get('active_focus_hashtags'))
                if kitchen_raw.get('active_focus_hashtags') is not None
                else None),
        ),
    )
    return recipe


def recipe_to_dict(recipe: FeedRecipe) -> dict[str, Any]:
    payload = asdict(recipe)
    # Drop cleared legacy null unless present for round-trip clarity.
    if payload['diet'].get('min_content_length') is None:
        payload['diet'].pop('min_content_length', None)
    return payload


def validate_for_save(recipe: FeedRecipe) -> FeedRecipe:
    """Storage validateRecipe: require id; empty name → Untitled Recipe."""
    if not recipe.id:
        raise ValueError('recipe id is required')
    if not (recipe.meta.name or '').strip():
        recipe.meta.name = 'Untitled Recipe'
    return recipe


def _check_caps(data: dict[str, Any]) -> None:
    """Reject a cap that is not a whole number of 1 or more, with a message
    the reader can act on (the engine itself reads such a value as 1)."""
    for mod in (data.get('kitchen') or {}).get('modifiers') or ():
        if not isinstance(mod, dict) or mod.get('type') not in (
                'similarity_cluster', 'diversity'):
            continue
        value = mod.get('max_per_cluster')
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) \
                or value < 1:
            raise ValueError(
                'the "%s" modifier needs max_per_cluster to be a whole '
                'number of 1 or more' % mod['type'])


def _check_percentiles(data: dict[str, Any]) -> None:
    """Reject a heat percent that is not a number from 0 to 100."""
    for mod in (data.get('kitchen') or {}).get('modifiers') or ():
        if not isinstance(mod, dict) or mod.get('type') != 'heat':
            continue
        value = mod.get('percentile_threshold')
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value) or not 0 <= value <= 100:
            raise ValueError('the "heat" modifier needs percentile_threshold '
                             'to be a number from 0 to 100')


def plain_text(value: Any, limit: int = 200) -> str:
    """*value* as one line of plain text for a name shown to the reader: no
    control or formatting characters, whitespace squashed, at most *limit*
    characters (an imported recipe is text from a stranger)."""
    text = ''.join(' ' if char.isspace() else char for char in str(value or '')
                   if char.isspace() or unicodedata.category(char)[0] != 'C')
    return ' '.join(text.split())[:limit]


def _check_window(data: dict[str, Any]) -> None:
    """Reject a time window that is neither absent nor a whole number of
    1 to 12 hours, with a message the reader can act on (the engine
    itself reads such a value as no window)."""
    value = (data.get('pantry') or {}).get('time_window_hours')
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) \
            or not 1 <= value <= 12:
        raise ValueError(
            'the pantry time window needs a whole number of hours from '
            '1 to 12, or none')


def validate_for_import(data: dict[str, Any]) -> FeedRecipe:
    """Import activity: meta required; empty id → new UUID."""
    if not isinstance(data, dict) or data.get('meta') is None:
        raise ValueError('recipe meta is required')
    for section in ('meta', 'pantry', 'diet', 'kitchen'):
        if section in data and not isinstance(data[section], dict):
            raise ValueError('recipe %s must be an object' % section)
    try:
        return _import_checked(data)
    except (AttributeError, TypeError, KeyError, OverflowError) as error:
        # A value of the wrong type (a number for a list, infinity for a
        # count) is a bad recipe, not a crash.
        raise ValueError('the recipe has a value of the wrong type') \
            from error


def _import_checked(data: dict[str, Any]) -> FeedRecipe:
    _check_caps(data)
    _check_percentiles(data)
    _check_window(data)
    recipe = recipe_from_dict(data)
    recipe.meta.author = plain_text(recipe.meta.author)
    recipe.meta.name = plain_text(recipe.meta.name)
    if not recipe.id:
        recipe.id = str(uuid.uuid4())
    if not (recipe.meta.name or '').strip():
        recipe.meta.name = 'Untitled Recipe'
    return recipe


# Modifiers active without further NLP gap work in v1.
ACTIVE_MODIFIER_TYPES = frozenset({
    'freshness', 'heat', 'diversity', 'trending', 'sentiment_boost',
    'similarity_cluster',
})
# Still inert: connection (no synonyms / embeddings). Similarity grouping
# and the focus (relevance) sort run since engine revision 3.
INERT_WITHOUT_GAP = frozenset({
    'connection',
})
