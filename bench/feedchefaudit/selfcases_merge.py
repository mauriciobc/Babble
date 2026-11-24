# SPDX-License-Identifier: GPL-3.0-or-later
"""The cases of the audit self-test, second half: the peek, merge, quality
and fallback cases. The positive cases for what each stage of the engine
records (the language guess, the relevance order, the grouping, the
freshness floor and its fallback, the variant, the heat, the peek and its
merge), each with the tampered record the check made for it must catch.

The helpers they share with the record and replay cases are in
``selfcases``; ``selfcheck`` runs both; this module holds no runner and no
state.
"""

from feedchefaudit import evaluate as evalmod
from feedchefaudit import replay as replaymod
from feedchefaudit.selfcases import (_by_id, _cook_recipe, _copy, _rereason,
                                     strict_recipe)
from src.feedchef import audit as auditmod
from src.feedchef import deps
from src.feedchef.recipe import Modifier, default_recipe


def focus_recipe():
    """A More Like This focus: the posts are ordered by relevance."""
    recipe = default_recipe('focus')
    recipe.kitchen.modifiers = []
    recipe.kitchen.active_focus_keywords = ['wonderful', 'weather', 'story']
    recipe.kitchen.active_focus_weights = [1.0, 0.5, 0.5]
    return recipe


def grouped_recipe():
    """Similar posts grouped: one post of each group stays."""
    recipe = default_recipe('grouped')
    recipe.diet.hard_filters.no_sensitive_media = True
    recipe.kitchen.modifiers = [Modifier(
        type='similarity_cluster', max_per_cluster=1,
        cluster_strategy='best_score')]
    return recipe


def floor_recipe():
    """Freshness with trending: the factor of an old post has a floor."""
    recipe = default_recipe('floor')
    recipe.kitchen.modifiers = [
        Modifier(type='freshness', decay_minutes=120),
        Modifier(type='trending', growth_threshold=0.3)]
    return recipe


def _swap_relevance(record):
    """Swap two neighbours of different relevance, ranks following."""
    order = record['outputs']['order']
    posts = _by_id(record)
    for at in range(len(order) - 1):
        if posts[order[at]]['score']['relevance'] \
                != posts[order[at + 1]]['score']['relevance']:
            order[at], order[at + 1] = order[at + 1], order[at]
            for rank, sid in enumerate(order):
                posts[sid]['rank'] = rank
            return


def _regroup(record):
    """Put two posts the grouping kept into one group, so that it seems
    to keep more than it may."""
    kept = [e for e in record['posts'] if 'cluster' in e and not (
        e['removal'] and e['removal']['reason'] == 'cluster_cap')]
    other = next(e for e in kept
                 if e['cluster']['id'] != kept[0]['cluster']['id'])
    other['cluster'] = dict(kept[0]['cluster'])


def _wrong_cluster_cut(record):
    """Say a post the grouping never saw was cut by it."""
    entry = next(e for e in record['posts']
                 if e['removal'] and e['removal']['reason'] != 'cluster_cap'
                 and e['score'] is None)
    _rereason(record, entry, 'cluster_cap')


def _drop_floor(record):
    """Forget that the floor raised a factor."""
    entry = next(e for e in record['posts']
                 if (e['score'] or {}).get('fresh_floor'))
    del entry['score']['fresh_floor']


def guess_recipe():
    """Favor Positive Posts: posts that declare no language are read on a
    guess."""
    recipe = default_recipe('guess')
    recipe.kitchen.modifiers = [Modifier(type='sentiment_boost',
                                         sentiment_boost=0.5)]
    return recipe


def _weak_guess(record):
    """Make a judged guess less sure than the gate allows."""
    entry = next(e for e in record['posts'] if e['sent']
                 and e['sent']['score'] is not None
                 and not e['facts']['lang'] and e['facts'].get('lang_guess'))
    entry['facts']['lang_guess']['p'] = 0.5


def new_cases(checks, folder):
    if not deps.unavailable_reason('py3langid'):
        guessed = _cook_recipe(guess_recipe(), 44, 913, folder)
        tally = evalmod.evaluate_record(guessed)
        checks('a page with posts judged on a guess passes the language '
               'check (%d)' % tally.checked['language'],
               tally.verdict('language') == 'PASS')
        weak = _copy(guessed, _weak_guess)
        checks('a guess under the gate fails the language check',
               evalmod.evaluate_record(weak).verdict('language') == 'FAIL')
        checks('and is a replay mismatch: the guard drops the post, so the '
               'selection changes',
               replaymod.replay(weak).status == 'mismatch')
    """The relevance order, the grouping and the freshness floor, each
    tampered with one way and caught by the check made for it."""
    ranked = _cook_recipe(focus_recipe(), 41, 910, folder)
    checks('the focus recipe records the relevance of each post (%d)'
           % ranked.record['summary']['selected'],
           ranked.record['summary']['selected'] >= 3 and all(
               'relevance' in e['score'] for e in ranked.record['posts']
               if e['score']))
    tally = evalmod.evaluate_record(ranked)
    checks('an untouched focus page passes the relevance and order checks',
           tally.verdict('relevance') == 'PASS'
           and tally.verdict('order') == 'PASS')
    swapped = _copy(ranked, _swap_relevance)
    tally = evalmod.evaluate_record(swapped)
    checks('a tampered relevance order fails the relevance and order checks',
           tally.verdict('relevance') == 'FAIL'
           and tally.verdict('order') == 'FAIL')
    checks('and is a replay mismatch',
           replaymod.replay(swapped).status == 'mismatch')
    if deps.unavailable_reason('numpy', 'kmedoids'):
        out = checks.out
        out('skip - kmedoids is not installed: the grouping cases are skipped')
        _floor_cases(checks, folder)
        return
    for seed in range(42, 60):
        # A world with at least two groups, so one can be moved.
        grouped = _cook_recipe(grouped_recipe(), seed, 911, folder)
        if grouped.record['cluster'].get('k', 0) >= 2:
            break
    page = grouped.record['cluster']
    checks('the grouping recorded its groups, medoids and loss (%s)'
           % {k: page[k] for k in ('status', 'k', 'loss')},
           page['status'] == 'ok' and page['loss'] >= 0 and any(
               e['removal'] and e['removal']['reason'] == 'cluster_cap'
               for e in grouped.record['posts']))
    tally = evalmod.evaluate_record(grouped)
    checks('an untouched grouping passes the cluster check',
           tally.verdict('cluster') == 'PASS'
           and tally.verdict('removal_reasons') == 'PASS')
    wrong = evalmod.evaluate_record(_copy(grouped, _wrong_cluster_cut))
    checks('a cluster_cap removal of a post that was never grouped fails '
           'the justification',
           wrong.verdict('removal_reasons') == 'FAIL')
    regrouped = _copy(grouped, _regroup)
    checks('a group that seems to keep two posts fails the cluster check',
           evalmod.evaluate_record(regrouped).verdict('cluster') == 'FAIL')
    checks('and is a replay mismatch at the kitchen',
           replaymod.replay(regrouped).stage == 'kitchen')
    _floor_cases(checks, folder)


def _floor_cases(checks, folder):
    floored = _cook_recipe(floor_recipe(), 43, 912, folder)
    tally = evalmod.evaluate_record(floored)
    checks('a freshness page with trending passes the floor check (%d '
           'posts)' % tally.checked['floor'],
           tally.verdict('floor') == 'PASS'
           and any((e['score'] or {}).get('fresh_floor')
                   for e in floored.record['posts']))
    missing = _copy(floored, _drop_floor)
    checks('a floor that is not recorded fails the floor check',
           evalmod.evaluate_record(missing).verdict('floor') == 'FAIL')
    checks('and is a replay mismatch at the kitchen',
           replaymod.replay(missing).stage == 'kitchen')
    fresh_cases(checks, folder)
    variant_cases(checks, folder)


def fade_recipe(decay=1):
    """A fade-out of one minute: freshness zeroes every score of the
    page, and with no trending it is the page's fallback that holds them
    at the floor."""
    recipe = default_recipe('fade')
    recipe.kitchen.modifiers = [Modifier(type='freshness',
                                         decay_minutes=decay)]
    return recipe


def _drop_fallback(record):
    """Forget that the page used the floor."""
    del record['fresh_fallback']


def _claim_fallback(record):
    """Say the page used the floor when its scores were not all zero."""
    record['fresh_fallback'] = True


def fresh_cases(checks, folder):
    """The freshness fallback: a page whose scores are all zero because of
    the fade-out uses the floor and records it; a record that hides it, or
    claims it for a page that did not need it, is caught."""
    faded = _cook_recipe(fade_recipe(), 45, 914, folder)
    tally = evalmod.evaluate_record(faded)
    checks('a page whose scores freshness zeroed used the floor and says '
           'so (%d posts), and passes the floor check'
           % faded.record['summary']['selected'],
           faded.record.get('fresh_fallback') is True
           and faded.record['summary']['selected'] > 0
           and tally.verdict('floor') == 'PASS' and tally.ok()
           and all((e['score'] or {}).get('fresh_floor')
                   for e in faded.record['posts'] if e['score']))
    checks('and replays identically',
           replaymod.replay(faded).status == 'identical')
    missing = _copy(faded, _drop_fallback)
    checks('a fallback that is not recorded fails the floor check',
           evalmod.evaluate_record(missing).verdict('floor') == 'FAIL')
    checks('and is a replay mismatch at the kitchen',
           replaymod.replay(missing).stage == 'kitchen')
    calm = _cook_recipe(fade_recipe(100000), 45, 915, folder)
    checks('a page whose scores are not zero used no fallback, and passes',
           'fresh_fallback' not in calm.record
           and evalmod.evaluate_record(calm).verdict('floor') == 'PASS')
    claimed = _copy(calm, _claim_fallback)
    checks('a fallback claimed for such a page fails the floor check',
           evalmod.evaluate_record(claimed).verdict('floor') == 'FAIL')
    checks('and is a replay mismatch at the kitchen',
           replaymod.replay(claimed).stage == 'kitchen')


def _variant_tag(recipe, arm, other='f' * 64):
    mine = auditmod.recipe_hash(recipe)
    return {'id': arm, 'seed': 7, 'n': 0,
            'original': mine if arm == 'A' else other,
            'proposed': mine if arm == 'B' else other}


def variant_cases(checks, folder):
    """A cook of the A/B optimizer records which recipe it cooked and the
    seed; the record's own recipe is the one the variant names."""
    recipe = strict_recipe()
    for index, arm in enumerate(('A', 'B')):
        cooked = _cook_recipe(recipe, 46, 960 + index, folder,
                              variant=_variant_tag(recipe, arm))
        tally = evalmod.evaluate_record(cooked)
        checks('a cook of variant %s records it with its seed, and the '
               'recipe is the one it names' % arm,
               cooked.record['variant']['id'] == arm
               and cooked.record['variant']['seed'] == 7
               and tally.verdict('variant') == 'PASS' and tally.ok()
               and replaymod.replay(cooked).status == 'identical')
    wrong = _copy(cooked, lambda record: record['variant'].update(id='A'))
    checks('a record that says variant A for the recipe of B fails the '
           'variant check',
           evalmod.evaluate_record(wrong).verdict('variant') == 'FAIL')
    same = _copy(cooked, lambda record: record['variant'].update(
        original=record['variant']['proposed']))
    checks('and so does one whose two recipes are the same',
           evalmod.evaluate_record(same).verdict('variant') == 'FAIL')
    plain = _cook_recipe(recipe, 46, 970, folder)
    checks('a cook that is not one of the optimizer has no variant to '
           'judge',
           'variant' not in plain.record
           and evalmod.evaluate_record(plain).verdict('variant') == 'n/a')


def heat_recipe():
    """Fire heat on a page of 40 posts: it would leave 4, so the page steps
    down to Hot (75), which leaves 10."""
    recipe = default_recipe('heat')
    recipe.kitchen.modifiers = [Modifier(type='heat',
                                         percentile_threshold=90)]
    return recipe


def _unjustified_step(record):
    """Claim a step lower than the first that leaves 5 posts."""
    row = record['heat'][0]
    row['used'] = 50


def _skipped_fallback(record):
    """Claim the cut was made at Fire and left 4: no fallback."""
    row = record['heat'][0]
    row['used'] = row['requested']
    row['after'] = row['before'] - int(row['requested'] * row['before']
                                       / 100)


def _fire_at_the_line(record):
    """Give the Hot badge to the weakest post of the page."""
    record_order = record['outputs']['order']
    _by_id(record)[record_order[-1]]['score']['fire'] = True


def _forget_fire(record):
    """Take the Hot badge off the strongest post of the page."""
    _by_id(record)[record['outputs']['order'][0]]['score']['fire'] = False


def heat_cases(checks, folder):
    """The heat fallback and the Hot badge, each tampered with one way and
    caught by the check made for it (evaluate, and a replay mismatch)."""
    page = _cook_recipe(heat_recipe(), 45, 914, folder)
    row = (page.record.get('heat') or [{}])[0]
    checks('a fire-heat page of 40 posts falls back to Hot and records both '
           'steps (%s)' % row, row.get('requested') == 90
           and row.get('used') == 75 and row.get('before') == 40
           and row.get('after') == 10)
    tally = evalmod.evaluate_record(page)
    checks('an untouched page passes the heat and the Hot badge checks '
           '(%d, %d checked)' % (tally.checked['heat'], tally.checked['fire']),
           tally.verdict('heat') == 'PASS' and tally.verdict('fire') == 'PASS'
           and tally.ok())
    for label, mutate in (('a step lower than needed', _unjustified_step),
                          ('a fallback that was not made',
                           _skipped_fallback)):
        bad = _copy(page, mutate)
        checks('%s fails the heat check' % label,
               evalmod.evaluate_record(bad).verdict('heat') == 'FAIL')
        checks('and is a replay mismatch at the kitchen',
               replaymod.replay(bad).stage == 'kitchen')
    for label, mutate in (('the Hot badge on the weakest post',
                           _fire_at_the_line),
                          ('no Hot badge on the strongest post',
                           _forget_fire)):
        bad = _copy(page, mutate)
        checks('%s fails the fire check' % label,
               evalmod.evaluate_record(bad).verdict('fire') == 'FAIL')
        checks('and is a replay mismatch at the kitchen',
               replaymod.replay(bad).stage == 'kitchen')


def peek_cases(checks, base):
    """Smart New Posts: a peek page is judged like any page, a shown one
    also by its merge; a merge that names an id no peek page selected, a
    post twice or a rising order is a FAIL. The shown copy is a page of
    a cook of its own (the cap counts each post once). Returns it."""
    order = base.record['outputs']['order']
    posts = _by_id(base.record)
    keys = sorted((posts[sid]['score']['final'] for sid in order),
                  reverse=True)

    def peeked(record):
        record['cook_id'] = 'peekcopy'
        record['page_index'] = 1001
        record['outcome'] = {'status': 'peek', 'error': ''}

    def shown(record):
        peeked(record)
        record['outcome'] = {'status': 'shown', 'error': ''}
        record['merge'] = {'window': 50, 'size': len(order),
                           'inserted': order[:1], 'head': list(order),
                           'order': 'score', 'keys': list(keys)}

    peek = _copy(base, peeked)
    kept = _copy(base, shown)
    tally = evalmod.evaluate_record(peek)
    checks('a peek page keeps every promise (%s)' % tally.overall(),
           tally.ok() and tally.checked['promises'])
    checks('and replays identically',
           replaymod.replay(peek).status == 'identical')
    tally = evalmod.evaluate_record(kept)
    checks('a shown peek is judged with its merge (%s)' % tally.overall(),
           tally.ok() and tally.checked['merge'] == 1)

    def merged(change):
        def mutate(record):
            shown(record)
            change(record['merge'])
        return evalmod.evaluate_record(_copy(base, mutate))

    foreign = merged(lambda merge: merge.update(inserted=['ghost']))
    checks('an inserted id from no peek page is a FAIL (%s)'
           % ' '.join(foreign.examples['merge']),
           foreign.violations['merge'] == 1)
    twice = merged(lambda merge: merge.update(
        head=merge['head'][:1] + merge['head'][:1] + merge['head'][2:]))
    checks('a post twice in the merged window is a FAIL (%s)'
           % ' '.join(twice.examples['merge']),
           twice.violations['merge'] == 1)
    inserted_twice = merged(lambda merge: merge.update(
        inserted=order[:1] * 2))
    checks('a post inserted twice is a FAIL',
           inserted_twice.violations['merge'] == 1)
    if len(keys) > 1 and keys[0] > keys[-1]:
        rising = merged(lambda merge: merge.update(keys=keys[::-1]))
        checks('a window ordered the wrong way round is a FAIL',
               rising.violations['merge'] == 1)
    wide = merged(lambda merge: merge.update(window=len(order) - 1))
    checks('a window longer than it says is a FAIL',
           wide.violations['merge'] == 1)
    for label, change in (
            ('an order the recipe cannot make', lambda merge: merge.update(
                order='chronological', keys=[],
                head=list(reversed(merge['head'])))),
            ('an order that is not one of the three', lambda merge:
             merge.update(order='bogus')),
            ('a window that is not the window', lambda merge: merge.update(
                window=10 ** 9)),
            ('keys that are not finite', lambda merge: merge.update(
                keys=[float('nan')] * len(merge['head']))),
            ('a head cut short of the list it says', lambda merge:
             merge.update(head=merge['head'][:1])),
            ('nothing inserted by a shown peek', lambda merge: merge.update(
                inserted=[])),
            ('a size smaller than what was inserted', lambda merge:
             merge.update(size=0))):
        tampered = merged(change)
        checks('%s is a FAIL (%s)' % (label, ' '.join(
            tampered.examples['merge'])), tampered.violations['merge'] == 1)
    unmarked = evalmod.evaluate_record(_copy(base, lambda record: (
        shown(record), record.pop('merge'))))
    checks('a shown peek with no merge is a malformed record',
           unmarked.violations['record'] == 1)
    misplaced = evalmod.evaluate_record(_copy(base, lambda record: (
        shown(record), record.update(
            outcome={'status': 'ok', 'error': ''}))))
    checks('a merge on a page that was not a peek is a malformed record',
           misplaced.violations['record'] == 1)
    return kept
