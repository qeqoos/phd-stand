# Witness v0.12.0 vs build-inputs/v0.1 (20.12.2026)

Workflow `.github/workflows/lab-witness.yml`, stand commit 5fb6429, runner 2.338.2, witness sha256 ef02dcdf…8b82 (VM).
Runs: W-Kplus 50672879256, W-A4a 50673970733 (v1 -> C2 e455786, the same C2 as A4a on 14.12), W-cache 50674387423 (lab-deps-k1).
Signing: local ed25519 key (lab/witness/witness.pub); all 9 DSSE envelopes verified against it (Python, PAE).
Attestors: build -a git; actions-* default only ("'command-run' is a builtin attestor" warning). material/product/command-run always.

| Step | What Witness records | K+ vs A4a | K+ vs cache |
|---|---|---|---|
| build (`make my-app`, -d workspace) | 4561 materials (whole checkout: results/ 4399, .git 67, analyzer 58 ...), product my-app; no _work/_actions | build-info.txt (contains canary AND run id) + 3 .git log files | build-info.txt, .git logs; + lab-cache/info.txt (digest only, no key/writer) |
| actions-files (-d _work/_actions) | 275 files by path | qeqoos/lab-action/v1/action.yml + 4 *.completed markers | 4 *.completed markers |
| actions-dirhash (--dirhash-glob '*/*/*') | 4 dir hashes + 4 markers | qeqoos/lab-action/v1/ dirHash d535f65f… -> 592956a6… + markers | markers only |

Findings: (1) by default Witness does not see actions; (2) the only build-step difference caused by A4 is build-info.txt, which differs in every run (run id), so no allowlist can be built on it; (3) pointed explicitly at _work/_actions, Witness does detect the change (file or dirhash), but the *.completed markers change every run (noise to exclude in policy), ref->content binding, lockfile and cache key/writer are absent, and the step has to be written by hand; (4) cache content is a material only because lab-cache is inside the workspace.
Size: witness-build.json 1.02 MB (whole checkout), actions-files 48 KB, actions-dirhash 4 KB vs build-inputs predicate 2.9 KB / bundle 12.4 KB.
Time: witness build step 224-267 ms vs plain make 3-10 ms; actions-files 31-41 ms (n=1 per scenario; local key, no Sigstore/Rekor - not comparable to attest's 3 s).
Quirk: in actions-dirhash, the dir hashes also appear as products.

## witness verify (20.12.2026, Mac, witness v0.12.0; lab/witness/make_policies.py, verify-all.sh; outputs verify/)

| Policy | W-Kplus | W-A4a | W-cache |
|---|---|---|---|
| P1 typical (build: git/material/command-run/product; `make my-app`, exit 0) | PASS | PASS | PASS |
| P2 = P1 + 4561 build materials pinned to W-Kplus (volatile excluded) | PASS | **PASS** | FAIL: `material lab-cache/info.txt unexpected` |
| P3 = P2 + step actions-dirhash (dirHash pinned) | FAIL | FAIL | FAIL |

P3 fails for every scenario with the same reason before any rego is evaluated: for step actions-dirhash
"predicate type  is not a collection predicate type ... no passed collections present" - the actions-dirhash
collection is not linked to the artifact my-app (its subjects are only the dir hashes; no git attestor possible
in _work/_actions, so no back-reference to the commit). Witness finds step collections through subjects of the
artifact and back-references; an attestation about _work/_actions is outside that graph.
Measured conclusions: A4 passes a Witness policy pinned to K+ (P2); the only policy that reacts to the cache rejects
the LEGITIMATE trusted cache too (no notion of a trusted writer); attesting actions needs plumbing that Witness
does not provide out of the box (P3).
