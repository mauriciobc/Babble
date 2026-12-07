#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Convert an OpenWordnet-PT WN-LMF XML to Feed Chef's synonym JSON.

OpenWordnet-PT (https://github.com/own-pt/openWordnet-PT, CC BY 4.0) ships
its data as a large WN-LMF XML: one ``LexicalEntry`` per lemma, with a
``Sense`` naming the synset it belongs to. The words of one synset are
synonyms. Feed Chef reads a compact ``{term: [synonyms]}`` JSON at runtime
(``relevance.load_synonyms``), so this tool does the 37 MB parse once,
offline, and writes the small file:

    python3 bench/ownpt_synonyms.py own-pt-2026.04.07.xml own-pt.json

Every word is folded and tokenized as a post is (``text_tokens``): entries
that are not one token are left out, because a post's vector can never hold
them. The file's order is deterministic (first appearance).
"""

import argparse
import json
import os
import sys
import xml.etree.ElementTree as ET

# Run from anywhere: the repository root, so ``src`` imports as the tests do.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.feedchef.textutil import text_tokens  # noqa: E402


def word_of(value):
    """A lemma as a lookup term: its single token, or None."""
    tokens = text_tokens(str(value or ''))
    return tokens[0] if len(tokens) == 1 else None


def synset_words(path):
    """(synset id, lemma) for every entry of the WN-LMF XML at *path*, read
    in a streaming parse (the file is tens of megabytes)."""
    for _event, element in ET.iterparse(path, events=('end',)):
        if element.tag != 'LexicalEntry':
            continue
        lemma = element.find('Lemma')
        word = lemma.get('writtenForm') if lemma is not None else None
        for sense in element.findall('Sense'):
            synset = sense.get('synset')
            if synset and word:
                yield synset, word
        element.clear()


def synonyms(path):
    """The synonym mapping of the XML at *path*: {term: [synonyms]}."""
    groups = {}
    for synset, word in synset_words(path):
        groups.setdefault(synset, []).append(word)
    found = {}
    for words in groups.values():
        members = [word for word in (word_of(one) for one in words) if word]
        for word in members:
            for other in members:
                if other != word:
                    found.setdefault(word, []).append(other)
    return {term: list(dict.fromkeys(words))
            for term, words in found.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('source', help='the WN-LMF XML of OpenWordnet-PT')
    parser.add_argument('output', nargs='?',
                        help='the JSON file to write (default: standard '
                             'output)')
    args = parser.parse_args(argv)
    mapping = synonyms(args.source)
    text = json.dumps(mapping, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'))
    if args.output:
        with open(args.output, 'w', encoding='utf-8') as handle:
            handle.write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
