# SPDX-License-Identifier: GPL-3.0-or-later
"""Self-test cases for the verifier itself: records tampered where the
replay and the merge check used to look away. A duplicated post, another
account, params or recipe id, a chronological merge whose head rises, and a
run whose replays were all skipped must each be caught.

``selfcheck`` runs them; this module holds no runner and no state.
"""

import copy
import os

from feedchefaudit import evaluate as evalmod
from feedchefaudit import replay as replaymod
from feedchefaudit.collect import collect
from feedchefaudit.records import load
from feedchefaudit.selfcases import (_cli, _copy, _cook_recipe, _write,
                                     focus_recipe)
from src.feedchef.recipe import default_recipe


def _chronological_recipe():
    recipe = default_recipe('chrono')
    recipe.kitchen.base_sort = 'chronological'
    recipe.kitchen.modifiers = []
    return recipe


def _dated_page(folder):
    """A chronological page whose selected posts carry at least two
    different dates (so a reversed head is a change)."""
    for seed in range(200, 260):
        page = _cook_recipe(_chronological_recipe(), seed, 700 + seed,
                            folder)
        posts = {e['id']: e for e in page.record['posts']}
        order = page.record['outputs']['order']
        dates = {posts[sid]['facts']['created_c'] for sid in order}
        if len(order) >= 3 and len(dates) > 1:
            return page
    raise RuntimeError('no chronological page with distinct dates')


def _shown(order, head):
    def mutate(record):
        record['cook_id'] = 'peekcopy'
        record['page_index'] = 1001
        record['outcome'] = {'status': 'shown', 'error': ''}
        record['merge'] = {'window': 50, 'size': len(head),
                           'inserted': order[:1], 'head': list(head),
                           'order': 'chronological', 'keys': []}
    return mutate


def _difference(base, change):
    other = copy.deepcopy(base.record)
    change(other)
    return replaymod.first_difference(base.record, other)


def replay_cases(checks, base):
    """first_difference sees what the per-id projection used to hide."""
    checks('a record equals itself',
           replaymod.first_difference(base.record, base.record) is None)

    def duplicate(record):
        record['posts'].append(copy.deepcopy(record['posts'][0]))

    found = _difference(base, duplicate)
    checks('a duplicated post is a replay difference at the pantry (%s)'
           % (found,), found is not None and found[0] == 'pantry')

    def reorder(record):
        posts = record['posts']
        posts[0], posts[1] = posts[1], posts[0]

    found = _difference(base, reorder)
    checks('posts listed in another order are a difference (%s)'
           % (found,), found is not None and found[0] == 'pantry')

    def missing(record):
        record['posts'].pop(0)

    def extra(record):
        record['posts'].append({**copy.deepcopy(record['posts'][0]),
                                'id': '1'})

    for label, change, word in (('a duplicated post', duplicate,
                                 'times'),
                                ('a missing post', missing, 'missing'),
                                ('an extra post', extra, 'extra'),
                                ('a pure reorder', reorder, 'moved')):
        found = _difference(base, change)
        checks('%s is named (%s)' % (label, found and found[2]),
               found is not None and word in found[2])

    def merged(record):
        record['merge'] = {'window': 50}

    checks('a merge is not compared here (the UI writes it later)',
           _difference(base, merged) is None)
    # The real path: a log is replayed, never compared in memory.
    for label, change in (('a duplicated post', duplicate),
                          ('posts in another order', reorder)):
        result = replaymod.replay(_copy(base, change))
        checks('%s in the log is a replay mismatch (%s)'
               % (label, result.status), result.status == 'mismatch')

    def recipe_id(record):
        record['recipe']['id'] = 'other-recipe'

    result = replaymod.replay(_copy(base, recipe_id))
    checks('another recipe id is a replay mismatch (%s)' % result.status,
           result.status == 'mismatch')


def identity_cases(checks, base):
    """What a replay cannot catch (it is built from the record) is judged
    by evaluate: the account is the one the cook ran as, and the counts a
    page started from agree with the cap."""
    def account(record):
        record['account']['id'] += '1'

    tally = evalmod.evaluate_record(_copy(base, account))
    checks('another account than the cook ran as is a FAIL of the record '
           'rule (%s)' % ' '.join(tally.examples['record']),
           tally.violations['record'] == 1)

    person = evalmod._person(next(
        entry for entry in base.record['posts']
        if entry['id'] == base.record['outputs']['order'][0]))

    def counts(record):
        record['params']['author_counts_in'][person] = 7

    tally = evalmod.evaluate_record(_copy(base, counts))
    checks('counts a page started from that the cap contradicts are a '
           'FAIL of the cap rule', tally.verdict('cap') == 'FAIL')

    def instances(record):
        record['params'].pop('instance_counts_in', None)
        record['outputs'].pop('instance_counts_out', None)

    tally = evalmod.evaluate_record(_copy(base, instances))
    checks('a record of an older revision with no instance counts is '
           'still judged (%s)' % tally.overall(), tally.ok())


def merge_cases(checks, folder):
    """A chronological merge whose head is not newest first is a FAIL."""
    page = _dated_page(folder)
    order = page.record['outputs']['order']
    good = _copy(page, _shown(order, order))
    tally = evalmod.evaluate_record(good)
    checks('a chronological merge, newest first, passes (%s)'
           % tally.overall(), tally.ok() and tally.checked['merge'] == 1)
    rising = evalmod.evaluate_record(
        _copy(page, _shown(order, list(reversed(order)))))
    checks('a chronological merge whose head rises is a FAIL (%s)'
           % ' '.join(rising.examples['merge']),
           rising.violations['merge'] == 1
           and 'merge_order' in ' '.join(rising.examples['merge']))


def skipped_cases(checks, folder):
    """A run whose replays were all skipped is not good."""
    page = _cook_recipe(focus_recipe(), 41, 910, folder)
    path = _write(os.path.join(folder, 'skipped'), 'session_0_s.json',
                  page, sidecar=None)
    result = replaymod.replay(load(path))
    checks('a record without its sidecar of a relevance recipe is skipped '
           '(%s)' % result.status, result.status == 'skipped')
    lines = []
    plain = collect([path], out=lines.append, allow_partial=True)
    checks('collect with every replay skipped is not good (exit %d)'
           % plain, plain == 1)
    checks('and says so', any('skipped' in line for line in lines))
    allowed = collect([path], out=lambda _line: None, allow_partial=True,
                      allow_skipped=True)
    checks('--allow-skipped makes it good (exit %d)' % allowed,
           allowed == 0)
    code, _printed = _cli('collect', '--allow-partial', path)
    checks('the command line refuses it too (exit %d)' % code, code == 1)
    code, _printed = _cli('collect', '--allow-partial', '--allow-skipped',
                          path)
    checks('and takes --allow-skipped (exit %d)' % code, code == 0)


def failed_cases(checks, base, folder):
    """A cook that failed (the scope timed out) is not a page of the
    report, and no skipped replay: one good cook and one failed cook
    collect to exit 0 without --allow-skipped."""
    record = copy.deepcopy(base.record)
    record['outcome'] = {'status': 'failed', 'error': 'scope: timed out'}
    record['cook_id'] = 'failedcook'
    record['posts'] = []
    record['outputs']['order'] = []
    record['summary'].update(selected=0, pantry_in=0, by_reason={})
    mixed = os.path.join(folder, 'mixed')
    _write(mixed, 'session_0_a.json', base)
    _write(mixed, 'session_0_b.json', base, record=record)
    lines = []
    code = collect([mixed], out=lines.append)
    checks('a good cook and a failed cook collect to exit 0 (exit %d)'
           % code, code == 0)
    checks('and the failed page is said not to be counted',
           any('failed' in line and 'not counted' in line
               for line in lines))


def verifier_cases(checks, base, folder):
    replay_cases(checks, base)
    identity_cases(checks, base)
    failed_cases(checks, base, folder)
    merge_cases(checks, folder)
    skipped_cases(checks, folder)
