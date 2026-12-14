#!/usr/bin/env python3
"""bi-tree-v1 digest of an action at a commit, computed from the GitHub tarball,
independently of the runner (P2 RQ3).

  python3 lab/tools/tree_from_tarball.py qeqoos/lab-action@<sha> [...]
  python3 lab/tools/tree_from_tarball.py --file x.tar.gz

The runner downloads the same tarball (api.github.com/repos/<o>/<r>/tarball/<ref>),
extracts it and drops the top directory; if this digest equals the one in the
attestation, the attested tree is exactly the commit's tarball. Used for
(1) building the allowlist without trusting a runner and (2) the "lockfile was
effective" rule: digest(lockfile commit) == attested digest.
Needs network (run on the verifier's machine); `gh` auth is used if present.
"""
import argparse
import io
import json
import os
import sys
import tarfile
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "build-inputs"))
import bitree  # noqa: E402


def fetch(owner_repo, ref):
    url = "https://codeload.github.com/%s/tar.gz/%s" % (owner_repo, ref)
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


def digest_tar(data):
    records = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
        for m in tf.getmembers():
            parts = m.name.split("/", 1)
            if len(parts) < 2 or not parts[1] or m.isdir():
                continue  # top directory, directories
            if m.type in (tarfile.XHDTYPE, tarfile.XGLTYPE):
                continue
            rel = parts[1].rstrip("/").encode()
            if m.issym():
                records.append((rel, bitree.record_link(rel, m.linkname.encode()), 0))
            elif m.isfile():
                content = tf.extractfile(m).read()
                records.append((rel, bitree.record_file(rel, content, m.mode & 0o111), len(content)))
            elif m.islnk():
                raise bitree.TreeError("hard link in tarball: %s" % m.name)
            else:
                raise bitree.TreeError("unsupported member: %s" % m.name)
    return bitree.finish(records)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("specs", nargs="*", help="owner/repo@ref")
    ap.add_argument("--file")
    a = ap.parse_args()
    if a.file:
        print(json.dumps({"file": a.file, **digest_tar(open(a.file, "rb").read())}))
    for s in a.specs:
        name, _, ref = s.rpartition("@")
        print(json.dumps({"spec": s, **digest_tar(fetch(name, ref))}))


if __name__ == "__main__":
    main()
