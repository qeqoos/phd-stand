#!/usr/bin/env python3
"""Build data.bi_cfg for lab/policy/build_inputs.rego from verified K+ statements.

  python3 lab/tools/make_policy_data.py --from results/lab-<d>/Kplus/statement.json \
      [--cache-mode deny|trusted] [--trusted-cache cache-saved.json ...] \
      [--require-lockfile --lockfile-sha256 HEX --commit-digests digests.jsonl] \
      [--allow-tarball qeqoos/lab-action@v1=<sha>] --out lab/policy/data.Kplus.json

Inputs must come from `gh attestation verify` (lab/verify.sh writes them), so
the allowlist is itself backed by a signature. --allow-tarball adds a digest
computed from the GitHub tarball (tree_from_tarball.py), independent of runners.
"""
import argparse
import json
import os
import subprocess
import sys

PT = "https://github.com/qeqoos/phd-stand/lab/spec/build-inputs/v0.1"
TOOLS = os.path.dirname(os.path.abspath(__file__))


def load_pred(path):
    d = json.load(open(path))
    if isinstance(d, list):  # raw gh attestation verify --format json
        d = d[0]["verificationResult"]["statement"]
    return d.get("predicate", d)


def tarball_digest(spec):
    out = subprocess.run([sys.executable, os.path.join(TOOLS, "tree_from_tarball.py"), spec],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out.splitlines()[-1])["digest"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="src", action="append", default=[], help="verified K+ statement/predicate JSON")
    ap.add_argument("--cache-mode", default="deny", choices=["deny", "trusted"])
    ap.add_argument("--trusted-cache", action="append", default=[], help="cache-saved.json from lab-cache-writer (verified)")
    ap.add_argument("--require-lockfile", action="store_true")
    ap.add_argument("--lockfile-sha256", default="")
    ap.add_argument("--commit-digests", help="JSONL from tree_from_tarball.py for lockfile commits")
    ap.add_argument("--commit", action="append", default=[], help="owner/repo@sha: compute digest from tarball now")
    ap.add_argument("--lockfile", help="actions.lock: tarball digests for every locked commit of --lock-workflow")
    ap.add_argument("--lock-workflow", default=".github/workflows/lab-build-lock.yml")
    ap.add_argument("--allow-tarball", action="append", default=[], help="uses=owner/repo@sha")
    ap.add_argument("--allowed-download", action="append", default=[])
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    allowed, gens, runners = {}, set(), set()
    for p in map(load_pred, a.src):
        gens.add(p["generator"]["sha256"])
        if p["runner"].get("version"):
            runners.add(p["runner"]["version"])
        for x in p["actions"]:
            allowed.setdefault(x["uses"], set()).add(x["tree"]["digest"])
    for spec in a.allow_tarball:
        uses, _, at = spec.partition("=")
        allowed.setdefault(uses, set()).add(tarball_digest(at))

    trusted = []
    for t in a.trusted_cache:
        d = json.load(open(t))
        trusted.append({"key": d["key"], "digest": d["content"]["digest"], "run_id": d.get("run_id")})

    commit_digests = {}
    if a.commit_digests:
        for line in open(a.commit_digests):
            if line.strip():
                r = json.loads(line)
                commit_digests[r["spec"].rpartition("@")[2]] = r["digest"]
    if a.lockfile:
        sys.path.insert(0, os.path.join(TOOLS, "..", "build-inputs"))
        import gen
        text = open(a.lockfile).read()
        _, wfs, deps = gen.parse_lockfile(text)
        todo, seen = list(wfs.get(a.lock_workflow) or []), []
        while todo:
            k = todo.pop(0)
            if k not in seen:
                seen.append(k)
                todo.extend((deps.get(k) or {}).get("uses") or [])
        for k in seen:
            o, r, _ = gen.split_uses(k)
            c = (deps.get(k) or {}).get("commit", "").replace("sha1-", "")
            if c:
                a.commit.append("%s/%s@%s" % (o, r, c))
        if not a.lockfile_sha256:
            import hashlib
            a.lockfile_sha256 = hashlib.sha256(text.encode()).hexdigest()
    for spec in sorted(set(a.commit)):
        commit_digests[spec.rpartition("@")[2]] = tarball_digest(spec)
        print("commit %s -> %s" % (spec, commit_digests[spec.rpartition("@")[2]]))

    cfg = {"predicate_type": PT, "allowed_generators": sorted(gens),
           "allowed_runner_versions": sorted(runners),
           "allowed_actions": {k: sorted(v) for k, v in sorted(allowed.items())},
           "cache_mode": a.cache_mode, "trusted_caches": trusted,
           "allowed_downloads": a.allowed_download,
           "require_lockfile": a.require_lockfile, "expected_lockfile_sha256": a.lockfile_sha256,
           "commit_digests": commit_digests,
           "_sources": a.src + a.trusted_cache}
    json.dump({"bi_cfg": cfg}, open(a.out, "w"), indent=2, sort_keys=True)
    print("wrote %s: %d actions, generators=%d, cache_mode=%s, require_lockfile=%s" % (
        a.out, len(allowed), len(gens), a.cache_mode, a.require_lockfile))


if __name__ == "__main__":
    main()
