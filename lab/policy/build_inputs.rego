# Policy over the build-inputs/v0.1 statement (P2 RQ3). OPA >= 1.0 (Rego v1).
#
# input : the in-toto statement from `gh attestation verify --format json`
#         (.[0].verificationResult.statement)
# data  : data.bi_cfg  (lab/policy/data.*.json, built by lab/tools/make_policy_data.py)
#
#   opa eval --fail-defined -d lab/policy/build_inputs.rego -d data.json \
#            -i input.json 'data.buildinputs.deny[msg]'
# exit 0 = accept, non-zero = at least one deny message.
package buildinputs

cfg := data.bi_cfg

pred := input.predicate

# --- statement / generator ---------------------------------------------------

deny contains msg if {
	input.predicateType != cfg.predicate_type
	msg := sprintf("predicateType %v, expected %v", [input.predicateType, cfg.predicate_type])
}

deny contains msg if {
	not pred.generator.sha256 in {g | some g in cfg.allowed_generators}
	msg := sprintf("generator %v not allowed", [pred.generator.sha256])
}

# informative: tree digests depend on how the runner unpacks actions
warn contains msg if {
	count(cfg.allowed_runner_versions) > 0
	not pred.runner.version in {v | some v in cfg.allowed_runner_versions}
	msg := sprintf("runner version %v not in %v", [pred.runner.version, cfg.allowed_runner_versions])
}

# --- actions: allowlist of tree digests (from K+ and/or tarballs) -------------

deny contains msg if {
	some a in pred.actions
	not cfg.allowed_actions[a.uses]
	msg := sprintf("action %v not in allowlist", [a.uses])
}

deny contains msg if {
	some a in pred.actions
	allowed := cfg.allowed_actions[a.uses]
	not a.tree.digest in {d | some d in allowed}
	msg := sprintf("action %v: tree %v not allowed (ref moved or content changed)", [a.uses, a.tree.digest])
}

deny contains msg if {
	some a in pred.actions
	a.tree.alg != "bi-tree-v1"
	msg := sprintf("action %v: unknown tree alg %v", [a.uses, a.tree.alg])
}

# --- caches -------------------------------------------------------------------

restored(c) if {
	c.outcome == "success"
	c.content != null
}

deny contains msg if {
	cfg.cache_mode == "deny"
	some c in pred.caches
	restored(c)
	msg := sprintf("cache restored in release build (key %v, content %v); cache_mode=deny", [c.matched_key, c.content.digest])
}

deny contains msg if {
	cfg.cache_mode == "trusted"
	some c in pred.caches
	restored(c)
	not c.content.digest in {t.digest | some t in cfg.trusted_caches}
	msg := sprintf("cache %v: content %v not produced by a trusted writer", [c.matched_key, c.content.digest])
}

deny contains msg if {
	not cfg.cache_mode in {"deny", "trusted"}
	msg := sprintf("bad cache_mode %v", [cfg.cache_mode])
}

# fail closed: the cache action was downloaded for this job, but no restore was recorded
deny contains msg if {
	some a in pred.actions
	startswith(lower(a.uses), "actions/cache@")
	count(pred.caches) == 0
	msg := "actions/cache present but no cache record (restore outside the recording wrapper?)"
}

deny contains msg if {
	some c in pred.caches
	c.outcome == "failure"
	msg := sprintf("cache restore failed (key %v)", [c.key])
}

# --- downloads ----------------------------------------------------------------

deny contains msg if {
	some d in pred.downloads
	not d.sha256 in {x | some x in cfg.allowed_downloads}
	msg := sprintf("download %v: sha256 %v not allowed", [d.url, d.sha256])
}

# --- lockfile (optional) -------------------------------------------------------

deny contains msg if {
	cfg.require_lockfile
	pred.lockfile == null
	msg := "lockfile required but absent"
}

deny contains msg if {
	cfg.require_lockfile
	pred.lockfile != null
	not pred.lockfile.workflow_onboarded
	msg := sprintf("workflow %v not onboarded in lockfile", [pred.workflow.path])
}

deny contains msg if {
	cfg.require_lockfile
	cfg.expected_lockfile_sha256 != ""
	pred.lockfile != null
	pred.lockfile.sha256 != cfg.expected_lockfile_sha256
	msg := sprintf("lockfile sha256 %v, expected %v", [pred.lockfile.sha256, cfg.expected_lockfile_sha256])
}

# "lockfile was effective": the executed tree equals the tarball of the locked commit
deny contains msg if {
	cfg.require_lockfile
	some a in pred.actions
	a.sha_source == "lockfile"
	expected := object.get(cfg.commit_digests, a.sha, "")
	a.tree.digest != expected
	msg := sprintf("action %v: executed tree %v != tarball of locked commit %v (%v)", [a.uses, a.tree.digest, a.sha, expected])
}

deny contains msg if {
	cfg.require_lockfile
	pred.lockfile.workflow_onboarded
	some a in pred.actions
	a.sha_source == null
	msg := sprintf("action %v executed but not covered by lockfile", [a.uses])
}

accept if count(deny) == 0
