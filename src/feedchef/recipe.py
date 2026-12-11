# SPDX-License-Identifier: GPL-3.0-or-later
"""FeedRecipe model — JSON field names match mashdon ``@SerializedName``.

Behaviour SoT: mashdon ``FeedRecipe.java`` (master @ 23277cd). Fields the
Java engine ignores are still stored so round-trips stay lossless.
"""

from __future__ import annotations

import copy
import math
import re
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field, fields
from typing import Any

from .recipeschema import check_schema, is_number, is_whole


def _norm_tag(tag: str) -> str:
    text = (tag or '').strip()
    if text.startswith('#'):
        text = text[1:]
    return text.lower()


def normalize_hashtags(tags: list[str] | None) -> list[str]:
    # '.' and '..' are not hashtags and cannot be a path segment.
    return [_norm_tag(tag) for tag in (tags or ())
            if _norm_tag(tag) not in ('', '.', '..')]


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
    return value if is_whole(value) and 1 <= value <= 12 else None


# The "Minimum Buzz" slider stores an absolute heat threshold in
# ``growth_threshold``. On the builder's 10-100 buzz scale, setting *s*
# stores ``1 + 0.04 x s`` (1.4 to 5.0): two fresh authors make a tag of
# heat ≈ 2, a busy one ≥ 4, and the local noise gate admits nothing
# under 1.0. Recipes saved before that held the old slider value
# (0.10-1.00); the stored number is immutable — the old scale is
# coerced to heat units by ``buzz_threshold`` only when it is READ
# (the kitchen's threshold and the builder's row), on the same line
# (``v x 4 + 1``), so a saved recipe keeps its data, its hash and the
# slider position it was written at, and a real edit writes new units.
BUZZ_LOW = 1.4
_BUZZ_STEP = 0.04


def buzz_threshold(value) -> float | Any:
    """A stored ``growth_threshold`` as it cooks: a value of the old
    slider scale (0 < v <= 1.0) is coerced to ``v x 4 + 1`` heat units;
    0, unset, non-finite and values already on the heat scale are kept
    as they are (the kitchen reads a value at or under 0 as its own
    default). Never raises; the stored value itself is not rewritten."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return value
    if not math.isfinite(number) or not 0 < number <= 1.0:
        return value
    return round(number * 4.0 + 1.0, 2)


# The Connections slider stores 0–100 (schema allows ±1e6). Read as
# extra reactions inside the engagement log: 25 stored points are one
# reaction, so the default 50 is 2. The stored field is not rewritten.
CONNECTION_SCALE = 25.0


def connection_points(stored, cap: float = 1_000_000.0):
    """Stored ``bonus_score`` as extra reactions, or None when it does
    not count (missing, not a number, not finite, zero or negative).
    A bool is not a number here. The value is capped, then divided by
    ``CONNECTION_SCALE`` (50 → 2)."""
    if isinstance(stored, bool):
        return None
    try:
        number = float(stored)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    if not math.isfinite(cap) or cap <= 0:
        cap = 1_000_000.0
    return min(number, cap) / CONNECTION_SCALE


def buzz_from_setting(setting) -> float:
    """A buzz slider setting (10-100) as the ``growth_threshold`` to
    store: heat units from ``BUZZ_LOW`` to 5.0, on the two-decimal grid
    the migration lands on."""
    setting = max(10, min(100, int(round(setting))))
    return round(BUZZ_LOW + (setting - 10) * _BUZZ_STEP, 2)


def buzz_setting(threshold) -> int:
    """A stored ``growth_threshold`` as the buzz slider setting to show
    (10-100), the inverse of ``buzz_from_setting``; an unset threshold
    shows the slider's own default position."""
    try:
        number = float(threshold)
    except (TypeError, ValueError, OverflowError):
        number = BUZZ_DEFAULT
    if not math.isfinite(number) or number <= 0:
        number = BUZZ_DEFAULT
    return max(10, min(100, int(round((number - BUZZ_LOW) / _BUZZ_STEP)
                                + 10)))


# The unset threshold cooks at the slider's own default position (buzz
# 30): the modifier's presence is the on/off, so missing, None and 0 are
# "the default", not "off" and not the old inert 0.3.
DEFAULT_BUZZ = 30
BUZZ_DEFAULT = buzz_from_setting(DEFAULT_BUZZ)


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


def uses_connection(recipe: FeedRecipe) -> bool:
    """Whether the recipe has a "Connections" modifier (the flat bonus for
    people the viewer follows), which reads the follow list."""
    return any(mod.type == 'connection' for mod in recipe.kitchen.modifiers)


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


def _flag(value, default: bool) -> bool:
    """A stored flag: None (absent or written as null) is the default."""
    return default if value is None else bool(value)


def _reach_from(raw: dict | None) -> NetworkReachConfig:
    raw = raw or {}
    return NetworkReachConfig(
        enabled=bool(raw.get('enabled', False)),
        max_degrees=raw.get('max_degrees'),
        include_self=_flag(raw.get('include_self'), True),
        include_unknown=bool(raw.get('include_unknown', False)),
    )


def _modifier_from(raw: dict) -> Modifier:
    values = {item.name: raw.get(item.name) for item in fields(Modifier)}
    values['type'] = str(values['type'] or '')
    # Stored values load as they are: the old slider scale (0.1-1.0) is
    # coerced to heat units at READ time (kitchen, builder), never on
    # load or save, so an unchanged recipe keeps its data and its hash.
    return Modifier(**values)


def _finite_float(value, default: float) -> float:
    """*value* as a finite float, or *default*: a stored value of the
    wrong kind, non-finite, or too large to float reads as the default
    instead of raising out of a lenient load."""
    try:
        number = float(value if value is not None else default)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _strength(value) -> float:
    return _finite_float(value, 1.0)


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
            focus_decay=_finite_float(kitchen_raw.get('focus_decay'), 1.0),
            active_focus_strength=_strength(
                kitchen_raw.get('active_focus_strength')),
            enable_fuzzy_matching=_flag(
                kitchen_raw.get('enable_fuzzy_matching'), True),
            active_focus_hashtags=(
                normalize_hashtags(kitchen_raw.get('active_focus_hashtags'))
                if kitchen_raw.get('active_focus_hashtags') is not None
                else None),
        ),
    )
    return recipe


def recipe_to_dict(recipe: FeedRecipe) -> dict[str, Any]:
    payload = asdict(recipe)
    # Stored values are serialized as they are (no write-path migration:
    # merely opening and saving an old recipe must not change its data or
    # its hash); the old slider scale is coerced to heat units at READ
    # time, in ``kitchen.trending_factor`` and the builder's row.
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


def _modifiers(data: dict[str, Any], *types: str):
    """The modifiers of imported *data* that are objects of one of *types*."""
    for mod in (data.get('kitchen') or {}).get('modifiers') or ():
        if isinstance(mod, dict) and mod.get('type') in types:
            yield mod


def _check_caps(data: dict[str, Any]) -> None:
    """Reject a cap that is not a whole number of 1 or more, with a message
    the reader can act on (the engine itself reads such a value as 1)."""
    for mod in _modifiers(data, 'similarity_cluster', 'diversity'):
        value = mod.get('max_per_cluster')
        if value is None:
            continue
        if not is_whole(value) or value < 1:
            raise ValueError(
                'the "%s" modifier needs max_per_cluster to be a whole '
                'number of 1 or more' % mod['type'])


def _check_percentiles(data: dict[str, Any]) -> None:
    """Reject a heat percent that is not a number from 0 to 100."""
    for mod in _modifiers(data, 'heat'):
        value = mod.get('percentile_threshold')
        if value is None:
            continue
        if not is_number(value) or not math.isfinite(value) \
                or not 0 <= value <= 100:
            raise ValueError('the "heat" modifier needs percentile_threshold '
                             'to be a number from 0 to 100')


_LIST_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')


def _check_list_id(data: dict[str, Any]) -> None:
    """Reject a pantry list id that could change the request path (an
    imported recipe is text from a stranger). Not decimal-only: some
    servers use ULIDs."""
    value = (data.get('pantry') or {}).get('list_id')
    if value is None:
        return
    if not isinstance(value, str) or not _LIST_ID.fullmatch(value):
        raise ValueError(
            'the pantry list id may hold only letters, digits, - and _, '
            'up to 64 characters')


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
    if not is_whole(value) or not 1 <= value <= 12:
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
    check_schema(data)
    _check_caps(data)
    _check_percentiles(data)
    _check_window(data)
    _check_list_id(data)
    recipe = recipe_from_dict(data)
    recipe.meta.author = plain_text(recipe.meta.author)
    recipe.meta.name = plain_text(recipe.meta.name)
    if not recipe.id:
        recipe.id = str(uuid.uuid4())
    if not (recipe.meta.name or '').strip():
        recipe.meta.name = 'Untitled Recipe'
    return recipe
