#!/usr/bin/env bash
# Consumer-side verification (P2 RQ3), run on the Mac:
#   lab/verify.sh <artifact> <workflow file> <policy data.json> <out dir>
#   e.g. lab/verify.sh my-app lab-build.yml lab/policy/data.Kplus.json results/lab-20261215/A4a
# Step 1: standard check - SLSA provenance signed by the given workflow (gh attestation verify)
# Step 2: build-inputs/v0.1 attestation signed by the same workflow, same subject digest
# Step 3: policy over the build-inputs statement (opa eval)
# Writes the raw outputs into <out dir>; prints one RESULT line.
set -uo pipefail
ART=$1; WF=$2; DATA=$3; OUT=${4:-.}
REPO=${LAB_REPO:-qeqoos/phd-stand}
PT=https://github.com/qeqoos/phd-stand/lab/spec/build-inputs/v0.1
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$OUT"
shasum -a 256 "$ART" | tee "$OUT/artifact.sha256"

gh attestation verify "$ART" -R "$REPO" --signer-workflow "$REPO/.github/workflows/$WF" \
  --format json > "$OUT/provenance-verify.json" 2> "$OUT/provenance-verify.err"
P=$?
[ $P = 0 ] && jq '.[0].verificationResult.statement' "$OUT/provenance-verify.json" > "$OUT/provenance-statement.json"
echo "STEP1 standard provenance: $([ $P = 0 ] && echo PASS || { echo FAIL; cat "$OUT/provenance-verify.err"; })"

gh attestation verify "$ART" -R "$REPO" --signer-workflow "$REPO/.github/workflows/$WF" \
  --predicate-type "$PT" --format json > "$OUT/bi-verify.json" 2> "$OUT/bi-verify.err"
B=$?
echo "STEP2 build-inputs signature: $([ $B = 0 ] && echo PASS || { echo FAIL; cat "$OUT/bi-verify.err"; })"

Q=skip
if [ $B = 0 ]; then
  jq '.[0].verificationResult.statement' "$OUT/bi-verify.json" > "$OUT/statement.json"
  opa eval -f pretty -d "$HERE/policy/build_inputs.rego" -d "$DATA" -i "$OUT/statement.json" \
    '{"deny": data.buildinputs.deny, "warn": data.buildinputs.warn}' | tee "$OUT/policy.txt"
  if opa eval --fail-defined -d "$HERE/policy/build_inputs.rego" -d "$DATA" -i "$OUT/statement.json" \
       'data.buildinputs.deny[x]' > /dev/null; then Q=PASS; else Q=FAIL; fi
  echo "STEP3 policy: $Q"
fi
P=$([ $P = 0 ] && echo PASS || echo FAIL); B=$([ $B = 0 ] && echo PASS || echo FAIL)
echo "RESULT artifact=$ART workflow=$WF data=$(basename "$DATA") provenance=$P build_inputs=$B policy=$Q" | tee "$OUT/result.txt"
[ "$P" = PASS ] && [ "$B" = PASS ] && [ "$Q" = PASS ]
