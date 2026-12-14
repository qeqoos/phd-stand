#!/usr/bin/env python3
"""Step 0 (P2 RQ3): presence of GitHub Actions workflow lockfiles in build commits.

Offline: reads tree objects from the netcache bare repos (git ls-tree), no network.
Inputs : <analysis>/workflows.csv (one row per package: repository, git_commit,
         workflow_path, build_time_rekor), <netcache>/git-commits/<owner>__<repo>.git
Output : <out>/lockfiles_commits.csv (per build commit), <out>/lockfiles_packages.csv
         (per package), <out>/summary.json
Does not modify analyzer/ or existing results/.
"""
import argparse, csv, json, subprocess, datetime, collections, os, sys

GA = datetime.datetime(2026, 10, 28, tzinfo=datetime.timezone.utc)
PREVIEW = datetime.datetime(2026, 10, 14, tzinfo=datetime.timezone.utc)
LOCK = ".github/workflows/actions.lock"

def git(repo, *args):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr.strip()

def scan_commit(repo, commit):
    if not os.path.isdir(repo):
        return dict(tree_status="no_repo")
    rc, out, _ = git(repo, "cat-file", "-t", commit)
    if rc != 0 or out.strip() != "commit":
        return dict(tree_status="no_commit")
    rc, out, err = git(repo, "ls-tree", "-r", "--full-tree", commit, "--", ".github")
    if rc != 0:
        return dict(tree_status="ls_tree_error:" + err[:80])
    lock_blob, other = "", []
    for line in out.splitlines():
        meta, path = line.split("\t", 1)
        if path == LOCK:
            lock_blob = meta.split()[2]
        elif path.endswith(".lock") or "actions-lock" in path or path.endswith("actions.lock"):
            other.append(path)
    return dict(tree_status="ok", has_lockfile=bool(lock_blob), lock_blob=lock_blob,
                other_lock_like=";".join(other))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--analysis", required=True)
    ap.add_argument("--netcache", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    rows = list(csv.DictReader(open(os.path.join(a.analysis, "workflows.csv"))))
    os.makedirs(a.out, exist_ok=True)
    commits = {}
    for r in rows:
        key = (r["repository"], r["git_commit"])
        if key in commits:
            continue
        owner_repo = r["repository"].rstrip("/").split("github.com/")[-1]
        repo = os.path.join(a.netcache, "git-commits", owner_repo.replace("/", "__") + ".git")
        commits[key] = scan_commit(repo, r["git_commit"])
    ck = ["repository", "git_commit", "tree_status", "has_lockfile", "lock_blob", "other_lock_like"]
    with open(os.path.join(a.out, "lockfiles_commits.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, ck); w.writeheader()
        for (repo, c), v in sorted(commits.items()):
            w.writerow({"repository": repo, "git_commit": c, **{k: v.get(k, "") for k in ck[2:]}})
    pk = ["package", "version", "repository", "git_commit", "workflow_path", "build_time_rekor",
          "after_preview", "after_ga", "tree_status", "has_lockfile"]
    out_rows = []
    for r in rows:
        v = commits[(r["repository"], r["git_commit"])]
        t = datetime.datetime.fromisoformat(r["build_time_rekor"]) if r["build_time_rekor"] else None
        out_rows.append({**{k: r[k] for k in pk[:6]},
                         "after_preview": t >= PREVIEW if t else "",
                         "after_ga": t >= GA if t else "",
                         "tree_status": v["tree_status"], "has_lockfile": v.get("has_lockfile", "")})
    with open(os.path.join(a.out, "lockfiles_packages.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, pk); w.writeheader(); w.writerows(out_rows)
    ok = [x for x in out_rows if x["tree_status"] == "ok"]
    lk = [x for x in ok if x["has_lockfile"]]
    wf = lambda xs: len({(x["repository"], x["git_commit"], x["workflow_path"]) for x in xs})
    s = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "analysis": a.analysis, "lock_path": LOCK,
        "packages_total": len(out_rows), "workflows_total": wf(out_rows),
        "commits_total": len(commits),
        "tree_status": dict(collections.Counter(v["tree_status"] for v in commits.values())),
        "packages_tree_ok": len(ok), "workflows_tree_ok": wf(ok),
        "packages_after_preview": sum(1 for x in ok if x["after_preview"] is True),
        "packages_after_ga": sum(1 for x in ok if x["after_ga"] is True),
        "workflows_after_ga": wf([x for x in ok if x["after_ga"] is True]),
        "packages_with_lockfile": len(lk), "workflows_with_lockfile": wf(lk),
        "commits_with_lockfile": sum(1 for v in commits.values() if v.get("has_lockfile")),
        "packages_with_lockfile_after_ga": sum(1 for x in lk if x["after_ga"] is True),
        "workflows_with_lockfile_after_ga": wf([x for x in lk if x["after_ga"] is True]),
        "commits_other_lock_like": sum(1 for v in commits.values() if v.get("other_lock_like")),
        "build_time_min": min(x["build_time_rekor"] for x in out_rows),
        "build_time_max": max(x["build_time_rekor"] for x in out_rows),
    }
    json.dump(s, open(os.path.join(a.out, "summary.json"), "w"), indent=2)
    print(json.dumps(s, indent=2))

if __name__ == "__main__":
    main()
