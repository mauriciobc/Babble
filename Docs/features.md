# What Babble does

The full feature inventory. The [README](../README.md) has the short version.

## Reading

- Home, Local and Federated timelines, updated live over streaming; a post
  that came in through a hashtag you follow says so above its header.
- Explore: trending posts, hashtags and news, plus people you might want to
  follow.
- Threads with the focused post in the middle, and profiles with their posts.
- Notifications, with a Mentions filter for when you only care who's talking
  to you.
- Direct messages, bookmarks, favorites, lists, followed hashtags, and saved
  multi-hashtag timelines.
- Quote posts, edit history, and who boosted or favorited something.
- Posts that come from Bluesky through the *Bridgy Fed* bridge read natively:
  a post that quotes another one shows the quoted post as a card, and the
  card opens a read-only Bluesky page with the post, the posts it quotes
  and the replies to it.
- Custom emoji inline wherever a `:shortcode:` turns up, and a media viewer
  with zoom, video, audio and alt text. A video can move out of the viewer
  into a small picture-in-picture card that keeps playing while you scroll.
  The web column does the same for web pages: `Minimize to Picture-in-Picture`
  moves the page — with the video it is playing — into a floating card you
  keep on screen while you read.
- Inline Markdown styling in posts (**bold**, *italic*, ~~strike~~, `code`
  and fenced code blocks), alongside the HTML formatting servers send.
- Instance announcements, with reactions.
- Your yearly #Wrapstodon, if your server has one for you.

## Catch Up

- From its own sidebar place: pick a time range, page back through the home
  timeline to it, and read the result two ways — a bento grid of the most
  relevant posts, links and hashtags, or a compact list of every post.
- A run is saved as an unchanging snapshot that is only rebuilt when you
  choose a new period.

![A thread](../data/screenshots/thread.png)

## Feed Chef

- A timeline of your own, built from a *recipe*: pick where posts come from
  (Home, Local, Federated or one of your lists, with hashtags to include or
  exclude), what they must pass (a *diet*: blocked words, media, alt text,
  sensitivity, tone, minimum length, only people you follow) and how they are
  ordered and balanced (a *kitchen*: engagement, freshness, trending topics,
  a limit per person or server, grouping of similar posts). Start from a
  template, or from a blank recipe, in the recipe builder, which counts the
  matching posts as you change it and can preview the result.
- A *heat level* (Cool, Warm, Hot, Fire) hides the less engaging half, three in
  four or nine in ten of the posts — stepping down on small pages so at
  least four posts are left on the page. Posts among the most engaging carry a
  Popular badge, and new posts that score well wait behind a pill instead of
  moving the page.
- Every shown post can say why it is there (*Why This Post?*), and a
  Kitchen Report summarises the last cooks, including how many posts each
  rule left out and anything that could not be loaded. A health indicator
  and suggestions help you improve a recipe. A suggestion can be tried as a
  short experiment: it alternates with your recipe over your next refreshes
  and is judged by your own favorites, boosts and bookmarks on the new posts
  each version showed (a post both versions showed does not count). It is
  kept only when the difference is clear, otherwise your recipe stays as it
  was; most experiments end without a clear result unless you react a lot,
  and the Kitchen Report shows each version's reactions. Your reactions stay
  on this device, and *Clear Audit Logs* removes them; clearing them during
  an experiment ends it without a clear result, and your recipe stays as it
  was.
- Feed Chef also keeps a small activity log of your timelines on this
  device: how many posts arrived, how old they were, how hot the hashtags
  ran and which words several people used, counted per refresh. It changes
  nothing in the ranking yet; it measures whether a threshold that adapts to
  your timeline would help. Direct messages and the text of mentions and
  links are left out, the log is never sent or exported, and *Clear Audit
  Logs* removes it.
- *More Like This* on a post focuses the timeline on its hashtags and words.
- Refreshing a recipe keeps the posts already fetched, fetches what is newer,
  and orders the combined set again. Posts already on screen stay through
  heat, grouping and person/server caps; the diet, follow filter and your
  account filters still apply.
- Pin a recipe to the sidebar, and share it as a link or a QR code; opening a
  Feed Chef link asks before it imports the recipe into your account.
- Turn it off in the Sidebar section of Preferences: it is then not loaded at all, and
  makes no requests.
- Posts a recipe has already fetched stay on your computer for six hours.
  Going to another place and back starts from that list instead of cooking
  the recipe again; editing the recipe or waiting out the six hours starts
  fresh.

## Writing

- Media uploads (paste, drag, or take a screenshot right from the composer),
  content warnings, polls, quotes and language selection.
- Spell checking as you type.
- `@mention` and `#hashtag` suggestions as you type. Hashtags you used
  lately, keep on your profile or follow come first. What you type after
  the `#` is sent to your own instance to look up matching hashtags, as
  it is for `@mention`.
- Drafts, and scheduled posts for when you'd rather say it tomorrow.
  Editing a scheduled post preserves its poll choices, exact duration, poll flags,
  language, sensitivity and quote policy. Unsupported settings are refused before
  changing the composer or the server entry.
  Field handling follows Mastodon's
  [ScheduledStatus contract](https://docs.joinmastodon.org/entities/ScheduledStatus/).
- Scheduled edits create a replacement before removing the original. If removal
  fails, the composer locks submission and shows **Retry Removal**, which retries
  only the original deletion. Closing requires a duplicate-post warning; reopening
  the cached composer retains this recovery state. After exit or account removal,
  use the server's scheduled-post list to resolve any remaining duplicate.
- Reply cancellation restores the preceding draft's text and posting mode. Quotes
  cannot inherit an unfinished edit's update target, and thread segments do not
  repeat a prior quote or reused attachments.
- Threads: with **Keep Open for a Thread** on, the title counts the post you are
  writing ("Thread · Post 2") and a dimmed strip shows the end of the one before.
  Replying to the last of your own posts picks the thread up with the right
  number, and editing one of them shows its place ("Edit Post · 2/5"). The
  thread is read from your instance; if that fails, the composer behaves as usual.
- A reply to a post that carries a content warning starts behind the same
  warning. Editing a post that is flagged sensitive keeps the flag. The flag
  cannot be cleared from Babble (Mastodon's edit API only carries it one
  way, and the composer has no control for it); remove it from the server's
  web UI if you need to.
- A paste whose whole content is a link to a post attaches the post as a
  quote instead of inserting the link; the toast says so, and undoing detaches
  the quote and puts the link back as text.

## Wallabag

The optional Wallabag plugin reports sign-in only after credentials reach the
system keyring, and sign-out only after their deletion succeeds. A failed initial
save leaves the previous session unchanged. If storing a rotated refresh token
fails, pending saves stop and sign-in explains the keyring failure; it does not
claim the unusable old credentials are still a durable login.

## Keeping things tidy

- More than one account, even on different servers.
- Server-side filters, mutes, blocks, blocked domains and follow requests.
- Reporting accounts and posts.
- Profile editing.
- Collections (curated account recommendations) on Mastodon 4.6+.
- An admin dashboard for moderators (it asks for admin permissions
  separately, only when you open it).

## A note on versioned features

Some features need a recent server, and Babble hides them rather than
showing something that would fail:

- **Collections** need Mastodon 4.6+.
- **Profile tabs** (Featured / Media) need Mastodon 4.6+; the alt text on
  your avatar and header needs 4.6.1+.
- **Explore link timelines** need Mastodon 4.3+.
- **Restricted public timelines** — the local, federated, hashtag and
  trending-link feeds a server can close to most accounts — need 4.5+, and
  honour the "View live and topic feeds" role permission.

Where a feed exists on an older server, or the server says nothing, Babble
treats it as open. See [Mastodon API compatibility](mastodon-compat.md) for
the full list and the reasoning.
