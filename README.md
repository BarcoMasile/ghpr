# ghpr

Interactive GitHub pull request reviewer CLI that fetches PRs awaiting your review, lets you browse/select them in a paginated `curses` TUI (or CLI subcommands), and launches dedicated AI agent windows (`omp`, `opencode`, `antigravity`/`agy`, or `claude`) inside a `GHPRs` `tmux` session.

![ghpr TUI demo: select two PRs, launch them, both reviews run in parallel in the GHPRs tmux session](docs/demo-tui.gif)

Select PRs in the TUI and press `Enter`: ghpr creates the `GHPRs` `tmux` session with one window per PR, each reviewing in parallel in its own checkout of the repository.

## Getting Started

1. **Install `ghpr`** (requires Python `>=3.12`, `tmux`, and at least one supported harness: `omp`, `opencode`, `agy`, or `claude`):

   ```sh
   uv tool install ghpr-cli
   # or via pip / pipx / Homebrew:
   pip install ghpr-cli
   brew install BarcoMasile/mrb/ghpr
   ```

2. **Authenticate with GitHub** (any of the following):
   - Run `gh auth login` (`ghpr` uses `gh auth token` as fallback)
   - Export `GH_TOKEN`, `GITHUB_TOKEN`, or `GHPR_GITHUB_TOKEN`
   - Set `github.token` in `~/.config/ghpr/config.yaml`

3. **Initialize your config** (`~/.config/ghpr/config.yaml`):

   ```sh
   ghpr config init
   ```

4. **Start reviewing**:

   ```sh
   ghpr
   ```

   Select one or more PRs with `Space`, inspect details with `v`, and press `Enter` (or `l`) to open each PR in its own harness window (default `omp`, cycle with `h`) inside the `GHPRs` `tmux` session.

## Commands

Every subcommand and `config` action supports a single-character alias:

| Command | Aliases | Description |
| --- | --- | --- |
| `ghpr` / `ghpr tui` | `t` | Launch the interactive paginated TUI (default) |
| `ghpr list` | `ls`, `l` | Print a paginated PR list (`--page N`) and update index cache |
| `ghpr view <ref>` | `v` | Show PR details (`URL`, `owner/repo#num`, or cached index `1..N`) |
| `ghpr launch <ref...>` | `review`, `r` | Launch review windows in `GHPRs` for one or more PRs |
| `ghpr enqueue [ref...]` | `e`, `-e` | Open interactive `tmux` window(s) for PR ref(s) or custom prompt without attaching |
| `ghpr config <action>` | `c` | Manage YAML configuration |
| `ghpr worktree <action>` | `w` | Manage the git checkouts ghpr creates for PRs |

### `ghpr config` (`c`) Actions

- `init` (`i`) — Create `~/.config/ghpr/config.yaml` (`-f` / `--force` to overwrite)
- `show` (`s`) — Print effective configuration (token redacted)
- `path` (`p`) — Print resolved config file path
- `edit` (`e`) — Open config file in `$VISUAL` / `$EDITOR`

`path`, `init`, and `edit` work even when the config file contains invalid YAML.

### `ghpr worktree` (`w`) Actions

Each launched PR is checked out (detached HEAD) in a managed clone of its repository under `worktrees.root`. An extra `git worktree` is created only when every existing checkout of that repository is open in a ghpr `tmux` window or has local changes; it is deleted when its harness exits, unless it has local changes. A checkout with local changes is never moved to a new PR head.

- `list` (`ls`, `l`) — List checkouts with a numbered index (default action)
- `remove` (`rm`, `r`) `<target...>` — Remove by index from `list`, `owner/repo` (whole repository), or PR ref; removing `main` removes the whole repository (`-f` / `--force` to ignore local changes or open windows)
- `prune` (`p`) — Delete repositories not used for a PR review for longer than `worktrees.prune_after` (`--dry-run`, `-f` / `--force`)

### Common Flags

| Flag | Short | Description |
| --- | --- | ----------- |
| `--config PATH` | `-c` | Override config file path (`$GHPR_CONFIG`) |
| `--query QUERY` | `-q` | Override GitHub search query |
| `--org ORG` | `-O` | Filter by GitHub organization (repeatable) |
| `--repo OWNER/REPO` | `-r` | Filter by repository (repeatable) |
| `--drafts` / `--no-drafts` | `-d` | Include or exclude draft PRs |
| `--per-page N` | `-n` | PRs per page (default: `15`) |
| `--prompt TEXT` | `-p` | Custom prompt template for the active harness |
| `--prompt-file PATH` | | Load prompt template from file |
| `--preset NAME` | | Use named prompt preset from `prompts.presets` |
| `--harness NAME` | `-H` | Agent harness (`omp`, `opencode`, `antigravity`/`agy`, `claude`) |
| `--cwd DIR` | `-w` | Working directory for spawned harness windows (overrides managed checkouts) |
| `--worktree` / `--no-worktree` | | Use managed PR checkouts or the working directory (default from config) |
| `--session NAME` | `-s` | Target `tmux` session name (default: `GHPRs`) |
| `--attach` / `--no-attach` | `-a` | Attach/switch to `tmux` session after launch |
| `--enqueue` | `-e` | Open interactive `tmux` window(s) for PR ref(s) or custom prompt without attaching |
| `--output text\|json` | `-o` | Output format (`text` or `json`) |

### Enqueue (`ghpr e` / `ghpr enqueue` / `-e`)

Enqueue opens review windows without leaving your current terminal, so you can queue PRs from a script or another `tmux` window. Each PR ref (URL, `owner/repo#number`, or an index from the last `ghpr list`) gets its own window in the `GHPRs` session, checked out like in the TUI, but ghpr does not attach to the session (pass `-a` to attach). If you give a prompt instead of a PR ref, ghpr opens a free-form harness window with that prompt.

![ghpr enqueue demo: list PRs, enqueue two, inspect and remove their checkouts](docs/demo-enqueue.gif)

```sh
# Open an interactive review window in GHPRs without attaching
ghpr e acme/api#42

# Open an interactive window with a custom prompt (with or without a PR ref)
ghpr e acme/api#42 -p "Focus on concurrency and security: {url}"
ghpr e -p "Audit unit tests in this repo"
ghpr e "Audit unit tests in this repo"
ghpr -e -H claude -p "Summarize recent changes"
```

## TUI Keybindings

| Key | Action |
| --- | ------ |
| `j` / `k` / `↑` / `↓` | Move cursor |
| `Space` | Toggle current PR |
| `a` | Toggle all PRs on current page |
| `A` | Clear all selections |
| `n` / `p` / `←` / `→` / `PgDn` / `PgUp` | Next / previous page (prefetches 3 pages on start, +2 on last loaded page) |
| `v` | View PR details (`j/k` scroll, `v`/`Esc`/`q` back) |
| `h` | Cycle harness (`omp` → `opencode` → `antigravity` → `claude`) |
| `r` | Refresh |
| `Enter` / `l` | Launch selected harness in `tmux` for selected PRs |
| `q` / `Esc` | Quit |

Lists and TUI rows also display your review state (`YOU:APPROVE`, `YOU:REQUEST CHANGES`, `YOU:COMMENT`), other reviewers' count (`REV:<n>`), overall review decision (`APPROVED`, `CHANGES_REQUESTED`, `REVIEW_REQUIRED`), and CI status (`CI:<state>`). TUI auto-refresh defaults to `10m` (`tui.auto_refresh` in config).

## Configuration

Config file path: `~/.config/ghpr/config.yaml` (create with `ghpr config init`, override with `-c` / `--config` or `$GHPR_CONFIG`).

```yaml
github:
  # token: ""          # optional; falls back to $GHPR_GITHUB_TOKEN, $GH_TOKEN, $GITHUB_TOKEN, `gh auth token`
  query: "is:pr is:open archived:false review-requested:@me"
  orgs: []
  repos: []
  include_drafts: false

tui:
  page_size: 15
  auto_refresh: "10m"  # "30s", "10m", "1h", integer seconds, or "off"

tmux:
  session: "GHPRs"
  auto_attach: true

harness:
  default: "omp"       # omp | opencode | antigravity (agy) | claude
  profiles:
    omp:
      bin: "omp"
      # cwd: "~/workspace" # optional; defaults to directory where ghpr is invoked
      # args: ["--model", "sonnet"]
    opencode:
      bin: "opencode"
      # args: ["--model", "anthropic/claude-sonnet-4-5"]
    antigravity:
      bin: "agy"
      # args: ["--mode", "plan"]
    claude:
      bin: "claude"
      # args: ["--model", "sonnet"]

worktrees:
  enabled: true
  root: "~/.local/share/ghpr"  # clones in <root>/repos, extra worktrees in <root>/worktrees
  clone_protocol: "ssh"        # ssh | https
  prune_after: "14d"           # "14d", "12h", integer seconds, or "off"

prompts:
  default: "Review this pull request: {url}"
  presets:
    security: "Perform a security-focused review of {url} ({repo}#{number}: {title})"
```

Supported prompt placeholders: `{url}`, `{number}`, `{repo}`, `{title}`, `{author}`, `{base_ref}`, `{head_ref}`. If `{url}` is omitted, the PR URL is appended automatically.

## Development

The README recordings are generated by [`docs/demo-tui.sh`](docs/demo-tui.sh) and [`docs/demo-enqueue.sh`](docs/demo-enqueue.sh): `asciinema rec -c docs/<name>.sh docs/<name>.cast`, then `agg docs/<name>.cast docs/<name>.gif`.

```sh
uv sync --dev
just check   # ruff check + ruff format --check + pytest
```
