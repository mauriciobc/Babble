#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef's A/B optimizer judged by the reader's own actions: which posts
each arm exposed (protected posts excluded by wrapper id), first-shown
attribution, the 30 minute action window, what counts as a trial, strict
alternation, the pooled verdict, and the version 3 state with its migration
from version 2. No display, no network."""

import json
import os
import sys
from datetime import datetime, timezone

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))
sys.path.insert(0, os.path.join(os.path.dirname(srcdir), 'bench'))

from src.testkit.feedchefkit import check, failures
from src.feedchef import advice, optimizer
from src.feedchef.recipe import Modifier

from feedchefaudit.qualitykit import metrics, plain

T0 = 1_700_000_000.0
WINDOW = 30 * 60


def make_recipe(decay=300):
    recipe = plain(scope='home', mods=[Modifier(
        type='freshness', decay_minutes=decay)])
    recipe.id = 'opt-r'
    return recipe


def propose(recipe, trials=20):
    found = advice.recommend(recipe, metrics(total=20, avg=1, median=1))
    return optimizer.propose(recipe, found, seed=5, trials=trials)


def record(arm, cook, posts, at, tag=None, protected=None, status='ok',
           page=0):
    """An audit record of a cook of *arm*. *posts*: ids, or (wrapper, cid)."""
    entries = []
    for rank, post in enumerate(posts):
        wrapper, cid = post if isinstance(post, tuple) else (post, post)
        entries.append({'id': wrapper, 'cid': cid, 'rank': rank,
                        'removal': None})
    found = {
        'cook_id': cook, 'page_index': page, 'hop': 0,
        'variant': tag or {'id': arm, 'seed': 5, 'n': 0},
        'outcome': {'status': status},
        'clock': {'now_utc': datetime.fromtimestamp(
            at, timezone.utc).isoformat()},
        'posts': entries}
    if protected is not None:
        found['recomposition'] = {'protected_ids': list(protected)}
    return found


def fresh(prefix, count=5):
    return ['%s%d' % (prefix, i) for i in range(count)]


def act(post, kind='favourite', at=T0 + 60, cook='later-cook'):
    return {'epoch': at, 'post_id': post, 'wrapper_id': post,
            'action': kind, 'cook_id': cook, 'recipe_id': 'opt-r',
            'variant': 'A'}


def rates(actions, records):
    found = optimizer.arm_rates(actions, records)
    return {arm: (found[arm]['exposed'], found[arm]['actions'])
            for arm in 'AB'}


# --- exposure: protected posts, by wrapper id ----------------------------------

check('constants are named at module top, the old reward and the old '
      'reader minimum are gone',
      optimizer.ACTION_WINDOW_S == 1800 and optimizer.MIN_NEW_POSTS == 5
      and optimizer.MIN_ACTIONS == 6 and optimizer.REL_MARGIN == 0.25
      and optimizer.TRIALS == 20 and optimizer.PROPOSALS_ENABLED is False
      and not hasattr(optimizer, 'READER_MIN_COOKS')
      and not hasattr(optimizer, 'REWARD_AT')
      and not hasattr(optimizer, 'reader_rate'))
boosts = [('bw%d' % i, 'bc%d' % i) for i in range(5)]
only_boosts = record('B', 'c1', boosts, T0,
                     protected=['bw%d' % i for i in range(5)])
check('A4: a refresh whose posts are all boosts of protected wrappers '
      'exposes nothing (they are matched by wrapper id, never by content '
      'id)',
      rates([], [only_boosts]) == {'A': (0, 0), 'B': (0, 0)})
mixed = record('B', 'c2', boosts + fresh('n'), T0,
               protected=['bw0', 'bw1', 'bw2', 'bw3', 'bw4'])
# a post whose CONTENT id is a protected wrapper id is still new
lookalike = record('B', 'c3', [('w-x', 'bw0')] + fresh('m', 4), T0 + 600,
                   protected=['bw0'])
check('A4: only the unprotected posts are exposed; a content id equal to '
      'a protected wrapper id does not protect another wrapper; absent '
      'protected ids mean every post is new',
      rates([], [mixed]) == {'A': (0, 0), 'B': (5, 0)}
      and rates([], [lookalike]) == {'A': (0, 0), 'B': (5, 0)}
      and rates([], [record('B', 'c4', fresh('z'), T0)])['B'] == (5, 0))

unselected = record('A', 'u1', fresh('s', 5), T0)
unselected['posts'] += [
    {'id': 'ghost', 'cid': 'ghost', 'rank': -1, 'removal': None},
    {'id': 'cut', 'cid': 'cut', 'rank': 7, 'removal': {'stage': 'rules'}}]
check('a post with rank -1 (not selected) or a removal is not an exposure',
      rates([], [unselected])['A'] == (5, 0))

# --- first-shown attribution, the window, duplicates -----------------------------

cook_a = record('A', 'ca', ['p1', 'p2', 'p3', 'p4', 'p5'], T0)
cook_b = record('B', 'cb', ['p1', 'q1', 'q2', 'q3', 'q4', 'q5'], T0 + 600)
journal = [
    act('p2', at=T0 + 100, cook='cb'),            # later cook's id: still A
    act('p1', at=T0 + 100),                       # shown by both: neither
    act('p3', at=T0 + WINDOW + 1),                # too late
    act('q1', at=T0 + 700), act('q1', at=T0 + 710),   # a duplicate toggle
    act('q2', at=T0 + 700), act('q2', 'bookmark', at=T0 + 705),
    act('p4', 'comment', at=T0 + 100),            # not a counted action
    act('nobody', at=T0 + 100)]                   # never exposed
found = optimizer.arm_rates(journal, [cook_a, cook_b])
check('attribution: an action under a later cook\'s id is credited to the '
      'arm that first exposed the post; a post shown by both arms counts '
      'for neither (exposure or action); an action after 30 minutes does '
      'not count; a duplicate toggle counts once; two kinds on one post '
      'count twice',
      found['A'] == {'exposed': 4, 'actions': 1, 'rate': 0.25}
      and found['B'] == {'exposed': 5, 'actions': 3, 'rate': 0.6})
check('the window is measured from the first exposure\'s cook, and the '
      'edge counts',
      rates([act('p2', at=T0 + WINDOW)], [cook_a])['A'] == (5, 1)
      and rates([act('p2', at=T0 + WINDOW + 0.5)], [cook_a])['A'] == (5, 0)
      and rates([act('p2', at=T0 - 1)], [cook_a])['A'] == (5, 0))
later = record('A', 'cl', ['p2'] + fresh('l', 5), T0 + 900)
late = act('p2', at=T0 + WINDOW + 100)
check('a post exposed twice by the same arm counts once, and the first '
      'cook (in the order given) owns it for the window',
      rates([act('p2', at=T0 + 1000)], [cook_a, later])
      == {'A': (10, 1), 'B': (0, 0)}
      and rates([late], [cook_a, later])['A'] == (10, 0)
      and rates([late], [later, cook_a])['A'] == (10, 1))
check('records that are not trials (failed, a peek, a later page, no tag) '
      'add nothing to the rates',
      rates([], [record('A', 'x', fresh('f'), T0, status='failed'),
                 record('A', 'y', fresh('g'), T0, page=1),
                 record('A', 'z', fresh('h'), T0, status='peek'),
                 {**record('A', 'w', fresh('i'), T0), 'variant': None}])
      == {'A': (0, 0), 'B': (0, 0)})

# --- sample kinds -----------------------------------------------------------------

recipe = make_recipe()
state = optimizer.accept(propose(recipe))
state, plan = optimizer.next_cook(state, recipe)
tag = plan.tag


def sample(rec):
    return optimizer.sample_of([rec], rec['variant'])


failed = record('A', 'f', [], T0, tag=tag, status='failed')
empty = record('A', 'e', [], T0, tag=tag)
other = record('A', 'o', fresh('o'), T0, tag={**tag, 'seed': 99})
deeper = record('A', 'd', fresh('d'), T0, tag=tag, page=1)
kinds = [optimizer.sample_of([r], tag).kind
         for r in (failed, empty, other, deeper)]
check('a failed, empty, another cook\'s or a later page is not a trial, '
      'and spends nothing',
      kinds == [optimizer.NOT_TRIAL] * 4
      and optimizer.sample_of([], tag).kind == optimizer.NOT_TRIAL
      and optimizer.sample_of([failed], None).kind == optimizer.NOT_TRIAL
      and all(optimizer.record_result(
          state, tag, optimizer.sample_of([r], tag), now=T0) == state
          for r in (failed, empty, other, deeper)))
thin = optimizer.sample_of([record('A', 'th', fresh('t', 4), T0, tag=tag)],
                           tag)
spent = optimizer.record_result(state, tag, thin, now=T0)
check('a cook with fewer than 5 new posts spends a trial and adds no '
      'exposures',
      thin.kind == optimizer.THIN and thin.exposed == ()
      and optimizer.done(spent) == 1 and spent != state
      and optimizer.arm_rates([], [record('A', 'th', fresh('t', 4), T0,
                                          tag=tag)])['A']['exposed'] == 0)
full = optimizer.sample_of([record('A', 'fu', fresh('u'), T0, tag=tag)], tag)
check('five new posts make a counted trial that carries its exposures',
      full.kind == optimizer.COUNTED and len(full.exposed) == 5
      and full.arm == 'A' and full.at == T0
      and optimizer.done(optimizer.record_result(
          state, tag, full, now=T0)) == 1)
stale = {**tag, 'n': 3}
check('a stale tag or a sample of another arm changes nothing; so does '
      'a missing sample',
      optimizer.record_result(state, stale, full, now=T0) == state
      and optimizer.record_result(state, None, full, now=T0) == state
      and optimizer.record_result(state, tag, None, now=T0) == state
      and optimizer.record_result(state, {**tag, 'id': 'B'}, full,
                                  now=T0) == state)

# --- alternation ------------------------------------------------------------------

state = optimizer.accept(propose(recipe))
arms = []
for index in range(20):
    state, plan = optimizer.next_cook(state, recipe)
    arms.append(plan.arm)
    rec = record(plan.arm, 'c%d' % index, fresh('x%d-' % index), T0 + index,
                 tag=plan.tag)
    state = optimizer.record_result(
        state, plan.tag, optimizer.sample_of([rec], plan.tag), now=T0 + index)
check('arms alternate A, B, A, B over the budget (10 each)',
      ''.join(arms) == 'AB' * 10 and state['arms']['A']['n'] == 10
      and state['arms']['B']['n'] == 10 and optimizer.phase(state) == 'running')


# --- the verdict ------------------------------------------------------------------

def run(rec_recipe, actions_for, trials=20, shared=False):
    """A whole experiment: each cook exposes 5 posts (the same posts for
    the A and B cook of a pair when *shared*). Returns (state, journal)."""
    state = optimizer.accept(propose(rec_recipe, trials))
    journal = []
    for index in range(trials):
        state, plan = optimizer.next_cook(state, rec_recipe)
        prefix = 'p%d-' % (index // 2) if shared else 'p%d-' % index
        posts = fresh(prefix)
        rec = record(plan.arm, 'c%d' % index, posts, T0 + index * 600,
                     tag=plan.tag)
        state = optimizer.record_result(
            state, plan.tag, optimizer.sample_of([rec], plan.tag),
            now=T0 + index * 600)
        journal.extend(act(post, at=T0 + index * 600 + 30)
                       for post in actions_for(plan.arm, index, posts))
    return state, journal


def first(n):
    return lambda arm, index, posts: posts[:n]


def settle_at(state, journal, extra):
    last = max(entry['at'] for entry in state['log'])
    return optimizer.settle(state, journal, now=last + extra), last


better, better_journal = run(
    recipe,
    lambda arm, index, posts: posts[:1] if arm == 'B' and index < 12
    else posts[:1] if arm == 'A' and index == 0 else [])
# B: 6 cooks (index 1,3,..11) x 1 action = 6 of 50; A: 1 of 50
done_state, last = settle_at(better, better_journal, WINDOW)
check('no verdict until 30 minutes after the last trial: the budget is '
      'spent, the state is still running, and the reader\'s own recipe '
      'cooks',
      optimizer.done(better) == 20 and optimizer.phase(better) == 'running'
      and optimizer.settle(better, better_journal, now=last + WINDOW - 1)
      == better
      and optimizer.next_cook(better, recipe)[1].tag is None
      and optimizer.next_cook(better, recipe)[1].arm == 'A')
check('B clearly better (A 1 of 50, B 6 of 50) is kept, and the verdict '
      'records both arms\' exposed, actions and rate',
      optimizer.phase(done_state) == 'kept'
      and done_state['outcome'] == 'better'
      and done_state['result']['A'] == {'exposed': 50, 'actions': 1,
                                        'rate': 0.02}
      and done_state['result']['B'] == {'exposed': 50, 'actions': 6,
                                        'rate': 0.12}
      and optimizer.result_recipe(done_state, recipe) is not None
      and optimizer.summary(done_state)['B']['rate'] == 0.12)
equal, equal_journal = run(recipe, lambda arm, index, posts: posts[:1]
                           if index < 12 else [])
equal_end, _last = settle_at(equal, equal_journal, WINDOW)
check('equal rates revert (a tie keeps what the reader had)',
      optimizer.phase(equal_end) == 'reverted'
      and equal_end['outcome'] == 'not better'
      and equal_end['result']['A']['actions']
      == equal_end['result']['B']['actions'] == 6
      and optimizer.result_recipe(equal_end, recipe) is None)
few, few_journal = run(recipe, lambda arm, index, posts: posts[:1]
                       if arm == 'B' and index < 6 else [])
few_end, _last = settle_at(few, few_journal, WINDOW)
check('three actions in all are inconclusive and revert',
      optimizer.phase(few_end) == 'reverted'
      and few_end['outcome'] == 'inconclusive'
      and few_end['result']['B']['actions'] == 3)
close, close_journal = run(
    recipe, lambda arm, index, posts: posts[:1]
    if (arm == 'B' and index < 10) or (arm == 'A' and index < 9) else [])
close_end, _last = settle_at(close, close_journal, WINDOW)
check('B ahead by one action only (5 against 4, a 25 percent margin but '
      'under two more actions) reverts; 6 against 4 with a 50 percent '
      'margin is kept',
      optimizer.phase(close_end) == 'reverted'
      and optimizer.phase(settle_at(*run(
          recipe, lambda arm, index, posts: posts[:1]
          if (arm == 'B' and index < 12) or (arm == 'A' and index < 8)
          else []), WINDOW)[0]) == 'kept')
margin, margin_journal = run(
    recipe, lambda arm, index, posts: posts[:2] if arm == 'B' and index < 12
    else posts[:1] if arm == 'A' else [])
margin_end, _last = settle_at(margin, margin_journal, WINDOW)
check('two more actions without the 25 percent margin reverts (B 12, A 10 '
      'of 50 is 20 percent more)',
      optimizer.phase(margin_end) == 'reverted'
      and margin_end['result']['A']['actions'] == 10
      and margin_end['result']['B']['actions'] == 12)

lead, lead_journal = run(
    recipe, lambda arm, index, posts: posts[:1]
    if (arm == 'B' and index < 10) or (arm == 'A' and index < 8) else [])
lead_end, _last = settle_at(lead, lead_journal, WINDOW)
check('B clears the rate margin (5 of 50 against 4 of 50 is exactly 25 '
      'percent more) with 9 actions in all but leads by one action only: '
      'reverted (MIN_LEAD)',
      lead_end['result']['A']['actions'] == 4
      and lead_end['result']['B']['actions'] == 5
      and optimizer.phase(lead_end) == 'reverted'
      and lead_end['outcome'] == 'not better'
      and optimizer.MIN_LEAD == 2)

# A1: arms that differ only in the fade must not be kept, whatever the fade.
a1 = []
for decay in (120, 300, 600, 1800):
    r = make_recipe(decay)
    same_posts, same_journal = run(
        r, lambda arm, index, posts: posts[:2], shared=True)
    end_same, _last = settle_at(same_posts, same_journal, WINDOW)
    split, split_journal = run(
        r, lambda arm, index, posts: posts[:1] if index < 12 else [])
    end_split, _last = settle_at(split, split_journal, WINDOW)
    a1.append((optimizer.phase(end_same), end_same['outcome'],
               optimizer.phase(end_split)))
check('A1: arms differing only in the fade length with identical reader '
      'actions on identical posts are never kept (shared posts count for '
      'neither arm; equal rates revert), whatever the fade: %s' % a1,
      all(item[0] == 'reverted' and item[1] == 'inconclusive'
          and item[2] == 'reverted' for item in a1))
foreign =[{**entry, 'recipe_id': 'someone-else'} for entry in better_journal]
foreign_end, _last = settle_at(better, foreign, WINDOW)
check('journal entries of another recipe are ignored by the verdict',
      optimizer.phase(foreign_end) == 'reverted'
      and foreign_end['outcome'] == 'inconclusive')

# --- the version 3 state and its migration -----------------------------------------

text = optimizer.dumps(done_state)
check('a v3 state round-trips, with the log carrying cook ids, arms and '
      'times',
      optimizer.loads(text) == done_state and done_state['v'] == 3
      and optimizer.VERSION == 3
      and all({'n', 'arm', 'cook_id', 'at', 'kind', 'exposed'} <= set(row)
              for row in done_state['log']))
v2_base = {k: v for k, v in propose(recipe).items()
           if k not in ('arms', 'log', 'result')}
v2_base['v'] = 2
v2_log = [{'n': 0, 'arm': 'A', 'score': 0.8, 'win': True},
          {'n': 1, 'arm': 'B', 'score': 0.3, 'win': False}]


def v2(phase, outcome=None, log=True):
    return json.dumps({
        **v2_base, 'phase': phase, 'outcome': outcome,
        'arms': {'A': {'n': 1, 'wins': 1}, 'B': {'n': 1, 'wins': 0}}
        if log else {'A': {'n': 0, 'wins': 0}, 'B': {'n': 0, 'wins': 0}},
        'log': v2_log if log else []})


running_v2 = optimizer.loads(v2('running'))
proposed_v2 = optimizer.loads(v2('proposed', log=False))
check('a stored v2 experiment that is running or proposed loads as '
      'aborted with outcome upgrade, and nothing of it runs',
      optimizer.phase(running_v2) == 'aborted'
      and running_v2['outcome'] == 'upgrade'
      and optimizer.phase(proposed_v2) == 'aborted'
      and proposed_v2['outcome'] == 'upgrade'
      and optimizer.next_cook(running_v2, recipe)[1].tag is None)
history = {name: optimizer.loads(v2(name, outcome)) for name, outcome in (
    ('kept', 'better'), ('reverted', 'not better'),
    ('declined', None), ('off', 'off'), ('aborted', 'edited'),
    ('aborted', 'paused'))}
paused = optimizer.loads(v2('aborted', 'paused'))
check('ended v2 history loads unchanged (kept, reverted, declined, off, '
      'aborted, and the WP3 paused outcome)',
      all(value is not None for value in history.values())
      and paused['outcome'] == 'paused' and paused['v'] == 2
      and optimizer.loads(v2('kept', 'better'))['outcome'] == 'better'
      and optimizer.phase(optimizer.loads(v2('reverted', 'not better')))
      == 'reverted')
kept_v2 = optimizer.loads(v2('kept', 'better'))
variant = optimizer.result_recipe(kept_v2, recipe)
check('restore, result_recipe, turn_off and summary keep working on '
      'migrated v2 and on v3',
      variant is not None
      and variant.kitchen.modifiers[0].decay_minutes == 600
      and optimizer.restore(kept_v2, variant) is not None
      and optimizer.restore(optimizer.turn_off(running_v2), recipe)
      is not None
      and optimizer.phase(optimizer.turn_off(running_v2)) == 'off'
      and optimizer.summary(kept_v2)['A']['rate'] == 1.0
      and optimizer.restore(done_state, recipe) is not None
      and optimizer.phase(optimizer.turn_off(done_state)) == 'off')


def tampered(**changes):
    return json.dumps({**json.loads(text), **changes})


bad_arm = json.loads(text)
bad_arm['log'][0]['arm'] = 'C'
bad_count = json.loads(text)
bad_count['arms']['A']['n'] = 11
bad_kind = json.loads(text)
bad_kind['log'][0]['kind'] = 'failed'
bad_exposed = json.loads(text)
bad_exposed['log'][1]['exposed'] = 'p1'
bad_at = json.loads(text)
bad_at['log'][1]['at'] = 'soon'
bad_order = json.loads(text)
bad_order['log'][2]['n'] = 7
bad_result = json.loads(text)
bad_result['result']['A']['actions'] = 'six'
bad_thin = json.loads(text)
bad_thin['log'][0]['kind'] = 'thin'
check('a tampered v3 state is none: a bad arm, kind, exposure list, '
      'time, cook number or result, arms that do not add up, a thin trial '
      'that carries exposures, another version, a log past the budget',
      all(optimizer.loads(t) is None for t in (
          json.dumps(bad_arm), json.dumps(bad_count), json.dumps(bad_kind),
          json.dumps(bad_exposed), json.dumps(bad_at),
          json.dumps(bad_order), json.dumps(bad_result),
          json.dumps(bad_thin), tampered(v=4), tampered(v=1),
          tampered(trials=4), tampered(outcome=5), tampered(result=[]),
          tampered(phase='x'))))
bad_v2 = json.loads(v2('kept', 'better'))
bad_v2['arms']['A']['wins'] = 9
check('a tampered v2 state is still invalid',
      optimizer.loads(json.dumps(bad_v2)) is None
      and optimizer.loads(v2('kept', 5)) is None)
# --- an experiment cannot run for ever -------------------------------------------

DAY = 24 * 3600
check('the age cap is a named starting value of 7 days',
      optimizer.MAX_AGE_S == 7 * DAY)
started = optimizer.accept(propose(recipe), T0)
check('accepting stamps started_at, and nothing else does',
      started['started_at'] == T0 and propose(recipe)['started_at'] is None
      and optimizer.accept(started, T0 + 5)['started_at'] == T0)
gone = started
for index in range(25):         # trial cooks that keep failing: no trials
    gone, plan = optimizer.next_cook(gone, recipe, T0 + index * 8 * DAY / 25)
    failed_cook = record(plan.arm, 'f%d' % index, [], T0, tag=plan.tag,
                         status='failed')
    gone = optimizer.record_result(
        gone, plan.tag, optimizer.sample_of([failed_cook], plan.tag),
        now=T0)
check('25 cooks that are not trials over 8 days spend nothing, and the '
      'experiment ended aborted, expired, once the cap passed',
      optimizer.done(gone) == 0 and optimizer.phase(gone) == 'aborted'
      and gone['outcome'] == 'expired')
tagged = optimizer.next_cook(started, recipe, T0 + 7 * DAY)[1]
check('inside the cap it still tags; past it never, and the state ends',
      tagged.tag is not None
      and optimizer.next_cook(started, recipe, T0 + 7 * DAY + 1)[1].tag
      is None
      and optimizer.next_cook(started, recipe, T0 + 7 * DAY + 1)[0]['phase']
      == 'aborted'
      and optimizer.settle(started, [], T0 + 7 * DAY) == started
      and optimizer.settle(started, [], T0 + 8 * DAY)['outcome']
      == 'expired'
      and optimizer.next_cook(optimizer.settle(started, [], T0 + 8 * DAY),
                              recipe, T0 + 8 * DAY)[1].tag is None)
spent_late = started
for index in range(20):
    spent_late, plan = optimizer.next_cook(spent_late, recipe,
                                           T0 + index * 600)
    spent_late = optimizer.record_result(
        spent_late, plan.tag, optimizer.sample_of(
            [record(plan.arm, 's%d' % index, fresh('s%d-' % index),
                    T0 + 6 * DAY + index * 60, tag=plan.tag)], plan.tag),
        now=T0 + 6 * DAY)
last = optimizer.last_trial_at(spent_late)
check('a budget spent on day 6 is decided normally once its window has '
      'passed, even on day 8; before the window it waits, not expired',
      optimizer.settle(spent_late, [], last + WINDOW - 1) == spent_late
      and optimizer.settle(spent_late, [], T0 + 8 * DAY)['outcome']
      == 'inconclusive'
      and optimizer.expired(spent_late, T0 + 30 * DAY) is False)
check('a v3 state round-trips with started_at',
      optimizer.loads(optimizer.dumps(started)) == started
      and optimizer.loads(optimizer.dumps(gone)) == gone
      and optimizer.loads(optimizer.dumps(propose(recipe)))
      == propose(recipe))
no_start = json.loads(optimizer.dumps(started))
del no_start['started_at']
none_start = {**json.loads(optimizer.dumps(started)), 'started_at': None}
check('started_at: missing, None while running, a string, a bool or NaN '
      'is rejected (required in v3 once started); a far-future one loads '
      'but counts as expired',
      all(optimizer.loads(json.dumps(item)) is None
          for item in (no_start, none_start,
                       {**none_start, 'started_at': 'now'},
                       {**none_start, 'started_at': True}))
      and optimizer.loads(optimizer.dumps(started).replace(
          '"started_at":%s' % repr(T0), '"started_at":NaN')) is None
      and optimizer.expired(optimizer.accept(propose(recipe), T0 + 365 * DAY),
                            T0) is True)
untimed = optimizer.accept(propose(recipe))
untimed, plan = optimizer.next_cook(untimed, recipe)
no_time = full._replace(at=None)
check('a cook with no time of its own is stamped with the time it landed; '
      'a time that is not a finite number is no trial',
      optimizer.record_result(untimed, plan.tag, no_time,
                              now=T0 + 5)['log'][0]['at'] == T0 + 5
      and all(optimizer.record_result(untimed, plan.tag, no_time, now=bad)
              == untimed for bad in (float('nan'), float('inf'), None)))
sys.exit(1 if failures else 0)
