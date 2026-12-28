pkgdatadir = get_option('prefix') / get_option('datadir') / meson.project_name()
moduledir = pkgdatadir / 'babble'


gnome.compile_resources('babble',
  'babble.gresource.xml',
  gresource_bundle: true,
  install: true,
  install_dir: pkgdatadir,
)

python = import('python').find_installation('python3')

# Feed Chef's optional Python modules: a report, never a failure. Without
# them the feature degrades (src/feedchef/deps.py) and its tests skip.
feedchef_modules = ['numpy', 'py3langid', 'kmedoids', 'segno']
feedchef_found = []
feedchef_missing = []
foreach module : feedchef_modules
  probe = import('python').find_installation('python3', modules: [module], required: false)
  if probe.found()
    feedchef_found += module
  else
    feedchef_missing += module
  endif
endforeach
message('Feed Chef Python modules found: ' + (feedchef_found.length() > 0 ? ', '.join(feedchef_found) : 'none'))
if feedchef_missing.length() > 0
  message('Feed Chef Python modules missing (the feature degrades, its tests skip): ' + ', '.join(feedchef_missing))
endif

conf = configuration_data()
conf.set('PYTHON', python.full_path())
conf.set('VERSION', meson.project_version())
conf.set('localedir', get_option('prefix') / get_option('localedir'))
conf.set('pkgdatadir', pkgdatadir)

configure_file(
  input: 'babble.in',
  output: 'babble',
  configuration: conf,
  install: true,
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)

install_data(
  # install-data:start (test-file-size.py --write-install-data edits between the markers)
  '__init__.py',
  'accountrows.py',
  'adminaccounts.py',
  'adminbase.py',
  'adminfederation.py',
  'adminreports.py',
  'allocator.py',
  'accounts.py',
  'appsettings.py',
  'backgroundwork.py',
  'admin.py',
  'announcements.py',
  'auth.py',
  'charts.py',
  'clientinstance.py',
  'clientoauth.py',
  'capabilities.py',
  'compose.py',
  'composedialog.py',
  'composedraft.py',
  'composeattach.py',
  'composeoptions.py',
  'composepost.py',
  'composequote.py',
  'composethread.py',
  'composeschedule.py',
  'completer.py',
  'composeupload.py',
  'conversations.py',
  'desktopnotify.py',
  'drafts.py',
  'clipboard.py',
  'emojichooser.py',
  'entities.py',
  'explore.py',
  'collectionactions.py',
  'collectionbase.py',
  'collectionedit.py',
  'collectionpage.py',
  'feedback.py',
  'feedchefbridge.py',
  'feedchefcache.py',
  'feedchefbuilder.py',
  'feedchefbuilderlive.py',
  'feedchefcontroller.py',
  'feedchefexperiment.py',
  'feedchefexplain.py',
  'feedcheffocus.py',
  'feedchefimport.py',
  'feedcheflist.py',
  'feedchefmodes.py',
  'feedchefmodifiers.py',
  'feedchefnewrecipe.py',
  'feedchefpages.py',
  'feedchefpeek.py',
  'feedchefpreview.py',
  'feedchefquality.py',
  'feedchefqualityview.py',
  'feedchefrefreshctl.py',
  # The refresh's source half moved out of the display-free package: it
  # imports PyGObject (finding F10). Its pure journal rules stay beside it.
  'feedchefrefreshjournal.py',
  'feedchefrefreshsource.py',
  'feedchefshare.py',
  'feedchefsource.py',
  'feedchefwindowctl.py',
  'quoteline.py',
  'filterrules.py',
  'filters.py',
  'imagecache.py',
  'hashtagcompleter.py',
  'hashtaglists.py',
  'hashtags.py',
  'httpheaders.py',
  'i18n.py',
  'keyringstore.py',
  'lists.py',
  'main.py',
  'linkhandlers.py',
  'linkrouting.py',
  'mastodon.py',
  'mediaengine.py',
  'mediaexport.py',
  'blurhash.py',
  'mediainline.py',
  'medialayout.py',
  'mediatiles.py',
  'stripscroll.py',
  'mediaplayback.py',
  'mediapip.py',
  'mediapolicy.py',
  'mediastream.py',
  'mediaviewer.py',
  'mediaviewerchrome.py',
  'mediazoom.py',
  'navigation.py',
  'webpip.py',
  'mentioncompleter.py',
  'notificationcopy.py',
  'notificationctrl.py',
  'oauthpkce.py',
  'notificationmodel.py',
  'pipgeometry.py',
  'notificationpolicy.py',
  'notificationpost.py',
  'notificationrow.py',
  'notifications.py',
  'pagenav.py',
  'palette.py',
  'reader.py',
  'pages.py',
  'pins.py',
  'plugin.py',
  'plugincontext.py',
  'pluginhost.py',
  'pluginlinks.py',
  'pluginmenu.py',
  'pluginpanel.py',
  'pluginspage.py',
  'pluginsupport.py',
  'pollbox.py',
  'portals.py',
  'postcache.py',
  'privatefiles.py',
  'preferences.py',
  'profile.py',
  'profiledialogs.py',
  'profilefeed.py',
  'profileactions.py',
  'profileedit.py',
  'profileheader.py',
  'profilelookup.py',
  'relations.py',
  'remotemedia.py',
  'report.py',
  'scheduled.py',
  'search.py',
  'searchadvanced.py',
  'searchprovider.py',
  'sidebarcontrol.py',
  'sidebarhost.py',
  'sidebarmode.py',
  'sidebarrail.py',
  'sourceline.py',
  'bluesky.py',
  'blueskycard.py',
  'blueskythread.py',
  'bskytext.py',
  'statusmarkdown.py',
  'statustext.py',
  'statusviews.py',
  'streaming.py',
  'streamrouter.py',
  'sysstate.py',
  'textemoji.py',
  'emojianim.py',
  'thread.py',
  'threadchain.py',
  'timelinebase.py',
  'timelinedata.py',
  'timelinepage.py',
  'timelinesource.py',
  'timelinetags.py',
  'homefilters.py',
  'hoveractions.py',
  'readingposition.py',
  'requestscope.py',
  'rowdecor.py',
  'scrollkeep.py',
  'statusrun.py',
  'statusactions.py',
  'statusmenu.py',
  'statusfold.py',
  'statusrow.py',
  'tileactions.py',
  'mediacache.py',
  'mediabox.py',
  'mediaopen.py',
  'uihelpers.py',
  'weakconnect.py',
  'webcolumn.py',
  'webcolumnnav.py',
  'windowbackground.py',
  'windowlogin.py',
  'windowplaces.py',
  'windowsession.py',
  'window.py',
  'wrapped.py',
  # install-data:end
  install_dir: moduledir,
)
install_data(
  'catchup/__init__.py',
  'catchup/page.py',
  'catchup/page_controls.py',
  'catchup/digest.py',
  'catchup/digest_layout.py',
  'catchup/pipeline.py',
  'catchup/fetch.py',
  'catchup/rows.py',
  'catchup/store.py',
  'catchup/rank.py',
  'catchup/rank_diversity.py',
  'catchup/rank_model.py',
  'catchup/rank_text.py',
  'catchup/tiles.py',
  'catchup/tiles_render.py',
  'catchup/tiles_cards.py',
  'catchup/geometry.py',
  install_dir: moduledir / 'catchup',
)
install_data(
  'feedchef/__init__.py',
  'feedchef/advice.py',
  'feedchef/audit.py',
  'feedchef/auditconst.py',
  'feedchef/auditlayout.py',
  'feedchef/auditbuild.py',
  'feedchef/auditreport.py',
  'feedchef/cookreport.py',
  'feedchef/candidates.py',
  'feedchef/cluster.py',
  'feedchef/contract.py',
  'feedchef/decisionlog.py',
  'feedchef/deps.py',
  'feedchef/diet.py',
  'feedchef/engine.py',
  'feedchef/focus.py',
  'feedchef/health.py',
  'feedchef/heat.py',
  'feedchef/history.py',
  'feedchef/icons.py',
  'feedchef/kitchen.py',
  'feedchef/kitchenfactors.py',
  'feedchef/langguess.py',
  'feedchef/livecook.py',
  'feedchef/network_reach.py',
  'feedchef/optimizer.py',
  'feedchef/pantry.py',
  'feedchef/pulse.py',
  'feedchef/qrcode.py',
  'feedchef/quality.py',
  'feedchef/readerrate.py',
  'feedchef/recipe.py',
  'feedchef/recipeschema.py',
  'feedchef/recipeedit.py',
  'feedchef/refresh.py',
  'feedchef/relax.py',
  'feedchef/relevance.py',
  'feedchef/sentence.py',
  'feedchef/sentiment.py',
  'feedchef/sharecodec.py',
  'feedchef/smartmerge.py',
  'feedchef/stages.py',
  'feedchef/stagesguard.py',
  'feedchef/storage.py',
  'feedchef/templates.py',
  'feedchef/textutil.py',
  'feedchef/window.py',
  'feedchef/words.py',
  # The OpenWordnet-PT synonym database and its attribution (CC BY 4.0).
  'feedchef/own-pt-synonyms.json',
  'feedchef/OWN-PT-NOTICE',
  install_dir: moduledir / 'feedchef',
)
install_data(
  'feedchef/vendor/__init__.py',
  'feedchef/vendor/NOTICE',
  install_dir: moduledir / 'feedchef' / 'vendor',
)
install_data(
  'feedchef/vendor/vader/__init__.py',
  'feedchef/vendor/vader/vadersentiment.py',
  'feedchef/vendor/vader/vader_lexicon.txt',
  'feedchef/vendor/vader/emoji_utf8_lexicon.txt',
  'feedchef/vendor/vader/LICENSE.txt',
  install_dir: moduledir / 'feedchef' / 'vendor' / 'vader',
)
install_data(
  'feedchef/vendor/leia/__init__.py',
  'feedchef/vendor/leia/leia.py',
  'feedchef/vendor/leia/LICENSE.txt',
  install_dir: moduledir / 'feedchef' / 'vendor' / 'leia',
)
install_data(
  'feedchef/vendor/leia/lexicons/booster.txt',
  'feedchef/vendor/leia/lexicons/negate.txt',
  'feedchef/vendor/leia/lexicons/vader_lexicon_ptbr.txt',
  'feedchef/vendor/leia/lexicons/emoji_utf8_lexicon_ptbr.txt',
  install_dir: moduledir / 'feedchef' / 'vendor' / 'leia' / 'lexicons',
)
install_data(
  'api/__init__.py',
  'api/core.py',
  'api/statuses.py',
  'api/accounts.py',
  'api/relationships.py',
  'api/lists.py',
  'api/filters.py',
  'api/announcements.py',
  'api/scheduled.py',
  'api/tags.py',
  'api/search.py',
  'api/timelines.py',
  'api/markers.py',
  'api/trends.py',
  'api/notifications.py',
  'api/conversations.py',
  'api/suggestions.py',
  'api/instance.py',
  'api/annual_reports.py',
  'api/admin.py',
  'api/collections_api.py',
  'api/polls.py',
  'api/reports.py',
  'api/media.py',
  install_dir: moduledir / 'api',
)

# A test that constructs BabbleApplication registers the real application
# id, which is unique per session bus. Run side by side on one bus (meson
# test -jN), the second one becomes a remote instance and crashes. Such a
# test runs under its own private bus instead: `dbus-run-session -- python3
# test-X.py`. own_bus is the executable, own_bus_args the leading
# arguments and own_bus_parallel whether it may run beside other tests.
# Without dbus-run-session the test still runs with the plain interpreter,
# but is_parallel is false, so Meson runs it alone even under -jN.
# `own bus wrapper` (test-own-bus.py) fails if such a test is not wrapped.
dbus_run_session = find_program('dbus-run-session', required: false)
if dbus_run_session.found()
  own_bus = dbus_run_session
  own_bus_args = ['--', python.full_path()]
  own_bus_parallel = true
else
  own_bus = python
  own_bus_args = []
  own_bus_parallel = false
endif

# One environment for every test. GTK_A11Y=none is what stops a missing
# AT-SPI registry from aborting the tests that run under
# G_DEBUG=fatal-criticals; NO_AT_BRIDGE alone does not. no-portals keeps
# the first GTK import from starting xdg-desktop-portal and stalling the
# later D-Bus tests. fatal_test_env is the same plus fatal criticals.
#
# LC_ALL/LANG are pinned to C because the widget suites assert geometry,
# and a translated string is a different length. `compose widgets` and
# `timeline memory` fail under a pt_BR desktop and pass under C, purely
# because the labels change the widths and heights they compare against.
# GitHub runners already default to C.UTF-8, so CI never saw this; it only
# ever appeared for whoever's desktop was not English, which is what made
# it look like Xvfb contention. Pinning here means a local run matches CI.
#
# A test that genuinely wants a translation should set LANGUAGE itself
# and restart -- see the interface-language path in babble.in -- rather
# than rely on the ambient locale.
#
# GSK_RENDERER=cairo because none of these tests test rendering, and
# letting GSK pick a GL renderer makes the suite depend on a working GL
# context that a CI container has no reason to have. When it picks one and
# cannot get a context, GDK logs "gdk_gl_context_make_current() failed" and
# libepoxy then aborts the process on
#   Assertion `0 && "Couldn't find current GLX or EGL context"' failed
# which took `mediaviewer teardown` down with SIGABRT -- under Xvfb and
# under headless mutter alike, so this was never a compositor problem.
# GSK_DEBUG=fallback does not save it; the abort happens inside the GL
# call. Cairo is what bench/ already pins for the same reason.
#
# The DISPLAY guards in the tests accept WAYLAND_DISPLAY as well, so the
# suite can be run under a Wayland compositor without every widget test
# reporting a skip. Under Xvfb (xvfb-run's default screen; ci.yml runs the
# mutter line below): xvfb-run -a dbus-run-session -- meson test -C build -j1.
# -j4 is the normal run (`own bus wrapper` keeps it safe); -j1 is the fallback.
# `thread profile render` and `oauth callback` spawn their own Xvfb and force
# GDK_BACKEND=x11, so the Xvfb binary must be installed either way.
# Under Wayland, GNOME 40+ mutter headless:
#   XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
#     mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
#     meson test -C build -j4
# The monitor size has to match the Xvfb screen: at 1024x768 the
# geometry-sensitive tests (compose widgets, timeline memory) fail,
# because the dialogs they measure get a smaller window. Only `streaming
# helpers` is expected to skip (it needs a secret service).
# No test touches the reader's own folders: GLib's user directories (state:
# the Feed Chef audit logs; cache; data; config) are inside the build tree
# for every environment below. A test that writes its own root still may.
xdg_root = meson.project_build_root() / 'test-xdg'
test_env = environment()
test_env.set('BABBLE_SRCDIR', meson.current_source_dir())
test_env.set('BABBLE_BUILDDIR', meson.project_build_root())
test_env.set('XDG_STATE_HOME', xdg_root / 'state')
test_env.set('XDG_CACHE_HOME', xdg_root / 'cache')
test_env.set('XDG_DATA_HOME', xdg_root / 'data')
test_env.set('XDG_CONFIG_HOME', xdg_root / 'config')
test_env.set('GSETTINGS_SCHEMA_DIR', meson.project_build_root() / 'data')
test_env.set('GSETTINGS_BACKEND', 'memory')
test_env.set('GDK_DEBUG', 'no-portals')
test_env.set('NO_AT_BRIDGE', '1')
test_env.set('GTK_A11Y', 'none')
test_env.set('LANG', 'C')
test_env.set('LC_ALL', 'C')
test_env.set('GSK_RENDERER', 'cairo')

fatal_test_env = environment()
fatal_test_env.set('BABBLE_SRCDIR', meson.current_source_dir())
fatal_test_env.set('BABBLE_BUILDDIR', meson.project_build_root())
fatal_test_env.set('XDG_STATE_HOME', xdg_root / 'state')
fatal_test_env.set('XDG_CACHE_HOME', xdg_root / 'cache')
fatal_test_env.set('XDG_DATA_HOME', xdg_root / 'data')
fatal_test_env.set('XDG_CONFIG_HOME', xdg_root / 'config')
fatal_test_env.set('GSETTINGS_SCHEMA_DIR', meson.project_build_root() / 'data')
fatal_test_env.set('GSETTINGS_BACKEND', 'memory')
fatal_test_env.set('GDK_DEBUG', 'no-portals')
fatal_test_env.set('NO_AT_BRIDGE', '1')
fatal_test_env.set('GTK_A11Y', 'none')
fatal_test_env.set('LANG', 'C')
fatal_test_env.set('LC_ALL', 'C')
fatal_test_env.set('GSK_RENDERER', 'cairo')
fatal_test_env.set('G_DEBUG', 'fatal-criticals')

# Tests use Mesa's EGL where there is a choice, as CI does. Meson runs
# them with MALLOC_PERTURB_, and NVIDIA's EGL reads freed memory in its
# exit handler: a GTK program that played one video through
# gtk4paintablesink then dies on exit, with no Babble code in it.
mesa_egl = '/usr/share/glvnd/egl_vendor.d/50_mesa.json'
if import('fs').exists(mesa_egl)
  test_env.set('__EGL_VENDOR_LIBRARY_FILENAMES', mesa_egl)
  fatal_test_env.set('__EGL_VENDOR_LIBRARY_FILENAMES', mesa_egl)
endif

test('timeline render', python,
  args: [files('test-timeline.py')],
  env: test_env,
  timeout: 120,
)

test('emoji line height', python,
  args: [files('test-emoji-line-height.py')],
  env: test_env,
  timeout: 60,
)

test('emoji hover clip', python,
  args: [files('test-emoji-hover-clip.py')],
  env: test_env,
  timeout: 60,
)

test('palette', python,
  args: [files('test-palette.py')],
  env: fatal_test_env,
  timeout: 60,
)

# 'timeline memory' and 'compose widgets' wait on GTK frames and the
# garbage collector. Meson 1.12 has no per-test retries; the waits are
# conditions (TEST-09).
# Runs alone: the clipboard is shared across the one display, so tests that
# own it can steal it from each other under -jN.
test('timeline memory', python,
  args: [files('test-timeline-memory.py')],
  is_parallel: false,
  env: fatal_test_env,
  timeout: 60,
)
test('hover actions', python,
  args: [files('test-hover-actions.py')],
  env: fatal_test_env,
  timeout: 60,
)
# Display-free: reads src/ and plugins/ with ast against
# src/weakconnect-allowlist.json (read from BABBLE_SRCDIR, not installed).
test('weakconnect sites', python,
  args: [files('test-weakconnect-sites.py')],
  env: test_env,
  timeout: 60,
)
# Needs a display and glycin; a loopback server, no network.
test('emoji anim', python,
  args: [files('test-emoji-anim.py')],
  env: fatal_test_env,
  timeout: 60,
)
test('home filters', python,
  args: [files('test-home-filters.py')],
  env: fatal_test_env,
  timeout: 60,
)
# Plan B2 split, along the fake-server seam: refresh cursor semantics,
# late relationship answers, the stream-before-first hold (DEF-20).
test('home filters refresh', python,
  args: [files('test-home-filters-refresh.py')],
  env: fatal_test_env,
  timeout: 60,
)
# Needs no Adw widgets: TimelineModel + HomeFilters hold/flush only.
test('stream first hold', python,
  args: [files('test-stream-first-hold.py')],
  env: test_env,
  timeout: 60,
)
# Plan A2, in the unittest base's style (plan B1): close_requests()
# closes TimelinePage._stream_scope as well as the paging scope.
test('stream close', python,
  args: [files('test-stream-close.py')],
  env: fatal_test_env,
  timeout: 60,
)

test('reading position', python,
  args: [files('test-reading-position.py')],
  env: fatal_test_env,
  timeout: 60,
)

test('navigation window', own_bus,
  args: own_bus_args + [files('test-navigation-window.py')],
  is_parallel: own_bus_parallel,
  env: fatal_test_env,
  timeout: 60,
)
# Needs no display: the router imports no window.
test('stream dispatch', python,
  args: [files('test-stream-dispatch.py')],
  env: fatal_test_env,
  timeout: 60,
)
test('keyring errors', own_bus,
  args: own_bus_args + [files('test-keyring-errors.py')],
  is_parallel: own_bus_parallel,
  env: fatal_test_env,
  timeout: 60,
)
# Reads, writes and clears reach one store: libsecret's file store, as in
# a Flatpak with the secret portal. Needs no display.
test('keyring store', python,
  args: [files('test-keyring-store.py')],
  env: test_env,
  timeout: 60,
)
test('thread profile render', python,
  args: [files('test-thread-profile.py')],
  env: fatal_test_env,
  timeout: 180,
)
test('compose widgets', python,
  args: [files('test-compose.py')],
  env: test_env,
  timeout: 120,
)
# The composer flow, split by the scenario it drives. Each part rebuilds
# its fixtures from testkit/composekit; together they run the checks the
# one script used to run.
test('compose replies', python,
  args: [files('test-compose-replies.py')],
  env: test_env,
  timeout: 120,
)
test('compose drafts', python,
  args: [files('test-compose-drafts.py')],
  env: test_env,
  timeout: 120,
)
test('compose mentions', python,
  args: [files('test-compose-mentions.py')],
  env: test_env,
  timeout: 120,
)
test('compose hashtags', python,
  args: [files('test-compose-hashtags.py')],
  env: test_env,
  timeout: 120,
)
test('compose pool', python,
  args: [files('test-compose-pool.py')],
  env: test_env,
  timeout: 120,
)
# Runs alone: the clipboard is shared across the one display, so tests that
# own it can steal it from each other under -jN.
test('compose paste', python,
  args: [files('test-compose-paste.py')],
  is_parallel: false,
  env: test_env,
  timeout: 120,
)
test('compose spell', python,
  args: [files('test-compose-spell.py')],
  env: test_env,
  timeout: 120,
)
test('compose transactions', python,
  args: [files('test-compose-transactions.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('scheduled content', python,
  args: [files('test-scheduled-content.py')],
  env: fatal_test_env,
  timeout: 60,
)
test('notifications render', python,
  args: [files('test-notifications.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('notifications lazy', python,
  args: [files('test-notifications-lazy.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('notifications refresh', python,
  args: [files('test-notifications-refresh.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('notifications reply', python,
  args: [files('test-notifications-reply.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('notifications dismiss', python,
  args: [files('test-notifications-dismiss.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('oauth callback', python,
  args: [files('test-oauth-callback.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('oauth callback app', own_bus,
  args: own_bus_args + [files('test-oauth-callback-app.py')],
  is_parallel: own_bus_parallel,
  env: fatal_test_env,
  timeout: 120,
)
test('oauth callback session', python,
  args: [files('test-oauth-callback-session.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('launcher', python,
  args: [files('test-launcher.py')],
  env: test_env,
)
test('icon names', python,
  args: [files('test-icon-names.py')],
  env: test_env,
)
test('login session', python,
  args: [files('test-login-session.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('oauth loopback', python,
  args: [files('test-oauth-loopback.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('error summary', python,
  args: [files('test-error-summary.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('admin permissions', python,
  args: [files('test-admin.py')],
  env: test_env,
  timeout: 60,
)
test('entities', python,
  args: [files('test-entities.py')],
  env: test_env,
  timeout: 60,
)
test('profile relationship helpers', python,
  args: [files('test-profile-relationship.py')],
  env: test_env,
  timeout: 60,
)
test('mastodon rest retry', python,
  args: [files('test-mastodon-retry.py')],
  env: test_env,
  timeout: 60,
)
test('client transport', python,
  args: [files('test-client-transport.py')],
  env: test_env,
  timeout: 120,
)
# Boost card text is drawn by Gtk.Inscription, measured without laying
# the text out.
test('boost card', python,
  args: [files('test-boost-card.py')],
  env: fatal_test_env,
  timeout: 60,
)
# Off-screen runs get their cards built and measured before they are shown.
test('card prefetch', python,
  args: [files('test-prefetch.py')],
  env: fatal_test_env,
  timeout: 60,
)
# Drives a real local HTTP server, because the behaviour it pins is what
# the fetcher does when a request is cancelled mid-decode: the key must
# not be stranded, and one caller's cancellation must not take the image
# away from another caller sharing the request.
test('image cache', python,
  args: [files('test-imagecache.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('avatar cache', python,
  args: [files('test-avatarcache.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('instance limits', python,
  args: [files('test-instance-limits.py')],
  env: test_env,
  timeout: 60,
)
test('mastodon 5.0', python,
  args: [files('test-mastodon-5.py')],
  env: test_env,
  timeout: 60,
)
test('instance info coalesce', python,
  args: [files('test-instance-info-coalesce.py')],
  env: test_env,
  timeout: 60,
)
test('media limits', python,
  args: [files('test-media-limits.py')],
  env: test_env,
  timeout: 60,
)
test('mediaviewer helpers', python,
  args: [files('test-mediaviewer.py')],
  env: test_env,
  timeout: 60,
)
test('image decode', python,
  args: [files('test-imagedecode.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('media engine', python,
  args: [files('test-media-engine.py')],
  env: fatal_test_env,
  timeout: 180,
)
test('media stream', python,
  args: [files('test-media-stream.py')],
  env: fatal_test_env,
  timeout: 180,
)
# The viewer streams from a loopback server (Range, redirect, throttle,
# 404): fatal criticals, as for the teardown test.
test('media progressive', python,
  args: [files('test-media-progressive.py')],
  env: fatal_test_env,
  timeout: 180,
)
# The remote-media gate with a loopback server as "the other server".
test('remote media', python,
  args: [files('test-remote-media.py')],
  env: fatal_test_env,
  timeout: 180,
)
# Autoplay Animated Media and Load Media Automatically, with a fake
# sysstate monitor.
test('media settings', python,
  args: [files('test-media-settings.py')],
  env: fatal_test_env,
  timeout: 180,
)
# The media policy's decisions over explicit states; needs no display.
test('media policy', python,
  args: [files('test-media-policy.py')],
  env: test_env,
  timeout: 60,
)
test('media inline', python,
  args: [files('test-media-inline.py')],
  env: fatal_test_env,
  timeout: 300,
)
test('media quit', python,
  args: [files('test-media-quit.py')],
  env: fatal_test_env,
  timeout: 300,
)
# The media teardown test plays a video and tears it down again and
# again: the crash it guards against is a race between the widget's
# disposal and a thread inside GstPlay, so it needs the loop, and the
# loop needs time. fatal criticals, because a GTK critical in the
# teardown is as much a failure as the segfault is.
test('mediaviewer teardown', python,
  args: [files('test-mediaviewer-teardown.py')],
  env: fatal_test_env,
  timeout: 300,
)
# The PiP handover: a playing video moves viewer -> card -> viewer, in a
# loop, over the same loopback server; fatal criticals, as above.
test('pip playback', python,
  args: [files('test-media-pip.py')],
  env: fatal_test_env,
  timeout: 300,
)
# WebKit's sandbox (bubblewrap) cannot start inside a build sandbox or CI
# container (GitHub's Ubuntu runners restrict the unprivileged user
# namespaces it needs), so this test turns it off for its own web process
# only.
web_test_env = environment()
web_test_env.set('BABBLE_SRCDIR', meson.current_source_dir())
web_test_env.set('BABBLE_BUILDDIR', meson.project_build_root())
web_test_env.set('XDG_STATE_HOME', xdg_root / 'state')
web_test_env.set('XDG_CACHE_HOME', xdg_root / 'cache')
web_test_env.set('XDG_DATA_HOME', xdg_root / 'data')
web_test_env.set('XDG_CONFIG_HOME', xdg_root / 'config')
web_test_env.set('GSETTINGS_SCHEMA_DIR', meson.project_build_root() / 'data')
web_test_env.set('GSETTINGS_BACKEND', 'memory')
web_test_env.set('GDK_DEBUG', 'no-portals')
web_test_env.set('NO_AT_BRIDGE', '1')
web_test_env.set('GTK_A11Y', 'none')
# The suite's locale and renderer pins (see test_env): without
# GSK_RENDERER the column picked a GL renderer, and on Fedora rawhide's
# Mesa (Zink, "failed to choose pdev") the test hung until meson's
# timeout -- on main, with no change to Babble.
web_test_env.set('LANG', 'C')
web_test_env.set('LC_ALL', 'C')
web_test_env.set('GSK_RENDERER', 'cairo')
web_test_env.set('WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS', '1')
web_test_env.set('G_DEBUG', 'fatal-criticals')
# The web process opens an audio sink on its main thread while a video
# prerolls, even a muted one with no audio track. Test sessions have no
# audio server, and autoaudiosink's fallback through OpenAL and the
# PipeWire ALSA plugin then sometimes blocks forever: every evaluate in
# that page goes unanswered for the rest of the run (`web pip`, about 1
# run in 5). fakeaudiosink first means no device is ever opened. The
# rank must fit a gint: larger values and `max` are silently ignored.
web_test_env.set('GST_PLUGIN_FEATURE_RANK', 'fakeaudiosink:2147483647')
test('web column', python,
  args: [files('test-webcolumn.py')],
  env: web_test_env,
  timeout: 120,
)
# The web column's PiP: the column moves card <-> sidebar over the same
# loopback page server, with a playing video in the page; the web env
# for the same reasons as above.
test('web pip', python,
  args: [files('test-webpip.py')],
  env: web_test_env,
  timeout: 300,
)
test('media layout', python,
  args: [files('test-medialayout.py')],
  env: test_env,
  timeout: 60,
)
test('allocator', python,
  args: [files('test-allocator.py')],
  env: test_env,
  timeout: 60,
)
test('blurhash', python,
  args: [files('test-blurhash.py')],
  env: test_env,
  timeout: 60,
)
test('media hostile', python,
  args: [files('test-media-hostile.py')],
  env: test_env,
  timeout: 60,
)
# Runs alone: there is one pointer and one keyboard focus on the display,
# and another test's window would take them under -jN.
test('media pointer', python,
  args: [files('test-media-pointer.py')],
  is_parallel: false,
  env: test_env,
  timeout: 60,
)
test('mediabox keyboard', python,
  args: [files('test-mediabox.py')],
  env: fatal_test_env,
  timeout: 60,
)
test('viewer entry points', python,
  args: [files('test-viewer-entry-points.py')],
  env: fatal_test_env,
  timeout: 90,
)
test('notifications error policy', python,
  args: [files('test-notifications-errors.py')],
  env: test_env,
  timeout: 60,
)
test('search helpers', python,
  args: [files('test-search.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('streaming helpers', python,
  args: [files('test-streaming.py')],
  env: test_env,
  timeout: 60,
)
test('account store', python,
  args: [files('test-account-store.py')],
  env: test_env,
  timeout: 60,
)
test('local drafts', python,
  args: [files('test-drafts-local.py')],
  env: test_env,
  timeout: 60,
)
test('preferences schema', python,
  args: [files('test-preferences-schema.py')],
  env: test_env,
  timeout: 60,
)
test('hashtag links', python,
  args: [files('test-hashtag-links.py')],
  env: fatal_test_env,
  timeout: 60,
)
# Needs no display: the text layer is deliberately widget-free.
test('status text', python,
  args: [files('test-statustext.py')],
  env: test_env,
  timeout: 60,
)
# Needs a display: markdown formatting reaches the post widgets.
test('markdown styling', python,
  args: [files('test-markdown.py')],
  env: fatal_test_env,
  timeout: 60,
)
# Needs no display and no network: Bluesky URL forms, the card, facets.
test('bluesky text', python,
  args: [files('test-bskytext.py')],
  env: test_env,
  timeout: 60,
)
# Needs a display; the Bluesky module is a fake, so no network.
test('bluesky card', python,
  args: [files('test-bluesky-card.py')],
  env: fatal_test_env,
  timeout: 90,
)
# A ThreadPost's content warning goes beside its real siblings (needs a
# display, and fatal criticals: the bug was a GTK critical).
test('thread cw', python,
  args: [files('test-thread-cw.py')],
  env: fatal_test_env,
  timeout: 60,
)
# The CW toggle and Show More on a real StatusRow (needs a display).
test('status fold', python,
  args: [files('test-status-fold.py')],
  env: fatal_test_env,
  timeout: 90,
)
test('thread chain', python,
  args: [files('test-threadchain.py')],
  env: test_env,
  timeout: 60,
)
# Start-up cost: what importing accounts or the store drags in of Catch Up.
test('catchup imports', python,
  args: [files('test-catchup-imports.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: the prewarm test runs in a fresh interpreter.
test('catchup prewarm', python,
  args: [files('test-catchup-prewarm.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: the Catch Up data layer imports no gi at all.
test('catchup digest', python,
  args: [files('test-catchup-digest.py')],
  env: test_env,
  timeout: 60,
)
test('catchup digest trends', python,
  args: [files('test-catchup-digest-trends.py')],
  env: test_env,
  timeout: 60,
)
test('catchup digest grid', python,
  args: [files('test-catchup-digest-grid.py')],
  env: test_env,
  timeout: 60,
)
test('file size rule', python,
  args: [files('test-file-size.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: it reads the documentation, the help pages and the
# translation catalogue, and writes nothing but the generated label table
# when asked with --write-table.
test('documentation', python,
  args: [files('test-docs.py')],
  env: test_env,
  timeout: 60,
)
# Plan E1: gating pt_BR smoke test. The environment stays LC_ALL=C;
# the test sets LANGUAGE=pt_BR itself for its worker subprocess and
# builds the main window and key dialogs under fatal criticals.
test('locale ptbr', own_bus,
  args: own_bus_args + [files('test-locale-ptbr.py')],
  is_parallel: own_bus_parallel,
  env: fatal_test_env,
  timeout: 240,
)
# Needs no display: it reads the test scripts' source only.

test('own bus wrapper', python,
  args: [files('test-own-bus.py')],
  env: test_env,
  timeout: 60,
)
test('settings isolation', python,
  args: [files('test-settings-isolation.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: it reads the test scripts' source only.
test('state isolation', python,
  args: [files('test-state-isolation.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: it reads the test scripts' source only.
test('test harness hygiene', python,
  args: [files('test-test-hygiene.py')],
  env: test_env,
  timeout: 60,
)
# Display-free: reads src/ and plugins/ with ast against
# src/duplicate-helpers-allowlist.json (read from BABBLE_SRCDIR, not installed).
test('duplicate helpers', python,
  args: [files('test-duplicate-helpers.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: it reads the import graph only.
test('module boundary', python,
  args: [files('test-module-boundary.py')],
  env: test_env,
  timeout: 60,
)
# Plan C2: the GIR sweep as a test -- no used Gtk/Adw API above the
# declared floor (GTK 4.24 / libadwaita 1.10). Needs the GIR files.
test('api floor', python,
  args: [files('test-api-floor.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: mechanical stand-ins for agent-facing CLAUDE.md prose
# (SPDX, i18n imports, stylesheet ownership, media-policy key monopoly,
# INTERFACE_LANGUAGES↔LINGUAS, InlineEmojiText im-module, display clocks).
test('agent conventions', python,
  args: [files('test-agent-conventions.py')],
  env: test_env,
  timeout: 60,
)
test('feedchef recipe', python,
  args: [files('test-feedchef-recipe.py')],
  env: test_env,
  timeout: 60,
)
test('feedchef candidates', python,
  args: [files('test-feedchef-candidates.py')],
  env: test_env,
  timeout: 60,
)
test('feedchef pipeline', python,
  args: [files('test-feedchef-pipeline.py')],
  env: fatal_test_env,
  timeout: 60,
)
# Needs no display: the bounded breadth-first follow graph of "Only People I
# Follow" (each account's first degree, the max_degrees bound, the page
# budget, persistence and a truncated graph).
test('feedchef reach', python,
  args: [files('test-feedchef-reach.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: a cancelled worker wait and its queued kickoff, the
# Gio.Cancellable of a request already sent, a refused kickoff on the
# worker and on the main thread, a pantry-budgeted search, and a blocked
# trends wait released by shutdown.
test('feedchef bridge review', python,
  args: [files('test-feedchef-bridge-review.py')],
  env: fatal_test_env,
  timeout: 60,
)
test('feedchef refresh', python,
  args: [files('test-feedchef-refresh.py')],
  env: test_env,
  timeout: 120,
)
test('feedchef pulse', python,
  args: [files('test-feedchef-pulse.py')],
  env: test_env,
  timeout: 120,
)
test('feedchef refresh ui', python,
  args: [files('test-feedchef-refresh-ui.py')],
  env: fatal_test_env,
  timeout: 90,
)
# Needs a display: every live-ingest boundary (fresh cook, older page,
# stream insert, peek merge, boost carousel) builds its row from the
# candidate pool's own payload, so an engagement and a translation survive
# an empty refresh; two overlapping refreshes keep the filling time window
# and its held emission commits atomically; an automatic stale-cache
# failure says nothing while a manual failure still offers Try Again.
test('feedchef refresh viewerstate', python,
  args: [files('test-feedchef-refresh-viewerstate.py')],
  env: fatal_test_env,
  timeout: 90,
)
# Needs no display: the fixed candidate cap over 52 refreshes, older-page
# and peek admission, the live-mutation journal, long min_id gaps,
# cancellation, the pantry budget, the recipe transaction, window
# continuity and the held-emission transaction.
test('feedchef refresh state', python,
  args: [files('test-feedchef-refresh-state.py')],
  env: test_env,
  timeout: 180,
)
# Needs no display: min_id paging across a long gap, cancellation and the
# pantry deadline on a hung transport, quit, and the More Like This budget
# and account-scoped cache.
test('feedchef refresh transport', python,
  args: [files('test-feedchef-refresh-transport.py')],
  env: test_env,
  timeout: 120,
)
# Needs no display: the focus fade's field-level transaction and failure
# path, and the time-window transaction (kept, restarted, held emission).
test('feedchef refresh transaction', python,
  args: [files('test-feedchef-refresh-transaction.py')],
  env: test_env,
  timeout: 60,
)
# The page-level half: restore identity and viewer state, the bounded
# cache over 52 refreshes, stream mutations during a refresh, a held
# window emission, quiet stale recomposition and the delta count.
test('feedchef refresh lifecycle', python,
  args: [files('test-feedchef-refresh-lifecycle.py')],
  env: fatal_test_env,
  timeout: 150,
)
# Needs no display: the post-stack findings N1-N7 proven on the real
# engine - strict raw recipe persistence, the shown-new completion count,
# a cancelled refresh doing no work, a journal burst replayed whole, every
# boosted row following an edit, included-hashtag gaps paging to the end,
# and the engine package importing no postcache (AST and subprocess).
test('feedchef refresh regressions', python,
  args: [files('test-feedchef-refresh-regressions.py')],
  env: test_env,
  timeout: 120,
)
# Needs no display: what a cache flush costs the main thread with 1,000
# candidates, and that the hidden half is built on the worker.
test('feedchef cache cost', python,
  args: [files('test-feedchef-cache-cost.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: a seeded fuzz of recipes and statuses through the real
# engine, every promise of the builder checked on the combined pages.
test('feedchef contract', python,
  args: [files('test-feedchef-contract.py')],
  env: test_env,
  timeout: 120,
)
# Needs no display: the heat cut hides an exact clamped count (engine
# revision 15); records through revision 14 keep the old step-down.
test('feedchef heat step', python,
  args: [files('test-feedchef-heatstep.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: the exact heat count, the Popular badge over scores
# above 0, and pantry dedup by content id (engine revision 15).
test('feedchef popular', python,
  args: [files('test-feedchef-popular.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: the audit record the engine writes beside each decision
# log. The same world with the audit on and off gives the same posts, order
# and scores; every fuzz record replays identically; retention, the size
# cap, Clear Audit Logs, the private sidecar, the privacy of an export, and
# capture cost (p95 <= 5 ms per 40-post page).
# Alone: its p95 capture budget (5 ms) measures CPU contention under -jN.
test('feedchef audit record', python,
  args: [files('test-feedchef-audit.py')],
  is_parallel: false,
  env: test_env,
  timeout: 300,
)
# Needs no display: what an audit log may hold and Clear Audit Logs. `redact`
# hides a token, a secret or an authorization header however it is written;
# after a clear no older logger writes again (flush, writer job, persist), and
# a file that cannot be deleted is reported.
test('feedchef audit privacy', python,
  args: [files('test-feedchef-audit-privacy.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: the cook-level cap counts appended pages and skips a
# window emission, which re-cooks the fast path and replaces the list; summing
# those emissions turned a three-per-emission cap into sixty.
test('feedchef audit cap', python,
  args: [files('test-feedchef-audit-cap.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: a stricter ratchet on the Feed Chef core. Modules over
# 760 lines must be split or pinned at their current size; the pinned ones
# may not grow until they are split.
test('feedchef size', python,
  args: [files('test-feedchef-size.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: the legacy revision gates live in auditconst, and no
# package or bench module compares a record revision with a bare number. The
# scanner is proved on the shape it replaced.
test('feedchef legacy', python,
  args: [files('test-feedchef-legacy.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: Java's relevance sort (TF-IDF, cosine, the reference
# vector of a focus), the freshness floor of 0.2 under trending, and the
# fading focus, ported from Java's tests; the relevance runs on the worker.
test('feedchef relevance', python,
  args: [files('test-feedchef-relevance.py')],
  env: test_env,
  timeout: 120,
)
# Needs no display: similarity grouping (hybrid similarity, k, the three
# strategies, FasterPAM from a fixed start), the cap per server, the stagger
# of the searches and the guard on the new list promises. Skips (77) the
# checks that group posts when the optional kmedoids package is missing.
test('feedchef cluster', python,
  args: [files('test-feedchef-cluster.py')],
  env: test_env,
  timeout: 120,
)
# Plan C3: each optional dependency knocked out in turn degrades to its
# documented fallback, with no display and no network.
test('feedchef deps missing', python,
  args: [files('test-feedchef-deps-missing.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: language guessing for posts that declare none (the
# maintainer's gates: 0.63, 40 characters, en and pt), off the main thread, in
# the record, replayed. Skips (77) without py3langid.
test('feedchef langguess', python,
  args: [files('test-feedchef-langguess.py')],
  env: test_env,
  timeout: 120,
)
test('feedchef promises', python,
  args: [files('test-feedchef-promises.py')],
  env: test_env,
  timeout: 120,
)
# Needs no display: promises an adversarial QA broke, pinned by a case each.
test('feedchef regressions', python,
  args: [files('test-feedchef-regressions.py')],
  env: test_env,
  timeout: 120,
)
# Needs no display: a scope page shorter than the limit is not the end of
# the timeline (only an empty page is), in the pantry and the source.
test('feedchef paging', python,
  args: [files('test-feedchef-paging.py')],
  env: test_env,
  timeout: 120,
)
# Needs no display: the time window's backfill (PRD §5.4.1) — the page
# cap, the stop conditions in the PRD's order (empty page, cutoff, cap,
# timeout, error), the emissions cooked over everything fetched, the
# carry of the fast path's hashtags and More Like This, cancellation by
# a new cook, the recipe field's reading, and the source's token guard.
test('feedchef window', python,
  args: [files('test-feedchef-window.py')],
  env: test_env,
  timeout: 120,
)
test('feedchef deeplink', python,
  args: [files('test-feedchef-deeplink.py')],
  env: test_env,
  timeout: 60,
)
# Needs a display (headless mutter at 1280x1024): the real window with Feed
# Chef off imports nothing of it, starts nothing and shows nothing; turning it
# on and off live brings the entry and a pinned recipe page and takes them
# away, and the page's engine stops.
test('feedchef optional', own_bus,
  args: own_bus_args + [files('test-feedchef-optional.py')],
  is_parallel: own_bus_parallel,
  env: fatal_test_env,
  timeout: 90,
)
# Needs a display (headless mutter at 1280x1024); the engine is a fake.
test('feedchef ui', python,
  args: [files('test-feedchef-ui.py')],
  env: fatal_test_env,
  timeout: 90,
)
# Needs a display (headless mutter at 1280x1024); the engine is a fake. Smart
# New Posts: the score cache, the peek's timer and pauses, the pill's
# threshold, the merge by minimal splices, the audit and a freed page.
test('feedchef peek', python,
  args: [files('test-feedchef-peek.py')],
  env: fatal_test_env,
  timeout: 90,
)
# Needs a display (headless mutter at 1280x1024). The review round of Smart New
# Posts: the score cache never evicts the list, scoreless windows, covered
# pages, the setting, boost grouping, the head-only diff and the peek's logs.
test('feedchef peek review', python,
  args: [files('test-feedchef-peek-review.py')],
  env: fatal_test_env,
  timeout: 90,
)
# Needs a display (headless mutter at 1280x1024); the engine is a fake, the
# audit record is the real Recorder's. Why This Post? and the Kitchen Report.
# Runs alone: the clipboard is shared across the one display, so tests that
# own it can steal it from each other under -jN.
test('feedchef audit ui', python,
  args: [files('test-feedchef-audit-ui.py')],
  is_parallel: false,
  env: fatal_test_env,
  timeout: 90,
)
# Needs a display (headless mutter at 1280x1024); the engine is a fake.
test('feedchef builder', python,
  args: [files('test-feedchef-builder.py')],
  env: fatal_test_env,
  timeout: 90,
)
# Needs a display: the First Load Window spin row (kept out of the builder
# scenario so that file stays under the 800-line rule).
test('feedchef window ui', python,
  args: [files('test-feedchef-window-ui.py')],
  env: fatal_test_env,
  timeout: 60,
)
# Needs no display: "Connections" adds its reactions inside the engagement
# log, reads the follow list from the reach cache, gives none while it is
# unknown, and records the summed bonus in the audit.
test('feedchef connection', python,
  args: [files('test-feedchef-connection.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: the revision-14 score (log engagement, hyperbolic
# freshness, trending cap) against golden values, monotonicity and the
# contract's own copy of the fade.
test('feedchef scoremodel', python,
  args: [files('test-feedchef-scoremodel.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: the committed reader-outcome baseline. A ranking change
# or metric movement beyond tolerance fails until the baseline is regenerated
# and its old -> new diff is part of the change.
test('feedchef outcome gate', python,
  args: [files('test-feedchef-outcome-gate.py')],
  env: test_env,
  timeout: 120,
)
# Needs no display: the heat steps and their fallback, the Hot badge's
# percentile, the recipe in one sentence, the chef a share fills in, Relax
# Filters' choice, the QR code's pixels (skips them without segno) and the live
# count's worker (one fetch for many cooks, a newer request supersedes).
test('feedchef steps', python,
  args: [files('test-feedchef-steps.py')],
  env: test_env,
  timeout: 120,
)
# Needs no display: the quality layer ported from moshidon (per-stage metrics
# from audit records with moshidon's own example numbers, the bands, the recipe
# score, recipe health and its alert, and the advice with its undo).
test('feedchef quality', python,
  args: [files('test-feedchef-quality.py')],
  env: test_env,
  timeout: 180,
)
# Needs no display: the New Recipe templates, moshidon's smart defaults mapped
# to the heat steps, the modes and the More Posts <-> Better slider.
test('feedchef templates', python,
  args: [files('test-feedchef-templates.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: the A/B optimizer (permission, strict alternation,
# keep or revert, exact restore, the sidecar) and a real experiment through the
# engine, each cook recording its variant.
test('feedchef optimizer', python,
  args: [files('test-feedchef-optimizer.py')],
  env: test_env,
  timeout: 120,
)
# Needs no display: the A/B optimizer judged by the reader's own actions
# (exposure, first-shown attribution, the action window, the pooled verdict,
# alternation, the version 3 state and its migration from version 2).
test('feedchef optimizer reader', python,
  args: [files('test-feedchef-optimizer-reader.py')],
  env: test_env,
  timeout: 120,
)
# Needs no display: the freshness floor (kitchen, contract, audit, replay,
# evaluate) and the quality section of the audit CLI with its privacy-checked
# JSON.
test('feedchef fallback', python,
  args: [files('test-feedchef-fallback.py')],
  env: test_env,
  timeout: 120,
)
# Needs a display (headless mutter at 1280x1024); the counting worker is a
# fake. The heat steps (and Custom), the sentence and the live count of the
# builder, and the Share Recipe dialog with its QR code.
# Runs alone: the clipboard is shared across the one display, so tests that
# own it can steal it from each other under -jN.
test('feedchef live', python,
  args: [files('test-feedchef-live.py')],
  is_parallel: false,
  env: fatal_test_env,
  timeout: 90,
)
# Needs a display (headless mutter at 1280x1024); the engine is a fake. The
# heat toast, the Hot chip, Relax Filters with Undo, Taste Test on import and
# the chef.
test('feedchef experience', python,
  args: [files('test-feedchef-experience.py')],
  env: fatal_test_env,
  timeout: 90,
)
# Needs a display (headless mutter at 1280x1024); the engine is a fake. The
# recipe page's post cache: the restore off the main thread, a damaged
# snapshot that falls back to a cook, what is never saved or is forgotten
# (empty, an A/B arm, a stream delete, Clear Audit Logs, a recipe delete) and
# the timer and write that must not outlive the page.
test('feedchef cache', python,
  args: [files('test-feedchef-cache.py')],
  env: fatal_test_env,
  timeout: 90,
)
# Needs no display: the private post cache's expiry, recipe identity and
# account-scoped cleanup. The back-navigation restore is covered by the
# pushed-page case of 'feedchef experience'.
test('post cache', python,
  args: [files('test-postcache.py')],
  env: test_env,
  timeout: 60,
)
# Needs a display (headless mutter at 1280x1024); the engine is a fake, the
# records are the real Recorder's. The Kitchen Report's Quality section, Apply
# with Undo, the health badge (computed off the main thread), the banner at the
# alert boundary and the proactive toast.
test('feedchef quality ui', python,
  args: [files('test-feedchef-quality-ui.py')],
  env: fatal_test_env,
  timeout: 120,
)
# Needs a display (headless mutter at 1280x1024); the same fake engine. The A/B
# experiment through the page (permission, arms alternating over refreshes, keep
# or revert, an exact restore, Stop, no variant on a peek or a load-more), the
# New Recipe chooser and the builder's modes and slider.
# Alone: its 2 ms sidecar write/read budget measures CPU contention under -jN.
test('feedchef experiment ui', python,
  args: [files('test-feedchef-experiment-ui.py')],
  is_parallel: false,
  env: fatal_test_env,
  timeout: 120,
)
# Needs a display (headless mutter at 1280x1024); the same fake engine.
# Experiments are paused: no offer, a stored running one ends as aborted,
# a kept one can still be undone, and forcing the gate on brings the offer back.
test('feedchef experiment paused', python,
  args: [files('test-feedchef-experiment-paused.py')],
  env: fatal_test_env,
  timeout: 120,
)
# Needs a display (headless mutter at 1280x1024); the same fake engine. What
# the reader is told when an experiment ends (one message per outcome, held
# until the page has a window), the finishing banner and the Kitchen Report's
# per-arm figures.
test('feedchef experiment outcomes', python,
  args: [files('test-feedchef-experiment-outcomes.py')],
  env: fatal_test_env,
  timeout: 120,
)
# Needs no display: it reads the sources with ast only.
test('api boundary', python,
  args: [files('test-api-boundary.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: it imports the registry and runs the checker.
test('api registry', python,
  args: [files('test-api-registry.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: real Gio.Cancellable and Gio.Task objects only.
test('request scope', python,
  args: [files('test-request-scope.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: ast over src/, and the api registry for which calls write.
test('request scope adoption', python,
  args: [files('test-request-scope-adoption.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: the registry, and that importing webcolumn fills it.
test('link handlers', python,
  args: [files('test-link-handlers.py')],
  env: test_env,
  timeout: 60,
)
# Needs a display; a fake client, no network.
test('paged list', python,
  args: [files('test-paged-list.py')],
  env: fatal_test_env,
  timeout: 60,
)
# Plan B2 split, along the DEF-11 seam: hooks that raise end the load
# cleanly (error page/toast, cursor restored, scroll stop latched).
test('paged list hooks', python,
  args: [files('test-paged-list-hooks.py')],
  env: fatal_test_env,
  timeout: 60,
)
test('api golden', python,
  args: [files('test-api-golden.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('navigation', python,
  args: [files('test-navigation.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display: it reads sources only.
test('plugin boundary', python,
  args: [files('test-plugin-boundary.py')],
  env: test_env,
  timeout: 60,
)
# The panel tests run a real web view; WebKit's sandbox (bubblewrap)
# cannot start in a build sandbox or CI container, as for 'web column'.
plugin_web_env = environment()
plugin_web_env.set('BABBLE_SRCDIR', meson.current_source_dir())
plugin_web_env.set('BABBLE_BUILDDIR', meson.project_build_root())
plugin_web_env.set('XDG_STATE_HOME', xdg_root / 'state')
plugin_web_env.set('XDG_CACHE_HOME', xdg_root / 'cache')
plugin_web_env.set('XDG_DATA_HOME', xdg_root / 'data')
plugin_web_env.set('XDG_CONFIG_HOME', xdg_root / 'config')
plugin_web_env.set('GSETTINGS_SCHEMA_DIR', meson.project_build_root() / 'data')
plugin_web_env.set('GSETTINGS_BACKEND', 'memory')
plugin_web_env.set('GDK_DEBUG', 'no-portals')
plugin_web_env.set('NO_AT_BRIDGE', '1')
plugin_web_env.set('GTK_A11Y', 'none')
plugin_web_env.set('LANG', 'C')
plugin_web_env.set('LC_ALL', 'C')
plugin_web_env.set('GSK_RENDERER', 'cairo')
plugin_web_env.set('WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS', '1')
plugin_web_env.set('G_DEBUG', 'fatal-criticals')
# As for web_test_env above (plan A7): a muted video preroll can block
# forever opening an audio device in a test session, and every script
# evaluate then goes unanswered. fakeaudiosink first means no device
# is ever opened, whatever page a plugin opens.
plugin_web_env.set('GST_PLUGIN_FEATURE_RANK', 'fakeaudiosink:2147483647')
# libpeas loading real plugins from a temporary directory, the two
# extension points, and that a page or plugin dropped is freed; and the
# panel lifecycle on a real web column.
test('plugins', python,
  args: [files('test-plugins.py')],
  env: plugin_web_env,
  timeout: 120,
)
# Account info and link claiming for plugins, through libpeas, and a
# claimed link clicked inside the web column.
test('plugin links', python,
  args: [files('test-pluginlinks.py')],
  env: plugin_web_env,
  timeout: 120,
)
# A plugin's entries in the main menu of a real window, and
# Context.compose opening the real composer.
test('plugin menu', own_bus,
  args: own_bus_args + [files('test-pluginmenu.py')],
  is_parallel: own_bus_parallel,
  env: plugin_web_env,
  timeout: 120,
)
# A plugin driving a login form in the web column: script bound to its
# origin, in an isolated world, following the JavaScript setting.
test('plugin panel', python,
  args: [files('test-pluginpanel.py')],
  env: plugin_web_env,
  timeout: 120,
)
# The shipped Wallabag plugin against a fake Wallabag on loopback.
test('wallabag plugin', python,
  args: [files('test-wallabag.py')],
  env: fatal_test_env,
  timeout: 60,
)
# The shipped Hashpanel plugin against a fake Hashpanel on loopback.
test('hashpanel plugin', python,
  args: [files('test-hashpanel.py')],
  env: fatal_test_env,
  timeout: 60,
)
# Needs no display: the port imports no gi at all.
test('affinity', python,
  args: [files('test-affinity.py')],
  env: test_env,
  timeout: 60,
)
# Needs no display and no network: every run inside it goes through a
# fake client, and the real one is replaced by a class that raises.
test('rank eval', python,
  args: [files('../bench/rank_eval.py'), 'self-test'],
  env: test_env,
  timeout: 120,
)
# Needs no display and no network: the Feed Chef audit CLI (show, replay,
# evaluate, collect) on synthetic cooks, tampered records included.
test('feedchef audit', python,
  args: [files('../bench/feedchef_audit.py'), 'self-test'],
  env: test_env,
  timeout: 120,
)
# Needs no display: judges synthetic baseline/candidate figures.
test('bench compare', python,
  args: [files('../bench/compare.py'), '--self-test'],
  env: test_env,
  timeout: 60,
)
test('capability gates', python,
  args: [files('test-capability.py')],
  env: test_env,
  timeout: 60,
)
test('version gate call sites', python,
  args: [files('test-version-gates.py')],
  env: test_env,
  timeout: 60,
)
test('feature gates', python,
  args: [files('test-feature-gates.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('filter rules', python,
  args: [files('test-filter-rules.py')],
  env: test_env,
  timeout: 60,
)
test('stream events', python,
  args: [files('test-stream-events.py')],
  env: test_env,
  timeout: 60,
)
test('catchup rank', python,
  args: [files('test-catchup-rank.py')],
  env: test_env,
  timeout: 60,
)
test('catchup rank engagement', python,
  args: [files('test-catchup-rank-engagement.py')],
  env: test_env,
  timeout: 60,
)
test('catchup rank affinity', python,
  args: [files('test-catchup-rank-affinity.py')],
  env: test_env,
  timeout: 60,
)
test('catchup rank pipeline', python,
  args: [files('test-catchup-rank-pipeline.py')],
  env: test_env,
  timeout: 60,
)
test('catchup rank text', python,
  args: [files('test-catchup-rank-text.py')],
  env: test_env,
  timeout: 60,
)
test('catchup rank embedding', python,
  args: [files('test-catchup-rank-embedding.py')],
  env: test_env,
  timeout: 60,
)
test('catchup rank rerank', python,
  args: [files('test-catchup-rank-rerank.py')],
  env: test_env,
  timeout: 60,
)
test('search provider', python,
  args: [files('test-searchprovider.py')],
  env: fatal_test_env,
  timeout: 180,
)
test('catchup page', python,
  args: [files('test-catchup.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('catchup snapshots', python,
  args: [files('test-catchup-snapshots.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('catchup runs', python,
  args: [files('test-catchup-runs.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('collections', python,
  args: [files('test-collections.py')],
  env: test_env,
  timeout: 60,
)
test('catchup grid', python,
  args: [files('test-catchup-grid.py')],
  env: fatal_test_env,
  timeout: 120,
)
test('worker refs', python,
  args: [files('test-worker-refs.py')],
  env: fatal_test_env,
  timeout: 60,
)

# Rules and shell-level behaviour that have no widget to look at: the
# action set (app.shortcuts is libadwaita's, F1 is Help), the stylesheet
# (a CSS parse error is otherwise invisible headlessly), the UI strings
# (a button labelled "Done" is otherwise a review finding), and the
# schedule picker's spin rows.
test('app lifecycle', own_bus,
  args: own_bus_args + [files('test-lifecycle.py')],
  is_parallel: own_bus_parallel,
  env: fatal_test_env,
  timeout: 120,
)
test('schedule dialog', python,
  args: [files('test-scheduled-dialog.py')],
  env: fatal_test_env,
  timeout: 60,
)
# The sidebar's derived state and the shell-shape rules need no display;
# the rail and header-control widgets do, and run with fatal criticals.
test('sidebar state', python,
  args: [files('test-sidebar-state.py')],
  env: test_env,
  timeout: 60,
)
test('sidebar widgets', python,
  args: [files('test-sidebar.py')],
  env: fatal_test_env,
  timeout: 60,
)
test('ui strings', python,
  args: [files('test-ui-strings.py')],
  env: test_env,
  timeout: 60,
)
# The catalogues against the source: babble.pot is what xgettext extracts,
# and every po/*.po has exactly its messages, all translated. Without
# xgettext the test still checks the Python strings, so it never vanishes.
xgettext = find_program('xgettext', required: false)
test('po sync', python,
  args: [files('test-po-sync.py')]
    + (xgettext.found() ? [xgettext.full_path()] : []),
  env: test_env,
  timeout: 60,
)
# The test collects GtkCssProvider's parsing-error signal, which is what
# catches a malformed rule. Fatal warnings are the second net, for the
# warnings GTK raises outside that signal.
css_env = environment()
css_env.set('BABBLE_SRCDIR', meson.current_source_dir())
css_env.set('BABBLE_BUILDDIR', meson.project_build_root())
css_env.set('XDG_STATE_HOME', xdg_root / 'state')
css_env.set('XDG_CACHE_HOME', xdg_root / 'cache')
css_env.set('XDG_DATA_HOME', xdg_root / 'data')
css_env.set('XDG_CONFIG_HOME', xdg_root / 'config')
css_env.set('GSETTINGS_SCHEMA_DIR', meson.project_build_root() / 'data')
css_env.set('GSETTINGS_BACKEND', 'memory')
css_env.set('GDK_DEBUG', 'no-portals')
css_env.set('NO_AT_BRIDGE', '1')
css_env.set('GTK_A11Y', 'none')
css_env.set('G_DEBUG', 'fatal-warnings')
test('style css', python,
  args: [files('test-style-css.py')],
  env: css_env,
  timeout: 60,
)

# The accessibility test backend answers "what would an assistive
# technology be given" without running one. Every other environment
# disables accessibility (GTK_A11Y=none), so this is the only test that
# reads attributes back.
a11y_test_env = environment()
a11y_test_env.set('BABBLE_SRCDIR', meson.current_source_dir())
a11y_test_env.set('BABBLE_BUILDDIR', meson.project_build_root())
a11y_test_env.set('XDG_STATE_HOME', xdg_root / 'state')
a11y_test_env.set('XDG_CACHE_HOME', xdg_root / 'cache')
a11y_test_env.set('XDG_DATA_HOME', xdg_root / 'data')
a11y_test_env.set('XDG_CONFIG_HOME', xdg_root / 'config')
a11y_test_env.set('GSETTINGS_SCHEMA_DIR', meson.project_build_root() / 'data')
a11y_test_env.set('GSETTINGS_BACKEND', 'memory')
a11y_test_env.set('GDK_DEBUG', 'no-portals')
a11y_test_env.set('NO_AT_BRIDGE', '1')
a11y_test_env.set('GTK_A11Y', 'test')
a11y_test_env.set('LANG', 'C')
a11y_test_env.set('LC_ALL', 'C')
a11y_test_env.set('GSK_RENDERER', 'cairo')
a11y_test_env.set('G_DEBUG', 'fatal-criticals')
test('a11y readback', own_bus,
  args: own_bus_args + [files('test-a11y.py')],
  is_parallel: own_bus_parallel,
  env: a11y_test_env,
  timeout: 60,
)

# Static: every dialog owns a toast overlay or is allowlisted with a
# reason. No display, bundle or network is needed.
test('dialog toasts', python,
  args: [files('test-dialog-toasts.py')],
  env: test_env,
  timeout: 30,
)

# A poll answer reaches the post it was asked for, not the box's new one.
test('pollbox', python,
  args: [files('test-pollbox.py')],
  env: fatal_test_env,
  timeout: 60,
)

test('undo actions', python,
  args: [files('test-undo-actions.py')],
  env: fatal_test_env,
  timeout: 60,
)

test('status toggle', python,
  args: [files('test-status-toggle.py')],
  env: fatal_test_env,
  timeout: 60,
)

test('state stack', python,
  args: [files('test-state-stack.py')],
  env: fatal_test_env,
  timeout: 60,
)

# The behaviour both dialog bases promise, pinned before they are merged
# so the merge can be checked against it.
test('dialog bases', own_bus,
  args: own_bus_args + [files('test-dialog-bases.py')],
  is_parallel: own_bus_parallel,
  env: fatal_test_env,
  timeout: 60,
)

# Behaviour of the migrated dialogs, written against what each exposed
# before the migration so it runs unchanged on both sides of it.
test('dialog behaviour', own_bus,
  args: own_bus_args + [files('test-dialog-behaviour.py')],
  is_parallel: own_bus_parallel,
  env: fatal_test_env,
  timeout: 120,
)

# The sidebar and web-column breakpoints, at every pixel across both
# edges. Needs a 1280x1024 screen to reach the wide layout and skips
# (desktop-first) when the screen is smaller.
# Alone (still on its own bus): under load it read the window before it
# reached its final size ("the scan realised 599 px").
test('breakpoints', own_bus,
  args: own_bus_args + [files('test-breakpoints.py')],
  is_parallel: false,
  env: fatal_test_env,
  timeout: 120,
)

# The opt-in translucent sidebar, rendered and read back on both sides of
# the web column's 1100sp edge. Needs 1280x1024; skips when smaller.
test('translucent sidebar', own_bus,
  args: own_bus_args + [files('test-translucent-sidebar.py')],
  is_parallel: own_bus_parallel,
  env: fatal_test_env,
  timeout: 60,
)

# The Wrapped Style menu, rendered: each style must change the card that
# Save as Image exports, and Accent must keep the chart bars visible.
test('wrapped styles', own_bus,
  args: own_bus_args + [files('test-wrapped-styles.py')],
  is_parallel: own_bus_parallel,
  env: fatal_test_env,
  timeout: 60,
)
