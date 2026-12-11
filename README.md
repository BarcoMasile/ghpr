# ghpr

Interactive GitHub pull request reviewer CLI that fetches PRs awaiting your review, lets you browse/select them in a paginated `curses` TUI (or CLI subcommands), and launches dedicated AI agent windows (`omp`, `opencode`, `antigravity`/`agy`, or `claude`) inside a `GHPRs` `tmux` session.

## Getting Started

1. **Install `ghpr`** (requires Python `>=3.12`, `tmux`, and at least one supported harness: `omp`, `opencode`, `agy`, or `claude`):

   ```sh
   uv tool install git+https://github.com/BarcoMasile/ghpr.git
   # or via Homebrew:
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

### `ghpr config` (`c`) Actions

- `init` (`i`) — Create `~/.config/ghpr/config.yaml` (`-f` / `--force` to overwrite)
- `show` (`s`) — Print effective configuration (token redacted)
- `path` (`p`) — Print resolved config file path
- `edit` (`e`) — Open config file in `$VISUAL` / `$EDITOR`

`path`, `init`, and `edit` work even when the config file contains invalid YAML.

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
| `--cwd DIR` | `-w` | Working directory for spawned harness windows (default: current directory) |
| `--session NAME` | `-s` | Target `tmux` session name (default: `GHPRs`) |
| `--attach` / `--no-attach` | `-a` | Attach/switch to `tmux` session after launch |
| `--enqueue` | `-e` | Open interactive `tmux` window(s) for PR ref(s) or custom prompt without attaching |
| `--output text\|json` | `-o` | Output format (`text` or `json`) |

### Enqueue (`ghpr e` / `ghpr enqueue` / `-e`)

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

prompts:
  default: "Review this pull request: {url}"
  presets:
    security: "Perform a security-focused review of {url} ({repo}#{number}: {title})"
```

Supported prompt placeholders: `{url}`, `{number}`, `{repo}`, `{title}`, `{author}`, `{base_ref}`, `{head_ref}`. If `{url}` is omitted, the PR URL is appended automatically.

## Development

```sh
uv sync --dev
just check   # ruff check + ruff format --check + pytest
```
