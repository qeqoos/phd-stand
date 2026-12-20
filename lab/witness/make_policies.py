#!/usr/bin/env python3
"""Witness policies for the P2 RQ3 comparison (20.12.2026), built from the W-Kplus attestations.
P1  typical: step build, attestors git/material/command-run/product; rego: `make my-app`, exit 0.
P2  P1 + build materials pinned to W-Kplus (everything except volatile files: build-info.txt, .git logs).
P3  P2 + step actions-dirhash: dirHash of every <owner>/<repo>/<ref>/ pinned to W-Kplus (*.completed ignored).
Usage: make_policies.py <results/lab-20261215/witness> <witness.pub>   -> policy-P{1,2,3}.json here."""
import base64, hashlib, json, sys
W, PUB = sys.argv[1], sys.argv[2]
T = "https://witness.dev/attestations/{}/v0.1"

def att(step, kind):
    e = json.load(open(f"{W}/W-Kplus/witness-{step}.json"))
    st = json.loads(base64.b64decode(e["payload"]))
    return next(a["attestation"] for a in st["predicate"]["attestations"] if a["type"] == T.format(kind))

def rego(name, src):
    return {"name": name, "module": base64.b64encode(src.encode()).decode()}

CMD = """package commandrun
import rego.v1
deny contains "command is not `make my-app`" if input.cmd != ["make", "my-app"]
deny contains "non-zero exit code" if input.exitcode != 0
"""
VOL = """volatile(p) if p == "build-info.txt"
volatile(p) if p == ".git/ORIG_HEAD"
volatile(p) if startswith(p, ".git/logs/")
"""
def mat_rego(expected):
    return f"""package material
import rego.v1
expected := {json.dumps(expected, sort_keys=True)}
{VOL}
deny contains sprintf("material %s changed", [p]) if {{ some p, d in expected; not volatile(p); input[p]; input[p] != d }}
deny contains sprintf("material %s missing", [p]) if {{ some p, _ in expected; not volatile(p); not input[p] }}
deny contains sprintf("material %s unexpected", [p]) if {{ some p, _ in input; not volatile(p); not expected[p] }}
"""
def dir_rego(expected):
    return f"""package actions
import rego.v1
expected := {json.dumps(expected, sort_keys=True)}
deny contains sprintf("action dir %s: dirHash changed", [p]) if {{ some p, d in expected; input[p]; input[p] != d }}
deny contains sprintf("action dir %s missing", [p]) if {{ some p, _ in expected; not input[p] }}
deny contains sprintf("action dir %s unexpected", [p]) if {{ some p, _ in input; endswith(p, "/"); not expected[p] }}
"""
pem = open(PUB, "rb").read()
kid = hashlib.sha256(pem).hexdigest()
func = [{"type": "publickey", "publickeyid": kid}]
keys = {kid: {"keyid": kid, "key": base64.b64encode(pem).decode()}}

def step(name, atts):
    return {"name": name, "functionaries": func,
            "attestations": [{"type": T.format(k), "regopolicies": r} for k, r in atts]}

build_mat = {p: d for p, d in att("build", "material").items()}
dirs = {p: d for p, d in att("actions-dirhash", "material").items() if p.endswith("/")}
b1 = [("git", []), ("material", []), ("command-run", [rego("cmd", CMD)]), ("product", [])]
b2 = [("git", []), ("material", [rego("pinned-materials", mat_rego(build_mat))]),
      ("command-run", [rego("cmd", CMD)]), ("product", [])]
a3 = [("material", [rego("pinned-action-dirs", dir_rego(dirs))]), ("command-run", []), ("product", [])]
pol = {
    "P1": {"build": step("build", b1)},
    "P2": {"build": step("build", b2)},
    "P3": {"build": step("build", b2), "actions-dirhash": step("actions-dirhash", a3)},
}
for n, steps in pol.items():
    json.dump({"expires": "2027-12-31T23:59:59Z", "steps": steps, "publickeys": keys},
              open(f"policy-{n}.json", "w"), indent=2)
    print(n, list(steps), "pinned build materials:", len(build_mat) if n != "P1" else 0, "dirs:", len(dirs) if n == "P3" else 0)
