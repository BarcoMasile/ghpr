#!/usr/bin/env bash
# Reproducible README demo: `asciinema rec -c docs/demo-enqueue.sh docs/demo-enqueue.cast`, then
# `agg docs/demo-enqueue.cast docs/demo-enqueue.gif`. Uses public octocat/Hello-World PRs, an isolated
# config, tmux server, and a stand-in harness so nothing personal is recorded.
set -u
D=/tmp/ghpr-demo
GHPR="${GHPR:-ghpr}"
rm -rf "$D"; mkdir -p "$D/tmux"
cat > "$D/agent" <<'SH'
#!/bin/sh
sleep 8
SH
chmod +x "$D/agent"
cat > "$D/config.yaml" <<YAML
github:
  query: "is:pr is:open repo:octocat/Hello-World"
tui:
  page_size: 5
tmux:
  session: GHPRs
  auto_attach: false
harness:
  profiles:
    omp:
      bin: $D/agent
worktrees:
  root: $D/data
  clone_protocol: https
YAML
export GHPR_CONFIG="$D/config.yaml" TMUX_TMPDIR="$D/tmux" PS1='$ '
unset TMUX
ghpr() { "$GHPR" "$@"; }

run() {
  printf '\033[1;32m$\033[0m '
  local s="$*" i
  for ((i = 0; i < ${#s}; i++)); do printf '%s' "${s:i:1}"; sleep 0.04; done
  printf '\n'; sleep 0.4
  eval "$@"
  sleep "${PAUSE:-2}"
}
note() { printf '\033[2m# %s\033[0m\n' "$*"; sleep 1; }

clear
note "PRs matching your query (here: open PRs of octocat/Hello-World)"
run ghpr list
note "Open two PRs in tmux: each gets its own checkout of the repository"
PAUSE=1 run ghpr e 1 2
note "The first PR uses the clone, the second an extra worktree"
run ghpr worktree list
note "When a harness exits, its extra worktree is removed"
sleep 6
run ghpr w ls
run ghpr w rm 1
TMUX_TMPDIR="$D/tmux" tmux kill-server 2>/dev/null
rm -rf "$D"
