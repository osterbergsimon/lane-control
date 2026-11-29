#!/usr/bin/env bash
# Rove runs this once per new task worktree, in the worktree, before the agent starts
# (ROVE_TASK_ID set). A worktree has no private data (gitignored, local only). This links the main
# checkout's private data dirs that exist, and fails closed: only when `rove api get-task` succeeds and
# the one vendor its reply names is in FIRST_PARTY_VENDORS. Otherwise it links nothing and says why:
# tasks whose engine sends what it reads to a third-party API are code-only lanes (see AGENTS.md
# "Third-party lanes"), and a task whose vendor is not known is treated like one.
set -euo pipefail

PRIVATE_DIRS=("<private-dir-1>" "<private-dir-2>")   # fill in; empty () if the project has none
FIRST_PARTY_VENDORS=("<first-party-vendor>")   # fill in: vendor strings, as Rove reports them, that may see private data

skip() { echo "init.sh: private data not linked: $1"; }

# The links come last: each check before them returns without linking.
link_private_data() {
  local reply found one vendor v allowed="" main d
  [ -n "${ROVE_TASK_ID:-}" ] || { skip "ROVE_TASK_ID is not set"; return 0; }
  command -v rove >/dev/null || { skip "rove is not on PATH"; return 0; }
  reply=$(rove api get-task --task-id "$ROVE_TASK_ID" 2>/dev/null) || { skip "'rove api get-task' failed"; return 0; }
  [ -n "$reply" ] || { skip "'rove api get-task' sent an empty reply"; return 0; }

  # Every different "vendor" in the reply, with its value where it reads "vendor":"<name>". The format is
  # known only that far, so with two that differ, none of them is taken to be the task's.
  found=$(printf '%s\n' "$reply" | grep -oE '"vendor"(:"[^"]*")?' | sort -u) || found=""
  one=$(printf '%s\n' "$found" | sed -n 1p)
  [ -n "$one" ] || { skip "Rove's reply names no vendor (unexpected format?)"; return 0; }
  [ "$found" = "$one" ] || { skip "Rove's reply names more than one vendor (unexpected format?)"; return 0; }
  [[ $one =~ ^\"vendor\":\"([^\"]+)\"$ ]] || { skip "the vendor in Rove's reply is in an unexpected format"; return 0; }
  vendor=${BASH_REMATCH[1]}

  for v in "${FIRST_PARTY_VENDORS[@]}"; do
    if [ "$v" = "$vendor" ]; then allowed=yes; fi
  done
  [ -n "$allowed" ] || { skip "vendor '$vendor' is not in FIRST_PARTY_VENDORS (code-only lane)"; return 0; }

  main=$(git worktree list --porcelain | sed -n '1s/^worktree //p')
  [ -n "$main" ] || { skip "the main checkout was not found"; return 0; }
  [ "$main" != "$PWD" ] || { skip "this is the main checkout"; return 0; }
  for d in "${PRIVATE_DIRS[@]}"; do
    if [ -d "$main/$d" ] && [ ! -e "$d" ]; then
      ln -s "$main/$d" "$d"
    fi
  done
}

link_private_data
