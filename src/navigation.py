# SPDX-License-Identifier: GPL-3.0-or-later
"""Lazy construction and pinned-entry routing for window-owned pages."""

import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .i18n import gettext as _
from . import pagenav, postcache
from .appsettings import settings as app_settings


PLACES = (
    ('home', 'user-home-symbolic', 0),
    ('catch-up', 'babble-catch-up-symbolic', 0),
    ('feed-chef', 'babble-feed-chef-symbolic', 0),
    ('notifications', 'babble-notifications-symbolic', 0),
    ('conversations', 'mail-unread-symbolic', 0),
    ('search', 'system-search-symbolic', 0),
    ('favourites', 'starred-symbolic', 0),
    ('bookmarks', 'babble-bookmarks-symbolic', 0),
    ('hashtags', 'babble-hashtag-symbolic', 0),
    ('explore', 'babble-explore-symbolic', 1),
    ('local', 'network-server-symbolic', 1),
    ('federated', 'babble-compose-globe-symbolic', 1),
    ('lists', 'view-list-symbolic', 1),
)

# Places whose pages get live updates and a refresh timer from the window.
PUBLIC_TAGS = ('local', 'federated')

# Feed Chef is not here: the old `hide-feed-chef` key was replaced by
# `feed-chef-enabled` (see `main.migrate_hide_feed_chef`).
HIDE_KEYS = {'catch-up': 'hide-catch-up',
             'explore': 'hide-trending',
             'local': 'hide-local', 'federated': 'hide-federated'}


# Feed Chef is optional. With the key off nothing of it is imported: no
# sidebar entry, no recipe pages, no engine (the feedchef modules are
# imported only inside the functions below, behind this check).
FEED_CHEF_KEY = 'feed-chef-enabled'


def feed_chef_enabled(settings=None):
    """Whether Feed Chef is on (the *settings* given, else the app's)."""
    return (settings or app_settings()).get_boolean(FEED_CHEF_KEY)


# The modules that keep a cache for the session: what the quality layer
# computed (each recipe's health, the alerts shown, the suggestions the
# reader declined).
_FEED_CHEF_CACHES = ('feedchefquality', 'feedchefexperiment')


def forget_feed_chef_session():
    """Drop what Feed Chef cached for the session, when it is turned off:
    a reader who turns it on again starts clean. Only the modules already
    loaded are asked, so turning it off imports nothing. The cached
    lists of the recipe pages go too: they are posts the reader may no
    longer expect to find on this computer."""
    postcache.forget_all()
    package = __name__.rpartition('.')[0]
    for name in _FEED_CHEF_CACHES:
        module = sys.modules.get('%s.%s' % (package, name))
        if module is not None:
            module.forget_session()


@dataclass(frozen=True)
class PlacePolicy:
    """What happens after a place is built, and how outage catch-up
    treats it. Product choices are rows here, not ``startswith`` forks.

    ``streams``: subscribe via the stream router after build.
    ``auto_refresh``: also run the window refresh timer (implies stream
    sync through ``notify_place_built`` today).
    ``catch_up``: ``'refresh'`` if loaded, ``'catch_up'`` for the
    notifications page API, or ``None``.
    """
    streams: bool = False
    auto_refresh: bool = False
    catch_up: str | None = None


def place_policy(tag):
    """Policy for *tag*. Home is listed for documentation and outage
    membership; Navigation does not build it (template-mounted)."""
    if tag == 'home':
        # User stream is session-level; home still auto-refreshes.
        return PlacePolicy(streams=False, auto_refresh=True,
                           catch_up='refresh')
    if tag in PUBLIC_TAGS:
        return PlacePolicy(streams=True, auto_refresh=True,
                           catch_up='refresh')
    if tag == 'conversations' or tag.startswith(('list:', 'tag:')):
        return PlacePolicy(streams=True, auto_refresh=False,
                           catch_up='refresh')
    if tag in ('favourites', 'bookmarks'):
        # No place stream; still refresh after an outage if loaded.
        return PlacePolicy(streams=False, auto_refresh=False,
                           catch_up='refresh')
    if tag == 'notifications':
        return PlacePolicy(streams=False, auto_refresh=False,
                           catch_up='catch_up')
    return PlacePolicy()


def place_title(tag):
    return {
        'home': _('Home'), 'catch-up': _('Catch Up'),
        # Translators: recipe-driven continuous timeline (not Catch Up)
        'feed-chef': _('Feed Chef'),
        'notifications': _('Notifications'),
        'conversations': _('Conversations'), 'search': _('Search'),
        'favourites': _('Favorites'), 'bookmarks': _('Bookmarks'),
        'hashtags': _('Hashtags'), 'explore': _('Explore'),
        'local': _('Local'), 'federated': _('Federated'),
        'lists': _('Lists'),
    }.get(tag, tag)


def pinned_entries(settings, key, account_id):
    """Return this account's values from account-scoped setting entries."""
    prefix = '%s/' % account_id
    return [entry[len(prefix):] for entry in settings.get_strv(key)
            if entry.startswith(prefix)]


def pinned_routes(settings, account_id):
    """Return ordered ``(tag, icon)`` routes for pinned lists/tags/recipes."""
    lists = pinned_entries(settings, 'favorite-lists-ids', account_id)
    tags = pinned_entries(settings, 'favorite-tags-ids', account_id)
    recipes = (pinned_entries(settings, 'favorite-feedchef-ids', account_id)
               if feed_chef_enabled(settings) else [])
    return ([(pinned_tag('list', value), 'view-list-symbolic')
             for value in lists]
            + [(pinned_tag('tag', value), 'babble-hashtag-symbolic')
               for value in tags]
            + [('recipe:%s' % value, 'babble-feed-chef-symbolic')
               for value in recipes])


def pinned_tag(kind, value):
    if kind not in ('list', 'tag'):
        raise ValueError('unsupported pinned place kind: %s' % kind)
    return '%s:%s' % (kind, value)


@dataclass
class PlaceHost:
    """What Navigation needs from the window, as callables and values.

    ``client`` and ``account`` are callables returning the current values
    (they change on account switch); the rest are callable actions.
    ``mount_home`` / ``mount_notifications`` return the template NavPages
    (never ``make_nav_page``); ``clear_*`` tear bin/badge content down.
    """
    client: Callable[[], Any]
    account: Callable[[], dict]
    make_sidebar_control: Callable[..., Any]
    timeline_place: Callable[[str, dict | None, str, str, str], Any]
    restricted_public_places: Callable[[], set]
    notify_place_built: Callable[[str, Any], None]
    sync_streaming: Callable[[], None]
    mount_home: Callable[[], Any]
    mount_notifications: Callable[[], Any]
    clear_home: Callable[[], None]
    clear_notifications: Callable[[Any], None]


@dataclass
class StreamPlace:
    """A built list or hashtag place, as the stream router sees it.

    ``kind`` is ``'list'`` or ``'tag'``, ``key`` the list id or the tag
    name (the part of the place's tag after the prefix), ``page`` the
    place's timeline (None when the place has none) and ``multi`` whether
    it is a hashtag page over several tags."""
    kind: str
    key: str
    page: Any
    multi: bool


class Navigation:
    """Per-window page cache and lazy factory for secondary places."""

    def __init__(self, host: PlaceHost):
        self.host = host
        self.pages = {}
        self.children = {}
        self.pinned_lists = {}

    @property
    def public_pages(self):
        """The built local and federated pages, by tag: a view of
        ``children``, so there is nothing to keep in step with it."""
        return {tag: self.children[tag] for tag in PUBLIC_TAGS
                if tag in self.children}

    def stream_places(self):
        """The built list and hashtag places, in build order, as
        :class:`StreamPlace` records. The ``list:``/``tag:`` key format
        is read here and nowhere else."""
        found = []
        for tag, child in self.children.items():
            for prefix, kind in (('list:', 'list'), ('tag:', 'tag')):
                if tag.startswith(prefix):
                    found.append(StreamPlace(
                        kind, tag[len(prefix):],
                        getattr(child, 'timeline', None),
                        bool(getattr(child, 'multi', False))))
                    break
        return found

    def place_timelines(self):
        """Each built place's timeline: its ``timeline`` attribute when it
        has one (list and hashtag pages wrap a timeline), else the child
        itself. Home and notifications are omitted here so
        ``StreamRouter.timeline_pages`` can put home first without
        delivering twice. The caller decides which of them are timeline
        pages."""
        return [getattr(child, 'timeline', child)
                for tag, child in self.children.items()
                if tag not in ('home', 'notifications')]

    def register_external(self, tag, nav_page, child):
        """Record a template-rooted place (home / notifications).

        *nav_page* is the Gtk.Template ``Adw.NavigationPage``; *child* is
        the content widget in its bin. Rewrites maps on rebuild.
        """
        self.pages[tag] = nav_page
        self.children[tag] = child

    def unregister_external(self, tag):
        """Drop a template-rooted place from the maps and stop its work.

        Does not remove the template NavPage from the NavigationView.
        """
        child = self.children.pop(tag, None)
        self.pages.pop(tag, None)
        self._stop_work(child)
        if tag == 'home':
            self.host.clear_home()
        elif tag == 'notifications':
            self.host.clear_notifications(child)

    def forget(self, tag):
        """Drop one place: its page, its child and its stream."""
        self.forget_many([tag])

    def forget_many(self, tags):
        """Drop several places at once, and let the stream know once.

        A place that is gone must not stay subscribed: the socket would
        keep receiving events for a timeline nobody shows, and a public
        feed the server closed would keep its subscription until
        something else happened to sync the stream. Each child stops the
        work it has in flight first (a catch-up, its auto-refresh timer)
        and closes its request scope at once, so a page that stays alive
        (held by a reference cycle until the next collection) cannot be
        answered after it was dropped.

        Session teardown uses :meth:`clear` instead (stop work, no
        ``sync_streaming``), so the outgoing client is not restarted.

        Does nothing when none of *tags* is built.
        """
        dropped = False
        for tag in tags:
            # Template-rooted places need their clear hooks (bins / badge
            # handler), not only _stop_work.
            if tag in ('home', 'notifications') and (
                    tag in self.children or tag in self.pages):
                self.unregister_external(tag)
                dropped = True
                continue
            child = self.children.pop(tag, None)
            if self.pages.pop(tag, None) is not None or child is not None:
                dropped = True
            self._stop_work(child)
        if dropped:
            self.host.sync_streaming()

    @staticmethod
    def _stop_work(child):
        """Stop what a dropped place has in flight, the way an account
        switch does."""
        if child is None:
            return
        # Prefer close_requests() (Catch-Up maps it to cancel(); paged
        # lists and SearchPage close their scopes — SearchPage's method
        # lands with the request-scope search PR). Fall back to cancel()
        # for older pages that only have that name.
        close = getattr(child, 'close_requests', None)
        if close is not None:
            close()
        else:
            cancel = getattr(child, 'cancel', None)
            if cancel is not None:
                cancel()
        timeline = getattr(child, 'timeline', child)
        if timeline is not child:
            stop = getattr(timeline, 'set_auto_refresh_interval', None)
            if stop is not None:
                stop(0)
            close = getattr(timeline, 'close_requests', None)
            if close is not None:
                close()
        else:
            stop = getattr(child, 'set_auto_refresh_interval', None)
            if stop is not None:
                stop(0)

    def clear(self):
        """Stop every built place's work and drop the maps.

        Does not sync streaming: account switch has already stopped the
        socket and must not restart it for the outgoing client. Template
        places also run their host clear hooks (bins / badge).
        """
        for tag in list(self.children):
            if tag in ('home', 'notifications'):
                self.unregister_external(tag)
            else:
                child = self.children.pop(tag, None)
                self.pages.pop(tag, None)
                self._stop_work(child)
        self.pages.clear()
        self.children.clear()
        self.pinned_lists.clear()

    def pinned_routes(self, settings, account_id):
        """``(tag, title, icon)`` for each pinned place; a recipe brings
        its own icon (the chef hat when it has none the app can draw)."""
        found = []
        for tag, icon in pinned_routes(settings, account_id):
            if tag.startswith('recipe:'):
                recipe = self._recipe(tag)
                if recipe is not None:
                    from .feedchef.icons import icon_name
                    found.append((tag, recipe.meta.name,
                                  icon_name(recipe.meta.icon)))
                    continue
            found.append((tag, self.place_title(tag), icon))
        return found

    def _recipe(self, tag):
        """The stored recipe of a ``recipe:<id>`` place, or None."""
        account = self.host.account()
        if account is None or not feed_chef_enabled():
            return None
        from . import accounts as accountsmod
        from .feedchef.storage import FeedRecipeStorage
        storage = FeedRecipeStorage(accountsmod.account_key(account))
        return storage.get_recipe_by_id(tag[7:])

    def place_title(self, tag):
        if tag.startswith('list:'):
            return self.pinned_lists.get(tag[5:]) or _('List')
        if tag.startswith('tag:'):
            return '#' + tag[4:]
        if tag.startswith('recipe:'):
            recipe = self._recipe(tag)
            if recipe is not None:
                return recipe.meta.name
            return _('Feed Chef')
        return place_title(tag)

    def set_pinned_lists(self, lists):
        self.pinned_lists = {str(item['id']): item.get('title', '')
                             for item in lists}

    def build_place(self, tag):
        """Construct a place's content widget, importing its page lazily."""
        client = self.host.client()
        if (tag == 'feed-chef' or tag.startswith('recipe:')) \
                and not feed_chef_enabled():
            return None
        if tag == 'conversations':
            from .conversations import ConversationsPage
            return ConversationsPage(client)
        if tag == 'catch-up':
            from .catchup import CatchUpPage
            return CatchUpPage(client, account=self.host.account())
        if tag == 'feed-chef':
            from .feedcheflist import FeedChefListPage
            return FeedChefListPage(client, self.host.account())
        if tag.startswith('recipe:'):
            from .feedchef.storage import FeedRecipeStorage
            from .feedchefpages import FeedChefTimelinePage
            from . import accounts as accountsmod
            account = self.host.account()
            storage = FeedRecipeStorage(accountsmod.account_key(account))
            recipe = storage.get_recipe_by_id(tag[7:])
            if recipe is None:
                return None
            return FeedChefTimelinePage(client, account, recipe,
                                        restore=True)
        if tag == 'search':
            from .search import SearchPage
            return SearchPage(client)
        if tag == 'favourites':
            return self.host.timeline_place(
                'favourites', None, 'starred-symbolic',
                _('No Favorites Yet'), _('Posts you favorite will appear here'))
        if tag == 'bookmarks':
            return self.host.timeline_place(
                'bookmarks', None, 'babble-bookmarks-symbolic',
                _('No Bookmarks Yet'), _('Posts you bookmark will appear here'))
        if tag == 'hashtags':
            from .hashtaglists import FollowedHashtagsPage
            return FollowedHashtagsPage(client)
        if tag == 'explore':
            from .explore import ExplorePage
            return ExplorePage(client)
        if tag in ('local', 'federated'):
            if tag in self.host.restricted_public_places():
                return None
            params = {'local': 'true'} if tag == 'local' else None
            return self.host.timeline_place(
                'public', params, 'network-server-symbolic',
                _('No Posts Yet'), _('New posts will appear here'))
        if tag == 'lists':
            from .lists import ListsPage
            return ListsPage(client)
        if tag.startswith('list:'):
            from .lists import ListTimelinePage
            list_id = tag[5:]
            return ListTimelinePage(client, {
                'id': list_id,
                'title': self.pinned_lists.get(list_id, _('List'))})
        if tag.startswith('tag:'):
            from .hashtags import HashtagPage
            return HashtagPage(client, [tag[4:]])
        return None

    def place_page(self, tag):
        page = self.pages.get(tag)
        if page is not None:
            return page
        if tag == 'home':
            return self.host.mount_home()
        if tag == 'notifications':
            return self.host.mount_notifications()
        child = self.build_place(tag)
        if child is None:
            return None
        page = pagenav.make_nav_page(
            self.place_title(tag), child, tag='place-%s' % tag,
            sidebar_control=self.host.make_sidebar_control)
        self.pages[tag] = page
        self.children[tag] = child
        policy = place_policy(tag)
        if policy.auto_refresh:
            # After ``children`` holds it: the host reads ``public_pages``
            # to start the stream and the refresh timer.
            self.host.notify_place_built(tag, child)
        elif policy.streams:
            self.host.sync_streaming()
        return page
