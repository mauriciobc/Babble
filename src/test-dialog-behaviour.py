#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""What the migrated dialogs do, independent of how they are built.

The dialog base merge (feedback.ToastDialog) moved five dialogs off their
hand-built scaffolds. dialog bases checks the scaffold; this file checks
behaviour a user or caller can see, using only what each dialog exposed
before the migration, so the same file runs against the commit before it
and proves nothing moved:

- collection editor: title and Save/Create label follow the mode, and
  Save is only sensitive with a name;
- notification policy: closing after a change sends the PATCH, closing
  without one sends nothing, and when it was opened from Preferences the
  confirmation lands on the still-open Preferences dialog, not behind it;
- Wrapped: the year and style controls sit at the start of the header,
  Save at the end;
- profile editor: Save follows a real change, and closing with an unsaved
  change asks before discarding instead of closing; an account that
  carries the Mastodon 4.6 profile-tab flags builds, and its media-replies
  switch follows the media switch;
- Enter: in the form dialogs (collection, list, advanced search, profile)
  Enter in a text row presses the affirmative button, and not while that
  button is insensitive; Create stays insensitive while a collection is
  sent, so it cannot be sent twice.

Exits 77 (skip) without a display or a compiled bundle."""

import os
# Never the user's real dconf: a test that builds a window restores the
# real stored account, and one that finds no keyring entry forgets it.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import re
import sys
import time

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Graphene', '1.0')

from gi.repository import Adw, Gio, GLib, Graphene, Gtk

if not os.environ.get('DISPLAY') \
        and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available')
    sys.exit(77)

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
builddir = os.environ.get('BABBLE_BUILDDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

bundle = os.path.join(builddir, 'src', 'babble.gresource')
if not os.path.exists(bundle):
    print('SKIP - no compiled babble.gresource; run meson compile first')
    sys.exit(77)
Gio.Resource.load(bundle)._register()

from src import (collectionedit, lists, main as babble_main,
                 notificationpolicy, profileedit, search, wrapped)
from src.clientinstance import (DEFAULT_COLLECTION_MAX_DESCRIPTION_LENGTH,
                                DEFAULT_COLLECTION_MAX_ITEMS,
                                DEFAULT_COLLECTION_MAX_NAME_LENGTH)
from src.window import BabbleWindow

failures = []


def check(name, condition, detail=''):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s%s' % (name, (': ' + str(detail)) if detail else ''))


def pump(iterations=40):
    context = GLib.MainContext.default()
    for _ in range(iterations):
        while context.iteration(False):
            pass
        GLib.usleep(3000)


def wait_for(condition, seconds=2.0):
    """Run the main loop until *condition()* holds or *seconds* pass. Layout
    and mapping follow the compositor's frames, so a fixed number of
    iterations is not enough when the machine is busy."""
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        pump(1)
    return condition()


class _Client:
    """Records requests; never completes them unless told to."""
    token = None
    instance_info = None
    instance = 'https://example.org'

    def collection_limits(self):
        return {'max_items': DEFAULT_COLLECTION_MAX_ITEMS,
                'max_name_length': DEFAULT_COLLECTION_MAX_NAME_LENGTH,
                'max_description_length':
                    DEFAULT_COLLECTION_MAX_DESCRIPTION_LENGTH}

    def __init__(self):
        self.requests = []

    def request_async(self, method, path, *args, **kwargs):
        self.requests.append((method, path, kwargs))

    def request_finish(self, result):
        if isinstance(result, GLib.Error):
            raise result
        return result

    def multipart_async(self, method, path, **kwargs):
        self.requests.append((method, path, kwargs))

    def is_supported(self, *_args, **_kwargs):
        return True


Gio.Application.register(babble_main.BabbleApplication(version='test'), None)
app = Gio.Application.get_default()
window = BabbleWindow(application=app)
window.present()
pump()


# -- collection editor -------------------------------------------------
new = collectionedit.CollectionEditDialog(_Client())
check('a new collection is titled New Collection',
      new.get_title() == 'New Collection', new.get_title())
check('a new collection offers Create',
      new.save_button.get_label() == '_Create', new.save_button.get_label())
new.name_row.set_text('')
check('Create is insensitive without a name',
      not new.save_button.get_sensitive())
new.name_row.set_text('Reading list')
check('Create is sensitive with a name', new.save_button.get_sensitive())
new.name_row.set_text('   ')
check('a blank name does not count', not new.save_button.get_sensitive())

existing = {'id': '7', 'name': 'Reading list', 'description': '',
            'language': None, 'tag': None, 'discoverable': True,
            'sensitive': False, 'items': []}
edit = collectionedit.CollectionEditDialog(_Client(), existing)
check('an existing collection is titled Edit Collection',
      edit.get_title() == 'Edit Collection', edit.get_title())
check('an existing collection offers Save',
      edit.save_button.get_label() == '_Save', edit.save_button.get_label())


# -- notification policy -----------------------------------------------
def policy_dialog():
    client = _Client()
    dialog = notificationpolicy.NotificationPolicyDialog(client, window)
    loaded = {key: 'accept'
              for key, _t, _s in notificationpolicy.POLICY_FIELDS}
    dialog.on_loaded(client, loaded)
    dialog.present(window)
    pump()
    return client, dialog


client, unchanged = policy_dialog()
unchanged.close()
pump()
patches = [r for r in client.requests if r[0] == 'PATCH']
check('closing the policy unchanged sends nothing', not patches, patches)

client, changed = policy_dialog()
first_key = notificationpolicy.POLICY_FIELDS[0][0]
changed.filter_rows[first_key].set_selected(1)
changed.close()
pump()
patches = [r for r in client.requests if r[0] == 'PATCH']
check('closing the policy after a change sends one PATCH',
      len(patches) == 1, patches)
check('the PATCH carries only the changed field',
      bool(patches) and patches[0][2].get('form') == {first_key: 'filter'}
      and patches[0][2].get('json_body') is None,
      patches[0][2] if patches else None)


# The policy dialog opened from Preferences: its parent is the
# Preferences dialog, which is still open when the policy closes. A
# toast on the window would be covered by it, so the confirmation must
# land on the Preferences dialog's own overlay.
from src import preferences

prefs = preferences.PreferencesDialog(window)
prefs.present(window)
pump()


def _setting_rows(widget):
    """Switch and combo rows under *widget*, in tree order."""
    found = []
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, (Adw.SwitchRow, Adw.ComboRow)):
            found.append(child)
        found.extend(_setting_rows(child))
        child = child.get_next_sibling()
    return found


check('the first page is Appearance, no longer a 30-row General',
      prefs.get_visible_page_name() == 'appearance')
_counts = {}
for _name in ('appearance', 'reading', 'home', 'timelines'):
    prefs.set_visible_page_name(_name)
    pump()
    _counts[_name] = len(_setting_rows(prefs.get_visible_page()))
check('each split page holds a manageable number of settings',
      all(0 < n <= 20 for n in _counts.values()), _counts)
for _name in ('appearance', 'reading', 'home', 'timelines', 'notifications'):
    prefs.set_visible_page_name(_name)
    pump()
    _keys = [k.lower() for row in _setting_rows(prefs.get_visible_page())
             for k in re.findall(r'_(\w)', row.get_title())]
    check('%s: every access key is used once' % _name,
          len(_keys) == len(set(_keys)),
          sorted(k for k in set(_keys) if _keys.count(k) > 1))


def _find(widget, kind):
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, kind):
            return child
        found = _find(child, kind)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None


prefs.set_visible_page_name('reading')
pump()
_toggles = _find(prefs.get_visible_page(), Adw.ToggleGroup)
_viewer = prefs.settings
_was = _viewer.get_enum('media-viewer-mode')
_toggles.set_active_name('fullscreen')
check('the photo viewer toggle writes its setting',
      _viewer.get_enum('media-viewer-mode') == 1)
_viewer.set_enum('media-viewer-mode', 0)
check('and follows the setting',
      _toggles.get_active_name() == 'box')
_viewer.set_enum('media-viewer-mode', _was)
prefs.set_visible_page_name('appearance')
on_prefs, on_window = [], []
prefs.add_toast = lambda toast: on_prefs.append(toast.get_title())
window_add = window.add_toast
window.add_toast = lambda toast: on_window.append(toast.get_title())
client = _Client()
nested = notificationpolicy.NotificationPolicyDialog(client, prefs)
nested.on_loaded(client, {key: 'accept'
                          for key, _t, _s in notificationpolicy.POLICY_FIELDS})
nested.present(prefs)
pump()
nested.filter_rows[first_key].set_selected(1)
nested.close()
pump()
patch = [r for r in client.requests if r[0] == 'PATCH']
if patch:
    patch[0][2]['callback'](client, {})
pump()
check('a policy change opened from Preferences toasts on Preferences',
      on_prefs == ['Notification settings updated'] and not on_window,
      'preferences %r, window %r' % (on_prefs, on_window))
window.add_toast = window_add
prefs.force_close()
pump()


# -- Wrapped header ----------------------------------------------------
def header_side(widget, header):
    """'start' or 'end' by where *widget* is laid out in *header*."""
    ok, point = widget.compute_point(header, Graphene.Point().init(0, 0))
    if not ok:
        return None
    return 'start' if point.x < header.get_width() / 2 else 'end'


dialog = wrapped.WrappedDialog(window, _Client(), year=2026)
for widget in (dialog.save_button, dialog.style_button,
               dialog.year_dropdown):
    widget.set_visible(True)
dialog.present(window)
pump()
header = dialog.save_button.get_ancestor(Adw.HeaderBar)
# The header has no size until the dialog has been through a frame. 10 s is
# only a ceiling: on timeout the checks below fail as they always did.
if header is not None:
    wait_for(lambda: header.get_width() > 0 and all(
        w.get_mapped() and w.get_width() > 0 for w in (
            dialog.save_button, dialog.style_button,
            dialog.year_dropdown)), seconds=10.0)
check('Wrapped has a header bar holding its controls', header is not None)
if header is not None:
    check('Save as Image is at the end of the header',
          header_side(dialog.save_button, header) == 'end')
    check('Style is at the start of the header',
          header_side(dialog.style_button, header) == 'start')
    check('the year picker is at the start of the header',
          header_side(dialog.year_dropdown, header) == 'start')

# The /state answer: a missing endpoint is the empty page, any other
# failure is the error page (as for the report itself), not "no report".
for code, page_name in ((404, 'status'), (500, 'error')):
    dialog._state_year = 2026
    dialog.stack.set_visible_child_name('loading')
    dialog._on_state(dialog.client, GLib.Error.new_literal(
        Gio.io_error_quark(), 'state failed', code))
    check('Wrapped /state %d shows the %s page' % (code, page_name),
          dialog.stack.get_visible_child_name() == page_name,
          dialog.stack.get_visible_child_name())
dialog.force_close()
pump()


# -- profile editor ----------------------------------------------------
account = {'id': '1', 'acct': 'ada@example.org', 'username': 'ada',
           'display_name': 'Ada Lovelace', 'note': '', 'fields': [],
           'source': {'note': '', 'fields': [], 'privacy': 'public',
                      'sensitive': False, 'language': 'en'}}
editor = profileedit.ProfileEditDialog(_Client(), account, window)
editor.present(window)
pump()
check('Save is insensitive before any change',
      not editor.save_button.get_sensitive())
check('an unchanged editor can close', editor.get_can_close())

editor.name_row.set_text('Ada King')
pump()
check('Save is sensitive after a change', editor.save_button.get_sensitive())
check('a changed editor refuses to close on its own',
      not editor.get_can_close())

editor.close()
pump()
prompt = window.get_visible_dialog()
check('closing with a change asks before discarding',
      isinstance(prompt, Adw.AlertDialog), type(prompt).__name__)
check('the editor is still open behind the prompt',
      editor in list(window.get_dialogs()) if hasattr(window, 'get_dialogs')
      else editor.get_mapped())

editor.force_close()
pump()

# A Mastodon 4.6 account carries the profile-tab flags; the editor then
# builds the Profile Tabs group and ties the media-replies switch to the
# media switch. That path once raised (GLib.BindingFlags does not exist),
# so Edit Profile did nothing on servers that send the flags.
tabbed = dict(account, show_media=True, show_media_replies=True,
              show_featured=True)
try:
    tabs = profileedit.ProfileEditDialog(_Client(), tabbed, window)
except Exception as error:
    tabs = None
    check('the editor builds for an account with profile tabs', False,
          repr(error))
else:
    check('the editor builds for an account with profile tabs', True)
if tabs is not None:
    media = tabs.tab_rows.get('show_media')
    replies = tabs.tab_rows.get('show_media_replies')
    check('the profile tab switches are shown',
          media is not None and replies is not None)
    if media is not None and replies is not None:
        media.set_active(False)
        check('media replies is disabled while media is off',
              not replies.get_sensitive())
        media.set_active(True)
        check('media replies is enabled again with media on',
              replies.get_sensitive())


# -- Enter -------------------------------------------------------------
# wait_for (above) is used here: a button ignores activation until it is
# mapped, and a pressed button emits clicked only after its press
# animation, so both are waited for by the clock.
def shown(dialog, button):
    dialog.present(window)
    # A ceiling, not a delay: the dialog is shown after the compositor's
    # next frames, and 2 s was not enough with four tests sharing it.
    return wait_for(lambda: window.get_visible_dialog() is dialog
                    and button.get_mapped(), 10.0)


# The discard prompt above outlives the editor it asked for; under it a
# dialog is not the one Enter reaches.
while window.get_visible_dialog() is not None:
    window.get_visible_dialog().force_close()
    pump()


def press_enter(row, button):
    """Enter in *row* as GTK delivers it; True if *button* was clicked.
    The row takes focus first, as it has when someone types into it:
    with *button* insensitive the dialog activates its focus widget
    instead, and unfocused that would be Cancel."""
    clicked = []
    handler = button.connect('clicked', lambda *_a: clicked.append(1))
    row.grab_focus()
    _find(row, Gtk.Text).emit('activate')
    wait_for(lambda: clicked, 0.6)
    button.disconnect(handler)
    return bool(clicked)


client = _Client()
collection = collectionedit.CollectionEditDialog(client)
check('the collection editor is shown', shown(collection,
                                                 collection.save_button))
check('Enter with no name does not create a collection',
      not press_enter(collection.name_row, collection.save_button)
      and not client.requests, client.requests)
check('and leaves the editor open',
      window.get_visible_dialog() is collection)
collection.name_row.set_text('Reading list')
check('Enter in the account search does not create a collection',
      not press_enter(collection.search_row, collection.save_button)
      and not client.requests, client.requests)
check('Enter in the name creates the collection',
      press_enter(collection.name_row, collection.save_button)
      and [r[:2] for r in client.requests] == [('POST', '/collections')],
      client.requests)
# Insensitive is the guarantee: GTK delivers no click to it, and Enter
# goes through the same check (above).
check('Create is insensitive while the collection is sent',
      not collection.save_button.get_sensitive())
if client.requests:
    client.requests[0][2]['callback'](
        client, GLib.Error.new_literal(GLib.quark_from_string('test'),
                                       'refused', 1))
    pump()
check('Create is sensitive again after a failed save',
      collection.save_button.get_sensitive())
collection.force_close()
pump()

client = _Client()
editor = lists.ListEditor(client)
check('the list editor is shown', shown(editor, editor.save_button))
editor.title_row.set_text('Friends')
check('Enter in the title creates the list',
      press_enter(editor.title_row, editor.save_button)
      and [r[:2] for r in client.requests] == [('POST', '/lists')],
      client.requests)
editor.force_close()
pump()

advanced = search.AdvancedSearchDialog()
results = []
advanced.on_result = results.append
search_button = advanced.get_default_widget()
check('the advanced search is shown', shown(advanced, search_button))
advanced.query_row.set_text('gnome')
check('Enter in the query searches',
      press_enter(advanced.query_row, search_button)
      and results == ['gnome'], results)
pump()

client = _Client()
editor = profileedit.ProfileEditDialog(client, account, window)
check('the profile editor is shown', shown(editor, editor.save_button))
check('Enter in an unchanged profile saves nothing',
      not press_enter(editor.name_row, editor.save_button)
      and not client.requests, client.requests)
editor.add_field('Pronouns', 'they/them')
check('a field added later opts in to Enter',
      all(row.get_activates_default()
          for field in editor.fields
          for row in (field.name_row, field.value_row)))
editor.name_row.set_text('Ada King')
pump()
check('Enter in the display name saves the profile',
      press_enter(editor.name_row, editor.save_button)
      and len(client.requests) == 1, client.requests)
editor.force_close()
pump()

if failures:
    print('%d checks failed' % len(failures))
    sys.exit(1)
print('all dialog behaviour checks passed')
