# SPDX-License-Identifier: GPL-3.0-or-later
"""The outcome gate: a committed baseline for the synthetic reader-outcome
harness.

``outcomeeval`` answers whether a configuration change moves what a reader
gets, but the answer was only printed to a terminal. The project's rule was
"paste old -> new into the PR", and the six ranking PRs after #193 did not
follow it: #199 cut the ``full`` configuration's top-10 engagement by a
third and matched-universe recall from 0.958 to 0.792, and no later PR
reported it.

This module turns that prose rule into a check. The baseline stores, per
configuration and engine revision, the means of the same 12 seeded worlds
the CLI prints. ``src/test-feedchef-outcome-gate.py`` fails when:

* the current ``ENGINE_REV`` is not the baseline's (a ranking change must
  be acknowledged), or
* any committed metric moves beyond its tolerance.

A deliberate change regenerates the baseline with

    python3 bench/feedchef_audit.py outcome --write-baseline

and the diff is the old -> new table. The baseline holds numbers only, no
post id, handle or text.
"""

from __future__ import annotations

import json
import sys

from feedchefaudit import outcomeeval
from src.feedchef import auditconst

DEFAULT_PATH = __file__.rsplit('/', 1)[0] + '/outcome-baseline.json'
FORMAT = outcomeeval.HARNESS_VERSION

# A mean is the mean of 12 deterministic seeds. Exact for the discrete
# counters; the continuous scores are compared with a width far below a
# real ranking change (the full row moved by 10 points in #199) and wide
# enough for a different float/libm build.
TOLERANCE = {
    'shown': 0.0,
    'top10_engagement_sd': 0.05,
    'top10_engagement': 0.05,
    'mean_engagement': 0.05,
    'recall_top_decile': 0.002,
    'dcg': 0.10,
    'mean_top_rank': 0.05,
    'fresh_share': 0.002,
    'top10_fresh_share': 0.002,
    'author_diversity': 0.002,
    'coffee_share': 0.002,
    'followed_share': 0.002,
}


class GateError(Exception):
    """The baseline itself cannot be used."""


def load(path: str = DEFAULT_PATH) -> dict:
    try:
        with open(path, encoding='utf-8') as handle:
            baseline = json.load(handle)
    except OSError as error:
        raise GateError('cannot read the outcome baseline %s: %s'
                        % (path, error)) from error
    except ValueError as error:
        raise GateError('the outcome baseline %s is not JSON: %s'
                        % (path, error)) from error
    if not isinstance(baseline, dict) or baseline.get('format') != FORMAT:
        raise GateError('%s is not a format-%d outcome baseline'
                        % (path, FORMAT))
    if not isinstance(baseline.get('configs'), dict):
        raise GateError('%s has no configurations' % path)
    return baseline


def write(path: str = DEFAULT_PATH, seeds: int = 12,
          field_shaped: bool = False) -> dict:
    baseline = outcomeeval.snapshot(seeds, field_shaped)
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(baseline, handle, indent=2, sort_keys=True)
        handle.write('\n')
    return baseline


def _delta(old, new) -> float:
    return abs(float(old) - float(new))


def compare(current: dict, baseline: dict) -> list[str]:
    """Every reason the current run cannot stand on this baseline.

    An empty list means the gate passed. Messages name the old and new
    value; the caller prints them as test failures."""
    failures = []
    for key in ('format', 'seeds', 'field_shaped'):
        if current.get(key) != baseline.get(key):
            failures.append('%s moved: %r -> %r'
                            % (key, baseline.get(key), current.get(key)))
    old_rev = baseline.get('engine_rev')
    if current.get('engine_rev') != old_rev:
        failures.append(
            'ENGINE_REV moved from %r to %r: regenerate the baseline and '
            'put the old -> new table in the PR'
            % (old_rev, current.get('engine_rev')))
    old_skipped = sorted(baseline.get('skipped') or ())
    new_skipped = sorted(current.get('skipped') or ())
    if old_skipped != new_skipped:
        failures.append('skipped configurations moved: %r -> %r'
                        % (old_skipped, new_skipped))
    old_configs = baseline.get('configs') or {}
    new_configs = current.get('configs') or {}
    if sorted(old_configs) != sorted(new_configs):
        failures.append('configurations moved: %r -> %r'
                        % (sorted(old_configs), sorted(new_configs)))
        return failures
    for name in sorted(old_configs):
        old_row = old_configs[name]
        new_row = new_configs[name]
        for metric in sorted(set(old_row) | set(new_row)):
            if metric not in old_row or metric not in new_row:
                failures.append('%s.%s is missing on one side'
                                % (name, metric))
                continue
            width = TOLERANCE.get(metric)
            if width is None:
                failures.append('%s.%s has no gate tolerance'
                                % (name, metric))
                continue
            delta = _delta(old_row[metric], new_row[metric])
            if delta > width:
                failures.append(
                    '%s.%s: %.6g -> %.6g (moved %.6g; tolerance %.6g)'
                    % (name, metric, old_row[metric], new_row[metric],
                       delta, width))
    return failures


def main(argv: list[str] | None = None) -> int:
    """``python3 -m feedchefaudit.outcomegate [--write] [--json]``."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if '--write' in argv:
        path = (argv[argv.index('--write') + 1]
                if argv.index('--write') + 1 < len(argv) else DEFAULT_PATH)
        write(path)
        print('wrote %s (engine revision %d)'
              % (path, auditconst.ENGINE_REV))
        return 0
    baseline_path = DEFAULT_PATH
    if '--baseline' in argv:
        baseline_path = argv[argv.index('--baseline') + 1]
    current = outcomeeval.snapshot()
    baseline = load(baseline_path)
    if '--json' in argv:
        print(json.dumps(current, indent=2, sort_keys=True))
    failures = compare(current, baseline)
    if failures:
        for failure in failures:
            print('FAIL - %s' % failure)
        print('outcome gate: %d failure(s); regenerate with '
              '`python3 bench/feedchef_audit.py outcome --write-baseline`'
              % len(failures))
        return 1
    print('outcome gate: %d configurations, engine revision %d, all '
          'committed metrics within tolerance'
          % (len(current['configs']), current['engine_rev']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
