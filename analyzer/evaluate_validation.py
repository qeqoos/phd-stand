#!/usr/bin/env python3
"""Оцінка аналізатора за ручною розміткою (P2 §4.1 п. 5, V1).

Вхід (analyzer/validation/): sample_*.csv — вибірка; labels_*.csv — розмітка наосліп (експорт таблиці);
adjudication.csv — вердикти щодо розбіжностей (крім publish-job); adjudication_jobs.csv — істина на рівні job
для двох конструктів: OIDC (id-token: write) і публікація в реєстр.
Аналізатор: <corpus>/analysis (ключ V1, 0.1.0) і, опційно, інші каталоги (--also).

  python3 analyzer/evaluate_validation.py results/corpus-20261124-ecosystems-n5000 \
      --also results/corpus-20261124-ecosystems-n5000/analysis-v1fix-20261128
Вихід: validation/eval_report.md, validation/disagreements.csv (первинні розбіжності, 0.1.0).
"""
import argparse, csv, math, random
from collections import Counter, defaultdict
from pathlib import Path

V = Path(__file__).parent / "validation"
REF = {"SHA": "sha", "тег": "tag", "гілка": "branch", "локальний": "local",
       "Docker digest": "docker_digest", "Docker tag": "docker_tag"}
CACHE3 = lambda h: h if h in ("точно", "можливо", "?") else "немає"


def wilson(k, n, z=1.96):
    if n == 0:
        return (float("nan"),) * 3
    p = k / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return p, max(0, c - h), min(1, c + h)


def fmt(k, n):
    if not n:
        return "—"
    p, lo, hi = wilson(k, n)
    return f"{k}/{n} = {p:.3f} [{lo:.3f}; {hi:.3f}]"


def boot(pairs, B=2000, seed=1):
    """95 % перцентильний інтервал частки True, бутстреп кластерів (workflow)."""
    by = defaultdict(list)
    for c, ok in pairs:
        by[c].append(ok)
    keys = sorted(by); rng = random.Random(seed); acc = []
    for _ in range(B):
        s = [x for k in (rng.choice(keys) for _ in keys) for x in by[k]]
        acc.append(sum(s) / len(s))
    acc.sort()
    return f"[{acc[int(.025 * B)]:.3f}; {acc[int(.975 * B) - 1]:.3f}]"


def binary(rows, name, out, cluster=False):
    """rows: (id, human, analyzer[, cluster]) -> рядки звіту; повертає розбіжності."""
    tp = sum(r[1] and r[2] for r in rows); fp = sum(r[2] and not r[1] for r in rows)
    fn = sum(r[1] and not r[2] for r in rows); tn = len(rows) - tp - fp - fn
    out.append(f"\n**{name}** (n = {len(rows)}; TP {tp}, FP {fp}, FN {fn}, TN {tn})\n")
    out.append(f"- precision {fmt(tp, tp + fp)}; recall {fmt(tp, tp + fn)}")
    out.append(f"- specificity {fmt(tn, tn + fp)}; accuracy {fmt(tp + tn, len(rows))}"
               + (f"; кластерний бутстреп {boot([(r[3], r[1] == r[2]) for r in rows])}" if cluster else ""))
    return [r for r in rows if r[1] != r[2]]


def confusion(conf, rows_h, cols, out):
    out.append("| людина \\ аналізатор | " + " | ".join(cols) + " |")
    out.append("|---" * (len(cols) + 1) + "|")
    for h in rows_h:
        out.append(f"| {h} | " + " | ".join(str(conf[(h, c)]) for c in cols) + " |")
    out.append("")


class Data:
    def __init__(self, analysis: Path):
        self.su = {r["uid"]: r for r in csv.DictReader(open(V / "sample_uses.csv"))}
        self.sw = {r["wf_id"]: r for r in csv.DictReader(open(V / "sample_workflows.csv"))}
        keep = {(w["package"], w["version"]) for w in self.sw.values()}
        self.au = defaultdict(list)
        for u in csv.DictReader(open(analysis / "uses.csv")):
            if (u["package"], u["version"]) in keep:
                self.au[(u["package"], u["version"], u["line"], u["raw"])].append(u)
        self.aw = {(w["package"], w["version"]): w for w in csv.DictReader(open(analysis / "workflows.csv"))}

    def use(self, uid):
        s = self.su[uid]; v = self.sw[s["wf_id"]]["version"]
        m = self.au[(s["package"], v, s["line"], s["uses"])]
        assert len(m) == 1, (uid, len(m))
        return m[0]

    def wf(self, wid):
        s = self.sw[wid]
        return self.aw[(s["package"], s["version"])]


def an_cache(w):
    return "точно" if int(w["cache_definite"]) else "можливо" if int(w["cache_possible"]) else "немає"


def raw_section(D, lu, lw, out):
    """Первинна оцінка наосліп (до адюдикації) — як визначено в протоколі."""
    dis = []
    new_rows = [l for l in lu if l["uid"].endswith("-new")]
    out.append(f"**Повнота виявлення `uses:`**: пропущених {len(new_rows)}; "
               f"recall {fmt(len(D.su), len(D.su) + len(new_rows))}\n")
    conf, pairs, pub = Counter(), [], []
    for l in lu:
        if l["uid"].endswith("-new"):
            continue
        u = D.use(l["uid"]); wid = D.su[l["uid"]]["wf_id"]
        if l["ref_type"] in REF:
            h = REF[l["ref_type"]]; conf[(h, u["ref_class"])] += 1; pairs.append((wid, h == u["ref_class"]))
            if h != u["ref_class"]:
                dis.append((l["uid"], "ref_type", l["ref_type"], u["ref_class"], l["uses"], l["comment"]))
        if l["publish_job"] in ("так", "ні"):
            h = l["publish_job"] == "так"; a = bool(u["publish_job"])
            pub.append((l["uid"], h, a, wid))
            if h != a:
                dis.append((l["uid"], "publish_job", l["publish_job"], u["publish_job"] or "—", l["uses"], l["comment"]))
    k = sum(ok for _, ok in pairs)
    out.append(f"**Тип ref**: accuracy {fmt(k, len(pairs))}; кластерний бутстреп {boot(pairs)}\n")
    cl = sorted({c for p in conf for c in p}); confusion(conf, cl, cl, out)
    binary(pub, "Publish-job (`uses:`, визначення протоколу: OIDC або публікація)", out, cluster=True)
    known = [(wid, l) for wid, l in lw.items() if l["cache"] != "?"]
    k3 = sum(CACHE3(l["cache"]) == an_cache(D.wf(wid)) for wid, l in known)
    out.append(f"\n**Кеш, 3 класи**: accuracy {fmt(k3, len(known))}")
    for wid, l in known:
        if CACHE3(l["cache"]) != an_cache(D.wf(wid)):
            dis.append((wid, "cache", l["cache"], an_cache(D.wf(wid)), "", l["comment"]))
    for wid, h, a in [(wid, l["cache_in_publish"] == "так", int(D.wf(wid)["cache_definite_in_publish_job"]) > 0)
                      for wid, l in lw.items() if l["cache_in_publish"] in ("так", "ні")]:
        if h != a:
            dis.append((wid, "cache_in_publish", h, a, "", lw[wid]["comment"]))
    binary([(wid, l["cache_in_publish"] == "так", int(D.wf(wid)["cache_definite_in_publish_job"]) > 0)
            for wid, l in lw.items() if l["cache_in_publish"] in ("так", "ні")], "Кеш у publish-job (definite)", out)
    for r in binary([(wid, l["not_all_visible"] == "так", int(D.wf(wid)["needs_expansion"]) > 0)
                     for wid, l in lw.items()], "Видно не все", out):
        dis.append((r[0], "not_all_visible", r[1], r[2], "", lw[r[0]]["comment"]))
    return dis


def adjudicated_section(D, lu, lw, adj, jobs, out):
    # ---- тип ref
    conf, pairs = Counter(), []
    for l in lu:
        if l["uid"].endswith("-new"):
            continue
        h = adj.get((l["uid"], "ref_type"), l["ref_type"])
        if h not in REF:
            continue
        u = D.use(l["uid"]); h = REF[h]
        conf[(h, u["ref_class"])] += 1; pairs.append((D.su[l["uid"]]["wf_id"], h == u["ref_class"]))
    out.append(f"**Тип ref**: accuracy {fmt(sum(ok for _, ok in pairs), len(pairs))}; кластерний бутстреп {boot(pairs)}")
    # ---- рівень job: OIDC, публікація, привілейований (OIDC ∪ публікація)
    jo, jp, jx = [], [], []
    for j in jobs:
        s = D.sw[j["wf_id"]]
        a = next((u["publish_job"] for (p, v, _, _), us in D.au.items() if (p, v) == (s["package"], s["version"])
                  for u in us if u["job"] == j["job"]), "")
        a_oidc = "oidc" in a; a_pub = "run" in a or "uses" in a
        t_oidc = j["oidc_truth"] == "1"
        jo.append((f'{j["wf_id"]}/{j["job"]}', t_oidc, a_oidc, j["wf_id"]))
        if j["registry_publish_truth"] in ("0", "1"):
            t_pub = j["registry_publish_truth"] == "1"
            jp.append((f'{j["wf_id"]}/{j["job"]}', t_pub, a_pub, j["wf_id"]))
            jx.append((f'{j["wf_id"]}/{j["job"]}', t_pub or t_oidc, a_pub or a_oidc, j["wf_id"]))
    binary(jo, "Job: OIDC (`id-token: write`, з успадкуванням)", out, cluster=True)
    d = binary(jp, "Job: публікація в реєстр", out, cluster=True)
    if d:
        out.append("- розбіжності: " + ", ".join(f"{r[0]} ({'FN' if r[1] else 'FP'})" for r in d))
    binary(jx, "Job: привілейований (OIDC ∪ публікація) — основа «кеш/незакріплені у publish-job»", out, cluster=True)
    # ---- рівень workflow
    lab = {wid: dict(l) for wid, l in lw.items()}
    FEAT = {"cache": "cache", "cache_in_publish": "cache_in_publish", "not_all_visible": "not_all_visible"}
    for (i, f), v in adj.items():
        if f in FEAT and i in lab:
            lab[i][FEAT[f]] = v
    known = [(wid, l) for wid, l in lab.items() if l["cache"] != "?"]
    conf3 = Counter((CACHE3(l["cache"]), an_cache(D.wf(wid))) for wid, l in lab.items())
    k3 = sum(CACHE3(l["cache"]) == an_cache(D.wf(wid)) for wid, l in known)
    out.append(f"\n**Кеш, 3 класи**: accuracy {fmt(k3, len(known))}\n")
    confusion(conf3, ["точно", "можливо", "немає", "?"], ["точно", "можливо", "немає"], out)
    binary([(w, l["cache"] in ("точно", "можливо"), an_cache(D.wf(w)) != "немає") for w, l in known],
           "Кеш будь-який", out)
    binary([(w, l["cache"] == "точно", an_cache(D.wf(w)) == "точно") for w, l in known], "Кеш точно", out)
    kp = [(w, l) for w, l in lab.items() if l["cache_in_publish"] in ("так", "ні")]
    binary([(w, l["cache_in_publish"] == "так", int(D.wf(w)["cache_definite_in_publish_job"]) > 0) for w, l in kp],
           "Кеш у привілейованому job (definite)", out)
    binary([(w, l["not_all_visible"] == "так", int(D.wf(w)["needs_expansion"]) > 0) for w, l in lab.items()],
           "Видно не все", out)
    binary([(w, l["untrusted_triggers"] != "немає", bool(D.wf(w)["untrusted_triggers_here"])) for w, l in lab.items()],
           "Ненадійні тригери", out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("corpus", type=Path)
    ap.add_argument("--also", type=Path, action="append", default=[], help="інші каталоги аналізу (після виправлень)")
    a = ap.parse_args()
    lu = list(csv.DictReader(open(V / "labels_uses.csv")))
    lw = {r["wf_id"]: r for r in csv.DictReader(open(V / "labels_workflows.csv"))}
    adj, jobs = {}, []
    if (V / "adjudication.csv").exists():
        adj = {(r["id"], r["feature"]): r["adjudicated"] for r in csv.DictReader(open(V / "adjudication.csv"))}
    if (V / "adjudication_jobs.csv").exists():
        jobs = list(csv.DictReader(open(V / "adjudication_jobs.csv")))
    out = ["# V1 — оцінка аналізатора за ручною розміткою", "",
           "Вибірка: 50 унікальних workflow, 384 `uses:`, 140 job. Інтервали — Вілсона 95 %; "
           "для рівня `uses:`/job — додатково кластерний бутстреп по workflow.", "",
           "## A. Первинна оцінка наосліп (аналізатор 0.1.0, до адюдикації)", ""]
    D0 = Data(a.corpus / "analysis")
    dis = raw_section(D0, lu, lw, out)
    for name, path in [("0.1.0 (ключ V1)", a.corpus / "analysis")] + [(p.name, p) for p in a.also]:
        out.append(f"\n## B. Після адюдикації — {name}\n")
        if name.startswith("0.1.0"):
            out.append("_Мітки виправлено за `adjudication.csv`; publish-job — на рівні job за `adjudication_jobs.csv`._\n")
        else:
            out.append("_Увага: евристики виправлено за розбіжностями цієї ж вибірки — оцінка оптимістична; "
                       "підтверджувальна оцінка — на відкладеній вибірці V1b._\n")
        adjudicated_section(D0 if name.startswith("0.1.0") else Data(path), lu, lw, adj, jobs, out)
    out.append(f"\n## C. Первинні розбіжності\n\nУсього {len(dis)} — `validation/disagreements.csv`; "
               f"вердикти — `adjudication.csv` (ref, кеш, видимість) і `adjudication_jobs.csv` (publish-job).")
    (V / "eval_report.md").write_text("\n".join(out) + "\n")
    with open(V / "disagreements.csv", "w", newline="") as f:
        g = csv.writer(f); g.writerow(["id", "feature", "human", "analyzer", "uses", "comment"]); g.writerows(dis)
    print("\n".join(out))


if __name__ == "__main__":
    main()
