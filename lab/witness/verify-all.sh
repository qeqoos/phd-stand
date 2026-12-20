#!/usr/bin/env bash
# Run on the Mac from the repo root: bash lab/witness/verify-all.sh
# Signs policy-P{1,2,3}.json with the Witness key and verifies each W-* scenario (artifact my-app).
set -uo pipefail
KEY=${KEY:-$HOME/witness-lab/witness.key}
W=results/lab-20261215/witness; L=lab/witness; O=$W/verify
mkdir -p "$O"
{ witness version; witness verify --help; } > "$O/help.txt" 2>&1
python3 $L/make_policies.py "$W" $L/witness.pub
for P in P1 P2 P3; do
  witness sign -f $L/policy-$P.json -k "$KEY" -o $L/policy-$P.signed.json || exit 1
done
: > "$O/summary.txt"
for P in P1 P2 P3; do
  for S in W-Kplus W-A4a W-cache; do
    A=(-a $W/$S/witness-build.json)
    [ $P = P3 ] && A+=(-a $W/$S/witness-actions-dirhash.json)
    witness verify -p $L/policy-$P.signed.json -k $L/witness.pub -f $W/$S/my-app "${A[@]}" > "$O/$P-$S.txt" 2>&1
    rc=$?; echo "$P $S exit=$rc" | tee -a "$O/summary.txt"
  done
done
