# SPDX-License-Identifier: GPL-3.0-or-later
"""The A/B optimizer: a recipe tries one suggested change on some refreshes,
and keeps it only if it did better (no widgets, standard library only; every
function is pure and the choices are deterministic).

moshidon's plan (``feed_chef_improvements.md``, 5): "after 10 uses, if the
quality is under 0.5, suggest an adjustment, apply it with the reader's
permission and watch; if it improved keep it, else revert". Here:

* **What it measures.** The reader's own actions (favourite, bookmark,
  boost) on the posts each arm *showed*, never the public counts of those
  posts: the recipe's modifiers are functions of those counts, so any measure
  built from them is decided by the direction of the change. A post is
  credited to the arm of the first trial cook that showed it (a post both
  arms showed counts for neither), when it was new to the reader (not a
  protected post of the refresh), and an action counts only within
  ``ACTION_WINDOW_S`` of that cook, once per post and kind (``arm_rates``).
  The journal's own ``cook_id``/``variant`` name the cook that had landed
  when the reader acted, not the one that showed the post, so they are never
  used. A proposal that is only a heat change is still never made
  (``propose`` skips it; the change stays one-click advice).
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
  cook: strictly A, B, A, B... (rewards arrive late, so a bandit could not use
  them, and alternation keeps the arms comparable). ``trials`` is 4 to 50, 20
  by default. Only the first page of a refresh cook is a trial
  (``sample_of``): a peek, a load-more, a failed or cancelled page, another
  cook's page or a page that shows nothing is ``NOT_TRIAL`` and spends
  nothing; a cook with fewer than ``MIN_NEW_POSTS`` new posts is ``THIN``: it
  spends a trial and adds no exposure.
* **Verdict.** Decided by ``settle`` only when the budget is spent *and*
  ``ACTION_WINDOW_S`` has passed since the last trial cook (until then the
  reader's own recipe cooks). Pooled, not paired (actions are sparse): fewer
  than ``MIN_ACTIONS`` credited actions is inconclusive and reverts; else B is
  kept when its rate is at least A's by ``REL_MARGIN`` and it has at least
  ``MIN_LEAD`` more actions, else reverted (a tie keeps what the reader
  had). The inputs are stored in the state's ``result``. ``result_recipe``
  is the current recipe with the edits applied.
* **Off.** ``turn_off`` ends the experiment in any phase. ``restore`` puts the
  change back (the undo, applied to the current recipe) when the recipe is
  the original or the kept variant, and refuses when the reader has edited
  it since.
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
import re
import time
from datetime import datetime, timezone
from fractions import Fraction
from typing import Any, NamedTuple

from . import recipeedit
from .audit import recipe_hash
from .recipe import FeedRecipe, recipe_to_dict

VERSION = 3
# Whether a reader can START an experiment (the controller and the report
# check it; ``propose`` itself stays pure). Off until the reader-action
# measure is wired through the screens: see Docs/feed-chef-math-fix-plan.md
# §3 and §5.3. Read it as ``optimizer.PROPOSALS_ENABLED`` so a test can set
# it.
PROPOSALS_ENABLED = False
# Cooks of an experiment (10 per arm by default), and the range a stored
# experiment may have: a long one is a state nobody made.
TRIALS = 20
MIN_TRIALS, MAX_TRIALS = 4, 50
# The numbers below are starting values to tune with real data, not
# measurements.
# A reader action counts when it comes within this many seconds of the cook
# that first showed the post.
ACTION_WINDOW_S = 30 * 60
# A cook shows fewer new posts than this: it spends a trial, adds nothing.
MIN_NEW_POSTS = 5
# Credited actions needed across both arms for any verdict.
MIN_ACTIONS = 6
# B is kept when its rate is at least A's times (1 + REL_MARGIN) ...
REL_MARGIN = 0.25
# ... and it has at least this many more credited actions than A.
MIN_LEAD = 2
# An experiment whose budget is not spent this long after it started (trial
# cooks that keep failing, a reader who stopped refreshing) ends, aborted
# with the outcome 'expired'. Seconds; a starting value to tune.
MAX_AGE_S = 7 * 24 * 3600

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
            'arms': {'A': {'n': 0}, 'B': {'n': 0}},
            'log': [], 'outcome': None, 'result': None,
            'started_at': None}
    return None


def phase(state: dict[str, Any] | None) -> str:
    return OFF if not state else state['phase']


def accept(state: dict[str, Any], now: float | None = None
           ) -> dict[str, Any]:
    """The reader's permission: a proposal starts running, from *now* (epoch
    seconds; the clock when omitted), which ``expired`` measures from. Any
    other phase is returned as it is (no permission is ever implied)."""
    if state['phase'] != PROPOSED:
        return state
    return {**state, 'phase': RUNNING,
            'started_at': float(time.time() if now is None else now)}


def expired(state: dict[str, Any] | None, now: float | None = None) -> bool:
    """Whether a running experiment whose budget is not spent is older than
    ``MAX_AGE_S`` (a ``started_at`` in the far future is as old: it cannot be
    true). One with no ``started_at`` does not expire."""
    if not state or state['phase'] != RUNNING \
            or done(state) >= state['trials'] \
            or not _number(state.get('started_at')):
        return False
    now = time.time() if now is None else now
    return not -MAX_AGE_S <= now - state['started_at'] <= MAX_AGE_S


def _expire(state: dict[str, Any]) -> dict[str, Any]:
    return {**state, 'phase': ABORTED, 'outcome': 'expired'}


def decline(state: dict[str, Any]) -> dict[str, Any]:
    """The reader said no: the state is kept (so the same change is not
    proposed again) and nothing ever runs."""
    return {**state, 'phase': DECLINED} if state['phase'] == PROPOSED else state


def done(state: dict[str, Any]) -> int:
    return len(state['log'])


def choose(state: dict[str, Any]) -> str:
    """The arm of the next cook: strictly A, B, A, B... by the trials spent.
    A pure function of the state."""
    return 'AB'[done(state) % 2]


def variant_of(state: dict[str, Any], recipe: FeedRecipe) -> FeedRecipe:
    """B: *recipe* (the reader's recipe now) with the change made."""
    return recipeedit.apply_edits(
        recipe, recipeedit.edits_from_json(state['edits'])).recipe


def next_cook(state: dict[str, Any] | None, recipe: FeedRecipe,
              now: float | None = None
              ) -> tuple[dict[str, Any] | None, Plan]:
    """The state and the plan for a refresh of *recipe* (the one the reader
    has now). Not running: cook *recipe*, untagged. Running but the recipe
    is not the one the experiment started from (its identity changed: the
    reader edited it) or B cannot be made of it: the experiment ends,
    aborted, and the recipe is cooked as it is; so is one that ``expired``
    (*now* is the clock when omitted)."""
    if expired(state, now):
        return _expire(state), Plan('A', recipe, None)
    if not state or state['phase'] != RUNNING or done(state) >= state['trials']:
        # Not running, or the budget is spent and the verdict waits for the
        # last actions (``settle``): the reader's own recipe.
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


# -- the reader's actions ----------------------------------------------------

# The journal's actions (decisionlog) that say a reader valued a post.
READER_ACTIONS = ('favourite', 'bookmark', 'reblog')
ARMS = ('A', 'B')
# What a cook is to the experiment (``sample_of``): not a trial (spends
# nothing), a trial that showed too few new posts (spends one, adds no
# exposure), a trial whose new posts are exposures.
NOT_TRIAL, THIN, COUNTED = 'not_trial', 'thin', 'counted'
KINDS = (THIN, COUNTED)
_SHOWN_STATUS = ('ok', 'shown')


class Sample(NamedTuple):
    """What one cook gives the experiment. *exposed* are the content ids of
    its new posts (empty unless COUNTED); *at* is the cook's time in epoch
    seconds, or None when the record has none."""
    kind: str
    arm: str | None = None
    cook_id: str = ''
    at: float | None = None
    exposed: tuple[str, ...] = ()


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value)


def record_time(record: dict[str, Any]) -> float | None:
    """The cook's time of an audit record (its ``clock.now_utc``, the engine
    clock the cook ran on), as epoch seconds, or None."""
    value = (record.get('clock') or {}).get('now_utc')
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _exposures(record: dict[str, Any]) -> tuple[str, ...]:
    """The content ids of the posts a cook showed that were new to the
    reader: shown (a rank, not removed) and whose *wrapper* id is not one
    of the refresh's protected ids (a protected boost has a content id that
    is not its wrapper id). No protected ids: every post is new."""
    protected = {str(value) for value in
                 (record.get('recomposition') or {}).get('protected_ids')
                 or ()}
    found: dict[str, None] = {}
    for entry in record.get('posts') or ():
        if not _shown(entry):
            continue
        wrapper = str(entry.get('id') or '')
        if wrapper in protected:
            continue
        content = str(entry.get('cid') or wrapper)
        if content:
            found[content] = None
    return tuple(found)


def _shown(entry: dict[str, Any]) -> bool:
    """A post the cook showed: it has a rank (the audit gives -1 to what
    was not selected) and was not removed."""
    rank = entry.get('rank')
    return isinstance(rank, int) and not isinstance(rank, bool) \
        and rank >= 0 and entry.get('removal') is None


def _shown_any(record: dict[str, Any]) -> bool:
    return any(_shown(entry) for entry in record.get('posts') or ())


def _sample(record: dict[str, Any]) -> Sample:
    """The sample of one audit record carrying a variant tag (see
    ``sample_of``)."""
    tag = record.get('variant')
    arm = tag.get('id') if isinstance(tag, dict) else None
    if arm not in ARMS or record.get('page_index') != 0 \
            or record.get('hop') \
            or (record.get('outcome') or {}).get('status') \
            not in _SHOWN_STATUS or not _shown_any(record):
        return Sample(NOT_TRIAL)
    cook_id = str(record.get('cook_id') or '')
    at = record_time(record)
    exposed = _exposures(record)
    if len(exposed) < MIN_NEW_POSTS:
        return Sample(THIN, arm, cook_id, at)
    return Sample(COUNTED, arm, cook_id, at, exposed)


def sample_of(records, tag: dict[str, Any] | None) -> Sample:
    """What a refresh cook gives the experiment, from its audit records:
    the first page (page 0, hop 0, shown) that carries *tag* as its variant.
    ``NOT_TRIAL`` for a peek, a load-more, a cancelled or failed page,
    another cook's page, a page that shows nothing, or no *tag*;
    ``THIN`` when it showed fewer than ``MIN_NEW_POSTS`` new posts;
    else ``COUNTED``."""
    if not tag:
        return Sample(NOT_TRIAL)
    for record in records:
        if record.get('variant') == tag:
            return _sample(record)
    return Sample(NOT_TRIAL)


def _credit(actions, samples) -> dict[str, dict[str, Any]]:
    """The per-arm numbers of *samples* (in cook order) and the journal
    *actions*: exposures credited to the arm of the first sample that showed
    the post (a post both arms showed counts for neither), actions within
    ``ACTION_WINDOW_S`` after that sample's time, once per post and kind."""
    first: dict[str, tuple[str, float | None]] = {}
    both: set[str] = set()
    for sample in samples:
        for post in sample.exposed:
            if post not in first:
                first[post] = (sample.arm, sample.at)
            elif first[post][0] != sample.arm:
                both.add(post)
    found = {arm: {'exposed': 0, 'actions': 0} for arm in ARMS}
    for post, (arm, _at) in first.items():
        if post not in both:
            found[arm]['exposed'] += 1
    seen: set[tuple[str, str]] = set()
    for entry in sorted((a for a in actions or ()
                         if _number(a.get('epoch'))),
                        key=lambda a: a['epoch']):
        post, kind = str(entry.get('post_id') or ''), entry.get('action')
        if kind not in READER_ACTIONS or post in both or post not in first \
                or (post, kind) in seen:
            continue
        arm, at = first[post]
        if at is None or not 0 <= entry['epoch'] - at <= ACTION_WINDOW_S:
            continue
        seen.add((post, kind))
        found[arm]['actions'] += 1
    for stats in found.values():
        stats['rate'] = round(stats['actions'] / stats['exposed'], 4) \
            if stats['exposed'] else 0.0
    return found


def arm_rates(actions, records) -> dict[str, dict[str, Any]]:
    """``{'A': {'exposed', 'actions', 'rate'}, 'B': ...}``: the reader's
    actions (journal entries, ``decisionlog.read_actions``) credited to the
    arm of the first trial cook of *records* (audit records in cook order)
    that exposed the post. Records that are not trials add nothing."""
    return _credit(actions, [sample for sample in map(_sample, records or ())
                             if sample.kind != NOT_TRIAL])


def record_result(state: dict[str, Any], tag: dict[str, Any] | None,
                  sample: Sample | None, now: float) -> dict[str, Any]:
    """The cook of *tag* finished and gave *sample* (``sample_of``). A tag
    that is not the next cook of a running experiment (stale: the cook was
    superseded, the experiment ended), a sample that is not a trial or is of
    another arm, and a time that is not a finite number change nothing. A
    cook with no time of its own is stamped *now*. No verdict is made here:
    it waits for the last actions (``settle``)."""
    if not isinstance(sample, Sample) or sample.kind not in KINDS:
        return state
    if not tag or state['phase'] != RUNNING or tag.get('n') != done(state) \
            or tag.get('seed') != state['seed'] \
            or tag.get('id') != sample.arm or done(state) >= state['trials']:
        return state
    at = sample.at if sample.at is not None else now
    if not _number(at):
        return state
    arms = copy.deepcopy(state['arms'])
    arms[sample.arm]['n'] += 1
    log = [*state['log'], {
        'n': done(state), 'arm': sample.arm, 'kind': sample.kind,
        'cook_id': sample.cook_id, 'at': float(at),
        'exposed': list(sample.exposed)}]
    return {**state, 'arms': arms, 'log': log}


def last_trial_at(state: dict[str, Any]) -> float | None:
    """When the last trial cook ran, or None before any."""
    return max((row['at'] for row in state['log']), default=None)


def ready(state: dict[str, Any] | None, now: float) -> bool:
    """Whether the verdict can be made: running, the budget spent and
    ``ACTION_WINDOW_S`` passed since the last trial cook."""
    if not state or state['phase'] != RUNNING \
            or done(state) < state['trials']:
        return False
    return now >= last_trial_at(state) + ACTION_WINDOW_S


def settle(state: dict[str, Any], actions, now: float) -> dict[str, Any]:
    """The state after the verdict when it can be made (``ready``), aborted
    ``expired`` when the budget was not spent in time, else *state* itself.
    *actions* are the journal entries; those of another recipe are
    ignored."""
    if not ready(state, now):
        return _expire(state) if expired(state, now) else state
    return verdict(state, [a for a in actions or ()
                           if a.get('recipe_id') in (None, state['recipe_id'])])


def _tally(state: dict[str, Any], actions) -> dict[str, dict[str, Any]]:
    return _credit(actions, [
        Sample(row['kind'], row['arm'], row['cook_id'], row['at'],
               tuple(row['exposed'])) for row in state['log']])


def _rate(stats: dict[str, Any]) -> Fraction:
    return Fraction(stats['actions'], stats['exposed']) \
        if stats['exposed'] else Fraction(0)


def verdict(state: dict[str, Any], actions) -> dict[str, Any]:
    """End the experiment from its trials and the reader's *actions*: fewer
    than ``MIN_ACTIONS`` credited in all is inconclusive (reverted); else B
    is kept when its rate is at least A's times ``1 + REL_MARGIN`` and it has
    ``MIN_LEAD`` more actions, else reverted. The inputs go in ``result``."""
    result = _tally(state, actions)
    a, b = result['A'], result['B']
    if a['actions'] + b['actions'] < MIN_ACTIONS:
        phase_, outcome = REVERTED, 'inconclusive'
    elif _rate(b) >= _rate(a) * (1 + Fraction(str(REL_MARGIN))) \
            and b['actions'] >= a['actions'] + MIN_LEAD:
        phase_, outcome = KEPT, 'better'
    else:
        phase_, outcome = REVERTED, 'not better'
    return {**state, 'phase': phase_, 'outcome': outcome, 'result': result}


def rate(state: dict[str, Any], arm: str) -> float:
    """An arm's reader-action rate: from the verdict's inputs, or (a v2 state)
    its win rate; 0 before any."""
    if state.get('result'):
        return state['result'][arm]['rate']
    stats = state['arms'][arm]
    return stats['wins'] / stats['n'] if stats.get('wins') and stats['n'] \
        else 0.0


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
    """Counts and rates only. *result* is the verdict's inputs (both arms'
    exposed, actions and rate), None before the verdict and for a v2 state."""
    return {'phase': state['phase'], 'trials': state['trials'],
            'done': done(state), 'left': max(0, state['trials'] - done(state)),
            'A': {**state['arms']['A'], 'rate': rate(state, 'A')},
            'B': {**state['arms']['B'], 'rate': rate(state, 'B')},
            'outcome': state['outcome'], 'field': state['change']['field'],
            'result': state.get('result')}


# -- the sidecar ---------------------------------------------------------------

def dumps(state: dict[str, Any]) -> str:
    return json.dumps(state, sort_keys=True, separators=(',', ':'))


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _hex(value: Any) -> bool:
    return isinstance(value, str) and bool(
        re.fullmatch('[0-9a-f]{64}', value))


def validate(state: Any) -> dict[str, Any] | None:
    """*state* when it is an experiment, else None: a wrong version, phase,
    seed or number of trials (``MIN_TRIALS`` to ``MAX_TRIALS``), a change with no
    field, an outcome that is not text, edits or an undo that are not edits
    of a recipe, identities that are not hashes, arms and a log that do not
    add up. An experiment lost is an experiment ended, never an error.

    A stored v2 state (rewarded by recipe score) is accepted as history
    (``kept``, ``reverted``, ``declined``, ``off``, ``aborted``, whatever its
    outcome, ``paused`` included) and left as it is; a v2 one that is
    ``running`` or ``proposed`` cannot go on under the new measure, so it
    loads as ``aborted`` with the outcome ``upgrade``."""
    try:
        if not isinstance(state, dict) \
                or state.get('v') not in (2, VERSION) \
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
        if state['v'] == 2:
            if not _arms_v2(state):
                return None
            if state['phase'] in (PROPOSED, RUNNING):
                return {**state, 'phase': ABORTED, 'outcome': 'upgrade'}
            return state
        return state if _arms_v3(state) else None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def _log_fits(state: dict[str, Any], total: int) -> bool:
    return isinstance(state['log'], list) and len(state['log']) == total \
        and total <= state['trials']


def _arms_v2(state: dict[str, Any]) -> bool:
    total = 0
    for arm in ARMS:
        stats = state['arms'][arm]
        if not (_whole(stats['n']) and _whole(stats['wins'])
                and 0 <= stats['wins'] <= stats['n']):
            return False
        total += stats['n']
    return _log_fits(state, total)


def _row_v3(row: Any, index: int) -> bool:
    return (isinstance(row, dict) and row.get('n') == index
            and row.get('arm') in ARMS and row.get('kind') in KINDS
            and isinstance(row.get('cook_id'), str)
            and _number(row.get('at'))
            and isinstance(row.get('exposed'), list)
            and all(isinstance(post, str) for post in row['exposed'])
            and (row['kind'] == COUNTED or not row['exposed']))


def _result_v3(result: Any) -> bool:
    return result is None or (isinstance(result, dict) and all(
        isinstance(result.get(arm), dict)
        and _whole(result[arm].get('exposed'))
        and _whole(result[arm].get('actions'))
        and _number(result[arm].get('rate')) for arm in ARMS))


def _arms_v3(state: dict[str, Any]) -> bool:
    """The arms, the per-trial log and the verdict's inputs add up."""
    log = state['log']
    if not _log_fits(state, len(log) if isinstance(log, list) else -1):
        return False
    if not all(_row_v3(row, index) for index, row in enumerate(log)):
        return False
    for arm in ARMS:
        stats = state['arms'][arm]
        if not _whole(stats['n']) or stats['n'] != sum(
                row['arm'] == arm for row in log):
            return False
    # Required in v3: a number once started (running, kept, reverted), else
    # a number or None (never accepted).
    started = state['started_at']
    if not (_number(started) or (started is None and state['phase']
                                 not in (RUNNING, KEPT, REVERTED))):
        return False
    return _result_v3(state.get('result'))


def loads(text: str) -> dict[str, Any] | None:
    """The state a sidecar holds (``validate``), or None."""
    try:
        return validate(json.loads(text))
    except (ValueError, TypeError):
        return None
