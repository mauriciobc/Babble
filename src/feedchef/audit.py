# SPDX-License-Identifier: GPL-3.0-or-later
"""The audit record of a Feed Chef cook (no widgets, no GTK).

The engine only *observes* through this module: every hook takes a recorder,
the default ``NullAudit`` does nothing, and no selection code ever reads from
it. Facts are captured where they are already known (origin in
``pantry.merge_pantry``, rule results in ``contract.violations``, score factors in the
kitchen modifiers), and each removed post has exactly one reason, from the
closed set below. A record holds every input a cook needs, so a replay
(``bench/feedchef_audit.py replay``) can reproduce the selection, the order and
the scores exactly.

Schema 2, stored under the ``audit`` key of a decision log. The visible text
of each post is *not* in it: it goes to a private sidecar
(``<log>.text.json``, mode 0600) that is never exported.

A recomposition (``stages.recompose``) adds the top-level ``recomposition``
object and a ``cache`` origin; both are additive, so the schema stays 2.
``ENGINE_REV`` is 17: the relevance vectors are expanded by fuzzy matching
when the recipe enables it (6), reach judges degrees from the follow graph
instead of only the first one (7), the bundled OpenWordnet-PT synonym
database makes the synonym half of that expansion actually present (8),
the freshness fallback is decided from the real scores (9), similarity
selection ranks by the cook's modified scores instead of raw engagement
(10), the heat cut reads the unprotected posts of a recomposition (11),
the additive connection bonus and the freshness floor moved out of the
recipe order and the page-wide fallback (12), the heat step-down counts
protected posts toward the page minimum and a server-trending tag needs
one real author (13), the score is
``(ln(1+b+bonus)+0.5)·F·min(T·sent, 2.386)`` with a hyperbolic fade, a
trending cap of 2 and the bonus inside the log (14), the heat cut is a
clamped count, the Popular badge reads scores above 0, and the pantry
keeps one wrapper per content id (15), fuzzy relevance matches a whole
word by trigram Jaccard instead of a bag of character trigrams, counting
a focus as matched only at relevance 0.05 or more (16), and grouping
starts at two posts with ``k = clamp((n + 5) // 10, 1, 5)``, the
round-robin continuing past one share per group until four posts stay
when the page has them (17).
Each can rank differently, and a record of another revision is refused by
the audit tools rather than replayed under new math.
"""

from __future__ import annotations

import functools
import hashlib
import logging
import re
from datetime import datetime
from typing import Any

from . import auditbuild, contract
# The record's constants and small functions live in a leaf module both
# this one and ``auditbuild`` import; they are re-exported for callers.
from .auditconst import (ENGINE_REV, SCHEMA, TEXT_CAP,  # noqa: F401
                         recipe_hash, stage_of, text_digest)
from .recipe import FeedRecipe
from .textutil import content_of

log = logging.getLogger('babble.feedchef')

# The outcomes of a page that finished: 'ok' (shown as a page of the cook),
# 'peek' (cooked by Smart New Posts, not shown) and 'shown' (a peek whose
# new posts were inserted at the top). Anything else (failed, cancelled)
# has nothing to judge.
FINISHED = ('ok', 'peek', 'shown')
# What counts as a page of the cook in the Kitchen Report and the caps.
SHOWN = ('ok', 'shown')

PANTRY_REASONS = ('pantry_excluded_tag', 'pantry_missing_included_tag',
                  'pantry_duplicate_content')
# Revision 3 added cluster_cap and instance_cap. Revision 5 added the page's
# freshness fallback (``fresh_fallback``) and the optimizer's ``variant``.
FIXED_REASONS = frozenset(PANTRY_REASONS + (
    'reach_not_followed', 'viewer_hide', 'heat_cut', 'author_cap',
    'cluster_cap', 'instance_cap'))
_RANK = {'focus': 0, 'hashtag': 1, 'scope': 2, 'cache': 3}
_NO_FOLLOW = {'status': 'none', 'count': 0, 'fingerprint': ''}


def is_reason(reason: str) -> bool:
    """Whether *reason* is in the closed set of removal reasons."""
    if reason in FIXED_REASONS:
        return True
    kind, _sep, promise = reason.partition(':')
    if kind == 'diet':
        return promise in contract.DIET_IDS
    return kind == 'guard' and (promise in contract.PROMISE_IDS
                                or promise in contract.LIST_IDS)


_URL_QUERY = re.compile(r'(https?://[^\s?#]*)[?#]\S*')
# A quoted value: double or single quotes, a backslash escaping inside, and
# the whole thing optionally itself escaped (a JSON string inside a string).
_DQ = r'\\?"(?:[^"\\]|\\.)*"'
_SQ = r"\\?'(?:[^'\\]|\\.)*'"
_QUOTED = _DQ + '|' + _SQ
# A credential header: the key may be quoted. A quoted value is consumed
# whole only when it is a complete scalar (followed by a delimiter or the
# end of the line); otherwise — a Digest challenge whose own parameters are
# quoted, or any free text — the whole value is consumed to the end of the
# line, because the credential can sit anywhere in it.
_AUTH = re.compile(
    r'''(?i)\b(authorization)\b(\\?["']?)\s*[=:]\s*'''
    r'(?:' + _DQ + r'''(?=\s*[,}\]]|$)|''' + _SQ
    + r'''(?=\s*[,}\]]|$)|[^\r\n]*)''')
# A secret's key may be quoted, and a quoted value is consumed whole.
_SECRET = re.compile(
    r'''(?i)\b(access_token|refresh_token|token|client_secret|password)\b'''
    r'''(\\?["']?)\s*[=:]\s*(?:''' + _QUOTED + r'|[^\s&;,}]+)')
_BEARER = re.compile(r'(?i)\bbearer\s+\S+')


def _hidden(match):
    """The key, its closing quote kept, then the hidden value."""
    key, quote = match.group(1), match.group(2)
    if quote:
        return '%s%s:%s…%s' % (key, quote, quote, quote)
    return key + '=…'


def redact(text: str, limit: int = 300) -> str:
    """*text* without what must not reach a log that may be shared: a
    URL's query string and fragment, the value of a token or secret
    (however it is quoted, a JSON string included), and the whole value
    of an ``Authorization`` header — Basic, Bearer or Digest, whose
    credential can sit anywhere in it."""
    text = _URL_QUERY.sub(r'\1', str(text or ''))
    text = _AUTH.sub(_hidden, text)
    text = _BEARER.sub('bearer …', text)
    return _SECRET.sub(_hidden, text)[:limit]


def _rank_of(label: str) -> int:
    """How strong an origin is for ``origin``/``also_in`` (lower first).

    ``cache`` ranks after ``scope``: a retained candidate that a delta did
    not touch is *from the cache*, never a newly fetched scope post. An
    origin a future caller adds still sorts, after the known four."""
    return _RANK.get(str(label).partition(':')[0], len(_RANK))


def origin_labels(values) -> list[str]:
    """The deduplicated origin labels of one candidate, strongest first.

    A ``CandidatePool`` origin is a plain ``scope``, ``hashtag``,
    ``focus`` or ``cache``, happily with a ``:name`` suffix (the pantry
    already names a hashtag ``hashtag:gnome`` and a focus
    ``focus:coffee``). Ordering is the audit's own: focus, hashtag,
    scope, then cache."""
    if values is None:
        return []
    if isinstance(values, str):
        values = (values,)
    labels: list[str] = []
    for value in values:
        label = str(value or '').strip()
        if label and label not in labels:
            labels.append(label)
    labels.sort(key=_rank_of)
    return labels


def _removed(before, after) -> list[str]:
    kept = {id(item) for item in after}
    return [str(item.get('id') or '') for item in before if id(item) not in kept]


def sidecar_path(log_path: str) -> str:
    """The text sidecar of a log: ``session_X.json`` -> ``session_X.text.json``."""
    return log_path[:-len('.json')] + '.text.json'


class PantryTrace:
    """Where each post came from and why the pantry dropped it, filled by
    ``pantry.merge_pantry`` (an out-map: it is never read back there).

    The engine fills ``tag_of`` (per-tag fetch results) and ``focus_of``
    (More Like This), because only it knows which hashtag a post came
    from; status dicts are never mutated."""

    def __init__(self):
        self.tag_of: dict[str, list[str]] = {}
        self.focus_of: dict[str, list[str]] = {}
        self.labels: dict[str, list[str]] = {}
        self.winner: dict[str, str] = {}
        self.removed: dict[str, str] = {}
        self.duplicates = 0
        self.no_id = 0
        # Per More Like This term, the posts its search gave, in order.
        self.focus_seq: dict[str, list[dict]] = {}

    def _labels(self, bucket: str, sid: str) -> list[str]:
        if bucket in ('scope', 'cache'):
            return [bucket]
        found = (self.focus_of if bucket == 'focus' else self.tag_of
                 ).get(sid) or ['?']
        prefix = 'focus:' if bucket == 'focus' else 'hashtag:'
        return [prefix + name for name in found]

    def appear(self, bucket: str, sid: str) -> None:
        seen = self.labels.setdefault(sid, [])
        for label in self._labels(bucket, sid):
            if label not in seen:
                seen.append(label)

    def drop(self, bucket: str, sid: str, reason: str) -> None:
        self.appear(bucket, sid)
        self.removed.setdefault(sid, reason)

    def keep(self, bucket: str, sid: str) -> None:
        self.appear(bucket, sid)
        self.winner.setdefault(sid, self._labels(bucket, sid)[0])

    def duplicate(self, bucket: str, sid: str) -> None:
        self.appear(bucket, sid)
        self.duplicates += 1

    def sources(self, sid: str) -> tuple[str, list[str]]:
        """(origin, also_in): the label that got the post into the pantry
        (or, for a dropped one, the first it appeared in), then the
        others in a fixed order."""
        labels = sorted(self.labels.get(sid, ['scope']), key=_rank_of)
        origin = self.winner.get(sid) or labels[0]
        return origin, [label for label in labels if label != origin]

    def relabel(self, origins) -> None:
        """Replace this trace's labels with a candidate pool's origins.

        A recomposition ranks a union that was fetched by several earlier
        requests, so the pantry's single "everything is scope" label is
        wrong for it. *origins* maps a wrapper status id to its
        ``CandidatePool`` origins; the strongest one wins the ``origin``
        and the rest become ``also_in``. Removal reasons are untouched."""
        for raw_sid, values in (origins or {}).items():
            sid = str(raw_sid or '')
            if not sid:
                continue
            labels = origin_labels(values)
            if not labels:
                continue
            self.labels[sid] = labels
            self.winner[sid] = labels[0]


class NullAudit:
    """The recorder of a cook nobody audits: every hook does nothing."""

    enabled = False
    trace = None

    def __getattr__(self, name):
        return _nothing


def _nothing(*_args, **_kwargs):
    return None


NULL = NullAudit()


class Recorder:
    """Collects one page's audit as the stages run; ``build()`` makes the
    record. All of it runs on the engine worker."""

    enabled = True

    def __init__(self, recipe: FeedRecipe, *, account_key: str = '',
                 self_id: str = '', cook_id: str = '', page_index: int = 0,
                 hop: int = 0, cursor_in: str | None = None, count: int = 0,
                 app_version: str = 'dev', session_id: str = '',
                 variant: dict | None = None):
        self.recipe = recipe
        # The cook of the A/B optimizer (feedchef.optimizer): which variant
        # this page cooked, with the seed that chose it. Observed only.
        self.variant = dict(variant) if variant else None
        # A "Connections" modifier ran with no follow list: its bonus was
        # not applied (a fallback, not a failure).
        self.connection_fallback_flag = False
        # Soft failures of this page, by kind id only ('hashtag',
        # 'more_like_this', 'trends'): a source that failed must not
        # leave a page that looks complete, so the Kitchen Report
        # names them. Kinds, never exception text (which can quote a
        # URL): the record is built to be shareable with a bug report.
        self.soft_failures: list[str] = []
        self.identity = {
            'session_id': session_id, 'cook_id': cook_id,
            'page_index': page_index, 'hop': hop, 'cursor_in': cursor_in,
            'cursor_out': None}
        self.account_key = account_key
        self.self_id = str(self_id or '')
        self.app_version = app_version or 'dev'
        self.count = count
        self.trace = PantryTrace()
        self.now: datetime | None = None
        self.native = False
        self.raw: list[dict] = []
        self.merged: list[dict] = []
        self.diet: dict[str, str] = {}
        self.follow_info = dict(_NO_FOLLOW)
        self.follow_ids: set[str] | None = None
        # account id -> degree of the follow graph (None: degree one only)
        self.degrees: dict[str, int] | None = None
        self.reach_dropped: set[str] = set()
        self.hidden: set[str] = set()
        self.viewer: dict[str, str] | None = None
        self.sources: dict = {'scope': [], 'hashtag': {}, 'focus': {}}
        self.cancelled_flag = False
        self.peek = False
        self.broken = ''
        self.trends: dict[str, Any] = {'tags': {}, 'status_ids': []}
        self.tag_heat: dict[str, float] = {}
        self.factors: dict[str, dict[str, float]] = {}
        self.kitchen_removed: dict[str, str] = {}
        self.guard_broken: dict[str, list[str]] = {}
        self.judged: dict[str, Any] = {}
        self.counts_in: dict[str, int] = {}
        self.counts_out: dict[str, int] = {}
        self.instances_in: dict[str, int] = {}
        self.instances_out: dict[str, int] = {}
        # The time window's fetch so far (an emission of a windowed
        # recipe): the facts the fetch reports (feedchef.window).
        self.window: dict[str, Any] | None = None
        # Revision 3: the freshness floor, the relevance to the focus and
        # the similarity grouping of the page (None: it did not run).
        self.floored: set[str] = set()
        self.trend_lifted: set[str] = set()
        self.relevance_of: dict[str, float] | None = None
        self.grouping = None
        self.word_cache = None
        self.unmatched = False
        # The heat cuts (one row per heat modifier: the step asked for and
        # the one used) and the Hot badge of the page.
        self.heat_rows: list[dict] = []
        self.fire_ids: set[str] | None = None
        self.ordered: list[str] | None = None
        self.score_map: dict[str, float] = {}
        self.error = ''
        self.sidecar: dict[str, dict] = {}

    # -- hooks, in the order the engine calls them ------------------------

    def clock(self, now: datetime, native: bool = False) -> None:
        self.now = now
        self.native = native

    @staticmethod
    def _slot(status):
        """A post in a source's list: its id, or for a post with no id
        the tags it carries (a replay needs them to count it the same)."""
        sid = str(status.get('id') or '')
        if sid:
            return sid
        return {'tags': [str((tag or {}).get('name') or '')
                         for tag in content_of(status).get('tags') or []]}

    def fetched(self, mlt, tags, scope) -> None:
        self.raw = [*mlt, *tags, *scope]
        self.sources['scope'] = [self._slot(s) for s in scope]
        self.sources['focus'] = {
            term: [self._slot(s) for s in found]
            for term, found in self.trace.focus_seq.items()}

    def hashtag_fetched(self, tag: str, posts) -> None:
        self.sources['hashtag'][tag] = [self._slot(s) for s in posts]
        for status in posts:
            self.trace.tag_of.setdefault(
                str(status.get('id') or ''), []).append(tag)

    def pantry(self, items) -> None:
        self.merged = list(items)

    def recomposition_inputs(self, statuses, origins) -> None:
        """Record a recomposition's combined input, not a fake page fetch.

        *raw* is every candidate in the order the kitchen received; the
        ``sources`` section groups that same input by each post's
        strongest origin (``scope``/``hashtag``/``focus`` and the new
        ``cache`` list), so no retained post is labelled as freshly
        fetched scope. *origins* maps a wrapper id to its
        ``CandidatePool`` origins. The delta counts live in
        ``recomposition.delta``; this hook replaces the union-as-scope
        sources ``preset_pantry`` had to build to run the pantry."""
        self.raw = list(statuses)
        self.sources = {'scope': [], 'hashtag': {}, 'focus': {}, 'cache': []}
        for status in statuses:
            sid = str(status.get('id') or '')
            labels = origin_labels((origins or {}).get(sid) or ('scope',))
            origin = labels[0] if labels else 'scope'
            slot = self._slot(status)
            kind, _sep, name = origin.partition(':')
            if kind == 'scope':
                self.sources['scope'].append(slot)
            elif kind in ('hashtag', 'focus'):
                self.sources[kind].setdefault(name or kind, []).append(slot)
            elif kind == 'cache':
                self.sources['cache'].append(slot)
            else:
                # An origin this revision does not know: keep it in the
                # scope list rather than inventing a source shape.
                self.sources['scope'].append(slot)

    def counts(self, counts, instances=None) -> None:
        self.counts_in = dict(counts or {})
        self.instances_in = dict(instances or {})

    def follow_state(self, snapshot, *, error: bool = False,
                     needed: bool = True, wanted: int = 1) -> None:
        if not needed:
            self.follow_info = dict(_NO_FOLLOW)
            return
        ids = None if snapshot is None else snapshot.following_ids
        if error or ids is None:
            self.follow_info = {**_NO_FOLLOW, 'status': 'error'}
            return
        self.follow_ids = set(ids)
        self.degrees = (dict(snapshot.degrees)
                        if getattr(snapshot, 'degrees', None) else None)
        digest = hashlib.sha256(
            '\n'.join(sorted(ids)).encode('utf-8')).hexdigest()
        self.follow_info = {
            'status': 'stale' if snapshot.stale else 'fresh',
            'count': len(ids), 'fingerprint': digest[:16]}
        # The page judged a graph short of what the recipe asked: a sampled
        # one (truncated), or a shallower one than its depth (the deeper
        # walk had not landed). Absent when the graph was whole.
        if wanted > 1 and (
                getattr(snapshot, 'truncated', False)
                or getattr(snapshot, 'depth', wanted) < wanted):
            self.follow_info['partial'] = True

    def diet_decisions(self, decisions) -> None:
        self.diet = {d.post_id: d.reason for d in decisions
                     if d.verdict != 'PASSED'}

    def reach_removed(self, before, after) -> None:
        self.reach_dropped = set(_removed(before, after))

    def viewer_checked(self, hidden, shown) -> None:
        """The viewer's own filter was asked about these posts."""
        self.hidden = set(hidden)
        self.viewer = {**dict.fromkeys(shown, 'shown'),
                       **dict.fromkeys(hidden, 'hidden')}

    def trends_seen(self, server) -> None:
        wanted = {str(content_of(s).get('id') or s.get('id') or '')
                  for s in self.merged}
        self.trends = {
            'tags': dict(server.trending_hashtags),
            'status_ids': sorted(set(server.trending_status_ids) & wanted)}

    def judged_scores(self, judge, statuses) -> None:
        for status in statuses:
            found = judge.peek(status)
            if found is not judge.MISSING:
                self.judged[str(status.get('id') or '')] = found

    def heat_map(self, tag_heat) -> None:
        self.tag_heat = dict(tag_heat)

    def factor(self, sid: str, kind: str, value: float) -> None:
        row = self.factors.setdefault(sid, {})
        row[kind] = row[kind] * value if kind in row and kind != 'base' \
            else value

    def connection_fallback(self) -> None:
        """A "Connections" modifier ran while the follow list was not
        loaded: its flat bonus was not applied (the cook goes on)."""
        self.connection_fallback_flag = True

    def soft_failure(self, kind: str) -> None:
        """One soft failure of this page, by kind ('hashtag',
        'more_like_this', 'trends'): the cook goes on without that
        source, and the record says so once per kind."""
        if kind not in self.soft_failures:
            self.soft_failures.append(kind)

    def fresh_floor(self, sid: str) -> None:
        """The freshness factor of this post was raised to the floor."""
        self.floored.add(sid)

    def trend_lift(self, sid: str) -> None:
        """A zero-engagement post was raised to the scoring floor so a hot
        tag/server trend could rank it (the pre-multiplication lift)."""
        self.trend_lifted.add(sid)

    def relevance(self, scores, keywords, weights) -> None:
        """The relevance of each post to the focus (the cosine of its
        TF-IDF vector with the reference vector of the recipe's keywords
        and weights, which the recipe snapshot holds)."""
        self.relevance_of = dict(scores)

    def focus_unmatched(self) -> None:
        """No post of the page had any relevance to the focus: the page was
        ordered as the recipe says, not by relevance."""
        self.unmatched = True

    def words(self, cache) -> None:
        """The cook's cache of the words of the posts, which ``_facts``
        reads the focus text from instead of parsing every post again."""
        self.word_cache = cache

    def cluster(self, outcome) -> None:
        """The similarity grouping of the page (a ``cluster.ClusterRun``)."""
        self.grouping = outcome

    def heat_steps(self, rows) -> None:
        """What each "Hide the Least Engaging" modifier asked for, the
        step the page shows (the one asked, since revision 15), and
        whether the page floor trimmed the count."""
        self.heat_rows = [dict(row) for row in rows]

    def fire(self, info) -> None:
        """The posts of the page that beat the page's 90th percentile."""
        self.fire_ids = set(info['ids'])

    def kitchen_cut(self, reason: str, before, after) -> None:
        for sid in _removed(before, after):
            self.kitchen_removed.setdefault(sid, reason)

    def guard_verdict(self, sid: str, broken) -> None:
        self.guard_broken[sid] = list(broken)

    def finish(self, ordered, score_map, counts_out, cursor_out,
               instances_out=None) -> None:
        self.ordered = [str(s.get('id') or '') for s in ordered]
        self.score_map = dict(score_map)
        self.counts_out = dict(counts_out or {})
        self.instances_out = dict(instances_out or {})
        self.identity['cursor_out'] = cursor_out

    def peeked(self) -> None:
        """This page is a peek of Smart New Posts, not a page shown."""
        self.peek = True

    def failed(self, message: str) -> None:
        self.error = redact(message)

    def cancelled(self) -> None:
        """The cook was cancelled or superseded: its page was never shown."""
        self.cancelled_flag = True

    def build(self) -> dict:
        """The schema-2 record. The text of each post goes to
        ``self.sidecar``, keyed by the post's ``text_ref``. It never
        raises: a page the hooks or this method could not capture is a
        record that says so (outcome failed, no posts), and the cook,
        which never reads it, is not affected."""
        self._redact_recomposition()
        try:
            record, sidecar = auditbuild.build_record(self)
        except Exception as error:
            auditbuild.capture_failed(self, 'build', error)
            self.sidecar = {}
            record, sidecar = auditbuild.build_record(self)
        self.sidecar.update(sidecar)
        return record

    def _redact_recomposition(self) -> None:
        """Hide the secrets a refresh's soft errors may quote, before the
        record is built or any writer holds it.

        ``stages.recompose`` puts the recomposition facts in ``identity``
        (the record spreads them in); the metadata itself is the engine's
        and is not changed, so the caller still reads what failed. A soft
        error is a server's message, and a refused request comes back with
        its ``Authorization`` header and URLs in it: the record is a file
        a reader may export, so every message is redacted here."""
        value = self.identity.get('recomposition')
        if not isinstance(value, dict):
            return
        errors = value.get('soft_errors')
        if not isinstance(errors, (list, tuple)):
            return
        self.identity['recomposition'] = {
            **value, 'soft_errors': [redact(error) for error in errors]}


def _guarded(method):
    @functools.wraps(method)
    def hook(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception as error:
            auditbuild.capture_failed(self, method.__name__, error)
            return None
    return hook


# Every hook the engine calls: none may raise into a cook (the audit is
# observation only), so a post the recorder cannot read costs the record,
# never the page.
for _name in ('clock', 'fetched', 'hashtag_fetched', 'pantry',
              'recomposition_inputs', 'counts',
              'follow_state', 'diet_decisions', 'reach_removed',
              'viewer_checked', 'trends_seen', 'judged_scores', 'heat_map',
              'factor', 'fresh_floor', 'trend_lift',
              'connection_fallback', 'relevance',
              'focus_unmatched', 'words', 'cluster', 'heat_steps', 'fire',
              'kitchen_cut',
              'guard_verdict', 'finish', 'failed', 'cancelled', 'peeked'):
    setattr(Recorder, _name, _guarded(getattr(Recorder, _name)))
del _name
