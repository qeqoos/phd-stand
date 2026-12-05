"""Етап 2, п. 1: розгортання того, що етап 1 позначив як needs_expansion.

Що розгортається (до max_depth рівнів; рівень 0 — `uses:` самого релізного workflow):
- локальні actions `./x` (workspace ≈ репозиторій релізу на коміті з provenance; позначка
  `workspace_assumed`, або `workspace_uncertain`, якщо в job є checkout з repository/ref/path);
- `$/x` — репозиторій і ref файлу, що містить `uses:` (GitHub Changelog 30.07.2026: «same repository
  at the running commit», діє і в composite, і в reusable workflow);
- composite actions (`runs.using: composite`) — локальні й віддалені;
- reusable workflow: job-level `./.github/workflows/x.yml` / `$/…` — той самий репозиторій і коміт,
  що й файл-викликач (GitHub Changelog 25.01.2022); віддалені — `owner/repo/.github/workflows/x.yml@ref`.

Для кожного віддаленого action визначається тип за `runs.using` в action.yml на використаному ref:
js (node*), composite, docker_image (`image: docker://…`), docker_file (`image: Dockerfile`).

Вкладені `uses:` класифікуються тими самими правилами (analyze_workflows.parse_uses / cache_mode)
і отримують depth, parent_*, chain, source_file, under_sha_pin. Захист від циклів — стек цілей.
"""
from __future__ import annotations

import re

import analyze_workflows as aw

INPUT_EXPR = re.compile(r"^\$\{\{\s*inputs\.([A-Za-z0-9_-]+)\s*\}\}$")
EXPANDABLE = {"action", "local_action", "local_workflow", "reusable_workflow"}

NESTED_EXTRA = ["depth", "nested_job", "parent_raw", "parent_line", "root_line", "chain",
                "source_file", "via", "resolution", "under_sha_pin", "under_mutable"]
STAGE2_USES = ["action_runs", "action_image", "action_image_class", "action_meta_status",
               "expand_status", "expand_children", "expand_resolution"]


def _runs_type(runs) -> tuple[str, str]:
    if not isinstance(runs, dict):
        return "unknown", ""
    using = str(runs.get("using", "")).strip().lower()
    if using.startswith("node"):
        return "js", ""
    if using == "composite":
        return "composite", ""
    if using == "docker":
        img = str(runs.get("image", "")).strip()
        return ("docker_image" if img.startswith("docker://") else "docker_file"), img
    return ("unknown:" + using) if using else "unknown", ""


def subst_inputs(w: dict, given: dict, defaults: dict) -> dict:
    """`${{ inputs.x }}` (лише точний вираз) -> значення з `with:` викликача або default входу."""
    out = {}
    for k, v in aw.items(w):
        m = INPUT_EXPR.match(str(v).strip()) if isinstance(v, str) else None
        if m:
            name = m.group(1)
            if name in given and given[name] is not None:
                v = given[name]
            elif name in defaults and defaults[name] is not None:
                v = defaults[name]
        out[k] = v
    return out


def _input_defaults(inputs) -> dict:
    d = {}
    for k, spec in aw.items(inputs or {}):
        if isinstance(spec, dict) and "default" in spec:
            d[k] = spec["default"]
    return d


def checkout_overrides(doc) -> dict:
    """{job_id: True}, якщо в job є actions/checkout з repository/ref/path — workspace ≠ коміт релізу."""
    res = {}
    if not isinstance(doc, dict):
        return res
    for jid, job in aw.items(doc.get("jobs") or {}):
        if not isinstance(job, dict):
            continue
        for st in job.get("steps") or []:
            if isinstance(st, dict) and str(st.get("uses", "")).lower().startswith("actions/checkout@"):
                w = st.get("with") or {}
                if isinstance(w, dict) and any(k in w for k in ("repository", "ref", "path")):
                    res[jid] = True
    return res


SHA40 = re.compile(r"[0-9a-f]{40}")


class Expander:
    def __init__(self, raw, max_depth: int = 2, peel: dict | None = None, resolve_tag=None):
        self.raw = raw
        self.peel = peel or {}  # SHA анотованого тегу -> коміт (raw.githubusercontent не знає тег-об'єктів)
        # 0.2.1: resolve_tag(owner, repo, sha) -> коміт | None. Викликається після 404 за 40-hex ref,
        # якого немає в peel (вкладені actions: їхні refs ще не в refs_cache.json на старті).
        # Без цього результат залежав від стану refs_cache.json (перший прогін ≠ другий).
        self.resolve_tag = resolve_tag
        self.max_depth = max_depth
        self.meta_cache: dict = {}
        self.wf_cache: dict = {}

    # ------------------------------------------------------------ завантаження й розбір
    def _repeel(self, owner, repo, ref):
        """Після 404: чи не є 40-hex ref об'єктом анотованого тегу? -> коміт або None."""
        if not self.resolve_tag or not SHA40.fullmatch(ref):
            return None
        commit = self.resolve_tag(owner, repo, ref)
        if commit and commit != ref:
            self.peel[ref] = commit
            return commit
        return None

    def action_meta(self, owner, repo, ref, subdir) -> dict:
        key = (owner.lower(), repo.lower(), ref, subdir)
        if key in self.meta_cache:
            return self.meta_cache[key]
        ref = self.peel.get(ref, ref)
        res = self._load_meta(owner, repo, ref, subdir)
        if res["status"] == "not_found":
            commit = self._repeel(owner, repo, ref)
            if commit:
                res = self._load_meta(owner, repo, commit, subdir)
        self.meta_cache[key] = res
        return res

    def _load_meta(self, owner, repo, ref, subdir) -> dict:
        base = f"{subdir.strip('/')}/" if subdir.strip("/") else ""
        res = {"status": "not_found", "runs": "", "image": "", "steps": [], "defaults": {},
               "lines": [], "file": ""}
        for name in ("action.yml", "action.yaml"):
            text = self.raw.get(owner, repo, ref, base + name)
            if text is None:
                st = self.raw.status(owner, repo, ref, base + name)
                if st not in ("not_found", ""):
                    res["status"] = "fetch_error"
                continue
            res["file"] = f"{owner}/{repo}@{ref}:{base}{name}"
            try:
                doc = aw.load_workflow(text)
            except Exception as e:  # noqa: BLE001
                res.update(status="parse_error", error=str(e)[:120])
                break
            if not isinstance(doc, dict):
                res["status"] = "parse_error"
                break
            runs = doc.get("runs")
            typ, img = _runs_type(runs)
            res.update(status="ok", runs=typ, image=img, lines=text.splitlines(),
                       defaults=_input_defaults(doc.get("inputs")),
                       steps=(runs.get("steps") or []) if typ == "composite" else [])
            break
        return res

    def workflow(self, owner, repo, ref, path) -> dict:
        key = (owner.lower(), repo.lower(), ref, path)
        if key in self.wf_cache:
            return self.wf_cache[key]
        ref = self.peel.get(ref, ref)
        res = self._load_wf(owner, repo, ref, path)
        if res["status"] == "not_found":
            commit = self._repeel(owner, repo, ref)
            if commit:
                res = self._load_wf(owner, repo, commit, path)
        self.wf_cache[key] = res
        return res

    def _load_wf(self, owner, repo, ref, path) -> dict:
        text = self.raw.get(owner, repo, ref, path)
        res = {"status": "not_found", "file": f"{owner}/{repo}@{ref}:{path}"}
        if text is None:
            st = self.raw.status(owner, repo, ref, path)
            if st not in ("not_found", ""):
                res["status"] = "fetch_error"
        else:
            try:
                doc = aw.load_workflow(text)
                rows, info = aw.analyze_text(text, {})
                on = doc.get("on") if isinstance(doc, dict) else None
                wc = on.get("workflow_call") if isinstance(on, dict) else None
                res.update(status="ok", rows=rows, info=info, text=text, doc=doc,
                           defaults=_input_defaults(wc.get("inputs") if isinstance(wc, dict) else None),
                           checkout=checkout_overrides(doc))
            except Exception as e:  # noqa: BLE001
                res.update(status="parse_error", error=str(e)[:120])
        return res

    # ------------------------------------------------------------ ціль `uses:`
    @staticmethod
    def target(u: dict, ctx: dict):
        """-> (owner, repo, ref, path, resolution) або None. ctx: repo/ref файлу + workspace."""
        k = u["kind"]
        if k in ("action", "reusable_workflow"):
            if not (u["owner"] and u["repo"] and u["ref"]):
                return None
            return u["owner"], u["repo"], u["ref"], u["subpath"], "remote"
        if k == "local_workflow":  # job-level: той самий репозиторій і коміт, що й файл-викликач
            return ctx["owner"], ctx["repo"], ctx["ref"], u["subpath"], ("self_repo" if u["ref"] == "$" else "caller_commit")
        if k == "local_action":
            if u["ref"] == "$":
                return ctx["owner"], ctx["repo"], ctx["ref"], u["subpath"], "self_repo"
            ws = ctx["workspace"]
            if not ws:
                return None
            res = "workspace_uncertain" if ctx.get("checkout_override") else "workspace_assumed"
            return ws[0], ws[1], ws[2], u["subpath"], res
        return None

    # ------------------------------------------------------------ рядки з кроків composite
    def _rows_from_steps(self, steps, lines, given, defaults):
        rows, publish = [], ""
        for i, st in enumerate(steps or []):
            if not isinstance(st, dict):
                continue
            if "run" in st and aw.publish_in_run(st["run"]):
                publish = publish or "run"
            if "uses" not in st:
                continue
            u = aw.parse_uses(st["uses"])
            ln = aw._uses_line(lines, st.get(aw.LINE, 1), u["raw"]) if lines else st.get(aw.LINE, 0)
            u["pin_comment"], u["pin_version"] = aw._pin_comment(lines[ln - 1] if lines and ln else "")
            w = st.get("with") or {}
            w = subst_inputs(w, given, defaults) if isinstance(w, dict) else {}
            if aw.publish_in_uses(u, w):
                publish = publish or "uses"
            mode, detail = aw.cache_mode(u, w)
            u.update(step=i, line=ln, level="step", cache_mode=mode, cache_detail=detail,
                     resolved_sha="", sha_tags="", pin_check="", nested_job="", _with=w,
                     _if=st.get("if"))  # 0.2.2: умова кроку composite (RQ2, github.event_name)
            rows.append(u)
        return rows, publish

    # ------------------------------------------------------------ рекурсія
    def annotate_meta(self, u: dict):
        """Тип віддаленого action (js / docker / composite) за action.yml на ref."""
        for c in STAGE2_USES:
            u.setdefault(c, "")
        if u["kind"] != "action" or not (u["owner"] and u["repo"] and u["ref"]):
            return None
        m = self.action_meta(u["owner"], u["repo"], u["ref"], u["subpath"])
        u["action_meta_status"] = m["status"]
        u["action_runs"] = m["runs"]
        if m["image"]:
            u["action_image"] = m["image"]
            u["action_image_class"] = (aw.parse_uses(m["image"])["ref_class"]
                                       if m["image"].startswith("docker://") else "dockerfile")
        return m

    def expand(self, u: dict, ctx: dict, depth: int, stack: tuple, chain: tuple,
               under_sha: bool, under_mut: bool, given: dict | None = None):
        """Розгортає один `uses:`; повертає список вкладених рядків (усіх нижчих рівнів).
        Записує в u: expand_status, expand_children, expand_resolution, action_runs…"""
        meta = self.annotate_meta(u)
        if u["kind"] not in EXPANDABLE:
            u["expand_status"] = "dynamic" if u["kind"] == "dynamic" else ""
            return []
        tgt = self.target(u, ctx)
        if tgt is None:
            u["expand_status"] = "no_target"
            return []
        owner, repo, ref, path, resolution = tgt
        u["expand_resolution"] = resolution
        u["_target"] = (owner, repo, ref, path)
        key = (owner.lower(), repo.lower(), ref, path)
        if key in stack:
            u["expand_status"] = "cycle"
            return []
        is_wf = u["kind"] in ("reusable_workflow", "local_workflow")
        if not is_wf and meta is None:  # локальний action
            meta = self.action_meta(owner, repo, ref, path)
            u["action_meta_status"], u["action_runs"] = meta["status"], meta["runs"]
        if not is_wf and meta["status"] != "ok":
            u["expand_status"] = meta["status"]
            return []
        if not is_wf and meta["runs"] != "composite":
            u["expand_status"] = "leaf"  # js / docker: вкладених uses немає
            return []
        if depth >= self.max_depth:
            u["expand_status"] = "depth_limit"
            return []
        new_under_sha = under_sha or (u["kind"] in ("action", "reusable_workflow") and u["ref_class"] == "sha")
        new_under_mut = under_mut or (u["kind"] in ("action", "reusable_workflow") and aw.is_mutable(u))
        src_ctx = {"owner": owner, "repo": repo, "ref": ref, "workspace": ctx["workspace"]}
        if is_wf:
            wf = self.workflow(owner, repo, ref, path)
            if wf["status"] != "ok":
                u["expand_status"] = wf["status"]
                return []
            src_file = wf["file"]
            given_w = subst_inputs(given or {}, {}, {})
            children = []
            for c in wf["rows"]:
                c = dict(c)
                # with: кроків у reusable workflow не зберігається в рядку етапу 1 — повторно для inputs
                c["nested_job"] = c.pop("job")
                children.append(c)
            # inputs.* у with: кроків reusable workflow
            jobs = wf["doc"].get("jobs") or {}
            for c in children:
                job = jobs.get(c["nested_job"]) or {}
                node = job if c["level"] == "job" else (
                    (job.get("steps") or [])[c["step"]] if isinstance(c["step"], int) else {})
                w = node.get("with") or {} if isinstance(node, dict) else {}
                if isinstance(w, dict):
                    w2 = subst_inputs(w, given_w, wf["defaults"])
                    if w2 != w:
                        c["cache_mode"], c["cache_detail"] = aw.cache_mode(c, w2)
                    c["_with"] = w2
                pj = wf["info"]["jobs"].get(c["nested_job"], "")
                c["_nested_publish"] = pj
                # 0.2.2: умови if: (job, крок) і cache-mode викликаного workflow (job > workflow)
                c["_conds"] = list(u.get("_conds") or []) + [job.get("if") if isinstance(job, dict) else None,
                                                             node.get("if") if isinstance(node, dict) and c["level"] == "step" else None]
                c["_cm_called"] = ((job.get("cache-mode") if isinstance(job, dict) else None)
                                   or wf["doc"].get("cache-mode") or u.get("_cm_called"))
                c["_checkout_override"] = wf["checkout"].get(c["nested_job"], False)
            via = "reusable_workflow"
            nested_publish = ""
        else:
            src_file = meta["file"]
            children, nested_publish = self._rows_from_steps(
                meta["steps"], meta["lines"], subst_inputs(given or {}, {}, {}), meta["defaults"])
            for c in children:
                c["_nested_publish"] = ""
                c["_checkout_override"] = ctx.get("checkout_override", False)
                c["_conds"] = list(u.get("_conds") or []) + [c.pop("_if", None)]
                c["_cm_called"] = u.get("_cm_called")
            via = "composite"
        u["_nested_publish_run"] = nested_publish
        out = []
        for c in children:
            c.update(depth=depth + 1, parent_raw=u["raw"], parent_line=u["line"],
                     root_line=u.get("root_line") or u["line"], chain=" > ".join(chain + (u["raw"],)),
                     source_file=src_file, via=via, resolution=resolution,
                     under_sha_pin=new_under_sha, under_mutable=new_under_mut)
            cctx = dict(src_ctx, checkout_override=c.pop("_checkout_override"))
            out.append(c)
            out.extend(self.expand(c, cctx, depth + 1, stack + (key,), chain + (u["raw"],),
                                   new_under_sha, new_under_mut, c.get("_with")))
        u["expand_status"] = "ok"
        u["expand_children"] = len(children)
        return out


def expand_workflow(expander: Expander, rows: list, text: str, meta: dict) -> list:
    """Розгортає всі рядки рівня 0 одного релізного workflow. -> вкладені рядки.
    meta: repository (https://github.com/o/r), git_commit."""
    m = re.match(r"https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$", meta.get("repository") or "")
    commit = meta.get("git_commit") or ""
    ws = (m.group(1), m.group(2), commit) if (m and commit) else None
    try:
        doc = aw.load_workflow(text)
    except Exception:  # noqa: BLE001
        doc = None
    co = checkout_overrides(doc)
    jobs = (doc.get("jobs") or {}) if isinstance(doc, dict) else {}
    nested = []
    for u in rows:
        u["depth"] = 0
        job = jobs.get(u["job"]) or {}
        if u["level"] == "job":
            given = job.get("with") or {}
        else:
            steps = job.get("steps") or []
            st = steps[u["step"]] if isinstance(u["step"], int) and u["step"] < len(steps) else {}
            given = (st.get("with") or {}) if isinstance(st, dict) else {}
        u["_with"] = given if isinstance(given, dict) else {}
        # 0.2.2: умови if: job і кроку рівня 0 (для вкладених — дописуються в Expander.expand)
        u["_conds"] = [job.get("if") if isinstance(job, dict) else None,
                       st.get("if") if u["level"] != "job" and isinstance(st, dict) else None]
        ctx = {"owner": ws[0], "repo": ws[1], "ref": ws[2], "workspace": ws,
               "checkout_override": co.get(u["job"], False)} if ws else \
              {"owner": "", "repo": "", "ref": "", "workspace": None}
        kids = expander.expand(u, ctx, 0, (), (), False, False, given if isinstance(given, dict) else {})
        for c in kids:
            c["job"] = u["job"]
            c.update({k: meta.get(k, "") for k in ("package", "version", "workflow_path")})
            # publish-job: job релізного workflow публікує, або вкладений job reusable workflow
            c["publish_job"] = u.get("publish_job", "") or c.get("_nested_publish", "")
        nested.extend(kids)
    return nested
