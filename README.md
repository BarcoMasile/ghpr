# ghpr

Interactive GitHub pull request reviewer CLI that fetches PRs awaiting your review, lets you browse/select them in a paginated `curses` TUI (or CLI subcommands), and launches dedicated `omp` windows inside a `GHPRs` `tmux` session.

## Requirements

- Python `>=3.12`
- `tmux`
- `omp` (configured via `omp_bin`, default `omp` in `PATH`)
- GitHub authentication via one of:
  - `GHPR_GITHUB_TOKEN`, `GH_TOKEN`, or `GITHUB_TOKEN`
  - `github_token` in `~/.config/ghpr/config.yaml`
  - `gh auth login` (`gh auth token` fallback)

## Installation

With `uv`:

```sh
uv tool install git+https://github.com/BarcoMasile/ghpr.git
```

Or via Homebrew (`BarcoMasile/mrb` tap):

```sh
brew install --HEAD BarcoMasile/mrb/ghpr
```

## Quick Start

Initialize the YAML config (`~/.config/ghpr/config.yaml`):

```sh
ghpr config init
```

Launch the interactive TUI:

```sh
ghpr
```

### TUI Keybindings

| Key | Action |
| --- | ------ |
| `j` / `k` / `↑` / `↓` | Move cursor |
| `Space` | Toggle current PR |
| `a` | Toggle all PRs on current page |
| `A` | Clear all selections |
| `n` / `p` / `←` / `→` / `PgDn` / `PgUp` | Next / previous page |
| `v` | View PR details (`j/k` scroll, `v`/`Esc`/`q` back) |
| `r` | Refresh |
| `Enter` / `l` | Launch `omp` in `tmux` for selected PRs |
| `q` / `Esc` | Quit |

## CLI Subcommands

- `ghpr [flags]` / `ghpr tui` — Interactive paginated TUI (default)
- `ghpr list [--page N] [--per-page N] [--output text|json]` — Print paginated PR list and cache indices
- `ghpr view <ref>` — Show PR details (`URL`, `owner/repo#number`, or 1-based index from last `list`)
- `ghpr launch <ref...>` — Launch `omp` windows in `GHPRs` for one or more PRs
- `ghpr config init|show|path|edit` — Manage `~/.config/ghpr/config.yaml`

## Development

```sh
uv sync --dev
just check   # ruff check + ruff format --check + pytest
```
