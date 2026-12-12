# SPDX-License-Identifier: GPL-3.0-or-later
"""The quality layer on a recipe's timeline: the suggestions that apply
with one click and the A/B experiment (its permission, its cooks, its
verdict and its indicator). The recipe's health feeds the list's badge
and the Kitchen Report; the old score alert (banner and toast) is gone
with the absolute recipe-score line.

A controller of ``FeedChefTimelinePage`` (the page owns it, see
``feedchefcontroller``). It reads the page's ``recipe``, ``source``,
``storage``, ``account`` and calls its ``switch_to()``. Everything that
computes (the health, the advice, the score of an experiment's cook, the
write of its state) runs on the quality worker (``feedchefquality``), and
the page only receives the answers; what happens on the main thread is a
state transition of a few dictionary entries. Nothing here starts an
experiment without the reader saying yes to the dialog that explains it.
"""

# WP4(optimizer-v2): the replacement health signal is the reader's own
# actions on shown posts, not the validity-inflated recipe_score (the
# raw-engagement / nDCG design was rejected). See
# Docs/feed-chef-math-fix-plan.md §5.3.

import copy
import time
from functools import partial

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw

from . import accounts, feedback, pagenav
from .feedchef import advice, decisionlog, history, optimizer
from .feedchef.recipe import recipe_to_dict
from .feedchefcontroller import Gone, PageController, guarded
from .feedchefqualityview import QualityContext, outcome_message
from .feedchefquality import HEALTH, feed_chef_on, health_key, worker
from .i18n import gettext as _, ngettext
from .weakconnect import connect_weak, weak_method

# The suggestions a reader said no to, by recipe identity: asked again only
# once the recipe has changed.
DECLINED = set()


def forget_session():
    """Feed Chef was turned off: what the reader declined is asked again
    after turning it on."""
    DECLINED.clear()


class ExperimentController(PageController):
    """The quality half of ``FeedChefTimelinePage``."""

    def __init__(self, page, column, words):
        """Build the experiment banner into *column*, wire the source's
        hooks and ask for the recipe's health. Everything is quiet until
        an answer says otherwise."""
        super().__init__(page)
        self.opt_state = None
        # The tag of the experiment's cook that has not been scored yet,
        # and whether its page has landed (its score is on the worker):
        # one trial at a time, because the trial's number is how many
        # scores are in, and two cooks tagged alike would collapse into
        # one.
        self._outstanding = None
        self._landed = False
        self._health_job = None
        self.proposal_alert = None
        # Messages that came before the page had a window, shown on its
        # first map (``_say``), and the handler that waits for it.
        self._pending = []
        self._map_id = None
        self._words = words
        self.experiment_banner = Adw.Banner(
            button_label=_('Stop Experiment'), use_markup=False)
        connect_weak(self.experiment_banner, 'button-clicked',
                     self._on_stop_experiment)
        column.append(self.experiment_banner)
        self.opt_state = page.storage.load_optimizer(page.recipe.id)
        page.source.planner = weak_method(self._plan_cook)
        page.source.variant_listener = weak_method(self._variant_landed)
        self._sync_quality_ui()
        self._tell_upgrade()
        self.request_health()

    # What the reader is told

    def _say(self, text, undo=None):
        """Toast *text* (with an Undo that calls *undo*) now when the page
        has a window, else on the page's first map: ``feedback.show_toast``
        drops a toast with no window to show it on, and a cook can land
        before the page is mapped. The handler holds this controller by a
        GObject weak reference and goes after its first answer."""
        page = self.owner
        if pagenav.window_of(page) is not None:
            feedback.show_toast(page, text, undo=undo)
            return
        self._pending.append((text, undo))
        if self._map_id is None:
            self._map_id = connect_weak(page, 'map', self._on_page_map)

    @guarded
    def _on_page_map(self, page):
        page.disconnect(self._map_id)
        self._map_id = None
        pending, self._pending = self._pending, []
        for text, undo in pending:
            feedback.show_toast(page, text, undo=undo)

    @guarded
    def _tell_upgrade(self):
        """An experiment of the earlier measure was stopped on load
        (``optimizer.validate``): say so once, and keep that it was said in
        its sidecar."""
        state = self.opt_state
        if optimizer.phase(state) != optimizer.ABORTED \
                or state['outcome'] != 'upgrade' or state.get('told'):
            return
        if self._set_experiment({**state, 'told': True}):
            self._say(_('An experiment from an earlier version of Babble '
                        'was stopped. Your recipe is unchanged.'))

    # The banners

    def _experiment_text(self):
        """"Experiment running (3 of 10)", or None."""
        state = self.opt_state
        if optimizer.phase(state) != optimizer.RUNNING \
                or not optimizer.PROPOSALS_ENABLED:
            # Experiments are paused: a stored running one is ended by the
            # next cook (_plan_cook) and shows nothing meanwhile.
            return None
        if optimizer.done(state) >= state['trials']:
            # The budget is spent; the verdict waits for the reader's last
            # reactions (``optimizer.ready``).
            return _('Experiment finishing: waiting for your last '
                     'reactions')
        # Translators: the banner of a running experiment; %(done)d of
        # %(total)d is how many of its refreshes have been tried.
        return _('Experiment running (%(done)d of %(total)d)') % {
            'done': optimizer.done(state), 'total': state['trials']}

    def _sync_quality_ui(self):
        text = self._experiment_text()
        self.experiment_banner.set_title(text or '')
        self.experiment_banner.set_revealed(text is not None)

    # The health

    @guarded
    def request_health(self):
        """Compute the health again, from the logs and the cook on screen
        (on the worker); a newer request supersedes the last."""
        page = self.owner
        if self._health_job is not None:
            self._health_job.cancel()
        recipe_id = page.recipe.id
        live = page.source.cook_audits()
        key = accounts.account_key(page.account)
        self._health_job = worker().submit(
            lambda: history.health_of(recipe_id, live, account_key=key),
            weak_method(self._on_health))

    @guarded
    def _on_health(self, found):
        page = self.owner
        self._health_job = None
        if found is None or not feed_chef_on():
            return
        # The cache the list's badge and the report read. The old score
        # alert (a banner and a once-per-session toast) is gone with the
        # absolute recipe-score line; the relative post-state reasons
        # are reported by the badge and the report's issues.
        HEALTH[health_key(page.account, page.recipe.id)] = found

    def after_cook(self):
        """A page of a cook was shown."""
        self.request_health()
        self._settle()

    # The report

    @guarded
    def quality_context(self):
        page = self.owner
        recipe, storage = page.recipe, page.storage

        def others():
            return [item for item in storage.load_recipes()
                    if item.id != recipe.id]
        mine = optimizer.identity(recipe)
        return QualityContext(
            recipe, page.source.cook_audits(), others,
            weak_method(self.apply_recommendation),
            weak_method(self.propose_experiment),
            self._experiment_text(),
            [rid for ident, rid in DECLINED if ident == mine],
            account_key=accounts.account_key(page.account),
            experiment=self._reportable())

    def _reportable(self):
        """A copy of the experiment for the report when it has trials to
        show (running, or ended by its verdict), else None. An aborted one
        (expired, an earlier version's, paused, edited) is left out on
        purpose: its arms are partial, not a verdict, and its toast already
        said how it ended."""
        state = self.opt_state
        shown = (optimizer.KEPT, optimizer.REVERTED) \
            if not optimizer.PROPOSALS_ENABLED else (
                optimizer.RUNNING, optimizer.KEPT, optimizer.REVERTED)
        if optimizer.phase(state) in shown \
                and state.get('v') == optimizer.VERSION:
            return copy.deepcopy(state)
        return None

    # Suggestions

    @guarded
    def apply_recommendation(self, rec, anchor=None, undone=None):
        """Make a suggestion: save the recipe, cook it again and offer Undo
        (on *anchor*, the report, when it was made there). False when it
        was not made: it could not be, the recipe has it already (nothing
        is saved or cooked then), or the recipe is gone."""
        page = self.owner
        anchor = anchor or page
        try:
            done = rec.apply(page.recipe)
        except ValueError:
            feedback.show_toast(anchor, _('Could not apply this change'))
            return False
        if recipe_to_dict(done.recipe) == recipe_to_dict(page.recipe):
            return False
        if not page.switch_to(done.recipe):
            return False
        text = advice.describe(rec, self._words)
        # Translators: a toast after a suggestion was applied; %s is the
        # setting it changed, such as "Favor Fresh Posts".
        message = _('Applied “%s”') % text.title
        feedback.show_toast(
            anchor, message,
            undo=partial(weak_method(self._undo_applied), done.undo, undone))
        return True

    def _undo_applied(self, undo, undone):
        self.undo_recommendation(undo)
        if undone is not None:
            undone()

    @guarded
    def undo_recommendation(self, undo):
        """Put back what an applied suggestion changed, in the recipe as it
        is now (a reader's edit since stays)."""
        from .feedchef import recipeedit
        page = self.owner
        restored = recipeedit.restore(page.recipe, undo)
        if recipe_to_dict(restored) == recipe_to_dict(page.recipe):
            return
        page.switch_to(restored)

    # The experiment: permission

    @guarded
    def propose_experiment(self, recommendations):
        """Ask the reader to try the first testable change."""
        page = self.owner
        if not optimizer.PROPOSALS_ENABLED \
                or optimizer.phase(self.opt_state) == optimizer.RUNNING:
            return
        mine = optimizer.identity(page.recipe)
        recommendations = [r for r in recommendations
                           if (mine, r.id) not in DECLINED]
        state = optimizer.propose(page.recipe, recommendations)
        if state is None:
            feedback.show_toast(page, _('There is nothing to try right '
                                        'now'))
            return
        text = advice.describe(self._recommendation_of(
            recommendations, state), self._words)
        change = '%s: %s' % (text.title, text.change) if text.change \
            else text.title
        # Translators: the question before an experiment; %s is the change
        # that will be tried, such as "Favor Fresh Posts: 6 hours → 12
        # hours"; %(count)d is how many refreshes it takes.
        # What "better" means here is what the reader does with the new
        # posts each version shows (favorite, boost, bookmark), and the
        # dialog says exactly that (the ADR forbids a bare "better").
        body = ngettext(
            'Babble will alternate “%(change)s” with your recipe on your '
            'next %(count)d refresh, and keep it only if you favorite, '
            'boost or bookmark clearly more of the new posts it shows. '
            'What you do stays on this device. You can stop at any time.',
            'Babble will alternate “%(change)s” with your recipe over your '
            'next %(count)d refreshes, and keep it only if you favorite, '
            'boost or bookmark clearly more of the new posts it shows. '
            'What you do stays on this device. You can stop at any time.',
            state['trials']) % {
            'change': change, 'count': state['trials']}
        alert = Adw.AlertDialog(heading=_('Try This Change?'), body=body)
        alert.add_response('cancel', _('_Cancel'))
        alert.add_response('start', _('_Start Test'))
        alert.set_response_appearance('start',
                                      Adw.ResponseAppearance.SUGGESTED)
        alert.set_default_response('cancel')
        alert.set_close_response('cancel')
        connect_weak(alert, 'response', self._on_proposal_answer, state,
                     mine)
        self.proposal_alert = alert
        alert.present(page)

    @staticmethod
    def _recommendation_of(recommendations, state):
        return next(rec for rec in recommendations
                    if rec.id == state['change']['id'])

    def _on_proposal_answer(self, _alert, response, state, mine):
        self.proposal_alert = None
        if response != 'start':
            DECLINED.add((mine, state['change']['id']))
            return
        self._fresh_state()
        # Nothing follows the write: when it fails, _set_experiment has
        # already told the reader and put the banner back to what is stored.
        self._set_experiment(optimizer.accept(state, time.time()))

    # The experiment: cooks

    @guarded
    def _fresh_state(self):
        """The experiment as the sidecar has it now: another window on the
        same recipe may have moved it. A small file, read before each
        transition so that no window overwrites another's with its own
        older copy."""
        page = self.owner
        self.opt_state = page.storage.load_optimizer(page.recipe.id)
        return self.opt_state

    @guarded
    def _set_experiment(self, state):
        """Keep *state*: the page's, and the sidecar's (written at once, a
        file of a few hundred bytes; none is left for a recipe that was
        deleted). False when the file could not be written: the reader is
        told, and the page goes back to what is stored."""
        page = self.owner
        self.opt_state = state
        try:
            page.storage.save_optimizer(page.recipe.id, state,
                                        require_recipe=True)
        except OSError as error:
            # Not saved: the banner must say what is stored, not what was
            # meant.
            feedback.report_error(
                page, _('Could not save the experiment'), error)
            self._fresh_state()
            self._sync_quality_ui()
            return False
        self._sync_quality_ui()
        return True

    @guarded
    def _plan_cook(self):
        """What a refresh cooks (called by the source on the main thread; a
        few dictionary lookups, and a hash when an experiment runs)."""
        page = self.owner
        state = self._fresh_state()
        if optimizer.phase(state) == optimizer.RUNNING \
                and not optimizer.PROPOSALS_ENABLED:
            self._pause_running(state)
            return None
        self._sync_quality_ui()
        if optimizer.phase(state) != optimizer.RUNNING:
            self._outstanding = None
            return None
        if self._trial_out(page.source):
            # A refresh while a trial is unscored cooks the reader's recipe
            # as it is: not a trial, and nothing is reserved for it.
            return None
        new, plan = optimizer.next_cook(state, page.recipe, time.time())
        if new is not state:
            if self._set_experiment(new):
                self._say(outcome_message(new['outcome'])
                          or _('The experiment ended because the recipe '
                               'was changed'))
        self._outstanding = plan.tag if plan.tag else None
        self._landed = False
        return plan if plan.tag else None

    @guarded
    def _settle(self):
        """The verdict, once the budget is spent and the last actions had
        their window (``optimizer.ready``); the journal is only read then.
        Made after a page is shown, never while a refresh is being planned
        (keeping the change cooks the recipe again)."""
        state = self._fresh_state()
        now = time.time()
        if not optimizer.PROPOSALS_ENABLED:
            return
        if optimizer.expired(state, now):
            # Too old to finish: the reader's own recipe stays.
            new = optimizer.settle(state, (), now)
            if self._set_experiment(new):
                self._say(outcome_message(new['outcome']))
            return
        if not optimizer.ready(state, now):
            return
        actions = decisionlog.read_actions(
            accounts.account_key(self.owner.account))
        new = optimizer.settle(state, actions, now)
        if new is not state and self._set_experiment(new):
            self._experiment_finished(new)

    @guarded
    def _pause_running(self, state):
        """Experiments are paused: end a stored running one as aborted, with
        the recipe left as the reader's own (arm A; the sidecar never
        touched it) and no variant cooked. Said once, when it is saved."""
        self._outstanding = None
        if self._set_experiment({**state, 'phase': optimizer.ABORTED,
                                 'outcome': 'paused'}):
            self._say(_('Experiments are paused while Babble improves how '
                        'it measures them. Your recipe is unchanged.'))

    def _trial_out(self, source):
        """Whether the last trial's cook is still to be scored: its page
        landed and its score is out, or its cook is the source's active
        one. A trial whose cook was superseded or cancelled is forgotten
        here, so it cannot stall the experiment."""
        tag = self._outstanding
        if tag is None:
            return False
        if self._landed or source.active_tag() == tag:
            return True
        self._outstanding = None
        return False

    def _variant_landed(self, tag, record):
        """A page of an experiment's cook was shown: score it on the worker."""
        if record is None:
            # Nothing to score: the trial is over.
            if tag == self._outstanding:
                self._outstanding = None
            return
        if tag == self._outstanding:
            self._landed = True
        worker().submit(lambda: optimizer.sample_of([record], tag),
                        partial(weak_method(self._on_scored), tag))

    @guarded
    def _on_scored(self, tag, sample):
        if tag == self._outstanding:
            self._outstanding, self._landed = None, False
        state = self._fresh_state()
        if sample.kind == optimizer.NOT_TRIAL \
                or optimizer.phase(state) != optimizer.RUNNING \
                or not optimizer.PROPOSALS_ENABLED:
            return
        new = optimizer.record_result(state, tag, sample, time.time())
        if new is not state:
            self._set_experiment(new)

    @guarded
    def _experiment_finished(self, state):
        page = self.owner
        message = outcome_message(state['outcome'])
        if state['phase'] == optimizer.REVERTED:
            self._say(message)
            return
        done = optimizer.result_recipe(state, page.recipe)
        if done is None or not page.switch_to(done):
            self._say(_('Could not keep the change'))
            return
        self._say(message, undo=weak_method(self.stop_experiment))

    # The experiment: stopping

    def _on_stop_experiment(self, *_args):
        self.stop_experiment()

    @guarded
    def stop_experiment(self):
        """Switch the experiment off and put the recipe back as it was
        (the change is undone only when it was kept; the recipe itself is
        never touched while the experiment only alternates)."""
        page = self.owner
        state = self._fresh_state()
        if state is None:
            return
        restored = optimizer.restore(state, page.recipe)
        if not self._set_experiment(optimizer.turn_off(state)):
            return
        if restored is None:
            # Edited since: nothing of the reader's is overwritten.
            text = _('Experiment stopped; your later edits were kept')
        elif recipe_to_dict(restored) != recipe_to_dict(page.recipe):
            text = _('Experiment stopped; change undone') \
                if page.switch_to(restored) else None
        else:
            text = _('Experiment stopped; recipe unchanged')
        if text:
            feedback.show_toast(page, text)

    def close(self):
        """The page is going: nothing it started may answer it."""
        if self._health_job is not None:
            self._health_job.cancel()
        # A toast still waiting for the page's first map goes with it.
        self._pending = []
        map_id, self._map_id = self._map_id, None
        if map_id is not None:
            try:
                self.owner.disconnect(map_id)
            except Gone:
                pass
