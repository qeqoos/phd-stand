#!/usr/bin/env python3
"""Step 0b: does actions.lock cover the build workflow? Compare with analyzer uses.
Reads results/lockfiles-<date>/{lockfiles_packages.csv,raw/*.actions.lock} and the
analysis workflows.csv/uses.csv; writes lockfile_coverage.csv next to them."""
import csv, sys, os, yaml, glob, json
out, analysis = sys.argv[1], sys.argv[2]
pk = [x for x in csv.DictReader(open(f"{out}/lockfiles_packages.csv")) if x["has_lockfile"] == "True"]
wf = {(r["package"], r["version"]): r for r in csv.DictReader(open(f"{analysis}/workflows.csv"))}
uses = {}
for u in csv.DictReader(open(f"{analysis}/uses.csv")):
    uses.setdefault((u.get("repository"), u.get("git_commit"), u.get("workflow_path")), []).append(u)
rows = []
for p in pk:
    o = p["repository"].split("github.com/")[1].replace("/", "__")
    lf = yaml.safe_load(open(f"{out}/raw/{o}__{p['git_commit'][:12]}.actions.lock"))
    w = (lf.get("workflows") or {})
    listed = p["workflow_path"] in w
    entries = w.get(p["workflow_path"]) or []
    deps = lf.get("dependencies") or {}
    trans = sum(len((deps.get(e) or {}).get("uses") or []) for e in entries)
    a = wf[(p["package"], p["version"])]
    rows.append(dict(package=p["package"], version=p["version"], repository=p["repository"],
        git_commit=p["git_commit"], workflow_path=p["workflow_path"], build_time_rekor=p["build_time_rekor"],
        lock_version=lf.get("version"), lock_workflows=len(w), build_wf_listed=listed,
        build_wf_entries=len(entries), build_wf_transitive=trans,
        an_uses_remote=a["uses_remote"], an_n_sha=a["n_sha"], an_mutable_remote=a["mutable_remote"],
        an_tot_mutable_remote=a["tot_mutable_remote"], an_cache_definite=a["tot_cache_definite"],
        an_publish_jobs=a["publish_jobs"]))
k = list(rows[0])
with open(f"{out}/lockfile_coverage.csv", "w", newline="") as f:
    wr = csv.DictWriter(f, k); wr.writeheader(); wr.writerows(rows)
for r in rows: print({x: r[x] for x in ["package","workflow_path","lock_workflows","build_wf_listed","build_wf_entries","build_wf_transitive","an_uses_remote","an_n_sha","an_mutable_remote","an_tot_mutable_remote","an_cache_definite"]})
