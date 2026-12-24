# Images inside posts: plan

Working note, 2026-12-24. Scope: attachments drawn by `MediaBox` inside a
post (timelines, threads, profiles, edit history, native Bluesky
threads). Not in scope: the media viewer, boost cards, link cards,
notification thumbnails, Catch Up tiles, the composer.

## 1. What is wrong today

- Tiles have fixed heights (260, 160 or 130 px) whatever the image's shape
  and the column's width, so one portrait photo loses most of its height.
- Three images leave a hole in a 2x2 grid. A fifth visual attachment is
  dropped with no sign.
- `meta.original`, `meta.focus` and `blurhash` are ignored: crops are
  centred and a loading tile is blank.
- An image tile always downloads the original, even when `preview_url`
  is large enough.
- Every description is printed under the media, which can take more room
  than the images.

## 2. What X does

Measured on x.com (desktop, 519 px text column) on 2026-12-24.

| Images | Rule | Samples |
|---|---|---|
| 1 | Natural ratio, height at most 510; a portrait gets narrower and stays at the start edge | 9 |
| 2 | One row, natural ratios, height `(column - gap) / (r1 + r2)` | 3 pairs, all fit |
| 3+ | Horizontal scroller, equal slides, cover crop from the centre, 5 px gap, 16 px bleed on both sides, 32 px arrows on hover | 4 posts |

Inferred, not proven: slides take the first image's ratio, capped at about
1.18 (414x352, 80% of the column); pressing next centres the slide (the
measured offset, 226, is the centred one, 225.5). Not observed: single
image crop limits, the ALT popover, keyboard behaviour, narrow windows.
There this plan uses its own values.

Stock Mastodon keeps four attachments, also for remote posts
(`Status::MEDIA_ATTACHMENTS_LIMIT`). Forks and other servers may send
more, so the layout takes any number.

## 3. Behaviour

`W` is the width the widget is given, `r` is width / height.

1. **One visual attachment.** `r` clamped to 3:4..2:1. Width
   `min(W, 510 * r)`, height `width / r`, centred when narrower
   than `W` (X aligns it to the start; in our padded card that looked
   lopsided).
2. **Two.** Each `r` clamped to 9:16..2:1; one row at height
   `(W - gap) / (r1 + r2)`, at most 510 (then narrower than `W`,
   centred). If that height is under 150 px and the carousel's slide
   would be taller, the pair uses the carousel. Two 16:9 pictures are
   167 px tall in a full column; at 200 px they could never sit side by
   side. In a narrow window two portraits still do.
3. **Three or more.** Carousel. Slide ratio: the first image's `r`
   clamped to 2:3..20:17. Slide width `min(0.8 * W, 510 * r)`.
   It bleeds to the card's edges where the card has padding.
4. **Unknown size**: 16:9. The box never changes when the file arrives.
5. **Crop** follows `meta.focus`. With `letterbox-media` nothing is
   cropped: one image takes a box of its own shape (1:5..5:1); in a pair
   or a slide the tile shrinks to the image inside its box. The tile is
   always the picture, so corners, ALT and focus ring sit on it.
6. **Loading**: the blurhash fills the tile; the image fades in over it
   (no fade when it was cached or animations are off). No or bad blurhash:
   a neutral tint.
7. **Source**: `preview_url` when `meta.small` covers the box at the
   display scale, else `url`.
8. **ALT**: a button on the tile opens a popover with the full, selectable
   description. The text under the media goes. The tile's accessible name
   stays the description.
9. **Carousel input**: touch and touchpad swipes, Shift+wheel, overlaid
   arrows, Tab to a slide scrolls it into view. A vertical
   wheel over the row scrolls the timeline. Swipes and arrows settle with a
   slide centred, clamped at both ends. RTL mirrors.
10. **Kept**: opening the viewer at the right attachment, sensitive cover,
    filter blur, GIF and play badges, inline GIFV, processing badge,
    drag-out, broken image glyph, audio and file rows.

### GNOME HIG

Where X and the [HIG](https://developer.gnome.org/hig/) differ, the HIG
wins.

- **No hover-only actions** (pointer and touch). X's arrows appear on
  hover; ours are visible whenever there is somewhere to go in that
  direction, and hidden at that end.
- **Standard widgets first.** Arrows are `Gtk.Button` with `.osd` and
  `.circular` over the media (overlaid controls). ALT is a
  `Gtk.MenuButton` with a `Gtk.Popover`, so Escape, focus return and the
  has-popup state come from GTK. No hand-drawn buttons.
- **Names and tooltips.** Every icon-only control has both; header
  capitalization; existing translated strings are reused.
- **Focus.** Order follows the layout (previous, slides with their ALT
  button, next), always with a visible ring. When an arrow hides at an end
  while focused, focus moves to the slide shown, never out of the post.
  Tabbing forward to the last slide scrolls there and hides the next
  arrow, so it is not a stop then: every slide has been reached.
- **Targets.** Arrows at least 34 px, the ALT button at least 24 px high.
- **Style.** Theme variables and existing classes, no literal colours in
  new rules; correct in light, dark and high contrast.
- **Motion.** Fade and strip animation follow `gtk-enable-animations` and
  `gtk-interface-reduced-motion`.
- **Adaptive.** Works at 360x294 and with text scaled to 150%; nothing in
  the row raises the window's minimum width.

## 4. Modules

| Module | Owns |
|---|---|
| `medialayout.py` (new, display-free) | ratios, focus, `plan(ratios, width)`, tile source choice, crop rectangle |
| `blurhash.py` (new, display-free) | validated decode to small RGB bytes, separable, bounded cache |
| `stripscroll.py` (new) | horizontal strip: scrolled window, arrows, animated move, settle on snap points. Taken out of `BoostCarousel`, which uses it with its own points |
| `mediatiles.py` (new) | `MediaPicture` (focus crop, placeholder, fade), ALT button and popover, the height-for-width row and carousel widgets |
| `mediabox.py` | `MediaBox` composes the above; cards and boosts stay |

### Decisions that are easy to get wrong

- **Height for width.** The row computes its height in `do_measure` from
  `for_size`. Nothing sets a size request during allocation. The carousel's
  inner strip is width-for-height: slide width is `height * ratio`.
- **Inline GIFV.** `mediainline._scrolled_ancestor` takes the nearest
  `Gtk.ScrolledWindow`; in a carousel that is the strip. The player must
  use the vertical scroller for its viewport, also intersect with the
  strip (an off-strip slide is not visible), and follow the strip's
  horizontal adjustment.
- **Rebinds.** Any `changed` (a favourite, a count) calls `set_media`
  again. Unchanged media must keep its widgets, and the slide position
  is kept in the row's `ui`, so recycling restores it too.
- **Lazy slides.** Only slides in view load until the reader moves the
  strip, then also one on each side; others show their blurhash. A slide
  loads once.
- **Decode box.** The texture key is `(url, box)`; `box` comes from
  `decode_boxes` for the widest column, not the live width, so a resize
  does not decode again. The media cache also has a byte budget.
- **Untrusted metadata.** Sizes, focus and blurhash come from other
  servers: wrong types, zero, negative, NaN, huge values and overlong
  strings must fall back, never raise.
- **Leaks.** `connect_weak`/`weak_method` only. The ALT popover is made on
  first use and unparented when closed or when its tile goes.

## 5. Tests

- New `media layout` and `blurhash` (no display).
- `mediabox keyboard`, `media inline`, `timeline memory`, `viewer entry
  points`, `boost card`, `timeline*`: extended or updated to the new
  structure, never weakened.
- Full suite, `ruff`, then `bench` against `bench/limits.json`.

## 6. Acceptance criteria

- AC1 Sizes match section 3 at widths 320, 600 and 660, for 1, 2, 3, 4 and
  7 attachments; three images leave no hole and none is dropped.
- AC2 A row's height is identical before and after its images load.
- AC3 A crop with `focus` keeps the focal point in view.
- AC4 Hostile metadata never raises and never yields a zero or huge box.
- AC5 After a favourite, the carousel is at the same slide with the same
  tile widgets.
- AC6 In a carousel, only slides in view have requested a file; one more
  on each side once the reader has moved it.
- AC7 A GIFV on an off-strip slide does not play; on the shown slide it
  does, and it follows both scroll directions.
- AC8 Every tile, arrow and ALT button works from the keyboard and has an
  accessible name; Escape closes the ALT popover.
- AC9 A vertical wheel over a carousel scrolls the timeline.
- AC10 A freed row with a carousel, an opened ALT popover and a moved strip
  leaves nothing alive.
- AC11 Boost carousel behaviour is unchanged.
- AC12 The bench stays within `bench/limits.json` against `main`.
- AC13 Manual chapters 5, 8 and 11 describe the new behaviour in English
  and `pt_BR`.
- AC14 The HIG list in section 3 holds, checked with screenshots at 360 px
  and full width in light, dark and high contrast, and at 150% text.

## 7. Delivery

Dev, QA and Tech Lead agents in sequence on `feat/post-images`; the main
session checks the evidence and accepts. Done means every AC has a test or
recorded evidence, the full suite passes, and rendered screenshots at
narrow and full width have been looked at.
