#!/usr/bin/env bash
# Reproducible README demo of the TUI: `asciinema rec -c docs/demo-tui.sh docs/demo-tui.cast`,
# then `agg docs/demo-tui.cast docs/demo-tui.gif`. Drives ghpr inside an isolated tmux server
# with public octocat/Hello-World PRs and a stand-in harness, so nothing personal is recorded.
set -u
D=/tmp/ghpr-demo-tui
GHPR="${GHPR:-$(command -v ghpr)}"
rm -rf "$D"; mkdir -p "$D/tmux"
cat > "$D/agent" <<'SH'
#!/bin/sh
# Stand-in harness: shows what a real agent would receive.
shift  # drop "--"
printf '\033[1;35m omp \033[0m reviewing %s\n\n' "$(printf '%s' "$1" | grep -o 'https://[^ ]*')"
printf '  cwd   %s\n' "$PWD"
printf '  HEAD  %s\n\n' "$(git log --oneline -1)"
for step in "Reading the diff" "Checking tests" "Writing review comments"; do
  sleep 1.5; printf '  \033[32m✓\033[0m %s\n' "$step"
done
sleep 60
SH
chmod +x "$D/agent"
cat > "$D/config.yaml" <<YAML
github:
  query: "is:pr is:open repo:octocat/Hello-World"
tui:
  page_size: 8
tmux:
  session: GHPRs
  auto_attach: true
harness:
  profiles:
    omp:
      bin: $D/agent
worktrees:
  root: $D/data
  clone_protocol: https
YAML
cat > "$D/bashrc" <<SH
PS1='\[\033[1;32m\]\$\[\033[0m\] '
export GHPR_CONFIG="$D/config.yaml"
ghpr() { "$GHPR" "\$@"; }
SH
export TMUX_TMPDIR="$D/tmux"
unset TMUX
t() { tmux "$@"; }
type_keys() {
  local s="$1" i
  for ((i = 0; i < ${#s}; i++)); do t send-keys -t demo -l "${s:i:1}"; sleep 0.08; done
}
key() { t send-keys -t demo "$1"; sleep "${2:-0.7}"; }

t -f /dev/null new-session -d -s demo -x "$(tput cols)" -y "$(tput lines)" "bash --rcfile $D/bashrc -i"
t set-option -g status-style "bg=colour236,fg=colour250"
t set-option -g status-right " ghpr demo "
t set-option -g window-status-current-style "bg=colour31,fg=white,bold"
(
  sleep 1.5
  type_keys "ghpr"; sleep 0.4; key Enter 5    # TUI: PRs awaiting review
  key Down; key Space                         # select the 2nd PR
  key Down; key Space 1                       # select the 3rd PR
  key v 3; key v 1                            # peek at the details, back
  key Enter 7                                 # launch both: GHPRs session, one window per PR
  t select-window -t GHPRs:1; sleep 5         # the second review runs in parallel
  t select-window -t GHPRs:0; sleep 2
  t kill-server
) &
t attach -t demo
wait
rm -rf "$D"
