#!/usr/bin/env python3
"""Статичний аналізатор workflow GitHub Actions (P2, RQ1–RQ2; 10-P2-plan-statti.md §4.1 п. 4).

Етап 1 (цей файл): класифікація `uses:` (SHA / тег / гілка / локальний / Docker)
і виявлення кешу. Етап 2 (0.2.0; stage2.py, expand.py, netcache.py; прапорці --expand,
--package-json, --repo-workflows, --check-pins, --run-net або --stage2): розгортання local /
composite / reusable, інші workflow репозиторію, package.json, досяжність SHA, мережеві завантаження.

Вхід: каталог корпусу від corpus/collect_provenance.py (packages.csv + workflows/).
Вихід: <corpus>/analysis/{uses.csv, workflows.csv, summary.json[, refs_cache.json]}.

Залежність: PyYAML. Мережа не потрібна. --resolve-refs уточнює тег/гілку через
`git ls-remote` (github.com, не api.github.com) — запускати там, де є доступ до github.com.

  python3 analyzer/analyze_workflows.py results/corpus-20261117-ecosystems-n50
  python3 analyzer/analyze_workflows.py results/corpus-20261117-ecosystems-n50 --resolve-refs
  python3 analyzer/analyze_workflows.py <corpus> --resolve-refs --stage2 --workers 12
  python3 analyzer/analyze_workflows.py <corpus> --resolve-refs --stage2 --limit-unique 20 --out <dir>  # пілот
  python3 analyzer/analyze_workflows.py --file some-workflow.yml        # один файл -> JSON у stdout
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

ANALYZER_VERSION = "0.2.0"

# --------------------------------------------------------------------------- YAML
# GitHub читає workflow як YAML 1.2: `on:` — рядковий ключ, а не True (як у YAML 1.1/PyYAML).
# До кожного mapping додаємо номер рядка (для ручної валідації: файл + рядок).

class Loader(yaml.SafeLoader):
    pass


Loader.yaml_implicit_resolvers = {
    k: [r for r in v if r[0] != "tag:yaml.org,2002:bool"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)
LINE = "__line__"


def _mapping(loader, node):
    m = loader.construct_mapping(node, deep=True)
    m[LINE] = node.start_mark.line + 1
    return m


Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def items(m):
    return ((k, v) for k, v in m.items() if k != LINE) if isinstance(m, dict) else ()


def load_workflow(text: str):
    return yaml.load(text, Loader=Loader)

# --------------------------------------------------------------------------- uses:

SHA40 = re.compile(r"^[0-9a-f]{40}$")
SHA_SHORT = re.compile(r"^[0-9a-f]{7,39}$")
TAG_LIKE = re.compile(r"^v?\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.\-]+)?$")
BRANCH_LIKE = re.compile(r"^(?:main|master|develop|dev|trunk|next|canary|releases?(?:[/-].+)?)$")
VERSION_IN = re.compile(r"v?\d+(?:\.\d+)*")
REUSABLE_PATH = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")
FIRST_PARTY = {"actions", "github"}
PINNED = {"sha", "docker_digest", "local"}


def heuristic_ref_class(ref: str) -> str:
    if SHA40.match(ref):
        return "sha"
    if SHA_SHORT.match(ref) and not ref.isdigit():
        return "sha_short"
    if TAG_LIKE.match(ref):
        return "tag"
    if BRANCH_LIKE.match(ref):
        return "branch"
    return "unknown"


def parse_uses(raw) -> dict:
    """Синтаксичний розбір значення `uses:` без мережі."""
    s = str(raw).strip()
    r = dict(raw=s, kind="", owner="", repo="", subpath="", ref="",
             ref_class="", ref_method="syntax", owner_class="")
    if "${{" in s:
        r.update(kind="dynamic", ref_class="dynamic")
    elif s.startswith("docker://"):
        img = s[len("docker://"):]
        if "@sha256:" in img:
            name, ref = img.split("@", 1)
            cls = "docker_digest"
        else:
            last = img.rsplit("/", 1)[-1]
            name, ref = (img.rsplit(":", 1) if ":" in last else (img, "latest"))
            cls = "docker_tag"
        r.update(kind="docker", repo=name, ref=ref, ref_class=cls)
    elif s.startswith(("./", ".\\", "$/")):
        # ./ — з робочого каталогу (після checkout); $/ — self-repository syntax (GitHub, 30.07.2026):
        # той самий репозиторій на коміті, що виконується, без checkout. Обидва — у межах gitCommit.
        path = s[2:].replace("\\", "/")
        kind = "local_workflow" if REUSABLE_PATH.match(path) else "local_action"
        r.update(kind=kind, subpath=path, ref_class="local", ref="$" if s[0] == "$" else ".")
    elif "@" not in s:
        r.update(kind="action", repo=s, ref_class="missing_ref")
    else:
        target, ref = s.rsplit("@", 1)
        parts = target.split("/")
        owner = parts[0]
        repo = parts[1] if len(parts) > 1 else ""
        sub = "/".join(parts[2:])
        kind = "reusable_workflow" if REUSABLE_PATH.match(sub) else "action"
        r.update(kind=kind, owner=owner, repo=repo, subpath=sub, ref=ref,
                 ref_class=heuristic_ref_class(ref),
                 owner_class="first_party" if owner.lower() in FIRST_PARTY else "third_party")
        if r["ref_class"] in ("tag", "branch", "unknown"):
            r["ref_method"] = "heuristic"
    return r


def action_id(u: dict) -> str:
    """owner/repo[/subpath] у нижньому регістрі — ключ для правил кешу."""
    return "/".join(p for p in (u["owner"], u["repo"], u["subpath"]) if p).lower()


def is_mutable(u: dict) -> bool:
    return u["ref_class"] not in PINNED


def major_version(u: dict):
    for v in (u["ref"] if u["ref_class"] == "tag" else "", u.get("pin_version", "")):
        m = re.match(r"^v?(\d+)", v or "")
        if m:
            return int(m.group(1))
    return None

# --------------------------------------------------------------------------- кеш
# mode: explicit | default_on | conditional | default_unverified | save_only | disabled | dynamic | ""
# definite = explicit|default_on ; possible = conditional|default_unverified|dynamic

CACHE_ACTIONS = {
    "actions/cache": "explicit",
    "actions/cache/restore": "explicit",
    "actions/cache/save": "save_only",
    "swatinem/rust-cache": "explicit",
    "bahmutov/npm-install": "default_on",  # кешує ~/.npm / node_modules за замовчуванням (V1, W31)
}
DEFINITE = {"explicit", "default_on"}
POSSIBLE = {"conditional", "default_unverified", "dynamic"}


def _val(w: dict, key: str):
    v = w.get(key)
    return None if v is None else str(v).strip()


def _flag(v):
    """None (немає), True/False, або 'dynamic' для ${{ }}."""
    if v is None or v == "":
        return None
    if "${{" in v:
        return "dynamic"
    return v.lower() in ("true", "1", "yes")


def cache_mode(u: dict, w: dict):
    """-> (mode, detail). Правила з документації actions; '?' у detail — перевірити."""
    aid = action_id(u)
    if aid in CACHE_ACTIONS:
        return CACHE_ACTIONS[aid], aid.split("/", 2)[-1] if "/" in aid else aid
    major = major_version(u)
    if aid == "actions/setup-node":
        c = _val(w, "cache")
        if c:
            return ("dynamic" if "${{" in c else "explicit"), f"cache={c}"
        pmc = _flag(_val(w, "package-manager-cache"))
        if pmc is False:
            return "disabled", "package-manager-cache=false"
        if pmc == "dynamic":
            return "dynamic", "package-manager-cache=${{}}"
        if major is None or major >= 5:  # v5+: авто-кеш npm, якщо в package.json є packageManager
            return "conditional", f"setup-node v{major or '?'} auto (packageManager)"
        return "", ""
    if aid in ("actions/setup-python", "actions/setup-java"):
        c = _val(w, "cache")
        return (("dynamic" if "${{" in c else "explicit"), f"cache={c}") if c else ("", "")
    if aid == "actions/setup-go":
        f = _flag(_val(w, "cache"))
        if f is False:
            return "disabled", "cache=false"
        if f == "dynamic":
            return "dynamic", "cache=${{}}"
        if f is True or major is None or major >= 4:  # v4+: cache за замовчуванням true
            return ("explicit" if f is True else "default_on"), f"setup-go v{major or '?'}"
        return "", ""
    simple = {  # action -> (input, значення True означає кеш)
        "actions/setup-dotnet": ("cache", True),
        "ruby/setup-ruby": ("bundler-cache", True),
        "denoland/setup-deno": ("cache", True),
    }
    if aid in simple:
        key, on = simple[aid]
        f = _flag(_val(w, key))
        if f == "dynamic":
            return "dynamic", f"{key}=${{{{}}}}"
        return ("explicit", f"{key}=true") if f is on else ("", "")
    if aid == "astral-sh/setup-uv":  # ? новіші версії: enable-cache=auto (увімкнено на hosted)
        f = _flag(_val(w, "enable-cache"))
        if f is True:
            return "explicit", "enable-cache=true"
        if f is False:
            return "disabled", "enable-cache=false"
        return "default_unverified", "setup-uv enable-cache default?"
    if aid == "oven-sh/setup-bun":  # ? no-cache=false за замовчуванням
        f = _flag(_val(w, "no-cache"))
        if f is True:
            return "disabled", "no-cache=true"
        return "default_unverified", "setup-bun cache default?"
    return "", ""

# --------------------------------------------------------------------------- публікація, тригери

# Публікація артефакту в реєстр (npm, PyPI, Maven, NuGet, crates, JSR, Go-модулі, контейнерні реєстри).
# Не публікація: документація/pages, деплой сайтів, сповіщення, GitHub Release, version-PR (V1, 28.11.2026).
_NW = r"(?![\w-])"  # кінець слова, що не продовжується дефісом: `changeset publish-plan` не збігається
_ARGS = r"\b[^\n|;&]*?[\s:-]"  # аргументи в межах однієї команди: `pnpm -r publish`, `npm run publish:jsr`, `run ci-publish`
PUBLISH_RUN = re.compile(
    r"\b(?:npm|pnpm|pn|bun)" + _ARGS + r"(?:stage\s+)?publish" + _NW
    + r"|\byarn" + _ARGS + r"(?:npm\s+)?publish" + _NW
    + r"|\bchangeset\s+publish" + _NW + r"|\blerna\s+publish" + _NW
    + r"|\bsemantic-release\b|\brelease-it\b|--provenance\b|\bmake\s+publish[\w-]*"
    + r"|\bpublib(?:-\w+)?\b|\btwine\s+upload\b|\b(?:uv|poetry|flit|hatch|pdm)\s+publish" + _NW
    + r"|\bcargo\s+publish" + _NW + r"|\bmvnw?\b[^\n]*\sdeploy\b|\bgradlew?\b[^\n]*\spublish\w*"
    + r"|\b(?:dotnet\s+)?nuget\s+push\b|\b(?:jsr|deno)\s+publish" + _NW + r"|\bgem\s+push\b"
    + r"|\bgoreleaser\b|\b(?:vsce|ovsx)\s+publish" + _NW
    + r"|\bdocker\s+(?:image\s+)?push\b|\bdocker\s+buildx\s+(?:build|bake)\b[^\n]*--push\b"
    + r"|\bnx\s+release\b(?!\s+(?:version|changelog|plan)\b)"  # nx release [publish]: версія+changelog+публікація
)
# Скрипт публікації: у базовому імені є слово `publish` (частини через - _ .), і немає слів,
# що вказують на допоміжну роль (`has-unpublished-packages.mjs`, `resolve-publish-config.mjs`).
PUBLISH_SCRIPT = re.compile(r"(?:[\w.-]*/)+[\w.-]+|[\w.-]+\.(?:js|mjs|cjs|ts|mts|cts|sh)\b")  # шлях з / або файл-скрипт
_SCRIPT_EXT = {"js", "mjs", "cjs", "ts", "mts", "cts", "sh"}
_SCRIPT_DENY = {"config", "plan", "check", "verify", "has", "resolve", "dry", "test", "prepare", "pre"}


_PREVIEW = re.compile(r"pkg-pr-new|[:\s-]preview\b")  # preview-збірки (pkg.pr.new) — не публікація (рішення автора, 28.11.2026)
_QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")
_QUOTED_TOKEN = re.compile(r"([\"'])([^\s\"']*)\1")  # `npx '-p' 'publib-npm'`: лапки навколо одного слова знімаються
# `pnpm --dir publish` (каталог), `> publish`, `docs:publish`, прапорець `--publish`, `lint-publish`/`check-publish`
_NOT_PUBLISH = re.compile(r"(?:--dir|--cwd|-C|>)\s*publish$|docs?:publish$|--publish$|(?:lint|check|verify|test|dry)[-:]publish$")


def publish_in_run(run) -> str:
    """-> знайдений фрагмент або ''. Рядки з `--dry-run` пропускаються."""
    for line in strip_shell_comments(run).splitlines():
        if "--dry-run" in line or re.match(r"\s*(?:echo|printf)\b", line) or _PREVIEW.search(line):
            continue
        line = _QUOTED.sub('""', _QUOTED_TOKEN.sub(r"\2", line))  # текст у лапках (повідомлення) не є командою
        for m in PUBLISH_RUN.finditer(line):
            if not _NOT_PUBLISH.search(m.group(0)):
                return m.group(0)
        for m in PUBLISH_SCRIPT.finditer(line):
            words = re.split(r"[-_.]", m.group(0).rsplit("/", 1)[-1].lower())
            if len(words) > 1 and words[-1] in _SCRIPT_EXT:
                words = words[:-1]
            if "publish" in words and not _SCRIPT_DENY & set(words):
                return m.group(0)
    return ""


PUBLISH_USES_ALWAYS = {"js-devtools/npm-publish", "pypa/gh-action-pypi-publish",
                       "goreleaser/goreleaser-action", "changesets/action/publish"}
PUBLISH_USES_NAME = re.compile(r"semantic-(?:trusted-)?release|release-it|npm-publish|pypi-publish"
                              r"|(?:^|/)publish$")  # action-підшлях `…/publish` (danielroe/uppt/publish)


def publish_in_uses(u: dict, w) -> bool:
    """Action публікації. changesets/action — лише з `publish:` / `publish-script:` (v2);
    без них action лише створює version-PR;
    docker/build-push-action — лише з `push:`, що не є явним false."""
    a = action_id(u)
    w = w if isinstance(w, dict) else {}
    if a in PUBLISH_USES_ALWAYS or PUBLISH_USES_NAME.search(a):
        return True
    if a == "changesets/action":
        return any(str(w.get(k, "")).strip() for k in ("publish", "publish-script"))
    if a == "docker/build-push-action":
        v = str(w.get("push", "")).strip().lower()
        return v not in ("", "false")
    return False


UNTRUSTED_TRIGGERS = {"pull_request_target", "workflow_run"}


def id_token_write(perms) -> bool | None:
    """True/False для явних permissions; None — не задано (успадковується)."""
    if perms is None:
        return None
    if isinstance(perms, str):
        return perms.strip() == "write-all"
    if isinstance(perms, dict):
        return str(perms.get("id-token", "")).strip() == "write"
    return False


def strip_shell_comments(run) -> str:
    return "\n".join(l for l in str(run).splitlines() if not l.lstrip().startswith("#"))


def triggers(on) -> list:
    if isinstance(on, str):
        return [on]
    if isinstance(on, list):
        return [str(x) for x in on]
    if isinstance(on, dict):
        return [str(k) for k, _ in items(on)]
    return []


def _uses_line(lines, start: int, raw: str) -> int:
    pat = re.compile(r"\buses:\s*['\"]?" + re.escape(raw))
    for i in range(max(start - 1, 0), min(len(lines), start + 100)):
        if pat.search(lines[i]):
            return i + 1
    return start


def _pin_comment(line: str):
    m = re.search(r"#\s*(.*?)\s*$", line)
    if not m:
        return "", ""
    v = VERSION_IN.search(m.group(1))
    return m.group(1), (v.group(0) if v else "")

# --------------------------------------------------------------------------- аналіз одного workflow

USES_COLS = ["package", "version", "workflow_path", "job", "step", "line", "level", "kind",
             "raw", "owner", "repo", "subpath", "ref", "ref_class", "ref_method",
             "resolved_sha", "sha_tags", "pin_comment", "pin_version", "pin_check",
             "owner_class", "mutable", "cache_mode", "cache_detail", "publish_job",
             "sha_object"]  # 0.2.0: commit | tag_object (SHA анотованого тегу) | "" (невідомо)


def analyze_text(text: str, meta: dict | None = None):
    """-> (uses_rows, wf_info). Без мережі; resolve_refs() застосовується потім."""
    meta = meta or {}
    lines = text.splitlines()
    doc = load_workflow(text)
    if not isinstance(doc, dict):
        raise ValueError("workflow is not a mapping")
    rows, job_info = [], {}
    wf_oidc = id_token_write(doc.get("permissions"))
    for job_id, job in items(doc.get("jobs") or {}):
        if not isinstance(job, dict):
            continue
        publish = ""
        jo = id_token_write(job.get("permissions"))
        oidc = jo if jo is not None else bool(wf_oidc)
        entries = []
        if "uses" in job:  # виклик reusable workflow на рівні job
            entries.append(("job", "", job, job.get("with") or {}))
        for i, st in enumerate(job.get("steps") or []):
            if not isinstance(st, dict):
                continue
            if "run" in st and publish_in_run(st["run"]):
                publish = publish or "run"
            if "uses" in st:
                entries.append(("step", i, st, st.get("with") or {}))
        for level, idx, node, w in entries:
            u = parse_uses(node["uses"])
            ln = _uses_line(lines, node.get(LINE, 1), u["raw"])
            u["pin_comment"], u["pin_version"] = _pin_comment(lines[ln - 1] if lines else "")
            if publish_in_uses(u, w):
                publish = publish or "uses"
            mode, detail = cache_mode(u, w if isinstance(w, dict) else {})
            u.update(job=job_id, step=idx, line=ln, level=level, cache_mode=mode,
                     cache_detail=detail, resolved_sha="", sha_tags="", pin_check="")
            rows.append(u)
        # publish-job: явна команда/action публікації і/або OIDC (id-token: write — потрібен для provenance)
        job_info[job_id] = "+".join(x for x in (publish, "oidc" if oidc else "") if x)
    for u in rows:
        u["publish_job"] = job_info.get(u["job"], "")
        u.update({k: meta.get(k, "") for k in ("package", "version", "workflow_path")})
    trig = triggers(doc.get("on"))
    return rows, {"triggers": trig, "jobs": job_info}

# --------------------------------------------------------------------------- git ls-remote

def ls_remote(owner: str, repo: str, timeout: int = 30) -> dict:
    url = f"https://github.com/{owner}/{repo}"
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        p = subprocess.run(["git", "ls-remote", "--tags", "--heads", url],
                           capture_output=True, text=True, timeout=timeout, env=env)
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)[:200]}
    if p.returncode:
        return {"error": p.stderr.strip()[:200]}
    tags, heads, objs = {}, {}, {}
    for line in p.stdout.splitlines():
        sha, _, name = line.partition("\t")
        if name.startswith("refs/heads/"):
            heads[name[11:]] = sha
        elif name.startswith("refs/tags/"):
            n = name[10:]
            if n.endswith("^{}"):
                tags[n[:-3]] = sha  # анотований тег -> коміт
            else:
                objs[n] = sha
                tags.setdefault(n, sha)
    # 0.2.0: SHA об'єкта анотованого тегу (`uses: o/r@<tag-object-sha>` теж працює в GitHub Actions,
    # але raw.githubusercontent за ним дає 404, а pin_check 0.1.0 бачив `untagged`)
    tag_objects = {n: o for n, o in objs.items() if tags.get(n) != o}
    return {"tags": tags, "heads": heads, "tag_objects": tag_objects}


def pin_check(sha: str, pv: str, tags: dict, at: list) -> str:
    """Узгодженість SHA з коментарем-версією (`@<sha> # v1.2.3`).
    exact — тег з коментаря вказує на цей SHA; moved — тег з коментаря зсунувся, але SHA
    позначений іншою версією тієї ж лінії (типово для `# v4` після оновлення major-тегу);
    other_tag — SHA позначений іншою версією; untagged — SHA не позначений жодним тегом
    (коміт з гілки або impostor commit — перевіряти вручну); no_comment / tag_not_found."""
    if not pv:
        return "no_comment" if not at else "no_comment(tagged)"
    cand = [t for t in (pv, pv.lstrip("v"), "v" + pv.lstrip("v")) if t in tags]
    if cand and tags[cand[0]] == sha:
        return "exact"
    if not at:
        return "untagged" if cand else "tag_not_found"
    line = pv.lstrip("v")
    if any(t.lstrip("v").startswith(line + ".") for t in at):
        return "moved"
    return "other_tag"


def resolve_refs(rows: list, cache_path: Path | None, workers: int = 8) -> dict:
    cache = json.loads(cache_path.read_text()) if cache_path and cache_path.exists() else {}
    repos = sorted({f"{u['owner']}/{u['repo']}" for u in rows
                    if u["kind"] in ("action", "reusable_workflow") and u["owner"] and u["repo"]})
    todo = [r for r in repos if r not in cache or "error" in cache[r] or "tag_objects" not in cache[r]]
    stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    with ThreadPoolExecutor(workers) as ex:
        for r, info in zip(todo, ex.map(lambda x: ls_remote(*x.split("/", 1)), todo)):
            info["fetched_at"] = stamp  # 0.2.0: дата знімка refs
            cache[r] = info
    if cache_path:
        cache_path.write_text(json.dumps(cache, indent=1, sort_keys=True))
    for u in rows:
        info = cache.get(f"{u['owner']}/{u['repo']}")
        if not info:
            continue
        if "error" in info:
            if u["ref_method"] == "heuristic":
                u["ref_method"] = "heuristic(ls-remote failed)"
            continue
        tags, heads = info["tags"], info["heads"]
        if u["ref_class"] == "sha":
            tobj = info.get("tag_objects", {})
            ot = sorted(t for t, o in tobj.items() if o == u["ref"])
            if ot:  # SHA анотованого тегу: порівнюємо з об'єктами тегів, resolved_sha — коміт
                u["sha_object"] = "tag_object"
                u["resolved_sha"] = tags.get(ot[0], "")
                u["sha_tags"] = ";".join(ot[:5])
                u["pin_check"] = pin_check(u["ref"], u.get("pin_version", ""), {**tags, **tobj}, ot)
                continue
            at = sorted(t for t, h in tags.items() if h == u["ref"])
            u["sha_object"] = "commit" if at or u["ref"] in heads.values() else ""
            u["sha_tags"] = ";".join(at[:5])
            u["pin_check"] = pin_check(u["ref"], u.get("pin_version", ""), tags, at)
            continue
        if u["ref_class"] not in ("tag", "branch", "unknown", "sha_short"):
            continue
        ref = u["ref"]
        in_t, in_h = ref in tags, ref in heads
        if in_t and in_h:
            cls = "tag_and_branch"
        elif in_t:
            cls = "tag"
        elif in_h:
            cls = "branch"
        elif u["ref_class"] == "sha_short":
            cls = "sha_short"
        else:
            cls = "ref_not_found"
        u.update(ref_class=cls, ref_method="ls-remote",
                 resolved_sha=tags.get(ref) or heads.get(ref) or "")
    return cache

# --------------------------------------------------------------------------- підсумки

REF_CLASSES = ["sha", "tag", "branch", "tag_and_branch", "unknown", "ref_not_found", "sha_short",
               "missing_ref", "local", "docker_tag", "docker_digest", "dynamic"]
REMOTE_KINDS = {"action", "reusable_workflow", "docker", "dynamic"}
WF_COLS = (["package", "version", "repository", "git_commit", "workflow_path", "workflow_sha256", "parse_error", "triggers",
            "untrusted_triggers_here", "jobs", "publish_jobs", "uses_total", "uses_remote"]
           + [f"n_{c}" for c in REF_CLASSES]
           + ["mutable_remote", "mutable_third_party", "mutable_in_publish_job",
              "cache_definite", "cache_possible", "cache_definite_in_publish_job",
              "cache_possible_in_publish_job", "cache_save", "needs_expansion"])


def workflow_row(meta: dict, rows: list, info: dict | None, err: str = "") -> dict:
    r = {k: meta.get(k, "") for k in ("package", "version", "repository", "git_commit",
                                      "workflow_path", "workflow_sha256")}
    r["parse_error"] = err
    if info is None:
        return r
    remote = [u for u in rows if u["kind"] in REMOTE_KINDS]
    mut = [u for u in remote if is_mutable(u)]
    pub = {j for j, p in info["jobs"].items() if p}
    in_pub = (lambda u: u["job"] in pub)
    cnt = Counter(u["ref_class"] for u in rows)
    r.update(
        triggers=";".join(info["triggers"]),
        untrusted_triggers_here=";".join(t for t in info["triggers"] if t in UNTRUSTED_TRIGGERS),
        jobs=len(info["jobs"]), publish_jobs=";".join(sorted(pub)),
        uses_total=len(rows), uses_remote=len(remote),
        mutable_remote=len(mut),
        mutable_third_party=sum(u["owner_class"] == "third_party" for u in mut),
        mutable_in_publish_job=sum(map(in_pub, mut)),
        cache_definite=sum(u["cache_mode"] in DEFINITE for u in rows),
        cache_possible=sum(u["cache_mode"] in POSSIBLE for u in rows),
        cache_definite_in_publish_job=sum(u["cache_mode"] in DEFINITE and in_pub(u) for u in rows),
        cache_possible_in_publish_job=sum(u["cache_mode"] in POSSIBLE and in_pub(u) for u in rows),
        cache_save=sum(u["cache_mode"] == "save_only" or
                       (action_id(u) == "actions/cache") for u in rows),
        # локальні actions/workflow і віддалені reusable workflow — вміст не проаналізовано (етап 2)
        needs_expansion=sum(u["kind"] in ("local_action", "local_workflow", "reusable_workflow")
                            for u in rows),
    )
    r.update({f"n_{c}": cnt.get(c, 0) for c in REF_CLASSES})
    return r


def summarize(wf_rows: list, uses_rows: list, args) -> dict:
    ok = [w for w in wf_rows if not w["parse_error"]]
    n = len(ok)
    # монорепозиторії: багато пакетів -> один workflow; рахуємо і на пакет, і на унікальний файл
    seen, uniq = set(), []
    for w in ok:
        key = w["workflow_sha256"] or (w["repository"], w["git_commit"], w["workflow_path"])
        if key not in seen:
            seen.add(key)
            uniq.append(w)

    def share(pred):
        k = sum(1 for w in ok if pred(w))
        ku = sum(1 for w in uniq if pred(w))
        return {"n": k, "pct": round(100 * k / n, 1) if n else None,
                "n_unique": ku, "pct_unique": round(100 * ku / len(uniq), 1) if uniq else None}

    remote = [u for u in uses_rows if u["kind"] in REMOTE_KINDS]
    mut = [u for u in remote if is_mutable(u)]
    return {
        "analyzer_version": ANALYZER_VERSION,
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "corpus": str(args.corpus) if args.corpus else None,
        "resolve_refs": bool(args.resolve_refs),
        "workflows": {"n": len(wf_rows), "parsed": n,
                      "unique_sha256": len({w["workflow_sha256"] for w in ok if w["workflow_sha256"]}),
                      "unique_repositories": len({w["repository"] for w in ok}),
                      "parse_errors": [w["package"] for w in wf_rows if w["parse_error"]]},
        "uses": {"total": len(uses_rows), "remote": len(remote),
                 "by_kind": dict(Counter(u["kind"] for u in uses_rows)),
                 "by_ref_class": dict(Counter(u["ref_class"] for u in uses_rows)),
                 "by_ref_method": dict(Counter(u["ref_method"] for u in uses_rows)),
                 "remote_mutable": len(mut),
                 "remote_mutable_third_party": sum(u["owner_class"] == "third_party" for u in mut),
                 "sha_pin_check": dict(Counter(u["pin_check"] or "not_checked" for u in remote
                                               if u["ref_class"] == "sha"))},
        "workflow_shares": {
            "any_mutable_remote": share(lambda w: w["mutable_remote"] > 0),
            "any_mutable_third_party": share(lambda w: w["mutable_third_party"] > 0),
            "all_remote_pinned": share(lambda w: w["uses_remote"] > 0 and w["mutable_remote"] == 0),
            "mutable_in_publish_job": share(lambda w: w["mutable_in_publish_job"] > 0),
            "publish_job_detected": share(lambda w: bool(w["publish_jobs"])),
            "cache_definite": share(lambda w: w["cache_definite"] > 0),
            "cache_possible_only": share(lambda w: w["cache_definite"] == 0 and w["cache_possible"] > 0),
            "cache_definite_in_publish_job": share(lambda w: w["cache_definite_in_publish_job"] > 0),
            "untrusted_trigger_in_release_workflow": share(lambda w: bool(w["untrusted_triggers_here"])),
            "needs_expansion": share(lambda w: w["needs_expansion"] > 0),
        },
        "cache_modes": dict(Counter(u["cache_mode"] for u in uses_rows if u["cache_mode"])),
        "top_mutable_actions": Counter(action_id(u) or u["raw"] for u in mut).most_common(20),
    }

# --------------------------------------------------------------------------- CLI

def load_corpus(corpus: Path):
    with open(corpus / "packages.csv", newline="") as f:
        for p in csv.DictReader(f):
            if p.get("has_provenance") != "True" or p.get("workflow_fetch") != "ok":
                continue
            path = corpus / "workflows" / f"{p['package'].replace('/', '__')}@{p['version']}.yml"
            yield p, path


def write_csv(path: Path, rows: list, cols: list):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("corpus", nargs="?", type=Path, help="каталог корпусу (packages.csv + workflows/)")
    ap.add_argument("--file", type=Path, help="проаналізувати один workflow, JSON у stdout")
    ap.add_argument("--out", type=Path, help="каталог виходу (типово <corpus>/analysis)")
    ap.add_argument("--resolve-refs", action="store_true", help="уточнити тег/гілку через git ls-remote")
    ap.add_argument("--workers", type=int, default=8)
    g = ap.add_argument_group("етап 2 (мережа: raw.githubusercontent.com, git до github.com)")
    g.add_argument("--stage2", action="store_true", help="усе нижче: --expand --package-json --repo-workflows --check-pins --run-net")
    g.add_argument("--expand", action="store_true", help="п. 1: розгортання local/composite/reusable, тип action")
    g.add_argument("--expand-depth", type=int, default=2, help="рівнів розгортання (типово 2)")
    g.add_argument("--package-json", action="store_true", help="п. 3: conditional/unverified-кеш")
    g.add_argument("--repo-workflows", action="store_true", help="п. 2: інші workflow репозиторію на коміті")
    g.add_argument("--check-pins", action="store_true", help="п. 4: досяжність SHA untagged/other_tag")
    g.add_argument("--run-net", action="store_true", help="п. 5: мережеві завантаження в run:")
    g.add_argument("--netcache", type=Path, help="кеш мережевих даних (типово <corpus>/netcache)")
    g.add_argument("--offline", action="store_true", help="лише кеш, без мережі")
    g.add_argument("--limit-unique", type=int, help="пілот: N випадкових унікальних workflow (за sha256)")
    g.add_argument("--seed", type=int, default=20261128)
    g.add_argument("--only-sha256", help="пілот: лише ці workflow_sha256 (через кому або @файл)")
    args = ap.parse_args(argv)
    if args.stage2:
        args.expand = args.package_json = args.repo_workflows = args.check_pins = args.run_net = True
    stage2_on = any((args.expand, args.package_json, args.repo_workflows, args.check_pins, args.run_net))
    if args.check_pins and not args.resolve_refs:
        ap.error("--check-pins потребує --resolve-refs (pin_check)")

    if args.file:
        rows, info = analyze_text(args.file.read_text(), {"workflow_path": str(args.file)})
        if args.resolve_refs:
            resolve_refs(rows, None, args.workers)
        json.dump({"workflow": info, "uses": rows}, sys.stdout, indent=1, ensure_ascii=False)
        print()
        return 0
    if not args.corpus:
        ap.error("потрібен каталог корпусу або --file")

    out = args.out or args.corpus / "analysis"
    out.mkdir(parents=True, exist_ok=True)
    all_rows, parsed, pkg_meta = [], [], {}
    corpus_items = list(load_corpus(args.corpus))
    if args.limit_unique:
        import random
        hashes = sorted({p.get("workflow_sha256", "") for p, _ in corpus_items} - {""})
        keep = set(random.Random(args.seed).sample(hashes, min(args.limit_unique, len(hashes))))
        corpus_items = [(p, path) for p, path in corpus_items if p.get("workflow_sha256") in keep]
    if args.only_sha256:
        spec = args.only_sha256
        keep = set((Path(spec[1:]).read_text().split() if spec.startswith("@") else spec.split(",")))
        corpus_items = [(p, path) for p, path in corpus_items if p.get("workflow_sha256") in keep]
    for p, path in corpus_items:
        pkg_meta[p["package"]] = p
        meta = {"package": p["package"], "version": p["version"], "repository": p.get("repository", ""),
                "git_commit": p.get("git_commit", ""), "workflow_path": p["workflow_path"],
                "workflow_sha256": p.get("workflow_sha256", "")}
        text = path.read_text()
        try:
            rows, info = analyze_text(text, meta)
            parsed.append((meta, rows, info, "", text))
            all_rows.extend(rows)
        except Exception as e:  # noqa: BLE001
            parsed.append((meta, [], None, f"{type(e).__name__}: {e}"[:200], text))
    if args.resolve_refs:
        resolve_refs(all_rows, out / "refs_cache.json", args.workers)
    for u in all_rows:
        u["mutable"] = is_mutable(u)
    wf_rows = [workflow_row(m, r, i, e) for m, r, i, e, _ in parsed]
    uses_cols, wf_cols = USES_COLS, WF_COLS
    if stage2_on:
        import stage2
        nested, extra, repo_rows, pin_rows, net_rows, s2 = stage2.run(args, parsed, all_rows, out, pkg_meta)
        for w in wf_rows:
            w.update(extra.get(w["package"], {}))
        uses_cols = USES_COLS + stage2.USES_S2
        write_csv(out / "uses_nested.csv", nested, uses_cols + stage2.NESTED_EXTRA)
        wf_cols = WF_COLS + stage2.STAGE2_WF
        if args.repo_workflows:
            write_csv(out / "repo_workflows.csv", repo_rows, stage2.REPO_WF_COLS)
        if args.check_pins:
            write_csv(out / "pins_reachability.csv", pin_rows, stage2.PINS_COLS)
        if args.run_net:
            write_csv(out / "run_net.csv", net_rows, stage2.RUN_NET_COLS)
    write_csv(out / "uses.csv", all_rows, uses_cols)
    write_csv(out / "workflows.csv", wf_rows, wf_cols)
    summary = summarize(wf_rows, all_rows, args)
    if stage2_on:
        summary["stage2"] = stage2.summarize(wf_rows, all_rows, nested, s2, args)
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    s = summary["workflow_shares"]
    print(f"{summary['workflows']['parsed']}/{summary['workflows']['n']} workflow; "
          f"uses remote={summary['uses']['remote']} mutable={summary['uses']['remote_mutable']}; "
          f"wf з незакріпленим={s['any_mutable_remote']}; кеш={s['cache_definite']} -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
