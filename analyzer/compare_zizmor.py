#!/usr/bin/env python3
"""П. 6: zizmor (unpinned-uses, cache-poisoning) на унікальних workflow корпусу vs аналізатор.

  python3 analyzer/compare_zizmor.py <corpus> --analysis <dir> [--zizmor zizmor] [--out <dir>]

Кроки: по одному файлу на унікальний workflow_sha256 -> `zizmor --offline --format json`
(політика unpinned-uses: "*": hash-pin — як у аналізаторі, будь-що не-SHA незакріплене) ->
зіставлення на рівні `uses:` (файл + рядок) і на рівні workflow. Лише рівень 0 (zizmor не
розгортає composite / reusable офлайн), тож порівняння — з колонками етапу 1.
Вихід: <out>/zizmor_findings.csv, zizmor_compare.json.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

CFG = 'rules:\n  unpinned-uses:\n    config:\n      policies:\n        "*": hash-pin\n'
AUDITS = ("unpinned-uses", "cache-poisoning")


def run_zizmor(files: list, zizmor: str, cfg: Path) -> list:
    out = []
    for i in range(0, len(files), 200):  # обмеження довжини командного рядка
        p = subprocess.run([zizmor, "--offline", "--config", str(cfg), "--format", "json", "--no-exit-codes",
                            *map(str, files[i:i + 200])], capture_output=True, text=True)
        if p.returncode not in (0,):
            raise RuntimeError(p.stderr[-500:])
        out.extend(json.loads(p.stdout or "[]"))
    return out


def primary(f: dict):
    for loc in f["locations"]:
        if loc["symbolic"].get("kind") == "Primary":
            return (Path(loc["symbolic"]["key"]["Local"]["verbatim_path"]).stem,
                    loc["concrete"]["location"]["start_point"]["row"] + 1,
                    loc["concrete"].get("feature", "").strip())
    return None


def confusion(a: set, b: set, universe: set) -> dict:
    tp, fp, fn = len(a & b), len(a - b), len(b - a)
    return {"both": tp, "analyzer_only": fp, "zizmor_only": fn, "neither": len(universe - a - b),
            "agreement_pct": round(100 * (len(universe) - fp - fn) / len(universe), 1) if universe else None}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("corpus", type=Path)
    ap.add_argument("--analysis", type=Path, help="каталог з uses.csv / workflows.csv (типово <corpus>/analysis)")
    ap.add_argument("--zizmor", default="zizmor")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    an = a.analysis or a.corpus / "analysis"
    out = a.out or an
    ver = subprocess.run([a.zizmor, "--version"], capture_output=True, text=True).stdout.strip()

    wf = list(csv.DictReader(open(an / "workflows.csv")))
    first = {}
    for w in wf:
        if not w["parse_error"]:
            first.setdefault(w["workflow_sha256"], w)
    tmp = Path(tempfile.mkdtemp())
    files = []
    for h, w in first.items():
        src = a.corpus / "workflows" / f"{w['package'].replace('/', '__')}@{w['version']}.yml"
        dst = tmp / f"{h[:16]}.yml"
        shutil.copy(src, dst)
        files.append(dst)
    cfg = tmp / "zizmor.yml"
    cfg.write_text(CFG)
    findings = run_zizmor(sorted(files), a.zizmor, cfg)
    shutil.rmtree(tmp)

    rows = []
    for f in findings:
        if f["ident"] not in AUDITS:
            continue
        p = primary(f)
        if p:
            rows.append({"wf": p[0], "audit": f["ident"], "line": p[1], "feature": p[2][:160],
                         "confidence": f["determinations"]["confidence"],
                         "severity": f["determinations"]["severity"]})
    with open(out / "zizmor_findings.csv", "w", newline="") as fh:
        w_ = csv.DictWriter(fh, fieldnames=["wf", "audit", "line", "feature", "confidence", "severity"])
        w_.writeheader()
        w_.writerows(rows)

    # ---- рівень uses: (workflow, рядок), лише для першого пакета кожного sha256
    pk2h = {w["package"]: h[:16] for h, w in first.items()}
    uses = [u for u in csv.DictReader(open(an / "uses.csv")) if u["package"] in pk2h]
    remote = [u for u in uses if u["kind"] in ("action", "reusable_workflow", "docker")]
    uni = {(pk2h[u["package"]], int(u["line"])) for u in remote}
    ours_unp = {(pk2h[u["package"]], int(u["line"])) for u in remote if u["mutable"] == "True"}
    z_unp = {(r["wf"], r["line"]) for r in rows if r["audit"] == "unpinned-uses"}
    diff_examples = {
        "analyzer_only": Counter(next(u["raw"] for u in remote if (pk2h[u["package"]], int(u["line"])) == k)
                                 for k in list(ours_unp - z_unp)).most_common(15),
        "zizmor_only": Counter(r["feature"] for r in rows if r["audit"] == "unpinned-uses"
                               and (r["wf"], r["line"]) in (z_unp - ours_unp)).most_common(15),
    }
    # ---- рівень workflow
    allwf = set(pk2h.values())
    h2w = {h[:16]: w for h, w in first.items()}
    g = lambda w, k: int(w.get(k) or 0)  # noqa: E731
    our_wf_unp = {h for h, w in h2w.items() if g(w, "mutable_remote") > 0}
    z_wf_unp = {r["wf"] for r in rows if r["audit"] == "unpinned-uses"}
    z_wf_cache = {r["wf"] for r in rows if r["audit"] == "cache-poisoning"}
    our_cache_def = {h for h, w in h2w.items() if g(w, "cache_definite") > 0}
    our_cache_any = {h for h, w in h2w.items() if g(w, "cache_definite") + g(w, "cache_possible") > 0}
    our_cache_s2 = {h for h, w in h2w.items() if g(w, "tot_cache_definite") > 0} if "tot_cache_definite" in wf[0] else set()
    res = {
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "zizmor_version": ver, "config": CFG, "unique_workflows": len(allwf),
        "findings_total": len(findings), "by_audit_all": dict(Counter(f["ident"] for f in findings)),
        "uses_level_unpinned": {**confusion(ours_unp, z_unp, uni | z_unp), "remote_uses": len(uni)},
        "uses_level_examples": diff_examples,
        "workflow_level": {
            "unpinned": confusion(our_wf_unp, z_wf_unp, allwf),
            "cache_definite_stage1_vs_cache_poisoning": confusion(our_cache_def, z_wf_cache, allwf),
            "cache_any_stage1_vs_cache_poisoning": confusion(our_cache_any, z_wf_cache, allwf),
            "cache_definite_stage2_total_vs_cache_poisoning": confusion(our_cache_s2, z_wf_cache, allwf) if our_cache_s2 else None,
        },
        "cache_poisoning_actions": Counter(r["feature"].split("uses:")[-1].strip().split("@")[0]
                                           for r in rows if r["audit"] == "cache-poisoning").most_common(15),
    }
    (out / "zizmor_compare.json").write_text(json.dumps(res, indent=2, ensure_ascii=False))
    print(json.dumps(res["workflow_level"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
