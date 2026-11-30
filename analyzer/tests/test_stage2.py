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


if __name__ == "__main__":
    unittest.main()
