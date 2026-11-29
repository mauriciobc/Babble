#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure how much timeline a Feed Chef cache cap actually holds.

This is a display-free, aggregate-only study tool. It never prints post
text, handles, account ids, access tokens or a discovered snapshot path
(account directories contain account keys). It reads the two post layouts
Babble writes with ``src/privatefiles.read_posts_layout`` and reports only
counts, time spans, rates, cap coverage and byte sizes.

Two modes:

``snapshot``
    Discover Feed Chef post-cache snapshots and Catch Up snapshots under
    ``${XDG_CACHE_HOME:-~/.cache}/babble`` (or take explicit files and
    directories with ``--path``). For each snapshot it reports the number
    of posts, the timestamp span, posts per hour, posts within
    1/3/6/12/24/48/72/168 hours, the span covered by caps of
    40/100/200/500/800/1000 posts, unique authors, boosts, replies, media,
    the file size and the serialized size of the posts versus the source
    state. The Feed Chef cache's six-hour TTL is applied to the
    ``effective persisted`` column; Catch Up's snapshots have no such TTL.

``live``
    Sample public hashtag timelines (or the public timeline) from an
    instance over unauthenticated HTTP, and optionally the home timeline
    when a bearer token is supplied in ``BABBLE_VOLUMETRY_TOKEN``. Pages
    are bounded and paced. The token is never printed, written or included
    in the report. 429, 422 and network errors stop that source cleanly.

Examples::

    python3 bench/feedchef_volumetry.py snapshot
    python3 bench/feedchef_volumetry.py snapshot --json
    python3 bench/feedchef_volumetry.py snapshot --path /tmp/snapshot.json
    python3 bench/feedchef_volumetry.py live --tag gnome --tag art \
        --max-posts 120
    BABBLE_VOLUMETRY_TOKEN=... python3 bench/feedchef_volumetry.py live \
        --scope home --max-posts 200

The study that uses this tool is ``Docs/feed-chef-volumetry.md``.
"""

import argparse
import datetime
import hashlib
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from privatefiles import read_posts_layout  # noqa: E402

WINDOW_HOURS = (1, 3, 6, 12, 24, 48, 72, 168)
CAPS = (40, 100, 200, 500, 800, 1000)

# ``postcache.TTL_SECONDS``. Kept literal so this script can run without
# importing the package (Feed Chef is optional and may be switched off).
FEEDCHEF_TTL_HOURS = 6.0
# Catch Up keeps the three newest snapshots and has no expiry of its own.
CATCHUP_NOTE = 'no ttl (three snapshots kept)'

TOKEN_ENV = 'BABBLE_VOLUMETRY_TOKEN'
USER_AGENT = 'babble-feedchef-volumetry/1 (aggregate metrics)'


# ---------------------------------------------------------------------------
# Small helpers


def parse_time(value):
    """An aware UTC datetime from a Mastodon timestamp, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        moment = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment.astimezone(datetime.timezone.utc)


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def json_bytes(value):
    """The compact UTF-8 size of *value* when JSON-encoded."""
    try:
        text = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    except (TypeError, ValueError):
        return None
    return len(text.encode('utf-8'))


def format_bytes(size):
    if size is None:
        return 'n/a'
    if size < 1024:
        return '%d B' % size
    if size < 1024 * 1024:
        return '%.1f KiB' % (size / 1024.0)
    return '%.2f MiB' % (size / (1024.0 * 1024.0))


def format_hours(hours):
    if hours is None:
        return 'n/a'
    return '%.2f h' % hours


# ---------------------------------------------------------------------------
# Metrics


def post_author_id(post):
    account = post.get('account') if isinstance(post, dict) else None
    if not isinstance(account, dict):
        return None
    value = account.get('id')
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value)
    return text or None


def post_is_boost(post):
    return bool(post.get('reblog')) if isinstance(post, dict) else False


def post_is_reply(post):
    if not isinstance(post, dict):
        return False
    return post.get('in_reply_to_id') is not None


def post_has_media(post):
    if not isinstance(post, dict):
        return False
    return bool(post.get('media_attachments'))


def post_id(post):
    if not isinstance(post, dict):
        return None
    value = post.get('id')
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value)
    return text or None


def timed_posts(posts):
    """``(post, datetime)`` for posts with a parseable created_at."""
    found = []
    for post in posts:
        moment = parse_time(post.get('created_at')
                            if isinstance(post, dict) else None)
        if moment is not None:
            found.append((post, moment))
    found.sort(key=lambda item: item[1], reverse=True)
    return found


def window_counts(items, newest):
    """Posts at or after ``newest - hours``, for every window."""
    counts = {}
    for hours in WINDOW_HOURS:
        cutoff = newest - datetime.timedelta(hours=hours)
        counts['%dh' % hours] = sum(1 for _post, moment in items
                                   if moment >= cutoff)
    return counts


def cap_coverage(items, ttl_hours):
    """How far back the newest N entries reach, and the TTL-bound value.

    The cap is a count, so the counterfactual is the newest N entries by
    ``created_at``. A Feed Chef snapshot is stored in kitchen order, not
    timestamp order; this is therefore an upper bound on the history a
    count cap can carry, not a replay of the exact retained set.
    """
    coverage = []
    for cap in CAPS:
        selected = items[:cap]
        if len(selected) >= 2:
            span = (selected[0][1] - selected[-1][1]).total_seconds() / 3600.0
        elif selected:
            span = 0.0
        else:
            span = None
        effective = span
        if span is not None and ttl_hours is not None:
            effective = min(span, ttl_hours)
        coverage.append({
            'cap': cap,
            'posts': len(selected),
            'cap_reached': len(selected) >= cap,
            'span_hours': None if span is None else round(span, 4),
            'effective_persisted_hours': (
                None if effective is None else round(effective, 4)),
        })
    return coverage


def metrics_for(posts, *, now=None, ttl_hours=None):
    """Aggregate numbers for a list of status dictionaries.

    Every field is a count, a duration or a byte size. Nothing from a
    post's text, author or url is retained in the result.
    """
    now = now or utc_now()
    posts = list(posts or ())
    items = timed_posts(posts)
    missing_time = len(posts) - len(items)
    ids = [post_id(post) for post in posts]
    present_ids = [value for value in ids if value]
    unique_ids = len(set(present_ids))
    authors = set()
    unknown_author = 0
    for post in posts:
        author = post_author_id(post)
        if author is None:
            unknown_author += 1
        else:
            authors.add(author)

    if items:
        newest = items[0][1]
        oldest = items[-1][1]
        span_hours = (newest - oldest).total_seconds() / 3600.0
        rate = len(items) / span_hours if span_hours > 0 else None
        windows = window_counts(items, newest)
        future = sum(
            1 for _post, moment in items
            if moment > now + datetime.timedelta(minutes=5))
        oldest_age = (now - oldest).total_seconds() / 3600.0
        newest_age = (now - newest).total_seconds() / 3600.0
    else:
        newest = oldest = None
        span_hours = None
        rate = None
        windows = {('%dh' % hours): 0 for hours in WINDOW_HOURS}
        future = 0
        oldest_age = newest_age = None

    return {
        'posts': len(posts),
        'timed_posts': len(items),
        'missing_timestamps': missing_time,
        'unique_ids': unique_ids,
        'duplicate_ids': len(present_ids) - unique_ids,
        'unique_authors': len(authors),
        'posts_without_author': unknown_author,
        'boosts': sum(1 for post in posts if post_is_boost(post)),
        'replies': sum(1 for post in posts if post_is_reply(post)),
        'media': sum(1 for post in posts if post_has_media(post)),
        'span_hours': None if span_hours is None else round(span_hours, 4),
        'posts_per_hour': None if rate is None else round(rate, 4),
        'posts_per_day': (None if rate is None else round(rate * 24.0, 2)),
        'within': windows,
        'future_timestamps': future,
        'newest_age_hours': (None if newest_age is None
                             else round(newest_age, 4)),
        'oldest_age_hours': (None if oldest_age is None
                             else round(oldest_age, 4)),
        'caps': cap_coverage(items, ttl_hours),
        'ttl_hours': ttl_hours,
    }


# ---------------------------------------------------------------------------
# Snapshot discovery and loading


def babble_cache_root(explicit=None):
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    base = os.environ.get('XDG_CACHE_HOME')
    if not base:
        base = os.path.join(os.path.expanduser('~'), '.cache')
    return os.path.join(base, 'babble')


def walk_json(directory):
    found = []
    if not os.path.isdir(directory):
        return found
    for current, dirs, names in os.walk(directory):
        dirs.sort()
        for name in sorted(names):
            if name.endswith('.json') and not name.endswith('.tmp'):
                found.append(os.path.join(current, name))
    return found


def snapshot_kind(snapshot):
    if not isinstance(snapshot, dict):
        return None
    if 'fingerprint' in snapshot or 'source' in snapshot:
        return 'feedchef'
    if (snapshot.get('version') == 1 and 'id' in snapshot
            and 'account' in snapshot and 'end_at' in snapshot):
        return 'catchup'
    return None


def load_one(path, wanted='auto'):
    """``(kind, snapshot, file_bytes)`` or ``(None, reason, file_bytes)``.

    A failure reason is a fixed category, never an exception string: an
    OSError message would contain the account-bearing path.
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        return None, 'unreadable', None
    try:
        with open(path, encoding='utf-8') as handle:
            snapshot = read_posts_layout(handle.read())
    except OSError:
        return None, 'unreadable', size
    except (ValueError, TypeError):
        return None, 'not a posts layout', size
    kind = snapshot_kind(snapshot)
    if kind is None:
        return None, 'not a feedchef or catchup snapshot', size
    if wanted != 'auto' and kind != wanted:
        return None, 'kind is %s, not %s' % (kind, wanted), size
    posts = snapshot.get('posts')
    if not isinstance(posts, list):
        return None, 'no posts list', size
    return kind, snapshot, size


def snapshot_record(kind, snapshot, path, size, now):
    posts = [post for post in snapshot.get('posts') or ()
             if isinstance(post, dict)]
    malformed = len(snapshot.get('posts') or ()) - len(posts)
    ttl = FEEDCHEF_TTL_HOURS if kind == 'feedchef' else None
    record = metrics_for(posts, now=now, ttl_hours=ttl)
    record['kind'] = kind
    record['malformed_posts'] = malformed
    record['file_bytes'] = size
    record['posts_json_bytes'] = json_bytes(posts)
    record['source_json_bytes'] = (
        json_bytes(snapshot.get('source'))
        if isinstance(snapshot.get('source'), dict) else None)
    other = {key: value for key, value in snapshot.items()
             if key not in ('posts', 'source')}
    record['metadata_json_bytes'] = json_bytes(other)
    record['meta_count'] = (snapshot.get('count')
                            if isinstance(snapshot.get('count'), int) else None)

    saved_at = snapshot.get('saved_at')
    if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)):
        saved_at = None
    if saved_at is None:
        try:
            saved_at = os.path.getmtime(path)
        except OSError:
            saved_at = None
    if saved_at is not None:
        age = max(0.0, now.timestamp() - float(saved_at)) / 3600.0
        record['snapshot_age_hours'] = round(age, 4)
        if ttl is not None:
            record['ttl_remaining_hours'] = round(max(0.0, ttl - age), 4)
            record['expired'] = age > ttl
        else:
            record['ttl_remaining_hours'] = None
            record['expired'] = None
    else:
        record['snapshot_age_hours'] = None
        record['ttl_remaining_hours'] = None
        record['expired'] = None
    record['path_digest'] = hashlib.sha256(
        os.path.abspath(path).encode('utf-8')).hexdigest()[:12]
    return record


def discover(args):
    """``(records, skipped)`` for the requested paths or XDG cache roots."""
    paths = []
    missing = 0
    explicit = [os.path.abspath(os.path.expanduser(path))
                for path in args.path]
    if explicit:
        for path in explicit:
            if os.path.isdir(path):
                paths.extend(walk_json(path))
            elif os.path.isfile(path):
                paths.append(path)
            else:
                # Do not echo the path: it may carry an account key.
                missing += 1
    else:
        root = babble_cache_root(args.cache_root)
        roots = []
        if args.kind in ('auto', 'feedchef'):
            roots.append(os.path.join(root, 'post-cache'))
        if args.kind in ('auto', 'catchup'):
            roots.append(os.path.join(root, 'catch-up'))
        for directory in roots:
            paths.extend(walk_json(directory))

    # The same file can be given twice or reached by two roots.
    unique = sorted(set(os.path.abspath(path) for path in paths))
    loaded = []
    skipped = [{'reason': 'path not found', 'file_bytes': None}
               for _ in range(missing)]
    for path in unique:
        kind, value, size = load_one(path, args.kind)
        if kind is None:
            skipped.append({'reason': value, 'file_bytes': size})
            continue
        loaded.append((kind, value, path, size))

    # Biggest first, so a study run leads with the snapshot that matters.
    loaded.sort(key=lambda item: (-(item[3] or 0), item[0]))
    if args.limit and args.limit > 0:
        loaded = loaded[:args.limit]

    now = utc_now()
    records = []
    counters = {'feedchef': 0, 'catchup': 0}
    for kind, snapshot, path, size in loaded:
        counters[kind] = counters.get(kind, 0) + 1
        record = snapshot_record(kind, snapshot, path, size, now)
        record['id'] = '%s-%d' % (kind, counters[kind])
        records.append(record)
    return records, skipped


# ---------------------------------------------------------------------------
# Output


def print_record(record):
    print('%s  (%s)' % (record['id'], record['kind']))
    print('  posts: %d  timed: %d  ids: %d  duplicate ids: %d  '
          'malformed: %d  missing time: %d'
          % (record['posts'], record['timed_posts'], record['unique_ids'],
             record['duplicate_ids'], record['malformed_posts'],
             record['missing_timestamps']))
    if record['span_hours'] is None or record['posts_per_hour'] is None:
        print('  span: %s  rate: n/a'
              % format_hours(record['span_hours']))
    else:
        print('  span: %s  rate: %s  (%s/day)'
              % (format_hours(record['span_hours']),
                 ('%.2f posts/h' % record['posts_per_hour']),
                 ('%.1f' % record['posts_per_day'])
                 if record['posts_per_day'] is not None else 'n/a'))
    print('  within: ' + '  '.join(
        '%s=%d' % (name, record['within'][name])
        for name in ('%dh' % hours for hours in WINDOW_HOURS)))
    print('  authors: %d unique  |  boosts: %d  replies: %d  media: %d'
          % (record['unique_authors'], record['boosts'],
             record['replies'], record['media']))
    print('  storage: file %s  |  posts JSON %s  |  source JSON %s  |  '
          'metadata JSON %s'
          % (format_bytes(record['file_bytes']),
             format_bytes(record['posts_json_bytes']),
             format_bytes(record['source_json_bytes']),
             format_bytes(record['metadata_json_bytes'])))
    if record['snapshot_age_hours'] is not None:
        if record['ttl_hours'] is not None:
            state = ('expired' if record['expired'] else 'fresh')
            print('  snapshot: saved %s ago, TTL %s, %s left (%s)'
                  % (format_hours(record['snapshot_age_hours']),
                     format_hours(record['ttl_hours']),
                     format_hours(record['ttl_remaining_hours']), state))
        else:
            print('  snapshot: saved %s ago; %s'
                  % (format_hours(record['snapshot_age_hours']),
                     CATCHUP_NOTE))
    print('  cap   posts   span      effective persisted')
    for entry in record['caps']:
        print('  %4d  %5d  %8s  %8s'
              % (entry['cap'], entry['posts'],
                 format_hours(entry['span_hours']),
                 format_hours(entry['effective_persisted_hours'])))
    if record['future_timestamps']:
        print('  warning: %d future-dated posts' % record['future_timestamps'])
    if record['meta_count'] is not None and record['meta_count'] != record['posts']:
        print('  note: metadata count %d, parsed posts %d'
              % (record['meta_count'], record['posts']))
    print()


def snapshot_output(records, skipped, args):
    if args.json:
        print(json.dumps({
            'mode': 'snapshot',
            'generated_at': utc_now().isoformat().replace('+00:00', 'Z'),
            'feedchef_ttl_hours': FEEDCHEF_TTL_HOURS,
            'snapshots': records,
            'skipped': skipped,
        }, ensure_ascii=False, indent=2))
        return
    if not records:
        print('no snapshots found')
    else:
        for record in records:
            print_record(record)
        print('summary: %d snapshot(s), %d post(s)'
              % (len(records), sum(record['posts'] for record in records)))
    if skipped:
        reasons = {}
        for entry in skipped:
            reason = entry['reason']
            reasons[reason] = reasons.get(reason, 0) + 1
        print('skipped: %d file(s) (%s)'
              % (len(skipped), ', '.join(
                  '%s: %d' % (reason, count)
                  for reason, count in sorted(reasons.items()))))
    if args.path:
        print('note: --path labels are ordinals; paths are never printed')


# ---------------------------------------------------------------------------
# Live HTTP


class LiveError(Exception):
    """One source stopped; the message is safe to print."""

    def __init__(self, reason, status=None, retry_after=None):
        super().__init__(reason)
        self.reason = reason
        self.status = status
        self.retry_after = retry_after


def validate_instance(value):
    parsed = urllib.parse.urlsplit(value.strip())
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise LiveError('instance must be an http(s) URL')
    if parsed.username or parsed.password:
        raise LiveError('instance URL must not contain credentials')
    return '%s://%s' % (parsed.scheme, parsed.netloc)


def normalize_tags(values):
    tags = []
    for value in values:
        for part in value.split(','):
            tag = part.strip().lstrip('#').strip()
            if tag and tag not in tags:
                tags.append(tag)
    return tags


def build_url(instance, scope, tag, max_id, page_size):
    if scope == 'tag':
        path = '/api/v1/timelines/tag/%s' % urllib.parse.quote(tag, safe='')
    elif scope == 'home':
        path = '/api/v1/timelines/home'
    else:
        path = '/api/v1/timelines/public'
    query = {'limit': str(page_size)}
    if max_id:
        query['max_id'] = str(max_id)
    return '%s%s?%s' % (instance, path, urllib.parse.urlencode(query))


def fetch_page(instance, scope, tag, max_id, page_size, token, timeout):
    """One request. Returns ``(statuses, bytes, headers)`` or raises."""
    url = build_url(instance, scope, tag, max_id, page_size)
    headers = {'Accept': 'application/json', 'User-Agent': USER_AGENT}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            charset = response.headers.get_content_charset() or 'utf-8'
            try:
                data = json.loads(body.decode(charset))
            except (UnicodeDecodeError, ValueError):
                raise LiveError('invalid JSON response') from None
            if not isinstance(data, list):
                raise LiveError('response is not a status list')
            return data, len(body), response.headers
    except urllib.error.HTTPError as error:
        retry_after = error.headers.get('Retry-After') if error.headers else None
        if error.code == 429:
            reason = 'rate limited'
        elif error.code in (401, 403):
            reason = 'authentication required'
        elif error.code == 422:
            reason = 'unprocessable (authentication may be required)'
        else:
            reason = 'HTTP %d' % error.code
        raise LiveError(reason, status=error.code,
                        retry_after=retry_after) from None
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError):
        raise LiveError('network error') from None


def retry_after_seconds(value):
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


def sample_source(instance, scope, tag, args, token):
    """Page one source until a bound, the end, or a clean stop."""
    collected = []
    seen = set()
    requests_made = 0
    pages = 0
    bytes_read = 0
    max_id = None
    rate_remaining = None
    error = None
    stop = 'bound reached'
    while pages < args.max_pages and len(collected) < args.max_posts:
        if requests_made and args.pause:
            time.sleep(args.pause)
        requests_made += 1
        try:
            page, size, headers = fetch_page(
                instance, scope, tag, max_id, args.page_size, token,
                args.timeout)
        except LiveError as failure:
            if failure.status == 429:
                wait = retry_after_seconds(failure.retry_after)
                if wait is not None and wait <= args.max_retry_after:
                    time.sleep(wait)
                    requests_made += 1
                    try:
                        page, size, headers = fetch_page(
                            instance, scope, tag, max_id, args.page_size,
                            token, args.timeout)
                    except LiveError as second:
                        error = second
                        break
                else:
                    error = failure
                    break
            else:
                error = failure
                break
        pages += 1
        bytes_read += size
        remaining = headers.get('X-RateLimit-Remaining')
        if remaining is not None:
            try:
                value = int(remaining)
            except (TypeError, ValueError):
                value = None
            if value is not None:
                rate_remaining = (value if rate_remaining is None
                                  else min(rate_remaining, value))
        if not page:
            stop = 'end of timeline'
            break
        new = 0
        for status in page:
            if not isinstance(status, dict):
                continue
            status_id = post_id(status)
            if status_id is not None and status_id in seen:
                continue
            if status_id is not None:
                seen.add(status_id)
            collected.append(status)
            new += 1
            if len(collected) >= args.max_posts:
                stop = 'post bound'
                break
        if new == 0:
            stop = 'no new posts'
            break
        max_id = post_id(page[-1])
        if max_id is None:
            stop = 'no cursor'
            break
        if len(page) < args.page_size:
            # Mastodon may filter a page, but a short page is also the
            # normal end of a timeline; stop rather than guess.
            stop = 'short page'
            break
    else:
        if len(collected) >= args.max_posts:
            stop = 'post bound'
        elif pages >= args.max_pages:
            stop = 'page bound'

    record = metrics_for(collected, now=utc_now(), ttl_hours=None)
    record.update({
        'kind': 'live',
        'scope': scope,
        'tag': tag,
        'instance': urllib.parse.urlsplit(instance).netloc,
        'requests': requests_made,
        'pages': pages,
        'response_bytes': bytes_read,
        'posts_json_bytes': json_bytes(collected),
        'rate_limit_remaining': rate_remaining,
        'stopped': error.reason if error else stop,
        'status': error.status if error else None,
        'partial': error is not None and bool(collected),
    })
    return record


# ---------------------------------------------------------------------------
# CLI


def nonnegative_int(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            '%r is not an integer' % value) from None
    if number < 0:
        raise argparse.ArgumentTypeError('must not be negative')
    return number


def positive_int(value):
    number = nonnegative_int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('must be at least 1')
    return number


def nonnegative_float(value):
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            '%r is not a number' % value) from None
    if number < 0:
        raise argparse.ArgumentTypeError('must not be negative')
    return number


def build_parser():
    parser = argparse.ArgumentParser(
        prog='feedchef_volumetry.py',
        description='Aggregate-only Feed Chef cache volumetry.')
    sub = parser.add_subparsers(dest='mode', required=True)

    snap = sub.add_parser(
        'snapshot',
        help='measure Feed Chef post-cache and Catch Up snapshots')
    snap.add_argument('--path', action='append', default=[],
                      help='a snapshot file or directory (repeatable; '
                           'disables cache discovery)')
    snap.add_argument('--kind', choices=('auto', 'feedchef', 'catchup'),
                      default='auto', help='only this snapshot kind')
    snap.add_argument('--cache-root', default=None,
                      help='the babble cache directory (default: XDG cache)')
    snap.add_argument('--limit', type=nonnegative_int, default=0,
                      help='at most this many snapshots (0 means all)')
    snap.add_argument('--json', action='store_true',
                      help='print one JSON object instead of a report')

    live = sub.add_parser(
        'live',
        help='sample an instance timeline over HTTP')
    live.add_argument('--instance', default='https://mastodon.social',
                      help='instance base URL')
    live.add_argument('--scope', choices=('tag', 'home', 'public'),
                      default='tag', help='tag timelines, home, or public')
    live.add_argument('--tag', action='append', default=[],
                      help='hashtag to sample (repeatable, comma separated)')
    live.add_argument('--max-posts', type=positive_int, default=200,
                      help='posts per source (default: 200)')
    live.add_argument('--max-pages', type=positive_int, default=10,
                      help='page bound per source (default: 10)')
    live.add_argument('--page-size', type=positive_int, default=40,
                      help='Mastodon limit per page (default and max: 40)')
    live.add_argument('--pause', type=nonnegative_float, default=1.0,
                      help='seconds between requests (default: 1)')
    live.add_argument('--timeout', type=nonnegative_float, default=20.0,
                      help='HTTP timeout in seconds (default: 20)')
    live.add_argument('--max-retry-after', type=nonnegative_float,
                      default=30.0,
                      help='longest 429 Retry-After to wait (default: 30)')
    live.add_argument('--json', action='store_true',
                      help='print one JSON object instead of a report')
    return parser


def run_snapshot(args):
    records, skipped = discover(args)
    snapshot_output(records, skipped, args)
    return 0 if records else 1


def live_output(records, errors, args):
    if args.json:
        print(json.dumps({
            'mode': 'live',
            'generated_at': utc_now().isoformat().replace('+00:00', 'Z'),
            'sources': records,
            'errors': errors,
        }, ensure_ascii=False, indent=2))
        return
    for record in records:
        label = record['tag'] if record['scope'] == 'tag' else record['scope']
        print('live %s  (%s)' % (label, record['instance']))
        print('  posts: %d  timed: %d  ids: %d  duplicate ids: %d'
              % (record['posts'], record['timed_posts'],
                 record['unique_ids'], record['duplicate_ids']))
        if record['span_hours'] is None or record['posts_per_hour'] is None:
            print('  span: %s  rate: n/a'
                  % format_hours(record['span_hours']))
        else:
            print('  span: %s  rate: %s  (%s/day)'
                  % (format_hours(record['span_hours']),
                     ('%.2f posts/h' % record['posts_per_hour']),
                     ('%.1f' % record['posts_per_day'])
                     if record['posts_per_day'] is not None else 'n/a'))
        print('  within: ' + '  '.join(
            '%s=%d' % (name, record['within'][name])
            for name in ('%dh' % hours for hours in WINDOW_HOURS)))
        print('  authors: %d unique  |  boosts: %d  replies: %d  media: %d'
              % (record['unique_authors'], record['boosts'],
                 record['replies'], record['media']))
        print('  storage: posts JSON %s  |  responses %s'
              % (format_bytes(record['posts_json_bytes']),
                 format_bytes(record['response_bytes'])))
        print('  requests: %d  pages: %d  rate remaining: %s  stop: %s'
              % (record['requests'], record['pages'],
                 ('unknown' if record['rate_limit_remaining'] is None
                  else record['rate_limit_remaining']),
                 record['stopped']))
        print('  cap   posts   span      effective persisted')
        for entry in record['caps']:
            print('  %4d  %5d  %8s  %8s'
                  % (entry['cap'], entry['posts'],
                     format_hours(entry['span_hours']),
                     format_hours(entry['effective_persisted_hours'])))
        if record['partial']:
            print('  note: partial sample; the stop reason is above')
        print()
    if errors:
        print('errors: %d source(s) stopped' % len(errors))
        for error in errors:
            print('  %s: %s' % (error['label'], error['reason']))
    print('summary: %d source(s), %d post(s), %d request(s)'
          % (len(records), sum(record['posts'] for record in records),
             sum(record['requests'] for record in records)))


def run_live(args):
    instance = validate_instance(args.instance)
    tags = normalize_tags(args.tag)
    if args.scope == 'tag' and not tags:
        print('error: --scope tag needs at least one --tag')
        return 2
    if args.page_size > 40:
        print('error: --page-size cannot exceed 40')
        return 2
    token = None
    if args.scope == 'home':
        token = os.environ.get(TOKEN_ENV)
        if not token:
            print('error: --scope home needs %s in the environment' % TOKEN_ENV)
            return 2
        if not token.strip():
            print('error: %s is empty' % TOKEN_ENV)
            return 2
        token = token.strip()
    sources = tags if args.scope == 'tag' else [None]
    records = []
    errors = []
    for tag in sources:
        label = tag if tag else args.scope
        record = sample_source(instance, args.scope, tag, args, token)
        records.append(record)
        if record['status'] is not None and not record['posts']:
            errors.append({
                'label': label,
                'reason': record['stopped'],
                'status': record['status'],
            })
        elif record['status'] is not None:
            errors.append({
                'label': label,
                'reason': '%s after %d post(s)' % (record['stopped'],
                                                   record['posts']),
                'status': record['status'],
            })
    live_output(records, errors, args)
    return 0 if any(record['posts'] for record in records) else 1


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.mode == 'snapshot':
            return run_snapshot(args)
        return run_live(args)
    except KeyboardInterrupt:
        print('\ninterrupted', file=sys.stderr)
        return 130
    except BrokenPipeError:
        # A pipe closed early (``| head``): stop quietly.
        return 0
    except LiveError as error:
        print('error: %s' % error.reason, file=sys.stderr)
        return 2
    except Exception as error:  # noqa: BLE001 - no traceback by default
        # Never print a traceback or an exception message: either can
        # contain a path, an account key or a request URL. The type is
        # enough to diagnose a bug in this tool.
        print('error: %s (rerun with a debugger for details)'
              % type(error).__name__, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
