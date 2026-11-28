"""python3 -m unittest discover -s analyzer/tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analyze_workflows as aw  # noqa: E402

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"

WF = f"""
on:
  push:
    tags: ['v*']
  pull_request_target:
permissions:
  id-token: write
jobs:
  build:
    permissions:
      contents: read
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA} # v7.0.1
      - uses: actions/setup-node@v6
        with:
          node-version: 22
      - uses: actions/setup-node@v4
      - uses: actions/setup-node@v6
        with:
          package-manager-cache: false
      - uses: actions/setup-node@v4
        with: {{cache: npm}}
      - uses: actions/setup-go@v5
      - uses: actions/cache/save@v4
      - uses: ./.github/actions/local
      - uses: docker://alpine:3.20
      - uses: docker://alpine@sha256:abcd
      - uses: some/action@main
      - uses: some/action@feature-x
      - run: |
          # see publish.js for details
          echo hi
  release:
    uses: org/repo/.github/workflows/rel.yml@v1
  publish:
    runs-on: ubuntu-latest
    steps:
      - uses: tj-actions/changed-files@v45
      - run: npm stage publish --access public
"""


class ParseUses(unittest.TestCase):
    def c(self, s):
        return aw.parse_uses(s)["ref_class"]

    def test_classes(self):
        self.assertEqual(self.c(f"a/b@{SHA}"), "sha")
        self.assertEqual(self.c("a/b@v4"), "tag")
        self.assertEqual(self.c("a/b@v1.6.0"), "tag")
        self.assertEqual(self.c("a/b@1.2.3-beta.1"), "tag")
        self.assertEqual(self.c("a/b@main"), "branch")
        self.assertEqual(self.c("a/b@releases/v2"), "branch")
        self.assertEqual(self.c("a/b@feature-x"), "unknown")
        self.assertEqual(self.c("a/b@3d3c42e"), "sha_short")
        self.assertEqual(self.c("./.github/actions/x"), "local")
        self.assertEqual(self.c("$/.github/actions/x"), "local")
        self.assertEqual(aw.parse_uses("$/.github/workflows/r.yml")["kind"], "local_workflow")
        self.assertEqual(self.c("docker://node:22"), "docker_tag")
        self.assertEqual(self.c("docker://ghcr.io/a/b"), "docker_tag")
        self.assertEqual(self.c("docker://a@sha256:00"), "docker_digest")
        self.assertEqual(self.c("a/b"), "missing_ref")

    def test_kinds(self):
        self.assertEqual(aw.parse_uses("o/r/.github/workflows/x.yml@v1")["kind"], "reusable_workflow")
        self.assertEqual(aw.parse_uses("./.github/workflows/x.yml")["kind"], "local_workflow")
        u = aw.parse_uses("actions/cache/restore@v4")
        self.assertEqual((u["kind"], u["subpath"], aw.action_id(u)), ("action", "restore", "actions/cache/restore"))
        self.assertEqual(aw.parse_uses("Actions/x@v1")["owner_class"], "first_party")
        self.assertEqual(aw.parse_uses("tj-actions/x@v1")["owner_class"], "third_party")


class AnalyzeText(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows, cls.info = aw.analyze_text(WF, {"package": "p"})
        cls.by_line = {u["line"]: u for u in cls.rows}

    def find(self, raw, n=0):
        return [u for u in self.rows if u["raw"] == raw][n]

    def test_on_is_key(self):
        self.assertEqual(self.info["triggers"], ["push", "pull_request_target"])

    def test_line_and_comment(self):
        u = self.find(f"actions/checkout@{SHA}")
        self.assertEqual(WF.splitlines()[u["line"] - 1].strip()[:30], f"- uses: actions/checkout@{SHA}"[:30])
        self.assertEqual(u["pin_version"], "v7.0.1")
        self.assertEqual(aw.major_version(u), 7)

    def test_cache(self):
        modes = [(u["raw"], u["cache_mode"]) for u in self.rows if u["job"] == "build"]
        self.assertEqual(modes[1], ("actions/setup-node@v6", "conditional"))
        self.assertEqual(modes[2], ("actions/setup-node@v4", ""))
        self.assertEqual(modes[3], ("actions/setup-node@v6", "disabled"))
        self.assertEqual(modes[4], ("actions/setup-node@v4", "explicit"))
        self.assertEqual(modes[5], ("actions/setup-go@v5", "default_on"))
        self.assertEqual(modes[6], ("actions/cache/save@v4", "save_only"))

    def test_job_level_reusable(self):
        u = self.find("org/repo/.github/workflows/rel.yml@v1")
        self.assertEqual((u["level"], u["kind"], u["job"]), ("job", "reusable_workflow", "release"))

    def test_publish_jobs(self):
        # build: перевизначає permissions без id-token; коментар "publish.js" не рахується
        self.assertEqual(self.info["jobs"]["build"], "")
        self.assertEqual(self.info["jobs"]["release"], "oidc")  # успадковує workflow-level
        self.assertEqual(self.info["jobs"]["publish"], "run+oidc")

    def test_workflow_row(self):
        r = aw.workflow_row({"package": "p"}, self.rows, self.info)
        self.assertEqual(r["untrusted_triggers_here"], "pull_request_target")
        self.assertEqual(r["mutable_in_publish_job"], 2)  # reusable@v1 + tj-actions@v45
        self.assertEqual(r["cache_definite"], 2)
        self.assertEqual(r["needs_expansion"], 2)
        self.assertEqual(r["n_docker_digest"], 1)


class PinCheck(unittest.TestCase):
    tags = {"v4": "bbb", "v4.4.0": "aaa", "v4.4.1": "bbb", "v1.0.0": "ccc"}

    def test(self):
        at = lambda s: sorted(t for t, h in self.tags.items() if h == s)  # noqa: E731
        self.assertEqual(aw.pin_check("bbb", "v4.4.1", self.tags, at("bbb")), "exact")
        self.assertEqual(aw.pin_check("aaa", "v4", self.tags, at("aaa")), "moved")
        self.assertEqual(aw.pin_check("ccc", "v4", self.tags, at("ccc")), "other_tag")
        self.assertEqual(aw.pin_check("ddd", "v4", self.tags, []), "untagged")
        self.assertEqual(aw.pin_check("ddd", "", self.tags, []), "no_comment")


if __name__ == "__main__":
    unittest.main()
