"""Етап 2 аналізатора (0.2.0): постобробка рядків етапу 1 і нові таблиці.

п. 1  розгортання (expand.py) -> uses_nested.csv, колонки exp_*/nested_*/tot_* у workflows.csv
п. 2  інші workflow репозиторію на коміті релізу -> repo_workflows.csv, колонки repo_* і rq2_*
п. 3  package.json на коміті: setup-node v5+ `conditional`; setup-bun / setup-uv за action.yml на ref
п. 4  досяжність SHA з pin_check untagged|other_tag -> pins_reachability.csv
п. 5  мережеві завантаження в run: -> run_net.csv, колонки runnet_*
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import analyze_workflows as aw
from expand import EXPANDABLE, NESTED_EXTRA, STAGE2_USES, Expander, checkout_overrides, expand_workflow

UNRESOLVED = {"not_found", "fetch_error", "parse_error", "no_target", "cycle", "depth_limit", "offline"}
CACHE_READ_ONLY = {"actions/cache/restore"}


def load_peel(path: Path) -> dict:
    """SHA об'єкта анотованого тегу -> SHA коміту (з refs_cache.json)."""
    try:
        cache = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    peel = {}
    for info in cache.values():
        for name, obj in (info.get("tag_objects") or {}).items():
            if info.get("tags", {}).get(name):
                peel[obj] = info["tags"][name]
    return peel


class TagResolver:
    """resolve_tag для Expander (0.2.1): SHA об'єкта анотованого тегу -> коміт.
    Береться з refs_cache.json; репозиторія немає (або без tag_objects) — git ls-remote
    (не в --offline), запис у той самий кеш. save() — до aw.resolve_refs для вкладених uses,
    щоб той не питав ті самі репозиторії вдруге."""

    def __init__(self, cache_path: Path, offline: bool = False):
        import threading
        self.path, self.offline = cache_path, offline
        try:
            self.cache = json.loads(cache_path.read_text())
        except (OSError, ValueError):
            self.cache = {}
        self.lock = threading.Lock()
        self.dirty = False

    def __call__(self, owner: str, repo: str, sha: str):
        key = f"{owner}/{repo}"
        with self.lock:
            info = self.cache.get(key)
            if (info is None or "error" in info or "tag_objects" not in info) and not self.offline:
                from netcache import now_iso
                info = aw.ls_remote(owner, repo)
                info["fetched_at"] = now_iso()
                self.cache[key] = info
                self.dirty = True
        if not info or "error" in info:
            return None
        for name, obj in (info.get("tag_objects") or {}).items():
            if obj == sha:
                return (info.get("tags") or {}).get(name)
        return None

    def save(self):
        if self.dirty:
            self.path.write_text(json.dumps(self.cache, indent=1, sort_keys=True))
            self.dirty = False


def init_s2(u):
    """cache_mode / cache_detail лишаються як в етапі 1; уточнення етапу 2 — у *_s2."""
    u.setdefault("cache_mode_s2", u["cache_mode"])
    u.setdefault("cache_detail_s2", u["cache_detail"])
    u.setdefault("cache_resolved_by", "")


def repo_of(url: str):
    m = re.match(r"https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$", url or "")
    return (m.group(1), m.group(2)) if m else None

# =========================================================================== п. 3: package.json, uv, bun


def package_manager(pkg_text: str | None) -> tuple[str, str]:
    """-> (менеджер, деталь). Поля: packageManager ("npm@10.9.0") і devEngines.packageManager
    (об'єкт {name, version} або масив таких). Порожній менеджер — поля немає."""
    if pkg_text is None:
        return "", "package.json not found"
    try:
        pj = json.loads(pkg_text)
    except ValueError:
        return "", "package.json invalid"
    if not isinstance(pj, dict):
        return "", "package.json invalid"
    pm = pj.get("packageManager")
    if isinstance(pm, str) and pm.strip():
        return pm.split("@", 1)[0].strip().lower(), f"packageManager={pm}"
    de = pj.get("devEngines")
    dpm = de.get("packageManager") if isinstance(de, dict) else None
    for cand in (dpm if isinstance(dpm, list) else [dpm]):
        if isinstance(cand, dict) and cand.get("name"):
            return str(cand["name"]).lower(), f"devEngines.packageManager={cand['name']}"
    return "", "no packageManager"


def resolve_conditional(u: dict, pm: str, pm_detail: str, meta_defaults: dict | None):
    """setup-node v5+ без cache: авто-кеш лише якщо менеджер = npm (README setup-node, 28.11.2026)."""
    if pm == "npm":
        u["cache_mode_s2"], u["cache_detail_s2"] = "default_on", f"setup-node auto: {pm_detail}"
    else:
        u["cache_mode_s2"], u["cache_detail_s2"] = "", f"setup-node auto off: {pm_detail}"
    u["cache_resolved_by"] = "package.json"


def resolve_unverified(u: dict, defaults: dict | None, event: str, workflow_ref: str):
    """setup-bun: no-cache (default false) — кеш бінарника bun; setup-uv: enable-cache
    (default 'auto' у нових версіях: вимкнено для release, tag push, pull_request_target, workflow_run)."""
    aid = aw.action_id(u)
    if defaults is None:
        u["cache_resolved_by"] = "action.yml unavailable"
        return
    if aid == "oven-sh/setup-bun":
        d = str(defaults.get("no-cache", "false")).lower()
        if d in ("false", ""):
            u["cache_mode_s2"], u["cache_detail_s2"] = "default_on", "setup-bun no-cache=false (bun executable)"
        else:
            u["cache_mode_s2"], u["cache_detail_s2"] = "", f"setup-bun no-cache default={d}"
    elif aid == "astral-sh/setup-uv":
        d = str(defaults.get("enable-cache", "false")).lower()
        if d == "true":
            u["cache_mode_s2"], u["cache_detail_s2"] = "default_on", "setup-uv enable-cache default=true"
        elif d == "auto":
            off = event in ("release", "pull_request_target", "workflow_run") or \
                  (event == "push" and workflow_ref.startswith("refs/tags/"))
            u["cache_mode_s2"], u["cache_detail_s2"] = (("", f"setup-uv auto off ({event})") if off
                                                  else ("default_on", f"setup-uv auto on ({event})"))
        else:
            u["cache_mode_s2"], u["cache_detail_s2"] = "", f"setup-uv enable-cache default={d}"
    else:
        return
    u["cache_resolved_by"] = "action.yml"

KNOWN_CACHE_RULES = {"actions/setup-node", "actions/setup-python", "actions/setup-java", "actions/setup-go",
                     "actions/setup-dotnet", "ruby/setup-ruby", "denoland/setup-deno", "astral-sh/setup-uv",
                     "oven-sh/setup-bun", *aw.CACHE_ACTIONS}
GENERIC_ON = ("cache", "use-cache", "enable-cache", "cache-enabled")
GENERIC_EXCLUDE = ("docker/", "build-push-action", "bake-action")


def _truthy(v):
    return str(v).strip().lower() in ("true", "1", "yes", "on")


def generic_cache(u: dict, defaults: dict | None):
    """Етап 2: actions без власного правила (напр. setup-rust-toolchain, mise-action, setup-zig,
    pnpm/setup), у яких action.yml на використаному ref має вхід cache / use-cache / enable-cache /
    cache-enabled з default true або no-cache з default false. with: викликача має пріоритет."""
    aid = aw.action_id(u)
    if aid in KNOWN_CACHE_RULES or u.get("cache_mode") or defaults is None:
        return
    if any(x in aid for x in GENERIC_EXCLUDE):  # no-cache/cache у docker build — кеш шарів BuildKit, не GHA
        return
    w = u.get("_with") or {}
    # no-cache=false означає GHA-кеш лише для setup-bun (вкл. vendored копії)
    names = GENERIC_ON + (("no-cache",) if "setup-bun" in aid else ())
    for name in names:
        given = w.get(name) if isinstance(w, dict) else None
        if name not in defaults and given is None:
            continue
        neg = name == "no-cache"
        if given is not None and "${{" in str(given):
            mode = "dynamic"
        elif given is not None:
            mode = "explicit" if _truthy(given) != neg else "disabled"
        else:
            mode = "default_on" if _truthy(defaults[name]) != neg else ""
        if mode:
            src = f"with {name}={given}" if given is not None else f"{name} default={defaults[name]}"
            u["cache_mode_s2"], u["cache_detail_s2"] = mode, f"generic: {src} (action.yml)"
            u["cache_resolved_by"] = "action.yml generic"
        return

# =========================================================================== п. 5: мережеві завантаження в run:


RUN_NET = [
    ("curl_pipe_shell", re.compile(r"\b(?:curl|wget)\b[^\n|;]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b|\b(?:curl|wget)\b[^\n|;]*\|\s*(?:sudo\s+)?python3?\b")),
    ("curl_wget", re.compile(r"\b(?:curl|wget)\b[^\n]*?\bhttps?://[^\s'\"]*")),
    ("npx_unversioned", re.compile(r"(?:^|[\s;&|(])(?:npx|bunx|pnpx)(?:\s+-{1,2}[\w-]+(?:=\S+)?)*\s+((?:@[\w.-]+/)?\w[\w.-]*)(?![@\w./-])")),
    ("dlx_unversioned", re.compile(r"\b(?:pnpm|yarn)\s+dlx(?:\s+-{1,2}[\w-]+(?:=\S+)?)*\s+((?:@[\w.-]+/)?\w[\w.-]*)(?![@\w./-])")),
    ("global_install_unversioned", re.compile(r"\b(?:npm\s+(?:i|install|add)|pnpm\s+(?:add|i|install)|yarn\s+global\s+add|bun\s+(?:add|install))(?:\s+-{1,2}[\w-]+(?:=\S+)?)*\s+(?:-g|--global)(?:\s+-{1,2}[\w-]+(?:=\S+)?)*\s+((?:@[\w.-]+/)?\w[\w.-]*)(?![@\w./-])")),
    ("npm_install_not_ci", re.compile(r"(?:^|[\s;&|(])npm\s+(?:i|install)(?:\s+--?[\w-]+(?:=\S+)?)*\s*(?:$|[;&|)\n])", re.M)),
    ("yarn_install_unfrozen", re.compile(r"(?:^|;|&&)[ \t]*yarn(?:[ \t]+install)?(?:[ \t]+--(?!frozen-lockfile|immutable|version|help)[\w-]+(?:=\S+)?)*[ \t]*(?=$|;|&&)", re.M)),
    ("pnpm_no_frozen", re.compile(r"\bpnpm\s+(?:i|install)\b[^\n]*--no-frozen-lockfile")),
    ("pip_install_unpinned", re.compile(r"\bpip3?\s+install\s+(?!-r\b|--requirement|-e\b|\.)(?:-U\s+|--upgrade\s+|--user\s+)*([A-Za-z][\w.-]*)(?![\w.-]*\s*(?:==|@))")),
    ("go_install_latest", re.compile(r"\bgo\s+install\s+\S+@latest\b")),
    ("git_clone", re.compile(r"\bgit\s+clone\b[^\n]*https?://")),
]


NOT_COUNTED = {"npx_local_dep", "curl_api", "yarn_berry_ci"}


def run_net_findings(script: str, deps: set, pm_detail: str = "") -> list:
    """-> [(клас, фрагмент)]. Коментарі shell ігноруються. npx пакета з deps/devDeps — локальний."""
    s = aw.strip_shell_comments(script)
    out = []
    for cls, rx in RUN_NET:
        for m in rx.finditer(s):
            frag = m.group(0).strip()[:120]
            if cls == "curl_wget" and re.search(r"\s(?:-X\s*(?:POST|PUT|PATCH|DELETE)|--data\S*|-d|-F|--form)\s", frag + " "):
                out.append(("curl_api", frag))  # виклик API, не завантаження коду (не рахується)
                continue
            if cls in ("npx_unversioned", "dlx_unversioned"):
                name = m.group(1)
                if name.startswith("-"):
                    continue
                if re.search(r"\s--offline\b", frag):
                    continue
                if cls == "npx_unversioned" and name in deps:
                    cls_ = "npx_local_dep"
                    out.append((cls_, frag))
                    continue
            out.append((cls, frag))
    # yarn ≥ 2 у CI за замовчуванням --immutable (packageManager yarn@2+)
    if re.search(r"packageManager=yarn@[2-9]", pm_detail or ""):
        out = [("yarn_berry_ci" if c == "yarn_install_unfrozen" else c, f) for c, f in out]
    return out


def deps_of(pkg_text: str | None) -> set:
    try:
        pj = json.loads(pkg_text or "")
    except ValueError:
        return set()
    if not isinstance(pj, dict):
        return set()
    d = set()
    for k in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        if isinstance(pj.get(k), dict):
            d |= set(pj[k])
    return d


def run_scripts_of_doc(doc) -> list:
    """[(job, step, run)] з workflow-документа."""
    out = []
    for jid, job in aw.items((doc or {}).get("jobs") or {}) if isinstance(doc, dict) else ():
        if isinstance(job, dict):
            for i, st in enumerate(job.get("steps") or []):
                if isinstance(st, dict) and "run" in st:
                    out.append((jid, i, str(st["run"])))
    return out

# =========================================================================== агрегування на workflow

STAGE2_WF = (["exp_targets", "exp_ok", "exp_leaf", "exp_unresolved", "exp_depth_limit", "exp_unresolved_kinds",
              "nested_uses", "nested_remote", "nested_mutable_remote", "nested_mutable_third_party",
              "nested_mutable_in_publish_job", "nested_mutable_under_sha_pin",
              "nested_cache_definite", "nested_cache_possible", "nested_cache_definite_in_publish_job",
              "publish_jobs_expanded", "tot_mutable_remote", "tot_mutable_third_party",
              "tot_mutable_in_publish_job", "tot_cache_definite", "tot_cache_possible",
              "tot_cache_definite_in_publish_job", "tot_cache_possible_in_publish_job",
              "actions_js", "actions_composite", "actions_docker_image", "actions_docker_file",
              "actions_docker_mutable_image", "max_depth_reached",
              "pkg_manager", "pkg_manager_detail", "cache_conditional_resolved",
              "repo_list_status", "repo_workflows_n", "repo_untrusted_wf", "repo_untrusted_cache_write",
              "repo_untrusted_cache_write_possible", "repo_pr_cache_write", "repo_untrusted_files",
              "rq2_shared_cache_definite", "rq2_shared_cache_possible",
              "runnet_total", "runnet_classes", "runnet_in_publish_job"])


def _is_pub(u, pubset):
    return u["job"] in pubset


def aggregate(meta, rows, nested, info, wf_row):
    for u in rows + nested:
        init_s2(u)
    pub = {j for j, p in info["jobs"].items() if p}
    # publish-run у вкладених composite робить job релізного workflow публікаційним
    for u in rows + nested:
        if u.get("_nested_publish_run"):
            pub.add(u["job"])
    for c in nested:
        if not c.get("publish_job") and c["job"] in pub:
            c["publish_job"] = "nested_run"
    allr = rows + nested
    remote_n = [c for c in nested if c["kind"] in aw.REMOTE_KINDS]
    mut_n = [c for c in remote_n if aw.is_mutable(c)]
    remote_all = [u for u in allr if u["kind"] in aw.REMOTE_KINDS]
    mut_all = [u for u in remote_all if aw.is_mutable(u)]
    exp_rows = [u for u in allr if u["kind"] in EXPANDABLE and u.get("expand_status")]
    unres = [u for u in exp_rows if u["expand_status"] in UNRESOLVED and u["expand_status"] != "depth_limit"]
    d = dict(
        exp_targets=sum(u["kind"] in ("local_action", "local_workflow", "reusable_workflow") for u in rows),
        exp_ok=sum(u.get("expand_status") == "ok" for u in allr),
        exp_leaf=sum(u.get("expand_status") == "leaf" for u in allr),
        exp_unresolved=len(unres),
        exp_depth_limit=sum(u.get("expand_status") == "depth_limit" for u in allr),
        exp_unresolved_kinds=";".join(f"{k}:{v}" for k, v in sorted(Counter(
            f"{u['kind']}/{u['expand_status']}" for u in unres).items())),
        nested_uses=len(nested), nested_remote=len(remote_n), nested_mutable_remote=len(mut_n),
        nested_mutable_third_party=sum(c["owner_class"] == "third_party" for c in mut_n),
        nested_mutable_in_publish_job=sum(_is_pub(c, pub) for c in mut_n),
        nested_mutable_under_sha_pin=sum(bool(c.get("under_sha_pin")) for c in mut_n),
        nested_cache_definite=sum(c["cache_mode_s2"] in aw.DEFINITE for c in nested),
        nested_cache_possible=sum(c["cache_mode_s2"] in aw.POSSIBLE for c in nested),
        nested_cache_definite_in_publish_job=sum(c["cache_mode_s2"] in aw.DEFINITE and _is_pub(c, pub) for c in nested),
        publish_jobs_expanded=";".join(sorted(pub)),
        tot_mutable_remote=len(mut_all),
        tot_mutable_third_party=sum(u["owner_class"] == "third_party" for u in mut_all),
        tot_mutable_in_publish_job=sum(_is_pub(u, pub) for u in mut_all),
        tot_cache_definite=sum(u["cache_mode_s2"] in aw.DEFINITE for u in allr),
        tot_cache_possible=sum(u["cache_mode_s2"] in aw.POSSIBLE for u in allr),
        tot_cache_definite_in_publish_job=sum(u["cache_mode_s2"] in aw.DEFINITE and _is_pub(u, pub) for u in allr),
        tot_cache_possible_in_publish_job=sum(u["cache_mode_s2"] in aw.POSSIBLE and _is_pub(u, pub) for u in allr),
        actions_js=sum(u.get("action_runs") == "js" for u in remote_all),
        actions_composite=sum(u.get("action_runs") == "composite" for u in remote_all),
        actions_docker_image=sum(u.get("action_runs") == "docker_image" for u in remote_all),
        actions_docker_file=sum(u.get("action_runs") == "docker_file" for u in remote_all),
        actions_docker_mutable_image=sum(u.get("action_image_class") in ("docker_tag",) for u in remote_all),
        max_depth_reached=max([c["depth"] for c in nested] or [0]),
    )
    wf_row.update(d)

# =========================================================================== п. 2: інші workflow репозиторію


def cache_writes(u) -> bool:
    return u["cache_mode_s2"] in aw.DEFINITE | {"save_only"} and aw.action_id(u) not in CACHE_READ_ONLY


def cache_writes_possible(u) -> bool:
    return u["cache_mode_s2"] in aw.POSSIBLE and aw.action_id(u) not in CACHE_READ_ONLY


REPO_WF_COLS = ["repository", "git_commit", "path", "is_release_workflow", "status", "triggers",
                "untrusted", "pull_request", "uses_total", "nested_uses", "cache_write_definite",
                "cache_write_possible", "cache_read_only", "cache_detail", "fetched_at"]


class RepoScanner:
    def __init__(self, raw, gitrepos, expander, pkgjson):
        self.raw, self.git, self.exp, self.pkgjson = raw, gitrepos, expander, pkgjson
        self.cache = {}

    def scan(self, owner, repo, commit, release_paths: set) -> tuple[str, list]:
        key = (owner.lower(), repo.lower(), commit)
        if key in self.cache:
            return self.cache[key]
        st, entries = self.git.ls_tree(owner, repo, commit, ".github/workflows")
        out = []
        if st == "ok":
            pm, pmd = self.pkgjson(owner, repo, commit)
            for mode, typ, name in entries:
                if typ != "blob" or not re.search(r"\.ya?ml$", name):
                    continue
                text = self.raw.get(owner, repo, commit, name)
                r = {"repository": f"https://github.com/{owner}/{repo}", "git_commit": commit, "path": name,
                     "is_release_workflow": name in release_paths,
                     "fetched_at": self.raw.fetched_at(owner, repo, commit, name)}
                if text is None:
                    r["status"] = self.raw.status(owner, repo, commit, name) or "fetch_error"
                    out.append(r)
                    continue
                try:
                    rows, info = aw.analyze_text(text, {})
                except Exception as e:  # noqa: BLE001
                    r["status"] = "parse_error:" + type(e).__name__
                    out.append(r)
                    continue
                for u in rows:
                    u["publish_job"] = info["jobs"].get(u["job"], "")
                nested = expand_workflow(self.exp, rows, text, {"repository": r["repository"], "git_commit": commit})
                for u in rows + nested:
                    init_s2(u)
                    if u["cache_mode"] == "conditional" and aw.action_id(u) == "actions/setup-node":
                        resolve_conditional(u, pm, pmd, None)
                    elif u["kind"] == "action" and u["owner"] and (u["cache_mode"] == "default_unverified" or
                                                                   not u["cache_mode"]):
                        mt = self.exp.action_meta(u["owner"], u["repo"], u["ref"], u["subpath"])
                        d = mt["defaults"] if mt["status"] == "ok" else None
                        if u["cache_mode"]:
                            resolve_unverified(u, d, (info["triggers"] or [""])[0], "")
                        else:
                            generic_cache(u, d)
                allr = rows + nested
                trig = info["triggers"]
                r.update(status="ok", triggers=";".join(trig),
                         untrusted=";".join(t for t in trig if t in aw.UNTRUSTED_TRIGGERS),
                         pull_request="pull_request" in trig, uses_total=len(rows), nested_uses=len(nested),
                         cache_write_definite=sum(map(cache_writes, allr)),
                         cache_write_possible=sum(map(cache_writes_possible, allr)),
                         cache_read_only=sum(aw.action_id(u) in CACHE_READ_ONLY for u in allr),
                         cache_detail=";".join(sorted({f"{aw.action_id(u)}:{u['cache_mode_s2']}" for u in allr
                                                       if u["cache_mode_s2"] and u["cache_mode_s2"] != "disabled"})))
                out.append(r)
        self.cache[key] = (st, out)
        return st, out


def repo_columns(st, files, wf_path, release_reads_definite, release_reads_possible):
    others = [f for f in files if f["path"] != wf_path and f.get("status") == "ok"]
    unt = [f for f in others if f.get("untrusted")]
    unt_w = [f for f in unt if f.get("cache_write_definite")]
    unt_wp = [f for f in unt if f.get("cache_write_possible") and not f.get("cache_write_definite")]
    return dict(
        repo_list_status=st, repo_workflows_n=len(files),
        repo_untrusted_wf=len(unt), repo_untrusted_cache_write=len(unt_w),
        repo_untrusted_cache_write_possible=len(unt_wp),
        repo_pr_cache_write=sum(1 for f in others if f.get("pull_request") and f.get("cache_write_definite")),
        repo_untrusted_files=";".join(f"{f['path'].rsplit('/', 1)[-1]}[{f['untrusted']}]" for f in unt),
        # спільна область кешу: workflow з ненадійним тригером (base-гілка) пише кеш, релізний читає
        rq2_shared_cache_definite=bool(unt_w) and release_reads_definite,
        rq2_shared_cache_possible=bool(unt_w or unt_wp) and (release_reads_definite or release_reads_possible),
    )

# =========================================================================== п. 4: досяжність SHA

PINS_COLS = ["owner", "repo", "sha", "pin_check", "pin_versions", "uses_n", "refs_fetch", "present_after_refs",
             "reachable", "branches", "tags", "fetch_by_sha", "verdict", "checked_at"]


def check_pin(gitrepos, owner, repo, sha) -> dict:
    """verdict: on_branch | tag_only | pr_head | unreachable_fetchable (коміт поза гілками/тегами репозиторію,
    але GitHub віддає його за SHA: коміт з форку — impostor — або зниклий після force-push) | not_found."""
    from netcache import git, now_iso
    r = {"owner": owner, "repo": repo, "sha": sha, "checked_at": now_iso()}
    r["refs_fetch"] = gitrepos.fetch_refs(owner, repo)
    c = gitrepos.contains(owner, repo, sha)
    r.update(present_after_refs=c["present_after_refs"], branches=";".join(c["branches"][:10]),
             tags=";".join(c["tags"][:10]))
    if c["present_after_refs"] and (c["branches"] or c["tags"]):
        r["reachable"] = True
        r["verdict"] = "on_branch" if c["branches"] else "tag_only"
        return r
    r["reachable"] = False
    d = gitrepos.path(owner, repo)
    rc, _, err = git(["fetch", "-q", f"--filter={gitrepos.filt}", "origin", sha], cwd=d, timeout=300)
    r["fetch_by_sha"] = "ok" if rc == 0 else ("not_found" if "not our ref" in err or "unadvertised" in err
                                                else "error:" + err[:100])
    r["verdict"] = "unreachable_fetchable" if rc == 0 else "not_found"
    if rc == 0:  # голова відкритого PR? (refs/pull/N/head рекламуються через ls-remote)
        rc2, out, _ = git(["ls-remote", "origin", "refs/pull/*/head"], cwd=d, timeout=120)
        prs = [l.split("\t")[1] for l in out.splitlines() if l.startswith(sha)] if rc2 == 0 else []
        if prs:
            r["verdict"] = "pr_head"
            r["branches"] = ";".join(prs[:5])
    return r

# =========================================================================== головна функція


def run(args, parsed, all_rows, out: Path, pkg_meta: dict):
    """parsed: [(meta, rows, info, err, text)]; pkg_meta: package -> рядок packages.csv.
    Повертає (nested_rows, extra_wf_cols{package: dict}, stage2_summary)."""
    from netcache import GitRepos, RawCache

    netdir = Path(args.netcache) if args.netcache else args.corpus / "netcache"
    raw = RawCache(netdir, offline=args.offline)
    tagres = TagResolver(out / "refs_cache.json", offline=args.offline or not args.resolve_refs)
    exp = Expander(raw, max_depth=args.expand_depth, peel=load_peel(out / "refs_cache.json"),
                   resolve_tag=tagres)
    summary = {"expand_depth": args.expand_depth, "netcache": str(netdir)}
    extra = defaultdict(dict)

    def pkgjson(owner, repo, commit):
        return package_manager(raw.get(owner, repo, commit, "package.json"))

    # ---------------------------------------------------------------- п. 1
    nested_all = []
    work = [(m, r, i, t) for m, r, i, e, t in parsed if not e]

    def do_one(item):
        m, rows, info, text = item
        nested = expand_workflow(exp, rows, text, m)
        return m, rows, info, nested

    with ThreadPoolExecutor(args.workers) as ex:
        results = list(ex.map(do_one, work))
    tagres.save()

    # ref-класи вкладених віддалених uses (тег/гілка) — той самий refs_cache.json
    nested_flat = [c for _, _, _, n in results for c in n]
    if args.resolve_refs and nested_flat:
        aw.resolve_refs(nested_flat, out / "refs_cache.json", args.workers)
    for c in nested_flat:
        c["mutable"] = aw.is_mutable(c)

    # ---------------------------------------------------------------- п. 3
    for m, rows, info, nested in results:
        p = pkg_meta.get(m["package"], {})
        rp = repo_of(m.get("repository", ""))
        pm, pmd = (pkgjson(*rp, m["git_commit"]) if (rp and m.get("git_commit") and args.package_json)
                   else ("", "not checked"))
        resolved = 0
        for u in rows + nested:
            init_s2(u)
            aid = aw.action_id(u)
            if args.package_json and u["cache_mode"] == "conditional" and aid == "actions/setup-node":
                resolve_conditional(u, pm, pmd, None)
                resolved += 1
            elif u["kind"] == "action" and not u["cache_mode"] and u.get("action_meta_status") == "ok" \
                    and aid not in KNOWN_CACHE_RULES:
                mt = exp.action_meta(u["owner"], u["repo"], u["ref"], u["subpath"])
                generic_cache(u, mt["defaults"])
            elif args.package_json and u["cache_mode"] == "default_unverified":
                mt = exp.action_meta(u["owner"], u["repo"], u["ref"], u["subpath"]) if u["owner"] else None
                resolve_unverified(u, mt["defaults"] if mt and mt["status"] == "ok" else None,
                                   p.get("event_name", ""), p.get("workflow_ref", ""))
                resolved += 1
        extra[m["package"]].update(pkg_manager=pm, pkg_manager_detail=pmd, cache_conditional_resolved=resolved)

    # ---------------------------------------------------------------- агрегування п. 1/3
    for m, rows, info, nested in results:
        wf = {}
        aggregate(m, rows, nested, info, wf)
        extra[m["package"]].update(wf)
        nested_all.extend(nested)

    # ---------------------------------------------------------------- п. 2
    repo_rows = []
    if args.repo_workflows:
        gitrepos = GitRepos(netdir, "git-commits", "blob:none")
        scanner = RepoScanner(raw, gitrepos, exp, pkgjson)
        release_paths = defaultdict(set)
        for m, *_ in results:
            rp = repo_of(m.get("repository", ""))
            if rp and m.get("git_commit"):
                release_paths[(rp[0].lower(), rp[1].lower(), m["git_commit"])].add(m["workflow_path"])
        keys = sorted(release_paths)

        def scan(k):
            o, r_, c = k
            rp = None
            for m, *_ in results:
                x = repo_of(m.get("repository", ""))
                if x and x[0].lower() == o and x[1].lower() == r_:
                    rp = x
                    break
            return k, scanner.scan(rp[0], rp[1], c, release_paths[k])

        with ThreadPoolExecutor(max(2, args.workers // 2)) as ex:
            scanned = dict(ex.map(scan, keys))
        for k, (st, files) in scanned.items():
            repo_rows.extend(files)
        for m, rows, info, nested in results:
            rp = repo_of(m.get("repository", ""))
            if not rp:
                continue
            st, files = scanned.get((rp[0].lower(), rp[1].lower(), m["git_commit"]), ("no_repo", []))
            e = extra[m["package"]]
            extra[m["package"]].update(repo_columns(st, files, m["workflow_path"],
                                                    e["tot_cache_definite"] > 0, e["tot_cache_possible"] > 0))
        summary["repo_workflows"] = {
            "repo_commits": len(scanned),
            "list_status": dict(Counter(st for st, _ in scanned.values())),
            "files": len(repo_rows),
            "files_untrusted": sum(1 for f in repo_rows if f.get("untrusted")),
            "files_untrusted_cache_write": sum(1 for f in repo_rows if f.get("untrusted") and f.get("cache_write_definite")),
            "untrusted_by_trigger": dict(Counter(t for f in repo_rows for t in (f.get("untrusted") or "").split(";") if t)),
        }

    # ---------------------------------------------------------------- п. 4
    pin_rows = []
    if args.check_pins:
        gref = GitRepos(netdir, "git-refs", "tree:0")
        cand = defaultdict(lambda: {"n": 0, "checks": set(), "versions": set()})
        for u in all_rows + nested_all:
            if u.get("pin_check") in ("untagged", "other_tag") and u["kind"] in ("action", "reusable_workflow"):
                c = cand[(u["owner"].lower(), u["repo"].lower(), u["ref"])]
                c["n"] += 1
                c["checks"].add(u["pin_check"])
                c["versions"].add(u.get("pin_version", ""))
        with ThreadPoolExecutor(max(2, args.workers // 2)) as ex:
            res = list(ex.map(lambda k: check_pin(gref, *k), sorted(cand)))
        for r in res:
            c = cand[(r["owner"], r["repo"], r["sha"])]
            r.update(pin_check=";".join(sorted(c["checks"])), pin_versions=";".join(sorted(c["versions"])),
                     uses_n=c["n"])
            pin_rows.append(r)
        verdict = {(r["owner"], r["repo"], r["sha"]): r["verdict"] for r in pin_rows}
        for u in all_rows + nested_all:
            v = verdict.get((u["owner"].lower(), u["repo"].lower(), u["ref"])) if u.get("owner") else None
            if v:
                u["pin_reachability"] = v
        summary["pins"] = {"unique_sha": len(pin_rows), "verdict": dict(Counter(r["verdict"] for r in pin_rows)),
                           "verdict_uses": dict(Counter(u.get("pin_reachability") for u in all_rows + nested_all
                                                        if u.get("pin_reachability")))}

    # ---------------------------------------------------------------- п. 5
    net_rows = []
    if args.run_net:
        for m, rows, info, nested in results:
            rp = repo_of(m.get("repository", ""))
            deps = deps_of(raw.get(rp[0], rp[1], m["git_commit"], "package.json")) if rp else set()
            pub = set(filter(None, extra[m["package"]].get("publish_jobs_expanded", "").split(";")))
            text = next(t for mm, r, i, e, t in parsed if mm is m)
            scripts = [(j, s, run_, f"{m.get('workflow_path')}", 0) for j, s, run_ in
                       run_scripts_of_doc(aw.load_workflow(text))]
            # run: у розгорнутих composite і reusable workflow (depth 1..) — із кешу Expander
            for c in rows + nested:
                tgt = c.get("_target")
                if c.get("expand_status") != "ok" or not tgt:
                    continue
                if c["kind"] in ("action", "local_action"):
                    mt = exp.action_meta(*tgt)
                    for i, st in enumerate(mt["steps"]):
                        if isinstance(st, dict) and "run" in st:
                            scripts.append((c["job"], i, str(st["run"]), mt["file"], c.get("depth", 0) + 1))
                else:
                    wf = exp.workflow(*tgt)
                    for j, i, run_ in run_scripts_of_doc(wf.get("doc")):
                        scripts.append((c["job"], f"{j}/{i}", run_, wf["file"], c.get("depth", 0) + 1))
            found = []
            for job, step, script, src, depth in scripts:
                for cls, frag in run_net_findings(script, deps, extra[m["package"]].get("pkg_manager_detail", "")):
                    found.append({"package": m["package"], "version": m["version"],
                                  "workflow_path": m["workflow_path"], "job": job, "step": step,
                                  "source": src, "depth": depth, "class": cls, "fragment": frag,
                                  "publish_job": job in pub})
            net_rows.extend(found)
            cls_c = Counter(f["class"] for f in found if f["class"] not in NOT_COUNTED)
            extra[m["package"]].update(runnet_total=sum(cls_c.values()),
                                       runnet_classes=";".join(f"{k}:{v}" for k, v in sorted(cls_c.items())),
                                       runnet_in_publish_job=sum(1 for f in found if f["publish_job"]
                                                                 and f["class"] not in NOT_COUNTED))

    summary["raw_fetch"] = dict(raw.stats)
    summary["snapshot"] = raw.snapshot_range()
    tagres.save()  # тег-об'єкти з п. 2 (інші workflow репозиторію) — теж у refs_cache.json
    return nested_all, extra, repo_rows, pin_rows, net_rows, summary


def write_csv(path, rows, cols):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


USES_S2 = STAGE2_USES + ["cache_mode_s2", "cache_detail_s2", "cache_resolved_by", "pin_reachability"]


def unique_workflows(wf_rows):
    ok = [w for w in wf_rows if not w["parse_error"]]
    seen, uniq = set(), []
    for w in ok:
        key = w["workflow_sha256"] or (w["repository"], w["git_commit"], w["workflow_path"])
        if key not in seen:
            seen.add(key)
            uniq.append(w)
    return ok, uniq


def summarize(wf_rows, uses_rows, nested, s2, args):
    """Частки на двох рівнях: пакет (n = рядки workflows.csv) і унікальний workflow (sha256)."""
    ok, uniq = unique_workflows(wf_rows)

    def share(pred):
        k = sum(1 for w in ok if pred(w))
        ku = sum(1 for w in uniq if pred(w))
        return {"n": k, "pct": round(100 * k / len(ok), 1) if ok else None,
                "n_unique": ku, "pct_unique": round(100 * ku / len(uniq), 1) if uniq else None}

    g = lambda w, k: w.get(k) or 0  # noqa: E731
    shares = {
        # п. 1
        "needs_expansion_stage1": share(lambda w: g(w, "needs_expansion") > 0),
        "expansion_unresolved": share(lambda w: g(w, "exp_unresolved") > 0),
        "expansion_depth_limit": share(lambda w: g(w, "exp_depth_limit") > 0),
        "any_mutable_remote_stage1": share(lambda w: g(w, "mutable_remote") > 0),
        "any_mutable_remote_total": share(lambda w: g(w, "tot_mutable_remote") > 0),
        "mutable_only_transitive": share(lambda w: g(w, "mutable_remote") == 0 and g(w, "tot_mutable_remote") > 0),
        "mutable_under_sha_pin": share(lambda w: g(w, "nested_mutable_under_sha_pin") > 0),
        "all_remote_pinned_total": share(lambda w: (g(w, "uses_remote") + g(w, "nested_remote")) > 0
                                         and g(w, "tot_mutable_remote") == 0),
        "mutable_in_publish_job_total": share(lambda w: g(w, "tot_mutable_in_publish_job") > 0),
        "any_mutable_third_party_total": share(lambda w: g(w, "tot_mutable_third_party") > 0),
        "cache_definite_total": share(lambda w: g(w, "tot_cache_definite") > 0),
        "cache_definite_in_publish_job_total": share(lambda w: g(w, "tot_cache_definite_in_publish_job") > 0),
        "cache_possible_only_total": share(lambda w: g(w, "tot_cache_definite") == 0 and g(w, "tot_cache_possible") > 0),
        "cache_only_transitive": share(lambda w: g(w, "cache_definite") == 0 and g(w, "nested_cache_definite") > 0),
        "uses_composite_action": share(lambda w: g(w, "actions_composite") > 0),
        "uses_docker_action": share(lambda w: g(w, "actions_docker_image") + g(w, "actions_docker_file") > 0),
        # п. 2
        "repo_untrusted_workflow": share(lambda w: g(w, "repo_untrusted_wf") > 0),
        "repo_untrusted_cache_write": share(lambda w: g(w, "repo_untrusted_cache_write") > 0),
        "rq2_shared_cache_definite": share(lambda w: bool(w.get("rq2_shared_cache_definite"))),
        "rq2_shared_cache_possible": share(lambda w: bool(w.get("rq2_shared_cache_possible"))),
        # п. 5
        "runnet_any": share(lambda w: g(w, "runnet_total") > 0),
        "runnet_in_publish_job": share(lambda w: g(w, "runnet_in_publish_job") > 0),
    }
    remote_n = [c for c in nested if c["kind"] in aw.REMOTE_KINDS]
    allr = uses_rows + nested
    return {
        **s2,
        "levels": {"packages": len(ok), "unique_workflows_sha256": len(uniq),
                   "unique_repo_commit_path": len({(w["repository"], w["git_commit"], w["workflow_path"]) for w in ok})},
        "workflow_shares": shares,
        "nested_uses": {"total": len(nested), "remote": len(remote_n),
                        "by_depth": dict(Counter(c["depth"] for c in nested)),
                        "by_ref_class": dict(Counter(c["ref_class"] for c in nested)),
                        "remote_mutable": sum(aw.is_mutable(c) for c in remote_n),
                        "remote_mutable_under_sha_pin": sum(aw.is_mutable(c) and bool(c.get("under_sha_pin")) for c in remote_n)},
        "expand_status": dict(Counter(u.get("expand_status") for u in allr if u.get("expand_status"))),
        "action_runs": dict(Counter(u.get("action_runs") for u in allr if u.get("action_runs"))),
        "action_runs_by_ref_class": dict(Counter(f"{u['ref_class']}/{u.get('action_runs')}" for u in allr
                                                 if u.get("action_runs") and u["kind"] == "action")),
        "cache_modes_s2": dict(Counter(u.get("cache_mode_s2") for u in allr if u.get("cache_mode_s2"))),
        "cache_resolved_by": dict(Counter(u.get("cache_resolved_by") for u in allr if u.get("cache_resolved_by"))),
        "top_nested_mutable": Counter(aw.action_id(c) or c["raw"] for c in remote_n if aw.is_mutable(c)).most_common(20),
    }


RUN_NET_COLS = ["package", "version", "workflow_path", "job", "step", "source", "depth", "class",
                "fragment", "publish_job"]
