# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef's transparency dialogs: Why This Post? explains one post of a
recipe's timeline and the Kitchen Report sums up its last cook. Both only
lay out what ``feedchef.auditreport`` words; they hold no page, client or
source, so closing one frees it."""

import os

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

try:
    gi.require_version('GnomeDesktop', '4.0')
    from gi.repository import GnomeDesktop  # noqa: E402
except (ValueError, ImportError):
    GnomeDesktop = None

from . import feedback, postcache  # noqa: E402
from .feedchef import auditreport, decisionlog  # noqa: E402
from .feedchef.words import Words  # noqa: E402
from .feedchefqualityview import QualityReport  # noqa: E402
from .i18n import gettext as _, ngettext  # noqa: E402
from .weakconnect import connect_weak, weak_method  # noqa: E402



def language_name(code):
    """A language code in the reader's language, or None when the desktop
    has no name for it."""
    if GnomeDesktop is None:
        return None
    try:
        return GnomeDesktop.get_language_from_locale(
            code.replace('-', '_'), None)
    except Exception:
        return None


WORDS = Words(_, ngettext, language_name)
STATUS_ICON = 'document-properties-symbolic'
# The report pages' icons, in order: the theme's properties icon, then the
# chef hat Babble ships. A stripped icon theme has no properties icon, and
# the app must not show a missing-image icon for its own report.
STATUS_ICONS = (STATUS_ICON, 'babble-feed-chef-symbolic')


def status_icon():
    """The report pages' icon that resolves in this display's theme."""
    display = Gdk.Display.get_default()
    if display is None:
        return STATUS_ICON
    theme = Gtk.IconTheme.get_for_display(display)
    return next((name for name in STATUS_ICONS if theme.has_icon(name)),
                STATUS_ICON)


def _row(row):
    widget = Adw.ActionRow(title=row.title, subtitle=row.subtitle,
                           use_markup=False)
    if row.value:
        value = Gtk.Label(label=row.value, valign=Gtk.Align.CENTER,
                          xalign=1.0)
        value.add_css_class('numeric')
        widget.add_suffix(value)
    return widget


def add_sections(page, sections):
    """A preferences group per section, a row per row; the groups."""
    groups = []
    for section in sections:
        group = Adw.PreferencesGroup(title=section.title)
        for row in section.rows:
            group.add(_row(row))
        page.add(group)
        groups.append(group)
    return groups


def launch_folder(parent, path, on_done):
    """Open *path* in the file manager (through the portal when
    sandboxed); *on_done(launcher, result)* answers."""
    launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(path))
    launcher.launch(parent, None, on_done)


class WhyThisPostDialog(feedback.ToastDialog):
    """The checks a post passed and how it was ranked. *found* is
    ``FeedChefSource.audit_for(id)``: ``(entry, record)``, or None."""

    def __init__(self, found):
        super().__init__(_('Why This Post?'))
        self.found = found is not None
        if found is None:
            self.set_content(Adw.StatusPage(
                icon_name=status_icon(), title=_('No Record for This Post'),
                description=_('This post isn’t in the record Feed Chef '
                              'keeps while this timeline is open.')))
            return
        entry, record = found
        add_sections(self.page,
                     auditreport.explain_post(entry, record, WORDS))


class KitchenReportDialog(feedback.ToastDialog):
    """What the last cook did, with Copy Report, Open Logs Folder and
    Clear Audit Logs. *records* are the audit records of its pages. With
    *quality* (a ``feedchefqualityview.QualityContext``) the report also has
    the Quality section, which the worker fills in; *focus_quality* puts
    the keyboard focus there. With *quality_only* it is the Quality section
    alone ("Improve This Recipe"), which needs no cook on screen."""

    def __init__(self, records, quality=None, focus_quality=False,
                 quality_only=False):
        super().__init__(_('Improve This Recipe') if quality_only
                         else _('Kitchen Report'))
        self.alert = None
        self.quality = None
        if quality_only and quality is not None:
            self.report = auditreport.cook_report([], WORDS)
            self.quality = QualityReport(self, quality, WORDS, focus_quality)
            return
        self.report = auditreport.cook_report(records, WORDS)
        if not self.report.pages:
            self._show_empty()
            return
        groups = add_sections(self.page, self.report.sections)
        # The recipe's settings sit under the cook's title.
        groups[0].set_description(self.report.settings)
        if quality is not None:
            self.quality = QualityReport(self, quality, WORDS, focus_quality)
        group = Adw.PreferencesGroup()
        self.copy_row = Adw.ButtonRow(
            title=_('_Copy Report'), use_underline=True,
            start_icon_name='edit-copy-symbolic')
        connect_weak(self.copy_row, 'activated', self._on_copy)
        group.add(self.copy_row)
        self.folder_row = Adw.ButtonRow(
            title=_('Open _Logs Folder'), use_underline=True,
            start_icon_name='folder-symbolic',
            sensitive=os.path.isdir(decisionlog.log_dir()))
        connect_weak(self.folder_row, 'activated', self._on_folder)
        group.add(self.folder_row)
        self.page.add(group)
        # Clearing is apart from the harmless rows above it.
        danger = Adw.PreferencesGroup()
        self.clear_row = Adw.ButtonRow(
            title=_('Clear _Audit Logs'), use_underline=True,
            start_icon_name='user-trash-symbolic')
        self.clear_row.add_css_class('destructive-action')
        connect_weak(self.clear_row, 'activated', self._on_clear)
        danger.add(self.clear_row)
        self.page.add(danger)

    def _show_empty(self):
        self.set_content(Adw.StatusPage(
            icon_name=status_icon(), title=_('No Report Yet'),
            description=_('Load some posts in this timeline, and a '
                          'summary will appear here.')))

    def _on_copy(self, _row):
        display = self.get_display()
        if display is None:
            return
        display.get_clipboard().set(self.report.text)
        self.toast(_('Report copied'))

    def _on_folder(self, _row):
        path = decisionlog.log_dir()
        if not os.path.isdir(path):
            self.toast(_('There are no audit logs yet'))
            return
        launch_folder(self.get_root(), path, weak_method(self._on_launched))

    def _on_launched(self, launcher, result):
        try:
            launcher.launch_finish(result)
        except GLib.Error as error:
            self.error(_('Could not open the folder'), error)

    def _on_clear(self, _row):
        self.alert = feedback.confirm(
            self.clear_row, _('Clear Audit Logs?'),
            _('This deletes the audit history Feed Chef keeps on this '
              'computer, for all your recipes. Your recipes and '
              'timelines are not affected.'),
            _('_Clear Logs'), weak_method(self._clear_confirmed))

    def _clear_confirmed(self):
        _removed, failed = decisionlog.clear()
        # A cached list carries the audit records of its cook: they are
        # part of the history the reader just asked to delete.
        postcache.forget_all()
        # The counts above are gone with the logs: show none.
        self.report = auditreport.cook_report([], WORDS)
        self._show_empty()
        if failed:
            self.toast(_('Some audit logs could not be deleted'))
        else:
            self.toast(_('Audit logs cleared'))
