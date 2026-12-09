# SPDX-License-Identifier: GPL-3.0-or-later
"""The quality layer on a recipe's timeline: the suggestions that apply
with one click and the A/B experiment (its permission, its cooks, its
verdict and its indicator). The recipe's health feeds the list's badge
and the Kitchen Report; the old score alert (banner and toast) is gone
with the absolute recipe-score line.
# WP4(optimizer-v2): the replacement signal is engagement/order-aware —
# raw public engagement / nDCG over the posts a cook showed, not the
# validity-inflated recipe_score (evidence/feedchef-review/wp4-decisions.md 5a).

A controller of ``FeedChefTimelinePage`` (the page owns it, see
``feedchefcontroller``). It reads the page's ``recipe``, ``source``,
``storage``, ``account`` and calls its ``switch_to()``. Everything that
computes (the health, the advice, the score of an experiment's cook, the
write of its state) runs on the quality worker (``feedchefquality``), and
the page only receives the answers; what happens on the main thread is a
state transition of a few dictionary entries. Nothing here starts an
experiment without the reader saying yes to the dialog that explains it.
"""

from functools import partial

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw

from . import accounts, feedback
from .feedchef import advice, history, optimizer
from .feedchef.recipe import recipe_to_dict
from .feedchefcontroller import PageController, guarded
from .feedchefqualityview import QualityContext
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
        self._upgrade_toast_pending = False
        self._health_job = None
        self.proposal_alert = None
        self._words = words
        self.experiment_banner = Adw.Banner(
            button_label=_('Stop Experiment'), use_markup=False)
        connect_weak(self.experiment_banner, 'button-clicked',
                     self._on_stop_experiment)
        column.append(self.experiment_banner)
        self.opt_state = page.storage.load_optimizer(page.recipe.id)
        self._acknowledge_upgrade()
        page.source.planner = weak_method(self._plan_cook)
        page.source.variant_listener = weak_method(self._variant_landed)
        self._sync_quality_ui()
        self.request_health()

    # The banners

    @guarded
    def _acknowledge_upgrade(self):
        """A version 2 experiment that was still running ended when the
        state was read (``optimizer.migrate`` ends it ``aborted``: the
        measure changed, and it must not be carried into the new verdict).
        The sidecar keeps the honest record only until it has been shown
        (otherwise every open of the page would announce it again), but
        the announcement itself waits for the page's first map: a toast
        needs a window, and this page is still bare here — it is not in
        the window yet, so showing it now would drop the message."""
        state = self.opt_state
        if not state or state['phase'] != optimizer.ABORTED \
                or state.get('outcome') != optimizer.UPGRADE_OUTCOME:
            return
        self._upgrade_toast_pending = True
        if not self._set_experiment({**state, 'outcome': 'aborted'}):
            # Not saved: the honest outcome is still what is stored, so
            # the next open tries the announcement again.
            self._upgrade_toast_pending = False
            return
        page = self.owner
        if page.get_root() is None:
            # The weak map hook dies with the page, and the pending flag
            # makes it fire at most once per controller.
            connect_weak(page, 'map', self._show_upgrade_toast)
        else:
            self._show_upgrade_toast()

    @guarded
    def _show_upgrade_toast(self, *_args):
        """The upgrade abort's announcement, at most once per controller:
        armed by ``_acknowledge_upgrade``, delivered on the page's first
        map (a later load reads ``aborted``, not the upgrade outcome, and
        arms nothing)."""
        if not self._upgrade_toast_pending:
            return
        self._upgrade_toast_pending = False
        feedback.show_toast(
            self.owner,
            _('The experiment ended: Babble measures this change '
              'differently now'))

    def _experiment_text(self):
        """"Experiment running (3 of 10)", or None."""
        state = self.opt_state
        if optimizer.phase(state) != optimizer.RUNNING:
            return None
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
            account_key=accounts.account_key(page.account))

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
        if optimizer.phase(self.opt_state) == optimizer.RUNNING:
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
        # hours"; %d is how many refreshes it takes.
        # The promise is exactly what the experiment measures: posts with
        # more public engagement (favourites, boosts and replies others
        # made) landing nearer the top of what is shown. It never reads
        # the reader's own actions, so it must not promise anything
        # personal ("posts you'll like"): no bare "better" either.
        body = ngettext(
            'Babble will alternate “%(change)s” with your recipe on your '
            'next %(count)d refresh, and keep it only if posts with more '
            'public engagement land nearer the top. You can stop at any '
            'time.',
            'Babble will alternate “%(change)s” with your recipe over your '
            'next %(count)d refreshes, and keep it only if posts with more '
            'public engagement land nearer the top. You can stop at any '
            'time.',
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
        self._set_experiment(optimizer.accept(state))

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
        self._sync_quality_ui()
        if optimizer.phase(state) != optimizer.RUNNING:
            self._outstanding = None
            return None
        if self._trial_out(page.source):
            # A refresh while a trial is unscored cooks the reader's recipe
            # as it is: not a trial, and nothing is reserved for it.
            return None
        new, plan = optimizer.next_cook(state, page.recipe)
        if new is not state:
            if self._set_experiment(new):
                feedback.show_toast(
                    page, _('The experiment ended because the recipe was '
                            'changed'))
        self._outstanding = plan.tag if plan.tag else None
        self._landed = False
        return plan if plan.tag else None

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
        worker().submit(lambda: optimizer.score_of([record], tag),
                        partial(weak_method(self._on_scored), tag))

    @guarded
    def _on_scored(self, tag, score):
        if tag == self._outstanding:
            self._outstanding, self._landed = None, False
        state = self._fresh_state()
        if optimizer.phase(state) != optimizer.RUNNING:
            return
        # score is the continuous arm reward, or None when the cook is no
        # sample (a recomposition with fewer than five new posts): the
        # optimizer logs that as a skip — it costs a trial of the fixed
        # budget, but feeds neither arm.
        new = optimizer.record_result(state, tag, score)
        if new is state:
            return
        if not self._set_experiment(new):
            return
        if new['phase'] in (optimizer.KEPT, optimizer.REVERTED):
            self._experiment_finished(new)

    @guarded
    def _experiment_finished(self, state):
        page = self.owner
        if state['phase'] == optimizer.REVERTED:
            if state.get('outcome') == 'inconclusive':
                # Not a verdict about the change: the fixed budget was
                # spent without enough changed posts to compare.
                feedback.show_toast(
                    page, _('Experiment finished: not enough new posts '
                            'to compare, so your recipe stays as it was'))
            else:
                feedback.show_toast(
                    page, _('Experiment finished: the change did not put '
                            'posts with more public engagement nearer the '
                            'top, so your recipe stays as it was'))
            return
        done = optimizer.result_recipe(state, page.recipe)
        if done is None or not page.switch_to(done):
            feedback.show_toast(
                page, _('Could not keep the change'))
            return
        feedback.show_toast(
            page, _('Experiment finished: change kept'),
            undo=weak_method(self.stop_experiment))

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
