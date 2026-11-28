#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The private post cache: one account's list, one recipe's fingerprint,
six hours of life, and no trace after the login is removed. Needs no
display."""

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

failures = []


def check(name, condition):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s' % name)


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

if failures:
    print('%d failed' % len(failures))
    sys.exit(1)
print('ok - post cache')
