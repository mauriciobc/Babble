# SPDX-License-Identifier: GPL-3.0-or-later
"""The health of a recipe from its last cooks (no widgets, standard library
only).

The input is the list of cook summaries (``quality.summaries``, oldest first;
numbers and flags only), so the badge is cheap to recompute after every cook,
on a worker. The state is moshidon's: "Working Well" or "Needs Attention"
with the reasons. The reasons are the independent post-state signals of the
latest cook (few posts, every post scoring zero, mostly Low); the old
absolute score alert (the mean recipe score under a threshold) is gone: the
recipe score has a hard 0.5 floor (validity is enforced and counted twice;
see ``quality.state_of``) and the field mean sits at 0.518, so no threshold
under the score's real range can tell a good cook from a bad one.
"""

# WP4(optimizer-v2): the replacement signal is the reader's own actions on
# the posts a cook showed, not the validity-inflated recipe_score (the
# raw-engagement / nDCG design was rejected). See
# Docs/feed-chef-math-fix-plan.md §5.3.

from __future__ import annotations

from typing import Any, NamedTuple

from .words import ENGLISH, Words

# How many cooks the shown average looks at (the window of ``mean_score``).
WINDOW = 10
# A badge needs a few cooks before it judges the score (one bad cook is not
# a trend); the other reasons read the latest cook alone.
BADGE_MIN_COOKS = 3
# The latest cook shows fewer posts than this (moshidon's fallback rule 1).
FEW_POSTS = 5
# The latest cook's share of Low posts above which it is "mostly low"
# (moshidon's fallback rule 3).
MOSTLY_LOW_PCT = 85.0

WORKING = 'working_well'
ATTENTION = 'needs_attention'
UNKNOWN = 'unknown'

REASONS = ('few_posts', 'zero_scores', 'mostly_low')


class Health(NamedTuple):
    state: str
    reasons: tuple[str, ...]
    # The mean recipe score of the last cooks looked at (None: no cooks),
    # shown under the badge, and how many of them.
    mean: float | None
    cooks: int


def mean_score(summaries: list[dict[str, Any]], window: int = WINDOW
               ) -> float | None:
    """The mean recipe score of the last *window* cooks, or None."""
    last = summaries[-window:]
    if not last:
        return None
    return sum(item['score'] for item in last) / len(last)


def assess(summaries: list[dict[str, Any]]) -> Health:
    """The state of a recipe from its cook summaries, oldest first."""
    if not summaries:
        return Health(UNKNOWN, (), None, 0)
    latest = summaries[-1]
    found = mean_score(summaries)
    reasons = [name for name, hit in (
        ('few_posts', latest['posts'] < FEW_POSTS),
        ('zero_scores', latest['zero_scores']),
        ('mostly_low', latest['low_pct'] > MOSTLY_LOW_PCT)) if hit]
    return Health(ATTENTION if reasons else WORKING, tuple(reasons), found,
                  min(len(summaries), WINDOW))


def state_text(state: str, words: Words = ENGLISH) -> str:
    _ = words.gettext
    return {WORKING: _('Working Well'), ATTENTION: _('Needs Attention'),
            }.get(state, _('Not Enough Cooks Yet'))


def reason_text(reason: str, words: Words = ENGLISH) -> str:
    _ = words.gettext
    return {
        'few_posts': _('The last cook showed very few posts'),
        'zero_scores': _('Every post scored zero in the last cook'),
        'mostly_low': _('Most posts of the last cook got little '
                        'engagement'),
    }.get(reason, reason)
