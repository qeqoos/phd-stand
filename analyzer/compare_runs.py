"""Порівняння двох прогонів аналізатора: спільні колонки CSV мають збігатися рядок у рядок.

python3 analyzer/compare_runs.py <старий каталог> <новий каталог> [--ignore-col c1,c2]

Для кожного CSV порівнюються лише колонки, наявні в обох файлах (нові колонки нової версії
не впливають). Рядки зіставляються за порядком (вихід детермінований). У summary.json
ігноруються `generated`, `raw_fetch`, `analyzer_version`, а також ключі, що починаються з `rq2_`
(їх зміна — мета 0.2.2) і нові ключі.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

CSVS = ["workflows.csv", "uses.csv", "uses_nested.csv", "repo_workflows.csv", "run_net.csv",
        "pins_reachability.csv"]
SUMMARY_IGNORE = {"generated", "raw_fetch", "analyzer_version", "snapshot"}


def read(p: Path):
    with open(p, newline="") as f:
        r = csv.DictReader(f)
        return r.fieldnames or [], list(r)


def cmp_csv(a: Path, b: Path, ignore: set) -> list:
    fa, ra = read(a)
    fb, rb = read(b)
    common = [c for c in fa if c in fb and c not in ignore]
    out = [f"{a.name}: rows {len(ra)} vs {len(rb)}; common cols {len(common)}; "
           f"new cols {len([c for c in fb if c not in fa])}; dropped cols {[c for c in fa if c not in fb]}"]
    if len(ra) != len(rb):
        out.append(f"  ROW COUNT DIFFERS")
    diffs = 0
    for i, (x, y) in enumerate(zip(ra, rb)):
        for c in common:
            if x[c] != y[c]:
                diffs += 1
                if diffs <= 20:
                    out.append(f"  row {i + 2} col {c}: {x[c][:80]!r} -> {y[c][:80]!r}")
    out.append(f"  differing cells: {diffs}")
    return out


def walk(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in a:
            if k in SUMMARY_IGNORE or k.startswith("rq2_"):
                continue
            if k not in b:
                yield f"{path}/{k}: missing in new"
                continue
            yield from walk(a[k], b[k], f"{path}/{k}")
    elif a != b:
        yield f"{path}: {str(a)[:100]} -> {str(b)[:100]}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("old", type=Path)
    ap.add_argument("new", type=Path)
    ap.add_argument("--ignore-col", default="checked_at")
    args = ap.parse_args(argv)
    ignore = set(filter(None, args.ignore_col.split(",")))
    lines, bad = [], False
    for name in CSVS:
        a, b = args.old / name, args.new / name
        if a.exists() and b.exists():
            res = cmp_csv(a, b, ignore)
            bad |= not res[-1].endswith(": 0") or "ROW COUNT DIFFERS" in "".join(res)
            lines += res
    sa = json.loads((args.old / "summary.json").read_text())
    sb = json.loads((args.new / "summary.json").read_text())
    sd = list(walk(sa, sb))
    lines.append(f"summary.json (без generated/raw_fetch/analyzer_version/snapshot/rq2_*): {len(sd)} відмінностей")
    lines += ["  " + x for x in sd[:40]]
    bad |= bool(sd)
    print("\n".join(lines))
    print("RESULT:", "DIFFERENT" if bad else "IDENTICAL (common columns)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
