# SPDX-License-Identifier: GPL-3.0-or-later
"""Fetch, filter and unread state for the notifications list.

The page is the widget. These methods are the controller that used to
live on it: paging, the type filter, the policy summary, announcements,
the read marker and clear-all. They use the page as ``self``.
"""

import logging

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from .i18n import gettext as _, ngettext

from gi.repository import Adw, GLib

from . import feedback, pagenav
from .api import accounts as api_accounts
from .api import announcements as api_announcements
from .api import annual_reports as api_annual_reports
from .api import markers as api_markers
from .api import notifications as api_notifications
from .capabilities import (ANNUAL_REPORT_STATE_API_VERSION,
                           NOTIFICATION_POLICY_API_VERSION)
from .mastodon import summarize_error_markup
from .pages import PagedPosts
from .statustext import parse_content
from .timelinebase import id_key

_log = logging.getLogger(__name__)


# Relationships fetched for "Follow Back", shared by every notifications
# page and keyed by (instance, account id) so recycled rows and a second
# page do not ask again. The endpoint takes 40 ids; Catch Up's pipeline
# fetches relationships in batches of the same number.
RELATIONSHIP_BATCH = 40
_RELATIONSHIPS = {}
_RELATIONSHIPS_PENDING = set()


UNREAD_COUNT_LIMIT = api_notifications.UNREAD_COUNT_LIMIT
unread_badge_text = api_notifications.unread_badge_text


def filtering_supported(client):
    """Whether the server has the 4.3.0 notification features: the
    policy, its requests and ``unread_count``.

    ``when_unknown=True`` on purpose. The notifications page is built at
    sign-in, possibly before ``instance_info`` has arrived, and a server
    that says nothing may be a Mastodon too old to say (then the call
    answers an error, which hides the banner and leaves the badge at
    zero, as before). A *known* number under the gate is the only "no"
    worth skipping the request for.
    """
    return client.is_supported(NOTIFICATION_POLICY_API_VERSION,
                               when_unknown=True)


class NotificationController:
    # Data

    def _fetch_params(self, base):
        """Merge the quick filter's ``types[]`` and the persisted
        ``exclude_types[]`` (docs.joinmastodon.org/methods/
        notifications); a request for one account also asks for the
        filtered notifications held back from the main list."""
        params = dict(base)
        types = self.FILTERS[self.filter]
        if types:
            params['types[]'] = types
        excluded = [t for t in self._applied_excluded
                    if t not in (types or ())]
        if excluded:
            params['exclude_types[]'] = excluded
        if self.account_id is not None:
            params['account_id'] = self.account_id
            params['include_filtered'] = 'true'
        return params

    def _finish(self, result):
        return api_notifications.index_finish(self.client, result)

    # Follow Back

    def _request_relationships(self):
        """Ask for the relationship of every single-follower row, in
        batches.

        Rows bind faster than a request returns, so a page of follow
        notifications would otherwise open one request per row. This runs
        after the model has merged the page, so only rows that will show
        a Follow Back button are asked about: several followers merged
        into one row never do. The answer re-emits the rows it covers so
        each one rebinds with its state.
        """
        client = self.client
        if not getattr(client, 'token', None):
            return
        instance = getattr(client, 'instance', '')
        for position in range(self.model.get_n_items()):
            item = self.model.get_item(position)
            if item.kind != 'follow' or len(item.actors) != 1:
                continue
            actor = item.actors[0]
            key = (instance, actor.get('id'))
            if actor.get('id') is None or key in _RELATIONSHIPS \
                    or key in _RELATIONSHIPS_PENDING:
                continue
            self._relationship_queue[key] = actor
        self._drain_relationship_queue()

    def _drain_relationship_queue(self):
        client = self.client
        if client is None or self._relationship_busy \
                or not self._relationship_queue:
            return
        batch = list(self._relationship_queue.items())[:RELATIONSHIP_BATCH]
        for key, _actor in batch:
            del self._relationship_queue[key]
            _RELATIONSHIPS_PENDING.add(key)
        instance = getattr(client, 'instance', '')
        self._relationship_busy = True

        def done(client, result, _data=None):
            self._relationship_busy = False
            try:
                data = api_accounts.relationships_all_finish(client, result)
            except GLib.Error:
                data = None
            for key, _actor in batch:
                _RELATIONSHIPS_PENDING.discard(key)
            arrived = set()
            for entry in data or []:
                if isinstance(entry, dict) and entry.get('id') is not None:
                    key = (instance, str(entry['id']))
                    _RELATIONSHIPS[key] = entry
                    arrived.add(key)
            # Ids queued while this was in flight go out now.
            self._drain_relationship_queue()
            self._relationships_arrived(instance, arrived)

        api_accounts.relationships_async(
            client, [str(actor['id']) for _key, actor in batch],
            callback=done)

    def _relationships_arrived(self, instance, keys):
        """Re-emit the follow rows whose answer just came, so the ones
        on screen rebind; the rest pick it up when they are built."""
        if not keys:
            return
        for position in range(self.model.get_n_items()):
            item = self.model.get_item(position)
            if item.kind == 'follow' and len(item.actors) == 1 \
                    and (instance, str(item.actors[0].get('id'))) in keys:
                self.model.items_changed(position, 1, 1)

    def _paging_fetch(self, params, callback, cancellable):
        """One page request, with the type filters merged in.

        The filter merge is what makes this endpoint different from a
        timeline's, so it belongs in the seam the base calls rather than
        in a copy of the request.
        """
        api_notifications.index_async(
            self.client, params=self._fetch_params(params),
            callback=callback, cancellable=cancellable)

    def _loading_released(self):
        # A dropped request gave up the loading flag: its quiet catch-up
        # is over too.
        self._quiet = False

    def on_page_loaded(self, client, result):
        ticket = self._ticket
        quiet = self._quiet
        try:
            notifications = self._finish(result)
        except GLib.Error as e:
            if ticket is not None and not ticket.wanted():
                PagedPosts._drop_loading(self)
                return
            self.model.loading = False
            self._quiet = False
            if quiet:
                # A catch-up of an empty list: it keeps saying empty.
                return
            self.error_page.set_description(
                summarize_error_markup(e))
            self.stack.set_visible_child_name('error')
            return
        except Exception:
            _log.exception('notifications: first page finish raised')
            if ticket is not None and not ticket.wanted():
                PagedPosts._drop_loading(self)
                return
            self.model.loading = False
            self._quiet = False
            if quiet:
                return
            self.error_page.set_description('')
            self.stack.set_visible_child_name('error')
            return
        if ticket is not None and not ticket.wanted():
            PagedPosts._drop_loading(self)
            return
        self.model.loading = False
        self._quiet = False

        if not notifications:
            if self.model.get_n_items() == 0:
                self.stack.set_visible_child_name('empty')
            else:
                self.model.exhausted = True
            return
        if self.model.get_n_items() == 0:
            self._pin_top = True
            GLib.timeout_add(500, self._unpin_top)
        self.model.append_page(notifications)
        self._request_relationships()
        self.stack.set_visible_child_name('list')
        if self._is_visible():
            self.mark_read()

    def on_older_loaded(self, client, result):
        ticket = self._ticket
        try:
            notifications = self._finish(result)
        except GLib.Error:
            if ticket is not None and not ticket.wanted():
                PagedPosts._drop_older(self)
                return
            self._loading_older = False
            self._release_bottom()
            return
        except Exception:
            _log.exception('notifications: older page finish raised')
            if ticket is not None and not ticket.wanted():
                PagedPosts._drop_older(self)
                return
            self._loading_older = False
            self._release_bottom()
            return
        if ticket is not None and not ticket.wanted():
            PagedPosts._drop_older(self)
            return
        self._loading_older = False
        added = self.model.append_page(notifications)
        self._request_relationships()
        if not added:
            self.model.exhausted = True
            if self.model.get_n_items() == 0:
                self.stack.set_visible_child_name('empty')
        # The page has landed (or there is none), so the bottom lock does
        # not have to wait out its debounce before the next one can go out.
        self._release_bottom()

    def refresh(self, _button=None):
        """Reload the newest notifications; an empty list reloads from
        scratch, which also recovers from the error page."""
        self._quiet = False
        if self.client.token and self.account_id is None:
            self.fetch_policy()
            self.load_announcements()
        if self.model.get_n_items() == 0:
            self.load()
        else:
            self.on_refresh()

    def pull_refresh(self):
        """A pull at the top of the list refreshes, the way the timeline
        page's does: ``_RefreshGesture`` is installed on both, and it
        calls this name. This list has no overshoot spinner, so the pull
        is the same reload as the button."""
        self.refresh()

    def on_refresh(self, _button=None):
        # Paging's refresh(), which uses min_id for this endpoint.
        self._quiet = False
        PagedPosts.refresh(self)

    def catch_up(self):
        """Ask quietly for what is newer than the top of the list.

        This is the page being opened or the stream coming back, not the
        reader pressing refresh, so it is the one request the list
        needs: no policy or announcements, no spinner over an empty
        list, and no error toast when it fails -- the reader asked for
        nothing, and a stale list is what they already had.
        """
        if self.account_id is not None or not self.client.token \
                or self.model.loading:
            return
        if self.model.get_n_items() == 0:
            if self.stack.get_visible_child_name() != 'empty':
                # Never loaded, or failed: a full load is the recovery.
                self.load()
                return
            self._quiet = True
            self.model.loading = True
            self._request(self._first_page_params(), self.on_page_loaded,
                          on_drop=PagedPosts._drop_loading,
                          owns_loading=True)
        else:
            self._quiet = True
            PagedPosts.refresh(self)

    def on_refresh_loaded(self, client, result):
        ticket = self._ticket
        quiet = self._quiet
        try:
            notifications = self._finish(result)
        except GLib.Error as e:
            if ticket is not None and not ticket.wanted():
                PagedPosts._drop_refresh(self)
                return
            self.model.loading = False
            self._quiet = False
            if not quiet:
                feedback.report_error(self, _('Refresh failed'), e)
            return
        except Exception:
            _log.exception('notifications: refresh finish raised')
            if ticket is not None and not ticket.wanted():
                PagedPosts._drop_refresh(self)
                return
            self.model.loading = False
            self._quiet = False
            if not quiet:
                feedback.show_toast(self, _('Refresh failed'))
            return
        if ticket is not None and not ticket.wanted():
            PagedPosts._drop_refresh(self)
            return
        self.model.loading = False
        self._quiet = False
        if notifications:
            self.model.prepend_page(notifications)
            self._request_relationships()
            self._marked_read = False
        if self.model.get_n_items() == 0:
            self.stack.set_visible_child_name('empty')
        if self._is_visible():
            # Marking read is what clears the badge here.
            self.mark_read()
        else:
            self.fetch_unread()

    def _unpin_top(self):
        self._pin_top = False
        return GLib.SOURCE_REMOVE

    def on_scroll_position(self, adjustment):
        # The list view scrolls its first row into view when it is first
        # populated, which hides the leading date heading.
        if self._pin_top and adjustment.get_value() > 0:
            adjustment.set_value(0)
            return
        if adjustment.get_upper() > 0 and self.on_scroll_near_end(adjustment):
            self.load_older()

    # Streaming

    def on_stream_notification(self, notification):
        """A notification arrived on the user stream."""
        self.merge_notifications([notification])

    def merge_notifications(self, notifications):
        """Merge newer notifications from the stream or the poller into
        the list (honouring the type filters) and bump the unread badge
        unless the list is on screen.

        A batch is one splice and one marker or badge update: a poll of
        twenty fed in one at a time reflowed the list twenty times and
        sent twenty markers that could land out of order.
        """
        if self.account_id is not None:
            return
        types = self.FILTERS[self.filter]
        wanted = [n for n in notifications
                  if isinstance(n, dict) and 'id' in n and 'account' in n
                  and n.get('type', '') not in self._applied_excluded
                  and (not types or n.get('type', '') in types)]
        if not wanted:
            return
        if self.model.get_n_items() == 0 \
                and self.stack.get_visible_child_name() != 'empty':
            # The first page has not landed. Seeded with these, the list
            # would only ever ask for what is newer than them, and the
            # page they stand in for would never load.
            if not self.model.loading:
                self.load()
            return
        wanted.sort(key=lambda n: id_key(n['id']), reverse=True)
        added = self.model.prepend_page(wanted)
        self._request_relationships()
        if not added:
            return
        self.stack.set_visible_child_name('list')
        self._marked_read = False
        if self._is_visible():
            self.mark_read()
        else:
            self._unread += added
            self.emit('unread-changed', self._unread)

    # Filtering

    def _reload(self):
        # Supersede anything in flight for the previous filter or
        # exclusion set.
        self._quiet = False
        self.model.clear()
        self.model.loading = False
        # A filter switch re-enters pagination from the top; released
        # from a pending page fetch, pagination delegates to the new
        # cursor. The bottom lock belongs to the superseded request, so
        # it ends with it rather than holding the next scroll out.
        self._loading_older = False
        self._release_bottom()
        self.load()

    def set_filter(self, name):
        if name == self.filter:
            return
        self.filter = name
        self._reload()

    def on_filter_changed(self, group, _pspec):
        self.set_filter(group.get_active_name())

    # Filtered notification requests

    def fetch_policy(self):
        """GET /api/v2/notifications/policy: its summary says how many
        filtered-notification requests are waiting."""
        if not self.client.token:
            return
        if not filtering_supported(self.client):
            self.requests_banner.set_revealed(False)
            return
        api_notifications.policy_async(self.client,
                                       callback=self.on_policy_loaded)

    def on_policy_loaded(self, client, result, _user_data=None):
        try:
            policy = api_notifications.policy_finish(client, result)
        except GLib.Error:
            # Servers before Mastodon 4.3 have no policy endpoint.
            self.requests_banner.set_revealed(False)
            return
        count = int(((policy or {}).get('summary') or {})
                    .get('pending_requests_count') or 0)
        if count:
            self.requests_banner.set_title(ngettext(
                '%d filtered notification request',
                '%d filtered notification requests', count) % count)
        self.requests_banner.set_revealed(count > 0)

    def on_requests_banner_clicked(self, _banner):
        from .notifications import NotificationRequestsPage
        pagenav.push_page(self, _('Filtered Notifications'),
                  NotificationRequestsPage(self.client,
                                           on_changed=self.fetch_policy),
                  tag='notification-requests')

    # Instance announcements

    def load_announcements(self):
        """Fetch /api/v1/announcements for the banner; failures are
        silent (a banner is never worth an error dialog)."""
        if not self.client.token:
            return
        # Client stubs in the OAuth tests run login without the generic
        # request API.
        api_announcements.index_async(
            self.client, callback=self.on_announcements_loaded)

    def on_announcements_loaded(self, client, result, _user_data=None):
        try:
            announcements = api_announcements.index_finish(client, result)
        except GLib.Error:
            return
        unread = next((a for a in announcements or []
                       if not a.get('read')), None)
        self.banner.set_revealed(unread is not None)
        if unread is None:
            return
        from .notificationmodel import _instance_domain
        domain = _instance_domain(self.client.instance)
        text = ' '.join(
            segment['text'] for segment
            in parse_content(unread.get('content') or '')
            if segment['text'] != '\n') or unread.get('title') or ''
        self.banner.set_title(_('%(domain)s: %(text)s')
                              % {'domain': domain, 'text': text})

    def on_announcement_view(self, *_args):
        from .announcements import AnnouncementsPage
        page = AnnouncementsPage(self.client)
        page.connect('unread-changed', self._on_announcements_unread)
        pagenav.push_page(self, _('Announcements'), page, tag='announcements')

    def _on_announcements_unread(self, _page, _count):
        self.load_announcements()

    # Wrapstodon availability

    def load_wrapstodon(self):
        """Show the Wrapstodon banner when this account has a report.

        Mastodon advertises the campaign on the Instance object
        (``wrapstodon``, the campaign year) and the per-user state via
        ``/annual_reports/:year/state``; that announcement is the
        message that a report is ready to view or can be built. The
        check runs once per campaign year for this page, and never
        again after the banner's action is used. Failures stay quiet:
        a banner is never worth an error dialog."""
        if not self.client.token or self.account_id is not None:
            return
        if getattr(self, '_wrapstodon_dismissed', None) is not None:
            return
        info = getattr(self.client, 'instance_info', None)
        if info is None:
            if hasattr(self.client, 'instance_info_async'):
                self.client.instance_info_async(
                    callback=self._on_wrapstodon_instance)
            return
        self._wrapstodon_from_info()

    def _on_wrapstodon_instance(self, client, result, _data=None):
        try:
            client.instance_info_finish(result)
        except GLib.Error:
            return
        self._wrapstodon_from_info()

    def _wrapstodon_from_info(self):
        from .wrapped import campaign_year
        banner = getattr(self, 'wrapstodon_banner', None)
        if banner is None:
            return
        year = campaign_year(self.client)
        if year is None:
            banner.set_revealed(False)
            return
        if getattr(self, '_wrapstodon_checked_year', None) == year:
            return
        if not self.client.is_supported(ANNUAL_REPORT_STATE_API_VERSION):
            return
        self._wrapstodon_year = year
        self._wrapstodon_checked_year = year
        api_annual_reports.state_async(
            self.client, year, callback=self._on_wrapstodon_loaded)

    def _on_wrapstodon_loaded(self, client, result, _data=None):
        banner = getattr(self, 'wrapstodon_banner', None)
        if banner is None:
            return
        try:
            data = api_annual_reports.state_finish(client, result)
        except GLib.Error:
            self._wrapstodon_checked_year = None
            banner.set_revealed(False)
            return
        if getattr(self, '_wrapstodon_dismissed', None) is not None:
            return
        state = (data or {}).get('state')
        year = self._wrapstodon_year
        if state == 'available':
            banner.set_title(_('Your %d Wrapstodon is ready') % year)
            banner.set_button_label(_('_View'))
            banner.set_revealed(True)
        elif state == 'eligible':
            banner.set_title(_('Wrapstodon %d has arrived') % year)
            banner.set_button_label(_('_Build'))
            banner.set_revealed(True)
        elif state == 'generating':
            banner.set_title(
                _('Your %d Wrapstodon is being built') % year)
            banner.set_button_label(_('_View'))
            banner.set_revealed(True)
        else:
            banner.set_revealed(False)

    def on_wrapstodon_view(self, _banner):
        from .wrapped import present_wrapped
        self._wrapstodon_dismissed = getattr(
            self, '_wrapstodon_year', None)
        banner = getattr(self, 'wrapstodon_banner', None)
        if banner is not None:
            banner.set_revealed(False)
        present_wrapped(self, self.client,
                        getattr(self, '_wrapstodon_year', None))

    # Unread badge

    def fetch_unread(self):
        if not self.client.token:
            return
        api_markers.get_async(self.client, ['notifications'],
                              callback=self._on_markers_before_unread)

    def _on_markers_before_unread(self, client, result, _user_data=None):
        try:
            markers = api_markers.get_finish(client, result)
        except GLib.Error:
            markers = {}
        marker = (markers or {}).get('notifications') or {}
        last_read = marker.get('last_read_id')
        newest = self.model.newest_id
        if last_read and newest and id_key(last_read) >= id_key(newest):
            self._marked_read = True
            self._unread = 0
            self.emit('unread-changed', 0)
            return
        # Match the list's exclusions: an excluded type must not keep the
        # badge above zero forever, since the list can never clear it.
        self.request_unread_count()

    def request_unread_count(self):
        """GET /notifications/unread_count (Mastodon 4.3.0), with the same
        exclusions as the list."""
        if not filtering_supported(self.client):
            return
        params = {'limit': UNREAD_COUNT_LIMIT}
        if self._applied_excluded:
            params['exclude_types[]'] = sorted(self._applied_excluded)
        api_notifications.unread_count_async(
            self.client, params=params, callback=self.on_unread_count)

    def on_unread_count(self, client, result):
        try:
            count = api_notifications.unread_count_finish(client, result)
        except GLib.Error:
            return
        self._unread = count
        self.emit('unread-changed', count)

    def on_shown(self):
        """The window calls this when the page becomes visible.

        The list is kept live by the stream, but a notification can be
        seen by the app and still be missing from it: one that arrived
        while the stream was down is announced by the poller and only
        reaches the rows on a reload, and one that arrived before the
        page had a model to merge it into was dropped. Asking for what
        is newer than the top on every visit is what shows them.

        What is on screen is marked read now, so a failed or superseded
        catch-up cannot leave the badge up; the answer marks again with
        what it added. Markers go out one at a time, so the second
        cannot be overtaken by the first.
        """
        self._shown = True
        self._marked_read = False
        self.mark_read()
        self.catch_up()

    def on_hidden(self):
        """The window calls this when another page replaces this one;
        notifications streaming in afterwards count as unread."""
        self._shown = False

    def _is_visible(self):
        """True while this page is the one on screen: a reload triggered
        from elsewhere (a changed filter, a stream event) must not mark
        unseen notifications as read."""
        return self._shown and self.get_mapped()

    def mark_read(self):
        if not self.client.token or self._marked_read \
                or self.account_id is not None \
                or self.model.newest_id is None:
            return
        if self._marking is not None:
            # One marker at a time: two in flight can land out of order,
            # and the older id would be the one the server keeps.
            self._mark_again = True
            return
        self._marking = self.model.newest_id
        api_markers.save_async(self.client, 'notifications', self._marking,
                               self.on_marked_read)

    def on_marked_read(self, client, result):
        marked, self._marking = self._marking, None
        again, self._mark_again = self._mark_again, False
        try:
            api_markers.save_finish(client, result)
        except GLib.Error:
            marked = None
        if marked is not None and marked == self.model.newest_id:
            self._marked_read = True
            self._unread = 0
            self.emit('unread-changed', 0)
        if again:
            self.mark_read()

    # Dismiss one

    def dismiss(self, item):
        """Dismiss the notifications behind one row: the row goes at once,
        one request per notification a grouped row holds, and the row comes
        back with an error if any of them fails."""
        if not self.client.token:
            return
        ids = [n['id'] for n in item.notifications]
        position = self.model.remove(item)
        if position is None:
            return
        if self.model.get_n_items() == 0:
            self.stack.set_visible_child_name('empty')
        outcome = {'left': len(ids), 'error': None}

        def done(client, result, _data=None):
            outcome['left'] -= 1
            try:
                api_notifications.dismiss_finish(client, result)
            except GLib.Error as error:
                outcome['error'] = error
            if outcome['left']:
                return
            if outcome['error'] is None:
                # The server knows which notifications are still unread.
                self.fetch_unread()
                return
            # A grouped row that half-succeeded comes back whole: the
            # dismissed ones disappear on the next load.
            self.model.restore(item, position)
            self.stack.set_visible_child_name('list')
            feedback.report_error(self, _('Could not dismiss the notification'),
                               outcome['error'])

        for notification_id in ids:
            api_notifications.dismiss_async(self.client, notification_id, done)

    # Clear

    def on_clear_requested(self, _button):
        if not self.client.token:
            return
        dialog = Adw.AlertDialog.new(
            _('Clear All Notifications?'),
            _('All notifications will be permanently deleted'))
        dialog.add_response('cancel', _('_Cancel'))
        dialog.add_response('clear', _('_Clear'))
        dialog.set_response_appearance('clear',
                                       Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(self.get_root() or self, None, self.on_clear_chosen)

    def on_clear_chosen(self, dialog, result):
        if dialog.choose_finish(result) != 'clear':
            return
        api_notifications.clear_async(self.client, self.on_cleared)

    def on_cleared(self, client, result):
        try:
            api_notifications.clear_finish(client, result)
        except GLib.Error as e:
            feedback.report_error(self, _('Clear failed'), e)
            return
        self._marked_read = True
        self._unread = 0
        self.model.clear()
        self.stack.set_visible_child_name('empty')
        self.emit('unread-changed', 0)

