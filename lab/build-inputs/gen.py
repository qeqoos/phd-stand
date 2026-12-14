#!/usr/bin/env python3
"""Generator of the build-inputs/v0.1 predicate (P2 RQ3).

Run as a `run:` step at the end of the job, after every build step and before
`actions/attest` (the runner removes _work/_actions when the job ends).
Writes the predicate (not the whole in-toto statement: actions/attest@v4 wraps
it, `predicate-type` + `predicate-path`). Standard library only.

Inputs:
  * _work/_actions/<owner>/<repo>/<ref>  - every action the runner downloaded
    for this job, including nested actions of composite actions;
  * .github/workflows/actions.lock at GITHUB_WORKFLOW_SHA (read from git, not
    from the working copy, which the build may have changed);
  * $RUNNER_TEMP/build-inputs/caches.jsonl     (cache_record.py)
  * $RUNNER_TEMP/build-inputs/downloads.jsonl  (lab/bin/fetch)
Format: lab/spec/build-inputs-v0.1.md.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bitree  # noqa: E402

PREDICATE_TYPE = "https://github.com/qeqoos/phd-stand/lab/spec/build-inputs/v0.1"
VERSION = "0.1.0"
LOCK_PATH = ".github/workflows/actions.lock"
HEX40 = re.compile(r"^[0-9a-f]{40}$")


def env(name, default=None):
    return os.environ.get(name, default)


def generator_info():
    here = os.path.dirname(os.path.abspath(__file__))
    files = {}
    for name in ("gen.py", "bitree.py"):
        with open(os.path.join(here, name), "rb") as f:
            files[name] = hashlib.sha256(f.read()).hexdigest()
    combined = hashlib.sha256("".join("%s %s\n" % kv for kv in sorted(files.items())).encode()).hexdigest()
    return {"name": "bi-gen", "version": VERSION, "sha256": combined, "files": files}


def runner_root():
    ws = env("RUNNER_WORKSPACE")  # <root>/_work/<repo>
    return os.path.dirname(os.path.dirname(ws)) if ws else None


def runner_version():
    root = runner_root()
    if root:
        listener = os.path.join(root, "bin", "Runner.Listener")
        if os.path.exists(listener):
            try:
                out = subprocess.run([listener, "--version"], capture_output=True, text=True, timeout=20)
                v = out.stdout.strip().splitlines()
                if out.returncode == 0 and v:
                    return v[-1].strip()
            except (OSError, subprocess.TimeoutExpired):
                pass
    return env("ImageVersion")  # github-hosted image version, if any


def actions_dir():
    ws = env("RUNNER_WORKSPACE")
    return os.path.join(os.path.dirname(ws), "_actions") if ws else None


def list_action_dirs(root):
    """<owner>/<repo>/<ref> directories. A ref containing '/' (a branch such as
    feature/x) becomes nested directories; its whole subtree is still hashed,
    but the recorded ref is only the first segment (known limitation, v0.1)."""
    out = []
    if not root or not os.path.isdir(root):
        return out
    for owner in sorted(os.listdir(root)):
        op = os.path.join(root, owner)
        if owner.startswith("_") or not os.path.isdir(op):
            continue
        for repo in sorted(os.listdir(op)):
            rp = os.path.join(op, repo)
            if not os.path.isdir(rp):
                continue
            for ref in sorted(os.listdir(rp)):
                p = os.path.join(rp, ref)
                if os.path.isdir(p) and not os.path.islink(p):  # skip <ref>.completed markers
                    out.append((owner, repo, ref, p))
    return out


def unq(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        return s[1:-1]
    return s


def parse_lockfile(text):
    """Minimal parser for the machine-generated gh actions-lock format (v0.0.x)."""
    version, workflows, deps = None, {}, {}
    section = cur_wf = cur_dep = None
    in_uses = False
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        ind = len(line) - len(line.lstrip(" "))
        s = line.strip()
        if ind == 0:
            k, _, v = s.partition(":")
            section = k if not v.strip() else None
            if k == "version":
                version = unq(v)
            continue
        if section == "workflows":
            if s.startswith("- ") and cur_wf is not None:
                workflows[cur_wf].append(unq(s[2:]))
            else:
                k, _, v = s.rpartition(":")
                cur_wf = unq(k)
                workflows[cur_wf] = []
        elif section == "dependencies":
            if ind <= 4 and not s.startswith("- "):
                cur_dep = unq(s.rstrip(":"))
                deps[cur_dep] = {"uses": []}
                in_uses = False
            elif s.startswith("- ") and in_uses and cur_dep:
                deps[cur_dep]["uses"].append(unq(s[2:]))
            elif cur_dep:
                k, _, v = s.partition(":")
                in_uses = k.strip() == "uses"
                if not in_uses:
                    deps[cur_dep][k.strip()] = unq(v)
    return version, workflows, deps


def split_uses(u):
    name, _, ref = u.rpartition("@")
    parts = name.split("/")
    return parts[0].lower(), (parts[1].lower() if len(parts) > 1 else ""), ref


def read_lockfile(workflow_path):
    ws, sha = env("GITHUB_WORKSPACE"), env("GITHUB_WORKFLOW_SHA") or env("GITHUB_SHA")
    if not ws or not sha:
        return None, {}
    p = subprocess.run(["git", "-C", ws, "show", "%s:%s" % (sha, LOCK_PATH)], capture_output=True)
    if p.returncode != 0:
        return None, {}
    data = p.stdout
    version, workflows, deps = parse_lockfile(data.decode("utf-8", "replace"))
    entries = workflows.get(workflow_path)
    # closure: workflow entries + transitive `uses` of each dependency
    closure, todo = [], list(entries or [])
    while todo:
        k = todo.pop(0)
        if k in closure:
            continue
        closure.append(k)
        todo.extend((deps.get(k) or {}).get("uses") or [])
    commits = {}
    for k in closure:
        d = deps.get(k) or {}
        c = (d.get("commit") or "").replace("sha1-", "")
        if c:
            o, r, _ = split_uses(k)
            commits[(o, r, d.get("ref") or split_uses(k)[2])] = c
            commits[(o, r, split_uses(k)[2])] = c
    info = {"path": LOCK_PATH, "sha256": hashlib.sha256(data).hexdigest(), "format_version": version,
            "commit": sha, "workflow_onboarded": entries is not None,
            "workflow_entries": entries or [], "closure": closure}
    return info, commits


def read_jsonl(path):
    out = []
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="predicate JSON path")
    ap.add_argument("--actions-dir", help="override _work/_actions (tests)")
    a = ap.parse_args()
    t0 = time.monotonic()

    wf_ref = env("GITHUB_WORKFLOW_REF", "")  # owner/repo/.github/workflows/x.yml@refs/heads/main
    wf_path = ""
    if "/.github/" in wf_ref:
        wf_path = ".github/" + wf_ref.split("/.github/", 1)[1].rsplit("@", 1)[0]
    lock, lock_commits = read_lockfile(wf_path)

    actions = []
    for owner, repo, ref, path in list_action_dirs(a.actions_dir or actions_dir()):
        tree = bitree.tree_digest(path)
        key = (owner.lower(), repo.lower(), ref)
        if HEX40.match(ref):
            sha, src = ref, "pin"
        elif key in lock_commits:
            sha, src = lock_commits[key], "lockfile"
        else:
            sha, src = None, None
        actions.append({"uses": "%s/%s@%s" % (owner, repo, ref), "tree": tree, "sha": sha, "sha_source": src})

    tmp = os.path.join(env("RUNNER_TEMP", "/tmp"), "build-inputs")
    pred = {
        "generator": generator_info(),
        "runner": {"version": runner_version(), "os": env("RUNNER_OS"), "arch": env("RUNNER_ARCH"),
                   "environment": env("RUNNER_ENVIRONMENT"), "name": env("RUNNER_NAME")},
        "workflow": {"path": wf_path, "ref": wf_ref, "sha": env("GITHUB_WORKFLOW_SHA"), "job": env("GITHUB_JOB"),
                     "run_id": env("GITHUB_RUN_ID"), "run_attempt": env("GITHUB_RUN_ATTEMPT"),
                     "event": env("GITHUB_EVENT_NAME"), "repository": env("GITHUB_REPOSITORY"),
                     "commit": env("GITHUB_SHA")},
        "actions": actions,
        "lockfile": lock,
        "caches": read_jsonl(os.path.join(tmp, "caches.jsonl")),
        "downloads": read_jsonl(os.path.join(tmp, "downloads.jsonl")),
    }
    pred["generator"]["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
    with open(a.out, "w") as f:
        json.dump(pred, f, indent=2, sort_keys=True)
    for x in actions:
        print("SUMMARY action %s tree=%s files=%d sha=%s(%s)" % (
            x["uses"], x["tree"]["digest"], x["tree"]["files"], x["sha"], x["sha_source"]))
    print("SUMMARY lockfile=%s onboarded=%s" % (lock and lock["sha256"], lock and lock["workflow_onboarded"]))
    for c in pred["caches"]:
        print("SUMMARY cache key=%s outcome=%s hit=%s content=%s" % (
            c.get("key"), c.get("outcome"), c.get("hit"), (c.get("content") or {}).get("digest")))
    print("SUMMARY runner_version=%s gen_ms=%s predicate_bytes=%d" % (
        pred["runner"]["version"], pred["generator"]["elapsed_ms"], os.path.getsize(a.out)))


if __name__ == "__main__":
    main()
