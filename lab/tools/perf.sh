#!/usr/bin/env bash
# Overhead runs (P2 RQ3), on the Mac: lab/tools/perf.sh [N]
# Alternates build_inputs=true/false N times each (interleaved against drift),
# waits for each run to finish. Then: python3 lab/tools/run_stats.py --out results/lab-<date>/perf
set -euo pipefail
N=${1:-10}
for i in $(seq 1 "$N"); do
  for bi in true false; do
    before=$(gh run list --workflow lab-build.yml -L 1 --json databaseId -q '.[0].databaseId // 0')
    gh workflow run lab-build.yml -f scenario=perf -f build_inputs=$bi -f use_cache=false
    id=$before
    while [ "$id" = "$before" ]; do sleep 3; id=$(gh run list --workflow lab-build.yml -L 1 --json databaseId -q '.[0].databaseId'); done
    echo "perf $i bi=$bi run $id"
    gh run watch "$id" --exit-status > /dev/null || echo "run $id failed"
  done
done
