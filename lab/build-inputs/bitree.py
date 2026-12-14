"""bi-tree-v1: deterministic content digest of a directory tree (P2 RQ3).

Algorithm (see lab/spec/build-inputs-v0.1.md, section "Tree digest"):
  * walk the tree with lstat, never follow symlinks; directories are not
    entries (empty directories do not affect the digest, as in git);
  * every entry gets a relative POSIX path (UTF-8 bytes, "/" separator);
  * regular file -> b"f <x> <path>\\0<sha256(content) hex>\\n", x = 1 if any
    execute bit is set, else 0 (git keeps only 644/755, and extraction under
    different umasks changes the other bits);
  * symlink      -> b"l 0 <path>\\0<sha256(target bytes) hex>\\n";
  * any other type (fifo, socket, device) -> error (fail closed);
  * records sorted bytewise by path; digest = sha256(concatenation).
Only the Python standard library is used, so the runner needs nothing extra.
"""
import hashlib
import os
import stat

ALG = "bi-tree-v1"


class TreeError(Exception):
    pass


def record_file(path_bytes, data, executable):
    return b"f %d %s\0%s\n" % (1 if executable else 0, path_bytes,
                               hashlib.sha256(data).hexdigest().encode())


def record_link(path_bytes, target_bytes):
    return b"l 0 %s\0%s\n" % (path_bytes, hashlib.sha256(target_bytes).hexdigest().encode())


def finish(records):
    """records: list of (path_bytes, record_bytes, size)."""
    records.sort(key=lambda r: r[0])
    h = hashlib.sha256()
    for _, rec, _ in records:
        h.update(rec)
    return {"alg": ALG, "digest": "sha256:" + h.hexdigest(),
            "files": len(records), "bytes": sum(r[2] for r in records)}


def tree_digest(root):
    root = os.fsencode(root)
    if not os.path.isdir(root):
        raise TreeError("not a directory: %r" % root)
    records = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        # os.walk lists symlinks to directories in dirnames; treat them as entries
        for name in list(dirnames) + filenames:
            full = os.path.join(dirpath, name)
            st = os.lstat(full)
            rel = os.path.relpath(full, root).replace(os.sep.encode(), b"/")
            if stat.S_ISDIR(st.st_mode):
                continue
            if stat.S_ISLNK(st.st_mode):
                target = os.readlink(full)
                records.append((rel, record_link(rel, target), 0))
            elif stat.S_ISREG(st.st_mode):
                with open(full, "rb") as f:
                    data = f.read()
                records.append((rel, record_file(rel, data, st.st_mode & 0o111), len(data)))
            else:
                raise TreeError("unsupported file type: %r" % full)
    return finish(records)


if __name__ == "__main__":
    import json
    import sys
    for p in sys.argv[1:]:
        print(json.dumps({"path": p, **tree_digest(p)}))
