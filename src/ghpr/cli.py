"""CLI argument parsing and subcommand dispatch for ghpr."""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import shlex
import subprocess
import sys
import time
from typing import Any

import yaml

from ghpr import __version__
from ghpr.config import (
    DEFAULT_CACHE_PATH,
    DEFAULT_CONFIG_TEMPLATE,
    AppConfig,
    build_app_config,
    load_config,
    resolve_config_path,
)
from ghpr.errors import FatalError, emit_fatal, warn
from ghpr.github import (
    GitHubClient,
    PRPage,
    PullRequest,
    build_search_query,
    parse_pr_ref,
    resolve_github_token,
    save_last_list_cache,
)
from ghpr.launcher import (
    LaunchResult,
    launch_prompt_in_tmux,
    launch_prs_in_tmux,
    list_live_ghpr_cwds,
)
from ghpr.tui import run_tui
from ghpr.views import format_pr_detail_text, format_pr_list_text, pr_to_dict
from ghpr.worktrees import (
    WorktreeAction,
    list_slots,
    load_list_cache,
    prune_repos,
    release_slot,
    remove_targets,
    save_list_cache,
    slot_label,
)

_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

_SUBCOMMANDS = {
    "tui",
    "t",
    "list",
    "ls",
    "l",
    "view",
    "v",
    "launch",
    "review",
    "r",
    "enqueue",
    "e",
    "config",
    "c",
    "worktree",
    "w",
}
_VALUE_FLAGS = {
    "--config",
    "-c",
    "--query",
    "-q",
    "--org",
    "-O",
    "--output",
    "-o",
    "--repo",
    "-r",
    "--per-page",
    "-n",
    "--prompt",
    "-p",
    "--prompt-file",
    "--preset",
    "--harness",
    "-H",
    "--cwd",
    "-w",
    "--session",
    "-s",
}


def _build_common_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("-c", "--config", help="Path to YAML config file (overrides $GHPR_CONFIG).")
    common.add_argument("-q", "--query", help="Override the GitHub search query.")
    common.add_argument(
        "-O",
        "--org",
        dest="orgs",
        action="append",
        help="Filter PRs to a GitHub organization (repeatable).",
    )
    common.add_argument(
        "-r",
        "--repo",
        dest="repos",
        action="append",
        help="Filter PRs to owner/repo (repeatable).",
    )
    common.add_argument(
        "-d",
        "--drafts",
        dest="include_drafts",
        action="store_true",
        help="Include draft pull requests.",
    )
    common.add_argument(
        "--no-drafts",
        dest="include_drafts",
        action="store_false",
        help="Exclude draft pull requests.",
    )
    common.add_argument("-n", "--per-page", type=int, help="Number of pull requests per page.")
    common.add_argument("-p", "--prompt", help="Custom prompt template passed to the harness.")
    common.add_argument("--prompt-file", help="Path to a file containing the prompt template.")
    common.add_argument("--preset", help="Named prompt preset from config 'prompts.presets'.")
    common.add_argument(
        "-H",
        "--harness",
        help="Agent harness to launch: omp, opencode, antigravity (agy), or claude.",
    )
    common.add_argument(
        "-w",
        "--cwd",
        help="Working directory for spawned harness windows (default: current directory).",
    )
    common.add_argument(
        "--worktree",
        dest="worktree",
        action="store_true",
        help="Check out PRs in managed git worktrees (default from config).",
    )
    common.add_argument(
        "--no-worktree",
        dest="worktree",
        action="store_false",
        help="Open PR windows in the working directory instead of a managed checkout.",
    )
    common.add_argument("-s", "--session", help="Target tmux session name (default: GHPRs).")
    common.add_argument(
        "-a",
        "--attach",
        dest="attach",
        action="store_true",
        help="Attach or switch to the tmux session after launching.",
    )
    common.add_argument(
        "--no-attach",
        dest="attach",
        action="store_false",
        help="Do not attach or switch to the tmux session after launching.",
    )
    common.add_argument(
        "-e",
        "--enqueue",
        action="store_true",
        help="Open interactive tmux window(s) for PR ref(s) or a custom prompt without attaching.",
    )
    common.add_argument(
        "-o",
        "--output",
        choices=("text", "json"),
        help="Output format (text or json).",
    )
    return common


def build_parser() -> argparse.ArgumentParser:
    common = _build_common_parser()
    parser = argparse.ArgumentParser(
        prog="ghpr",
        parents=[common],
        description=(
            "Browse paginated GitHub pull requests to review and launch agent harness "
            "sessions in tmux."
        ),
    )
    parser.add_argument("--version", action="version", version=f"ghpr {__version__}")

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    subparsers.add_parser(
        "tui",
        aliases=["t"],
        parents=[common],
        help="Launch the interactive paginated PR selector TUI (default).",
    )

    list_parser = subparsers.add_parser(
        "list",
        aliases=["ls", "l"],
        parents=[common],
        help="Print a paginated list of pull requests.",
    )
    list_parser.add_argument(
        "--page",
        type=int,
        default=1,
        help="1-based page number to fetch (default: 1).",
    )

    view_parser = subparsers.add_parser(
        "view",
        aliases=["v"],
        parents=[common],
        help="Show detailed metadata and description for a pull request.",
    )
    view_parser.add_argument(
        "ref",
        help="PR URL, owner/repo#number, or 1-based index from the last 'ghpr list'.",
    )

    launch_parser = subparsers.add_parser(
        "launch",
        aliases=["review", "r"],
        parents=[common],
        help="Launch review windows in tmux for one or more pull requests.",
    )
    launch_parser.add_argument(
        "refs",
        nargs="*",
        help="One or more PR URLs, owner/repo#number specs, or cached indices.",
    )

    enqueue_parser = subparsers.add_parser(
        "enqueue",
        aliases=["e"],
        parents=[common],
        help="Open interactive tmux window(s) for PR ref(s) or a custom prompt without attaching.",
    )
    enqueue_parser.add_argument(
        "refs",
        nargs="*",
        help="PR ref(s) (URL, owner/repo#number, index) or an inline custom prompt.",
    )

    config_parser = subparsers.add_parser(
        "config",
        aliases=["c"],
        parents=[common],
        help="Manage ghpr YAML configuration.",
    )
    config_sub = config_parser.add_subparsers(dest="config_action", metavar="ACTION")
    init_parser = config_sub.add_parser(
        "init", aliases=["i"], parents=[common], help="Write default config file."
    )
    init_parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Overwrite an existing config file.",
    )
    config_sub.add_parser(
        "show", aliases=["s"], parents=[common], help="Print effective configuration."
    )
    config_sub.add_parser(
        "path", aliases=["p"], parents=[common], help="Print resolved config file path."
    )
    config_sub.add_parser(
        "edit", aliases=["e"], parents=[common], help="Open config file in $VISUAL/$EDITOR."
    )

    wt_parser = subparsers.add_parser(
        "worktree",
        aliases=["w"],
        parents=[common],
        help="Manage git checkouts created by ghpr.",
    )
    wt_sub = wt_parser.add_subparsers(dest="worktree_action", metavar="ACTION")
    wt_sub.add_parser(
        "list",
        aliases=["ls", "l"],
        parents=[common],
        help="List managed checkouts with a reusable index.",
    )
    rm_parser = wt_sub.add_parser(
        "remove", aliases=["rm", "r"], parents=[common], help="Remove managed checkouts."
    )
    rm_parser.add_argument(
        "targets",
        nargs="+",
        help=(
            "Index from 'ghpr worktree list', owner/repo (whole repository), "
            "or a PR ref (URL or owner/repo#number)."
        ),
    )
    rm_parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Remove even with local changes or an open tmux window.",
    )
    prune_parser = wt_sub.add_parser(
        "prune",
        aliases=["p"],
        parents=[common],
        help="Delete repositories not used for a PR review for longer than worktrees.prune_after.",
    )
    prune_parser.add_argument(
        "--dry-run", action="store_true", help="Show what would be removed without deleting."
    )
    prune_parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Prune even with local changes or an open tmux window.",
    )
    release_parser = wt_sub.add_parser(
        "release",
        parents=[common],
        help="Release an extra worktree (run automatically when a harness exits).",
    )
    release_parser.add_argument("path", help="Worktree directory to release.")

    return parser


def _prepare_argv(argv: list[str]) -> list[str]:
    idx = 0
    has_enqueue_flag = False
    while idx < len(argv):
        tok = argv[idx]
        if tok == "--":
            break
        if tok in ("-h", "--help", "--version"):
            return list(argv)
        if tok == "--enqueue" or (
            tok.startswith("-") and not tok.startswith("--") and "e" in tok[1:]
        ):
            has_enqueue_flag = True
        if tok in _VALUE_FLAGS:
            idx += 2
            continue
        if any(tok.startswith(f"{flag}=") for flag in _VALUE_FLAGS if flag.startswith("--")):
            idx += 1
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        if tok in _SUBCOMMANDS:
            return list(argv)
        return ["enqueue" if has_enqueue_flag else "tui", *argv]
    return ["enqueue" if has_enqueue_flag else "tui", *argv]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    prepared = _prepare_argv(raw_argv)
    parser = build_parser()
    ns = parser.parse_args(prepared)
    if not getattr(ns, "output", None):
        ns.output = "text"
    return ns


def _detect_output_format(argv: list[str]) -> str:
    for idx, tok in enumerate(argv):
        if tok in ("--output", "-o") and idx + 1 < len(argv) and argv[idx + 1] == "json":
            return "json"
        if tok == "--output=json":
            return "json"
    return "text"


def _resolve_prompt_template(ns: argparse.Namespace, config: AppConfig) -> str:
    prompt_arg = getattr(ns, "prompt", None)
    prompt_file = getattr(ns, "prompt_file", None)
    preset = getattr(ns, "preset", None)

    provided = sum(x is not None for x in (prompt_arg, prompt_file, preset))
    if provided > 1:
        raise FatalError("Use only one of --prompt, --prompt-file, or --preset.")

    if prompt_arg is not None:
        if not prompt_arg.strip():
            raise FatalError("Prompt template must not be empty.")
        return prompt_arg

    if prompt_file is not None:
        expanded = os.path.expanduser(prompt_file)
        try:
            with open(expanded, encoding="utf-8") as fh:
                content = fh.read()
        except OSError as exc:
            raise FatalError(f"Unable to read prompt file '{expanded}': {exc}") from exc
        if not content.strip():
            raise FatalError(f"Prompt file '{expanded}' is empty.")
        return content

    if preset is not None:
        if preset not in config.prompts:
            available = ", ".join(sorted(config.prompts)) or "(none configured)"
            raise FatalError(f"Unknown prompt preset '{preset}'. Configured presets: {available}.")
        val = config.prompts[preset]
        if not val.strip():
            raise FatalError(f"Prompt preset '{preset}' is empty.")
        return val

    return config.prompt


def _load_effective_config(ns: argparse.Namespace) -> AppConfig:
    config_path = resolve_config_path(getattr(ns, "config", None))
    raw = load_config(config_path)
    return build_app_config(
        raw,
        config_path=config_path,
        query=getattr(ns, "query", None),
        orgs=getattr(ns, "orgs", None),
        repos=getattr(ns, "repos", None),
        include_drafts=getattr(ns, "include_drafts", None),
        page_size=getattr(ns, "per_page", None),
        tmux_session=getattr(ns, "session", None),
        auto_attach=getattr(ns, "attach", None),
        harness=getattr(ns, "harness", None),
        worktrees=getattr(ns, "worktree", None),
    )


def _create_client(config: AppConfig) -> GitHubClient:
    token = resolve_github_token(config)
    return GitHubClient(token)


def _print_launch_results(
    results: list[LaunchResult],
    session_name: str,
    output_format: str,
) -> None:
    if output_format == "json":
        payload = {
            "session": session_name,
            "results": [
                {
                    "url": r.pr_url,
                    "window_id": r.window_id,
                    "window_name": r.window_name,
                    "status": r.status,
                    "harness": r.harness,
                    "cwd": r.cwd,
                }
                for r in results
            ],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    for res in results:
        verb = "Opened" if res.status == "launched" else "Already open"
        suffix = f" ({res.pr_url})" if res.pr_url else ""
        if res.status == "launched" and res.cwd:
            suffix += f" in {res.cwd}"
        print(f"{verb} [{res.harness}]: {session_name}:{res.window_name}{suffix}")


def _handle_tui(ns: argparse.Namespace, config: AppConfig) -> int:
    prompt_template = _resolve_prompt_template(ns, config)
    client = _create_client(config)
    selected = run_tui(client, config, prompt_template)
    if not selected:
        return 0

    cwd = getattr(ns, "cwd", None)
    attach_flag = getattr(ns, "attach", None)
    attach = config.auto_attach if attach_flag is None else attach_flag
    if ns.output == "json" and attach_flag is None:
        attach = False

    results = launch_prs_in_tmux(
        selected,
        config,
        prompt_template=prompt_template,
        cwd=cwd,
        attach=attach,
    )
    _print_launch_results(results, config.tmux_session, ns.output)
    return 0


def _handle_list(ns: argparse.Namespace, config: AppConfig) -> int:
    page_num = int(ns.page)
    if page_num < 1:
        raise FatalError("--page must be >= 1.")

    client = _create_client(config)
    query = build_search_query(
        config.query,
        config.orgs,
        config.repos,
        config.include_drafts,
    )

    cursor: str | None = None
    page: PRPage | None = None
    for current in range(1, page_num + 1):
        page = client.fetch_pr_page(query=query, per_page=config.page_size, after=cursor)
        if current < page_num:
            if not page.has_next_page or not page.end_cursor:
                raise FatalError(
                    f"Requested page {page_num}, but only {current} page(s) are available."
                )
            cursor = page.end_cursor

    assert page is not None
    save_last_list_cache(page.items, DEFAULT_CACHE_PATH)

    if ns.output == "json":
        payload = {
            "query": page.query,
            "viewer": page.viewer_login,
            "page": page_num,
            "per_page": config.page_size,
            "total_count": page.total_count,
            "has_next_page": page.has_next_page,
            "items": [pr_to_dict(pr) for pr in page.items],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(
            format_pr_list_text(
                page.items,
                page_num=page_num,
                total_count=page.total_count,
                page_size=config.page_size,
                start_index=1,
            )
        )
    return 0


def _handle_view(ns: argparse.Namespace, config: AppConfig) -> int:
    owner, repo, number = parse_pr_ref(ns.ref, DEFAULT_CACHE_PATH)
    client = _create_client(config)
    pr = client.fetch_pr_by_ref(owner, repo, number)
    if ns.output == "json":
        print(json.dumps(pr_to_dict(pr), indent=2, ensure_ascii=False))
    else:
        print(format_pr_detail_text(pr))
    return 0


def _handle_enqueue(ns: argparse.Namespace, config: AppConfig) -> int:
    refs = list(getattr(ns, "refs", None) or [])
    prompt_arg = getattr(ns, "prompt", None)
    prompt_file = getattr(ns, "prompt_file", None)
    preset = getattr(ns, "preset", None)
    has_explicit_prompt = any(x is not None for x in (prompt_arg, prompt_file, preset))
    prompt_template = _resolve_prompt_template(ns, config)

    cwd = getattr(ns, "cwd", None)
    attach_flag = getattr(ns, "attach", None)
    attach = False if attach_flag is None else attach_flag

    # Allow `ghpr e "custom prompt..."` when a single positional arg contains spaces.
    if len(refs) == 1 and " " in refs[0] and not has_explicit_prompt:
        res = launch_prompt_in_tmux(refs[0], config, cwd=cwd, attach=attach)
        _print_launch_results([res], config.tmux_session, ns.output)
        return 0

    if not refs:
        if not has_explicit_prompt:
            raise FatalError("enqueue requires at least one PR ref or a custom prompt (-p).")
        res = launch_prompt_in_tmux(prompt_template, config, cwd=cwd, attach=attach)
        _print_launch_results([res], config.tmux_session, ns.output)
        return 0

    client = _create_client(config)
    prs: list[PullRequest] = []
    seen_urls: set[str] = set()
    for ref in refs:
        owner, repo, number = parse_pr_ref(ref, DEFAULT_CACHE_PATH)
        pr = client.fetch_pr_by_ref(owner, repo, number)
        if pr.url not in seen_urls:
            seen_urls.add(pr.url)
            prs.append(pr)

    results = launch_prs_in_tmux(
        prs,
        config,
        prompt_template=prompt_template,
        cwd=cwd,
        attach=attach,
    )
    _print_launch_results(results, config.tmux_session, ns.output)
    return 0


def _handle_launch(ns: argparse.Namespace, config: AppConfig) -> int:
    if getattr(ns, "enqueue", False):
        return _handle_enqueue(ns, config)

    refs = list(getattr(ns, "refs", None) or [])
    if not refs:
        raise FatalError("launch requires at least one PR ref (or use -e/--enqueue with -p).")

    prompt_template = _resolve_prompt_template(ns, config)
    client = _create_client(config)

    prs: list[PullRequest] = []
    seen_urls: set[str] = set()
    for ref in refs:
        owner, repo, number = parse_pr_ref(ref, DEFAULT_CACHE_PATH)
        pr = client.fetch_pr_by_ref(owner, repo, number)
        if pr.url not in seen_urls:
            seen_urls.add(pr.url)
            prs.append(pr)

    cwd = getattr(ns, "cwd", None)
    attach_flag = getattr(ns, "attach", None)
    if ns.output == "json" and attach_flag is None:
        attach = False
    else:
        attach = config.auto_attach if attach_flag is None else attach_flag

    results = launch_prs_in_tmux(
        prs,
        config,
        prompt_template=prompt_template,
        cwd=cwd,
        attach=attach,
    )
    _print_launch_results(results, config.tmux_session, ns.output)
    return 0


def _write_config_template(config_path: str, *, force: bool) -> None:
    expanded = os.path.expanduser(config_path)
    if os.path.exists(expanded) and not force:
        raise FatalError(f"Config file '{expanded}' already exists. Pass --force to overwrite.")
    parent = os.path.dirname(os.path.abspath(expanded))
    try:
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(expanded, "w", encoding="utf-8") as fh:
            fh.write(DEFAULT_CONFIG_TEMPLATE)
    except OSError as exc:
        raise FatalError(f"Unable to write config file '{expanded}': {exc}") from exc


def _resolve_editor_cmd() -> list[str]:
    raw = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
    cmd = shlex.split(raw)
    if not cmd:
        return ["vi"]
    return cmd


def _handle_config(ns: argparse.Namespace) -> int:
    # path/init/edit must work even when the YAML is broken, so only `show` loads it.
    action = getattr(ns, "config_action", None)
    if not action:
        raise FatalError("Missing config action. Use one of: init, show, path, edit.")
    config_path = resolve_config_path(getattr(ns, "config", None))

    if action in ("path", "p"):
        if ns.output == "json":
            print(json.dumps({"path": config_path}, indent=2, ensure_ascii=False))
        else:
            print(config_path)
        return 0

    if action in ("init", "i"):
        _write_config_template(config_path, force=bool(getattr(ns, "force", False)))
        if ns.output == "json":
            print(
                json.dumps(
                    {"path": config_path, "created": True},
                    indent=2,
                    ensure_ascii=False,
                )
            )
        else:
            print(f"Created config: {config_path}")
        return 0

    if action in ("show", "s"):
        config = _load_effective_config(ns)
        data: dict[str, Any] = dataclasses.asdict(config)
        if data.get("github_token"):
            data["github_token"] = "***"
        if ns.output == "json":
            print(json.dumps(data, indent=2, ensure_ascii=False))
        else:
            print(yaml.safe_dump(data, sort_keys=False, allow_unicode=True).rstrip())
        return 0

    if action in ("edit", "e"):
        if not os.path.exists(os.path.expanduser(config_path)):
            _write_config_template(config_path, force=False)
        editor_cmd = _resolve_editor_cmd()
        try:
            proc = subprocess.run([*editor_cmd, os.path.expanduser(config_path)], check=False)
        except OSError as exc:
            raise FatalError(f"Failed to launch editor '{editor_cmd[0]}': {exc}") from exc
        return proc.returncode

    raise FatalError(f"Unknown config action '{action}'.")


def _format_age(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    return f"{int(seconds // 86400)}d ago"


def _format_table(header: list[str], rows: list[list[str]]) -> str:
    widths = [max(len(r[i]) for r in [header, *rows]) for i in range(len(header))]
    return "\n".join(
        "  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip()
        for row in [header, *rows]
    )


def _print_worktree_actions(
    actions: list[WorktreeAction], config: AppConfig, output_format: str, extra: dict[str, Any]
) -> None:
    if output_format == "json":
        payload = {
            **extra,
            "results": [
                {"target": a.target, "status": a.status, "path": a.path, "detail": a.detail}
                for a in actions
            ],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    for a in actions:
        if a.status == "removed":
            detail = f" ({a.detail})" if a.detail else ""
            print(f"Removed {a.target}: {a.path}{detail}")
        elif a.status == "would_remove":
            print(f"Would remove {a.target}: {a.path} ({a.detail})")
        elif a.status == "skipped_in_use":
            print(f"Skipped {a.target}: open in tmux session {config.tmux_session} (use --force)")
        elif a.status == "skipped_dirty":
            where = f" in {a.detail}" if a.detail else ""
            print(f"Skipped {a.target}: local changes{where} (use --force)")
        else:
            print(f"Not found: {a.target}")


def _worktree_list(ns: argparse.Namespace, config: AppConfig) -> int:
    root = config.worktree_root
    slots = list_slots(root)
    busy = list_live_ghpr_cwds(config.tmux_session)
    save_list_cache(root, slots)
    now = time.time()
    if ns.output == "json":
        items = [
            {
                "index": idx,
                "repo": s.repo,
                "slot": slot_label(s.slot),
                "pr": s.pr,
                "in_use": os.path.realpath(s.path) in busy,
                "dirty": s.dirty,
                "broken": s.broken,
                "last_used": s.last_used,
                "path": s.path,
            }
            for idx, s in enumerate(slots, start=1)
        ]
        print(json.dumps({"items": items}, indent=2, ensure_ascii=False))
        return 0
    if not slots:
        print("No ghpr worktrees.")
        return 0
    rows: list[list[str]] = []
    for idx, s in enumerate(slots, start=1):
        flags = [
            label
            for label, on in (
                ("in use", os.path.realpath(s.path) in busy),
                ("dirty", s.dirty),
                ("broken", s.broken),
            )
            if on
        ]
        rows.append(
            [
                str(idx),
                s.repo,
                slot_label(s.slot),
                f"#{s.pr}" if s.pr is not None else "-",
                ", ".join(flags) or "-",
                _format_age(None if s.last_used is None else now - s.last_used),
                s.path,
            ]
        )
    print(_format_table(["#", "REPO", "SLOT", "PR", "STATUS", "LAST USED", "PATH"], rows))
    return 0


def _worktree_remove(ns: argparse.Namespace, config: AppConfig) -> int:
    root = config.worktree_root
    targets: list[tuple[str, int | None]] = []
    missing: list[WorktreeAction] = []
    for raw in ns.targets:
        # Digits are worktree list indices here, never PR list indices.
        if raw.isdigit():
            idx = int(raw)
            cache = load_list_cache(root)
            if not 1 <= idx <= len(cache):
                raise FatalError(f"Worktree index {idx} not found. Run 'ghpr worktree list' first.")
            entry = cache[idx - 1]
            targets.append((entry["repo"], None if entry["slot"] == 1 else entry["slot"]))
        elif _REPO_SLUG_RE.match(raw):
            targets.append((raw, None))
        else:
            owner, name, number = parse_pr_ref(raw, DEFAULT_CACHE_PATH)
            repo = f"{owner}/{name}"
            matches = [s.slot for s in list_slots(root, repo) if s.pr == number]
            if not matches:
                missing.append(WorktreeAction(f"{repo}#{number}", "not_found", ""))
            else:
                slot = min(matches)
                targets.append((repo, None if slot == 1 else slot))
    actions = missing + remove_targets(
        config,
        targets,
        busy_paths=list_live_ghpr_cwds(config.tmux_session),
        force=bool(ns.force),
    )
    _print_worktree_actions(actions, config, ns.output, {})
    return 0 if all(a.status == "removed" for a in actions) else 1


def _worktree_prune(ns: argparse.Namespace, config: AppConfig) -> int:
    if config.prune_after_seconds is None:
        if ns.output == "json":
            print(json.dumps({"disabled": True, "results": []}, indent=2))
        else:
            print("Pruning disabled (worktrees.prune_after: off).")
        return 0
    actions = prune_repos(
        config,
        busy_paths=list_live_ghpr_cwds(config.tmux_session),
        dry_run=bool(ns.dry_run),
        force=bool(ns.force),
    )
    if ns.output != "json" and not actions:
        print(f"Nothing to prune (threshold {config.prune_after}).")
        return 0
    _print_worktree_actions(
        actions,
        config,
        ns.output,
        {"dry_run": bool(ns.dry_run), "prune_after": config.prune_after},
    )
    return 0


def _worktree_release(ns: argparse.Namespace, config: AppConfig) -> int:
    status, info = release_slot(config, ns.path)
    if status == "removed":
        print(f"Released {ns.path}")
        return 0
    if status == "kept_dirty":
        assert info is not None
        warn(
            f"Worktree {ns.path} has local changes; kept for {info.repo}#{info.pr}. "
            "Remove it with 'ghpr worktree remove'."
        )
        return 1
    return 0


def _handle_worktree(ns: argparse.Namespace, config: AppConfig) -> int:
    action = getattr(ns, "worktree_action", None) or "list"
    if action in ("list", "ls", "l"):
        return _worktree_list(ns, config)
    if action in ("remove", "rm", "r"):
        return _worktree_remove(ns, config)
    if action in ("prune", "p"):
        return _worktree_prune(ns, config)
    if action == "release":
        return _worktree_release(ns, config)
    raise FatalError(f"Unknown worktree action '{action}'.")


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    output_format = _detect_output_format(raw_argv)
    try:
        ns = parse_args(raw_argv)
        output_format = ns.output
        cmd = ns.command
        if cmd in ("config", "c"):
            return _handle_config(ns)

        config = _load_effective_config(ns)
        if cmd in ("tui", "t"):
            return _handle_tui(ns, config)
        if cmd in ("list", "ls", "l"):
            return _handle_list(ns, config)
        if cmd in ("view", "v"):
            return _handle_view(ns, config)
        if cmd in ("launch", "review", "r"):
            return _handle_launch(ns, config)
        if cmd in ("enqueue", "e"):
            return _handle_enqueue(ns, config)
        if cmd in ("worktree", "w"):
            return _handle_worktree(ns, config)
        raise FatalError(f"Unknown command '{cmd}'.")
    except FatalError as exc:
        return emit_fatal(str(exc), output_format)
    except KeyboardInterrupt:
        sys.stderr.write("\n")
        return 130
