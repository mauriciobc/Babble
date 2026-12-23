# Babble

*A cozy little Mastodon client for GNOME.*

![The home timeline](data/screenshots/timeline.png)

Babble lets you read the fediverse the way you'd read a good book by the
window: timelines that scroll smoothly, threads that unfold nicely, and a
composer that stays out of your way until you have something to say. It's
built with GTK 4 and libadwaita, so it feels at home on your GNOME desktop.
This app was developed using AI, and is built upon the brilliant codebases of Tuba and Phanpy.

| | |
|---|---|
| ![A hashtag timeline, with a quoted post](data/screenshots/hashtag.png) | ![Writing a post, with a poll](data/screenshots/composer.png) |
| A hashtag timeline, with a quoted post | Writing a post, with a poll |
| ![Catch Up, as a grid of the posts you missed](data/screenshots/catch-up.png) | ![A Feed Chef recipe, with popular posts marked](data/screenshots/feed-chef.png) |
| Catch Up, as a grid of the posts you missed | A Feed Chef recipe, pinned to the sidebar |
| ![The media viewer, with alt text and zoom controls](data/screenshots/media-viewer.png) | ![A video playing in a picture-in-picture card over the timeline](data/screenshots/picture-in-picture.png) |
| The media viewer, with alt text and zoom | A video in picture-in-picture while you read |

- **Reading.** Live-updating home, local and federated timelines, threads,
  notifications, direct messages, quotes, edit history, bookmarks, lists,
  followed hashtags, and your yearly #Wrapstodon if your server has one for
  you — all without losing your scroll position. Markdown in posts is styled,
  and posts bridged from Bluesky read natively.
- **Media.** A viewer with zoom, streaming video, audio and alt text. Videos
  and web pages can move into a picture-in-picture card while you keep reading.
- **Catch Up.** A separate sidebar place that pages back through the home
  timeline for a window you choose, ranks the posts you missed, and keeps that
  run frozen as a snapshot.
- **Feed Chef.** Recipe timelines you build yourself: pick the sources, the
  filters and the ranking, preview the result, pin recipes to the sidebar, and
  share them as a link or a QR code. Every post can say why it is there, and
  you can turn the whole feature off in Preferences.
- **Writing.** A composer with spell checking, `@mention` and `#hashtag`
  suggestions, media uploads, polls, quotes, threads, drafts, and scheduled
  posts.
- **Getting around.** The Command Palette (Ctrl+K) finds actions, people,
  hashtags and posts.
- **Accounts and moderation.** Several accounts, even on different servers,
  with filters, mutes, blocks and reports, plus an admin dashboard for
  moderators.
- **At home on GNOME.** Paste or drag media straight into the composer,
  take a screenshot through the portal, open images and videos from Files,
  and act on a post from its desktop notification.
- **Plugins.** Optional, and off until you enable them. Two ship with Babble:
  Wallabag, to save links for later, and Hashpanel, for daily hashtag stats.

## Status

- **0.5.0** (December 2026) is the current version. **Not on Flathub** —
  build it from source [below](#getting-it).
- Checked against Mastodon 4.3 to 5.0. Features your server is too old for
  are hidden; see [Mastodon API compatibility](Docs/mastodon-compat.md).
- The interface is translated into German, Spanish, French and Brazilian
  Portuguese. The translations are machine-assisted and
  [need review by native speakers](Docs/localization.md).

## Getting it

To run Babble, build it from source:

```sh
meson setup build && meson compile -C build
GSETTINGS_SCHEMA_DIR=$PWD/build/data python3 build/src/babble
```

That needs GTK 4.24+, libadwaita 1.10+ (GNOME 51), GtkSourceView 5,
libspelling 0.4+, libsoup 3, libsecret, and Python 3 with PyGObject. Plugins
also need libpeas 2 and its Python loader. [The full build
guide](Docs/building.md) covers dependencies, the Flatpak manifest, and the
test suite.

## Documentation

| | | |
|---|---|---|
| [User manual](Docs/manual/README.md) | The complete guide for users: signing in, reading, writing, media, Catch Up, Feed Chef, settings, plugins, and troubleshooting | [pt-BR](Docs/pt_BR/manual/README.md) |
| [Building and testing](Docs/building.md) | Dependencies, meson, the Flatpak manifest, running the tests | [pt-BR](Docs/pt_BR/building.md) |
| [Signing in](Docs/signing-in.md) | What Babble asks for, and how the browser hands the login back | [pt-BR](Docs/pt_BR/signing-in.md) |
| [Desktop integration](Docs/desktop-integration.md) | Every GNOME feature Babble uses, and what each needs | [pt-BR](Docs/pt_BR/desktop-integration.md) |
| [Localization](Docs/localization.md) | Languages, and how to add one | [pt-BR](Docs/pt_BR/localization.md) |
| [Mastodon API compatibility](Docs/mastodon-compat.md) | Where Babble gates on server capabilities, and why | [pt-BR](Docs/pt_BR/mastodon-compat.md) |
| [Roadmap](Docs/ROADMAP.MD) | What the project is betting on | |
| [Flathub policy](Docs/flathub.md) | Why the manifest is local-only | |

The [full feature list](Docs/features.md) covers all of this in
detail, and the [documentation index](Docs/README.md) lists the whole set.
The formal documents are written in English and in Brazilian Portuguese;
the English edition is the source, and a change is made there and
translated in the same pull request.

Translators: see [po/README.md](po/README.md).

## License

Babble is free software, released under the
[GNU General Public License v3.0 or later](LICENSE).
