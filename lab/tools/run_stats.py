#!/usr/bin/env python3
"""Overhead of build-inputs (P2 RQ3) from GitHub run data, on the Mac (gh).

  python3 lab/tools/run_stats.py --workflow lab-build.yml --title-prefix "lab-build perf" \
      --out results/lab-<date>/perf

For every completed run whose title starts with the prefix: job and step
durations (gh run view --json jobs; second resolution), gen_ms and sizes from
SUMMARY lines of the log. Groups by bi=true/false (from run-name), medians.
Writes runs.csv and summary.json.
"""
import argparse
import csv
import datetime as dt
import json
import os
import re
import statistics
import subprocess


def gh(*args):
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


def secs(a, b):
    if not a or not b:
        return None
    f = lambda s: dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    return (f(b) - f(a)).total_seconds()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workflow", default="lab-build.yml")
    ap.add_argument("--title-prefix", default="lab-build perf")
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    runs = json.loads(gh("run", "list", "--workflow", a.workflow, "-L", str(a.limit),
                         "--json", "databaseId,displayTitle,status,conclusion"))
    rows = []
    for r in runs:
        if not r["displayTitle"].startswith(a.title_prefix) or r["status"] != "completed":
            continue
        rid = str(r["databaseId"])
        v = json.loads(gh("run", "view", rid, "--json", "jobs"))
        job = v["jobs"][0]
        steps = {s["name"]: secs(s.get("startedAt"), s.get("completedAt")) for s in job["steps"]}
        log = gh("run", "view", rid, "--log")
        m = lambda pat: (re.search(pat, log) or [None, None])[1]
        rows.append({
            "run_id": rid, "title": r["displayTitle"], "conclusion": r["conclusion"],
            "bi": "bi=true" in r["displayTitle"],
            "job_s": secs(job.get("startedAt"), job.get("completedAt")),
            "gen_step_s": steps.get("Generate build-inputs predicate"),
            "attest_bi_step_s": steps.get("Attest build-inputs"),
            "attest_prov_step_s": steps.get("Attest provenance (standard)"),
            "cache_record_step_s": steps.get("Record cache (build-inputs)"),
            "gen_ms": m(r"gen_ms=([\d.]+)"),
            "predicate_bytes": m(r"predicate_bytes=(\d+) bundle"),
            "bundle_bytes": m(r"bundle_bytes=(\d+)"),
            "runner_version": m(r"runner_version=(\S+)"),
        })
    with open(os.path.join(a.out, "runs.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]) if rows else ["run_id"])
        w.writeheader()
        w.writerows(rows)

    def med(group, k):
        xs = [float(x[k]) for x in group if x.get(k) not in (None, "")]
        return {"n": len(xs), "median": statistics.median(xs) if xs else None,
                "min": min(xs) if xs else None, "max": max(xs) if xs else None}

    ok = [x for x in rows if x["conclusion"] == "success"]
    on, off = [x for x in ok if x["bi"]], [x for x in ok if not x["bi"]]
    s = {"runs": len(rows), "success": len(ok),
         "job_s_bi_on": med(on, "job_s"), "job_s_bi_off": med(off, "job_s"),
         "gen_ms": med(on, "gen_ms"), "gen_step_s": med(on, "gen_step_s"),
         "attest_bi_step_s": med(on, "attest_bi_step_s"), "attest_prov_step_s": med(ok, "attest_prov_step_s"),
         "predicate_bytes": med(on, "predicate_bytes"), "bundle_bytes": med(on, "bundle_bytes"),
         "runner_versions": sorted({x["runner_version"] for x in on if x["runner_version"]})}
    if s["job_s_bi_on"]["median"] is not None and s["job_s_bi_off"]["median"] is not None:
        s["job_overhead_s_median_diff"] = s["job_s_bi_on"]["median"] - s["job_s_bi_off"]["median"]
    json.dump(s, open(os.path.join(a.out, "summary.json"), "w"), indent=2)
    print(json.dumps(s, indent=2))


if __name__ == "__main__":
    main()
