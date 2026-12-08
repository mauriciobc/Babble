# SPDX-License-Identifier: GPL-3.0-or-later
"""The question asked before a shared Feed Chef recipe is stored."""

import copy

import gi

gi.require_version('Adw', '1')

from gi.repository import Adw, GObject

from . import feedback, pagenav
from . import feedchefexplain
from .appsettings import settings as app_settings
from .feedchef.sentence import chef_line
from .feedchefbuilder import storage_for
from .feedchefpages import recipe_stored
from .feedchefpreview import CloseWhenFeedChefOff, FeedChefPreviewDialog
from .i18n import gettext as _
from .weakconnect import connect_weak


def present_import(parent, account, recipe):
    """Ask before a shared recipe is stored. A recipe with the same id is
    replaced, which is said, since the old one is lost; otherwise the
    recipe is added. Preview cooks the incoming recipe first (nothing is
    stored), and the question comes back after it.
    Returns the dialog."""
    existing = storage_for(account).get_recipe_by_id(recipe.id)
    chef = chef_line(recipe, feedchefexplain.WORDS)
    if existing is not None:
        heading = _('Replace Recipe?')
        body = _('This replaces your recipe “%s”.') % existing.meta.name
        action, label = 'replace', _('_Replace')
        appearance = Adw.ResponseAppearance.DESTRUCTIVE
    else:
        heading = _('Import Recipe?')
        body = _('Import “%s” into this account?') % recipe.meta.name
        action, label = 'import', _('_Import')
        appearance = Adw.ResponseAppearance.SUGGESTED
    if chef:
        body = '%s\n%s' % (body, chef)

    dialog = _ImportDialog(heading=heading, body=body)
    dialog.add_response('cancel', _('_Cancel'))
    dialog.add_response('preview', _('_Preview'))
    dialog.add_response(action, label)
    dialog.set_response_appearance(action, appearance)
    dialog.set_default_response('cancel')
    dialog.set_close_response('cancel')
    # Closes itself when Feed Chef turns off, as the builder and the
    # preview do.
    dialog.watch_feed_chef_key()

    flow = _ImportFlow(parent, account, recipe, action)
    connect_weak(dialog, 'response', flow.on_response)
    # The dialog keeps the flow; the flow never names the dialog, so no
    # cycle forms (the handler above holds the flow weakly).
    dialog._flow = flow
    dialog.present(parent)
    return dialog


class _ImportDialog(CloseWhenFeedChefOff, Adw.AlertDialog):
    """The import question, closed when `feed-chef-enabled` turns off."""


class _ImportFlow(GObject.Object):
    """What the import question does with its answer. The dialog owns it
    (an attribute) and its handlers are weakly connected, as the leak
    rule asks; it holds the window weakly, never the dialog."""

    def __init__(self, parent, account, recipe, action):
        super().__init__()
        self._parent = parent.weak_ref()
        self.account = account
        self.recipe = recipe
        self.action = action

    def on_response(self, _dialog, answer):
        parent = self._parent()
        if parent is None or answer not in ('preview', self.action):
            return
        # A late answer after Feed Chef was turned off stores nothing.
        if not app_settings().get_boolean('feed-chef-enabled'):
            return
        if answer == 'preview':
            _preview_import(parent, self.account, self.recipe)
            return
        try:
            storage_for(self.account).save_recipe(self.recipe)
        except Exception as error:
            feedback.report_error(parent, _('Could not save the recipe'),
                                  error)
            return
        recipe_stored(parent, self.account, self.recipe)
        feedback.show_toast(parent, _('Recipe imported'))

    def on_preview_closed(self, _preview):
        parent = self._parent()
        if parent is not None and app_settings().get_boolean(
                'feed-chef-enabled'):
            present_import(parent, self.account, self.recipe)


def _preview_import(parent, account, recipe):
    """Cook the incoming recipe in the preview (a copy: nothing is stored,
    and the preview leaves no audit record or decision log), then ask again
    if the reader closed it and Feed Chef is still on."""
    client = pagenav.client_of(parent)
    if client is None:
        present_import(parent, account, recipe)
        return
    preview = FeedChefPreviewDialog(client, account, copy.deepcopy(recipe))
    flow = _ImportFlow(parent, account, recipe, '')
    connect_weak(preview, 'closed', flow.on_preview_closed)
    preview._flow = flow
    preview.present(parent)
