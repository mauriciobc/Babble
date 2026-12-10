# Mastodon 5.0 compliance audit

2026-12-09. A compliance check of Babble against every Mastodon release
from 4.3.0 (the first with `api_versions`) up to **5.0.0**, inclusive.

Sources of truth, in the order they were weighed:

1. `docs.joinmastodon.org` — the published entity and method pages (all
   131 pages of `/entities/` and `/methods/` were downloaded and parsed
   into a machine-readable index).
2. `mastodon/mastodon` at each release tag — the routes
   (`config/routes/api.rb`), the controllers, and the serializers. Where
   the docs and the server disagree, the server decides, because the
   server is what answers.
3. The `api golden` request log (`src/golden/api-requests.json`) — the
   exact wire requests 137 UI scenarios produce, which is the ground
   truth for what Babble puts on the network.
4. The `api.core` registry — the 161 declared endpoints, each with its
   method, path, scope, docs anchor and release.

## Verdict

| Area | Result |
|---|---|
| Declared endpoints | **161 / 161** match a documented path, method and scope. One scope differs from the docs, and the docs are the wrong one (see below). |
| Parameters sent | Every parameter in the golden log is documented, except seven that are the JSON spelling of a documented form field. |
| Entity fields read | Every field read from a payload is a documented attribute, except two that were wrong (fixed below). |
| Instance configuration | Every key read is documented and named correctly. |
| Capability gates | All 13 `api_versions` constants match the release that introduced the feature. Every gate goes through `client.is_supported`; no raw comparison exists. |
| Streaming | Every event the server publishes is routed. Four extra routes exist for events no Mastodon release publishes; none can misbehave. |
| Removals and deprecations | Nothing removed or deprecated up to 5.0 is used. |
| **Deviations found** | **4**, all now fixed. |

## The Mastodon 5.0 surface

5.0 raises `api_versions.mastodon` to **12** and changes the REST
surface in five places. All five are implemented.

| Change | Babble |
|---|---|
| `GET /timelines/home` gained `exclude_direct`, `exclude_reblogs`, `exclude_quotes`, `exclude_replies` | `api.timelines.home_exclude_params`; sent only when `is_supported(HOME_EXCLUDE_API_VERSION)`, with the client-side filter in `homefilters.py` as the fallback for older servers and for the stream. |
| `Announcement#reactions_allowed` | `announcements.ReactionsBar`: only an explicit `false` hides the add control, so a server without the key keeps its reactions. |
| `configuration.collections` (`max_items`, `max_name_length`, `max_description_length`) | `clientinstance.collection_limits()`, read by the collection editor; the pre-5.0 defaults (25/40/100) when the server says nothing. |
| `GET /oauth/authorize` gained `prompt=create` | `auth.LoginFlow.start_signup`; `clientoauth.get_authorize_url` carries it. |
| `CredentialAccount#state` (`AccountState`) | `auth.account_state_message`; `verify_credentials` gained `allow_nonfunctional`, sent only during the sign-up flow. |

## Deviations found and fixed

### 1. The severed-relationships event was read under the wrong key

**What the server sends.** `REST::NotificationSerializer`:

```ruby
belongs_to :account_relationship_severance_event, key: :event,
           if: :relationship_severance_event?,
           serializer: REST::AccountRelationshipSeveranceEventSerializer
```

The Notification entity documents the attribute under the same name,
`event`. Its *anchor* is `relationship_severance_event`, which is where
the mistake comes from — the anchor is visible in the page's markup, the
display name is what a client reads. The Mastodon 4.3.0 release notes
make the trap explicit: they say "a new [`event` attribute]" and link
to `entities/Notification/#relationship_severance_event`, which is the
anchor, not the name.

**What Babble did.** `notificationmodel.py` read
`payload.get('relationship_severance_event')`, so on every Mastodon
server the event was an empty dict: the title fell back to "Relationships
severed" with no target, and the detail line read "removing 0 of your
followers and followed accounts".

**Fix.** `notificationmodel._severance_event()` reads `event` and falls
back to the longer spelling, so a payload of either shape renders.

**A second error in the same block.** The count came from
`relationships_count`, which no entity has. The event carries
`followers_count` (accounts that stopped following the reader) and
`following_count` (accounts the reader stopped following); the number of
severed relationships is their sum. `notificationmodel._severance_count()`
now adds the two.

### 2. The quote card read a field the server never sends

**What the server sends.** `Status#quote` is serialized by
`REST::QuoteSerializer`, which inherits `REST::BaseQuoteSerializer`:

```ruby
class REST::BaseQuoteSerializer < ActiveModel::Serializer
  attributes :state
```

So a `Quote` has exactly two attributes: `state` and `quoted_status`.
There is no `quoted_status_id` on it. That name belongs to the *nested*
quote of a quoted post (`REST::ShallowQuoteSerializer`, used when the
quoted post itself carries a quote), which the server sends as the
quoted post's own `quote` object.

**What Babble did.** `statusactions.QuoteCard` had a branch for
`state == 'accepted' and quote.get('quoted_status_id')`, which fetched
the quoted post by id. The condition was never true, so the branch was
dead code: a quote whose post the server withheld (state `accepted`,
`quoted_status` null — exactly the case the branch existed for) fell
through to the generic notice.

**Fix.** The branch is gone. The card opens the post the server sent
(`quoted_status`), and an accepted quote with no quoted post now shows
the notice "Quoted Post Unavailable" instead of a dead link. The
`accepted` state was added to `QuoteCard.NOTICES`, so all nine states
the server sends are named.

### 3. The golden scenario tested the dead branch

`golden_scenarios2.quote_card_resolves_the_quoted_post` built a card
from `{'state': 'accepted', 'quoted_status_id': '55'}` and recorded a
`GET /api/v1/statuses/55`. The scenario now builds the shape the server
sends and asserts that the card opens the quoted post in-app (which
asks for nothing, so it is in `ALLOW_NO_REQUESTS`).

### 4. Two response keys that no server sends

`auth.account_state_message` read `account.get('account_state')` and
`state.get('allow_functional')` as fallbacks. `REST::CredentialAccountSerializer`
sends `state` with `functional`, `confirmed`, `approved`, `error_code`
and `error`, and nothing else; `allow_functional` is the 5.0 blog's
spelling of the *request* parameter, which is itself `allow_nonfunctional`.
Both fallbacks are removed. No test or caller used them.

## Where the docs and the blog are wrong, and Babble is right

Two cases, one in the docs and one in the blog. In both, the server's own
code (v5.0.0) settles it.

**`DELETE /admin/ip_blocks/:id`.** The docs give the scope as
`admin:write:domain_blocks`. The controller requires
`admin:write:ip_blocks`:

```ruby
before_action -> { authorize_if_got_token! :'admin:write', :'admin:write:ip_blocks' },
                except: [:index, :show]
```

Babble declares `admin:write:ip_blocks`, which is what the server
enforces. Only `DELETE` is affected: the docs give `admin:write:ip_blocks`
for `GET`, `POST` and `PUT` on the same page. This was already noted in
`src/api/admin.py`; the audit confirms it against the v5.0.0 controller.

**`allow_nonfunctional`.** The Mastodon 5.0 developer blog post calls the
`verify_credentials` parameter `allow_functional`. This is a blog
discrepancy, not a docs one: the docs page (`5.0.0 - added
allow_nonfunctional parameter`), the changelog and the controller
(`truthy_param?(:allow_nonfunctional)`) all say `allow_nonfunctional`,
and that is what Babble sends. The response side is `state.functional`
(`REST::CredentialAccountSerializer#state` sends `functional`,
`confirmed`, `approved`, `error_code`, `error`); there is no
`allow_functional` key, and `account_state` is not an `Account` key.
No code reads either now: `auth.account_state_message` takes `state` and
`state.functional` only.

Not an error: the Notification page names the attribute `event`; only
its anchor is `#relationship_severance_event`. The docs are right.

## Where the server is richer than the docs

Two cases where the docs omit something the server sends, and Babble
was already right (both checked against the live docs pages and the
v5.0.0 serializers):

- **`PreviewCard#image_description`.** The docs' PreviewCard page does
  not list it; `REST::PreviewCardSerializer` does
  (`:image, :image_description, ...`). Babble uses it for the alt text
  of a link card's image.
- **`Notification` type `annual_report`.** Neither the Notification
  nor the NotificationGroup page names it; `Notification::PROPERTIES`
  lists it and the server sends it. Babble renders it.


## The audit, area by area

### Endpoints

All 161 declared endpoints were matched against the parsed docs by
(method, path) and then checked for scope.

- **Paths and methods:** 161/161 match a documented endpoint.
- **Scopes:** one differs, the `admin:write:ip_blocks` case above.
- **Declared release** (`mastodon_version`): six endpoints name a
  release the docs' version history does not list
  (`notifications.clear`, `notifications.index`,
  `notifications.unread_count`, `relationships.domain_block`,
  `relationships.domain_blocks`, `timelines.favourites`). The docs list
  a release only on some entries, so a blank there is not a claim of
  absence. Each was checked against the server's own routes and
  controllers: `/api/v1/domain_blocks` first appears in v1.4.1 (the
  registry says 1.4.0, the release the docs name for the `DELETE` form),
  and the notifications and favourites routes are present from v2.0.0
  on, well before any release Babble supports.
- **Deprecations:** the only deprecated routes Babble declares are
  `POST /accounts/:id/pin` and `POST /accounts/:id/unpin`, and both are
  flagged in the registry with their replacement (`endorse` /
  `unendorse`). The docs' "deprecated follow scope" notes on
  `follow`/`block`/`mute` are about the OAuth *scope*, not the route.

### Parameters

Every request in the golden log was compared with the documented
parameter list of its endpoint. Seven differ, all of them the JSON
spelling of a documented form field, and all of them accepted by the
server's `params.permit`:

| Endpoint | Babble sends (JSON) | Documented (form) |
|---|---|---|
| `POST /statuses` | `media_ids`, `poll` | `media_ids[]`, `poll[...]` |
| `POST/PUT /api/v2/filters` | `context`, `keywords_attributes` | `context[]`, `keywords_attributes[][...]` |
| `PUT /admin/reports/:id` | `rule_ids` | `rule_ids[]` |
| `PATCH /accounts/update_credentials` | `fields_attributes[0][name]`, `fields_attributes[0][value]` | `fields_attributes[:index][name]`, `fields_attributes[:index][value]` |
| `POST /collections` | `account_ids` | `account_ids[]` |

The sixth is the `client generic request` scenario, which posts an
arbitrary body of the test's own making (`{"x": [1, 2]}`) to prove the
transport carries a JSON body; it is not a request the app makes.

The remaining endpoints the golden log does not exercise (70 of 161)
were read from `src/api/*.py`; their parameters are the same simple
shapes (`id[]`, `acct`, `q`, `limit`, `duration`, `choices[]`,
`account_ids[]`, …), each documented.

Two payloads stay JSON on purpose, with the reason in the registry's
note (the audit's 5e): `POST/PUT /api/v2/filters`, because
`expires_in: null` clears an expiry and a flat form cannot carry
`keywords_attributes` as objects; and `PUT /admin/reports/:id`,
because `rule_ids: []` has no form encoding (`rule_ids[]=` arrives as
`[""]`, which Rails casts to `[nil]`).

### Entities

Every field read from a payload in the API-consuming modules was
checked against the documented attributes of the entity that carries
it. The two deviations are the two fixed above; everything else matches,
including the nested paths (`summary.pending_requests_count` under the
notification policy, `collection_ids[]` and `rule_ids[]` on a report,
`source[privacy]` on an account).

The `favourites_count` case is worth naming because the docs read
`favorites_count`: the display name is `favourites_count` and the
*anchor* is `favorites_count`, which is the reverse of the severance
event's trick. Babble reads `favourites_count`, which is what
`REST::StatusSerializer` sends.

### Instance configuration

Every key `clientinstance.py` and `profileedit.py` reads is documented
and correctly named: `configuration[statuses][max_characters]`,
`[max_media_attachments]`, `[characters_reserved_per_url]`,
`configuration[polls][*]`, `configuration[media_attachments][*]`,
`configuration[accounts][*]`, `configuration[translation][enabled]`,
`configuration[timelines_access][live_feeds]`,
`configuration[collections][*]`, `api_versions[mastodon]`,
`registrations[oauth]`.

`configuration.registrations[oauth]` (5.0) says whether the server
supports the `prompt=create` sign-up flow. Babble does not read it:
the sign-up link opens the OAuth flow either way, and a server without
the flow answers the plain sign-up page, which the browser shows as it
is.

The `configuration[collections]` defaults are the server's own
constants (`Collection::MAX_ITEMS = 25`,
`NAME_LENGTH_LOCAL_LIMIT = 40`, `DESCRIPTION_LENGTH_LOCAL_LIMIT = 100`),
so Babble's fallbacks match what a server that says nothing enforces.

### Streaming

The event set was established from the server itself, not the docs: every
`event:` literal under `app/` in `mastodon/mastodon` at v5.0.0, plus the
older tags for the ones that have since gone. The server publishes
eleven events:

`update`, `status.update`, `delete`, `notification`, `filters_changed`,
`notifications_merged`, `conversation`, `announcement`,
`announcement.reaction`, `announcement.delete` — and `kill`, which goes
to the *system* channel (`timeline:system:<id>`), where the streaming
service closes the connection instead of forwarding it.

The documented `user` stream lists eight of them
(`update`, `delete`, `notification`, `filters_changed`, `announcement`,
`announcement.reaction`, `announcement.delete`, `status.update`), and the
docs' event table adds `conversation` and `notifications_merged`. Babble's
`streamrouter.ROUTES` covers all ten timeline events, and does **not**
route `kill`: an event that is not in the table is ignored, so the
system-channel kill is dropped.

Four of Babble's routes are for events no Mastodon release publishes:

| Route | Origin |
|---|---|
| `encrypted_message` | real in Mastodon 3.5–4.2 (`app/workers/push_encrypted_message_worker.rb`), removed with the crypto namespace in 4.3. Babble still refreshes the conversations page if such an event arrives. |
| `follow_request` | not a stream event; `follow_request` is a *notification type* (`Notification::PROPERTIES`), delivered by the `notification` event. The route refreshes the notification list, which is what such an event would warrant. |
| `report` | not published by any release. The route refreshes the moderation dashboard, which is what such an event would warrant. |
| `add` / `remove` | not published by any release, in any tag from 3.5.3 to 5.0.0, nor by the streaming service. The route is `None` (decoded, no work), so an event of that name would be ignored. |

None of the four can misbehave: three refresh a page that a real event
of that name would legitimately warrant, and the fourth does nothing.
The `stream events` test holds the table against the documented set, so
a typo in either direction fails.

### Capability gates

All 13 constants in `src/capabilities.py` were checked against the
docs' own `mastodon API version` annotations, and the `api_versions`
number of the release that introduced the feature, read off
`lib/mastodon/version.rb` at that tag:

| Constant | Gate | Introduced | `api_versions` there |
|---|---|---|---|
| `LINK_TIMELINE_API_VERSION` | 2 | 4.3.0 | 2 |
| `NOTIFICATION_POLICY_API_VERSION` | 2 | 4.3.0 | 2 |
| `FILTER_BLUR_API_VERSION` | 5 | 4.4.0 | 5 (docs) / 6 (release) |
| `ENDORSE_API_VERSION` | 6 | 4.4.0 | 6 |
| `ENDORSEMENTS_API_VERSION` | 6 | 4.4.0 | 6 |
| `QUOTES_API_VERSION` | 7 | 4.5.0 | 7 |
| `PROFILE_TABS_API_VERSION` | 8 | 4.6.0 | 8 (docs) / 10 (release) |
| `ANNUAL_REPORT_STATE_API_VERSION` | 8 | 4.6.0 | 8 (docs) / 10 (release) |
| `PROFILE_ALT_TEXT_API_VERSION` | 9 | 4.6.0 | 9 (docs) / 10 (release) |
| `COLLECTIONS_API_VERSION` | 10 | 4.6.0 | 10 |
| `HOME_EXCLUDE_API_VERSION` | 12 | 5.0.0 | 12 |
| `ANNOUNCEMENT_REACTIONS_API_VERSION` | 12 | 5.0.0 | 12 |
| `SIGNUP_PROMPT_API_VERSION` | 12 | 5.0.0 | 12 |

The four marked "docs / release" name the API version the *docs* give
for the feature, which is lower than the release's own number: the
feature was added during that release's development, before the number
was bumped. The gate is the lower of the two, so it opens on the first
release that carries the feature. `announcement.reaction` and
`announcement.delete` are in the table too (3.1.0), routed without a
version gate because an announcement's `reactions_allowed` answers the
question directly.

Every gate is asked through `client.is_supported(min_version,
when_unknown)`. The `version gate call sites` test fails on a
comparison written against `mastodon_api_version()` and on the human
`version` string being parsed, so neither can come back. Two call sites
ask for `when_unknown=True` (`composepost.py` for the quote fields,
`profileactions.py` for the endorse ladder); both state why at the
call site.

### Removals and deprecations up to 5.0

| Removed or deprecated | Babble |
|---|---|
| `Application#vapid_key` (5.0) | not read; the key is in `configuration.vapid.public_key` since 4.3 |
| `/api/v1_alpha` collection routes (5.0) | not used; the v1 collection routes are used |
| `POST /api/v1/accounts` (deprecated 5.0) | not used; the sign-up goes through `prompt=create` |
| old profile-update routes (5.0) | not used; the editor uses `PATCH /api/v1/profile` |
| `/api/v1/media` (deprecated 3.1.3) | not used; the upload is `POST /api/v2/media` |
| `/api/v1/filters` (client-side, deprecated 4.0) | not used; the filters are the v2 ones |
| `GET /api/v1/timelines/direct` (removed 3.0) | not used; conversations come from `/api/v1/conversations` |
| `GET /api/v1/search` (removed) | not used; the search is `GET /api/v2/search` |

The v1 `/api/v2_alpha/notifications` routes (deprecated in 4.3) are not
used either: Babble reads `/api/v1/notifications` and clusters
client-side, which the docs describe as a deliberate choice.

## What changed

| File | Change |
|---|---|
| `src/notificationmodel.py` | `_severance_event()` reads the `event` key (with the old spelling as a fallback); `_severance_count()` sums `followers_count` and `following_count` |
| `src/statusactions.py` | the dead `quoted_status_id` branch and `_resolve_quoted` are gone; `QuoteCard.NOTICES` names the `accepted` state |
| `src/auth.py` | `account_state_message` reads `state` and `state.functional` only |
| `src/test-notifications.py` | three checks for the severed-relationships payload (the `event` key, the count, the older spelling); a failing local check now fails the test (before, only `kit.failures` set the exit code, so these checks could print `FAIL` and still pass) |
| `src/test-status-toggle.py` | `QuoteCard` checks: an accepted quote without its post says "Quoted Post Unavailable" and cannot be pressed; `quoted_status_id` is ignored; a quote with its post opens it. They fail on the old code |
| `src/testkit/golden_scenarios2.py` | the quote scenario builds the server's shape and asserts the card opens the quoted post without a request (it records requests; it is not a regression guard for the notice) |
| `src/testkit/goldenkit.py` | the quote scenario is in `ALLOW_NO_REQUESTS` (it asks for nothing) |
| `src/golden/api-requests.json` | regenerated: the scenario's recorded `GET /api/v1/statuses/55` is gone |
| `Docs/mastodon-compat.md`, `Docs/pt_BR/mastodon-compat.md` | the 5.0 surface, the quote and notification-payload shapes, and the two places the docs are wrong |
| `po/babble.pot`, `po/{de,es,fr,pt_BR}.po` | the new "Quoted Post Unavailable" string, translated in all four catalogues |
| `Docs/mastodon-5-compliance-audit.md` | this report |

## How this was checked

```sh
ruff check src/                    # All checks passed!

XDG_RUNTIME_DIR=$(mktemp -d) dbus-run-session -- \
  mutter --headless --wayland --no-x11 --virtual-monitor 1280x1024 -- \
  meson test -C build 'po check de' 'po check es' 'po check fr' \
                    'po check pt_BR' 'documentation' 'api registry' \
                    'notifications render' 'api golden' 'mastodon 5.0' \
                    'feature gates' 'version gate call sites' \
                    'api boundary' 'stream events' 'module boundary'
# 14/14 OK
```

The full suite (`meson test -C build -j4`) is 192 OK / 2 FAIL: `dialog
toasts` and `dialog behaviour` fail on the palette and preferences
access keys, which are the unrelated work in the tree and fail the same
way with this audit's changes stashed.

The new user-facing string is translated in all four catalogues, and
`po/babble.pot` was regenerated for it (the template also carries the
unrelated drift already in the tree).

