# SPDX-License-Identifier: GPL-3.0-or-later
"""The Kitchen Report of one cook in plain language (no widgets, no GTK).

What a cook did, summed over its pages, for the app's report dialog and the
``show`` command of ``bench/feedchef_audit.py``. ``auditreport`` words one
post; the rules it states (a ``Words``, the record only) hold here too.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import NamedTuple

from . import heat as heatmod
from .audit import SHOWN
from .auditlayout import Row, Section, whole
from .auditreport import (_follow_partial, _modifier_types, _scope_name,
                          partial_network_row, reason_text)
from .words import ENGLISH, Words


class Report(NamedTuple):
    pages: int
    gathered: int
    selected: int
    guard: int
    removed: dict
    settings: str
    sections: list
    text: str


def settings_line(snapshot: dict, words: Words = ENGLISH,
                  connection_applied: bool = True) -> str:
    """The recipe's settings in one line: counts and kinds, no names.
    *connection_applied* is False when the cook's records say the
    Connections bonus fell back unapplied, so the line does not claim
    a boost the cook itself says never ran."""
    _ = words.gettext
    ngettext = words.ngettext
    pantry = snapshot.get('pantry') or {}
    diet = snapshot.get('diet') or {}
    kitchen = snapshot.get('kitchen') or {}
    parts = [_scope_name(pantry.get('scope'), words)]
    reach = pantry.get('network_reach') or {}
    if reach.get('enabled') and reach.get('max_degrees') is not None \
            and not reach.get('include_unknown'):
        degrees = reach.get('max_degrees')
        if degrees == 0:
            parts.append(_('Only your own posts'))
        elif isinstance(degrees, int) and degrees >= 2:
            parts.append(_('Only people you follow and their follows'))
        else:
            parts.append(_('Only people you follow'))
    included = len(pantry.get('hashtags_include') or [])
    excluded = len(pantry.get('hashtags_exclude') or [])
    if included:
        parts.append(ngettext('%s hashtag included',
                              '%s hashtags included', included)
                     % whole(included))
    if excluded:
        parts.append(ngettext('%s hashtag excluded',
                              '%s hashtags excluded', excluded)
                     % whole(excluded))
    rules = sum(1 for on in (diet.get('hard_filters') or {}).values() if on)
    rules += 1 if diet.get('keyword_blocklist') else 0
    if rules:
        parts.append(ngettext('%s diet rule', '%s diet rules', rules)
                     % whole(rules))
    parts.append(_('Newest first')
                 if kitchen.get('base_sort') == 'chronological'
                 else _('Most engaging first'))
    names = {'freshness': _('Freshness'), 'sentiment_boost': _('Positive Tone'),
             'trending': _('Trending'), 'heat': _('Popularity cutoff'),
             'diversity': _('Limit per person'),
             'similarity_cluster': _('Similar posts grouped'),
             'connection': _('People you follow boosted')}
    mods = [names[kind] for kind in ('freshness', 'sentiment_boost',
                                     'trending', 'heat', 'diversity',
                                     'similarity_cluster', 'connection')
            if kind in _modifier_types(snapshot)
            and (kind != 'connection' or connection_applied)]
    if mods:
        parts.append(', '.join(mods))
    # Translators: separates the parts of a one-line summary.
    return _(' · ').join(parts)


def _text(report_facts: dict) -> str:
    """The text of Copy Report, in English whatever the language: it is
    pasted into a bug report. Counts, verdicts, a hash and dates only."""
    lines = ['Feed Chef report',
             'App: %(app)s, engine revision %(rev)s' % report_facts,
             'Recipe hash: %(hash)s' % report_facts,
             'Settings: %(settings)s' % report_facts,
             'Cook: %(pages)d pages, %(first)s to %(last)s'
             % report_facts,
             'Posts gathered: %(gathered)d' % report_facts,
             'Posts shown: %(selected)d' % report_facts,
             'Removed by a safety check: %(guard)d' % report_facts,
             'Removed, by reason:']
    removed = report_facts['removed']
    for reason in sorted(removed, key=lambda key: (-removed[key], key)):
        lines.append('  %s: %d' % (reason, removed[reason]))
    return '\n'.join(lines) + '\n'


def _left_out_rows(removed: dict[str, int], duplicates: int,
                   words: Words) -> list[Row]:
    """Why posts were removed, the commonest reason first."""
    _ = words.gettext
    merged: dict[str, int] = {}
    for reason, count in removed.items():
        text = reason_text(reason, words)
        merged[text] = merged.get(text, 0) + count
    rows = [Row(text, '', whole(count)) for text, count in
            sorted(merged.items(), key=lambda item: (-item[1], item[0]))]
    if duplicates:
        rows.append(Row(_('Seen more than once'), '', whole(duplicates)))
    if not rows:
        rows.append(Row(_('Nothing was left out')))
    return rows


def _heat_rows(usable: list[dict], words: Words) -> list[Row]:
    """The pages whose heat cut hid less than the recipe asked."""
    _ = words.gettext
    rows = []
    heat_rows = [row for record in usable for row in record.get('heat') or []]
    # Revision 15 records ``trimmed`` and keeps the step it was asked.
    # An older row has no such key: it stepped down, and the report says
    # that in the words it was written under.
    trimmed_rows = [row for row in heat_rows if row.get('trimmed') is True]
    stepped_rows = [row for row in heat_rows
                    if 'trimmed' not in row
                    and row.get('used') != row.get('requested')]
    if trimmed_rows:
        trimmed = len(trimmed_rows)
        rows.append(Row(
            _('Heat Level Trimmed'),
            words.ngettext(
                '%(pages)d page hid less than asked, so at least '
                '%(min)d posts remained',
                '%(pages)d pages hid less than asked, so at least '
                '%(min)d posts remained', trimmed)
            % {'pages': trimmed, 'min': heatmod.MIN_LEFT}))
    stepped = len(stepped_rows)
    if stepped:
        # The heat cut the page used is the first step down that left the
        # heat minimum; the report says when that happened instead of
        # leaving the requested level to speak for a page it did not fit.
        # The minimum is the one the rows were written under: four since
        # the cut judged the unprotected posts (a row with a ``judged``
        # count), five before that. Four is a true weaker bound for an
        # older cut, which left at least five.
        minimum = heatmod.MIN_LEFT if any(
            'judged' in row for row in stepped_rows) else 5
        # The two numbers are named: a translation may order them either
        # way.
        rows.append(Row(
            _('Heat Level Stepped Down'),
            words.ngettext(
                '%(pages)d page hid less than asked, so at least '
                '%(min)d posts remained',
                '%(pages)d pages hid less than asked, so at least '
                '%(min)d posts remained', stepped)
            % {'pages': stepped, 'min': minimum}))
    return rows


def _partly_loaded_rows(usable: list[dict], words: Words) -> list[Row]:
    """The sources that failed while the page was still made."""
    _ = words.gettext
    rows = []
    _soft_kinds = []
    for _record in usable:
        for _kind in _record.get('soft_failures') or ():
            if _kind not in _soft_kinds:
                _soft_kinds.append(_kind)
    for kind in _soft_kinds:
        text = {
            'hashtag': _('A hashtag timeline could not be loaded, so '
                         'its posts are missing from this page'),
            'more_like_this': _('The More Like This search failed, so '
                                'its posts are missing from this page'),
            'trends': _('Trending topics could not be loaded, so '
                        'nothing was boosted for them'),
        }.get(str(kind))
        if text:
            rows.append(Row(_('Partly Loaded'), text))
    if any((r.get('recomposition') or {}).get('soft_errors')
           for r in usable):
        rows.append(Row(
            _('Partly Loaded'),
            _('Some sources could not be loaded during the refresh, '
              'so this page may be missing posts')))
    return rows


def _shown_order(usable: list[dict]) -> list[str]:
    """The content ids of the shown posts, in the order they were shown."""
    shown_order = []
    for record in sorted(usable,
                         key=lambda r: r.get('page_index') or 0):
        # Rank -1 is "not ranked" (a removed post's marker), never
        # shown: it must not enter the shown or top-10 denominators.
        shown = [e for e in record.get('posts') or []
                 if e.get('rank') is not None and e.get('rank') >= 0
                 and e.get('removal') is None
                 and e.get('score') is not None]
        for entry in sorted(shown, key=lambda e: e.get('rank') or 0):
            # Keyed by content id (cid): that is what a reader action
            # journals (StatusItem.status_id is the boosted post's
            # id for a boost row, while the entry id is the wrapper).
            sid = str(entry.get('cid') or entry.get('id') or '')
            if sid and sid not in shown_order:
                shown_order.append(sid)
    return shown_order


def _cook_start(usable: list[dict]) -> float | None:
    """The epoch the cook's first page was made at, None when unrecorded."""
    cook_starts = []
    for record in usable:
        try:
            parsed = datetime.fromisoformat(
                str((record.get('clock') or {}).get('now_utc') or '')
                .replace('Z', '+00:00'))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        cook_starts.append(parsed.timestamp())
    return min(cook_starts) if cook_starts else None


def _reader_rows(usable: list[dict], actions: list[dict],
                 words: Words) -> list[Row]:
    """What the reader did with the shown posts."""
    _ = words.gettext
    # Reader outcomes: distinct shown posts the reader then
    # favourited, bookmarked or boosted (the journal records only
    # actions toggled on, attributed to the cook that showed
    # them), overall and among the first ten shown.
    shown_order = _shown_order(usable)
    # Only actions from this cook onward count: an action
    # journalled under an earlier cook that reshows the same post
    # here is not this cook's outcome. Entries without a usable
    # epoch count (they were journalled under this cook's era).
    cook_start = _cook_start(usable)

    def _after_cook(action):
        epoch = action.get('epoch')
        return cook_start is None \
            or not isinstance(epoch, (int, float)) \
            or isinstance(epoch, bool) or epoch >= cook_start

    # Attributed to this recipe: an action journalled under another
    # recipe that reshows the same post is not this cook's outcome
    # (entries without a recipe_id, from before the field existed,
    # still count).
    _recipe_id = str((usable[-1].get('recipe') or {}).get('id') or '') \
        if usable else ''
    acted = {str(a.get('post_id') or '') for a in actions
             if a.get('action') in ('favourite', 'bookmark', 'reblog')
             and _after_cook(a)
             and a.get('recipe_id') in (None, _recipe_id)}
    rows = []
    if shown_order:
        acted_shown = [sid for sid in shown_order if sid in acted]
        subtitle = _('Shown posts favourited, bookmarked or boosted '
                     'after this cook') if actions else _(
                         'No reader actions journalled yet for '
                         'these posts')
        # Translators: "%(acted)s of %(total)s", such as "3 of 42".
        rows.append(Row(
            _('Reader Actions'),
            subtitle,
            _('%(acted)s of %(total)s') % {
                'acted': whole(len(acted_shown)),
                'total': whole(len(shown_order))}))
        head = shown_order[:10]
        rows.append(Row(
            _('Reader Actions (Top 10)'),
            _('Of the first 10 shown posts'),
            _('%(acted)s of %(total)s') % {
                'acted': whole(sum(1 for sid in head if sid in acted)),
                'total': whole(len(head))}))
    return rows


def cook_report(records: list[dict], words: Words = ENGLISH,
                actions: list[dict] | None = None) -> Report:
    """What one cook did, summed over its pages: posts gathered, each
    reason posts were removed for, and posts shown. *records* are the
    audit records of the cook's pages. *actions* (the reader-outcome
    journal, decisionlog.read_actions) adds what the reader then did
    with the shown posts: distinct favourite/bookmark/boost actions
    on shown posts overall and among the first ten shown."""
    _ = words.gettext
    usable = [record for record in records
              if (record.get('outcome') or {}).get('status') in SHOWN]
    gathered = selected = duplicates = 0
    removed: dict[str, int] = {}
    for record in usable:
        summary = record.get('summary') or {}
        gathered += int(summary.get('raw_fetched') or 0)
        selected += int(summary.get('selected') or 0)
        duplicates += int(summary.get('duplicates') or 0)
        for reason, count in (summary.get('by_reason') or {}).items():
            removed[reason] = removed.get(reason, 0) + int(count)
    guard = sum(count for reason, count in removed.items()
                if reason.startswith('guard:'))
    last = usable[-1] if usable else {}
    snapshot = (last.get('recipe') or {}).get('snapshot') or {}
    _conn_applied = not any(record.get('connection_fallback')
                            for record in usable)
    settings = settings_line(snapshot, words, _conn_applied)

    last_rows = [Row(_('Posts gathered'), '', whole(gathered)),
                 Row(_('Posts shown'), '', whole(selected))]
    if any(((r.get('env') or {}).get('lang_guess') or {})
           .get('status') == 'unavailable' for r in usable) and (
            (snapshot.get('diet') or {}).get('hard_filters', {}).get(
                'positive_only')
            or 'sentiment_boost' in _modifier_types(snapshot)):
        last_rows.append(Row(
            _('Language Guessing'),
            _('Not available, so posts that declare no language are not '
              'judged')))
    if any(_follow_partial(record) for record in usable):
        last_rows.append(partial_network_row(words))
    # Stale/cluster/soft-failure rows aggregate over every page of the
    # cook: reading only the last page let an earlier page's failure
    # vanish from the report of the cook that contained it.
    if any(((r.get('env') or {}).get('follow') or {}).get('status')
           == 'stale' for r in usable):
        # The disk list from an earlier session judged this page until
        # this session's preload lands: a follow or unfollow made
        # elsewhere since is not reflected yet.
        last_rows.append(Row(
            _('Follow List May Be Stale'),
            _('Checked against the saved list from an earlier visit; '
              'refresh again once it has loaded to be exact')))
    cluster_statuses = [(r.get('cluster') or {}).get('status')
                        for r in usable]
    if 'similarity_cluster' in _modifier_types(snapshot) \
            and any(s not in (None, 'ok') for s in cluster_statuses):
        # The modifier is in the recipe but grouped nothing on some
        # page: say so beside the settings that claim it does.
        if 'unavailable' in cluster_statuses:
            cluster_text = _('Grouping could not run here, so no '
                             'posts were removed for being similar')
        else:
            cluster_text = _('Too few posts on this page to group, '
                             'so nothing was removed for similarity')
        last_rows.append(Row(_('Similar Posts Not Grouped'),
                             cluster_text))
    last_rows += _heat_rows(usable, words)
    if any(record.get('connection_fallback') for record in usable):
        last_rows.append(Row(
            _('Connections Bonus Not Applied'),
            _('Your follow list was not available, so people you follow '
              'got no bonus')))
    last_rows += _partly_loaded_rows(usable, words)
    if actions is not None:
        last_rows += _reader_rows(usable, actions, words)
    sections = [
        Section(_('Last Cook'), last_rows),
        Section(_('Left Out'), _left_out_rows(removed, duplicates, words))]
    dates = [str((record.get('clock') or {}).get('now_utc') or '')
             for record in usable]
    facts = {
        'app': (last.get('app') or {}).get('version') or 'unknown',
        'rev': last.get('engine_rev', 'unknown'),
        'hash': str((last.get('recipe') or {}).get('hash') or '')[:12],
        'settings': settings_line(snapshot, ENGLISH, _conn_applied),
        'pages': len(usable), 'first': dates[0] if dates else '',
        'last': dates[-1] if dates else '', 'gathered': gathered,
        'selected': selected, 'guard': guard, 'removed': removed}
    return Report(len(usable), gathered, selected, guard, removed,
                  settings, sections, _text(facts))
