#!/usr/bin/env python3
"""Record one cache restore for build-inputs/v0.1 (P2 RQ3).

Called in a `run:` step right after actions/cache/restore (always, also when
the restore step was skipped), before the build can change the restored files:

  python3 lab/build-inputs/cache_record.py --key K --path P \
      --outcome "${{ steps.restore.outcome }}" \
      --hit "${{ steps.restore.outputs.cache-hit }}" \
      --matched-key "${{ steps.restore.outputs.cache-matched-key }}"

Appends one JSON line to $RUNNER_TEMP/build-inputs/caches.jsonl.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bitree  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", required=True)
    ap.add_argument("--path", required=True)
    ap.add_argument("--outcome", required=True, help="steps.<id>.outcome: success|failure|cancelled|skipped")
    ap.add_argument("--hit", default="")
    ap.add_argument("--matched-key", default="")
    ap.add_argument("--action", default="actions/cache/restore")
    a = ap.parse_args()
    rec = {"action": a.action, "key": a.key, "path": a.path, "outcome": a.outcome,
           "hit": a.hit == "true", "matched_key": a.matched_key or None, "content": None}
    if a.outcome == "success" and a.matched_key and os.path.isdir(a.path):
        rec["content"] = bitree.tree_digest(a.path)
    d = os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), "build-inputs")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "caches.jsonl"), "a") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")
    print("SUMMARY cache_record %s" % json.dumps(rec, sort_keys=True))


if __name__ == "__main__":
    main()
