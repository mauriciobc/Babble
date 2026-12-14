#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The outcome gate: a ranking change cannot land unnoticed.

The audit remediation added ``outcomeeval`` and the rule that a PR lists
old -> new when an outcome number moves. #199 moved the ``full`` row by a
third and nothing failed. This test makes the rule executable:

* the committed baseline must name the current ``ENGINE_REV``;
* every configuration and metric must still be within tolerance;
* the gate is proved on a synthetic regression (the pre-#199 full row),
  so a check that cannot fail cannot pass.

Display-free: the harness cooks seeded synthetic worlds through the real
engine. Regenerate the baseline deliberately with

    python3 bench/feedchef_audit.py outcome --write-baseline

and put the baseline diff (the old -> new table) in the PR.
"""

import copy
import json
import os
import sys

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
root = os.path.dirname(srcdir)
sys.path.insert(0, root)
sys.path.insert(0, os.path.join(root, 'bench'))

from src.testkit.feedchefkit import bootstrap, check, finish

bootstrap('feedchef-outcome-gate-', display=False)

from feedchefaudit import outcomeeval, outcomegate
from src.feedchef import auditconst

baseline_path = os.environ.get('BABBLE_OUTCOME_BASELINE') \
    or outcomegate.DEFAULT_PATH
baseline = outcomegate.load(baseline_path)
current = outcomeeval.snapshot()

check('the committed outcome baseline is from this engine revision '
      '(%d)' % auditconst.ENGINE_REV,
      baseline.get('engine_rev') == auditconst.ENGINE_REV)
check('the committed outcome baseline covers every configuration '
      '(%d)' % len(baseline.get('configs') or {}),
      bool(baseline.get('configs')))
check('the outcome harness has a metric tolerance for every committed '
      'metric',
      all(metric in outcomegate.TOLERANCE
          for row in (baseline.get('configs') or {}).values()
          for metric in row))

failures = outcomegate.compare(current, baseline)
for failure in failures:
    print('FAIL - %s' % failure)
check('every committed outcome metric is within tolerance '
      '(%d failures)' % len(failures), not failures)

# A check that cannot fail is not a check. The pre-#199 full row is the
# regression this gate exists to catch; if the synthetic baseline does
# not trip it, the gate is decorative.
regressed = copy.deepcopy(baseline)
full = regressed['configs']['full']
full['top10_engagement'] = 30.35
full['recall_top_decile'] = 0.958
caught = outcomegate.compare(current, regressed)
check('the gate catches the pre-#199 full-configuration regression',
      any('full.top10_engagement' in failure for failure in caught)
      and any('full.recall_top_decile' in failure for failure in caught))

stale_rev = copy.deepcopy(baseline)
stale_rev['engine_rev'] = auditconst.ENGINE_REV - 1
check('the gate refuses a ranking change made without a baseline update',
      any('ENGINE_REV moved' in failure
          for failure in outcomegate.compare(current, stale_rev)))

# The baseline is data, never a place for target text: no post id,
# handle or post body can leak into a committed file.
with open(baseline_path, encoding='utf-8') as handle:
    text = handle.read()
check('the outcome baseline is numbers and identity only',
      not any(marker in text for marker in ('"text"', '"author_id"',
                                            '"account"', '"id"')))

print(json.dumps({'engine_rev': current['engine_rev'],
                  'configs': len(current['configs']),
                  'baseline': os.path.basename(baseline_path)},
                 sort_keys=True))
finish()
