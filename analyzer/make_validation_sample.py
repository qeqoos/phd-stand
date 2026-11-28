#!/usr/bin/env python3
"""Вибірка для ручної валідації аналізатора (P2 §4.1 п. 5).

Одиниця — унікальний вміст workflow (workflow_sha256; представник — пакет з найвищим рангом).
Стратифікація з пропорційним розміщенням: розмір (uses_total) × «є кеш за аналізатором»
(definite або possible). Пропорційне розміщення => оцінки precision/recall не зміщені.
Відповіді аналізатора у вибірку НЕ пишуться (розмітка наосліп); для оцінки join з analysis/*.csv.

  python3 analyzer/make_validation_sample.py results/corpus-20261124-ecosystems-n5000 --n 50 --seed 20261128
"""
import argparse, csv, random
from collections import defaultdict
from pathlib import Path


def size_bucket(n):
    return "1-3" if n <= 3 else "4-8" if n <= 8 else "9-20" if n <= 20 else "21+"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("corpus", type=Path)
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--seed", type=int, default=20261128)
    ap.add_argument("--out", type=Path, default=Path(__file__).parent / "validation")
    ap.add_argument("--exclude", type=Path, action="append", default=[],
                    help="sample_workflows.csv попередньої вибірки: її workflow_sha256 не беруться (відкладена вибірка)")
    ap.add_argument("--jobs", action="store_true", help="також sample_jobs.csv: усі job кожного workflow")
    a = ap.parse_args()
    excl = {r["workflow_sha256"] for f in a.exclude for r in csv.DictReader(open(f))}
    A = a.corpus / "analysis"
    wfs = list(csv.DictReader(open(A / "workflows.csv")))
    uniq = {}
    for w in wfs:  # workflows.csv у порядку рангу пакетів
        if w["workflow_sha256"] not in excl:
            uniq.setdefault(w["workflow_sha256"], w)
    strata = defaultdict(list)
    for w in uniq.values():
        cache = int(w["cache_definite"]) + int(w["cache_possible"]) > 0
        strata[(size_bucket(int(w["uses_total"])), "cache" if cache else "nocache")].append(w)
    N = len(uniq)
    quota = {k: a.n * len(v) / N for k, v in strata.items()}
    alloc = {k: max(1, int(q)) for k, q in quota.items()}
    for k in sorted(quota, key=lambda k: quota[k] - int(quota[k]), reverse=True):
        if sum(alloc.values()) >= a.n:
            break
        alloc[k] += 1
    rng = random.Random(a.seed)
    sample = []
    for k in sorted(strata):
        pool = sorted(strata[k], key=lambda w: w["workflow_sha256"])
        for w in rng.sample(pool, min(alloc[k], len(pool))):
            sample.append((k, w))
    rng.shuffle(sample)
    uses = defaultdict(list)
    for u in csv.DictReader(open(A / "uses.csv")):
        uses[(u["package"], u["version"])].append(u)
    a.out.mkdir(parents=True, exist_ok=True)
    with open(a.out / "sample_workflows.csv", "w", newline="") as f, \
         open(a.out / "sample_uses.csv", "w", newline="") as g:
        fw = csv.writer(f); gw = csv.writer(g)
        fw.writerow(["wf_id", "stratum", "package", "version", "repository", "git_commit",
                     "workflow_path", "workflow_sha256", "n_uses_listed", "url"])
        gw.writerow(["uid", "wf_id", "package", "job", "step", "line", "uses", "url"])
        for i, (k, w) in enumerate(sample, 1):
            wid = f"W{i:02d}"
            base = f"{w['repository']}/blob/{w['git_commit']}/{w['workflow_path']}"
            us = uses[(w["package"], w["version"])]
            fw.writerow([wid, "/".join(k), w["package"], w["version"], w["repository"], w["git_commit"],
                         w["workflow_path"], w["workflow_sha256"], len(us), base])
            for j, u in enumerate(us, 1):
                gw.writerow([f"{wid}-{j:02d}", wid, w["package"], u["job"], u["step"], u["line"],
                             u["raw"], f"{base}#L{u['line']}"])
    if a.jobs:
        import yaml
        with open(a.out / "sample_jobs.csv", "w", newline="") as h:
            hw = csv.writer(h)
            hw.writerow(["job_uid", "wf_id", "package", "job", "line", "url"])
            for i, (k, w) in enumerate(sample, 1):
                wid = f"W{i:02d}"
                f = a.corpus / "workflows" / (w["package"].replace("/", "__") + "@" + w["version"] + ".yml")
                text = f.read_text()
                lines = text.splitlines()
                jobs = list((yaml.safe_load(text) or {}).get("jobs") or {})
                base = f"{w['repository']}/blob/{w['git_commit']}/{w['workflow_path']}"
                for j, job in enumerate(jobs, 1):
                    ln = next((n for n, l in enumerate(lines, 1)
                               if l.rstrip() in (f"  {job}:", f"  '{job}':", f'  "{job}":')), 1)
                    hw.writerow([f"{wid}-J{j:02d}", wid, w["package"], job, ln, f"{base}#L{ln}"])
    print(f"excluded={len(excl)} N={N} strata:", {"/".join(k): (len(v), alloc[k]) for k, v in sorted(strata.items())})
    print("sample", len(sample), "uses", sum(len(uses[(w['package'], w['version'])]) for _, w in sample))


if __name__ == "__main__":
    main()
