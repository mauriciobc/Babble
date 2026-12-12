# SPDX-License-Identifier: GPL-3.0-or-later
"""TF-IDF vectors, their cosine, and the relevance of posts to a focus.

The formulas are Java's (`TFIDFCalculator`, `FeedChefUtils`,
`RelevanceComparator`): the weight of a term is the augmented term
frequency times the smoothed inverse document frequency
(`textutil.tfidf_vector`), a vector keeps at most `MAX_TERMS` terms, and
the similarity of two vectors is their cosine. When the recipe's
``enable_fuzzy_matching`` is on (the default), ``expand_vector`` still
adds synonyms at half weight, and a post token is written onto a focus
term when the Jaccard of their character trigrams is at least 0.5. A bag
of trigrams is not a feature: shared slices such as "ing" used to give
every unrelated post a cosine above zero, so a focus counted as matched.

A "More Like This" focus is a reference vector built from the recipe's
keywords and their weights (a weight that is missing, or not above zero,
counts as in Java: all equal, or 0.1). The relevance of a post is the cosine
of its vector with that reference; the kitchen orders posts by it, newest
first and then by id among equals, as for any other score.

Everything here is plain Python on purpose. The numbers feed an order that
a replay must reproduce bit for bit, and a sum computed by a BLAS routine
need not round like a sum in a loop; at the size of a page (tens of posts)
the loop costs a few milliseconds, which is measured in
`src/test-feedchef-relevance.py`. Sums run over sorted terms, so the
result does not depend on dictionary order. No GTK, no third-party module.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
from collections.abc import Iterable
from typing import Any

from . import textutil
from .textutil import fold_text, text_tokens, tfidf_vector

log = logging.getLogger('babble.feedchef')

# Java's MAX_VECTOR_SIZE: a post with more distinct terms keeps its best.
MAX_TERMS = 100
# What a focus weight that is not above zero is read as (Java).
MIN_WEIGHT = 0.1
# Java's TFIDFCalculator synonym expansion: a synonym of a term scores
# half of it, and only terms of this many characters or more are expanded
# (at most this many synonyms each). Character trigrams are not features.
SYNONYM_WEIGHT = 0.5
MIN_EXPANSION_LENGTH = 4
MAX_SYNONYMS = 3
MIN_SYNONYM_LENGTH = 3
# A post token maps onto a focus term when the Jaccard of their character
# trigrams reaches this, at SIMILARITY_WEIGHT * similarity * the token's
# own score (merged by max). An exact token keeps its full score. A word
# shorter than 3 letters has no trigram, so it matches only itself.
SIMILARITY_MIN = 0.5
SIMILARITY_WEIGHT = 0.5
# matched() requires this cosine. The weakest exact hit in the samples
# that set the floor was 0.096, so 0.05 stays under a real hit.
MATCH_FLOOR = 0.05

# The synonym database the recipe's "enable fuzzy matching" expands with,
# when the app has one (the Java singleton): a mapping of term to an
# iterable of synonyms. Babble ships no database (mashdon's synonyms.json
# is 16.6 MB); without one, fuzzy matching is the word-level similarity.
_synonyms: Any = None
_synonym_lock = threading.Lock()
_synonym_tried = False


def set_synonyms(database: Any) -> None:
    """Set (or clear, with None) the process-wide synonym database."""
    global _synonyms
    _synonyms = database


def ensure_synonyms() -> bool:
    """Load the bundled synonym database once, if none is set.

    The file own-pt-synonyms.json sits beside this module (installed with
    it): the OpenWordnet-PT extract whose attribution is in OWN-PT-NOTICE.
    It is read on the engine worker at the first focused cook, never at
    import; a missing or unreadable file leaves no database (word-level
    similarity still applies) and is not retried. Returns whether a
    database is set after.
    """
    global _synonyms, _synonym_tried
    if _synonyms is not None:
        return True
    if _synonym_tried:
        return False
    with _synonym_lock:
        if _synonyms is not None:
            return True
        if _synonym_tried:
            return False
        _synonym_tried = True
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'own-pt-synonyms.json')
        try:
            with open(path, encoding='utf-8') as handle:
                _synonyms = load_synonyms(json.load(handle))
        except (OSError, ValueError) as error:
            log.warning('feedchef: the synonym database could not be read: '
                        '%s', error)
            return False
    return True


def load_synonyms(data: Any) -> dict[str, tuple[str, ...]]:
    """A synonym mapping from the bundled file's shape,
    ``{term: [syn...]}``. Terms are lowercased, as ``SynonymDatabase``
    looks them up; anything malformed is left out rather than raised."""
    if not isinstance(data, dict):
        return {}
    found = {}
    for term, words in data.items():
        if not isinstance(term, str) or not isinstance(words, (list, tuple)):
            continue
        cleaned = tuple(str(word).lower() for word in words
                        if isinstance(word, str) and word)
        if term.strip() and cleaned:
            found[term.strip().lower()] = cleaned
    return found


def word_similarity(left: str, right: str) -> float:
    """Jaccard of the two words' character-trigram sets.

    A word shorter than 3 letters has no trigram, so it matches only an
    equal word (1.0) and nothing else (0.0)."""
    if left == right:
        return 1.0
    if len(left) < 3 or len(right) < 3:
        return 0.0
    first = {left[index:index + 3] for index in range(len(left) - 2)}
    second = {right[index:index + 3] for index in range(len(right) - 2)}
    shared = len(first & second)
    if not shared:
        return 0.0
    return shared / len(first | second)


def expand_vector(vector: dict[str, float],
                  synonyms: Any = None) -> dict[str, float]:
    """Java's synonym expansion, merged by max: for every original term
    with a positive score and at least ``MIN_EXPANSION_LENGTH`` characters,
    at most ``MAX_SYNONYMS`` synonyms score half of it.

    A synonym shorter than ``MIN_SYNONYM_LENGTH``, or one already an
    original term, is skipped and does not use a synonym slot (Java).
    *synonyms* is a mapping (or anything with ``get``) of term to
    synonyms; None means no database. Character trigrams are not added:
    a near-word matches through ``align_words``."""
    expanded = dict(vector)
    original = set(vector)
    if synonyms is None:
        return expanded
    for term in sorted(vector):
        score = vector[term]
        if len(term) < MIN_EXPANSION_LENGTH or score <= 0:
            continue
        added = 0
        for synonym in synonyms.get(term, ()) or ():
            if added >= MAX_SYNONYMS:
                break
            synonym = str(synonym)
            if len(synonym) < MIN_SYNONYM_LENGTH or synonym in original:
                continue
            expanded[synonym] = max(expanded.get(synonym, 0.0),
                                    score * SYNONYM_WEIGHT)
            added += 1
    return expanded


def align_words(scores: dict[str, float], key_terms: Iterable[str],
                bases: dict[str, float] | None = None) -> dict[str, float]:
    """Map each post token onto a focus term it resembles.

    *bases* are the token scores that may map (the post's own words; the
    default is *scores*). A synonym already sits in *scores* at half
    weight and is not mapped again. When the trigram Jaccard with a key
    is at least ``SIMILARITY_MIN``, the key's weight becomes
    ``SIMILARITY_WEIGHT * similarity * token_score`` unless it is already
    higher (max merge). An equal token is left at the score it has."""
    source = scores if bases is None else bases
    aligned = dict(scores)
    keys = [key for key in key_terms if key]
    if not keys:
        return aligned
    for token in sorted(source):
        score = source[token]
        if score <= 0:
            continue
        for key in keys:
            if token == key:
                continue
            similarity = word_similarity(token, key)
            if similarity < SIMILARITY_MIN:
                continue
            weight = SIMILARITY_WEIGHT * similarity * score
            if weight > aligned.get(key, 0.0):
                aligned[key] = weight
    return aligned


class WordCache:
    """The focus text and the words of each post, read once for one cook:
    the relevance sort, the grouping and the audit all ask for them, and
    reading a post's HTML is the dearest part. It holds the posts it was
    asked about until it is dropped (with the cook)."""

    def __init__(self):
        self._text: dict[int, tuple[dict, str]] = {}
        self._words: dict[int, tuple[dict, list[str]]] = {}

    def text(self, status: dict[str, Any]) -> str:
        found = self._text.get(id(status))
        if found is not None and found[0] is status:
            return found[1]
        # Through the module, so that a replay's stand-in is the one used.
        text = textutil.focus_text(status)
        self._text[id(status)] = (status, text)
        return text

    def words(self, status: dict[str, Any]) -> list[str]:
        found = self._words.get(id(status))
        if found is not None and found[0] is status:
            return found[1]
        words = text_tokens(self.text(status))
        self._words[id(status)] = (status, words)
        return words


class Vector:
    """A sparse vector: its terms in sorted order, and its Euclidean norm."""

    __slots__ = ('items', 'terms', 'norm')

    def __init__(self, terms: dict[str, float], limit: int | None = None):
        if limit is not None and len(terms) > limit:
            best = sorted(terms.items(), key=lambda kv: (-kv[1], kv[0]))
            terms = dict(best[:limit])
        self.items = tuple(sorted(terms.items()))
        self.terms = dict(self.items)
        total = 0.0
        for _term, weight in self.items:
            total += weight * weight
        self.norm = math.sqrt(total)


def vectors_of(statuses: list[dict[str, Any]],
               cache: WordCache | None = None, *, fuzzy: bool = False,
               synonyms: Any = None,
               key_terms: Iterable[str] | None = None) -> list[Vector]:
    """The TF-IDF vector of each post, parallel to *statuses*. The corpus
    is the list itself: a document frequency counts the posts of it, and a
    post with no words still counts as a document (as in Java). A boost
    is read as the post it boosts.

    *fuzzy* expands every vector with synonyms (see ``expand_vector``).
    *key_terms* are the focus terms a post token may map onto (see
    ``align_words``); clustering passes none. The IDF index is built from
    the original words only, and the 100-term trim runs after both."""
    cache = cache or WordCache()
    token_lists = [cache.words(status) for status in statuses]
    df: dict[str, int] = {}
    for tokens in token_lists:
        for token in set(tokens):
            df[token] = df.get(token, 0) + 1
    total = len(statuses)
    if fuzzy and synonyms is None:
        synonyms = _synonyms
    rows = []
    for tokens in token_lists:
        scores = tfidf_vector(tokens, df, total)
        if fuzzy:
            base = scores
            scores = expand_vector(scores, synonyms)
            if key_terms:
                scores = align_words(scores, key_terms, base)
        rows.append(Vector(scores, MAX_TERMS))
    return rows


def cosine(first: Vector, second: Vector) -> float:
    """Java's `calculateCosineSimilarity`: 0.0 when either vector is
    empty, otherwise the dot product over the terms they share divided by
    the product of the norms. Symmetric to the last bit."""
    if first.norm == 0 or second.norm == 0:
        return 0.0
    small, large = ((first, second) if len(first.items) < len(second.items)
                    else (second, first))
    other = large.terms
    dot = 0.0
    for term, weight in small.items:
        found = other.get(term)
        if found is not None:
            dot += weight * found
    return dot / (first.norm * second.norm)


def usable_weights(keywords: list[str], weights: list[float] | None
                   ) -> list[float]:
    """The weight of each keyword as the reference vector reads it,
    per keyword: the given weight at its position (0.1 when it is not
    a finite number above zero), 1.0 for a keyword with no given
    weight. Per keyword, not all-or-nothing: one missing or malformed
    entry used to reset every keyword's tuning to equal weights."""
    try:
        given = list(weights or ())
    except TypeError:
        given = []
    out = []
    for index in range(len(keywords)):
        if index >= len(given):
            out.append(1.0)
            continue
        try:
            value = float(given[index])
        except (TypeError, ValueError, OverflowError):
            value = 0.0
        out.append(value if math.isfinite(value) and value > 0
                   else MIN_WEIGHT)
    return out


def keyword_of(word: Any) -> str:
    """A focus keyword in the form posts are tokenized in: lowercase, no
    accents (an imported recipe may carry another form)."""
    return fold_text(str(word or '')).strip()


def focus_keywords(kitchen) -> list[str]:
    """The keywords of a recipe's focus that say anything: the ones the
    relevance sort works with (none: there is no focus to sort by)."""
    return [word for word in kitchen.active_focus_keywords or []
            if keyword_of(word)]


def reference_vector(keywords: list[str] | None,
                     weights: list[float] | None = None) -> Vector:
    """Java's `createReferenceVectorFromKeywords`: one term per keyword
    with its weight (a keyword written twice keeps the last weight)."""
    words = [keyword_of(word) for word in keywords or []]
    given = usable_weights(list(keywords or []), weights)
    terms = {}
    for word, weight in zip(words, given, strict=True):
        if word:
            terms[word] = weight
    # Only the proportions matter to a cosine, so the weights are put on a
    # scale where the largest is 1: a focus whose weights all faded by the
    # same factor then gives the very same vector (``focus.decay_focus``).
    top = max(terms.values(), default=0.0)
    if top > 0:
        terms = {word: float('%.12g' % (weight / top))
                 for word, weight in terms.items()}
    return Vector(terms)


def relevance_scores(statuses: list[dict[str, Any]],
                     keywords: list[str] | None,
                     weights: list[float] | None = None,
                     cache: WordCache | None = None, *,
                     fuzzy: bool = False, synonyms: Any = None
                     ) -> dict[str, float]:
    """The relevance of each post, by the id of its timeline entry: the
    cosine of its vector with the reference vector of the focus.

    *fuzzy* is the recipe's "enable fuzzy matching". Synonyms expand
    both sides at half weight (Babble expands the reference as well as
    the posts, so a synonym of a keyword can meet the same synonym in a
    post). A post token whose trigram Jaccard with a focus term is at
    least 0.5 is written onto that term at half the similarity times
    the token's score; the reference itself is not expanded that way,
    so the shared dimension is the focus term."""
    reference = reference_vector(keywords, weights)
    if fuzzy:
        pool = synonyms if synonyms is not None else _synonyms
        reference = Vector(expand_vector(reference.terms, pool))
    scores: dict[str, float] = {}
    for status, vector in zip(statuses, vectors_of(
            statuses, cache, fuzzy=fuzzy, synonyms=synonyms,
            key_terms=reference.terms if fuzzy else None),
                              strict=True):
        # Rounded to 12 significant digits: two posts that are equally
        # relevant must tie (and fall to the tie rule) instead of being
        # told apart by the last bits of a sum.
        scores[str(status.get('id') or '')] = float(
            '%.12g' % cosine(reference, vector))
    return scores


def matched(scores: dict[str, float]) -> bool:
    """Whether the focus matched: some post reaches ``MATCH_FLOOR``.

    A smaller cosine is noise. Any score above zero used to count, so a
    shared character trigram marked a page matched and the recipe's own
    order never stood."""
    return max(scores.values(), default=0.0) >= MATCH_FLOOR
