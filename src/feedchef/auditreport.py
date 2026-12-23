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

from typing import Any

from .auditconst import REV_LOG_SCORE
from .auditlayout import Row, Section, _factor, number, whole
from .sentiment import NEUTRAL_BAND  # shared with the keep line
from .words import ENGLISH, Words, _plural  # noqa: F401 - re-exported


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
            legacy = not isinstance(revision, int) \
                or revision < REV_LOG_SCORE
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
