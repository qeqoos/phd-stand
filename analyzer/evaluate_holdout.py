#!/usr/bin/env python3
"""Підтверджувальна оцінка publish-евристик на відкладеній вибірці V1b (P2 §4.1 п. 5).

Вхід: validation/v1b/sample_{workflows,jobs}.csv, validation/v1b/labels_jobs.csv (job_uid, publish: так/ні/?),
експорт аркуша V1b-Jobs. Відповідь аналізатора — analyze_text поточної версії на файлах корпусу
(усі job, зокрема без `uses:`).

  python3 analyzer/evaluate_holdout.py results/corpus-20261124-ecosystems-n5000
"""
import argparse, csv, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import analyze_workflows as aw  # noqa: E402
from evaluate_validation import binary  # noqa: E402

D = Path(__file__).parent / "validation" / "v1b"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("corpus", type=Path)
    ap.add_argument("--tag", default="", help="мітка версії правил для імені звіту")
    a = ap.parse_args()
    sw = {r["wf_id"]: r for r in csv.DictReader(open(D / "sample_workflows.csv"))}
    sj = {r["job_uid"]: r for r in csv.DictReader(open(D / "sample_jobs.csv"))}
    lab = {r["job_uid"]: r["publish"] for r in csv.DictReader(open(D / "labels_jobs.csv"))}
    import yaml

    def perm(p):  # незалежна від аналізатора перевірка id-token: write
        if p is None:
            return None
        if isinstance(p, str):
            return p.strip() == "write-all"
        return isinstance(p, dict) and str(p.get("id-token", "")) == "write"

    info, oidc = {}, {}
    for wid, w in sw.items():
        f = a.corpus / "workflows" / (w["package"].replace("/", "__") + "@" + w["version"] + ".yml")
        text = f.read_text()
        info[wid] = aw.analyze_text(text, {})[1]["jobs"]
        d = yaml.safe_load(text)
        for job, J in (d.get("jobs") or {}).items():
            jp = perm((J or {}).get("permissions"))
            oidc[(wid, job)] = jp if jp is not None else bool(perm(d.get("permissions")))
    rows, priv, skipped = [], [], 0
    for uid, j in sj.items():
        h = lab.get(uid, "")
        if h not in ("так", "ні"):
            skipped += 1
            continue
        p = info[j["wf_id"]].get(j["job"], "")
        rows.append((uid, h == "так", "run" in p or "uses" in p, j["wf_id"]))
        priv.append((uid, h == "так" or oidc[(j["wf_id"], j["job"])], bool(p), j["wf_id"]))
    out = [f"# V1b — відкладена вибірка: публікація в реєстр (job)\n",
           f"Workflow {len(sw)}, job {len(sj)}; без мітки або `?`: {skipped}. Аналізатор {aw.__dict__.get('VERSION', '')}"]
    d = binary(rows, "Job: публікація в реєстр", out, cluster=True)
    binary(priv, "Job: привілейований (OIDC ∪ публікація; OIDC — незалежна перевірка YAML)", out, cluster=True)
    out.append("\nРозбіжності (публікація): " + (", ".join(f"{r[0]} ({'FN' if r[1] else 'FP'})" for r in d) or "немає"))
    if a.tag:
        out.insert(1, f"Версія правил: {a.tag}\n")
    (D / f"eval_report{'_' + a.tag if a.tag else ''}.md").write_text("\n".join(out) + "\n")
    print("\n".join(out))


if __name__ == "__main__":
    main()
