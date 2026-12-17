#!/usr/bin/env bash
# Feed Chef page latency + recipe-outcome benchmark.
#
# Run from anywhere: bash bench/feedchef_autoresearch.sh. It lives here,
# not in ./autoresearch.sh, because that script is the timeline
# benchmark PERFORMANCE.md, MEMORY-LEAKS.md and bench/compare.py rely on
# (BENCH_JSON). An autoresearch session aimed at Feed Chef points its
# entrypoint here instead of rewriting the root script.
#
# Two workloads, one run:
#
# 1. bench/feedchef_bench.py, BENCH_RUNS times (default 5) in fresh
#    processes under a private Xvfb: a real FeedChefTimelinePage cooks a
#    federated fixture (first page, two older pages, a refresh) and reports
#    process CPU, main-thread dispatch and stalls, painted frames, and the
#    time each cook took. The primary is cpu_cook1_ms: the first cook from
#    the window opening to the painted list, the reader's first page.
# 2. bench/feedchef_feature_bench.py once: the deterministic reader-outcome
#    table (ndcg10_full and the rest), so a latency change that moves what a
#    reader gets is visible in the same run.
#
# All state goes to temporary directories: in-memory GSettings, temporary
# XDG state/data/cache, no network, no display outside Xvfb.
set -euo pipefail
cd "$(dirname "$0")/.."

RUNS=${BENCH_RUNS:-5}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

cp data/io.github.mauriciobc.Babble.gschema.xml "$work/"
glib-compile-schemas "$work"

for i in $(seq "$RUNS"); do
    env -u WAYLAND_DISPLAY -u DISPLAY \
        GDK_BACKEND=x11 GSK_RENDERER=cairo GSETTINGS_BACKEND=memory \
        GSETTINGS_SCHEMA_DIR="$work" NO_AT_BRIDGE=1 GTK_A11Y=none \
        PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 \
        xvfb-run -a -s "-screen 0 1280x1024x24" \
        python3 bench/feedchef_bench.py >"$work/run$i.json" \
        2>"$work/run$i.err" || {
            cat "$work/run$i.err" >&2
            exit 1
        }
    grep -q '^{' "$work/run$i.json" || {
        cat "$work/run$i.err" >&2
        exit 1
    }
done

env XDG_STATE_HOME="$work/state" XDG_DATA_HOME="$work/data" \
    XDG_CACHE_HOME="$work/cache" GSETTINGS_BACKEND=memory \
    PYTHONHASHSEED=0 PYTHONDONTWRITEBYTECODE=1 NO_AT_BRIDGE=1 \
    GTK_A11Y=none python3 bench/feedchef_feature_bench.py \
    >"$work/outcome.json" 2>"$work/outcome.err" || {
        cat "$work/outcome.err" >&2
        exit 1
    }

python3 - "$work" "$RUNS" <<'EOF'
import json
import statistics
import sys

work, runs = sys.argv[1], int(sys.argv[2])
latency = [json.loads(open('%s/run%d.json' % (work, i)).read().strip())
           for i in range(1, runs + 1)]
outcome = json.loads(open('%s/outcome.json' % work).read().strip())

# Primary first, then the latency figures in a stable order.
LATENCY = (
    'cpu_cook1_ms', 'cpu_refresh_ms', 'cpu_ms', 'wall_ms',
    'main_ms', 'stall_max_ms', 'stall_p99_ms', 'stalls_over_16ms',
    'wall_stall_max_ms', 'wall_stalls_over_16ms',
    'frames', 'frames_with_empty_shell', 'pages_cooked',
    'posts_shown', 'posts_after_refresh', 'rss_growth_mb',
)
QUALITY = (
    ('ndcg10_full', lambda r: r['configs']['full']['ndcg10']),
    ('ndcg10_mean', lambda r: r['ndcg10_mean']),
    ('full_top10_engagement',
     lambda r: r['configs']['full']['top10_engagement']),
    ('full_recall_top_decile',
     lambda r: r['configs']['full']['recall_top_decile']),
    ('full_author_diversity',
     lambda r: r['configs']['full']['author_diversity']),
    ('full_fresh_share', lambda r: r['configs']['full']['fresh_share']),
    ('full_shown', lambda r: r['configs']['full']['shown']),
)

for name in LATENCY:
    values = [float(run[name]) for run in latency]
    print('runs %s: %s' % (name, values), file=sys.stderr)
    print('METRIC %s=%r' % (name, statistics.median(values)))
for name, field in QUALITY:
    print('METRIC %s=%r' % (name, float(field(outcome))))
print('engine_rev: %s' % outcome['engine_rev'], file=sys.stderr)
EOF
