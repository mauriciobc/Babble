# SPDX-License-Identifier: GPL-3.0-or-later
"""Status sentiment via vendored VADER (EN) and LeIA (pt*).

Babble deviation from mashdon ``SimpleSentimentAnalyzer`` + JSON lexicon:
social-media compound scores from MIT VADER/LeIA, not the Android JSON.

Only English and Portuguese posts are judged: by their declared language, or,
when a post declares none, by a guess (`langguess.py`, ADR deviation 15). A
post in another language, or one with no language and no confident guess, has
no score (``None``): a lexicon
of the wrong language reads nearly every word as neutral, so a score of 0
would claim a judgment nobody made. The stages treat None as "not judged":
the post is neither hidden by "Only Positive Posts" nor boosted by "Favor
Positive Posts".
"""

from __future__ import annotations

import logging
import time
from typing import Any

log = logging.getLogger('babble.feedchef')

from . import langguess
from .textutil import content_of, strip_html

# A compound in (-band, band) reads as neutral: "Only Positive Posts"
# keeps it (neutral is not negative) and the reports label it Neutral.
# One constant for the keep line and the labels, so they cannot drift.
NEUTRAL_BAND = 0.05

_analyzers: dict[str, Any] = {}
# When each engine last failed to build: retried after the cooldown
# (an install fixed by an update must not stay broken for the process).
_RETRY_AFTER = 60.0
_failed_at: dict[str, float] = {}


def _analyzer(kind: str):
    """The vendored analyzer of *kind*, or None when it cannot be built
    (a broken install): the lexicons are installed files, so this is
    not expected, but its failure must read as "not judged" like every
    other unavailable engine, never as a failed cook. The failure is
    cached under the kind for a cooldown, so a broken build is paid
    for once and retried after a minute."""
    if kind in _analyzers:
        cached = _analyzers[kind]
        if cached is not None or time.monotonic() - _failed_at.get(
                kind, 0.0) < _RETRY_AFTER:
            return cached
        del _analyzers[kind]
    try:
        if kind == 'leia':
            from .vendor.leia import SentimentIntensityAnalyzer
        else:
            from .vendor.vader import SentimentIntensityAnalyzer
        analyzer = SentimentIntensityAnalyzer()
    except Exception as error:
        log.warning('feedchef: sentiment engine %s unavailable: %s',
                    kind, type(error).__name__)
        _analyzers[kind] = None
        _failed_at[kind] = time.monotonic()
        return None
    _analyzers[kind] = analyzer
    _failed_at.pop(kind, None)
    return analyzer


def pick_engine(language: str | None) -> str | None:
    """'leia' for Portuguese, 'vader' for English, None for any other
    language or none at all."""
    lang = (language or '').strip().lower().replace('_', '-')
    if lang == 'pt' or lang.startswith('pt-'):
        return 'leia'
    if lang == 'en' or lang.startswith('en-'):
        return 'vader'
    return None


def compound_score(text: str, language: str | None = None) -> float | None:
    """VADER/LeIA ``compound`` in [-1, 1]; 0.0 for empty text; None when
    the language is not one that is judged."""
    engine = pick_engine(language)
    if engine is None:
        return None
    cleaned = (text or '').strip()
    if not cleaned:
        return 0.0
    analyzer = _analyzer(engine)
    if analyzer is None:
        return None
    scores = analyzer.polarity_scores(cleaned)
    try:
        return float(scores.get('compound') or 0.0)
    except (TypeError, ValueError):
        return 0.0


def language_of(status: dict[str, Any]) -> str | None:
    """The language of the post the reader sees (the boosted post's), or
    the wrapper's when the post carries none."""
    language = content_of(status).get('language') or status.get('language')
    return language if isinstance(language, str) else None


def effective_language(status: dict[str, Any]) -> str | None:
    """The language the engines read the post in: the declared one, or for a
    post that declares none the guess when it passes the gates of
    ``langguess`` ('en' or 'pt', enough text, enough confidence)."""
    declared = language_of(status)
    if declared and declared.strip():
        return declared
    return langguess.acted(langguess.guess(status))


def score_status(status: dict[str, Any]) -> float | None:
    content = content_of(status)
    spoiler = str(content.get('spoiler_text') or content.get('spoilerText')
                  or '')
    text = '%s %s' % (strip_html(content.get('content')), spoiler)
    return compound_score(text, effective_language(status))


def recipe_needs_sentiment(recipe) -> bool:
    if recipe.diet.hard_filters.positive_only:
        return True
    return any(mod.type == 'sentiment_boost'
               for mod in recipe.kitchen.modifiers)
