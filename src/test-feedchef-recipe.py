#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef recipe model, golden schema, migrate, share codec."""

import json
import math
import os
import sys
import tempfile

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))

from src.testkit.feedchefkit import check, failures
from src.feedchef.auditconst import recipe_hash
from src.feedchef.recipe import (
    BUZZ_DEFAULT, buzz_from_setting, buzz_setting, buzz_threshold,
    default_recipe, migrate_recipe, recipe_from_dict, recipe_to_dict,
    validate_for_import, validate_for_save,
)
from src.feedchef.sharecodec import (
    decode_recipe_b64, encode_recipe, is_feedchef_uri, parse_feedchef_uri,
    recipe_share_uri,
)
from src.feedchef import storage as storemod

golden_path = os.path.join(srcdir, 'golden', 'feed-recipe-schema.json')
with open(golden_path, encoding='utf-8') as handle:
    golden = json.load(handle)

recipe = recipe_from_dict(golden)
check('golden has id', bool(recipe.id))
check('golden pantry without a window reads as no window',
      recipe.pantry.time_window_hours is None)
check('golden round-trip keeps name',
      recipe_from_dict(recipe_to_dict(recipe)).meta.name
      == golden['meta']['name'])

legacy = {
    'id': 'legacy-1',
    'meta': {'name': 'Legacy'},
    'pantry': {'scope': 'home'},
    'diet': {'min_content_length': 12, 'hard_filters': {}},
    'kitchen': {'base_sort': 'score', 'modifiers': []},
}
migrated = migrate_recipe(legacy)
check('legacy min_content_length migrates',
      migrated['diet']['hard_filters']['min_content_length'] == 12)
check('legacy field cleared',
      migrated['diet']['min_content_length'] is None)


# --- Minimum Buzz: stored heat units, old slider values read-coerced -------
# The builder's 10-100 buzz scale stores heat units: setting s stores
# 1 + 0.04 x s (1.4 to 5.0). A recipe saved before that holds the old
# slider value 0.10-1.00; the stored number is never rewritten on load
# or save (the recipe's data and its hash stay stable) — the old scale
# is coerced to heat units only when READ, by v x 4 + 1 (0.3 -> 2.2,
# the buzz-30 position). 0, unset and values already on the new scale
# (above 1.0) are left alone.

def trending_recipe(value):
    return recipe_from_dict({'kitchen': {'modifiers': [
        {'type': 'trending', 'growth_threshold': value}]}})


check('stored growth_threshold values are immutable: an old 0.3 loads '
      'as 0.3 and round-trips the snapshot and its hash unchanged',
      trending_recipe(0.3).kitchen.modifiers[0].growth_threshold == 0.3
      and recipe_from_dict(recipe_to_dict(trending_recipe(0.3)))
      .kitchen.modifiers[0].growth_threshold == 0.3
      and recipe_hash(recipe_from_dict(recipe_to_dict(trending_recipe(0.3))))
      == recipe_hash(trending_recipe(0.3))
      and trending_recipe(2.2).kitchen.modifiers[0].growth_threshold == 2.2
      and trending_recipe(2.5).kitchen.modifiers[0].growth_threshold == 2.5)
check('the old slider scale is coerced only at READ: 0.3 cooks and shows '
      'as 2.2 (buzz 30), 0.1 as 1.4 (10), 1.0 as 5.0 (100), in order',
      [buzz_threshold(v) for v in (0.3, 0.1, 1.0)] == [2.2, 1.4, 5.0]
      and [buzz_setting(buzz_threshold(v)) for v in (0.3, 0.1, 1.0)]
      == [30, 10, 100]
      and buzz_threshold(buzz_threshold(0.3)) == buzz_threshold(0.3)
      and buzz_setting(2.2) == 30 and buzz_setting(2.6) == 40)
check('the (0, 1.0] convention: 0.3 reads 2.2, 1.0 reads 5.0, while 1.4 and '
      '2.2 are heat units as written; recipe_to_dict keeps what was stored',
      [buzz_threshold(v) for v in (0.3, 1.0, 1.4, 2.2)]
      == [2.2, 5.0, 1.4, 2.2]
      and [recipe_to_dict(trending_recipe(v))['kitchen']['modifiers'][0]
           ['growth_threshold'] for v in (0.3, 1.0, 1.4, 2.2)]
      == [0.3, 1.0, 1.4, 2.2])
check('zero, unset and bad growth_threshold values are left alone',
      [trending_recipe(v).kitchen.modifiers[0].growth_threshold
       for v in (0, None)] == [0, None]
      and math.isnan(trending_recipe(float('nan')).kitchen.modifiers[0]
                     .growth_threshold))
try:
    validate_for_import({'meta': {'name': 'Range'}, 'kitchen': {
        'modifiers': [{'type': 'trending', 'growth_threshold': 5.5}]}})
    check('a growth_threshold over the heat scale is refused', False)
except ValueError:
    check('a growth_threshold over the heat scale is refused', True)
check('the schema range is the new heat scale: 0 to 5',
      validate_for_import({'meta': {'name': 'Range'}, 'kitchen': {
          'modifiers': [{'type': 'trending', 'growth_threshold': 5.0}]}})
      .kitchen.modifiers[0].growth_threshold == 5.0)
check('the buzz helpers map the slider both ways, round-trip stable',
      [buzz_from_setting(v) for v in (10, 20, 30, 40, 100)]
      == [1.4, 1.8, 2.2, 2.6, 5.0]
      and [buzz_setting(v) for v in (1.4, 1.8, 2.2, 2.6, 5.0)]
      == [10, 20, 30, 40, 100]
      and all(buzz_setting(buzz_from_setting(v)) == v
              for v in range(10, 101)))
check('the unset threshold is the slider\'s default position, shared '
      'with the kitchen (2.2), and a recipe missing the key keeps it '
      'through a snapshot round-trip (hash equality)',
      buzz_setting(None) == 30 and buzz_from_setting(30) == 2.2
      and buzz_threshold(None) is None and BUZZ_DEFAULT == 2.2
      and recipe_hash(recipe_from_dict(recipe_to_dict(trending_recipe(
          None)))) == recipe_hash(trending_recipe(None))
      and trending_recipe(None).kitchen.modifiers[0].growth_threshold
      is None)

fresh = default_recipe()
check('default has diversity modifier',
      fresh.kitchen.modifiers
      and fresh.kitchen.modifiers[0].type == 'diversity')
check('default icon is PIZZA', fresh.meta.icon == 'PIZZA')

# The builder form and the preview are driven for real in test-feedchef-ui.py.

uri = recipe_share_uri(recipe)
check('share uri is babble feedchef', is_feedchef_uri(uri))
check('oauth uri is not feedchef',
      not is_feedchef_uri('babble://oauth/callback?code=1'))
parsed = parse_feedchef_uri(uri)
check('parse share uri', parsed is not None and parsed.id == recipe.id)

# NO_PADDING round-trip
blob = encode_recipe(recipe)
check('encoded has no padding', '=' not in blob)
check('decode without padding', decode_recipe_b64(blob).id == recipe.id)

try:
    validate_for_import({'pantry': {}})
    check('import without meta raises', False)
except ValueError:
    check('import without meta raises', True)

imported = validate_for_import({
    'meta': {'name': 'From Link'},
    'pantry': {'scope': 'home'},
    'diet': {'hard_filters': {}},
    'kitchen': {'modifiers': []},
})
check('import empty id gets uuid', bool(imported.id))


def import_with_list(list_id):
    return validate_for_import({
        'meta': {'name': 'L'}, 'pantry': {'scope': 'list', 'list_id': list_id},
        'diet': {}, 'kitchen': {'modifiers': []}})


for bad_id in ('../../bookmarks', 'a/b', 'x?y=1', '', '..', 'a' * 65, 12):
    try:
        import_with_list(bad_id)
        check('import refuses list_id %r' % (bad_id,), False)
    except ValueError:
        check('import refuses list_id %r' % (bad_id,), True)
check('import keeps a decimal and a ULID list_id',
      import_with_list('42').pantry.list_id == '42'
      and import_with_list('01H8XGJWBWBAQ4Z4Z4Z4Z4Z4Z4').pantry.list_id
      == '01H8XGJWBWBAQ4Z4Z4Z4Z4Z4Z4')
check('import accepts no list_id', imported.pantry.list_id is None)

try:
    validate_for_save(recipe_from_dict({
        'id': '', 'meta': {'name': 'x'}, 'pantry': {}, 'diet': {},
        'kitchen': {}}))
    check('save without id raises', False)
except ValueError:
    check('save without id raises', True)

with tempfile.TemporaryDirectory() as tmp:
    storemod.set_root(tmp)
    storage = storemod.FeedRecipeStorage('https://example.com#1')
    storage.save_recipe(fresh)
    loaded = storage.load_recipes()
    check('storage round-trip', len(loaded) == 1 and loaded[0].id == fresh.id)
    bad = os.path.join(tmp, storemod.privatefiles.safe_name('https://example.com#2')
                       + '.json')
    with open(bad, 'w', encoding='utf-8') as handle:
        handle.write('{not-json')
    other = storemod.FeedRecipeStorage('https://example.com#2')
    check('corrupt load is empty', other.load_recipes() == [])
    check('corrupt file still on disk', os.path.isfile(bad))

    storage.save_recipe(fresh)
    check('delete removes', storage.delete_recipe(fresh.id))
    check('delete missing is false', not storage.delete_recipe(fresh.id))

    # Isolation: two account_keys keep separate files.
    a = storemod.FeedRecipeStorage('https://example.com#alice')
    b = storemod.FeedRecipeStorage('https://example.com#bob')
    ra = default_recipe()
    ra.id = 'alice-only'
    ra.meta.name = 'Alice'
    rb = default_recipe()
    rb.id = 'bob-only'
    rb.meta.name = 'Bob'
    a.save_recipe(ra)
    b.save_recipe(rb)
    check('account A sees only Alice recipe',
          [item.id for item in a.load_recipes()] == ['alice-only'])
    check('account B sees only Bob recipe',
          [item.id for item in b.load_recipes()] == ['bob-only'])
    a.delete_recipe('alice-only')
    check('deleting A does not wipe B',
          [item.id for item in b.load_recipes()] == ['bob-only'])

# --- C1: the import schema ------------------------------------------------
import copy
import random

sys.path.insert(0, os.path.join(os.path.dirname(srcdir), 'bench'))
from feedchefaudit import fuzz
from src.feedchef import cluster as clustermod
from src.feedchef import recipeedit, recipeschema, templates


def base_dict():
    return recipe_to_dict(default_recipe('schema'))


def refused(mutate, label):
    data = base_dict()
    mutate(data)
    try:
        validate_for_import(data)
        check('import refuses ' + label, False)
    except ValueError:
        check('import refuses ' + label, True)


refused(lambda d: d['diet'].setdefault('hard_filters', {}).update(
    must_have_media='false'), "must_have_media='false'")
refused(lambda d: d['kitchen'].update(active_focus_keywords='cats'),
        'a scalar active_focus_keywords')
refused(lambda d: d['pantry'].update(network_reach={
    'enabled': True, 'max_degrees': 'x'}), "max_degrees='x'")
refused(lambda d: d['kitchen'].update(modifiers=[
    {'type': 'freshness', 'decay_minutes': 'soon'}]), 'a text decay')
refused(lambda d: d['kitchen'].update(modifiers=[
    {'type': 'sentiment_boost', 'sentiment_boost': float('nan')}]),
    'a NaN sentiment boost')
refused(lambda d: d['kitchen'].update(modifiers=[
    {'type': 'freshness', 'decay_minutes': True}]), 'a bool decay')
refused(lambda d: d['kitchen'].update(modifiers=[
    {'type': 'similarity_cluster', 'similarity_threshold': 3}]),
    'a similarity over 1')
refused(lambda d: d['kitchen'].update(modifiers=[
    {'type': 'diversity', 'diversity_dimensions': 'author'}]),
    'scalar diversity_dimensions')
refused(lambda d: d['kitchen'].update(modifiers='heat'), 'modifiers as text')
refused(lambda d: d['kitchen'].update(modifiers=['heat']),
        'a modifier that is not an object')
refused(lambda d: d['kitchen'].update(base_sort='random'), 'an unknown sort')
refused(lambda d: d['pantry'].update(scope='everywhere'),
        'an unknown scope')
refused(lambda d: d['diet'].update(keyword_blocklist=[1, 2]),
        'a blocklist of numbers')
refused(lambda d: d['kitchen'].update(focus_decay=float('inf')),
        'an infinite focus decay')
refused(lambda d: d['kitchen'].update(active_focus_weights=['a']),
        'text focus weights')
refused(lambda d: d['diet'].setdefault('hard_filters', {}).update(
    min_content_length=-3), 'a negative minimum length')
refused(lambda d: d['pantry'].update(network_reach={
    'enabled': 'yes'}), "enabled='yes'")
refused(lambda d: d['pantry'].update(network_reach='all'),
        'network_reach as text')

refused(lambda d: d['diet'].update(keyword_blocklist=[
    'word%d' % i for i in range(501)]),
    'a blocklist over the entry cap')
refused(lambda d: d['kitchen'].update(modifiers=[
    {'type': 'freshness'}] * 65), 'more modifiers than the cap')
refused(lambda d: d['pantry'].update(hashtags_include=['x' * 101]),
        'an over-long hashtag entry')
refused(lambda d: d.update(id='i' * 201), 'an over-long recipe id')
check('proof: recipes at the caps still import (the caps refuse '
      'excess, not ordinary recipes)',
      validate_for_import({**base_dict(), 'diet': {
          **base_dict()['diet'],
          'keyword_blocklist': ['w%d' % i for i in range(500)]}}) is not None
      and validate_for_import({**base_dict(), 'kitchen': {
          **base_dict()['kitchen'],
          'modifiers': [{'type': 'freshness'}] * 64}}) is not None)

check('schema enums follow the engine',
      recipeschema.SCOPES == recipeedit.SCOPES
      and recipeschema.SORTS == tuple(recipeedit.SORTS)
      and set(recipeschema.STRATEGIES)
      == set(clustermod.STRATEGIES) | set(clustermod._ALIASES))

# What the app itself makes still imports: the default recipe, every
# template, and the fuzz seeds' recipes (which also cook in the contract
# test), each through the dict form a share or an edit goes through.
makers = [('default', default_recipe('d'))]
for template_id in templates.TEMPLATE_IDS:
    makers.append((template_id, templates.new_recipe(
        template_id, topic='cats' if template_id == 'topic' else None)))
for seed in range(60):
    makers.append(('fuzz %d' % seed, fuzz.random_recipe(random.Random(seed))))
bad = []
for label, made in makers:
    try:
        validate_for_import(recipe_to_dict(made))
        validate_for_import(copy.deepcopy(recipe_to_dict(made)))
    except ValueError as error:
        bad.append('%s: %s' % (label, error))
check('every template, the default and the fuzz recipes import',
      not bad)
if bad:
    print('  ' + '; '.join(bad[:3]))

# --- C4: a corrupt file is never overwritten without its backup ----------
with tempfile.TemporaryDirectory() as tmp:
    storemod.set_root(tmp)
    store = storemod.FeedRecipeStorage('https://example.com#corrupt')
    path = storemod._path('https://example.com#corrupt')
    store.save_recipe(fresh)
    with open(path, 'wb') as handle:
        handle.write(b'{not-json')
    # The backup cannot be made (patched, not a read-only folder: a root
    # user writes anywhere).
    real_replace = os.replace

    def refuse(*_args):
        raise PermissionError(13, 'Permission denied')

    os.replace = refuse
    try:
        try:
            store.save_recipe(default_recipe('x'))
            check('a save without a backup raises', False)
        except OSError:
            check('a save without a backup raises', True)
        with open(path, 'rb') as handle:
            check('the corrupt file is untouched when it cannot be kept',
                  handle.read() == b'{not-json')
    finally:
        os.replace = real_replace
    store.save_recipe(default_recipe('y'))
    check('with the folder writable the file is kept as a backup',
          any('.corrupt-' in name for name in os.listdir(os.path.dirname(path))))

    # A read error is not corruption: the file stays, and a writer that
    # cannot read the file a second time does not write over it.
    good = storemod.FeedRecipeStorage('https://example.com#readerr')
    good.save_recipe(fresh)
    gpath = storemod._path('https://example.com#readerr')
    with open(gpath, 'rb') as handle:
        before_bytes = handle.read()

    def failing_reads(after):
        """A ``open`` for storage.py that raises on the read number
        *after* of the recipes file (1 = the first)."""
        count = [0]

        def fake(file, *args, **kwargs):
            if file == gpath and (not args or 'r' in args[0]):
                count[0] += 1
                if count[0] >= after:
                    raise OSError(5, 'Input/output error')
            return open(file, *args, **kwargs)
        return fake

    for after, label in ((1, 'the first read'), (2, 'the second read')):
        storemod.open = failing_reads(after)
        try:
            for name, act in (
                    ('a save', lambda: good.save_recipe(default_recipe('z'))),
                    ('an update', lambda: good.update_recipe(fresh)),
                    ('a delete', lambda: good.delete_recipe(fresh.id))):
                try:
                    act()
                    check('a read error on %s propagates from %s'
                          % (label, name), False)
                except OSError:
                    check('a read error on %s propagates from %s'
                          % (label, name), True)
        finally:
            del storemod.open
        with open(gpath, 'rb') as handle:
            check('the file is untouched after a read error on %s' % label,
                  handle.read() == before_bytes)
    check('no backup was made of a file that was only unreadable',
          not any(n.startswith(os.path.basename(gpath) + '.corrupt-')
                  for n in os.listdir(os.path.dirname(gpath))))
    check('the file still holds its recipe',
          [r.id for r in good.load_recipes()] == [fresh.id])

    # An item this version cannot read survives a save of another recipe.
    odd = storemod.FeedRecipeStorage('https://example.com#odd')
    opath = storemod._path('https://example.com#odd')
    strange = {'id': 'from-the-future', 'meta': 'not an object',
               'extra': [1, 2]}
    with open(opath, 'w', encoding='utf-8') as handle:
        json.dump([strange, 'junk'], handle)
    odd.save_recipe(default_recipe('mine'))
    with open(opath, encoding='utf-8') as handle:
        stored = json.load(handle)
    check('an unreadable item is written back unchanged by a save',
          stored[0] == strange and stored[1] == 'junk' and len(stored) == 3)
    odd.update_recipe(odd.load_recipes()[0])
    odd.delete_recipe(odd.load_recipes()[0].id)
    with open(opath, encoding='utf-8') as handle:
        check('and by an update and a delete of another recipe',
              json.load(handle) == [strange, 'junk'])
    check('deleting the unreadable one removes only it',
          odd.delete_recipe('from-the-future') is True
          and json.load(open(opath, encoding='utf-8')) == ['junk'])

    # --- C3: update_recipe never brings back a deleted recipe ------------
    store3 = storemod.FeedRecipeStorage('https://example.com#update')
    kept = default_recipe('kept')
    store3.save_recipe(kept)
    kept.meta.name = 'Renamed'
    check('update_recipe saves an existing recipe',
          store3.update_recipe(kept) is True
          and store3.get_recipe_by_id(kept.id).meta.name == 'Renamed')
    store3.delete_recipe(kept.id)
    check('update_recipe refuses a deleted recipe',
          store3.update_recipe(kept) is False)
    check('and the file still lacks it', store3.load_recipes() == [])

# --- C6: a link the decoder would refuse is never built (no segno needed) ---
from src.feedchef import sharecodec

compressible = default_recipe('Inflates')
compressible.diet.keyword_blocklist = ['a' * (sharecodec.MAX_INFLATED + 10)]
try:
    sharecodec.encode_recipe_compact(compressible)
    check('a recipe that inflates past MAX_INFLATED has no compact blob',
          False)
except ValueError:
    check('a recipe that inflates past MAX_INFLATED has no compact blob',
          True)
rng = random.Random(9)
longlink = default_recipe('Long link')
longlink.diet.keyword_blocklist = [
    ''.join(rng.choice('abcdefghijklmnopqrstuvwxyz') for _n in range(9))
    for _m in range(3000)]
try:
    sharecodec.recipe_share_uri(longlink)
    check('a link over MAX_LINK_CHARS is never built', False)
except ValueError:
    check('a link over MAX_LINK_CHARS is never built', True)
check('an ordinary recipe still has a link that reads back',
      sharecodec.parse_feedchef_uri(
          sharecodec.recipe_share_uri(default_recipe('ok'))) is not None)


sys.exit(1 if failures else 0)
