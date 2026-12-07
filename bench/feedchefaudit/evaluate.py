# SPDX-License-Identifier: GPL-3.0-or-later
"""Checking what a cook chose against the recipe that asked for it.

Every check is a hard guarantee of the recipe, with no tolerance: one
violation is a FAIL. A record is rebuilt from its facts (``records.py``), and
the engine's own predicates (``contract.violations``, ``kitchen.order_statuses``)
judge the posts it kept; the aggregate checks (order, heat, the cap per
person, hashtags, follow) and the justification of every removal are written
here from the plain meaning of each setting.
"""

import math
import os
from datetime import datetime

from src.feedchef import audit as auditmod
from src.feedchef import cluster as clustermod
from src.feedchef import langguess
from src.feedchef import contract, kitchen as kitchenmod
from src.feedchef import relevance as relevancemod
from src.feedchef import smartmerge
from src.feedchef.recipe import max_per
from src.feedchef.textutil import parse_created_at
from feedchefaudit import validate
from feedchefaudit.clustereval import (cluster_keep, cluster_limit,
                                       clustered_entries, protected_ids)
from feedchefaudit.records import (LogError, Rebuilt, check_replayable,
                                   patched, recipe_of, structure_problem)

RULES = ('record', 'promises', 'hashtags', 'follow', 'order', 'relevance',
         'cluster', 'floor', 'language', 'heat', 'fire', 'cap',
         'removal_reasons',
         'guard', 'merge', 'variant')


class Tally:
    """checked / violations per rule, with a few examples to read."""

    def __init__(self):
        self.checked = dict.fromkeys(RULES, 0)
        self.violations = dict.fromkeys(RULES, 0)
        self.examples = {rule: [] for rule in RULES}
        self.unverifiable = 0
        self.text_unverified = 0
        # Things worth saying that are not a rule's verdict.
        self.notes = []

    def add(self, rule, checked=1, violated=0, example=''):
        self.checked[rule] += checked
        self.violations[rule] += int(violated)
        if violated and len(self.examples[rule]) < 5:
            self.examples[rule].append(example)

    def merge(self, other):
        for rule in RULES:
            self.checked[rule] += other.checked[rule]
            self.violations[rule] += other.violations[rule]
            self.examples[rule] = (self.examples[rule]
                                   + other.examples[rule])[:5]
        self.unverifiable += other.unverifiable
        self.text_unverified += other.text_unverified
        self.notes.extend(other.notes)

    def verdict(self, rule):
        if self.violations[rule]:
            return 'FAIL'
        return 'PASS' if self.checked[rule] else 'n/a'

    def ok(self):
        return not any(self.violations.values())

    def overall(self):
        """FAIL, or PASS: never a plain PASS when some text could not be
        checked against its hash."""
        if not self.ok():
            return 'FAIL'
        if self.text_unverified:
            return 'PASS (text unverified: %d)' % self.text_unverified
        return 'PASS'


def _tail(sid):
    return sid[-6:]


def _person(entry):
    facts = entry['facts']
    return facts['booster_id'] if facts['boost'] else facts['author_id']


def _mods(recipe, kind):
    return [mod for mod in recipe.kitchen.modifiers if mod.type == kind]


def _caps(recipe):
    """max_per_cluster of each diversity modifier that caps by author."""
    return [max_per(mod.max_per_cluster) for mod in _mods(recipe, 'diversity')
            if 'author' in (mod.diversity_dimensions or ['author'])]


def _host(entry):
    return entry['facts'].get('host') or ''


def _removed_by(entry, *reasons):
    return bool(entry['removal']) and entry['removal']['reason'] in reasons


def _hidden(percent, total):
    """floor(P x n / 100) of n posts, never all of them."""
    if percent <= 0 or total <= 0:
        return 0
    return max(0, min(int(math.floor(percent * total / 100.0)), total - 1))


def _heat_step(requested, total):
    """The percent a page of *total* posts is cut at: the first of the
    requested one and then Fire (90), Hot (75) and Warm (50) below it that
    leaves at least 5 posts, else Cool (0). Written out here, not read from
    the engine."""
    if requested <= 0:
        return 0
    for percent in [requested] + [s for s in (90, 75, 50)
                                  if s < requested]:
        if total - _hidden(percent, total) >= 5:
            return percent
    return 0


def _heat_expected(recipe, scored, rows=None):
    """(posts the heat cut must hide, why the record's steps are wrong or
    ''): each heat modifier cuts what is left at the step the fallback
    picks. Without the record's own rows (a record from before the
    fallback) each modifier cuts at the percent it asks for.

    A protected recomposition hides no protected post: the row's
    ``protected_kept`` is how many of the expected weakest were spared,
    so the cut must hide the rest and the next modifier sees the posts
    that actually remain."""
    total = 0
    left = scored
    mods = _mods(recipe, 'heat')
    wrong = ''
    if rows is not None and len(rows) != len(mods):
        wrong = 'the record has %d heat rows for %d modifiers' % (
            len(rows), len(mods))
        rows = None
    for index, mod in enumerate(mods):
        try:
            requested = float(mod.percentile_threshold
                              if mod.percentile_threshold is not None else 0)
        except (TypeError, ValueError):
            requested = 0.0
        # One reading of a stored percent: finite, between 0 and 100.
        requested = (max(0.0, min(100.0, requested))
                     if math.isfinite(requested) else 0.0)
        used = _heat_step(requested, left) if rows is not None \
            else requested
        expected = _hidden(used, left)
        spared = 0
        if rows is not None:
            row = rows[index]
            if float(row['requested']) != requested \
                    or float(row['used']) != used \
                    or row['before'] != left:
                wrong = wrong or (
                    'heat asked for %s, used %s of %d posts; the first '
                    'step that leaves 5 is %s' % (
                        row['requested'], row['used'], left, used))
            if 'protected_kept' in row:
                found = row['protected_kept']
                if isinstance(found, bool) or not isinstance(found, int) \
                        or found < 0:
                    wrong = wrong or (
                        'a heat row has a protected count that is not a '
                        'non-negative integer')
                elif found > expected:
                    wrong = wrong or (
                        'a heat row spared %d posts, the cut hides at most '
                        '%d' % (found, expected))
                else:
                    spared = found
        hide = expected - spared
        if rows is not None and row['after'] != left - hide:
            wrong = wrong or (
                'a heat row says %d posts left, the cut leaves %d'
                % (row['after'], left - hide))
        total += hide
        left -= hide
    return total, wrong


def _key(entry, rebuilt):
    created = parse_created_at(entry['facts']['created_c']) \
        or kitchenmod._NO_DATE
    return (entry['score']['final'], created,
            kitchenmod._id_key(rebuilt.statuses[entry['id']]))


def _selected(rebuilt):
    by_id = {entry['id']: entry for entry in rebuilt.entries()}
    return [by_id[sid] for sid in rebuilt.record['outputs']['order']]


def _justified(entry, reason, rebuilt, env_args, survivors):
    """None when the recipe justifies the removal, else why not."""
    recipe = rebuilt.recipe
    tags = {name.lower() for name in entry['facts']['tags']}
    reach = recipe.pantry.network_reach
    if reason == 'pantry_excluded_tag':
        return None if tags & set(recipe.pantry.hashtags_exclude) \
            else 'no excluded hashtag on it'
    if reason == 'pantry_missing_included_tag':
        return None if recipe.pantry.hashtags_include and not (
            tags & set(recipe.pantry.hashtags_include)) \
            else 'it has an included hashtag'
    if reason.startswith('diet:'):
        promise = reason[5:]
        broken = contract.violations(
            recipe, rebuilt.statuses[entry['id']], only={promise},
            **env_args)
        return None if promise in broken else '%s holds' % promise
    if reason == 'reach_not_followed':
        return None if contract.reach_kind(reach) is not None and \
            entry['follow']['verdict'] == 'not_followed' \
            else 'the author is followed or the filter is off'
    if reason == 'heat_cut':
        weaker = survivors and _key(entry, rebuilt) > min(survivors)
        return 'a kept post is weaker' if weaker else None
    if reason == 'cluster_cap':
        if entry['score'] is None or 'cluster' not in entry:
            return 'it was never grouped'
        keep = cluster_keep(rebuilt)
        if keep is None:
            return None
        return 'the strategy keeps it' if entry['id'] in keep else None
    if reason == 'instance_cap':
        cap = contract.instance_cap(recipe)
        left = rebuilt.record['outputs'].get('instance_counts_out', {}).get(
            _host(entry), 0)
        return None if cap is not None and _host(entry) and left >= cap \
            else 'the server is under the cap'
    if reason == 'author_cap':
        caps = _caps(recipe)
        left = rebuilt.record['outputs']['author_counts_out'].get(
            _person(entry), 0)
        return None if caps and left >= min(caps) \
            else 'the person is under the cap'
    return 'not a known reason'


def evaluate_record(loaded):
    """A Tally for one loaded log. A record that is malformed, says
    something that cannot be true of itself, or whose recipe is not the
    one it hashes to is a FAIL of the ``record`` rule with the reason,
    never an exception (a failed or cancelled cook has nothing else to
    judge)."""
    tally = Tally()
    try:
        check_replayable(loaded)
        record = loaded.record
        problems = validate.consistency(record)
        tally.add('record', 1, 0)
        for problem in problems:
            tally.add('record', 0, 1, problem)
        if problems or record['outcome']['status'] \
                not in auditmod.FINISHED:
            return tally
        rebuilt = Rebuilt(loaded)
        _check_merge(tally, record, rebuilt.recipe)
        _check_variant(tally, record)
    except LogError as error:
        tally.add('record', 1, 1, str(error))
        return tally
    tally.text_unverified += len(rebuilt.unverified)
    try:
        _judge(tally, rebuilt, record)
    except (LookupError, TypeError, ValueError, AttributeError) as error:
        tally.add('record', 0, 1, 'the record could not be judged (%s)'
                  % type(error).__name__)
    return tally


def _check_variant(tally, record):
    """A cook of the A/B optimizer cooked the recipe it says: variant A is
    the original recipe and variant B the proposed one, each named by its
    hash, and the record's own recipe is the one that variant stands for.
    A record with no variant has nothing to judge."""
    found = record.get('variant')
    if found is None:
        return
    mine = record['recipe']['hash']
    named = found.get('original' if found.get('id') == 'A' else 'proposed')
    bad = (found.get('id') not in ('A', 'B') or named != mine
           or found.get('original') == found.get('proposed'))
    tally.add('variant', 1, bad, 'variant %s cooked a recipe that is not the '
              'one it names' % found.get('id'))


def _check_merge(tally, record, recipe):
    """A peek that was shown kept the promises of the merged list: the
    ids put on top came from this page's own selection, none twice, only
    the window was ordered again and its order does not rise."""
    merge = record.get('merge')
    if merge is None:
        return
    problems = smartmerge.record_violations(
        merge, record['outputs']['order'], recipe)
    tally.add('merge', 1, bool(problems), ', '.join(problems))


def _judge(tally, rebuilt, record):
    recipe = rebuilt.recipe
    env = record['env']
    kind = contract.reach_kind(recipe.pantry.network_reach)
    env_args = {
        'follow_ids': frozenset(rebuilt.follow_ids())
        if kind == 'follows' else None,
        'degrees': rebuilt.follow_degrees() if kind == 'follows' else None,
        'self_id': env['self_id'], 'native_bluesky': env['native_bluesky'],
        'sentiment': lambda status: rebuilt.sentiment.get(
            str(status.get('id') or ''))}
    selected = _selected(rebuilt)
    includes = set(recipe.pantry.hashtags_include)
    excludes = set(recipe.pantry.hashtags_exclude)
    with patched(rebuilt):
        for entry in selected:
            sid = entry['id']
            broken = contract.violations(
                recipe, rebuilt.statuses[sid], **env_args)
            tally.add('promises', 1, bool(broken),
                      '%s breaks %s' % (_tail(sid), ','.join(broken)))
            tags = {name.lower() for name in entry['facts']['tags']}
            if includes or excludes:
                bad = bool(tags & excludes) or (
                    bool(includes) and not tags & includes)
                tally.add('hashtags', 1, bad, '%s hashtags' % _tail(sid))
            if kind is not None:
                allowed = entry['follow']['verdict'] in (
                    ('follows', 'self') if kind == 'follows' else ('self',))
                tally.add('follow', 1, not allowed,
                          '%s author not followed' % _tail(sid))
        _check_kitchen(tally, rebuilt, selected)
        _check_language(tally, rebuilt)
        scored = [e for e in rebuilt.entries() if e['score'] is not None]
        protected = protected_ids(rebuilt)
        survivors = [_key(e, rebuilt) for e in scored
                     if not _removed_by(e, 'heat_cut', 'cluster_cap')
                     and e['id'] not in protected]
        for entry in rebuilt.entries():
            removal = entry['removal']
            if removal is None:
                continue
            reason = removal['reason']
            if reason.startswith('guard:'):
                tally.add('guard', 1, 1, '%s dropped by the guard (%s)' % (
                    _tail(entry['id']), reason[6:]))
                continue
            if reason == 'viewer_hide':
                tally.unverifiable += 1
                continue
            problem = _justified(entry, reason, rebuilt, env_args, survivors)
            tally.add('removal_reasons', 1, problem is not None,
                      '%s %s: %s' % (_tail(entry['id']), reason, problem))
    tally.add('guard', record['summary']['guard_checked'], 0)


def _relevance_map(rebuilt):
    """{post id: relevance} recomputed from the recipe's focus and the
    words of the posts that reached the order (not cut by the grouping or
    heat); None when the recipe has no focus, False when the words of the
    posts are not all in the record."""
    recipe = rebuilt.recipe
    keywords = relevancemod.focus_keywords(recipe.kitchen)
    if not keywords:
        return None
    if not rebuilt.words_whole():
        return False
    # The database the cook had: evaluate runs no stage, so without this only
    # trigrams expand and a correct page would be judged wrong.
    relevancemod.ensure_synonyms()
    corpus = [rebuilt.statuses[e['id']] for e in rebuilt.entries()
              if e['score'] is not None
              and not _removed_by(e, 'cluster_cap', 'heat_cut')]
    found = relevancemod.relevance_scores(
        corpus, keywords, recipe.kitchen.active_focus_weights,
        fuzzy=recipe.kitchen.enable_fuzzy_matching)
    if corpus and not relevancemod.matched(found):
        # No post matched the focus: the page keeps the recipe's order.
        return None
    return found


def _check_order(tally, rebuilt, selected):
    recipe = rebuilt.recipe
    record = rebuilt.record
    statuses = [rebuilt.statuses[e['id']] for e in selected]
    found = _relevance_map(rebuilt)
    if found is False:
        tally.unverifiable += 1
        return
    if found is None:
        scores = {e['id']: e['score']['final'] for e in selected}
        again = kitchenmod.order_statuses(statuses, scores,
                                          recipe.kitchen.base_sort)
        wanted = recipe.kitchen.base_sort
    else:
        again = kitchenmod.order_statuses(statuses, found, 'score')
        wanted = 'relevance to the focus'
    tally.add('order', 1, [str(s.get('id') or '') for s in again]
              != record['outputs']['order'], 'the order is not %s' % wanted)
    if found is None:
        return
    mine = [e for e in rebuilt.entries() if e['score'] is not None
            and not _removed_by(e, 'cluster_cap', 'heat_cut')]
    wrong = sum(1 for e in mine
                if e['score'].get('relevance') != found[e['id']])
    tally.add('relevance', 1, wrong, '%d posts have a relevance that is not '
              'the cosine of their words with the focus' % wrong)
    shown = [found[e['id']] for e in selected]
    rising = any(a < b for a, b in zip(shown, shown[1:], strict=False))
    tally.add('relevance', 1, rising,
              'the page is not non-increasing by relevance')


def _check_cluster(tally, rebuilt):
    recipe = rebuilt.recipe
    page = rebuilt.record.get('cluster')
    mods = _mods(recipe, 'similarity_cluster')
    scored = [e for e in rebuilt.entries() if e['score'] is not None]
    clustered, ungrouped = clustered_entries(rebuilt)
    cut = [e for e in scored if _removed_by(e, 'cluster_cap')]
    if not mods:
        tally.add('cluster', 1, bool(cut), 'a post was cut by a grouping '
                  'the recipe does not have')
        return
    if page is None:
        tally.add('cluster', 1, 1, 'the recipe groups posts and the record '
                  'has no grouping')
        return
    if page['status'] != 'ok':
        # Nothing may have been cut, and "too few" must be true. A post
        # outside a D4 subset is never grouped, so it cannot be cut.
        short = page['status'] == 'skipped' and page['n'] >= \
            clustermod.MIN_POSTS
        tally.add('cluster', 1, bool(cut) or short,
                  'the grouping did not run (%s) but posts were cut or it '
                  'had enough posts' % page['status'])
        return
    if not rebuilt.words_whole():
        tally.unverifiable += 1
        return
    count = len(scored)
    limit = cluster_limit(rebuilt)
    expected = min(count, limit) if limit is not None else count
    groups = {e['cluster']['id'] for e in clustered}
    shape = (len(clustered) == expected
             and len(ungrouped) == count - expected
             and page['n'] == len(clustered)
             and page['k'] == clustermod.group_count(len(clustered))
             and len(groups) <= page['k'])
    tally.add('cluster', 1, not shape, 'the groups are not the k of the '
              'recipe, or a post has the wrong grouping')
    keep = cluster_keep(rebuilt)
    spared = getattr(rebuilt, 'cluster_spared', set())
    if 'protected_kept' in page:
        tally.add('cluster', 1, page['protected_kept'] != len(spared),
                  'the grouping protected count is not the posts the '
                  'strategy leaves out')
    per = clustermod.max_per_cluster(mods[0].max_per_cluster)
    group_of = {e['id']: e['cluster']['id'] for e in clustered}
    extra = {}
    for sid in spared:
        group = group_of.get(sid)
        if group is not None:
            extra[group] = extra.get(group, 0) + 1
    over = {}
    for e in clustered:
        if not _removed_by(e, 'cluster_cap'):
            group = e['cluster']['id']
            over[group] = over.get(group, 0) + 1
    tally.add('cluster', 1, any(
        n > per + extra.get(group, 0) for group, n in over.items()),
        'a group keeps more than %d posts' % per)
    again = keep is not None and {e['id'] for e in scored} - keep != {
        e['id'] for e in cut}
    tally.add('cluster', 1, keep is None or again,
              'the posts cut are not the ones the strategy leaves out')


def _pre_floor_score(entry, status, recipe, now, connection):
    """A post's score as the kitchen made it before any freshness floor:
    base times every freshness factor, plus the Connections bonus scaled by
    the freshness factors listed after it. *connection* is the index of the
    one connection modifier.

    Only zero-ness is judged, and every other factor (sentiment, trending)
    is positive, so they do not enter."""
    score = float(entry['score']['base'])
    bonus = float(entry['score'].get('connection') or 0.0)
    for index, mod in enumerate(recipe.kitchen.modifiers):
        if mod.type != 'freshness':
            continue
        factor = kitchenmod.freshness_factor(status, mod, now, False)
        if factor is None:
            continue
        score *= factor
        if index > connection:
            bonus *= factor
    return score + bonus


def _check_floor(tally, rebuilt):
    """"Favor Fresh Posts" raises a factor under 0.2 exactly when the
    recipe also has "Boost Trending Topics", or the page's scores were all
    zero because freshness faded every post (the fallback), and says so.
    Whether the fallback was due is worked out here from the base scores
    and the dates of the record, with no floor."""
    recipe = rebuilt.recipe
    mods = _mods(recipe, 'freshness')
    fallback = bool(rebuilt.record.get('fresh_fallback'))
    if not mods:
        if fallback:
            tally.add('floor', 1, 1, 'the page used the freshness fallback '
                      'and the recipe has no "Favor Fresh Posts"')
        return
    now = datetime.fromisoformat(rebuilt.record['clock']['now_utc'])
    scored = [e for e in rebuilt.entries() if e['score'] is not None]
    connections = [index for index, mod in enumerate(recipe.kitchen.modifiers)
                   if mod.type == 'connection']
    if scored and connections:
        if len(connections) == 1:
            # The snapshot keeps the modifier order, so the score before the
            # floor is exact: base x freshness, plus the bonus scaled by the
            # freshness listed after it.
            needed = (not kitchenmod.has_trending(recipe)
                      and any(entry['score']['base'] > 0 for entry in scored)
                      and all(_pre_floor_score(
                          entry, rebuilt.statuses[entry['id']], recipe, now,
                          connections[0]) == 0 for entry in scored))
            tally.add('floor', 1, fallback != needed,
                      'the freshness fallback is %s, and the ordered scores '
                      'say it %s be' % ('recorded' if fallback
                                        else 'not recorded',
                                        'must not' if fallback else 'must'))
        else:
            tally.add('floor', 1, 0, 'not judged: several Connections '
                      'modifiers, whose bonuses are recorded as one sum')
    elif scored:
        rows = [(e['score']['base'], contract.expected_fresh_factor(
            rebuilt.statuses[e['id']], recipe, now, False)) for e in scored]
        tally.add('floor', 1, fallback != contract.fresh_fallback_wanted(
            recipe, rows), 'the freshness fallback is %s, and the scores '
            'say it %s be' % ('recorded' if fallback else 'not recorded',
                              'must not' if fallback else 'must'))
    elif fallback:
        # A claim with no scored post to base it on is as wrong as one the
        # scores do not support (a page that scored nothing used no floor).
        tally.add('floor', 1, 1, 'the page used the freshness fallback and '
                  'scored no post')
    trending = kitchenmod.has_trending(recipe) or fallback
    for entry in rebuilt.entries():
        if entry['score'] is None:
            continue
        status = rebuilt.statuses[entry['id']]
        wanted = None
        for mod in mods:
            factor = kitchenmod.freshness_factor(status, mod, now, trending)
            if factor is not None:
                wanted = factor if wanted is None else wanted * factor
        wanted = 1.0 if wanted is None else wanted
        lifted = trending and any(
            kitchenmod.floor_applied(status, mod, now) for mod in mods)
        score = entry['score']
        bad = (score['fresh'] != wanted
               or bool(score.get('fresh_floor')) != bool(lifted)
               or (trending and len(mods) == 1
                   and not contract.floor_holds(True, score['fresh'], lifted)))
        tally.add('floor', 1, bad, '%s: freshness %r, floor %s' % (
            _tail(entry['id']), score['fresh'], score.get('fresh_floor')))


def _check_language(tally, rebuilt):
    """A post with no declared language that was judged was judged on a
    guess of 'en' (VADER) or 'pt' (LeIA) with a probability of at least
    ``langguess.MIN_P`` and at least ``MIN_CHARS`` characters of text."""
    engines = {'en': 'vader', 'pt': 'leia'}
    for entry in rebuilt.entries():
        sent = entry['sent']
        facts = entry['facts']
        if sent is None or sent['score'] is None or facts.get('lang'):
            continue
        found = facts.get('lang_guess')
        bad = found is None or found['p'] < langguess.MIN_P \
            or engines.get(found['lang']) != sent['engine']
        if not bad:
            if entry['id'] in rebuilt.unreliable:
                bad = facts['text_len'] < langguess.MIN_CHARS
            else:
                bad = len(langguess.visible_text(
                    rebuilt.statuses[entry['id']])) < langguess.MIN_CHARS
        tally.add('language', 1, bad, '%s judged on a guess that does not '
                  'pass the gates' % _tail(entry['id']))


def _check_kitchen(tally, rebuilt, selected):
    record = rebuilt.record
    recipe = rebuilt.recipe
    _check_order(tally, rebuilt, selected)
    _check_cluster(tally, rebuilt)
    _check_floor(tally, rebuilt)
    scored = [e for e in rebuilt.entries() if e['score'] is not None]
    if _mods(recipe, 'heat'):
        cut = sum(1 for e in scored if _removed_by(e, 'heat_cut'))
        # The grouping runs before heat: heat judges what is left of it.
        left = sum(1 for e in scored if not _removed_by(e, 'cluster_cap'))
        want, wrong = _heat_expected(recipe, left, record.get('heat'))
        tally.add('heat', 1, cut != want or bool(wrong),
                  wrong or 'heat removed %d, floor(P_used*n/100) is %d'
                  % (cut, want))
    _check_fire(tally, selected)
    caps = _caps(recipe)
    if caps:
        mine = {}
        for entry in selected:
            mine[_person(entry)] = mine.get(_person(entry), 0) + 1
        _check_cap(
            tally, record, selected, mine, record['params']['author_counts_in'],
            record['outputs']['author_counts_out'], min(caps), _person,
            lambda person, count, spared, cap: '%s has %d%s, cap %d' % (
                _tail(person), count,
                ' (+%d protected)' % spared if spared else '', cap))
    _check_instance_cap(tally, rebuilt, selected)


def _page_percentile(values, percent):
    ordered = sorted(values)
    rank = percent / 100.0 * (len(ordered) - 1)
    low, high = int(math.floor(rank)), int(math.ceil(rank))
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def _check_fire(tally, selected):
    """The Hot badge, in both directions: a post wears it when its score is
    above the 90th percentile of the scores of the page, and not otherwise.
    A record from before the badge has none to judge."""
    if not selected or not any('fire' in (e['score'] or {})
                               for e in selected):
        return
    finals = [e['score']['final'] for e in selected]
    # A page whose scores are all equal has no post that stands out.
    threshold = (None if min(finals) == max(finals)
                 else _page_percentile(finals, 90))
    for entry in selected:
        flag = entry['score'].get('fire')
        wanted = threshold is not None and entry['score']['final'] > threshold
        tally.add('fire', 1, flag is not wanted,
                  '%s %s the Hot badge, its score is %s the 90th percentile'
                  % (_tail(entry['id']),
                     'has' if flag else 'lacks',
                     'above' if wanted else 'not above'))


def _protected(record):
    """The ids a recomposition spared through its ranking cuts (D6).

    They count toward the caps but are never removed for them, so a page
    may legitimately hold more than ``max_per`` of a person or a server.
    An ordinary cook has none."""
    meta = record.get('recomposition')
    if not isinstance(meta, dict):
        return frozenset()
    return frozenset(str(sid) for sid in meta.get('protected_ids') or ()
                     if sid)


def _check_cap(tally, record, selected, mine, before, out, cap,
               key_of, describe):
    """One cap dimension, for one page: the unprotected posts selected here
    fit what the cap leaves (``cap - before``); protected posts are the only
    way over it, and the counts the record publishes must still be the ones
    selected."""
    spared = {}
    for entry in selected:
        key = key_of(entry)
        if key and entry['id'] in _protected(record):
            spared[key] = spared.get(key, 0) + 1
    for key, count in mine.items():
        total = before.get(key, 0) + count
        budget = max(0, cap - before.get(key, 0))
        unprotected = count - spared.get(key, 0)
        tally.add('cap', 1, unprotected > budget or out.get(key) != total,
                  describe(key, unprotected, spared.get(key, 0), cap))


def _check_instance_cap(tally, rebuilt, selected):
    cap = contract.instance_cap(rebuilt.recipe)
    if cap is None:
        return
    record = rebuilt.record
    mine = {}
    for entry in selected:
        if _host(entry):
            mine[_host(entry)] = mine.get(_host(entry), 0) + 1
    _check_cap(
        tally, record, selected, mine,
        record['params'].get('instance_counts_in', {}),
        record['outputs'].get('instance_counts_out', {}), cap, _host,
        lambda host, count, spared, cap: 'a server has %d%s, cap %d' % (
            count, ' (+%d protected)' % spared if spared else '', cap))


def dedupe_pages(pages):
    """The pages of one cook with one log per (cook, page, hop): a page
    cooked twice (a retry) counts once, by the latest log."""
    latest = {}
    for loaded in pages:
        record = loaded.record
        key = (record['cook_id'], record['page_index'], record['hop'])
        mine = (loaded.timestamp, loaded.path)
        if key not in latest or mine > (latest[key].timestamp,
                                        latest[key].path):
            latest[key] = loaded
    return sorted(latest.values(), key=lambda p: (
        p.record['page_index'], p.record['hop']))


def evaluate_cook(pages):
    """Add the check that spans a cook: the cap holds over all of its
    pages together. *pages* are the loaded logs of one cook (a page cooked
    twice counts once, by its latest log). A cook whose record cannot be
    read is a FAIL of the ``record`` rule; one that was cancelled is no
    page of the cook."""
    tally = Tally()
    recipe = None
    per_person = {}
    per_host = {}
    per_spared = {}
    per_host_spared = {}
    for loaded in dedupe_pages(pages):
        mine = evaluate_record(loaded)
        tally.merge(mine)
        record = loaded.record
        if record['outcome']['status'] not in auditmod.SHOWN \
                or mine.violations['record']:
            continue
        try:
            recipe = recipe or recipe_of(record)
        except LogError:
            continue
        for entry in record['posts']:
            if entry['removal'] is None:
                person = _person(entry)
                per_person[person] = per_person.get(person, 0) + 1
                if entry['id'] in _protected(record):
                    per_spared[person] = per_spared.get(person, 0) + 1
                if _host(entry):
                    per_host[_host(entry)] = per_host.get(
                        _host(entry), 0) + 1
                if entry['id'] in _protected(record) and _host(entry):
                    per_host_spared[_host(entry)] = per_host_spared.get(
                        _host(entry), 0) + 1
    _note_unmarked_peeks(tally, dedupe_pages(pages))
    caps = _caps(recipe) if recipe else []
    for person, count in per_person.items():
        if caps:
            unprotected = count - per_spared.get(person, 0)
            spared = per_spared.get(person, 0)
            tally.add('cap', 1, unprotected > min(caps),
                      '%s has %d%s over the cook, cap %d' % (
                          _tail(person), unprotected,
                          ' (+%d protected)' % spared if spared else '',
                          min(caps)))
    cap = contract.instance_cap(recipe) if recipe else None
    for host, count in per_host.items():
        if cap is not None:
            unprotected = count - per_host_spared.get(host, 0)
            spared = per_host_spared.get(host, 0)
            tally.add('cap', 1, unprotected > cap,
                      'a server has %d%s over the cook, cap %d' % (
                          unprotected,
                          ' (+%d protected)' % spared if spared else '', cap))
    return tally


def _note_unmarked_peeks(tally, pages):
    """A peek whose posts were shown but whose log still says ``peek``
    (the write that marks it ``shown`` was dropped, say at quit): the
    counts of a later page of the cook start from the ones the peek ended
    with, which only happens when its posts went on screen."""
    records = [loaded.record for loaded in pages if loaded.record
               and not validate.structure(loaded.record)]
    for record in records:
        if record['outcome']['status'] != 'peek' \
                or not record['outputs']['order']:
            continue
        out = record['outputs']['author_counts_out']
        if out == record['params']['author_counts_in']:
            continue
        if any(other is not record and other['params'][
                'author_counts_in'] == out for other in records):
            tally.notes.append(
                'a peek page (%d) looks shown but is not marked so'
                % record['page_index'])


def group_cooks(loaded_list, rejects=None):
    """{(recipe hash, cook id): [loaded, ...]} of the readable audit
    records, pages in order, a page cooked twice once. A log with no audit
    record (v1) is skipped; one whose record cannot be read is appended to
    *rejects* as (loaded, why) when given."""
    cooks = {}
    for loaded in loaded_list:
        record = loaded.record
        if record is None:
            continue
        why = structure_problem(record)
        if why:
            if rejects is not None:
                rejects.append((loaded, why))
            continue
        key = (record['recipe']['hash'], record['cook_id'])
        cooks.setdefault(key, []).append(loaded)
    for key, pages in cooks.items():
        cooks[key] = dedupe_pages(pages)
    return cooks


def reject_tally(rejects):
    """A Tally holding one ``record`` FAIL for each log that could not be
    read."""
    tally = Tally()
    for loaded, why in rejects:
        tally.add('record', 1, 1, '%s: %s' % (
            os.path.basename(loaded.path), why))
    return tally
