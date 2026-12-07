# SPDX-License-Identifier: GPL-3.0-or-later
"""More Like This and the focus banner of a recipe's timeline page.

A controller of ``FeedChefTimelinePage`` (the page owns it, see
``feedchefcontroller``). It reads the page's ``recipe``, ``storage``,
``model`` and ``source``, owns the banner, and asks the page to ``cook()``.
"""

import gi

gi.require_version('Adw', '1')

from gi.repository import Adw

from . import feedback
from .feedchef.textutil import extract_focus
from .feedchefcontroller import PageController, guarded
from .i18n import gettext as _, ngettext
from .weakconnect import connect_weak

# Terms the focus banner names before "and N more".
BANNER_TERMS = 3


class FocusController(PageController):
    """The focus half of ``FeedChefTimelinePage``."""

    def __init__(self, page):
        super().__init__(page)
        # The focus banner sits above the timeline's own stack.
        self.banner = Adw.Banner(button_label=_('Clear Focus'),
                                 use_markup=False)
        connect_weak(self.banner, 'button-clicked', self.clear)

    @guarded
    def _shown_statuses(self):
        model = self.owner.model
        found = []
        for position in range(model.get_n_items()):
            status = getattr(model.get_item(position), 'status', None)
            if isinstance(status, dict):
                found.append(status)
        return found

    @guarded
    def more_like_this(self, status):
        page = self.owner
        tags, keywords = extract_focus(status, self._shown_statuses())
        if not tags and not keywords:
            feedback.show_toast(page, _('Nothing to focus on in this post'))
            return
        if not self._set(tags, keywords):
            # _save already reported why (could not save / recipe gone);
            # a success toast here would claim a save that never landed.
            return
        # Say both things the old toast hid: the focus is saved into
        # the recipe itself (it survives restarts and is shared with
        # the recipe), and the search behind it is the server's whole
        # search — it is not limited to the recipe's source.
        feedback.show_toast(
            page, _('Focus set from this post. It is saved in your '
                    'recipe, and its search can bring posts from '
                    'anywhere, not just this recipe’s source'))

    def _set(self, tags, keywords):
        """Store the focus (none when both are empty) and cook again.
        Returns whether the recipe was saved; on failure the in-memory
        focus is restored, so the page does not cook a focus that was
        never persisted under a toast claiming it was."""
        kitchen = self.owner.recipe.kitchen
        previous = (kitchen.active_focus_hashtags,
                    kitchen.active_focus_keywords,
                    kitchen.active_focus_weights,
                    kitchen.active_focus_strength)
        kitchen.active_focus_hashtags = tags or None
        kitchen.active_focus_keywords = keywords or None
        kitchen.active_focus_weights = None
        kitchen.active_focus_strength = 1.0
        if not self._save():
            (kitchen.active_focus_hashtags, kitchen.active_focus_keywords,
             kitchen.active_focus_weights,
             kitchen.active_focus_strength) = previous
            self.update_ui()
            return False
        return True

    @guarded
    def clear(self, *_args):
        self._set(None, None)

    @guarded
    def _save(self):
        page = self.owner
        try:
            kept = page.storage.update_recipe(page.recipe)
        except Exception as error:
            feedback.report_error(page, _('Could not save the recipe'),
                                  error)
            return False
        if not kept:
            feedback.show_toast(page, _('This recipe no longer exists'))
            return False
        self.update_ui()
        page.cook()
        return True

    @guarded
    def update_ui(self):
        page = self.owner
        kitchen = page.recipe.kitchen
        parts = ['#%s' % tag for tag in kitchen.active_focus_hashtags or []]
        parts += list(kitchen.active_focus_keywords or [])
        if parts:
            terms = ', '.join(parts[:BANNER_TERMS])
            extra = len(parts) - BANNER_TERMS
            if extra > 0:
                # Translators: %(terms)s lists the first hashtags and words
                # the timeline is focused on, such as "#a, #b, #c"; %(count)d
                # is how many more there are.
                terms = ngettext('%(terms)s and %(count)d more',
                                 '%(terms)s and %(count)d more',
                                 extra) % {'terms': terms, 'count': extra}
            last = getattr(getattr(page, 'source', None), 'last_audit', None)
            if isinstance(last, dict) and last.get('focus_unmatched'):
                # Translators: %s lists the hashtags and words the timeline
                # is focused on; none of the posts shown matches them, so
                # the posts are in the order the recipe asks for.
                self.banner.set_title(
                    _('No post here matches %s; showing your recipe’s '
                      'order') % terms)
            else:
                # Translators: %s lists the hashtags and words the timeline
                # is focused on, for example "#python, decorators"; the
                # search behind the focus is server-wide, not limited to
                # the recipe's source.
                self.banner.set_title(
                    _('Showing more like %s (from anywhere)') % terms)
        # The whole list, for when the title had to leave some out.
        tooltip = ', '.join(parts) if parts else None
        if parts:
            # Translators: the note after the focus terms; the focus is
            # stored in the recipe itself.
            note = _('Saved in this recipe. Its search is not limited '
                     'to the recipe’s source.')
            tooltip = '%s\n%s' % (tooltip, note) if tooltip else note
        self.banner.set_tooltip_text(tooltip)
        self.banner.set_revealed(bool(parts))
