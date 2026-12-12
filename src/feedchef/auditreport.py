# SPDX-License-Identifier: GPL-3.0-or-later
"""An audit record in plain language (no widgets, no GTK).

One place words what the audit knows, so the dialogs of the app and the
``show`` command of ``bench/feedchef_audit.py`` agree. Every function returns
rows of text a caller lays out: it takes a ``Words`` (the app's gettext and
ngettext; ``ENGLISH`` by default) and never imports a translation module.
The text the functions read is the record only: nothing here names a post's
text, author or handle, and ``report_text`` carries counts, verdicts, a hash
and dates only.
"""

from __future__ import annotations

import locale
from datetime import datetime, timezone
from typing import Any, Callable, NamedTuple

from . import heat as heatmod
from .audit import SHOWN
from .sentiment import NEUTRAL_BAND  # shared with the keep line
from .words import ENGLISH, Words, _plural  # noqa: F401 - re-exported


class Row(NamedTuple):
    title: str
    subtitle: str = ''
    value: str = ''


class Section(NamedTuple):
    title: str
    rows: list


def number(value: Any, digits: int = 1) -> str:
    """*value* with the reader's decimal separator."""
    try:
        return locale.format_string('%.*f', (digits, float(value)),
                                    grouping=True)
    except (TypeError, ValueError):
        return ''


def whole(value: Any) -> str:
    try:
        return locale.format_string('%d', int(value), grouping=True)
    except (TypeError, ValueError):
        return ''


def _factor(value: Any, words: Words) -> str:
    """A multiplier that never rounds a small factor down to zero."""
    _ = words.gettext
    try:
        number_ = float(value)
    except (TypeError, ValueError):
        return ''
    if number_ == 0:
        shown = '0'
    elif abs(number_) < 0.001:
        # Translators: a multiplier too small to write out, for example
        # "× less than 0.001".
        return _('× less than 0.001')
    elif abs(number_) < 0.1:
        shown = locale.format_string('%.2g', number_)
    else:
        shown = locale.format_string('%.3g', number_)
    # Translators: a multiplier, for example "× 1.3"; %s is the number.
    return _('× %s') % shown


def _scope_name(scope: Any, words: Words) -> str:
    _ = words.gettext
    return {'home': _('Your home timeline'),
            'local': _('The local timeline'),
            'federated': _('The federated timeline'),
            'list': _('One of your lists')}.get(scope, _('Your timeline'))


def _language_name(code: Any, words: Words) -> str:
    _ = words.gettext
    raw = str(code or '').strip()
    if words.language is not None and raw:
        try:
            name = words.language(raw)
        except Exception:
            name = None
        if name:
            return name
    lang = raw.lower().replace('_', '-')
    if lang == 'en' or lang.startswith('en-'):
        return _('English')
    if lang == 'pt' or lang.startswith('pt-'):
        return _('Portuguese')
    return _('Another language')


def reason_text(reason: str, words: Words = ENGLISH) -> str:
    """Why a post was removed, as a short phrase."""
    _ = words.gettext
    if reason.startswith('guard:'):
        return _('Removed by a safety check')
    known = {
        'pantry_excluded_tag': _('Had a hashtag you excluded'),
        'pantry_missing_included_tag':
            _('Had none of the hashtags you included'),
        'pantry_duplicate_content':
            _('Same post reached through another boost'),
        'diet:keyword_blocklist': _('Contained a blocked word'),
        'diet:must_have_media': _('Had no media'),
        'diet:must_have_alt_text': _('Had media without a description'),
        'diet:no_sensitive_media': _('Marked as sensitive'),
        'diet:min_content_length': _('Too short'),
        'diet:positive_only': _('Read as negative'),
        'reach_not_followed': _('Not from someone you follow'),
        'viewer_hide': _('Hidden by your mutes and filters'),
        'heat_cut': _('Below the popularity cutoff'),
        'author_cap': _('Over the limit per person'),
        'instance_cap': _('Over the limit per server'),
        'cluster_cap': _('Left out as too similar to a post that stayed'),
    }
    return known.get(reason) or _('Removed for another reason')


# -- one post -------------------------------------------------------------

def _origin_text(label: str, scope: Any, words: Words) -> str:
    _ = words.gettext
    kind, _sep, name = str(label).partition(':')
    if kind == 'hashtag':
        # Translators: %s is a hashtag name, without the #.
        return _('The hashtag #%s') % name
    if kind == 'focus':
        # Translators: %s is a word or hashtag from a More Like This search.
        return _('A More Like This search for “%s”') % name
    return _scope_name(scope, words)


def _origin_rows(entry: dict, snapshot: dict, words: Words) -> list[Row]:
    _ = words.gettext
    scope = (snapshot.get('pantry') or {}).get('scope')
    rows = [Row(_('Found Through'),
                _origin_text(entry.get('origin') or 'scope', scope, words))]
    also = [_origin_text(label, scope, words)
            for label in entry.get('also_in') or []]
    if also:
        rows.append(Row(_('Also Found Through'), ', '.join(also)))
    if (entry.get('facts') or {}).get('boost'):
        rows.append(Row(_('Boosted'), _('Someone else shared it')))
    return rows


def rule_titles(words: Words) -> dict[str, str]:
    """The row title of each rule that can be passed."""
    _ = words.gettext
    return {
        'keyword_blocklist': _('No Blocked Words'),
        'must_have_media': _('Has Media'),
        'must_have_alt_text': _('Media Has Descriptions'),
        'no_sensitive_media': _('Not Marked as Sensitive'),
        'min_content_length': _('Long Enough'),
        'positive_only': _('Not Negative'),
        'hashtags_exclude': _('No Excluded Hashtags'),
        'hashtags_include': _('Has an Included Hashtag'),
    }


def _tone(score: Any, words: Words) -> str | None:
    """The tone a number means, or None when there is no number."""
    _ = words.gettext
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None
    if score >= NEUTRAL_BAND:
        return _('Positive')
    if score <= -NEUTRAL_BAND:
        return _('Negative')
    return _('Neutral')


def _about_rows(entry: dict, words: Words) -> list[Row]:
    """The post's language and, when it was judged, its tone: facts of
    the record, not checks."""
    _ = words.gettext
    rows = []
    facts = entry.get('facts') or {}
    lang = facts.get('lang')
    guess = facts.get('lang_guess')
    sent = entry.get('sent') or {}
    if lang:
        rows.append(Row(_('Language'), '', _language_name(lang, words)))
    elif isinstance(guess, dict) and sent.get('score') is not None:
        # Translators: the language of a post that declares none, which was
        # guessed from its text; %(language)s is a language name and
        # %(percent)s how sure the guess was, for example "Guessed as
        # English, 78% sure".
        shown = _('Guessed as %(language)s, %(percent)s%% sure') % {
            'language': _language_name(guess.get('lang'), words),
            'percent': whole(round(float(guess.get('p') or 0) * 100))}
        rows.append(Row(_('Language'), _('The post does not say which'),
                        shown))
    tone = _tone((entry.get('sent') or {}).get('score'), words)
    if tone:
        rows.append(Row(_('Tone'), '', tone))
    return rows


def _not_checked_rows(entry: dict, words: Words) -> list[Row]:
    _ = words.gettext
    sent = entry.get('sent')
    if sent is not None and _tone(sent.get('score'), words) is None:
        return [Row(_('Tone'), _('Tone is only judged for English and '
                                 'Portuguese posts'))]
    return []


def partial_network_row(words: Words) -> Row:
    """The one line saying the follow graph a page judged was short of the
    recipe's depth (the record's ``env.follow.partial``)."""
    _ = words.gettext
    return Row(_('Network Only Partly Loaded'),
               _('Friends of friends were only partly loaded, so some of '
                 'their posts may be missing'))


def _follow_partial(record: dict) -> bool:
    return bool(((record.get('env') or {}).get('follow') or {})
                .get('partial'))


def _check_rows(entry: dict, words: Words,
                partial: bool = False) -> list[Row]:
    """Only rules the record says were applied to this post and passed.
    *partial*: the page's follow graph was only partly loaded."""
    _ = words.gettext
    rules = entry.get('rules') or {}
    titles = rule_titles(words)
    follow = (entry.get('follow') or {}).get('verdict')
    recipe_rule = _('Recipe rule')
    rows = []
    for promise, verdict in rules.items():
        if verdict != 'pass':
            continue
        if promise == 'network_reach':
            if follow == 'self':
                title = _('Your Own Post')
            elif follow == 'follows':
                degree = (entry.get('follow') or {}).get('degree')
                title = (_('From Someone You Follow') if degree in (None, 1)
                         else _('From Someone in Your Extended Network'))
            else:
                title = _('Allowed by the Network Rule')
            rows.append(Row(title, recipe_rule))
            # Only a post let in through the extended network is touched by
            # friends of friends being only partly loaded.
            if partial and follow == 'follows' \
                    and ((entry.get('follow') or {}).get('degree') or 1) >= 2:
                rows.append(partial_network_row(words))
        elif promise == 'positive_only' and _tone(
                (entry.get('sent') or {}).get('score'), words) is None:
            # The rule only hides English and Portuguese posts that read
            # as negative: a post it did not judge passed without a tone
            # check, so it is listed under Not Checked, not here.
            continue
        elif promise in titles:
            rows.append(Row(titles[promise], recipe_rule))
    if entry.get('viewer') == 'shown':
        rows.append(Row(_('Allowed by Your Filters'),
                        _('Mutes and keyword filters')))
    if not rows:
        if entry.get('removal'):
            rows.append(Row(_('No Checks Passed'),
                            _('See why it was removed below')))
        else:
            rows.append(Row(_('No Rules Applied'),
                            _('Your recipe sets no limits that apply to '
                              'this post')))
    return rows


def _reactions(facts: dict, words: Words) -> str:
    ngettext = words.ngettext
    fav, boost, reply = (int(facts.get(key) or 0)
                         for key in ('fav', 'reblog', 'reply'))
    parts = []
    if fav:
        parts.append(ngettext('%s favorite', '%s favorites', fav)
                     % whole(fav))
    if boost:
        parts.append(ngettext('%s boost', '%s boosts', boost)
                     % whole(boost))
    if reply:
        parts.append(ngettext('%s reply', '%s replies', reply)
                     % whole(reply))
    return ', '.join(parts) or words.gettext('No reactions yet')


def _modifier_types(snapshot: dict) -> set[str]:
    return {str(mod.get('type')) for mod in
            (snapshot.get('kitchen') or {}).get('modifiers') or []
            if isinstance(mod, dict)}


def _rank_rows(entry: dict, record: dict, snapshot: dict,
               words: Words) -> list[Row]:
    _ = words.gettext
    score = entry.get('score')
    if not score:
        return [Row(_('Not Scored'), _('This post was not ranked'))]
    types = _modifier_types(snapshot)
    rows = [Row(_('Reaction Counts'),
                _reactions(entry.get('facts') or {}, words)),
            Row(_('Reactions'),
                _('Favorites, boosts and replies, weighted'),
                number(score.get('base')))]
    for key, kind, title, hint in (
            ('fresh', 'freshness', _('Freshness'),
             _('Newer posts count for more')),
            ('sent', 'sentiment_boost', _('Positive Tone'),
             _('Positive posts count for more')),
            ('trend', 'trending', _('Trending'),
             _('Posts on rising topics count for more'))):
        factor = score.get(key)
        if kind in types or (factor is not None and factor != 1.0):
            # The floor and the zero-engagement lift exist only on
            # records from before revision 14. A record that names no
            # revision is one of those.
            revision = record.get('engine_rev')
            legacy = not isinstance(revision, int) or revision < 14
            if legacy and kind == 'freshness' and score.get('fresh_floor'):
                # The floor is unconditional: a post past its fade-out
                # keeps a minimum, so it can still rank by engagement.
                hint = _('Kept from scoring zero: posts past the '
                         'fade-out keep a minimum')
            if legacy and kind == 'trending' and score.get('trend_lift'):
                # The post had no engagement; the hot topic raised its
                # base to the scoring floor before the trend multiplier.
                hint = _('Raised from zero engagement: a hot topic '
                         'lifts a fresh post to the scoring floor')
            rows.append(Row(title, hint, _factor(factor, words)))
    if record.get('focus_unmatched'):
        rows.append(Row(
            _('Focus'), _('None of the posts on this page match the focus, '
                          'so they are in your recipe’s order')))
    relevance = score.get('relevance')
    if isinstance(relevance, (int, float)) and not isinstance(
            relevance, bool):
        # Translators: how closely a post matches the focus of a More Like
        # This, as a percentage, for example "62%"; %s is the number.
        shown = _('%s%%') % whole(round(relevance * 100))
        rows.append(Row(
            _('Relevance'),
            _('How closely its words match the post you asked for more '
              'like'), shown))
    rows.extend(_group_rows(entry, record, words))
    bonus = score.get('connection')
    if bonus is not None:
        rows.append(Row(
            _('Connections'),
            # Translators: %s is the number of extra reactions the
            # connection bonus counted as, for example "2.0".
            _('Counts as %s extra reactions') % number(bonus),
            number(bonus)))
    elif record.get('connection_fallback'):
        # One row, not a zero bonus row beside it: the bonus did not run.
        rows.append(Row(
            _('Connections'),
            _('Not applied: your follow list is not available'), ''))
    rows.append(Row(_('Score'),
                    _('Posts are ordered by relevance while there is a '
                      'focus') if relevance is not None
                    else _('Higher scores are shown first'),
                    number(score.get('final'))))
    rank = entry.get('rank')
    if isinstance(rank, int) and rank >= 0:
        total = (record.get('summary') or {}).get('selected') or 0
        page = int(record.get('page_index') or 0)
        # Translators: the position of a post among those shown, for
        # example "3 of 34"; the first number is its place.
        rows.append(Row(
            _('Position'),
            _('On page %s of this timeline') % whole(page + 1)
            if page else '',
            _('%(place)s of %(total)s') % {'place': whole(rank + 1),
                                           'total': whole(total)}))
    return rows


def _group_rows(entry: dict, record: dict, words: Words) -> list[Row]:
    """Where the post stands among similar posts, when the recipe groups
    them and the record says how it did."""
    _ = words.gettext
    group = entry.get('cluster')
    page = record.get('cluster') or {}
    if not isinstance(group, dict) or page.get('status') != 'ok':
        if page.get('status') == 'unavailable':
            return [Row(_('Similar Posts Not Grouped'),
                        _('Grouping could not run here, so this post '
                          'was not removed for being similar'))]
        if page.get('status') == 'skipped':
            return [Row(_('Similar Posts Not Grouped'),
                        _('Too few posts on this page to group, so '
                          'this post was not removed for being '
                          'similar'))]
        return []
    # Translators: the group a post belongs to among the groups of similar
    # posts, for example "2 of 3".
    place = _('%(group)s of %(count)s') % {
        'group': whole(int(group.get('id') or 0) + 1),
        'count': whole(page.get('k'))}
    rows = [Row(_('Group of Similar Posts'),
                _('Posts that read alike form a group, and only some of '
                  'each group stay'), place)]
    if group.get('medoid') == entry.get('id'):
        rows.append(Row(_('Most Typical'),
                        _('This post is the middle of its group')))
    return rows


def _removal_rows(entry: dict, words: Words) -> list[Row]:
    _ = words.gettext
    removal = entry.get('removal') or {}
    reasons = [str(removal.get('reason') or ''),
               *[str(item) for item in removal.get('also') or []]]
    seen = []
    for reason in reasons:
        text = reason_text(reason, words)
        if text not in seen:
            seen.append(text)
    return [Row(_('Removed'), ', '.join(seen))]


def explain_post(entry: dict, record: dict,
                 words: Words = ENGLISH) -> list[Section]:
    """The sections that explain one post: where it came from, the checks
    it passed and how it was ranked (or why it was removed)."""
    _ = words.gettext
    snapshot = (record.get('recipe') or {}).get('snapshot') or {}
    origin = _origin_rows(entry, snapshot, words)
    if entry.get('id') in ((record.get('merge') or {}).get('inserted') or ()):
        # Smart New Posts: a peek put this post on top after the page was
        # shown.
        origin.append(Row(_('Arrived'), _('It arrived later as a new post')))
    sections = [Section(_('Where It Came From'), origin)]
    about = _about_rows(entry, words)
    if about:
        sections.append(Section(_('About This Post'), about))
    sections.append(Section(
        _('Checks It Passed'),
        _check_rows(entry, words, _follow_partial(record))))
    not_checked = _not_checked_rows(entry, words)
    if not_checked:
        sections.append(Section(_('Not Checked'), not_checked))
    if entry.get('removal'):
        sections.append(Section(_('Why It Was Removed'),
                                _removal_rows(entry, words)))
    else:
        sections.append(Section(
            _('How It Was Ranked'),
            _rank_rows(entry, record, snapshot, words)))
    return sections


# -- one cook -------------------------------------------------------------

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

    merged: dict[str, int] = {}
    for reason, count in removed.items():
        text = reason_text(reason, words)
        merged[text] = merged.get(text, 0) + count
    left_out = [Row(text, '', whole(count)) for text, count in
                sorted(merged.items(), key=lambda item: (-item[1], item[0]))]
    if duplicates:
        left_out.append(Row(_('Seen more than once'), '', whole(duplicates)))
    if not left_out:
        left_out.append(Row(_('Nothing was left out')))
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
        last_rows.append(Row(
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
        last_rows.append(Row(
            _('Heat Level Stepped Down'),
            words.ngettext(
                '%(pages)d page hid less than asked, so at least '
                '%(min)d posts remained',
                '%(pages)d pages hid less than asked, so at least '
                '%(min)d posts remained', stepped)
            % {'pages': stepped, 'min': minimum}))
    if any(record.get('connection_fallback') for record in usable):
        last_rows.append(Row(
            _('Connections Bonus Not Applied'),
            _('Your follow list was not available, so people you follow '
              'got no bonus')))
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
            last_rows.append(Row(_('Partly Loaded'), text))
    if any((r.get('recomposition') or {}).get('soft_errors')
           for r in usable):
        last_rows.append(Row(
            _('Partly Loaded'),
            _('Some sources could not be loaded during the refresh, '
              'so this page may be missing posts')))
    if actions is not None:
        # Reader outcomes: distinct shown posts the reader then
        # favourited, bookmarked or boosted (the journal records only
        # actions toggled on, attributed to the cook that showed
        # them), overall and among the first ten shown.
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
        # Only actions from this cook onward count: an action
        # journalled under an earlier cook that reshows the same post
        # here is not this cook's outcome. Entries without a usable
        # epoch count (they were journalled under this cook's era).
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
        cook_start = min(cook_starts) if cook_starts else None

        def _after_cook(action):
            epoch = action.get('epoch')
            return cook_start is None \
                or not isinstance(epoch, (int, float)) \
                or isinstance(epoch, bool) or epoch >= cook_start

        # Attributed to this recipe: an action journalled under another
        # recipe that reshows the same post is not this cook's outcome
        # (entries without a recipe_id, from before the field existed,
        # still count).
        _recipe_id = str((last.get('recipe') or {}).get('id') or '')
        acted = {str(a.get('post_id') or '') for a in actions
                 if a.get('action') in ('favourite', 'bookmark', 'reblog')
                 and _after_cook(a)
                 and a.get('recipe_id') in (None, _recipe_id)}
        if shown_order:
            acted_shown = [sid for sid in shown_order if sid in acted]
            subtitle = _('Shown posts favourited, bookmarked or boosted '
                         'after this cook') if actions else _(
                             'No reader actions journalled yet for '
                             'these posts')
            # Translators: "%(acted)s of %(total)s", such as "3 of 42".
            last_rows.append(Row(
                _('Reader Actions'),
                subtitle,
                _('%(acted)s of %(total)s') % {
                    'acted': whole(len(acted_shown)),
                    'total': whole(len(shown_order))}))
            head = shown_order[:10]
            last_rows.append(Row(
                _('Reader Actions (Top 10)'),
                _('Of the first 10 shown posts'),
                _('%(acted)s of %(total)s') % {
                    'acted': whole(sum(1 for sid in head if sid in acted)),
                    'total': whole(len(head))}))
    sections = [
        Section(_('Last Cook'), last_rows),
        Section(_('Left Out'), left_out)]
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


def render(sections: list[Section], out: Callable[[str], None],
           indent: str = '  ') -> None:
    """Lay *sections* out as lines (the command line's version of the
    dialogs): a heading, then a row each as ``title  subtitle  value``."""
    for section in sections:
        out('%s:' % section.title)
        for row in section.rows:
            parts = [row.title]
            if row.subtitle:
                parts.append('(%s)' % row.subtitle)
            if row.value:
                parts.append(row.value)
            out(indent + '  '.join(parts))
