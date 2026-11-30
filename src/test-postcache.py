#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The private post cache: one account's list, one recipe's fingerprint,
six hours of life, and no trace after the login is removed. Version 2
candidate state (the newest scope id and the hidden candidates) and a
version 1 snapshot that is still read. Needs no display."""

import os
import stat
import sys
import tempfile

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

_TMP = tempfile.mkdtemp(prefix='babble-postcache-')
os.environ['XDG_CACHE_HOME'] = os.path.join(_TMP, 'cache')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from src import postcache  # noqa: E402
from src.testkit.feedchefkit import check, failures  # noqa: E402

root = os.path.join(_TMP, 'posts')
postcache.set_root(root)
account = 'https://example.org#42'
recipe = 'recipe-1'
other = 'recipe-2'
fp = postcache.fingerprint({'kitchen': {'base_sort': 'score'}})
changed = postcache.fingerprint({'kitchen': {'base_sort': 'chronological'}})
state = {'cursor': '999', 'has_more': True,
         'scores': [['1', 2.5, None]], 'shown': ['1']}
posts = [{'id': '1', 'content': '<p>hello</p>'}]

check('a missing snapshot is a miss', postcache.load(account, recipe, fp)
      is None)
path = postcache.save(account, recipe, fp,
                      {'posts': posts, 'source': state})
found = postcache.load(account, recipe, fp)
check('a saved list comes back with its cook state',
      found is not None and found['posts'] == posts
      and found['source'] == state)
check('files are private, and so is their directory',
      stat.S_IMODE(os.stat(path).st_mode) == 0o600
      and stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) == 0o700)
check('the same list under another account is a miss',
      postcache.load('https://example.org#43', recipe, fp) is None)
check('an edited recipe is a miss', postcache.load(account, recipe, changed)
      is None)
check('a different recipe is a miss', postcache.load(account, other, fp)
      is None)

saved_at = found['saved_at']
check('a fresh snapshot survives almost six hours',
      postcache.load(account, recipe, fp,
                     now=saved_at + postcache.TTL_SECONDS - 1) is not None)
check('after six hours it expires and is removed',
      postcache.load(account, recipe, fp,
                     now=saved_at + postcache.TTL_SECONDS + 1) is None
      and not os.path.exists(path))

postcache.save(account, recipe, fp, {'posts': posts})
postcache.save(account, other, fp, {'posts': posts})
check('a login keeps its two recipe snapshots apart',
      len([name for name in os.listdir(postcache.account_dir(account))
           if name.endswith('.json')]) == 2)
postcache.forget(account, recipe)
check('one recipe can be forgotten',
      postcache.load(account, recipe, fp) is None
      and postcache.load(account, other, fp) is not None)
postcache.save(account, 'odd/id:with chars', fp, {'posts': posts})
postcache.forget_account(account)
check('removing the login removes every snapshot',
      not os.path.exists(postcache.account_dir(account)))

# --- hardening: damaged, empty, oversize, concurrent, private, pruned -----

import json  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

path = postcache.save(account, recipe, fp, {'posts': posts, 'source': state})
with open(path, 'w', encoding='utf-8') as handle:
    handle.write('{"version": 1, "fingerprint": "' + fp + '", "posts": [')
check('a truncated file is a miss', postcache.load(account, recipe, fp)
      is None)
with open(path, 'w', encoding='utf-8') as handle:
    handle.write('not json at all')
check('a file that is not JSON is a miss', postcache.load(account, recipe,
                                                          fp) is None)
for label, body in (
        ('a list that is not a snapshot', [1, 2]),
        ('posts that are not dicts', {'version': 1, 'fingerprint': fp,
                                      'saved_at': time.time(),
                                      'posts': ['x']}),
        ('posts with no id', {'version': 1, 'fingerprint': fp,
                              'saved_at': time.time(),
                              'posts': [{'content': 'x'}]}),
        ('a source that is not an object', {'version': 1, 'fingerprint': fp,
                                            'saved_at': time.time(),
                                            'posts': posts,
                                            'source': 'oops'}),
        ('an empty list', {'version': 1, 'fingerprint': fp,
                           'saved_at': time.time(), 'posts': []})):
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(body, handle)
    check('valid JSON that is %s is a miss' % label,
          postcache.load(account, recipe, fp) is None)

check('an empty list is not saved',
      postcache.save(account, recipe, fp, {'posts': []}) is None)
postcache.save(account, recipe, fp, {'posts': posts})
check('an empty list forgets what was there',
      postcache.save(account, recipe, fp, {'posts': []}) is None
      and postcache.load(account, recipe, fp) is None)
many = [{'id': str(n)} for n in range(postcache.MAX_POSTS + 1)]
postcache.save(account, recipe, fp, {'posts': posts})
check('a list past the cap is forgotten, not truncated',
      postcache.save(account, recipe, fp, {'posts': many}) is None
      and postcache.load(account, recipe, fp) is None)
exact = many[:postcache.MAX_POSTS]
postcache.save(account, recipe, fp, {'posts': exact})
check('a list at the cap is kept whole',
      len(postcache.load(account, recipe, fp)['posts'])
      == postcache.MAX_POSTS)

# The age of a restored list survives a save.
postcache.save(account, recipe, fp, {'posts': posts}, saved_at=12345.0)
check('a save can keep the age of the list it restores',
      postcache.load(account, recipe, fp, now=12346.0)['saved_at']
      == 12345.0)

# Two saves at once leave one valid file and no temporary.
postcache.forget_account(account)
errors = []


def writer(number):
    try:
        for _ in range(20):
            postcache.save(account, recipe, fp,
                           {'posts': [{'id': str(number)}] * 50,
                            'source': {'n': number}})
    except Exception as error:
        errors.append(error)


threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
names = os.listdir(postcache.account_dir(account))
found = postcache.load(account, recipe, fp)
check('concurrent saves leave one valid file and no temporary',
      not errors and names == [os.path.basename(
          postcache._path(account, recipe))]
      and found is not None and len(found['posts']) == 50
      and len({p['id'] for p in found['posts']}) == 1)

# Modes: the root and the account folder are private, and stay so.
postcache.forget_all()
os.makedirs(root, mode=0o755)
path = postcache.save(account, recipe, fp, {'posts': posts})
check('the cache root and the account folder are 0700 (a loose root is '
      'tightened)',
      stat.S_IMODE(os.stat(root).st_mode) == 0o700
      and stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) == 0o700
      and stat.S_IMODE(os.stat(path).st_mode) == 0o600)

# A failed write leaves no temporary behind.
real_replace = os.replace


def broken_replace(*_args):
    raise OSError('disk full')


os.replace = broken_replace
try:
    try:
        postcache.save(account, other, fp, {'posts': posts})
        failed = False
    except OSError:
        failed = True
finally:
    os.replace = real_replace
check('a write that fails raises and leaves no temporary file',
      failed and not [n for n in os.listdir(postcache.account_dir(account))
                      if n.endswith('.tmp')])

# Pruning: files older than the TTL go, fresh ones stay.
old = postcache.save(account, other, fp, {'posts': posts})
stale = time.time() - postcache.TTL_SECONDS - 60
os.utime(old, (stale, stale))
postcache.save(account, recipe, fp, {'posts': posts})
check('saving prunes the account files older than six hours',
      not os.path.exists(old)
      and os.path.exists(postcache._path(account, recipe)))
other_account = 'https://example.org#99'
mine = postcache.save(other_account, recipe, fp, {'posts': posts})
os.utime(mine, (stale, stale))
postcache.prune_expired(other_account)
check('prune_expired removes an expired file of the account', not
      os.path.exists(mine))

# forget_all removes every account, and moves the epoch.
postcache.save(account, recipe, fp, {'posts': posts})
postcache.save(other_account, recipe, fp, {'posts': posts})
before = postcache.epoch(account, recipe)
postcache.forget_all()
check('forget_all removes every account and moves the epoch',
      not os.path.exists(root)
      and postcache.epoch(account, recipe) != before)
before = postcache.epoch(account, recipe)
postcache.forget(account, other)
postcache.forget_account(other_account)
check('another recipe, or another account, does not move the epoch',
      postcache.epoch(account, recipe) == before)
postcache.forget(account, recipe)
check('forgetting the recipe moves its epoch',
      postcache.epoch(account, recipe) != before)

# A write in flight does not outlive a forget: the forget happens while the
# worker is between building the text and finishing the write, and the
# file the write then lands is removed again (a cleared folder is not
# kept, nor made again).
real_write = postcache.privatefiles.atomic_write_text
race_account = 'https://example.org#7'


def raced(forget_call):
    def write(path, text):
        forget_call()
        # The write still lands, as if it had been past the check.
        postcache.privatefiles.private_dir(os.path.dirname(path), root)
        real_write(path, text)
    return write


for label, forget_call in (
        ('forget_all', postcache.forget_all),
        ('forget_account', lambda: postcache.forget_account(race_account)),
        ('forget', lambda: postcache.forget(race_account, recipe))):
    postcache.privatefiles.atomic_write_text = raced(forget_call)
    try:
        started = postcache.epoch(race_account, recipe)
        done = postcache.save(race_account, recipe, fp, {'posts': posts},
                              epoch=started)
    finally:
        postcache.privatefiles.atomic_write_text = real_write
    check('a write in flight does not survive %s' % label,
          done is None and not os.path.exists(
              postcache._path(race_account, recipe)))

# The forget of something else does not touch a write in flight.
for label, forget_call in (
        ('another recipe', lambda: postcache.forget(race_account, other)),
        ('an empty save of another recipe', lambda: postcache.save(
            race_account, other, fp, {'posts': []})),
        ('another account', lambda: postcache.forget_account(account))):
    postcache.privatefiles.atomic_write_text = raced(forget_call)
    try:
        started = postcache.epoch(race_account, recipe)
        done = postcache.save(race_account, recipe, fp, {'posts': posts},
                              epoch=started)
    finally:
        postcache.privatefiles.atomic_write_text = real_write
    check('a write in flight survives the forget of %s' % label,
          done is not None and os.path.exists(
              postcache._path(race_account, recipe)))
    postcache.forget_all()

# A write asked before a forget does not even make the folder again.
started = postcache.epoch(race_account, recipe)
postcache.forget_all()
check('a write asked before forget_all is skipped, and makes no folder',
      postcache.save(race_account, recipe, fp, {'posts': posts},
                     epoch=started) is None
      and not os.path.exists(root))
check('a write asked now is done', postcache.save(
    race_account, recipe, fp, {'posts': posts},
    epoch=postcache.epoch(race_account, recipe)) is not None)
postcache.forget_all()

# A rename keeps the fingerprint; any other edit does not.
body = {'meta': {'name': 'A'}, 'kitchen': {'base_sort': 'score'}}
renamed = {'meta': {'name': 'B'}, 'kitchen': {'base_sort': 'score'}}
check('the fingerprint is of what the page passes: a recipe without its '
      'meta is the same recipe renamed',
      postcache.fingerprint({k: v for k, v in body.items() if k != 'meta'})
      == postcache.fingerprint({k: v for k, v in renamed.items()
                                if k != 'meta'}))

# --- version 2: the visible posts once, candidate state beside them, and ---
#     a version 1 snapshot still read --------------------------------------

version_account = 'https://example.org#21'
v2_source = {
    'cursor': '10', 'has_more': True, 'newest_scope_id': '4242',
    'hidden_candidates': [
        {'status': {'id': '9', 'content': '<p>hidden</p>'},
         'origins': ['hashtag', 'scope']}]}


def write_raw(recipe_id, body):
    """Write *body* as the snapshot file, the way an older build did."""
    path = postcache._path(version_account, recipe_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(body, handle)
    return path


version_path = postcache.save(version_account, 'current', fp,
                              {'posts': posts, 'source': v2_source})
with open(version_path, encoding='utf-8') as handle:
    written = json.load(handle)
check('a new snapshot is written as version 2',
      postcache.VERSION == 2 and written['version'] == 2)
loaded = postcache.load(version_account, 'current', fp)
check('version 2 reads back the hidden candidates and the high-water mark '
      'beside the visible posts',
      loaded is not None and loaded['version'] == 2
      and loaded['source'] == v2_source
      and [post['id'] for post in loaded['posts']] == ['1'])
check('the visible posts are stored once, with the hidden candidates beside '
      'them, not repeated in both',
      [post['id'] for post in written['posts']] == ['1']
      and [entry['status']['id']
           for entry in written['source']['hidden_candidates']] == ['9'])
plain = postcache.save(version_account, 'plain', fp,
                       {'posts': posts, 'source': state})
check('a version 2 snapshot with no candidate state keeps its source as it '
      'was', postcache.load(version_account, 'plain', fp)['source'] == state)

# A version 1 snapshot, written before recomposition, still loads as 1.
legacy_source = {'cursor': '7', 'has_more': True, 'scores': []}
write_raw('legacy', {'version': 1, 'fingerprint': fp,
                     'saved_at': time.time(), 'posts': posts,
                     'source': legacy_source})
legacy = postcache.load(version_account, 'legacy', fp)
check('a version 1 snapshot still loads, marked 1, with its posts and paging '
      'state', legacy is not None and legacy['version'] == 1
      and legacy['posts'] == posts and legacy['source'] == legacy_source)
write_raw('legacy-bare', {'version': 1, 'fingerprint': fp,
                          'saved_at': time.time(), 'posts': posts})
check('a version 1 snapshot with no source at all still loads',
      postcache.load(version_account, 'legacy-bare', fp) is not None)
stale_legacy = write_raw(
    'legacy-stale',
    {'version': 1, 'fingerprint': fp,
     'saved_at': time.time() - postcache.TTL_SECONDS - 60,
     'posts': posts, 'source': legacy_source})
check('a version 1 snapshot expires like any other',
      postcache.load(version_account, 'legacy-stale', fp) is None
      and not os.path.exists(stale_legacy))
postcache.save(version_account, 'legacy', fp,
               {'posts': legacy['posts'], 'source': legacy['source']},
               saved_at=legacy['saved_at'])
upgraded_path = postcache._path(version_account, 'legacy')
with open(upgraded_path, encoding='utf-8') as handle:
    upgraded = json.load(handle)
check('the first save after a version 1 hit writes version 2, keeping the '
      'age of the list it restores',
      upgraded['version'] == 2 and upgraded['posts'] == legacy['posts']
      and upgraded['saved_at'] == legacy['saved_at']
      and postcache.load(version_account, 'legacy', fp)['version'] == 2)

# A version this build does not know is a miss; True == 1 is not version 1.
for label, version in (('version 0', 0), ('version 3', 3),
                       ('a text version', '2'), ('a boolean version', True)):
    write_raw('bad-version', {'version': version, 'fingerprint': fp,
                              'saved_at': time.time(), 'posts': posts})
    check('a snapshot with %s is a miss' % label,
          postcache.load(version_account, 'bad-version', fp) is None)

# The high-water mark is a scalar id or nothing; a boolean or a float is not.
for label, value in (('a boolean', True), ('a false boolean', False),
                     ('a float', 1.5), ('an empty string', ''),
                     ('a list', ['4242']), ('an object', {'id': '4242'})):
    write_raw('bad-newest',
              {'version': 2, 'fingerprint': fp, 'saved_at': time.time(),
               'posts': posts,
               'source': {'cursor': '10', 'newest_scope_id': value}})
    check('a newest scope id that is %s is a cache miss' % label,
          postcache.load(version_account, 'bad-newest', fp) is None)
for label, source in (
        ('no high-water mark', {'cursor': '10'}),
        ('an explicit null high-water mark',
         {'cursor': '10', 'newest_scope_id': None}),
        ('a text high-water mark',
         {'cursor': '10', 'newest_scope_id': '4242'}),
        ('a numeric high-water mark',
         {'cursor': '10', 'newest_scope_id': 4242})):
    write_raw('good-newest', {'version': 2, 'fingerprint': fp,
                              'saved_at': time.time(), 'posts': posts,
                              'source': source})
    check('a snapshot with %s reads back' % label,
          postcache.load(version_account, 'good-newest', fp) is not None)

# Hidden candidates are the shape CandidatePool takes, or the file is a miss.
entry = {'status': {'id': '9'}, 'origins': ['scope']}
for label, hidden in (
        ('not a list', {'id': '9'}),
        ('text', 'scope'),
        ('bare statuses with no entries', [{'id': '9'}]),
        ('an entry that is not an object', ['9']),
        ('an entry with no status', [{'origins': ['scope']}]),
        ('an entry with no origins', [{'status': {'id': '9'}}]),
        ('a status that is not an object',
         [{'status': '9', 'origins': ['scope']}]),
        ('a status with no id', [{'status': {}, 'origins': ['scope']}]),
        ('a status with an empty id',
         [{'status': {'id': ''}, 'origins': ['scope']}]),
        ('a status with a boolean id',
         [{'status': {'id': True}, 'origins': ['scope']}]),
        ('a status with a float id',
         [{'status': {'id': 1.5}, 'origins': ['scope']}]),
        ('origins that are not a list',
         [{'status': {'id': '9'}, 'origins': 'scope'}]),
        ('an origin that is not text',
         [{'status': {'id': '9'}, 'origins': [1]}]),
        ('an empty origin',
         [{'status': {'id': '9'}, 'origins': ['']}]),
        ('a good entry before a damaged one',
         [entry, {'status': {'id': '8'}, 'origins': 3}])):
    write_raw('bad-hidden',
              {'version': 2, 'fingerprint': fp, 'saved_at': time.time(),
               'posts': posts,
               'source': {'cursor': '2', 'hidden_candidates': hidden}})
    check('hidden candidates that are %s are a cache miss' % label,
          postcache.load(version_account, 'bad-hidden', fp) is None)
for label, source in (
        ('an empty hidden list', {'cursor': '2', 'hidden_candidates': []}),
        ('an explicit null hidden list',
         {'cursor': '2', 'hidden_candidates': None}),
        ('a numeric status id and no origins',
         {'cursor': '2',
          'hidden_candidates': [{'status': {'id': 9}, 'origins': []}]}),
        ('extra entry members and a boost wrapper',
         {'cursor': '2',
          'hidden_candidates': [{'status': {'id': '9002',
                                            'reblog': {'id': '500'}},
                                 'origins': ['focus'],
                                 'note': 'ignored'}]})):
    write_raw('good-hidden', {'version': 2, 'fingerprint': fp,
                              'saved_at': time.time(), 'posts': posts,
                              'source': source})
    check('a snapshot with %s reads back' % label,
          postcache.load(version_account, 'good-hidden', fp) is not None)

# A save refuses candidate state this build would not read back, and the
# snapshot it had stays.
postcache.save(version_account, 'write-check', fp,
               {'posts': posts, 'source': {'cursor': '3'}})
for label, source in (
        ('a boolean high-water mark',
         {'cursor': '3', 'newest_scope_id': True}),
        ('a damaged hidden entry',
         {'cursor': '3',
          'hidden_candidates': [{'status': {}, 'origins': []}]})):
    try:
        postcache.save(version_account, 'write-check', fp,
                       {'posts': posts, 'source': source})
    except ValueError:
        refused = True
    else:
        refused = False
    check('a save of %s raises and leaves the good snapshot before it' % label,
          refused
          and postcache.load(version_account, 'write-check', fp) is not None)

# Expiry, forget and the epoch do not care which version a snapshot is.
stale_v2 = postcache.save(version_account, 'stale-v2', fp,
                          {'posts': posts, 'source': v2_source},
                          saved_at=time.time() - postcache.TTL_SECONDS - 60)
check('a version 2 snapshot past six hours is a miss and is removed',
      postcache.load(version_account, 'stale-v2', fp) is None
      and not os.path.exists(stale_v2))
postcache.save(version_account, 'epochs', fp,
               {'posts': posts, 'source': v2_source})
before = postcache.epoch(version_account, 'epochs')
postcache.forget(version_account, 'epochs')
check('a version 2 snapshot forgets and moves its epoch like any other',
      postcache.load(version_account, 'epochs', fp) is None
      and postcache.epoch(version_account, 'epochs') != before)
postcache.forget_account(version_account)

if failures:
    print('%d failed' % len(failures))
    sys.exit(1)
print('ok - post cache')
