# 13 — Feed Chef: recipe timelines

> **Document:** `BABBLE-MAN-001` — chapter 13 — v1.2 — approved
> **Software described:** Babble 0.5.0 · **Date:** 2026-12-23 · **Parent:** [The Babble User Manual](README.md)

`Feed Chef` is an ongoing timeline built from recipes you design, kept up to date and ordered your way. Unlike `Catch Up`, which looks back over what you already follow, it keeps cooking new posts through a *recipe* you control.

## 13.1 What it is

A **recipe** has three parts:

1. **Pantry** — where posts come from: `Home`, `Local`, `Federated`, or one of your lists, with hashtags to include or exclude, and a **first-load window** (`First Load Window`) of 1 to 12 hours.
2. **Diet** — what a post must pass: blocked words, media rules, alt text, sensitivity, tone, a minimum length, or only people you follow.
3. **Kitchen** — how matching posts are ordered and balanced: engagement, freshness, trending topics, a limit per person or server, and grouping of similar posts.

The result is a continuous timeline, not a frozen snapshot. You can pin several recipes to the sidebar, edit them, preview them, and share them.

Feed Chef is **optional**. Preferences → Timelines → Sidebar → `Feed Chef` turns it on or off. When it is off, Babble does not load it at all: no sidebar entries, no background work and no network requests for it. Turning it off closes its open pages at once; the memory of its code is freed after a restart.

## 13.2 Creating a recipe

**Objective:** build a Feed Chef timeline of your own.

**Pre-conditions:** you are signed in, and `Feed Chef` is enabled in Preferences.

1. Open `Feed Chef` in the sidebar (or the list of recipes it shows when you have none yet).
2. Choose `New Recipe`, then a template or `Blank Recipe`.
3. In the recipe builder, set the pantry, diet and kitchen controls. The builder counts matching posts as you change them.
4. Optionally click `_Preview` / `_Preview Recipe` to see a sample of the result without saving.
5. Save the recipe.

**Result:** the recipe appears in your Feed Chef list and can be opened as a timeline.

**If it goes wrong:** a recipe that cannot be saved shows `Could not save the recipe`. Preview never writes the recipe; closing the builder without saving discards the changes (`Your changes to this recipe will be lost.`).

## 13.3 Reading a recipe timeline

Open a recipe from the Feed Chef list, or from its pinned place in the sidebar.

- A post shows a `Popular` badge when its score is strictly above the 90th percentile of the positive scores on that page. A tie at that line badges nobody.
- A **heat level** (`Heat Level`: `Cool`, `Warm`, `Hot`, `Fire`) hides an exact share of the quieter posts and always leaves at least four. A shorter page says the cut was trimmed.
- Every five minutes, while the timeline is on screen, Feed Chef looks for newer posts: ones worth seeing wait behind a pill (such as `3 New Posts Worth Seeing`) instead of moving the page.
- With a **first-load window** set in the recipe's pantry, opening the timeline reaches back over the window: the newest posts show at once, and older ones arrive in the background as they are cooked, in the recipe's order. If you have scrolled down, the cooked feed waits behind the new-posts pill until you ask for it.
- `_Why This Post?` on a post opens `Why This Post?` and explains why it was kept or removed for this cook.
- `Kitchen Report` summarizes recent cooks for that recipe. Its score is the two-part one in [13.8](#138-how-a-recipe-orders-posts).
- `More _Like This` on a post focuses the timeline on its hashtags and words (`Showing more like %s`).
- Opening a recipe again shows the list you saw last, from a copy Babble keeps on your computer for up to six hours.

Everything Feed Chef records for those explanations stays **on your computer**. You can clear that audit history from Feed Chef without deleting the recipes themselves. The same goes for the activity counts Feed Chef keeps about your timelines (how many posts arrive and how hot the hashtags run); clearing the audit history removes them too.

## 13.4 Refreshing a recipe timeline

**Objective:** bring in what is newer without losing the posts already on screen.

**Pre-conditions:** a recipe timeline is open.

1. Pull the page down at the top, or press **Ctrl+R** or **F5**.
2. Wait: the posts you have stay where they are, with a spinner over the top of the list.
3. Read the list that comes back: the posts you had and the posts that arrived are ordered together by the recipe.

**Result:** the timeline holds the posts it held before, plus the ones that passed the recipe since, in the order the recipe gives them now. A post the recipe had no room for on an earlier cook can come back, because every post it has fetched is ranked again. A post that was on screen stays in the list even when the heat level, the grouping of similar posts or the limit per person or server would now leave it out; the diet, `Only People I Follow` and the filters of your account still apply, so a post they reject is removed. A refresh with nothing newer still orders the list again, because the recipe may order the same posts differently. When you refresh it yourself, Babble says `No new posts`; a retained hidden post coming back into view is not counted as a new post. `Load Older Posts` goes on from the same place as before the refresh, not from the top of the new order.

`Automatic Refresh` in Preferences → Timelines does not apply to a recipe timeline. Its own five-minute check only offers newer posts behind the pill; it never reorders the list. Only a refresh of your own does that.

A refresh keeps up to 1,000 posts in its saved cache. When space is needed, posts that are not on screen leave the saved set first, oldest first. If all 1,000 are on screen and newer posts arrive, Babble keeps the old ones in memory and ranks the newer ones with them; it does not evict a post the reader can see, and it waits to save the larger list until it is back within 1,000. `Group Similar Posts` looks at up to 500 posts of a refresh: the posts on screen first, then the rest in the order the list has them; a post the grouping did not look at is never hidden by it.

A recipe you leave and open again starts from the copy Babble kept on your computer. A list more than five minutes old is refreshed quietly as soon as it opens, so an old copy does not stay on screen as it was: the spinner may appear, but Babble does not announce or toast an outcome you did not request. A newer list opens as it is. Editing the recipe cooks from the start and forgets that copy, except when the edit is a rename.

**If it goes wrong:** the posts you have stay exactly as they were, and a message (`Could not refresh this recipe`) offers `_Try Again`; nothing is removed, nothing is reordered, and `Load Older Posts` goes on from the place it had. When only an included hashtag or the More Like This search fails, the rest of the refresh lands, and the failure is recorded in that cook's log.

## 13.5 Pinning, sharing and importing

**Pin.** On a recipe timeline, use `Pin to Sidebar` / `Unpin from Sidebar` like any other place.

**Share.** `Share Recipe` (or `S_hare Recipe`) opens a dialog with the share link and, when the recipe is small enough, a QR code. In that dialog, `_Copy Link` copies the link; a recipe that is too large for a QR code says so and still lets you copy the link. From the recipe list menu, `_Copy Share Link` copies the same link without opening the dialog.

**Import.** Opening a Feed Chef link asks before anything is written: `Import Recipe?` / `Import “%s” into this account?`, with `_Import`. If a recipe of the same identity already exists, Babble asks `Replace Recipe?` first. Nothing is imported until you confirm.

## 13.6 Turning Feed Chef off

**Objective:** stop Feed Chef from using memory or the network.

1. Open Preferences → Timelines → Sidebar.
2. Turn off `Feed Chef` (subtitle: *"Recipe timelines; uses more memory and network. Turning it off closes its pages now and frees the rest after a restart"*).

**Result:** Feed Chef leaves the sidebar, its open pages close, and it makes no further requests. After you restart Babble, its code is no longer kept in memory either.

## 13.7 Summary

| Question | Answer |
|---|---|
| How is this different from Catch Up? | Catch Up is a ranked look-back over Home, frozen as a snapshot. Feed Chef is a live recipe you design. |
| Where do I turn it off? | Preferences → Timelines → Sidebar → `Feed Chef`. |
| Does a refresh lose the posts I already have? | No. It keeps them and adds what is newer; only your diet, `Only People I Follow` and your own filters can remove one. |
| Does sharing upload my recipe to Babble’s servers? | No. The share link encodes the recipe; import asks before writing it into an account. |
| Where are the “why this post” logs kept? | On your computer only. |

## 13.8 How a recipe orders posts

A recipe ranks each post as a product of four weights.

- **Engagement** is `ln(1 + reactions + connection) + 0.5`. Reactions are a favorite × 1, a boost × 2.5 and a reply × 1.5. The connection bonus, for someone you follow, is the slider value divided by 25 and added inside that logarithm, so 50 stored points count as two reactions. A post with no reactions still has the small weight 0.5.
- **Freshness**, when `Favor Fresh Posts` is on, is a hyperbolic half-life with no floor. At half the fade-out the weight is one half, and an old post keeps a small positive weight. It does not drop a post to zero.
- **Trending**, when `Boost Trending Topics` is on, multiplies by at most 2.
- Sentiment, when `Favor Positive Posts` is on, is the fourth weight.

**Heat.** `Hide the Least Engaging` hides an exact fraction of the lowest scores (Warm 50%, Hot 75%, Fire 90%). The count is clamped so the page keeps at least four posts; a shorter page says the cut was trimmed. Older cooks stepped the level down instead.

**Popular.** The badge goes to a post whose score is strictly above the 90th percentile of the positive scores on that page. When about a tenth of the page ties for the highest score, nobody is badged.

**New posts worth seeing.** Every five minutes, while the timeline is on screen, a new post is offered behind the pill when its age-free quality is strictly above the 90th percentile of the posts on screen. With no scored post on screen, or when every score is equal, nothing is offered unless a new post is strictly greater.

**A focus.** `More Like This` matches a word of the post to a focus term when the Jaccard overlap of their character-trigram sets is at least one half. A shared ending such as “ing”, by itself, is not a match.

**Similar posts.** Grouping splits the page into `k` groups, with `k` about one tenth of the posts and never more than five, and keeps at least four posts when the page has them. Fewer than two posts are not grouped.

**The pantry.** Two copies of the same post, including a boost of it, are one post. The copy with the newer id stays; the other is dropped.

**The Kitchen Report.** Reach is the share of shown posts that got a favorite, a boost or a reply. A post with none does not count. Depth is the average, over the posts that did, of `min(ln(1 + q) / ln(51), 1)`, where `q` is the reaction weight times freshness, with no floor. Depth is full at `q` of 50 or more. The engagement index is half reach and half depth, and it is 0 when no shown post got a reaction. The recipe score is `0.4 ×` the share of posts that met the rules, plus `0.1 ×` the average of that check, plus `0.5 ×` the index. On a cook every shown post already met the rules, so the score is `0.5 + 0.5 ×` the index. Excellent starts at 0.85, good at 0.70, moderate at 0.55, and below that is poor. A page with no reactions scores 0.50 and is poor.

A suggested change to the recipe is kept only when you react clearly more to the posts it shows.
