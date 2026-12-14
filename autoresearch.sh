#!/usr/bin/env bash
# Feed Chef feature benchmark: see bench/feedchef_feature_bench.py.
#
# Runs the deterministic reader-outcome workload BENCH_RUNS times (default
# 3) in fresh processes and reports the median of each figure. The
# workload is the project's own outcome harness: 12 seeded synthetic
# worlds x the fixed recipe configurations, cooked through the real
# engine. The primary figure is ndcg10_full (nDCG@10 of the `full` recipe
# against the pantry page's ideal engagement order); the rest are the
# other configurations, the `full` row's gate columns, and the engine's
# CPU time per cook.
#
# All state goes to a temporary directory: in-memory GSettings, no
# decision logs, no network, no display.
set -euo pipefail
cd "$(dirname "$0")"

RUNS=${BENCH_RUNS:-3}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

for i in $(seq "$RUNS"); do
    env XDG_STATE_HOME="$work/state" XDG_DATA_HOME="$work/data" \
        XDG_CACHE_HOME="$work/cache" GSETTINGS_BACKEND=memory \
        PYTHONHASHSEED=0 PYTHONDONTWRITEBYTECODE=1 \
        NO_AT_BRIDGE=1 GTK_A11Y=none \
        python3 bench/feedchef_feature_bench.py >"$work/run$i.json" \
        2>"$work/run$i.err" || {
            cat "$work/run$i.err" >&2
            exit 1
        }
    grep -q '^{' "$work/run$i.json" || {
        cat "$work/run$i.err" >&2
        exit 1
    }
done

python3 - "$work" "$RUNS" <<'EOF'
import json
import statistics
import sys

work, runs = sys.argv[1], int(sys.argv[2])
results = [json.loads(open('%s/run%d.json' % (work, i)).read().strip())
           for i in range(1, runs + 1)]

# Primary first, then the rest in a stable order.
FIELDS = (
    ('ndcg10_full', lambda r: r['configs']['full']['ndcg10']),
    ('ndcg10_mean', lambda r: r['ndcg10_mean']),
    ('ndcg10_engagement', lambda r: r['configs']['engagement']['ndcg10']),
    ('ndcg10_freshness_6h', lambda r: r['configs']['freshness-6h']['ndcg10']),
    ('ndcg10_cluster', lambda r: r['configs'].get('cluster', {}).get('ndcg10', 0.0)),
    ('ndcg10_heat_75', lambda r: r['configs']['heat-75']['ndcg10']),
    ('full_top10_engagement', lambda r: r['configs']['full']['top10_engagement']),
    ('full_recall_top_decile', lambda r: r['configs']['full']['recall_top_decile']),
    ('full_author_diversity', lambda r: r['configs']['full']['author_diversity']),
    ('full_fresh_share', lambda r: r['configs']['full']['fresh_share']),
    ('full_shown', lambda r: r['configs']['full']['shown']),
    ('cook_cpu_ms', lambda r: r['cook_cpu_ms']),
)

for name, field in FIELDS:
    values = [float(field(result)) for result in results]
    print('runs %s: %s' % (name, values), file=sys.stderr)
    print('METRIC %s=%r' % (name, statistics.median(values)))

print('engine_rev: %s' % results[0]['engine_rev'], file=sys.stderr)
skipped = sorted({name for result in results for name in result['skipped']})
if skipped:
    print('skipped configurations: %s' % ', '.join(skipped), file=sys.stderr)
EOF
