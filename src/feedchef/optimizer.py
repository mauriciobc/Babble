# SPDX-License-Identifier: GPL-3.0-or-later
"""The A/B optimizer: a recipe tries one suggested change on some refreshes,
and keeps it only if it did better (no widgets, standard library only; every
function is pure and the choices are deterministic).

moshidon's plan (``feed_chef_improvements.md``, 5): "after 10 uses, if the
quality is under 0.5, suggest an adjustment, apply it with the reader's
permission and watch; if it improved keep it, else revert". Here:

* **What it measures.** The reward of a cook is the ``arm_reward`` of its
  first page (below): the nDCG of raw public engagement (favourites, boosts,
  replies — never the reader's own actions) over the shown top ten posts,
  with no freshness fade from either recipe and, on a recomposition refresh,
  over the new (unprotected) posts only. One fade-free, order-aware
  yardstick for both arms: a longer fade cannot win on identical posts, a
  better order scores higher, and a refresh that changed almost nothing is
  no sample. A change that only hides more of the least engaging posts (a
  hotter ``heat`` step) cannot be told apart by it either way, so a proposal
  that is only a heat change is never made (``propose`` skips it; the change
  stays one-click advice).
* **Proposal.** ``propose`` turns one advice recommendation (one that has
  edits) into a state in the phase ``proposed``. The state holds the *edits*
  and the *undo* of the change, not whole recipes: variant B is built at cook
  time by applying the edits to the recipe the reader has *now*, so what a
  refresh changes by itself (a fading focus, More Like This) is never frozen
  or lost. Nothing runs until the reader accepts (``accept``).
* **Identity.** The experiment belongs to a recipe by its ``identity``: the
  recipe's hash without the fields a refresh rewrites (the focus: keywords,
  weights, hashtags, strength) and without its name. Changing anything else
  aborts it.
* **Trials.** While ``running``, each refresh asks ``next_cook`` which recipe to
  cook, A or B, by Thompson sampling (a Beta(1 + reward sum, 1 + n − reward
  sum) draw per arm — a reward in 0..1 is a fractional success — seeded from
  the recorded seed and the number of cooks so far, so the choice is a pure
  function of the state and survives a restart). Each arm is guaranteed
  ``MIN_ARM`` scored cooks within the ``trials`` (at least 4, at most 50;
  20 by default). Only the first page of a refresh cook counts
  (``score_of``): a peek or a load-more never consumes a trial (the engine
  records no variant for them). A cook with no sample — a recomposition that
  left fewer than ``MIN_NEW_POSTS`` new posts — is skipped: it costs one of
  the fixed budget's trials and is logged, but feeds neither arm.
* **Verdict.** The budget is fixed: after ``trials`` cooks the experiment
  ends, whatever the samples say. B is kept only when, over the paired
  cooks (the i-th scored cook of an arm pairs with the i-th scored cook
  of the other, in log order), it wins a strict majority and the mean
  paired reward difference reaches ``MARGIN`` — a relative verdict, so
  two equally mediocre arms tie and revert. Ties, not-better and margin
  failures revert (``not better``); a budget spent without enough scored
  cooks per arm or without a single pair to compare ends
  ``inconclusive``. Every outcome but ``better`` puts the recipe back as
  it was. ``result_recipe`` is the current recipe with the edits applied.
* **Off.** ``turn_off`` ends the experiment in any phase. ``restore`` puts the
  change back (the undo, applied to the current recipe) when the recipe is
  the original or the kept variant, and refuses when the reader has edited
  it since.
* **Versions.** The state's ``v`` is the version of the measure. A stored
  version 2 state is read through ``migrate``: history that already ended
  stays history untouched; an experiment still ``proposed`` or ``running``
  ends ``aborted`` with the honest outcome ``aborted-upgrade`` (the measure
  changed), which the page announces once.
* **Cooks.** The recipe a variant cook cooks is A or B and the audit record
  says which (``cook_tag`` goes to ``process_feed(variant=...)``): the
  ``variant`` rule of the audit's ``evaluate`` checks that the record's recipe
  is the one the variant names.

**Where the state lives.** In a sidecar beside the recipes
(``storage.FeedRecipeStorage.load_optimizer``), never in the recipe: a share
link is made from the recipe alone, so the state cannot leak into one, and a
lost or corrupt sidecar only ends an experiment (``validate`` returns None).
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import random
import re
from typing import Any, NamedTuple

from . import quality, recipeedit
from .audit import recipe_hash
from .recipe import FeedRecipe, recipe_to_dict

VERSION = 3
# Cooks of an experiment, and the range a stored experiment may have:
# each arm needs MIN_ARM scored cooks, and a long one is a state nobody
# made. 20 cooks: with a paired verdict that needs MIN_ARM per arm, a
# majority and a margin, fewer would end inconclusive before it could say
# anything; the reader is told the experiment compares where posts with
# public engagement land, not "better".
TRIALS = 20
MIN_TRIALS, MAX_TRIALS = 4, 50
# B is kept only when each arm has at least this many scored cooks, it
# wins a strict majority of the paired cooks, and the mean paired reward
# difference (B − A) reaches this. Rewards are nDCG in 0..1, so the
# margin is a fifth of the scale — a relative verdict, never an absolute
# threshold: two equally mediocre field feeds tie and revert.
MIN_ARM = 4
MARGIN = 0.05
# The outcome an experiment still proposed/running at version 2 gets when
# the state migrates (the measure changed; see ``migrate``).
UPGRADE_OUTCOME = 'aborted-upgrade'

PROPOSED = 'proposed'
RUNNING = 'running'
KEPT = 'kept'
REVERTED = 'reverted'
DECLINED = 'declined'
OFF = 'off'
ABORTED = 'aborted'
PHASES = (PROPOSED, RUNNING, KEPT, REVERTED, DECLINED, OFF, ABORTED)
ENDED = (KEPT, REVERTED, DECLINED, OFF, ABORTED)
# What a refresh rewrites by itself, and a name: not part of whose
# experiment it is.
_VOLATILE = ('active_focus_keywords', 'active_focus_weights',
             'active_focus_hashtags', 'active_focus_strength')


class Plan(NamedTuple):
    arm: str                       # 'A' or 'B'
    recipe: FeedRecipe             # what to cook
    tag: dict[str, Any] | None     # for process_feed(variant=): None: no test


def identity(recipe: FeedRecipe) -> str:
    """sha256 of the recipe without its name and the focus a refresh
    rewrites: what makes an experiment belong to a recipe."""
    data = recipe_to_dict(recipe)
    data['meta'].pop('name', None)
    for key in _VOLATILE:
        data['kitchen'].pop(key, None)
    text = json.dumps(data, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def seed_of(recipe: FeedRecipe, recommendation_id: str) -> int:
    """The default seed of an experiment: 31 bits of a hash of the recipe
    and the change, so the same proposal draws the same arms."""
    digest = hashlib.sha256(('%s|%s' % (identity(recipe),
                                        recommendation_id)).encode('utf-8'))
    return int(digest.hexdigest()[:8], 16) & 0x7FFFFFFF


def testable(rec) -> bool:
    """Whether the optimizer may try a recommendation: it has edits, and it
    is not only a heat change (hiding more of the least engaging raises the
    score of what is shown by construction, so the test could not say
    anything)."""
    return bool(rec.edits) and not rec.manual and any(
        edit.field != 'heat' for edit in rec.edits)


def propose(recipe: FeedRecipe, recommendations, *, seed: int | None = None,
            trials: int = TRIALS) -> dict[str, Any] | None:
    """The state that proposes the first recommendation (the list is most
    severe first) the optimizer can test, or None. Nothing is applied.
    *trials* is between ``MIN_TRIALS`` and ``MAX_TRIALS`` (ValueError
    otherwise: each arm needs its cooks)."""
    if isinstance(trials, bool) or not isinstance(trials, int) \
            or not MIN_TRIALS <= trials <= MAX_TRIALS:
        raise ValueError('trials must be a whole number from %d to %d'
                         % (MIN_TRIALS, MAX_TRIALS))
    for rec in recommendations:
        if not testable(rec):
            continue
        try:
            done = recipeedit.apply_edits(recipe, rec.edits)
        except ValueError:
            continue
        if recipe_to_dict(done.recipe) == recipe_to_dict(recipe):
            continue
        return {
            'v': VERSION, 'phase': PROPOSED, 'recipe_id': recipe.id,
            'seed': seed_of(recipe, rec.id) if seed is None else int(seed),
            'trials': trials,
            'change': {'id': rec.id, 'field': rec.field,
                       'current': rec.current, 'suggested': rec.suggested},
            'edits': recipeedit.edits_to_json(rec.edits),
            'undo': recipeedit.edits_to_json(done.undo),
            'identity': identity(recipe),
            'variant_identity': identity(done.recipe),
            'arms': {'A': {'n': 0, 'sum': 0.0}, 'B': {'n': 0, 'sum': 0.0}},
            'log': [], 'outcome': None}
    return None


def phase(state: dict[str, Any] | None) -> str:
    return OFF if not state else state['phase']


def accept(state: dict[str, Any]) -> dict[str, Any]:
    """The reader's permission: a proposal starts running. Any other phase
    is returned as it is (no permission is ever implied)."""
    return {**state, 'phase': RUNNING} if state['phase'] == PROPOSED else state


def decline(state: dict[str, Any]) -> dict[str, Any]:
    """The reader said no: the state is kept (so the same change is not
    proposed again) and nothing ever runs."""
    return {**state, 'phase': DECLINED} if state['phase'] == PROPOSED else state


def done(state: dict[str, Any]) -> int:
    return len(state['log'])


def _deficit(state: dict[str, Any], arm: str) -> int:
    return max(0, MIN_ARM - state['arms'][arm]['n'])


def _successes(stats: dict[str, Any]) -> float:
    """A Beta draw's successes so far: the arm's reward sum (a reward in
    0..1 is a fractional success); a v2 history counts its wins."""
    return stats.get('sum', stats.get('wins', 0))


def choose(state: dict[str, Any]) -> str:
    """The arm of the next cook: forced when the cooks left are only enough
    to give each arm its ``MIN_ARM``, else a seeded Thompson draw. A pure
    function of the state. (The draw only picks arms; the verdict itself is
    the paired majority and margin, never a rate.)"""
    left = state['trials'] - done(state)
    if left <= _deficit(state, 'A') + _deficit(state, 'B'):
        return 'A' if _deficit(state, 'A') >= _deficit(state, 'B') else 'B'
    rng = random.Random('%d:%d' % (state['seed'], done(state)))
    arms = state['arms']
    draws = {arm: rng.betavariate(1 + _successes(arms[arm]),
                                  1 + arms[arm]['n']
                                  - _successes(arms[arm]))
             for arm in 'AB'}
    return 'B' if draws['B'] > draws['A'] else 'A'


def variant_of(state: dict[str, Any], recipe: FeedRecipe) -> FeedRecipe:
    """B: *recipe* (the reader's recipe now) with the change made."""
    return recipeedit.apply_edits(
        recipe, recipeedit.edits_from_json(state['edits'])).recipe


def next_cook(state: dict[str, Any] | None, recipe: FeedRecipe
              ) -> tuple[dict[str, Any] | None, Plan]:
    """The state and the plan for a refresh of *recipe* (the one the reader
    has now). Not running: cook *recipe*, untagged. Running but the recipe
    is not the one the experiment started from (its identity changed: the
    reader edited it) or B cannot be made of it: the experiment ends,
    aborted, and the recipe is cooked as it is."""
    if not state or state['phase'] != RUNNING:
        return state, Plan('A', recipe, None)
    try:
        if identity(recipe) != state['identity']:
            raise ValueError('edited')
        variant = variant_of(state, recipe)
    except ValueError as error:
        return ({**state, 'phase': ABORTED, 'outcome': str(error)},
                Plan('A', recipe, None))
    arm = choose(state)
    tag = {'id': arm, 'seed': state['seed'], 'n': done(state),
           'original': recipe_hash(recipe), 'proposed': recipe_hash(variant)}
    return state, Plan(arm, recipe if arm == 'A' else variant, tag)


# Reader outcomes (the journal in decisionlog): a trial can be rewarded
# by what the reader then did with the top of the page instead of by
# engagement counts. READER_MIN_COOKS cooks per arm are required before
# the rates mean anything; below that the quality proxy stands.
READER_MIN_COOKS = 20
READER_ACTIONS = ('favourite', 'bookmark', 'reblog')


def reader_rate(actions, records) -> dict[str, Any] | None:
    """Per-arm reader-action rate over the top 10 shown posts, or None.

    *actions* are journal entries (decisionlog.read_actions); *records*
    are audit records carrying a variant tag. An action counts for the
    cook it was journalled under (its cook_id) when that cook showed
    the post among its first ten (page 0, rank < 10). Returns
    ``{'A': rate, 'B': rate, 'cooks': {'A': n, 'B': n}}`` only when each
    arm has at least ``READER_MIN_COOKS`` cooks in *records*; else None
    (the caller falls back to the engagement-based quality score, and
    says so). Rates are per cook-instance: the same post shown by two
    cooks counts for each cook that showed it.
    """
    acted = {(str(a.get('cook_id') or ''), str(a.get('post_id') or ''))
             for a in actions or ()
             if a.get('action') in READER_ACTIONS}
    per_arm: dict[str, dict[str, Any]] = {}
    for record in records or ():
        tag = record.get('variant') or {}
        arm = tag.get('id') if isinstance(tag, dict) else None
        if arm not in ('A', 'B') or record.get('page_index') != 0:
            continue
        if (record.get('outcome') or {}).get('status') not in ('ok', 'shown'):
            continue
        cook_id = str(record.get('cook_id') or '')
        slot = per_arm.setdefault(arm, {'cooks': set(), 'shown': 0,
                                        'acted': 0})
        slot['cooks'].add(cook_id)
        for entry in record.get('posts') or ():
            rank = entry.get('rank')
            if rank is None or rank < 0 or rank >= 10 \
                    or entry.get('removal') is not None:
                continue
            slot['shown'] += 1
            # Journalled post ids are content ids (the boosted post's),
            # so match on cid first, entry id as fallback.
            if (cook_id, str(entry.get('cid') or entry.get('id') or '')) \
                    in acted:
                slot['acted'] += 1
    if any(len(per_arm.get(arm, {}).get('cooks', ())) < READER_MIN_COOKS
           or not per_arm.get(arm, {}).get('shown') for arm in ('A', 'B')):
        return None
    return {
        **{a: per_arm[a]['acted'] / per_arm[a]['shown']
           for a in ('A', 'B')},
        'cooks': {a: len(per_arm[a]['cooks']) for a in ('A', 'B')},
    }


def score_of(records, tag: dict[str, Any] | None) -> float | None:
    """The reward of a refresh cook: the v2 ``arm_reward`` of its first
    page (page 0, hop 0, shown) when that page carries *tag* as its
    variant; None otherwise (a peek, a load-more, a cancelled or failed
    page, another cook's page, a page that shows nothing) or when the cook
    is no sample (a recomposition that left fewer than ``MIN_NEW_POSTS``
    new posts: it is skipped, never counted for an arm)."""
    return arm_reward(records, tag)


# -- WP4 v2 reward: public engagement + shown order, no reader actions -------
# Raw public engagement weights (the same fav/boost/reply values the quality
# score starts from, BEFORE any freshness/trending fade). Both arms are scored
# with this one yardstick, so a longer fade can no longer win on identical
# posts (finding A1). 5a: the reader's own favourite/bookmark/boost actions are
# deliberately not read here; reader_rate stays dormant until a later phase.
RAW_FAV, RAW_REBLOG, RAW_REPLY = 1.0, 2.5, 1.5
TOP_K = 10          # discount only the first k shown posts
MIN_NEW_POSTS = 5   # a refresh with fewer new/unprotected posts is no sample


def _raw_engagement(entry: dict[str, Any]) -> float:
    facts = entry.get('facts') or {}
    fav = quality.count_of(facts.get('fav'))[0]
    reblog = quality.count_of(facts.get('reblog'))[0]
    reply = quality.count_of(facts.get('reply'))[0]
    return fav * RAW_FAV + reblog * RAW_REBLOG + reply * RAW_REPLY


def _shown_topk(record: dict[str, Any], k: int) -> list[dict[str, Any]]:
    """The shown, non-removed top-k post entries of one page, in rank order."""
    entries = [e for e in (record.get('posts') or ())
               if e.get('removal') is None
               and isinstance(e.get('rank'), int)
               and not isinstance(e['rank'], bool)
               and 0 <= e['rank'] < k]
    return sorted(entries, key=lambda e: e['rank'])


def _scored_population(record: dict[str, Any], entries: list[dict[str, Any]]
                       ) -> tuple[list[dict[str, Any]], bool]:
    """(posts the reward is computed over, is a recomposition).

    A recomposition scores only the new/unprotected posts (the ones both arms
    did not already hold on screen); an ordinary first page has no protected
    set and scores everything shown.
    """
    meta = record.get('recomposition') or {}
    new_ids = meta.get('new_ids')
    protected = {str(x) for x in (meta.get('protected_ids') or ())}

    def cid(e):
        return str(e.get('cid') or e.get('id') or '')

    if new_ids is not None:
        wanted = {str(x) for x in new_ids}
        pop = [e for e in entries if cid(e) in wanted]
        return pop, True
    if protected:
        pop = [e for e in entries if cid(e) not in protected]
        return pop, True
    return entries, False


def _dcg(values: list[float]) -> float:
    return sum(v / math.log2(i + 2) for i, v in enumerate(values))


def arm_reward_for_record(record: dict[str, Any], *, k: int = TOP_K,
                          min_new: int = MIN_NEW_POSTS
                          ) -> dict[str, Any] | None:
    """The order-aware reward of one shown page: nDCG of raw engagement over
    the scored (new) posts, 0..1. None when the cook contributes no sample:
    a recomposition refresh with fewer than ``min_new`` new/unprotected posts
    (finding A4), or a page with no shown posts. All-zero engagement is a valid
    sample with reward 0.0 (both arms tie on a dead page)."""
    entries = _shown_topk(record, k)
    if not entries:
        return None
    pop, is_recomp = _scored_population(record, entries)
    if is_recomp and len(pop) < min_new:
        return None
    values = [_raw_engagement(e) for e in pop]
    if not values:
        return None
    ideal = sorted(values, reverse=True)
    idcg = _dcg(ideal)
    reward = (_dcg(values) / idcg) if idcg > 0 else 0.0
    return {'reward': reward, 'n': len(pop), 'new_only': is_recomp,
            'dcg': _dcg(values), 'idcg': idcg}


def arm_reward(records, tag: dict[str, Any] | None, *, k: int = TOP_K,
               min_new: int = MIN_NEW_POSTS) -> float | None:
    """The v2 reward of a tagged first-page cook, or None when it is not a
    scorable experiment page / has too few new posts. Selects the record the
    same way ``score_of`` does (page 0, hop 0, shown, matching variant)."""
    if not tag:
        return None
    for record in records:
        if (record.get('page_index') == 0 and not record.get('hop')
                and (record.get('outcome') or {}).get('status') in ('ok', 'shown')
                and record.get('variant') == tag):
            found = arm_reward_for_record(record, k=k, min_new=min_new)
            return None if found is None else found['reward']
    return None


def record_result(state: dict[str, Any], tag: dict[str, Any] | None,
                  reward: float | None) -> dict[str, Any]:
    """The cook of *tag* finished with the arm reward *reward* (0..1), or
    None when it is no sample: a recomposition with fewer than
    ``MIN_NEW_POSTS`` new posts is skipped — it costs one of the fixed
    budget's trials (a log entry, so it is observable and the experiment
    cannot wait for samples forever), but feeds neither arm and never
    advances a pair. A tag that is not the next cook of a running
    experiment (stale: the cook was superseded, the experiment ended) and
    a reward that is neither None nor a finite number change nothing.
    After the last trial the verdict is made."""
    if reward is not None and (isinstance(reward, bool)
                               or not isinstance(reward, (int, float))
                               or not math.isfinite(reward)):
        return state
    if not tag or state['phase'] != RUNNING or tag.get('n') != done(state) \
            or tag.get('seed') != state['seed'] \
            or tag.get('id') not in ('A', 'B'):
        return state
    arm = tag['id']
    arms = copy.deepcopy(state['arms'])
    if reward is None:
        log = [*state['log'], {'n': done(state), 'arm': arm,
                               'reward': None}]
    else:
        value = round(float(reward), 3)
        arms[arm]['n'] += 1
        arms[arm]['sum'] += value
        log = [*state['log'], {'n': done(state), 'arm': arm,
                               'reward': value}]
    found = {**state, 'arms': arms, 'log': log}
    if len(log) >= state['trials']:
        found = verdict(found)
    return found


def rate(state: dict[str, Any], arm: str) -> float:
    """The mean reward of an arm's scored cooks (a v2 history: its win
    rate). For the screen's counts, never for the verdict."""
    stats = state['arms'][arm]
    return _successes(stats) / stats['n'] if stats['n'] else 0.0


def _pairs(state: dict[str, Any]) -> list[float]:
    """The paired reward differences (B − A): the i-th scored cook of one
    arm pairs with the i-th scored cook of the other, in log order —
    arms interleave through ``choose``, so the i-th of each arm are
    temporal neighbours of the same experiment even when Thompson
    sampling draws runs of one arm (slot-adjacent pairing would starve
    the verdict of pairs exactly then). A skipped cook has no reward and
    is in neither list."""
    scored = {arm: [e['reward'] for e in state['log']
                    if e.get('arm') == arm and e.get('reward') is not None]
              for arm in 'AB'}
    return [b - a for a, b in zip(scored['A'], scored['B'], strict=False)]


def verdict(state: dict[str, Any]) -> dict[str, Any]:
    """Keep B when, over the paired cooks (``_pairs``), it wins a strict
    majority and the mean paired reward difference reaches ``MARGIN``;
    anything else reverts. Not enough scored cooks per arm, or no pair to
    compare (too many skips), ends the fixed budget ``inconclusive``
    instead of ``not better`` — both revert, the log tells them apart."""
    pairs = _pairs(state)
    if not all(state['arms'][arm]['n'] >= MIN_ARM for arm in 'AB') \
            or not pairs:
        kept, outcome = False, 'inconclusive'
    else:
        wins = sum(1 for delta in pairs if delta > 0)
        kept = wins * 2 > len(pairs) and sum(pairs) / len(pairs) >= MARGIN
        outcome = 'better' if kept else 'not better'
    return {**state, 'phase': KEPT if kept else REVERTED,
            'outcome': outcome}


def result_recipe(state: dict[str, Any], current: FeedRecipe
                  ) -> FeedRecipe | None:
    """The recipe to save once the verdict is ``kept``: *current* with the
    change made (None when the verdict is not kept, or the change cannot be
    made of it). Whatever else *current* has, a focus that has faded since
    included, is kept."""
    if state['phase'] != KEPT or identity(current) != state['identity']:
        return None
    try:
        return variant_of(state, current)
    except ValueError:
        return None


def turn_off(state: dict[str, Any] | None) -> dict[str, Any] | None:
    """Switch the experiment off, in any phase: it ends, ``off``. The change
    comes back with ``restore``."""
    if not state or state['phase'] == OFF:
        return state
    return {**state, 'phase': OFF, 'outcome': state['outcome'] or 'off'}


def restore(state: dict[str, Any] | None, current: FeedRecipe
            ) -> FeedRecipe | None:
    """What to save to have the recipe as it was before the experiment: the
    undo of the change applied to *current* when *current* is the kept
    variant, *current* itself (a copy) when it is the original; None when
    it is neither (the reader has edited it since: nothing of theirs is
    overwritten). The fields the change did not touch, a faded focus
    included, stay as *current* has them."""
    if not state:
        return None
    mine = identity(current)
    if mine == state['identity']:
        return copy.deepcopy(current)
    if mine == state['variant_identity']:
        return recipeedit.restore(
            current, recipeedit.edits_from_json(state['undo']))
    return None


# -- numbers for the screen ---------------------------------------------------

def summary(state: dict[str, Any]) -> dict[str, Any]:
    """Counts and rates only."""
    return {'phase': state['phase'], 'trials': state['trials'],
            'done': done(state), 'left': max(0, state['trials'] - done(state)),
            'A': {**state['arms']['A'], 'rate': rate(state, 'A')},
            'B': {**state['arms']['B'], 'rate': rate(state, 'B')},
            'outcome': state['outcome'], 'field': state['change']['field']}


# -- the sidecar ---------------------------------------------------------------

def dumps(state: dict[str, Any]) -> str:
    return json.dumps(state, sort_keys=True, separators=(',', ':'))


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _hex(value: Any) -> bool:
    return isinstance(value, str) and bool(
        re.fullmatch('[0-9a-f]{64}', value))


def migrate(state: Any) -> dict[str, Any] | None:
    """A stored experiment of version 2 as its version 3 self, or None
    when it is not one. The measure changed (the reward is now the
    continuous, order-aware arm reward), so an experiment still
    ``proposed`` or ``running`` ends ``aborted`` with an honest outcome:
    it is never carried into a v3 verdict and never silently reverted or
    kept. History that already ended keeps its phase, its outcome and its
    numbers as they are — old binary wins are history, not v3 rewards."""
    try:
        if not isinstance(state, dict) or state.get('v') != 2 \
                or state.get('phase') not in PHASES:
            return None
        kept = dict(state)
        kept['v'] = VERSION
        if state['phase'] in (PROPOSED, RUNNING):
            kept['phase'] = ABORTED
            kept['outcome'] = UPGRADE_OUTCOME
        return kept
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


def _arm_counts(state: dict[str, Any], log: list[Any]
                ) -> dict[str, tuple[int, int]]:
    """Per arm: (entries in the log, entries that scored) — the keys a
    shape's accounting is checked against."""
    counts = {}
    for arm in ('A', 'B'):
        entries = [e for e in log if isinstance(e, dict)
                   and e.get('arm') == arm]
        counts[arm] = (len(entries),
                       sum(1 for e in entries if e.get('reward') is not None))
    return counts


def _legacy_shape(state: dict[str, Any], log: list[Any]) -> bool:
    """A v2 history, migrated: arms count wins, entries carry the binary
    win. Its numbers are history: never recomputed, only preserved."""
    counts = _arm_counts(state, log)
    total = 0
    for arm in ('A', 'B'):
        stats = state['arms'][arm]
        if not (_whole(stats.get('n')) and _whole(stats.get('wins'))
                and 0 <= stats['wins'] <= stats['n']):
            return False
        if counts[arm][0] != stats['n']:
            return False
        total += stats['n']
    return total == len(log)


def _current_shape(state: dict[str, Any], log: list[Any]) -> bool:
    """A v3 experiment: arms hold the count of scored cooks and their
    reward sum; log entries carry the reward (None: a skipped cook, which
    costs a trial but feeds no arm)."""
    counts = _arm_counts(state, log)
    for arm in ('A', 'B'):
        stats = state['arms'][arm]
        total, scored = counts[arm]
        value = stats.get('sum')
        if not (_whole(stats.get('n')) and stats['n'] == scored
                and isinstance(value, (int, float))
                and not isinstance(value, bool) and 0 <= value <= total):
            return False
        if abs(sum(e['reward'] for e in log
                   if isinstance(e, dict) and e.get('arm') == arm
                   and e['reward'] is not None) - value) > 1e-9:
            return False
    return True


def validate(state: Any) -> dict[str, Any] | None:
    """*state* when it is an experiment, else None: a wrong version, phase,
    seed or number of trials (``MIN_TRIALS`` to ``MAX_TRIALS``), a change with no
    field, an outcome that is not text, edits or an undo that are not edits
    of a recipe, identities that are not hashes, arms and a log that do not
    add up. A stored state of version 2 is read through ``migrate`` first:
    history survives, a running experiment ends aborted. An experiment
    lost is an experiment ended, never an error."""
    try:
        if isinstance(state, dict) and state.get('v') == 2:
            state = migrate(state)
        if not isinstance(state, dict) or state.get('v') != VERSION \
                or state.get('phase') not in PHASES:
            return None
        if not (_whole(state['seed']) and _whole(state['trials'])
                and MIN_TRIALS <= state['trials'] <= MAX_TRIALS):
            return None
        if not (isinstance(state['change'], dict)
                and recipeedit.valid_field(state['change'].get('field'))):
            return None
        if state['outcome'] is not None \
                and not isinstance(state['outcome'], str):
            return None
        if not isinstance(state['recipe_id'], str):
            return None
        recipeedit.edits_from_json(state['edits'])
        recipeedit.edits_from_json(state['undo'])
        if not state['edits'] or not (_hex(state['identity'])
                                      and _hex(state['variant_identity'])):
            return None
        log = state['log']
        if not isinstance(log, list) or len(log) > state['trials']:
            return None
        entries = [e for e in log if not isinstance(e, dict)]
        if entries:
            return None
        if log:
            legacy = all('win' in e and 'reward' not in e for e in log)
            current = all('reward' in e and 'win' not in e for e in log)
            if legacy:
                ok = _legacy_shape(state, log)
            elif current:
                ok = _current_shape(state, log)
            else:
                ok = False
        else:
            # No cooks yet: either arm shape, but the two arms agree.
            shapes = {'sum' in state['arms'][arm] for arm in ('A', 'B')}
            ok = len(shapes) == 1 and (
                _current_shape(state, log) if shapes.pop()
                else _legacy_shape(state, log))
        return state if ok else None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def loads(text: str) -> dict[str, Any] | None:
    """The state a sidecar holds (``validate``), or None."""
    try:
        return validate(json.loads(text))
    except (ValueError, TypeError):
        return None
