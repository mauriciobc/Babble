# SPDX-License-Identifier: GPL-3.0-or-later
"""TF-IDF vectors, their cosine, and the relevance of posts to a focus.

The formulas are Java's (`TFIDFCalculator`, `FeedChefUtils`,
`RelevanceComparator`): the weight of a term is the augmented term
frequency times the smoothed inverse document frequency
(`textutil.tfidf_vector`), a vector keeps at most `MAX_TERMS` terms, and
the similarity of two vectors is their cosine. Java's fuzzy expansion
(synonyms and trigrams) is ``expand_vector``, applied when the recipe's
``enable_fuzzy_matching`` is on (the default).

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
from typing import Any

from . import textutil
from .textutil import fold_text, text_tokens, tfidf_vector

log = logging.getLogger('babble.feedchef')

# Java's MAX_VECTOR_SIZE: a post with more distinct terms keeps its best.
MAX_TERMS = 100
# What a focus weight that is not above zero is read as (Java).
MIN_WEIGHT = 0.1
# Java's TFIDFCalculator expansion: a synonym of a term scores half of it,
# a trigram a fifth, and only terms of this many characters or more are
# expanded (at most this many synonyms each).
SYNONYM_WEIGHT = 0.5
TRIGRAM_WEIGHT = 0.2
MIN_EXPANSION_LENGTH = 4
MAX_SYNONYMS = 3
MIN_SYNONYM_LENGTH = 3

# The synonym database the recipe's "enable fuzzy matching" expands with,
# when the app has one (the Java singleton): a mapping of term to an
# iterable of synonyms. Babble ships no database (mashdon's synonyms.json
# is 16.6 MB); without one only trigrams expand.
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
    import; a missing or unreadable file leaves no database (trigrams still
    expand) and is not retried. Returns whether a database is set after.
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


def load_synonyms(data: Any, language: str = 'en') -> dict[str, tuple[str, ...]]:
    """A synonym mapping from mashdon's ``synonyms.json``: the multilingual
    object (``{"pt": {term: [syn...]}, "en": {...}}``, read for *language*)
    or the legacy monolingual one (``{term: [syn...]}``). Terms are
    lowercased, as ``SynonymDatabase`` looks them up; anything malformed is
    left out rather than raised (a recipe is text from a stranger)."""
    if not isinstance(data, dict):
        return {}
    if data and all(isinstance(value, dict) for value in data.values()):
        data = data.get(language) or data.get('en') or {}
    found = {}
    for term, words in data.items():
        if not isinstance(term, str) or not isinstance(words, (list, tuple)):
            continue
        cleaned = tuple(str(word).lower() for word in words
                        if isinstance(word, str) and word)
        if term.strip() and cleaned:
            found[term.strip().lower()] = cleaned
    return found


def _tep_word(value: Any) -> str | None:
    """One TeP entry as a lookup term: the single token the posts are
    tokenized into, or None (a multi-word or punctuation entry can never
    match a post's term)."""
    tokens = text_tokens(str(value or ''))
    return tokens[0] if len(tokens) == 1 else None


def load_tep(base_text: str,
             triples_text: str = '') -> dict[str, tuple[str, ...]]:
    """A synonym mapping from TeP 2.0, the Brazilian Portuguese thesaurus
    of NILC/USP: the synsets of ``base_tep2.txt`` and the
    ``SINONIMO_DE`` triples of ``triplos.txt``, both read as pairs of
    synonyms.

    Antonym relations (the ``<n>`` of a synset line and the
    ``ANTONIMO_DE`` triples) are ignored: they are the opposite of what a
    relevance expansion wants. Every entry is folded and tokenized as a
    post is (``_tep_word``), so accents match, and entries that are not
    one token are left out. Order is the files' own, so the expansion is
    deterministic. The caller decodes the files (TeP is Latin-1).
    """
    found: dict[str, list[str]] = {}

    def link(one: str | None, two: str | None) -> None:
        if one and two and one != two:
            found.setdefault(one, []).append(two)

    for line in (base_text or '').splitlines():
        if '{' not in line or '}' not in line:
            continue
        body = line[line.index('{') + 1:line.index('}')]
        members = [word for word in (_tep_word(part)
                                     for part in body.split(',')) if word]
        for word in members:
            for other in members:
                link(word, other)
    for line in (triples_text or '').splitlines():
        body = line[line.index(']') + 1:] if ']' in line else line
        for relation in ('SINONIMO_DE', 'ANTONIMO_DE'):
            if ' %s ' % relation not in body:
                continue
            if relation == 'SINONIMO_DE':
                one, two = body.split(relation, 1)
                one, two = _tep_word(one), _tep_word(two)
                link(one, two)
                link(two, one)
            break
    return {term: tuple(dict.fromkeys(words))
            for term, words in found.items()}


def trigrams(term: str) -> list[str]:
    """Java's ``TextProcessor.generateTrigrams``: every 3-character slice."""
    return [term[index:index + 3] for index in range(len(term) - 2)]


def expand_vector(vector: dict[str, float],
                  synonyms: Any = None) -> dict[str, float]:
    """Java's TF-IDF vector expansion, merged by max: for every original
    term with a positive score and at least ``MIN_EXPANSION_LENGTH``
    characters, at most ``MAX_SYNONYMS`` synonyms score half of it and each
    trigram a fifth.

    A synonym shorter than ``MIN_SYNONYM_LENGTH``, or one already an
    original term, is skipped and does not use a synonym slot (Java). A
    trigram that is an original term is skipped too, so a real word keeps
    its own score. *synonyms* is a mapping (or anything with ``get``) of
    term to synonyms; None means no database (trigrams only)."""
    expanded = dict(vector)
    original = set(vector)
    for term in sorted(vector):
        score = vector[term]
        if len(term) < MIN_EXPANSION_LENGTH or score <= 0:
            continue
        if synonyms is not None:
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
        for trigram in trigrams(term):
            if trigram in original:
                continue
            expanded[trigram] = max(expanded.get(trigram, 0.0),
                                    score * TRIGRAM_WEIGHT)
    return expanded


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
               synonyms: Any = None) -> list[Vector]:
    """The TF-IDF vector of each post, parallel to *statuses*. The corpus
    is the list itself: a document frequency counts the posts of it, and a
    post with no words still counts as a document (as in Java). A boost
    is read as the post it boosts.

    *fuzzy* expands every vector with synonyms and trigrams (see
    ``expand_vector``), as Java's calculator does when the recipe enables
    fuzzy matching; the IDF index is built from the original words only."""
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
            scores = expand_vector(scores, synonyms)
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
    """The weight of each keyword as the reference vector reads it: all
    1.0 when the weights are not given for every keyword, else each
    weight, or 0.1 when it is not a number above zero."""
    if not weights or len(weights) != len(keywords):
        return [1.0] * len(keywords)
    out = []
    for weight in weights:
        try:
            value = float(weight)
        except (TypeError, ValueError):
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

    *fuzzy* is the recipe's "enable fuzzy matching": the post vectors are
    expanded (the reference vector is Java's, unexpanded)."""
    reference = reference_vector(keywords, weights)
    scores: dict[str, float] = {}
    for status, vector in zip(statuses, vectors_of(
            statuses, cache, fuzzy=fuzzy, synonyms=synonyms),
                              strict=True):
        # Rounded to 12 significant digits: two posts that are equally
        # relevant must tie (and fall to the tie rule) instead of being
        # told apart by the last bits of a sum.
        scores[str(status.get('id') or '')] = float(
            '%.12g' % cosine(reference, vector))
    return scores


def matched(scores: dict[str, float]) -> bool:
    """Whether any post has some relevance to the focus."""
    return any(score > 0 for score in scores.values())
