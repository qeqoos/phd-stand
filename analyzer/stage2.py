"""Етап 2 аналізатора (0.2.0; RQ2 shared cache — 0.2.2): постобробка рядків етапу 1 і нові таблиці.

п. 1  розгортання (expand.py) -> uses_nested.csv, колонки exp_*/nested_*/tot_* у workflows.csv
п. 2  інші workflow репозиторію на коміті релізу -> repo_workflows.csv, колонки repo_* і rq2_*
п. 3  package.json на коміті: setup-node v5+ `conditional`; setup-bun / setup-uv за action.yml на ref
п. 4  досяжність SHA з pin_check untagged|other_tag -> pins_reachability.csv
п. 5  мережеві завантаження в run: -> run_net.csv, колонки runnet_*
"""
from __future__ import annotations

import csv
import datetime as dt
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

# 0.2.2: нові колонки RQ2 shared cache (rq2_v022)
RQ2_V022_COLS = ["build_time_rekor", "build_cache_ro_regime", "build_near_cache_ro_change",
                 "rq2_shared_cache_struct", "rq2_sc_rule_if", "rq2_sc_rule_keys", "rq2_sc_rule_platform",
                 "rq2_sc_rule_reader", "rq2_shared_cache_keys", "rq2_shared_cache_keys_possible",
                 "rq2_shared_cache_keys_publish_reader", "rq2_shared_cache_reader_kind",
                 "rq2_shared_cache_effective", "rq2_shared_cache_effective_possible",
                 "rq2_shared_cache_publish_reader", "rq2_shared_cache_s2_struct", "rq2_shared_cache_s2",
                 "rq2_shared_cache_s2_writer", "rq2_s2_checkout_head", "rq2_s2_run_artifact", "rq2_s2_agent_shell",
                 "rq2_shared_cache_pairs"]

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
              "runnet_total", "runnet_classes", "runnet_in_publish_job"]
             + RQ2_V022_COLS)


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


# =========================================================================== 0.2.2: RQ2 shared cache, уточнення
# Правила (manual-2026-12/README.md, розд. 2.5; кожне — окрема колонка):
#   1) режим платформи за Rekor-часом збірки + явний cache-mode писача;
#   2) умови if: за github.event_name (job / крок / кроки composite і reusable);
#   3) сумісність ключів і path писача й читача;
#   4) привілеї читача (publish-job = OIDC ∪ публікація);
#   5) підознака S2 (ненадійний job виконує код зовнішнього автора);
#   6) дедуплікація в summary (any за sha256 і за (repo, commit, path)).
# Документація GitHub (перевірено 05.12.2026): dependency-caching («Read-only cache for untrusted triggers»,
# «cache-mode»), changelog 2026-06-26 і 2026-09-10.

CACHE_RO_SINCE = dt.datetime(2026, 6, 26, tzinfo=dt.timezone.utc)
CACHE_RO_NEAR = dt.timedelta(days=2)
CACHE_WRITE_MODES = {"write", "write-only"}
_INTEGRATED = re.compile(r'"integratedTime"\s*:\s*"?(\d+)')


def build_time(att_path: Path):
    """Мінімальний integratedTime (Unix-час Rekor) з файлу атестацій пакета -> datetime UTC | None."""
    try:
        ts = [int(x) for x in _INTEGRATED.findall(Path(att_path).read_text())]
    except OSError:
        return None
    return dt.datetime.fromtimestamp(min(ts), dt.timezone.utc) if ts else None


def attestation_path(corpus: Path, package: str, version: str) -> Path:
    return Path(corpus) / "attestations" / f"{package.replace('/', '__')}@{version}.json"

# --------------------------------------------------------------------------- правило 2: if: за github.event_name


def _strip_expr(s: str) -> str:
    s = s.strip()
    if s.startswith("${{") and s.endswith("}}"):
        s = s[3:-2].strip()
    return s


def _split_top(s: str, op: str) -> list:
    """Розбиває вираз за op (&& / ||) на верхньому рівні дужок, поза рядками в лапках."""
    out, depth, q, cur, i = [], 0, None, [], 0
    while i < len(s):
        ch = s[i]
        if q:
            cur.append(ch)
            if ch == q:
                q = None
        elif ch in "'\"":
            q = ch
            cur.append(ch)
        elif ch == "(":
            depth += 1
            cur.append(ch)
        elif ch == ")":
            depth -= 1
            cur.append(ch)
        elif depth == 0 and s.startswith(op, i):
            out.append("".join(cur))
            cur = []
            i += len(op)
            continue
        else:
            cur.append(ch)
        i += 1
    out.append("".join(cur))
    return [p.strip() for p in out]


def _unparen(s: str) -> str:
    s = s.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        for i, ch in enumerate(s):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0 and i < len(s) - 1:
                return s  # (a) && (b) — зовнішні дужки не одні
        s = s[1:-1].strip()
    return s


_EV_EQ = re.compile(r"^github\.event_name\s*==\s*'([^']+)'$|^'([^']+)'\s*==\s*github\.event_name$")
_EV_IN = re.compile(r"^contains\(\s*fromJSON\(\s*'(\[[^']*\])'\s*\)\s*,\s*github\.event_name\s*\)$", re.I)


def event_restriction(expr: str):
    """Множина подій, якою вираз явно обмежує github.event_name, або None (не обмеження / невідомо).
    Розпізнаються: event_name == 'x'; contains(fromJSON('[..]'), github.event_name); диз'юнкція таких."""
    e = _unparen(expr)
    m = _EV_EQ.match(e)
    if m:
        return {m.group(1) or m.group(2)}
    m = _EV_IN.match(e)
    if m:
        try:
            v = json.loads(m.group(1))
        except ValueError:
            return None
        return {str(x) for x in v} if isinstance(v, list) else None
    parts = _split_top(e, "||")
    if len(parts) > 1:
        sets = [event_restriction(p) for p in parts]
        if all(x is not None for x in sets):
            return set().union(*sets)
    return None


def events_allowed(conds, triggers) -> set:
    """Події файла, за яких крок може виконатися з огляду на умови if: ланцюжка (job, крок, composite…).
    Консервативно: обмежує лише кон'юнкт з явним переліком подій; ||, !, != та інше — без змін."""
    allowed = set(triggers)
    for cond in conds or ():
        if cond is None or cond == "":
            continue
        if cond is False:
            return set()
        if cond is True:
            continue
        s = _strip_expr(str(cond))
        if len(_split_top(s, "||")) > 1:
            r = event_restriction(s)
            if r is not None:
                allowed &= r
            continue
        for part in _split_top(s, "&&"):
            r = event_restriction(part)
            if r is not None:
                allowed &= r
    return allowed

# --------------------------------------------------------------------------- правило 3: ключі й path

UNK = "\x00"  # невідома/динамічна частина ключа
_EXPR = re.compile(r"\$\{\{(.*?)\}\}", re.S)
_CTX = re.compile(r"\b(?:inputs|env|matrix|steps|github|needs|vars|secrets|job|strategy)\.")


def norm_template(v):
    """Ключ/шлях кешу -> шаблон: runner.os / runner.arch / hashFiles(літерали) — детерміновані токени,
    решта ${{ }} — UNK. None, якщо значення немає."""
    if v is None:
        return None

    def rep(m):
        e = m.group(1).strip()
        if e == "runner.os":
            return "\x01os\x01"
        if e == "runner.arch":
            return "\x01arch\x01"
        mm = re.fullmatch(r"hashFiles\((.*)\)", e, re.S)
        if mm and not _CTX.search(mm.group(1)):
            args = sorted(a.strip().strip("'\"") for a in mm.group(1).split(","))
            return "\x01h:" + ",".join(args) + "\x01"
        return UNK
    return _EXPR.sub(rep, str(v).strip())


def norm_path(v):
    if v is None or str(v).strip() == "":
        return None
    return "\n".join(sorted(norm_template(l.strip()) for l in str(v).splitlines() if l.strip()))


def _hash_tok(lock):
    t = norm_path(lock)
    return UNK if t is None or UNK in t else "\x01h:" + t + "\x01"


def cache_spec(u: dict) -> dict:
    """{family, aid, path, key, restore} для запису/читання кешу.
    setup-node: node-cache-<os>-<arch>-<pm>-<hash lockfile> (dist/setup, cache-utils), path = сховище pm;
    pnpm/action-setup, pnpm/setup: сховище pnpm, ключ за lockfile (формат префікса не звірено);
    actions/cache[/save|/restore]: key, restore-keys, path з with:; інші — лише сімейство (ключ невідомий)."""
    aid = aw.action_id(u)
    w = u.get("_with") or {}
    w = w if isinstance(w, dict) else {}
    if aid == "actions/setup-node":
        c = w.get("cache")
        pm = str(c).strip().lower() if c not in (None, "") else ("npm" if u.get("cache_mode_s2") == "default_on" else "")
        if not pm or "${{" in pm:
            return dict(family="setup-node", aid=aid, path=None, key=None, restore=[])
        lock = w.get("cache-dependency-path")
        h = _hash_tok(lock) if lock not in (None, "") else f"\x01default:{pm}\x01"
        return dict(family="setup-node", aid=aid, path=f"<setup-node:{pm}>",
                    key=f"node-cache-\x01os\x01-\x01arch\x01-{pm}-{h}", restore=[])
    if aid in ("pnpm/action-setup", "pnpm/setup"):
        if aid == "pnpm/action-setup":
            lock = w.get("cache_dependency_path") or "pnpm-lock.yaml"
        else:
            wd = str(w.get("working-directory") or ".").strip().strip("/")
            lock = w.get("cache-dependency-path") or (("" if wd in ("", ".") else wd + "/") + "pnpm-lock.yaml")
        return dict(family="pnpm", aid=aid, path="<pnpm-store>", key=f"<{aid}>-{_hash_tok(lock)}", restore=[])
    if aid in ("actions/cache", "actions/cache/save", "actions/cache/restore"):
        rk = w.get("restore-keys")
        restore = [norm_template(l.strip()) for l in str(rk).splitlines() if l.strip()] if rk else []
        return dict(family="actions/cache", aid=aid, path=norm_path(w.get("path")),
                    key=norm_template(w.get("key")), restore=restore)
    return dict(family=aid, aid=aid, path=f"<{aid}>", key=None, restore=[])


_ORD = {"none": 0, "possible": 1, "definite": 2}


def _key_compat(wk, cands) -> str:
    """Пошук GitHub: точний key -> префікс key -> restore-keys по черзі (docs, dependency-caching)."""
    if wk is None or not cands or cands[0] is None:
        return "possible"
    best = "none"
    d_w = wk.split(UNK)[0]
    for p in cands:
        if not p:
            continue
        if UNK not in p:
            r = "definite" if wk.startswith(p) else ("possible" if UNK in wk and p.startswith(d_w) else "none")
        else:
            d_p = p.split(UNK)[0]
            r = "possible" if (d_w.startswith(d_p) or d_p.startswith(d_w)) else "none"
        best = max(best, r, key=_ORD.get)
    return best


def key_compat(writer: dict, reader: dict) -> str:
    """definite: однакові сімейство і path, ключ збігається / читач (key або restore-keys) — префікс ключа писача;
    possible: ключ або path динамічні / невідомі; none: різні префікси або path."""
    if writer["family"] == "pnpm" and reader["family"] == "pnpm" and writer["aid"] != reader["aid"]:
        return "possible"  # pnpm/setup ↔ pnpm/action-setup: формат ключа не звірено
    wp, rp = writer["path"], reader["path"]
    if wp is None or rp is None or UNK in wp or UNK in rp:
        cap = "possible"
    elif wp != rp:
        return "none"
    else:
        cap = "definite"
    k = _key_compat(writer["key"], [reader["key"]] + list(reader["restore"]))
    return min(cap, k, key=_ORD.get)

# --------------------------------------------------------------------------- правило 5: S2 (код зовнішнього автора)

_HEAD = re.compile(r"github\.event\.pull_request\.head\.(?:sha|ref|repo)|github\.head_ref\b"
                   r"|github\.event\.workflow_run\.head_(?:sha|branch|repository)"
                   r"|refs/pull/\$\{\{\s*github\.event\.(?:pull_request\.)?number")
_GIT_CO = re.compile(r"\bgit\s+(?:checkout|fetch|switch|reset|worktree\s+add|pull)\b|\bgh\s+pr\s+checkout\b")
_DL = {"actions/download-artifact", "dawidd6/action-download-artifact"}
_AGENT = re.compile(r"--allow-all-tools\b|--dangerously-skip-permissions\b|--dangerously-bypass-approvals-and-sandbox\b"
                    r"|--yolo\b|--allowedTools[=\s]+[\"']?[^\n]*\bBash\b|allowed_tools\s*[:=]\s*[\"']?[^\n]*\bBash\b")
_RUNNERS = r"(?:bash|sh|zsh|node|python3?|ruby|perl|bun|deno\s+run|source|\.)"


def _env_head_vars(*envs) -> set:
    out = set()
    for e in envs:
        for k, v in aw.items(e) if isinstance(e, dict) else ():
            if isinstance(v, str) and _HEAD.search(v):
                out.add(str(k))
    return out


def s2_job_flags(job: dict, wf_env=None) -> set:
    """Підтипи S2 для одного job (без претензії на повноту, див. README):
    checkout_head — actions/checkout з ref/repository голови PR / workflow_run, або git checkout|fetch… / gh pr checkout
                    у run: з таким виразом (зокрема через змінну env);
    run_artifact  — завантажений артефакт (download-artifact) виконується: шлях артефакту в команді запуску,
                    локальний action з нього, або артефакт розпаковано в корінь workspace і далі запускаються скрипти;
    agent_shell   — агент з shell-інструментами (gh-aw/Copilot --allow-all-tools, Claude Code --allowedTools … Bash,
                    --dangerously-skip-permissions / --yolo) у run: або with:."""
    flags = set()
    if not isinstance(job, dict):
        return flags
    steps = [s for s in (job.get("steps") or []) if isinstance(s, dict)]
    head_vars = _env_head_vars(wf_env, job.get("env"))
    art_paths, art_root = [], False
    for st in steps:
        uses = str(st.get("uses", ""))
        aid = uses.split("@", 1)[0].lower()
        w = st.get("with") if isinstance(st.get("with"), dict) else {}
        if aid == "actions/checkout" and any(_HEAD.search(str(w.get(k, ""))) for k in ("ref", "repository")):
            flags.add("checkout_head")
        if aid in _DL:
            p = str(w.get("path", "") or "").strip()
            p = re.sub(r"^\$\{\{\s*github\.workspace\s*\}\}/?", "", p).strip().lstrip("./") if p else ""
            if p in ("", "."):
                art_root = True
            else:
                art_paths.append(p.rstrip("/"))
        if uses.startswith("./") and any(uses[2:].startswith(p) for p in art_paths):
            flags.add("run_artifact")
        text = " ".join([str(st.get("run", ""))] + [str(v) for _, v in aw.items(w)])
        if _AGENT.search(text):
            flags.add("agent_shell")
        if "run" in st:
            run = aw.strip_shell_comments(st["run"])
            vars_ = head_vars | _env_head_vars(st.get("env"))
            for line in run.splitlines():
                if _GIT_CO.search(line) and (_HEAD.search(line) or "gh pr checkout" in line or
                                             any(re.search(r"\$\{?" + re.escape(v) + r"\b", line) for v in vars_)):
                    flags.add("checkout_head")
            for p in art_paths:
                pe = r"[\"']?(?:\./)?" + re.escape(p) + r"/"
                if re.search(rf"(?:^|[\s;&|(]){_RUNNERS}\s+{pe}|chmod\s+\+x\s+{pe}|(?:^|[\s;&|(])\./{re.escape(p)}/\S", run, re.M):
                    flags.add("run_artifact")
            if art_root and re.search(r"(?:^|[\s;&|(])(?:npm|pnpm|yarn|bun|npx|make|\./)", run, re.M):
                flags.add("run_artifact")
    return flags

# --------------------------------------------------------------------------- зведення на пакет


def _writable(cm, after: bool) -> bool:
    """Чи може ненадійна подія писати в область default branch на дату збірки (правило 1)."""
    return (not after) or str(cm or "").strip().lower() in CACHE_WRITE_MODES


def rq2_v022(unt_files, readers, release_reads_definite, struct: bool, btime) -> dict:
    """unt_files — інші workflow репозиторію з ненадійним тригером; readers — [{spec, job, priv}]
    кеш-читання релізного workflow (definite); btime — час збірки (Rekor) або None."""
    after = btime is not None and btime >= CACHE_RO_SINCE
    near = btime is not None and abs(btime - CACHE_RO_SINCE) <= CACHE_RO_NEAR
    writers = [(f, w) for f in unt_files if f.get("cache_write_definite") for w in f.get("_writers", [])]
    pairs = []
    for f, w in writers:
        for r in readers:
            pairs.append((f, w, r, key_compat(w["spec"], r["spec"])))
    ev = [(f, w, r, c) for f, w, r, c in pairs if w["untrusted_ev"]]
    keys = [p for p in ev if p[3] == "definite"]
    keys_pos = [p for p in ev if p[3] != "none"]
    eff = [p for p in keys if _writable(p[1]["cm"], after)]
    eff_pos = [p for p in keys_pos if _writable(p[1]["cm"], after)]
    s2_jobs = [(f, j) for f in unt_files for j in f.get("_s2", []) if j["untrusted_ev"] and j["flags"]]
    s2_eff = [(f, j) for f, j in s2_jobs if _writable(j["cm"], after)]
    s2_writer = [(f, j) for f, j in s2_eff
                 if any(w["job"] == j["job"] and w["untrusted_ev"] for w in f.get("_writers", []))]
    kinds = {"publish" if r["priv"] else "nonpriv" for _, _, r, _ in keys}
    rd = bool(release_reads_definite)

    def fmt(p):
        f, w, r, c = p
        return (f"{f['path'].rsplit('/', 1)[-1]}:{w['job']}:{w['spec']['aid']}->{r['job']}:{r['spec']['aid']}"
                f"={c}{'' if w['untrusted_ev'] else '/trusted_ev'}{'/rw' if _writable(w['cm'], after) else '/ro'}")
    return dict(
        build_time_rekor=btime.isoformat() if btime else "",
        build_cache_ro_regime=("" if btime is None else after),
        build_near_cache_ro_change=near,
        rq2_shared_cache_struct=struct,
        # окремі правила поверх struct (розклад впливу)
        rq2_sc_rule_if=struct and any(w["untrusted_ev"] for _, w in writers),
        rq2_sc_rule_keys=struct and any(c == "definite" for *_, c in pairs),
        rq2_sc_rule_platform=struct and any(_writable(w["cm"], after) for _, w in writers),
        rq2_sc_rule_reader=struct and any(r["priv"] for r in readers),
        # кумулятивні ознаки
        rq2_shared_cache_keys=bool(keys),
        rq2_shared_cache_keys_possible=bool(keys_pos),
        rq2_shared_cache_keys_publish_reader=any(r["priv"] for _, _, r, _ in keys),
        rq2_shared_cache_reader_kind=";".join(sorted(kinds)),
        rq2_shared_cache_effective=bool(eff),
        rq2_shared_cache_effective_possible=bool(eff_pos),
        rq2_shared_cache_publish_reader=any(r["priv"] for _, _, r, _ in eff),
        rq2_shared_cache_s2_struct=rd and bool(s2_jobs),
        rq2_shared_cache_s2=rd and bool(s2_eff),
        rq2_shared_cache_s2_writer=rd and bool(s2_writer),
        rq2_s2_checkout_head=rd and any("checkout_head" in j["flags"] for _, j in s2_jobs),
        rq2_s2_run_artifact=rd and any("run_artifact" in j["flags"] for _, j in s2_jobs),
        rq2_s2_agent_shell=rd and any("agent_shell" in j["flags"] for _, j in s2_jobs),
        rq2_shared_cache_pairs=";".join(sorted({fmt(p) for p in pairs if p[3] != "none"}))[:600],
    )





REPO_WF_COLS = ["repository", "git_commit", "path", "is_release_workflow", "status", "triggers",
                "untrusted", "pull_request", "uses_total", "nested_uses", "cache_write_definite",
                "cache_write_possible", "cache_read_only", "cache_detail", "fetched_at",
                # 0.2.2
                "cache_write_untrusted_ev", "cache_mode_decl", "s2_checkout_head", "s2_run_artifact",
                "s2_agent_shell"]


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
                self._v022(r, text, allr, trig)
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


    @staticmethod
    def _v022(r: dict, text: str, allr: list, trig: list):
        """0.2.2: записи кешу з подіями (if:) і cache-mode, підтипи S2 за job. _writers/_s2 — не в CSV."""
        doc = aw.load_workflow(text)
        jobs = doc.get("jobs") or {}
        wf_cm = doc.get("cache-mode")
        unt = set(aw.UNTRUSTED_TRIGGERS)

        def cm_of(job_id, nested_cm=None):
            j = jobs.get(job_id) if isinstance(jobs, dict) else None
            cm = (j.get("cache-mode") if isinstance(j, dict) else None) or wf_cm
            return cm if cm else nested_cm  # явний режим викликача обмежує викликаний workflow

        writers = []
        for u in allr:
            if not cache_writes(u):
                continue
            ev = events_allowed(u.get("_conds"), trig)
            writers.append(dict(job=u["job"], events=sorted(ev), untrusted_ev=bool(ev & unt),
                                cm=cm_of(u["job"], u.get("_cm_called")), spec=cache_spec(u)))
        s2 = []
        for jid, job in aw.items(jobs) if isinstance(jobs, dict) else ():
            if not isinstance(job, dict):
                continue
            ev = events_allowed([job.get("if")], trig)
            s2.append(dict(job=jid, untrusted_ev=bool(ev & unt), cm=cm_of(jid),
                           flags=s2_job_flags(job, doc.get("env"))))
        r["_writers"], r["_s2"] = writers, s2
        decl = ([f"wf:{wf_cm}"] if wf_cm else []) + [f"{jid}:{j.get('cache-mode')}" for jid, j in aw.items(jobs)
                                                    if isinstance(j, dict) and j.get("cache-mode")]
        r.update(cache_write_untrusted_ev=sum(w["untrusted_ev"] for w in writers), cache_mode_decl=";".join(decl),
                 **{f"s2_{k}": ";".join(j["job"] for j in s2 if j["untrusted_ev"] and k in j["flags"])
                    for k in ("checkout_head", "run_artifact", "agent_shell")})


def reader_specs(rows_all: list, pub: set) -> list:
    """Кеш-читання релізного workflow (definite, без actions/cache/save) з ознакою привілейованого job."""
    return [dict(job=u["job"], priv=u["job"] in pub, spec=cache_spec(u)) for u in rows_all
            if u.get("cache_mode_s2") in aw.DEFINITE and aw.action_id(u) != "actions/cache/save"]


def repo_columns(st, files, wf_path, release_reads_definite, release_reads_possible, readers=(), btime=None):
    others = [f for f in files if f["path"] != wf_path and f.get("status") == "ok"]
    unt = [f for f in others if f.get("untrusted")]
    unt_w = [f for f in unt if f.get("cache_write_definite")]
    unt_wp = [f for f in unt if f.get("cache_write_possible") and not f.get("cache_write_definite")]
    d = dict(
        repo_list_status=st, repo_workflows_n=len(files),
        repo_untrusted_wf=len(unt), repo_untrusted_cache_write=len(unt_w),
        repo_untrusted_cache_write_possible=len(unt_wp),
        repo_pr_cache_write=sum(1 for f in others if f.get("pull_request") and f.get("cache_write_definite")),
        repo_untrusted_files=";".join(f"{f['path'].rsplit('/', 1)[-1]}[{f['untrusted']}]" for f in unt),
        # спільна область кешу: workflow з ненадійним тригером (base-гілка) пише кеш, релізний читає
        rq2_shared_cache_definite=bool(unt_w) and release_reads_definite,
        rq2_shared_cache_possible=bool(unt_w or unt_wp) and (release_reads_definite or release_reads_possible),
    )
    # 0.2.2: rq2_shared_cache_definite/possible — аліаси структурної ознаки 0.2.1 (= *_struct)
    d.update(rq2_v022(unt, list(readers), release_reads_definite, d["rq2_shared_cache_definite"], btime))
    return d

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
            pub = set(filter(None, e.get("publish_jobs_expanded", "").split(";")))
            bt = build_time(attestation_path(args.corpus, m["package"], m["version"])) if args.corpus else None
            extra[m["package"]].update(repo_columns(st, files, m["workflow_path"],
                                                    e["tot_cache_definite"] > 0, e["tot_cache_possible"] > 0,
                                                    reader_specs(rows + nested, pub), bt))
        summary["repo_workflows"] = {
            "repo_commits": len(scanned),
            "list_status": dict(Counter(st for st, _ in scanned.values())),
            "files": len(repo_rows),
            "files_untrusted": sum(1 for f in repo_rows if f.get("untrusted")),
            "files_untrusted_cache_write": sum(1 for f in repo_rows if f.get("untrusted") and f.get("cache_write_definite")),
            "untrusted_by_trigger": dict(Counter(t for f in repo_rows for t in (f.get("untrusted") or "").split(";") if t)),
            # 0.2.2
            "files_untrusted_cache_write_untrusted_ev": sum(1 for f in repo_rows if f.get("untrusted")
                                                            and f.get("cache_write_definite") and f.get("cache_write_untrusted_ev")),
            "cache_mode_decl": sorted({f"{f['repository'].split('github.com/')[-1]}:{f['path'].rsplit('/', 1)[-1]}:"
                                       f"{f['cache_mode_decl']}" for f in repo_rows if f.get("cache_mode_decl")}),
            "files_untrusted_s2": {k: sum(1 for f in repo_rows if f.get("untrusted") and f.get(f"s2_{k}"))
                                   for k in ("checkout_head", "run_artifact", "agent_shell")},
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


RQ2_BOOL_COLS = [c for c in RQ2_V022_COLS if c.startswith("rq2_") and c not in
                 ("rq2_shared_cache_reader_kind", "rq2_shared_cache_pairs")]


def _true(v) -> bool:
    return v is True or str(v) == "True"


def wilson(k: int, n: int, z: float = 1.959964):
    """95 % інтервал Вілсона, у відсотках (округлено до 0.1)."""
    if not n:
        return None
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / den
    return [round(100 * max(0.0, c - h), 1), round(100 * min(1.0, c + h), 1)]


def build_regime_summary(wf_rows) -> dict:
    """0.2.2: пакети за режимом кешу платформи на дату збірки (Rekor)."""
    ok = [w for w in wf_rows if not w["parse_error"]]
    return {"packages": len(ok),
            "build_time_missing": sum(1 for w in ok if not w.get("build_time_rekor")),
            "after_2026_06_26": sum(1 for w in ok if _true(w.get("build_cache_ro_regime"))),
            "near_change_pm2d": sum(1 for w in ok if _true(w.get("build_near_cache_ro_change"))),
            "shared_cache_struct_after": sum(1 for w in ok if _true(w.get("rq2_shared_cache_struct"))
                                             and _true(w.get("build_cache_ro_regime"))),
            "shared_cache_struct_near": sum(1 for w in ok if _true(w.get("rq2_shared_cache_struct"))
                                            and _true(w.get("build_near_cache_ro_change")))}


def summarize(wf_rows, uses_rows, nested, s2, args):
    """Частки на двох рівнях: пакет (n = рядки workflows.csv) і унікальний workflow (sha256)."""
    ok, uniq = unique_workflows(wf_rows)

    def share(pred):
        k = sum(1 for w in ok if pred(w))
        ku = sum(1 for w in uniq if pred(w))
        return {"n": k, "pct": round(100 * k / len(ok), 1) if ok else None,
                "n_unique": ku, "pct_unique": round(100 * ku / len(uniq), 1) if uniq else None}

    g = lambda w, k: w.get(k) or 0  # noqa: E731

    def share_rq2(col):
        """0.2.2: ознаки rq2_* залежать від стану репозиторію (і дати збірки), а не лише від файла:
        той самий sha256 буває True на одних комітах і False на інших. Крім n_unique (перший рядок
        на sha256, як у 0.2.1) — n_unique_any (any за sha256) і n_rcp (any за (repo, commit, path))."""
        d = share(lambda w: _true(w.get(col)))
        by_sha, by_rcp = defaultdict(bool), defaultdict(bool)
        for w in ok:
            v = _true(w.get(col))
            by_sha[w["workflow_sha256"] or (w["repository"], w["git_commit"], w["workflow_path"])] |= v
            by_rcp[(w["repository"], w["git_commit"], w["workflow_path"])] |= v
        ka, kr = sum(by_sha.values()), sum(by_rcp.values())
        d.update(n_unique_any=ka, pct_unique_any=round(100 * ka / len(by_sha), 1) if by_sha else None,
                 ci_unique_any=wilson(ka, len(by_sha)),
                 n_rcp=kr, rcp_total=len(by_rcp), pct_rcp=round(100 * kr / len(by_rcp), 1) if by_rcp else None,
                 ci_rcp=wilson(kr, len(by_rcp)), ci_packages=wilson(d["n"], len(ok)))
        return d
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
        "rq2_shared_cache_definite": share_rq2("rq2_shared_cache_definite"),
        "rq2_shared_cache_possible": share_rq2("rq2_shared_cache_possible"),
        **{c: share_rq2(c) for c in RQ2_BOOL_COLS},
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
        "rq2_build_regime": build_regime_summary(wf_rows),
        "top_nested_mutable": Counter(aw.action_id(c) or c["raw"] for c in remote_n if aw.is_mutable(c)).most_common(20),
    }


RUN_NET_COLS = ["package", "version", "workflow_path", "job", "step", "source", "depth", "class",
                "fragment", "publish_job"]
