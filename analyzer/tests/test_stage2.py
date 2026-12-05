"""Тести етапу 2 (0.2.0): python3 -m unittest discover -s analyzer/tests
Без мережі: FakeRaw замість raw.githubusercontent.com."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analyze_workflows as aw  # noqa: E402
import stage2  # noqa: E402
from expand import Expander, expand_workflow, subst_inputs  # noqa: E402
from netcache import FakeRaw  # noqa: E402

SHA = "1" * 40
SHA2 = "2" * 40
COMMIT = "c" * 40
TAGOBJ = "7" * 40

FILES = {
    # JS / Docker / composite
    "actions/checkout/v4/action.yml": "runs:\n  using: node20\n  main: x.js\n",
    "d/img/v1/action.yml": "runs:\n  using: docker\n  image: docker://alpine:3\n",
    "d/file/v1/action.yml": "runs:\n  using: docker\n  image: Dockerfile\n",
    # віддалений composite, закріплений SHA, всередині — тег, $/ (той самий репозиторій@SHA) і ./ (workspace)
    f"org/comp/{SHA}/action.yaml": """
inputs:
  cache: {default: npm}
runs:
  using: composite
  steps:
    - uses: actions/setup-node@v4
      with:
        cache: ${{ inputs.cache }}
    - uses: $/sub
    - uses: ./.github/actions/ws
    - run: npm publish --provenance
""",
    f"org/comp/{SHA}/sub/action.yml": "runs:\n  using: composite\n  steps:\n    - uses: actions/cache@v4\n",
    # локальні actions репозиторію релізу на коміті
    f"me/pkg/{COMMIT}/.github/actions/ws/action.yml": "runs:\n  using: composite\n  steps:\n    - uses: actions/checkout@v4\n",
    f"me/pkg/{COMMIT}/.github/actions/a/action.yml": "runs:\n  using: composite\n  steps:\n    - uses: $/.github/actions/b\n",
    f"me/pkg/{COMMIT}/.github/actions/b/action.yml": "runs:\n  using: composite\n  steps:\n    - uses: $/.github/actions/a\n",
    # reusable workflow: віддалений за SHA, всередині — гілка, і локальний reusable того самого репозиторію
    f"org/wf/{SHA2}/.github/workflows/rel.yml": """
on:
  workflow_call:
    inputs:
      pm: {default: pnpm}
jobs:
  pub:
    permissions: {id-token: write}
    runs-on: ubuntu-latest
    steps:
      - uses: org/setup@main
      - uses: actions/setup-node@v4
        with: {cache: "${{ inputs.pm }}"}
  more:
    uses: ./.github/workflows/inner.yml
""",
    f"org/wf/{SHA2}/.github/workflows/inner.yml": """
on: workflow_call
jobs:
  x:
    runs-on: ubuntu-latest
    steps:
      - uses: org/comp@%s
""" % SHA,
    "org/setup/main/action.yml": "runs:\n  using: composite\n  steps:\n    - uses: oven-sh/setup-bun@v2\n",
    # анотований тег: raw знає лише коміт
    f"t/tag/{COMMIT}/action.yml": "runs:\n  using: node24\n",
}

WF = f"""
on: push
permissions: {{id-token: write}}
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: org/comp@{SHA}
        with: {{cache: yarn}}
      - uses: d/img@v1
      - uses: d/file@v1
      - uses: ./.github/actions/a
  rel:
    uses: org/wf/.github/workflows/rel.yml@{SHA2}
  co:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: {{repository: other/repo}}
      - uses: ./.github/actions/ws
"""
META = {"package": "p", "version": "1", "workflow_path": ".github/workflows/r.yml",
        "repository": "https://github.com/me/pkg", "git_commit": COMMIT}


def run_expand(depth=2, peel=None, wf=WF, resolve_tag=None):
    rows, info = aw.analyze_text(wf, META)
    exp = Expander(FakeRaw(FILES), max_depth=depth, peel=peel, resolve_tag=resolve_tag)
    nested = expand_workflow(exp, rows, wf, META)
    return rows, info, nested, exp


class Expand(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows, cls.info, cls.nested, cls.exp = run_expand()

    def root(self, raw, job=None):
        return next(u for u in self.rows if u["raw"] == raw and (job is None or u["job"] == job))

    def kids(self, parent_raw, depth=None):
        return [c for c in self.nested if c["parent_raw"] == parent_raw and (depth is None or c["depth"] == depth)]

    def test_action_types(self):
        self.assertEqual(self.root("actions/checkout@v4", "build")["action_runs"], "js")
        u = self.root("d/img@v1")
        self.assertEqual((u["action_runs"], u["action_image_class"]), ("docker_image", "docker_tag"))
        self.assertEqual(self.root("d/file@v1")["action_runs"], "docker_file")
        self.assertEqual(self.root(f"org/comp@{SHA}")["action_runs"], "composite")
        self.assertEqual(self.root("actions/checkout@v4", "build")["expand_status"], "leaf")

    def test_composite_children_and_inputs(self):
        u = self.root(f"org/comp@{SHA}")
        self.assertEqual((u["expand_status"], u["expand_children"]), ("ok", 3))
        k = self.kids(u["raw"], 1)
        sn = next(c for c in k if c["raw"] == "actions/setup-node@v4")
        # ${{ inputs.cache }} -> with: cache: yarn від викликача
        self.assertEqual((sn["cache_mode"], sn["cache_detail"]), ("explicit", "cache=yarn"))
        self.assertTrue(sn["under_sha_pin"])  # тег під SHA-закріпленим composite
        self.assertEqual(sn["source_file"], f"org/comp@{SHA}:action.yaml")
        self.assertEqual(sn["publish_job"], "oidc")
        self.assertEqual(u.get("_nested_publish_run"), "run")

    def test_self_repo_in_remote_composite(self):
        sub = next(c for c in self.kids(f"org/comp@{SHA}") if c["raw"] == "$/sub")
        self.assertEqual((sub["expand_resolution"], sub["expand_status"]), ("self_repo", "ok"))
        cache = self.kids("$/sub", 2)
        self.assertEqual([c["raw"] for c in cache], ["actions/cache@v4"])
        self.assertEqual(cache[0]["chain"], f"org/comp@{SHA} > $/sub")

    def test_workspace_local_in_remote_composite(self):
        ws = next(c for c in self.kids(f"org/comp@{SHA}") if c["raw"] == "./.github/actions/ws")
        self.assertEqual((ws["expand_resolution"], ws["expand_status"]), ("workspace_assumed", "ok"))

    def test_checkout_override_marks_uncertain(self):
        u = self.root("./.github/actions/ws", "co")
        self.assertEqual(u["expand_resolution"], "workspace_uncertain")

    def test_cycle(self):
        a = self.root("./.github/actions/a")
        b = self.kids(a["raw"], 1)[0]
        self.assertEqual(b["raw"], "$/.github/actions/b")
        back = self.kids(b["raw"], 2)[0]
        self.assertEqual(back["raw"], "$/.github/actions/a")
        # цикл перевіряється раніше за ліміт глибини
        self.assertEqual(back["expand_status"], "cycle")
        _, _, nested, _ = run_expand(depth=5)
        back5 = [c for c in nested if c["raw"] == "$/.github/actions/a" and c["depth"] == 2][0]
        self.assertEqual(back5["expand_status"], "cycle")

    def test_reusable_remote_nested(self):
        u = self.root(f"org/wf/.github/workflows/rel.yml@{SHA2}")
        self.assertEqual(u["expand_status"], "ok")
        k = {c["raw"]: c for c in self.kids(u["raw"], 1)}
        self.assertEqual(set(k), {"org/setup@main", "actions/setup-node@v4", "./.github/workflows/inner.yml"})
        self.assertEqual(k["org/setup@main"]["nested_job"], "pub")
        self.assertEqual(k["org/setup@main"]["job"], "rel")
        self.assertTrue(k["org/setup@main"]["under_sha_pin"])
        self.assertEqual(k["actions/setup-node@v4"]["cache_detail"], "cache=pnpm")  # default входу workflow_call
        inner = k["./.github/workflows/inner.yml"]
        self.assertEqual((inner["expand_resolution"], inner["expand_status"]), ("caller_commit", "ok"))
        # depth 2: org/comp всередині inner.yml — composite, але далі ліміт
        comp2 = [c for c in self.kids(inner["raw"], 2)][0]
        self.assertEqual((comp2["raw"], comp2["expand_status"]), (f"org/comp@{SHA}", "depth_limit"))
        bun = self.kids("org/setup@main", 2)[0]
        self.assertEqual((bun["raw"], bun["cache_mode"]), ("oven-sh/setup-bun@v2", "default_unverified"))

    def test_aggregate(self):
        wf = {}
        stage2.aggregate(META, self.rows, self.nested, self.info, wf)
        self.assertGreater(wf["nested_mutable_under_sha_pin"], 0)
        self.assertEqual(wf["exp_depth_limit"], sum(c.get("expand_status") == "depth_limit" for c in self.rows + self.nested))
        self.assertEqual(wf["actions_docker_mutable_image"], 1)
        self.assertGreaterEqual(wf["tot_cache_definite"], 2)

    def test_peel_tag_object(self):
        wf = f"on: push\njobs:\n  j:\n    runs-on: x\n    steps:\n      - uses: t/tag@{TAGOBJ}\n"
        rows, _, _, _ = run_expand(wf=wf)
        self.assertEqual(rows[0]["action_meta_status"], "not_found")
        rows, _, _, _ = run_expand(wf=wf, peel={TAGOBJ: COMMIT})
        self.assertEqual(rows[0]["action_runs"], "js")

    def test_peel_lazy_after_404(self):
        """0.2.1: тег-об'єкта немає в peel на старті -> resolve_tag після 404 (порядок прогонів не важить)."""
        wf = f"on: push\njobs:\n  j:\n    runs-on: x\n    steps:\n      - uses: t/tag@{TAGOBJ}\n"
        calls = []

        def resolve(o, r, s):
            calls.append((o, r, s))
            return COMMIT if s == TAGOBJ else None
        rows, _, _, exp = run_expand(wf=wf, resolve_tag=resolve)
        self.assertEqual(rows[0]["action_runs"], "js")
        self.assertEqual(calls, [("t", "tag", TAGOBJ)])
        self.assertEqual(exp.peel, {TAGOBJ: COMMIT})

    def test_peel_lazy_not_for_found_or_tags(self):
        calls = []
        run_expand(resolve_tag=lambda o, r, s: calls.append(s))  # WF: усе знаходиться або ref не 40-hex
        self.assertTrue(all(len(s) == 40 for s in calls))
        self.assertNotIn(SHA, calls)  # org/comp@SHA знайдено з першої спроби

    def test_subst_inputs_only_exact(self):
        w = subst_inputs({"a": "${{ inputs.x }}", "b": "${{ inputs.x || 'npm' }}"}, {"x": "pnpm"}, {})
        self.assertEqual(w, {"a": "pnpm", "b": "${{ inputs.x || 'npm' }}"})


class PinTagObject(unittest.TestCase):
    def test_resolve_refs_tag_object(self):
        cache = {"o/r": {"tags": {"v2.1.2": COMMIT}, "heads": {}, "tag_objects": {"v2.1.2": TAGOBJ}}}
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "refs_cache.json"
            p.write_text(json.dumps(cache))
            u = aw.parse_uses(f"o/r@{TAGOBJ}")
            u["pin_version"] = "v2.1.2"
            aw.resolve_refs([u], p, 1)
        self.assertEqual((u["pin_check"], u["sha_object"], u["resolved_sha"]), ("exact", "tag_object", COMMIT))
        self.assertEqual(stage2.load_peel(Path("/nonexistent")), {})

    def test_tag_resolver_offline(self):
        cache = {"o/r": {"tags": {"v1": COMMIT}, "heads": {}, "tag_objects": {"v1": TAGOBJ}}}
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "refs_cache.json"
            p.write_text(json.dumps(cache))
            tr = stage2.TagResolver(p, offline=True)
            self.assertEqual(tr("o", "r", TAGOBJ), COMMIT)
            self.assertIsNone(tr("o", "r", SHA))        # звичайний коміт
            self.assertIsNone(tr("x", "y", TAGOBJ))     # немає в кеші, офлайн -> без мережі
            tr.save()
            self.assertEqual(json.loads(p.read_text()), cache)  # нічого не дописано


class PackageJson(unittest.TestCase):
    def test_package_manager(self):
        self.assertEqual(stage2.package_manager('{"packageManager": "npm@10.9.0"}')[0], "npm")
        self.assertEqual(stage2.package_manager('{"packageManager": "pnpm@9.1.0+sha512.x"}')[0], "pnpm")
        self.assertEqual(stage2.package_manager('{"devEngines": {"packageManager": {"name": "npm"}}}')[0], "npm")
        self.assertEqual(stage2.package_manager('{"devEngines": {"packageManager": [{"name": "yarn"}]}}')[0], "yarn")
        self.assertEqual(stage2.package_manager("{}"), ("", "no packageManager"))
        self.assertEqual(stage2.package_manager(None)[1], "package.json not found")

    def test_resolve_conditional(self):
        u = {"cache_mode": "conditional", "cache_detail": ""}
        stage2.init_s2(u)
        stage2.resolve_conditional(u, "npm", "packageManager=npm@10", None)
        self.assertEqual((u["cache_mode"], u["cache_mode_s2"]), ("conditional", "default_on"))
        stage2.resolve_conditional(u, "pnpm", "packageManager=pnpm@9", None)
        self.assertEqual(u["cache_mode_s2"], "")

    def test_resolve_unverified(self):
        bun = aw.parse_uses("oven-sh/setup-bun@v2")
        bun.update(cache_mode="default_unverified", cache_detail="")
        stage2.init_s2(bun)
        stage2.resolve_unverified(bun, {"no-cache": False}, "push", "refs/heads/main")
        self.assertEqual(bun["cache_mode_s2"], "default_on")
        uv = aw.parse_uses("astral-sh/setup-uv@v7")
        uv.update(cache_mode="default_unverified", cache_detail="")
        for ev, ref, exp in (("push", "refs/heads/main", "default_on"), ("push", "refs/tags/v1", ""),
                             ("release", "refs/tags/v1", ""), ("workflow_dispatch", "refs/heads/main", "default_on")):
            stage2.resolve_unverified(uv, {"enable-cache": "auto"}, ev, ref)
            self.assertEqual(uv["cache_mode_s2"], exp, (ev, ref))
        stage2.resolve_unverified(uv, {"enable-cache": "false"}, "push", "refs/heads/main")
        self.assertEqual(uv["cache_mode_s2"], "")


class GenericCache(unittest.TestCase):
    def mk(self, raw, w=None):
        u = aw.parse_uses(raw)
        u.update(cache_mode="", cache_detail="", _with=w or {})
        stage2.init_s2(u)
        return u

    def test_generic(self):
        u = self.mk("jdx/mise-action@v3")
        stage2.generic_cache(u, {"cache": "true"})
        self.assertEqual(u["cache_mode_s2"], "default_on")
        u = self.mk("mlugg/setup-zig@v2", {"use-cache": False})
        stage2.generic_cache(u, {"use-cache": True})
        self.assertEqual(u["cache_mode_s2"], "disabled")
        u = self.mk("pnpm/setup@v1", {"cache": True})
        stage2.generic_cache(u, {})
        self.assertEqual(u["cache_mode_s2"], "explicit")
        u = self.mk("some/thing@v1")
        stage2.generic_cache(u, {"token": "x"})
        self.assertEqual(u["cache_mode_s2"], "")
        u = self.mk("docker/build-push-action@v6")  # no-cache — кеш шарів BuildKit
        stage2.generic_cache(u, {"no-cache": "false"})
        self.assertEqual(u["cache_mode_s2"], "")
        u = self.mk("wevm/actions/vendor/oven-sh/setup-bun/v2.2.0@" + SHA)
        stage2.generic_cache(u, {"no-cache": False})
        self.assertEqual(u["cache_mode_s2"], "default_on")
        u = self.mk("actions/setup-node@v4")  # власне правило — не чіпаємо
        stage2.generic_cache(u, {"cache": "true"})
        self.assertEqual(u["cache_mode_s2"], "")


class RunNet(unittest.TestCase):
    def cls(self, s, deps=()):
        return sorted({c for c, _ in stage2.run_net_findings(s, set(deps))})

    def test_patterns(self):
        self.assertEqual(self.cls("curl -fsSL https://x.sh | sh"), ["curl_pipe_shell", "curl_wget"])
        self.assertEqual(self.cls("wget https://x/y.tgz"), ["curl_wget"])
        self.assertEqual(self.cls("npx -y semantic-release"), ["npx_unversioned"])
        self.assertEqual(self.cls("npx semantic-release@24.1.0"), [])
        self.assertEqual(self.cls("npx tsc", deps=["tsc"]), ["npx_local_dep"])
        self.assertEqual(self.cls("npx @changesets/cli publish"), ["npx_unversioned"])
        self.assertEqual(self.cls("pnpm dlx turbo build"), ["dlx_unversioned"])
        self.assertEqual(self.cls("npm install -g npm"), ["global_install_unversioned"])
        self.assertEqual(self.cls("npm install -g npm@11.5.1"), [])
        self.assertEqual(self.cls("npm i -g --force corepack"), ["global_install_unversioned"])
        self.assertEqual(self.cls("npm i --no-fund -g pnpm@9"), [])
        self.assertEqual(stage2.run_net_findings("curl -sLO https://x.io/a.tgz", set())[0][1], "curl -sLO https://x.io/a.tgz")
        self.assertEqual(self.cls("npm install"), ["npm_install_not_ci"])
        self.assertEqual(self.cls("npm ci"), [])
        self.assertEqual(self.cls("yarn install --frozen-lockfile"), [])
        self.assertEqual(self.cls("yarn"), ["yarn_install_unfrozen"])
        self.assertEqual(self.cls("pip install requests"), ["pip_install_unpinned"])
        self.assertEqual(self.cls("pip install -r requirements.txt"), [])
        self.assertEqual(self.cls("go install golang.org/x/tools/cmd/goimports@latest"), ["go_install_latest"])
        self.assertEqual(self.cls("# curl https://x | sh"), [])
        self.assertEqual(self.cls("curl -X POST https://api.x.com/t -d a=b"), ["curl_api"])
        self.assertEqual(self.cls("npx --offline tool"), [])
        self.assertEqual(self.cls("yarn --version"), [])
        self.assertEqual(self.cls("cd x && yarn install"), ["yarn_install_unfrozen"])
        self.assertEqual(sorted({c for c, _ in stage2.run_net_findings("yarn install", set(), "packageManager=yarn@4.1.0")}),
                         ["yarn_berry_ci"])


class RepoColumns(unittest.TestCase):
    def test_shared_cache(self):
        files = [
            {"path": ".github/workflows/r.yml", "status": "ok", "untrusted": "", "cache_write_definite": 1},
            {"path": ".github/workflows/bench.yml", "status": "ok", "untrusted": "pull_request_target",
             "cache_write_definite": 2, "cache_write_possible": 0},
            {"path": ".github/workflows/ci.yml", "status": "ok", "untrusted": "", "pull_request": True,
             "cache_write_definite": 1},
        ]
        c = stage2.repo_columns("ok", files, ".github/workflows/r.yml", True, False)
        self.assertEqual((c["repo_untrusted_wf"], c["repo_untrusted_cache_write"], c["repo_pr_cache_write"]), (1, 1, 1))
        self.assertTrue(c["rq2_shared_cache_definite"])
        c = stage2.repo_columns("ok", files, ".github/workflows/r.yml", False, False)
        self.assertFalse(c["rq2_shared_cache_definite"] or c["rq2_shared_cache_possible"])

    def test_cache_writes(self):
        r = aw.parse_uses("actions/cache/restore@v4")
        r["cache_mode_s2"] = "explicit"
        s = aw.parse_uses("actions/setup-node@v4")
        s["cache_mode_s2"] = "explicit"
        self.assertFalse(stage2.cache_writes(r))
        self.assertTrue(stage2.cache_writes(s))


# =========================================================================== 0.2.2: RQ2 shared cache

import datetime as _dt  # noqa: E402

BEFORE = _dt.datetime(2026, 6, 12, tzinfo=_dt.timezone.utc)
AFTER = _dt.datetime(2026, 7, 1, tzinfo=_dt.timezone.utc)


def scan_text(text, files=None):
    """Рядок repo_workflows для одного workflow-писача (як RepoScanner.scan, без мережі)."""
    rows, info = aw.analyze_text(text, {})
    exp = Expander(FakeRaw(files or {}))
    nested = expand_workflow(exp, rows, text, {"repository": "https://github.com/me/pkg", "git_commit": COMMIT})
    allr = rows + nested
    for u in allr:
        stage2.init_s2(u)
    r = {"path": ".github/workflows/w.yml", "status": "ok",
         "untrusted": ";".join(t for t in info["triggers"] if t in aw.UNTRUSTED_TRIGGERS),
         "cache_write_definite": sum(map(stage2.cache_writes, allr))}
    stage2.RepoScanner._v022(r, text, allr, info["triggers"])
    return r


def release_readers(text):
    rows, info = aw.analyze_text(text, {})
    exp = Expander(FakeRaw({}))
    nested = expand_workflow(exp, rows, text, {"repository": "https://github.com/me/pkg", "git_commit": COMMIT})
    for u in rows + nested:
        stage2.init_s2(u)
    pub = {j for j, p in info["jobs"].items() if p}
    return stage2.reader_specs(rows + nested, pub)


REL = """
on: {push: {tags: ['v*']}}
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-node@v6
        with: {cache: yarn}
  publish:
    permissions: {id-token: write}
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-node@v6
        with: {cache: yarn}
      - run: npm publish --provenance
"""
WRITER_YARN = """
on: [pull_request_target, push]
jobs:
  a:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-node@v6
        with: {cache: yarn}
"""


def cols(writer, readers=None, btime=BEFORE, rel=REL):
    readers = release_readers(rel) if readers is None else readers
    files = [{"path": ".github/workflows/r.yml", "status": "ok", "untrusted": ""}, writer]
    return stage2.repo_columns("ok", files, ".github/workflows/r.yml", True, False, readers, btime)


class RQ2Events(unittest.TestCase):
    def test_event_restriction(self):
        er = stage2.event_restriction
        self.assertEqual(er("github.event_name == 'issues'"), {"issues"})
        self.assertEqual(er("contains(fromJSON('[\"push\",\"workflow_dispatch\",\"schedule\"]'), github.event_name)"),
                         {"push", "workflow_dispatch", "schedule"})
        self.assertEqual(er("(github.event_name == 'push' || github.event_name == 'schedule')"), {"push", "schedule"})
        self.assertIsNone(er("github.event_name != 'pull_request_target'"))
        self.assertIsNone(er("!contains(fromJSON('[\"push\"]'), github.event_name)"))

    def test_events_allowed_conservative(self):
        ea = stage2.events_allowed
        trig = ["pull_request_target", "push", "issues"]
        self.assertEqual(ea(["${{ github.event_name == 'issues' && contains(github.event.label.name, 'x') }}"], trig),
                         {"issues"})
        # диз'юнкція з іншою умовою — не обмеження
        self.assertEqual(ea(["github.event_name == 'push' || github.actor == 'bot'"], trig), set(trig))
        # кон'юнкція з переліком довірених подій (dd-trace)
        c = "steps.e.outputs.skip != 'true' &&\n contains(fromJSON('[\"push\",\"workflow_dispatch\",\"schedule\"]'), github.event_name)"
        self.assertEqual(ea([None, c], trig), {"push"})

    def test_mixed_triggers(self):
        """pull_request_target + push: запис лише за push (if:) — не ненадійний; без if: — ненадійний."""
        w = scan_text(WRITER_YARN.replace("      - uses: actions/setup-node@v6",
                                          "      - if: github.event_name == 'push'\n        uses: actions/setup-node@v6"))
        self.assertEqual(w["cache_write_untrusted_ev"], 0)
        c = cols(w)
        self.assertTrue(c["rq2_shared_cache_struct"] and c["rq2_shared_cache_definite"])  # аліас = struct
        self.assertFalse(c["rq2_sc_rule_if"] or c["rq2_shared_cache_keys"] or c["rq2_shared_cache_effective"])
        w = scan_text(WRITER_YARN)
        self.assertEqual(w["cache_write_untrusted_ev"], 1)
        self.assertTrue(cols(w)["rq2_shared_cache_effective"])

    def test_if_in_composite(self):
        """Умова кроку composite action (expo/dd-trace): запис лише за довірених подій."""
        files = {"org/guard/v1/action.yml": """
runs:
  using: composite
  steps:
    - uses: actions/cache/restore@v5
      with: {path: x.json, key: k}
    - if: >-
        steps.e.outputs.skip != 'true' &&
        contains(fromJSON('["push","workflow_dispatch","schedule"]'), github.event_name)
      uses: actions/cache/save@v5
      with: {path: x.json, key: k}
"""}
        wf = "on: [pull_request_target, push, schedule]\njobs:\n  g:\n    runs-on: x\n    steps:\n      - uses: org/guard@v1\n"
        w = scan_text(wf, files)
        self.assertEqual(w["cache_write_definite"], 1)
        self.assertEqual(w["cache_write_untrusted_ev"], 0)
        self.assertEqual(w["_writers"][0]["events"], ["push", "schedule"])

    def test_job_if_event_not_untrusted(self):
        wf = WRITER_YARN.replace("  a:\n", "  a:\n    if: github.event_name == 'issues' && true\n").replace(
            "[pull_request_target, push]", "[issues, pull_request_target]")
        self.assertEqual(scan_text(wf)["cache_write_untrusted_ev"], 0)


class RQ2Keys(unittest.TestCase):
    def spec(self, aid, w, mode="explicit"):
        u = aw.parse_uses(aid + "@v1")
        u["_with"], u["cache_mode_s2"] = w, mode
        return stage2.cache_spec(u)

    def test_definite_setup_node(self):
        """react-native: setup-node yarn ↔ setup-node yarn — definite."""
        a = self.spec("actions/setup-node", {"cache": "yarn"})
        self.assertEqual(stage2.key_compat(a, self.spec("actions/setup-node", {"cache": "yarn"})), "definite")
        self.assertEqual(stage2.key_compat(a, self.spec("actions/setup-node", {"cache": "pnpm"})), "none")
        self.assertEqual(stage2.key_compat(a, self.spec("actions/setup-node", {"cache": "yarn",
                                                                          "cache-dependency-path": "x/yarn.lock"})), "none")

    def test_definite_restore_keys_prefix(self):
        w = self.spec("actions/cache", {"path": "node_modules", "key": "${{ runner.os }}-nm-${{ hashFiles('yarn.lock') }}"})
        r = self.spec("actions/cache/restore", {"path": "node_modules", "key": "${{ runner.os }}-nm-zzz",
                                                "restore-keys": "${{ runner.os }}-nm-"})
        self.assertEqual(stage2.key_compat(w, r), "definite")

    def test_possible_dynamic(self):
        w = self.spec("actions/cache", {"path": "out", "key": "build-${{ steps.k.outputs.key }}"})
        r = self.spec("actions/cache", {"path": "out", "key": "build-${{ github.sha }}"})
        self.assertEqual(stage2.key_compat(w, r), "possible")
        self.assertEqual(stage2.key_compat(self.spec("actions/setup-node", {"cache": "${{ inputs.pm }}"}),
                                           self.spec("actions/setup-node", {"cache": "yarn"})), "possible")
        self.assertEqual(stage2.key_compat(self.spec("pnpm/setup", {"cache": True}),
                                           self.spec("pnpm/action-setup", {"cache": True})), "possible")

    def test_none(self):
        """agentscan-cache-<actor> проти setup-node; react: різні префікси й path."""
        ag = self.spec("actions/cache", {"path": ".agentscan-cache", "key": "agentscan-cache-${{ github.actor }}",
                                         "restore-keys": "agentscan-cache-"})
        self.assertEqual(stage2.key_compat(ag, self.spec("actions/setup-node", {"cache": "yarn"})), "none")
        w = self.spec("actions/cache", {"path": "**/node_modules",
                                        "key": "runtime-release-node_modules-v6-${{ runner.arch }}-${{ runner.os }}-${{ hashFiles('yarn.lock') }}"})
        r = self.spec("actions/cache", {"path": "scripts/release/node_modules",
                                        "key": "release-scripts-node_modules-v1-${{ runner.arch }}-${{ runner.os }}-${{ hashFiles('scripts/release/yarn.lock') }}"})
        self.assertEqual(stage2.key_compat(w, r), "none")
        r2 = dict(r, path=w["path"])  # той самий path, різні префікси
        self.assertEqual(stage2.key_compat(w, r2), "none")

    def test_keys_column(self):
        wf = WRITER_YARN.replace("{cache: yarn}", "{cache: pnpm}")
        c = cols(scan_text(wf))
        self.assertTrue(c["rq2_shared_cache_struct"])
        self.assertFalse(c["rq2_shared_cache_keys"] or c["rq2_sc_rule_keys"])


class RQ2Platform(unittest.TestCase):
    def test_date_before_after(self):
        w = scan_text(WRITER_YARN)
        b, a = cols(w, btime=BEFORE), cols(w, btime=AFTER)
        self.assertTrue(b["rq2_shared_cache_effective"] and b["rq2_sc_rule_platform"])
        self.assertFalse(a["rq2_shared_cache_effective"] or a["rq2_sc_rule_platform"])
        self.assertTrue(a["rq2_shared_cache_keys"])  # ключі без режиму платформи
        self.assertEqual((b["build_cache_ro_regime"], a["build_cache_ro_regime"]), (False, True))
        near = cols(w, btime=_dt.datetime(2026, 6, 27, 12, tzinfo=_dt.timezone.utc))
        self.assertTrue(near["build_near_cache_ro_change"] and not a["build_near_cache_ro_change"])
        self.assertTrue(cols(w, btime=None)["rq2_shared_cache_effective"])  # дата невідома — як до зміни
        self.assertEqual(stage2.build_time.__name__, "build_time")

    def test_cache_mode_job_overrides_workflow(self):
        wf = WRITER_YARN.replace("jobs:\n", "cache-mode: read\njobs:\n").replace("  a:\n", "  a:\n    cache-mode: write\n")
        w = scan_text(wf)
        self.assertEqual(w["_writers"][0]["cm"], "write")
        self.assertTrue(cols(w, btime=AFTER)["rq2_shared_cache_effective"])
        wf2 = WRITER_YARN.replace("jobs:\n", "cache-mode: write-only\njobs:\n").replace("  a:\n", "  a:\n    cache-mode: read\n")
        self.assertFalse(cols(scan_text(wf2), btime=AFTER)["rq2_shared_cache_effective"])
        wf3 = WRITER_YARN.replace("jobs:\n", "cache-mode: write-only\njobs:\n")
        self.assertTrue(cols(scan_text(wf3), btime=AFTER)["rq2_shared_cache_effective"])
        self.assertIn("wf:write-only", scan_text(wf3)["cache_mode_decl"])

    def test_build_time_from_attestation(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.json"
            p.write_text(json.dumps({"attestations": [{"x": {"integratedTime": "1787331984"}},
                                                      {"y": {"integratedTime": "1787331915"}}]}))
            self.assertEqual(stage2.build_time(p).timestamp(), 1787331915)
            self.assertIsNone(stage2.build_time(Path(d) / "missing.json"))
        self.assertEqual(stage2.attestation_path(Path("/c"), "@a/b", "1.0").name, "@a__b@1.0.json")


class RQ2Reader(unittest.TestCase):
    def test_publish_vs_nonpriv_reader(self):
        rd = release_readers(REL)
        self.assertEqual(sorted((r["job"], r["priv"]) for r in rd), [("publish", True), ("test", False)])
        c = cols(scan_text(WRITER_YARN), rd)
        self.assertTrue(c["rq2_shared_cache_publish_reader"])
        self.assertEqual(c["rq2_shared_cache_reader_kind"], "nonpriv;publish")
        only_test = [r for r in rd if not r["priv"]]
        c = cols(scan_text(WRITER_YARN), only_test)
        self.assertTrue(c["rq2_shared_cache_effective"])
        self.assertFalse(c["rq2_shared_cache_publish_reader"] or c["rq2_sc_rule_reader"])


class RQ2S2(unittest.TestCase):
    def flags(self, steps, env=None):
        return stage2.s2_job_flags({"steps": steps, "env": env or {}})

    def test_checkout_head(self):
        self.assertEqual(self.flags([{"uses": "actions/checkout@v4",
                                      "with": {"ref": "${{ github.event.pull_request.head.sha }}"}}]), {"checkout_head"})
        self.assertEqual(self.flags([{"uses": "actions/checkout@v4",
                                      "with": {"ref": "${{ github.event.workflow_run.head_sha }}"}}]), {"checkout_head"})
        self.assertEqual(self.flags([{"run": 'git fetch origin "$HEAD" && git checkout FETCH_HEAD'}],
                                    {"HEAD": "${{ github.event.pull_request.head.sha }}"}), {"checkout_head"})
        self.assertEqual(self.flags([{"run": "gh pr checkout 12"}]), {"checkout_head"})
        # base (за замовчуванням) і head лише як дані — не S2
        self.assertEqual(self.flags([{"uses": "actions/checkout@v4"},
                                     {"run": "echo ${{ github.event.pull_request.head.sha }}"}]), set())

    def test_run_artifact(self):
        dl = {"uses": "actions/download-artifact@v4", "with": {"name": "x", "path": "temp/bin"}}
        self.assertEqual(self.flags([dl, {"run": "bash temp/bin/run.sh"}]), {"run_artifact"})
        self.assertEqual(self.flags([dl, {"run": "./temp/bin/tool --x"}]), {"run_artifact"})
        self.assertEqual(self.flags([dl, {"uses": "./temp/bin/action"}]), {"run_artifact"})
        # vuejs/core size-report: артефакт — лише дані
        self.assertEqual(self.flags([dl, {"run": "node scripts/size-report.js > r.md"}]), set())
        root = {"uses": "dawidd6/action-download-artifact@v6", "with": {"name": "x"}}
        self.assertEqual(self.flags([root, {"run": "npm ci && npm test"}]), {"run_artifact"})

    def test_agent_shell(self):
        self.assertEqual(self.flags([{"run": "copilot --no-ask-user --allow-all-tools --prompt-file p.txt"}]),
                         {"agent_shell"})
        self.assertEqual(self.flags([{"uses": "anthropics/claude-code-action@v1",
                                      "with": {"claude_args": "--allowedTools \"Bash(npm:*),Read\""}}]), {"agent_shell"})
        self.assertEqual(self.flags([{"uses": "anthropics/claude-code-action@v1",
                                      "with": {"claude_args": "--allowedTools Read,Edit"}}]), set())

    def test_s2_columns(self):
        wf = """
on: pull_request_target
jobs:
  agent:
    runs-on: x
    steps:
      - uses: actions/checkout@v4
        with: {ref: "${{ github.event.pull_request.head.sha }}"}
      - uses: actions/setup-node@v6
        with: {cache: yarn}
      - run: yarn && yarn build
"""
        w = scan_text(wf)
        self.assertEqual(w["s2_checkout_head"], "agent")
        b, a = cols(w, btime=BEFORE), cols(w, btime=AFTER)
        self.assertTrue(b["rq2_shared_cache_s2"] and b["rq2_shared_cache_s2_writer"] and b["rq2_s2_checkout_head"])
        self.assertTrue(a["rq2_shared_cache_s2_struct"])
        self.assertFalse(a["rq2_shared_cache_s2"] or a["rq2_s2_run_artifact"] or a["rq2_s2_agent_shell"])


class RQ2Dedup(unittest.TestCase):
    def test_any_by_sha256(self):
        """babel release.yml: той самий sha256 True на одному коміті й False на іншому."""
        def w(sha, commit, v, pkg):
            return {"package": pkg, "parse_error": "", "workflow_sha256": sha, "repository": "r",
                    "git_commit": commit, "workflow_path": "p", "rq2_shared_cache_definite": v}
        rows = [w("A", "c1", False, "p1"), w("A", "c2", True, "p2"), w("B", "c3", False, "p3")]
        s = stage2.summarize(rows, [], [], {}, None)["workflow_shares"]["rq2_shared_cache_definite"]
        self.assertEqual((s["n"], s["n_unique"], s["n_unique_any"], s["n_rcp"], s["rcp_total"]), (1, 0, 1, 1, 3))
        self.assertEqual(stage2.wilson(0, 8), [0.0, 32.4])


if __name__ == "__main__":
    unittest.main()
