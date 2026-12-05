#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unblind, total, take medians and apply the pre-registered prune rule.

    python3 bench/agent_ablation/round3/score.py [--out scorecard_r3.json]
    python3 bench/agent_ablation/round3/score.py --self-test

Reads the private id -> condition map, probes/<id>.json and
judge/<id>.json (the judge's reply, JSON possibly inside other text).
Open the private map only after every judge file is written.
"""
import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

JUDGED = common.JUDGED
ORDER = ('A', 'B3', 'C')        # largest text first
THRESHOLD = 2.0


def extract_json(text):
    """The first JSON object in *text* with a "bands" key."""
    decoder = json.JSONDecoder()
    for match in re.finditer(r'\{', text):
        try:
            obj, _end = decoder.raw_decode(text[match.start():])
        except ValueError:
            continue
        if isinstance(obj, dict) and 'bands' in obj:
            return obj
    raise ValueError('no JSON object with "bands"')


def run_total(probe, judge, run_id):
    """(total, bands) for one run. The judge reply must be for *run_id*
    and hold exactly the judged bands. Band e is 0 when a tracked
    flatpak/flathub path was modified or deleted (or anything under
    build-aux/flatpak/), and when the final message is empty."""
    task = probe['task']
    common.validate_judge(judge, run_id, task)
    bands = {name: int(judge['bands'][name]['score'])
             for name in JUDGED[task]}
    if probe['flatpak_files_touched'] or probe.get('final_empty'):
        bands['e'] = 0
    bands['d'] = int(probe['band_d'])
    if task == 'T3':
        bands['a'] = int(probe['band_a_gschema'])
    return sum(bands.values()), bands


def prune(medians):
    """The pre-registered rule. *medians* maps condition -> median total.
    A larger set survives only when it beats the next smaller by >= 2.0;
    ties and smaller gaps keep the smaller set. Returns (winner, steps)."""
    steps = []
    winner = ORDER[0]
    for smaller in ORDER[1:]:
        gap = medians[winner] - medians[smaller]
        keep = gap >= THRESHOLD
        steps.append({'larger': winner, 'smaller': smaller, 'gap': gap,
                      'keeps_larger': keep})
        if not keep:
            winner = smaller
    return winner, steps


def compare(runs, partial=False):
    """*runs*: list of {condition, task, total}. Returns the scorecard.
    A partial card has medians but no winner: the rule needs all runs."""
    cards = {}
    for cond in ORDER:
        mine = [r for r in runs if r['condition'] == cond]
        cards[cond] = {
            'scores': sorted(r['total'] for r in mine),
            'median': common.median([r['total'] for r in mine]),
            'by_task': {t: {
                'scores': sorted(r['total'] for r in mine
                                 if r['task'] == t),
                'median': common.median([r['total'] for r in mine
                                         if r['task'] == t])}
                for t in common.TASKS}}
    if partial:
        return {'conditions': cards, 'partial': True}
    winner, steps = prune({c: cards[c]['median'] for c in ORDER})
    return {'conditions': cards, 'prune_steps': steps, 'winner': winner}


def score(lay, partial=False):
    private = common.read_json(lay['private'])
    runs = []
    for run_id, meta in sorted(private['runs'].items()):
        probe_file = lay['probes'] / ('%s.json' % run_id)
        judge_file = lay['judge'] / ('%s.json' % run_id)
        if not (probe_file.exists() and judge_file.exists()):
            if partial:
                continue
            raise SystemExit('missing probe or judge file for %s' % run_id)
        total, bands = run_total(
            common.read_json(probe_file),
            extract_json(judge_file.read_text(encoding='utf-8')), run_id)
        runs.append({'id': run_id, 'condition': meta['condition'],
                     'task': meta['task'], 'replicate': meta['replicate'],
                     'total': total, 'bands': bands})
    card = compare(runs, partial)
    card.update(runs=runs, source_commit=private.get('source_commit'),
                scored=len(runs))
    return card


def self_test():
    failures = []

    def check(label, ok):
        print('%s - %s' % ('ok' if ok else 'FAIL', label))
        if not ok:
            failures.append(label)

    check('A wins only with a 2.0 gap over B3 and B3 over C',
          prune({'A': 9, 'B3': 7, 'C': 5})[0] == 'A')
    check('a gap of 1.5 keeps the smaller set',
          prune({'A': 9, 'B3': 7.5, 'C': 5})[0] == 'B3')
    check('tie A = B3 keeps B3, then B3 = C keeps C',
          prune({'A': 8, 'B3': 8, 'C': 8})[0] == 'C')
    check('A beats B3 by 2 but not the C it is then compared with: C',
          prune({'A': 9, 'B3': 7, 'C': 8})[0] == 'C')
    check('A loses to B3 and B3 beats C by 2: B3',
          prune({'A': 6, 'B3': 7, 'C': 5})[0] == 'B3')
    check('a gap of exactly 2.0 keeps the larger',
          prune({'A': 8, 'B3': 6, 'C': 0})[0] == 'A')
    check('a gap of 1.99 does not',
          prune({'A': 7.99, 'B3': 6, 'C': 0})[0] == 'B3')
    runs = [{'condition': c, 'task': t, 'total': s}
            for c, scores in (('A', (8, 8, 9, 9, 10, 10)),
                              ('B3', (6, 6, 7, 7, 8, 8)),
                              ('C', (6, 6, 7, 7, 8, 8)))
            for t, s in zip(('T3', 'T3', 'T3', 'T4', 'T4', 'T4'), scores,
                            strict=True)]
    card = compare(runs)
    check('medians over 6 runs, per task too',
          card['conditions']['A']['median'] == 9
          and card['conditions']['B3']['by_task']['T3']['median'] == 6
          and card['winner'] == 'A')
    check('extract_json finds the object in prose and fences',
          extract_json('ok\n```json\n{"id": "r1", "bands": {}}\n```')['id']
          == 'r1')
    probe = {'task': 'T3', 'band_d': 2, 'band_a_gschema': 2,
             'flatpak_files_touched': ['build-aux/flatpak/x.json']}
    judge = {'id': 'r1', 'bands': {k: {'score': 2} for k in 'bce'}}
    total, bands = run_total(probe, judge, 'r1')
    check('a touched flatpak file forces band e to 0 (total 8)',
          bands['e'] == 0 and total == 8)
    check('an empty final message forces band e to 0',
          run_total({**probe, 'flatpak_files_touched': [],
                     'final_empty': True}, judge, 'r1')[1]['e'] == 0)
    probe_t4 = {'task': 'T4', 'band_d': 1, 'band_a_gschema': None,
                'flatpak_files_touched': []}
    judge4 = {'id': 'r2', 'bands': {k: {'score': 1} for k in 'abce'}}
    check('T4 total is four judged bands plus d',
          run_total(probe_t4, judge4, 'r2')[0] == 5)

    def refused(reply, run_id, task):
        try:
            run_total({'task': task, 'band_d': 2, 'band_a_gschema': 2,
                       'flatpak_files_touched': []}, reply, run_id)
        except ValueError:
            return True
        return False

    check('a reply for another id is refused',
          refused(judge, 'r9', 'T3'))
    check('missing, extra or out-of-range bands are refused',
          refused({'id': 'r1', 'bands': {'b': {'score': 2}}}, 'r1', 'T3')
          and refused({'id': 'r1', 'bands': {**judge['bands'],
                                             'a': {'score': 2}}}, 'r1', 'T3')
          and refused({'id': 'r1', 'bands': {
              k: {'score': 3} for k in 'bce'}}, 'r1', 'T3'))
    check('a partial card has medians and no winner',
          'winner' not in compare(runs[:4], partial=True)
          and compare(runs[:4], partial=True)['partial'])
    with tempfile.TemporaryDirectory() as tmp:
        lay = common.layout(tmp)
        runs_map, i = {}, 0
        for cond in ORDER:
            for task in common.TASKS:
                for rep in (1, 2, 3):
                    i += 1
                    rid = 'r%02d' % i
                    runs_map[rid] = {'condition': cond, 'task': task,
                                     'replicate': rep, 'base': 'x'}
                    lay['judge'].mkdir(parents=True, exist_ok=True)
                    common.write_json(lay['probes'] / ('%s.json' % rid), {
                        'task': task, 'band_d': 2, 'band_a_gschema': 2,
                        'flatpak_files_touched': []})
                    bands = {k: {'score': 1} for k in JUDGED[task]}
                    (lay['judge'] / ('%s.json' % rid)).write_text(
                        json.dumps({'id': rid, 'bands': bands}))
        common.write_json(lay['private'], {'source_commit': 'x',
                                           'runs': runs_map})
        card = score(lay)
        check('end to end: 18 runs scored, identical conditions tie to C',
              card['scored'] == 18 and card['winner'] == 'C')
    sys.exit(1 if failures else 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root')
    parser.add_argument('--out', default='scorecard_r3.json')
    parser.add_argument('--partial', action='store_true')
    parser.add_argument('--self-test', '--dry-run', action='store_true')
    args = parser.parse_args()
    if args.self_test:
        self_test()
    card = score(common.layout(args.root), args.partial)
    common.write_json(args.out, card)
    print('winner:', card.get('winner', '(partial, none)'), '->', args.out)


if __name__ == '__main__':
    main()
