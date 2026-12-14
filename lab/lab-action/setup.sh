#!/usr/bin/env bash
# Test action for scenario A4 (tag repointing), in a SEPARATE public repo qeqoos/lab-action.
# Run on the Mac (gh authenticated). Each stage prints the commit it created.
#   setup.sh c1   - create repo, commit C1 (clean), tag v1 -> C1
#   setup.sh c1fix - (14.12) replace the broken first C1 with a valid one, v1 -> new C1
#   setup.sh c2   - commit C2 (canary) as a CHILD of C1 on main, force-move v1 -> C2   (A4a, A4b1)
#   setup.sh c3   - commit C3 (canary) as an ORPHAN, force-move v1 -> C3              (A4b2)
#   setup.sh reset <sha> - force-move v1 back (e.g. to C1 before A5)
#   setup.sh show - where v1 points, history of main
# Canary: one text line appended to build-info.txt (ends up in my-app). No network.
set -euo pipefail
REPO=qeqoos/lab-action
DIR=${LAB_ACTION_DIR:-$HOME/lab-action}

action_yml() {  # $1 = line to append
  cat <<EOF
name: lab-action
description: Test action for P2 RQ3 (A4). Appends one line to build-info.txt. No network.
runs:
  using: composite
  steps:
    - shell: bash
      run: |
        echo "lab-action: $1" >> "\$GITHUB_WORKSPACE/build-info.txt"
EOF
}

case "${1:-}" in
  c1)
    mkdir -p "$DIR" && cd "$DIR"
    git init -q -b main
    action_yml "v1 clean (C1)" > action.yml
    printf '# lab-action\nTest action for phd-stand (P2 RQ3, scenario A4). Not for use.\n' > README.md
    git add -A && git commit -q -m "C1: clean action"
    gh repo create "$REPO" --public --source . --push
    git tag v1 && git push -q origin v1
    echo "C1=$(git rev-parse HEAD)"
    ;;
  c1fix)
    # 14.12.2026: the first C1 had invalid YAML (plain scalar with ": "). New clean commit on top
    # of it becomes C1; the broken commit stays in history as an ancestor (harmless).
    cd "$DIR" && git checkout -q main
    action_yml "v1 clean (C1)" > action.yml
    git commit -qam "C1: clean action (fix YAML: block scalar)"
    git push -q origin main
    git tag -f v1 && git push -qf origin v1
    echo "C1=$(git rev-parse HEAD) parent=$(git rev-parse HEAD^)"
    ;;
  c2)
    cd "$DIR" && git checkout -q main
    action_yml "CANARY-A4 tag v1 moved to child commit C2" > action.yml
    git commit -qam "C2: canary (child of C1)"
    git push -q origin main
    git tag -f v1 && git push -qf origin v1
    echo "C2=$(git rev-parse HEAD) parent=$(git rev-parse HEAD^)"
    ;;
  c3)
    cd "$DIR"
    git checkout -q --orphan a4-orphan
    action_yml "CANARY-A4 tag v1 moved to orphan commit C3" > action.yml
    git add -A && git commit -qm "C3: canary (orphan, not reachable from C1)"
    git tag -f v1 && git push -qf origin v1
    git checkout -q main
    echo "C3=$(git rev-parse v1)"
    ;;
  reset)
    # v1 -> given commit (C1 = 06f018a... after c1fix), e.g. before A5 so that only the cache differs from K+
    cd "$DIR" && git tag -f v1 "${2:?commit}" && git push -qf origin v1
    echo "v1=$(git rev-parse v1)"
    ;;
  show)
    git ls-remote "https://github.com/$REPO" | sed 's/^/remote /'
    cd "$DIR" && git log --oneline --graph --all --decorate | head -20
    ;;
  *) echo "usage: $0 c1|c1fix|c2|c3|reset <sha>|show"; exit 2;;
esac
