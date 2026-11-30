# Feed Chef cache volumetry: cap, TTL and storage evidence

| | |
|---|---|
| **Title** | Feed Chef cache volumetry — how much timeline a cap really holds |
| **Identifier / version** | `BABBLE-STUDY-FC-VOL-001` — v1.1 |
| **Date** | 2026-11-29 |
| **Author** | AI-assisted study for the Babble maintainer |
| **Approved by** | Pending maintainer review; the pull request is the approval record |
| **Software baseline** | Babble working tree at 2026-11-29; `src/postcache.py` snapshot version 2; `src/catchup/store.py` snapshot version 1 |
| **References** | [Refresh recomposition plan](feed-chef-refresh-recomposition-plan.md), [review remediation plan](feed-chef-refresh-review-fix-plan.md), [Feed Chef ADR](feed-chef-adr.md), `src/postcache.py`, `src/catchup/store.py`, `src/privatefiles.py` |
| **Scope** | Cache volumetry and retention only. Ranking quality, CPU latency and network throughput are out of scope except where a cap affects them. |
| **Purpose** | Size the Feed Chef candidate/post cache against observed post volumes, separate in-session retention from six-hour disk reopen coverage, and recommend caps and telemetry without inventing data. |

## 1. Summary

The measurements support the emerging recommendation, with one important
qualification:

- **1,000 is the hard upper bound** for high-volume tags and public or
  federated recipes. It is the post-cache persistence limit
  (`postcache.MAX_POSTS`) and the candidate-pool default
  (`CandidatePool.DEFAULT_CAP`), and it is the point where ranking and
  clustering cost become material.
- **500 is the normal high-volume target.** It is enough for a 24-hour
  window at about 19–20 posts/hour, but not for the fastest observed tag
  (~23.5 posts/hour), which needs roughly 564 posts for 24 hours and
  roughly 1,127 for 48 hours.
- **Home and low-volume tags need far less.** The measured home snapshot
  needed 148 posts for 24 hours and 258 for 48 hours; a low-volume tag
  (`gnome`) needed 21 and 38. A 40–100 cap covers the low-volume case, and
  200–300 covers Home for 24–48 hours.
- **A fixed cap does not guarantee 24 hours for a federated burst.** The
  reported local Feed Chef snapshot contains 465 of its 466 posts within
  about three hours. At that burst rate (about 155 posts/hour) a 1,000
  cap is exhausted in about 6.5 hours, and a 24-hour window would need
  about 3,720 posts. The snapshot's 26.13-hour span is not evidence that a
  1,000 cap covers 24 hours of a burst.
- **The six-hour disk TTL changes the conclusion for reopen, not for the
  live session.** In memory, the candidate pool can retain the whole cap
  for the session. On disk, a Feed Chef snapshot is loadable only for six
  hours after its `saved_at`; the effective persisted coverage is
  `min(cap-derived span, 6 h)`. A 121-hour span on disk is a Catch Up
  property (its store has no such TTL and keeps three snapshots), not a
  Feed Chef cap property.
- **Storage is dominated by the Feed Chef source object, not the post
  payload.** The reported baseline is 2.26 MB of posts JSON against
  23.87 MB of source JSON in a 28,542,823-byte file. Cutting the cap from
  1,000 to 500 can at most halve the post payload; it does not remove the
  source state. The candidate cache must bound audits, scores and other
  source state separately.
- **The approved overflow rule stays, with a fixed committed cap.** Hidden
  candidates are trimmed oldest-first; old visible or returned posts may
  push the in-memory pool over 1,000 and are not evicted. `overflow` becomes
  true and disk persistence is skipped while that visible-only overflow
  holds. The source publishes `candidate_count`/`overflow`, the recomposition
  result carries committed `persistable`, and `CacheController.flush()`
  implements the skip rather than cutting the pool.

The local Catch Up snapshot and the fresh tag samples independently
reproduced the baseline figures. The local Feed Chef post-cache snapshot
was **not present** when this study ran, so its baseline numbers are cited
as reported evidence and were not re-measured. That limitation is stated
again in §8.

## 2. What was measured, and how

### 2.1 Instrument (removed from this pull request)

The measurements were taken with a display-free, aggregate-only command,
`bench/feedchef_volumetry.py`. **That harness is not in the tree.** The
PR review found it unrelated to the refresh work, 938 lines long, opening
its own `urllib.request` transport and building its own `Authorization`
header instead of going through `src/mastodon.py`, with no registered test
and no boundary coverage. It was removed in favour of the measurements
below, which are the decision record. A live sampler is deferred to a
separate tool pull request, and that tool **must** route every server call
through `src/mastodon.py` (one token path, the client's rate-limit care,
no header of its own), carry a registered test, and obey the benchmark
transport rule (`module boundary`, R4).

What the removed harness did, recorded here so the study is reproducible
in method even though its commands are gone:

| Mode | What it did |
|---|---|
| `snapshot` | Discovered `post-cache` and `catch-up` snapshots under `${XDG_CACHE_HOME:-~/.cache}/babble`, or took explicit files/directories. Parsed each snapshot and reported counts, spans, rates, window counts, cap coverage, author/boost/reply/media counts, file size and posts-versus-source JSON size. |
| `live` | Paged a public hashtag timeline (or the public timeline) over unauthenticated HTTP, and optionally the home timeline with a bearer token from the environment. Pages were bounded and paced. Reported the same aggregate metrics plus requests, pages, response bytes and rate-limit state. |

It never printed post text, handles, account ids, tokens, or a discovered
snapshot path: labels were ordinals (`feedchef-1`, `catchup-1`) and the
JSON carried a short path digest only. Error messages were categories
(`unreadable`, `network error`, `rate limited`), never an exception string
that could contain a path or URL. Those privacy properties are
requirements of the deferred sampler too.

### 2.2 Definitions

| Metric | Definition used here |
|---|---|
| Count | Number of parsed status dictionaries. Malformed entries are counted separately and excluded from the metric. |
| Time span | Newest `created_at` minus oldest `created_at`. It is not the session length and not the age of the file. |
| Posts/hour | `count / span_hours`. It is an average over the retained set, not a peak rate. |
| Posts/day | `posts/hour × 24`. It is an average-equivalent, not a calendar-day count. |
| Posts in Nh | Entries whose age relative to the newest entry is at most `N` hours, inclusive. A boost uses the wrapper's `created_at`, which is when the boost appeared in the timeline. |
| Cap coverage | Timestamp span of the newest `N` entries by `created_at`, for `N = 40, 100, 200, 500, 800, 1000`. The Feed Chef snapshot is stored in kitchen order, so this is a counterfactual "newest N" calculation, not a replay of the exact set the cap would retain. Catch Up and live samples are chronological, so it is exact there. |
| Unique authors | Distinct wrapper `account.id` values. A boost counts as the boosting account; a boost is a distinct timeline entry and Mastodon pages by wrapper id. |
| Boosts / replies / media | Wrapper has a non-null `reblog`; wrapper has a non-null `in_reply_to_id`; wrapper has a non-empty `media_attachments`. These are entry-level counts, not deduplicated post-level counts. |
| File size | `st_size` of the snapshot file. |
| Posts JSON size | UTF-8 length of the compact `json.dumps(posts)` array. It is a normalized size, not a byte-for-byte slice of the on-disk file, which writes one post per line. |
| Source JSON size | UTF-8 length of the snapshot's `source` object when it has one (Feed Chef). Catch Up has no `source` object; its non-post state is reported as metadata JSON. |
| Effective persisted coverage | For Feed Chef, `min(cap-derived span, 6 h)`. Catch Up has no six-hour TTL and is reported separately. See §6. |

### 2.3 Data provenance and status

| Observation | Status in this study |
|---|---|
| Local Catch Up home snapshot: 800 posts, 121.14 h, ~6.6/h, cap 500 ~72.14 h, cap 800 ~121.14 h | **Verified.** The snapshot was on disk and was parsed by the harness. |
| Fresh mastodon.social tag samples, 400 posts each, rates for `gnome`, `linux`, `python`, `mastodon`, `art` | **Verified within 1.5%.** A new live sample was taken on 2026-11-29. |
| Unauthenticated full public timeline returns 422 | **Verified.** The harness reported `unprocessable (authentication may be required)` and stopped cleanly. |
| Local Feed Chef snapshot: 466 posts, 465 within ~3 h, 17.84/h over 26.13 h, 28,542,823-byte file, ~2.26 MB posts JSON, ~23.87 MB source JSON | **Reported, not re-measured.** No `post-cache` directory or matching snapshot existed at measurement time. The numbers are used only as reported baseline evidence, never as a measured cap table. |

The Catch Up snapshot is not the Feed Chef cache. It is a digest snapshot
with a different writer and retention policy (`catchup.store` keeps the
three newest snapshots; it has no six-hour TTL). It is useful as a
home-volume measurement, not as proof about Feed Chef cache lifetime.

## 3. Measured post volumes

### 3.1 Local Catch Up home snapshot

This is the complete 800-post home snapshot present at measurement time.

| Metric | Value |
|---|---:|
| Posts | 800 |
| Timed posts | 800 (0 missing timestamps, 0 duplicate ids) |
| Newest to oldest span | 121.1438 h (5.05 days) |
| Average rate | 6.6037 posts/h; 158.49/day equivalent |
| Posts in 1 h / 3 h / 6 h / 12 h | 8 / 25 / 66 / 99 |
| Posts in 24 h / 48 h / 72 h / 168 h | 148 / 258 / 498 / 800 |
| Unique authors | 55 |
| Boosts / replies / media | 203 / 100 / 171 |
| File size | 4,372,252 bytes (4.17 MiB) |
| Posts JSON | 4,116,088 bytes (3.93 MiB) |
| Metadata JSON | 50,782 bytes (49.6 KiB) |
| Bytes per post, file / posts JSON | 5,465 / 5,145 |

Cap coverage, newest N by `created_at`:

| Cap | Posts in cap | Span | Effective persisted |
|---:|---:|---:|---:|
| 40 | 40 | 4.37 h | 4.37 h |
| 100 | 100 | 12.44 h | 12.44 h |
| 200 | 200 | 30.91 h | 30.91 h |
| 500 | 500 | 72.14 h | 72.14 h |
| 800 | 800 | 121.14 h | 121.14 h |
| 1,000 | 800 | 121.14 h | 121.14 h |

The 1,000 row is an actual count of 800, not a measured 1,000-post span.
This is the maximum-cap versus actual-retained-count distinction in one
row: the ceiling is 1,000, the snapshot holds 800.

The baseline said "~146/day". The measured average is 158.5/day; the
measured last-24-hours count is 148. The baseline figure is best read as
a recent 24-hour count, not as the full-span average. The directly
comparable values — 121.14 h, 6.6/h, cap 500 at 72.14 h and cap 800 at
121.14 h — match exactly.

### 3.2 Local Feed Chef snapshot: reported baseline only

No Feed Chef `post-cache` directory or matching snapshot was present when
this study ran. The baseline records:

| Metric | Reported value |
|---|---:|
| Posts | 466 |
| Posts within ~3 h | 465 |
| Span | 26.13 h |
| Average rate | 17.84 posts/h |
| File size | 28,542,823 bytes |
| Posts JSON | ~2.26 MB |
| Source JSON | ~23.87 MB |

Using the reported MB figures, the file is dominated by the source
object, not the posts: about 7.9% is posts JSON, about 83.6% is source
JSON, and the remainder is metadata and layout. The source/posts ratio is
about 10.6:1. The exact
composition is not recorded in the baseline summary; `FeedChefSource.
snapshot_state()` writes paging state, author/instance counts, audits,
the last audit, scores, shown ids and candidate state, so the source
object is not a post-payload duplicate alone.

Arithmetic from the reported distribution, **not** a measured cap table:

- The 465-posts-in-3-hours burst is about 155 posts/hour.
- At that rate, 1,000 posts cover about 6.45 hours, not 24.
- A 24-hour window at that rate would need about 3,720 posts.
- At the 26.13-hour average of 17.84/h, 500 posts would cover about
  28.0 hours and 1,000 about 56.1 hours. Those averages are not
  burst-safe and must not be used as a 24-hour guarantee.
- Because the snapshot's post list has only 466 entries, a 500-entry cap
  on that list would retain all of them. That does **not** mean a 500 cap
  covers 24 hours during the burst: a live cap keeps the newest 500 at
  the moment it is applied, and the next 500 posts of a comparable burst
  can arrive in about 3.2 hours. The snapshot is a post-cook list, not a
  recording of the full candidate set or of the cap at each moment.

The missing snapshot is the largest measurement limitation in this study.
It also means no Feed Chef cap-coverage table is reported as measured.

### 3.3 Fresh mastodon.social tag samples

Run on 2026-11-29 at 20:37:59 UTC, 400 posts per tag, 10 pages per tag,
one second between requests. The harness made 50 requests total; no 429 was
returned; the instance's remaining rate limit fell from 246 to 210 across
the five sources.

| Tag | Posts | Span (h) | Posts/h | 1 h | 3 h | 6 h | 12 h | 24 h | 48 h | 72 h | 168 h | Authors | Replies | Media | Response bytes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gnome` | 400 | 605.25 | 0.6609 | 3 | 5 | 7 | 14 | 21 | 38 | 61 | 120 | 213 | 34 | 148 | 2,165,218 |
| `linux` | 400 | 20.45 | 19.5617 | 37 | 90 | 178 | 287 | 400* | 400* | 400* | 400* | 167 | 71 | 77 | 2,096,083 |
| `python` | 400 | 108.37 | 3.6912 | 3 | 9 | 23 | 41 | 66 | 141 | 232 | 400 | 160 | 11 | 183 | 2,066,623 |
| `mastodon` | 400 | 78.76 | 5.0790 | 6 | 20 | 43 | 98 | 137 | 240 | 363 | 400 | 248 | 63 | 141 | 2,460,074 |
| `art` | 400 | 17.05 | 23.4646 | 27 | 88 | 174 | 328 | 400* | 400* | 400* | 400* | 270 | 9 | 353 | 2,343,890 |

`*` = the sample ended at 400 posts before the window closed. The 24-hour
count is a lower bound; the 48/72/168-hour counts are not measurements of
those windows. Rate-derived estimates for the missing windows are in §5.

Comparison with the baseline:

| Tag | This run (posts/h) | Baseline (posts/h) | Difference |
|---|---:|---:|---:|
| `gnome` | 0.6609 | 0.66 | +0.1% |
| `linux` | 19.5617 | 19.71 | −0.8% |
| `python` | 3.6912 | 3.69 | +0.0% |
| `mastodon` | 5.0790 | 5.09 | −0.2% |
| `art` | 23.4646 | 23.11 | +1.5% |

All five reproduce within 1.5% on a different sample window. The tag
timeline in this sample contained **zero boost wrappers**; do not use
these rows to estimate a boost share for a home or federated recipe. The
Catch Up snapshot, which has 203 boosts in 800 posts, is the better
source for that shape.

The 400-post sample also shows why a single cap cannot be chosen from an
average. The last six hours of `linux` and `art` contain 178 and 174
posts, about 29.7 and 29.0 posts/hour. At those recent rates, 500 posts
cover about 16.8 and 17.2 hours, not 24, even though the full-sample
averages are lower.

### 3.4 Public full timeline

An unauthenticated request to `/api/v1/timelines/public` on
mastodon.social returned HTTP 422. The harness made one request, reported
`unprocessable (authentication may be required)`, and exited 1 with no
traceback. This reproduces the baseline observation that the full public
timeline needs authentication on this instance. Hashtag timelines did not
need it for the sample above. The harness never treated a 422 as an empty
timeline with zero posts as if that were a measured rate.

## 4. Storage evidence

| Source | File | Posts JSON | Source JSON | Metadata JSON | Bytes/post |
|---|---:|---:|---:|---:|---:|
| Catch Up, 800 posts | 4,372,252 | 4,116,088 | n/a | 50,782 | 5,465 (file) |
| Feed Chef baseline, 466 posts (reported) | 28,542,823 | ~2.26 MB | ~23.87 MB | remainder | ~61,250 (file) |
| Live tags, 400 posts each | no cache file | 2.07–2.46 MB | n/a | n/a | ~5.2–6.1 KB (posts JSON) |

The Feed Chef baseline is not a larger version of the Catch Up file. It
carries a large source state: the reported source JSON is 10.6 times the
posts JSON. The plan's E6 synthetic snapshot (1,000 posts ≈ 351 KB) is a
different measurement; it covers the compact post layout and not the real
source state or audit sidecars. It must not be compared directly with the
28.5 MB real file.

Consequences:

- Reducing the candidate cap from 1,000 to 500 can at most halve the post
  payload. At the baseline's ~4.85 KB/post, that is roughly 2.4 MB of
  posts saved at 1,000 versus 500 — meaningful, but not the 23.87 MB
  source object.
- The source state needs its own bound or sampling policy. `audits`,
  `last_audit`, `scores`, `shown`, `fire_ids` and candidate state are all
  written by `FeedChefSource.snapshot_state()`; the study did not measure
  their individual sizes, so it does not attribute the 23.87 MB to
  candidates alone.
- Cache version 2 writes only hidden candidates to `hidden_candidates`;
  visible posts travel once in `posts` (plan §8.1). The common case where
  every candidate is visible therefore does not double the post payload.
  Under the approved rule, an over-cap pool is not written at all (§6.3).

The maximum cap is also not the retained count:

| Snapshot | Cap ceiling | Actual posts | Actual / ceiling |
|---|---:|---:|---:|
| Catch Up home | 1,000 | 800 | 80% |
| Feed Chef baseline | 1,000 | 466 | 46.6% |
| Each live tag sample | 1,000 | 400 | 40% |

A table row labelled "1,000" is a bound, not a claim that 1,000 posts
were observed.

## 5. Required cache for 24 hours and 48 hours

The table gives both the measured count where the window closed inside
the sample and an average-rate estimate where it did not. `†` marks an
estimate, not a measurement.

| Source | Posts/h | 24 h posts | 48 h posts | Smallest tested cap for 24 h | Smallest tested cap for 48 h | 500 covers 24 h? | 1,000 covers 48 h? |
|---|---:|---:|---:|---|---|---|---|
| Feed Chef local (reported) | 17.84 | ≥465 | 466 | 500† at average; **none at the 3 h burst** | 1,000† at average; none at the burst | yes at average, no at burst | yes at average, no at burst |
| Catch Up home (measured) | 6.6037 | 148 | 258 | 200 | 500 | yes | yes |
| `gnome` (measured) | 0.6609 | 21 | 38 | 40 | 40 | yes | yes |
| `linux` (measured, censored) | 19.5617 | ≥400 (470†) | not observed (939†) | 500† | 1,000† | yes, narrowly | yes, narrowly |
| `python` (measured) | 3.6912 | 66 | 141 | 100 | 200 | yes | yes |
| `mastodon` (measured) | 5.0790 | 137 | 240 | 200 | 500 | yes | yes |
| `art` (measured, censored) | 23.4646 | ≥400 (564†) | not observed (1,127†) | 1,000† | none ≤1,000 | **no** | **no** |

Notes:

- "Smallest tested cap" is the smallest of 40/100/200/500/800/1,000 whose
  measured span reaches the window, or whose average-rate projection does
  when the cap was not reached. A smaller untested cap could also fit.
- The Feed Chef baseline row cannot supply a measured cap span. Its
  "yes at average, no at burst" verdict is the arithmetic in §3.2, not a
  measurement of a 500- or 1,000-post snapshot.
- The `linux` and `art` 24-hour counts are lower bounds because the
  400-post sample ended before 24 hours. The rate estimates are 470 and
  564 posts; the 48-hour estimates are 939 and 1,127.
- `500` is not a universal high-volume answer. `art` at 23.46/h needs
  about 564 posts for 24 hours; a 500 cap covers about 21.3 hours at that
  average and about 17.2 hours at its recent six-hour rate.
- `1,000` is not a universal 48-hour answer. `art` needs about 1,127
  posts for 48 hours; 1,000 covers about 42.6 hours at the average and
  about 34.5 hours at the recent six-hour rate.
- Home is not a reason to keep 800 or 1,000. It needed 148 posts for
  24 hours and 258 for 48 hours; 200 and 300 are the natural sizes.

## 6. Six-hour TTL: session retention versus disk reopen

### 6.1 The two clocks

`src/postcache.py` defines `TTL_SECONDS = 6 * 60 * 60`. `load()` rejects a
snapshot when `now - saved_at > TTL_SECONDS` and calls `forget()`;
`prune_expired()` deletes files whose mtime is older than the TTL. A
snapshot is therefore a **six-hour object**, not an archive.

`src/feedchefcache.py` preserves the age of a restored list: it reads
`saved_at` from the snapshot and passes it to the next `save()`. Saving a
restored list again does not reset the TTL clock; the clock started at the
cook that produced the snapshot. A snapshot reopened at hour five and
saved again still expires at hour six.

The TTL clock and the post-timestamp span are different axes:

- The span says how far back the retained posts reach.
- The TTL says how long the frozen snapshot can be loaded.
- A snapshot saved at time `T` with a 24-hour span contains posts back to
  `T - 24 h`, but it is loadable only until `T + 6 h`. It also contains no
  posts published after `T`; a reopen needs a refresh to see those.

For the rest of this study, the headline persisted metric is the
conservative definition requested for the study:

```text
effective persisted coverage = min(cap-derived span, 6 h)
```

For a Feed Chef cache, any cap whose span exceeds six hours therefore has
an effective persisted coverage of six hours. A 121-hour retained span
does not give a 121-hour reopen window. Catch Up is different: its store
has no six-hour TTL, so its 121-hour span is genuinely persisted.

### 6.2 What each measured source produces in six hours

| Source | Posts in 6 h | Cap 500 span | Cap 1,000 span | Effective persisted at 500 | Effective persisted at 1,000 |
|---|---:|---:|---:|---:|---:|
| Feed Chef local (reported) | ≥465 in 3 h; 466 total | 28.0 h† | 56.1 h† | 6 h | 6 h |
| Catch Up home (measured) | 66 | 72.14 h | 151.4 h† (actual 800 = 121.14 h) | 72.14 h (no TTL) | 151.4 h† (no TTL) |
| `gnome` | 7 | > sample span | > sample span | 6 h | 6 h |
| `linux` | 178 | 25.6 h† | 51.1 h† | 6 h | 6 h |
| `python` | 23 | 135.5 h† | 270.9 h† | 6 h | 6 h |
| `mastodon` | 43 | 98.4 h† | 196.9 h† | 6 h | 6 h |
| `art` | 174 | 21.3 h† | 42.6 h† | 6 h | 6 h |

`†` = average-rate projection; the live samples stopped at 400 posts.
`gnome` spans 605 h with 400 posts, so its 500/1,000 rows are larger than
the sample and are not meaningful as measured spans.

The Feed Chef six-hour count is reported only as "≥465 in 3 h; 466 total".
The single post outside the three-hour burst could be older than six
hours, so the exact six-hour count is not recoverable from the baseline.

Two practical consequences:

1. **In-session retention** is governed by the cap. A 1,000-cap pool at
   the reported 17.84/h average covers about 56 hours of history in
   memory; a 500-cap pool covers about 28 hours. This is the sense in
   which 1,000 supports a multi-day *session*.
2. **Disk reopen** is governed by the TTL. Both pools are loadable for at
   most six hours after the cook. Raising 500 to 1,000 does not make a
   snapshot reopenable on day two. If multi-day reopen is a product
   requirement, the TTL or the snapshot model must change; a larger cap
   alone cannot deliver it.

### 6.3 The approved overflow rule

The plan's D3 rule remains in force and is not changed by this study:

> Old visible posts may push the in-memory pool over 1,000. They are not
> evicted. While the pool is over the cap, `overflow` is true and disk
> persistence is skipped; the pool is still ranked in memory.

The plan and the source data model express that wording:

- `CandidatePool` normally evicts hidden candidates first and visible
  candidates last (`src/feedchef/candidates.py`).
- `SourceRefresh.snapshot_candidate_state()` writes `candidate_count` and
  `overflow = count > postcache.MAX_POSTS`
  (`src/feedchefrefreshsource.py`).
- `recomposition_metadata()` records ranked-input `persistable` and the
  separate committed-pool facts (`src/feedchef/refresh.py`), so a temporary
  union of 1,005 can be ranked while the committed pool is trimmed to 1,000
  and remains persistable; a visible-only 1,005 pool stays in memory with
  committed `overflow: true` and `persistable: false`.
- The cache controller skips persistence while committed `candidate_count`
  is over the cap or `overflow` is true; it never cuts an old visible or
  returned post to make the file fit. This is implemented in
  `src/feedchefcache.py`, not a remaining integration obligation.
- `postcache.save()` checks the visible `posts` length, not the combined
  visible-plus-hidden candidate count. A pool with 1,000 visible posts
  and a few hidden candidates can therefore pass that length check; the
  controller's `overflow` skip is the guard that keeps the oversized
  candidate state off disk.

This rule is why "1,000" is a persistence ceiling and not a guarantee that
the next reopen sees the same candidates. An overflow is a telemetry
event, not a silent truncation.

## 7. Recommendation

### 7.1 Caps

The recommendation is a sizing policy, not a change to the approved plan
defaults. D3's 1,000 hard bound and D4's 500 clustering cap remain as
approved; this study supplies the evidence for a future adaptive policy.

| Profile | Suggested initial cap | Evidence |
|---|---:|---|
| Home / low-volume recipe | 200 for 24 h, 300 for 48 h | Catch Up needed 148 / 258; 800 and 1,000 are wasteful. |
| Low-volume tag (`gnome`-scale) | 40–100 | 21 / 38 posts for 24 / 48 h; 40 covered 48.4 h. |
| Mid-volume tag (`python`, `mastodon`) | 200–500 | 66–137 / 141–240 posts; 200 covered 48 h for `python`, 500 for `mastodon`. |
| High-volume tag (`linux`) | 500 normal, 1,000 upper bound | 470 / 939 estimated; 500 covers 24 h narrowly, 1,000 covers 48 h. |
| Fastest observed tag (`art`) | 1,000 upper bound | 564 / 1,127 estimated; 500 fails 24 h, 1,000 fails 48 h. |
| Federated burst / public recipe | 1,000 ceiling; no 24 h guarantee | 465 posts in ~3 h implies 1,000 covers ~6.5 h; 24 h would need ~3,720. |

The 500 "normal high-volume target" is therefore a target for the common
high-volume case, not a promise for the fastest tag or a burst. When a
recipe's measured 24-hour window exceeds 500, the cap should rise toward
1,000; when it is under 200, 1,000 only adds memory, ranking cost and
snapshot size.

### 7.2 Keep the ceiling at 1,000

Do not raise the fixed ceiling to solve a 24-hour window:

- `postcache.save()` refuses a visible list over `MAX_POSTS = 1000` and
  forgets the snapshot; the approved rule also skips a write when the
  candidate pool is over the cap. Under those rules, neither path
  persists an oversized pool.
- The plan's E5 measured clustering at 1,000 posts at about 749 ms versus
  about 183 ms at 500; D4 caps clustering at 500 for that reason. A
  larger cache cap would make the slow path more common.
- The six-hour TTL means a larger cap does not extend disk reopen
  coverage anyway.

If a recipe genuinely needs more than 1,000 candidates in memory, the
overflow rule already permits it for old visible posts; the correct
response is to skip persistence and record `overflow`, not to raise the
persistence cap silently.

### 7.3 Telemetry and adaptive sizing

The fixed numbers above are a starting point, not a universal law. The
next step is to measure each recipe instead of guessing from a tag name.
Useful aggregate fields, all content-free:

- `candidate_count`, `candidate_cap`, `pool_cap`, `disk_cap`
- `overflow`, `persistable`, `evicted`, `evicted_ids` (count only in
  reports; ids stay in the private audit)
- posts in the last 1/6/24/48 hours at cook time
- snapshot bytes, posts JSON bytes, source JSON bytes
- snapshot age at reopen, TTL remaining, hit/miss, and whether a reopen
  needed a refresh
- cap-hit rate: how often the retained count reaches the cap, and how
  often `persistable` is false

A future adaptive policy can derive a cap from a high percentile of
recent hourly ingress, a target horizon and a floor/ceiling, rather than
from the mean. The percentile, horizon and safety factor must be chosen
from telemetry; this study does not have enough data to set them. A
useful first experiment is to log the fields above for a week of real
recipes and compare the predicted 24-hour/48-hour counts with the
observed ones. Do not ship a formula before that comparison exists.

### 7.4 TTL

If the product requirement is only "reopening a page continues the
current session", the six-hour TTL plus recomposition is adequate; the
cap governs in-session retention and the TTL governs how long the frozen
list is reusable. If the requirement is "reopen two days later and still
have two days of posts", the TTL must change or the cache must keep
rolling snapshots, as Catch Up does. A larger candidate cap does not
satisfy that requirement and should not be presented as if it does.

Any TTL change needs its own privacy and storage review: the snapshots can
contain followers-only and direct posts, and the six-hour expiry is part
of the current cache contract.

### 7.5 Storage

The post payload is not the main storage cost in the reported Feed Chef
snapshot. Before tuning the cap for disk, bound or sample the source
state:

- Audits, scores, shown ids, fire ids and candidate state are written by
  `snapshot_state()`.
- Cache version 2 already avoids duplicating visible posts in
  `hidden_candidates`; keep that property.
- Measure the source object separately from the posts array. A cap change
  that halves posts JSON but leaves a 23.87 MB source object has not
  solved the storage problem.

### 7.6 What would change this recommendation

- A real Feed Chef snapshot with measured cap spans, especially one taken
  during a burst. The baseline's 466-post snapshot is not enough to
  measure 500/1,000 coverage.
- A week of per-recipe telemetry showing whether the 24-hour/48-hour
  volumes are stable or bursty.
- A decision to extend the TTL or to keep rolling snapshots. That changes
  the disk-reopen column, not the in-session cap math.
- A different instance or community with a materially different posting
  rate. The live sample is mastodon.social only.

## 8. Limitations

1. **The local Feed Chef snapshot was not accessible.** No `post-cache`
   directory or matching file existed at measurement time. The baseline
   numbers are cited as reported, and no Feed Chef cap coverage is claimed
   as measured. The six-hour TTL could have removed an old snapshot; this
   study cannot distinguish that from a snapshot that was never on this
   machine.
2. **The live sample is a point sample.** 400 posts per tag on one
   instance on one date. Tag volume varies by hour, weekday and news
   cycle. The 1.5% agreement with the baseline is reproducibility of this
   sampling method, not proof that the rate is stable over a month.
3. **The live sample is censored at 400 posts.** For `linux` and `art`,
   the 24-hour count is a lower bound and the 48-hour count was not
   observed. The rate-derived 470/564 and 939/1,127 figures are estimates.
4. **Tag timelines are not recipes.** A Feed Chef cook can combine Home,
   Local, Federated, up to three hashtags and More Like This. The tag
   sample measures one input, not the combined candidate volume. The tag
   sample also contained no boosts, so its boost share is not
   representative.
5. **Boost timestamps and authors are wrapper-level.** A boost uses the
   wrapper's `created_at` and the booster's `account.id`. The counts are
   entry counts, not deduplicated original-post counts.
6. **Feed Chef snapshot order is kitchen order.** Cap coverage sorts by
   `created_at` as a counterfactual newest-N view. The real cap is applied
   to candidates before ranking, so a ranked snapshot cannot replay the
   exact retained set.
7. **JSON sizes are normalized.** The harness reserialized compact JSON; the
   on-disk file writes one post per line and has its own separators. File
   size is exact, but the posts/source split is a close approximation, not
   a byte slice. The Feed Chef 2.26 MB / 23.87 MB split is reported to two
   decimal places, so its remainder is approximate.
8. **The six-hour formula is conservative.** It treats the TTL as a bound
   on persisted coverage. In reality the TTL is a freshness clock from
   `saved_at`; a snapshot reopened at five hours still contains the full
   retained span, but it is missing the posts that arrived since the
   snapshot was written. The formula is the right safety bound for
   "multi-day reopen", not a description of every reopen at hour five.
9. **No CPU, memory or network latency was measured here.** The plan's
   E5/E6 cover those. This study only supplies volume and storage
   evidence.
10. **The harness was removed from this pull request.** The measurements
    and this document are the deliverable; the approved plan, cache
    format and cap defaults are untouched. Without the harness the numbers
    cannot be re-measured from this tree, which is why the method is
    recorded in §2 and the sampler is deferred to its own tool pull
    request.

## 9. Re-measuring later (deferred tool)

There are no reproduction commands in this pull request: the harness that
produced the tables (`bench/feedchef_volumetry.py`) was removed by the
review, and a command that names a file the tree does not hold would be a
broken instruction. The study stands as a **measured decision record**:
the cap and TTL decisions in §7 rest on the numbers above, not on a tool
that ships.

Re-measuring is a separate tool pull request, with these requirements:

- Every server call goes through `src/mastodon.py` — the client owns the
  token, the `Authorization` header and the rate-limit handling. The tool
  must not open `urllib.request`, `http.client`, a socket or an
  `Authorization` header of its own; `module boundary` (R4) fails a bench
  source that does, and the deleted harness failed it three ways.
- It is snapshot-reading by default: the local `post-cache` and
  `catch-up` files under `${XDG_CACHE_HOME:-~/.cache}/babble`, parsed
  with `src/privatefiles` so both cache formats are read as the app reads
  them, and no display is needed.
- A live mode stays bounded and paced, reports aggregate counts only,
  never prints post text, handles, account ids, a token or a discovered
  path, and treats 422/429/network failures as stop reasons rather than
  tracebacks.
- It registers a `meson test` (a `bench/…` self-test like `feedchef
  audit` or `rank eval`) so its aggregate-only output, the v1/v2 snapshot
  parsing and the cap/TTL arithmetic are checked without a network.

## 10. Change history

| Version | Date | Author | Change |
|---|---|---|---|
| 1.0 | 2026-11-29 | AI-assisted study for the Babble maintainer | Initial study: local Catch Up and live tag measurements, reported Feed Chef baseline, cap/TTL/storage analysis, 24 h/48 h table and recommendation. |
| 1.1 | 2026-11-29 | AI-assisted remediation for the PR #172 review | Removed the reproduction commands and the harness references: `bench/feedchef_volumetry.py` left the pull request (review finding F18), this document stays as the measured decision record, and the live sampler is deferred to a separate tool PR that must route through `src/mastodon.py` and carry a registered test. |
