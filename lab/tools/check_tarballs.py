#!/usr/bin/env python3
"""Compare every attested action tree with the GitHub tarball of its commit (P2 RQ3).

  python3 lab/tools/check_tarballs.py results/lab-<d>/Kplus/statement.json > .../tarballs.csv

The commit is the attested `sha` if present (pin/lockfile); otherwise the ref is
resolved now with `gh api repos/<o>/<r>/commits/<ref>` - run this right after the
build, before any tag moves. equal=True means the runner unpacked exactly the
commit tarball (evidence for the "tree digest depends on the runner" limitation).
"""
import csv
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tree_from_tarball as tft  # noqa: E402


def main():
    d = json.load(open(sys.argv[1]))
    pred = d.get("predicate", d)
    w = csv.writer(sys.stdout)
    w.writerow(["uses", "commit", "commit_source", "attested", "tarball", "equal"])
    for a in pred["actions"]:
        name, _, ref = a["uses"].rpartition("@")
        sha, src = a.get("sha"), a.get("sha_source")
        if not sha:
            sha = subprocess.run(["gh", "api", "repos/%s/commits/%s" % (name, ref), "--jq", ".sha"],
                                 capture_output=True, text=True, check=True).stdout.strip()
            src = "resolved_now"
        t = tft.digest_tar(tft.fetch(name, sha))["digest"]
        w.writerow([a["uses"], sha, src, a["tree"]["digest"], t, t == a["tree"]["digest"]])


if __name__ == "__main__":
    main()
