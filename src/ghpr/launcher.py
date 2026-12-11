"""tmux session and agent harness window launcher for ghpr."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Literal

from ghpr.config import (
    HARNESS_DEFAULT_BINS,
    AppConfig,
    normalize_harness,
    render_prompt,
    resolve_harness_settings,
)
from ghpr.errors import FatalError, warn
from ghpr.github import PullRequest
from ghpr.worktrees import acquire_slot


def _wrapper_script(harness: str, release_cmd: list[str] | None = None) -> str:
    # `cd /` keeps the shell out of the worktree the release command deletes.
    release = (
        f"cd / ; if ! {shlex.join(release_cmd)}; then "
        'printf "\\n[ghpr] Press Enter to close..."; read -r _; fi; '
        if release_cmd
        else ""
    )
    return (
        '"$@" ; rc=$?; '
        f"{release}"
        'if [ "$rc" -ne 0 ]; then '
        f'printf "\\n[ghpr] {harness} exited with status %s. Press Enter to close..." "$rc"; '
        "read -r _; "
        "fi"
    )


@dataclass
class LaunchResult:
    pr_url: str
    window_id: str
    window_name: str
    status: Literal["launched", "already_open"]
    harness: str = "omp"
    cwd: str = ""


def resolve_tmux_bin() -> str:
    tmux_bin = shutil.which("tmux")
    if not tmux_bin:
        raise FatalError(
            "tmux executable not found in PATH. Install tmux to launch PR review windows."
        )
    return tmux_bin


def resolve_harness_bin(harness: str, bin_cfg: str | None = None) -> str:
    norm_harness = normalize_harness(harness)
    raw = (bin_cfg or "").strip() or HARNESS_DEFAULT_BINS[norm_harness]
    candidate = os.path.expanduser(raw)
    if os.path.sep in candidate or (os.path.altsep and os.path.altsep in candidate):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
        raise FatalError(
            f"Configured {norm_harness} binary '{raw}' does not exist or is not executable."
        )

    resolved = shutil.which(candidate)
    if not resolved:
        raise FatalError(
            f"{norm_harness} executable '{candidate}' not found in PATH. "
            f"Install {norm_harness} or configure 'harness.profiles.{norm_harness}.bin'."
        )
    return resolved


def format_window_name(pr: PullRequest, existing_names: set[str]) -> str:
    repo_short = pr.repo.split("/", 1)[1] if "/" in pr.repo else pr.repo
    candidate = f"{repo_short}#{pr.number}"
    if candidate in existing_names:
        return f"{pr.repo}#{pr.number}"
    return candidate


def _tmux_has_session(tmux_bin: str, session_name: str) -> bool:
    proc = subprocess.run(
        [tmux_bin, "has-session", "-t", f"={session_name}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return proc.returncode == 0


def _existing_ghpr_windows(tmux_bin: str, session_name: str) -> dict[str, tuple[str, str, bool]]:
    proc = subprocess.run(
        [
            tmux_bin,
            "list-windows",
            "-t",
            f"={session_name}",
            "-F",
            "#{window_id}\t#{window_name}\t#{@ghpr_url}\t#{pane_dead}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return {}

    windows: dict[str, tuple[str, str, bool]] = {}
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 4:
            continue
        window_id, window_name, ghpr_url, pane_dead = parts
        if ghpr_url:
            windows[ghpr_url] = (window_id, window_name, pane_dead == "1")
    return windows


def _build_harness_shell_cmd(
    harness: str,
    bin_path: str,
    harness_args: list[str],
    cwd: str,
    prompt: str,
    *,
    release_cmd: list[str] | None = None,
) -> list[str]:
    norm = normalize_harness(harness)
    args = [bin_path, *harness_args]
    if norm == "omp":
        if (
            os.path.realpath(cwd) == os.path.realpath(os.path.expanduser("~"))
            and "--allow-home" not in harness_args
        ):
            args.append("--allow-home")
        # "--" stops option parsing so prompts starting with "-" are not read as flags.
        args.extend(["--", prompt])
    elif norm == "opencode":
        args.append(f"--prompt={prompt}")
    elif norm == "antigravity":
        args.append(f"--prompt-interactive={prompt}")
    elif norm == "claude":
        args.extend(["--", prompt])
    return ["sh", "-c", _wrapper_script(norm, release_cmd), f"ghpr-{norm}", *args]


def _list_session_window_names(tmux_bin: str, session_name: str) -> set[str]:
    proc = subprocess.run(
        [tmux_bin, "list-windows", "-t", f"={session_name}", "-F", "#{window_name}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return set()
    return {line.strip() for line in proc.stdout.splitlines() if line.strip()}


def _next_prompt_window_name(existing_names: set[str]) -> str:
    if "prompt" not in existing_names:
        return "prompt"
    idx = 2
    while f"prompt-{idx}" in existing_names:
        idx += 1
    return f"prompt-{idx}"


def _live_ghpr_cwds(tmux_bin: str, session_name: str) -> set[str]:
    proc = subprocess.run(
        [tmux_bin, "list-windows", "-t", f"={session_name}", "-F", "#{@ghpr_cwd}\t#{pane_dead}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return set()
    busy: set[str] = set()
    for line in proc.stdout.splitlines():
        cwd, _, pane_dead = line.partition("\t")
        if cwd and pane_dead != "1":
            busy.add(os.path.realpath(cwd))
    return busy


def list_live_ghpr_cwds(session_name: str) -> set[str]:
    """Realpaths of directories used by live ghpr windows (older windows lack @ghpr_cwd)."""
    tmux_bin = shutil.which("tmux")
    if not tmux_bin or not _tmux_has_session(tmux_bin, session_name):
        return set()
    return _live_ghpr_cwds(tmux_bin, session_name)


def _configure_window(tmux_bin: str, window_id: str, pr_url: str, cwd: str) -> None:
    subprocess.run(
        [tmux_bin, "set-window-option", "-t", window_id, "@ghpr_url", pr_url],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    subprocess.run(
        [tmux_bin, "set-window-option", "-t", window_id, "@ghpr_cwd", cwd],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    subprocess.run(
        [tmux_bin, "set-window-option", "-t", window_id, "automatic-rename", "off"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def _attach_to_session(tmux_bin: str, session_name: str, window_id: str | None) -> None:
    """Focus window_id and attach (outside tmux) or switch client (inside tmux)."""
    if not (sys.stdout.isatty() and sys.stdin.isatty()):
        return
    if window_id:
        subprocess.run(
            [tmux_bin, "select-window", "-t", window_id],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    if os.environ.get("TMUX"):
        cur_proc = subprocess.run(
            [tmux_bin, "display-message", "-p", "#{session_name}"],
            capture_output=True,
            text=True,
            check=False,
        )
        current_session = cur_proc.stdout.strip() if cur_proc.returncode == 0 else ""
        if current_session == session_name:
            return
        switch_proc = subprocess.run(
            [tmux_bin, "switch-client", "-t", f"={session_name}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if switch_proc.returncode != 0:
            raise FatalError(
                f"Failed to switch tmux client to '{session_name}': {switch_proc.stderr.strip()}"
            )
        return
    attach_proc = subprocess.run(
        [tmux_bin, "attach-session", "-t", f"={session_name}"],
        check=False,
    )
    if attach_proc.returncode != 0:
        raise FatalError(
            f"Failed to attach to tmux session '{session_name}' "
            f"(exit code {attach_proc.returncode})."
        )


def launch_prs_in_tmux(
    prs: list[PullRequest],
    config: AppConfig,
    prompt_template: str,
    cwd: str | None,
    attach: bool,
) -> list[LaunchResult]:
    if not prs:
        return []

    harness, bin_cfg, harness_args, effective_cwd = resolve_harness_settings(
        config,
        cwd_override=cwd,
    )
    resolved_cwd = os.path.abspath(os.path.expanduser(effective_cwd))
    if not os.path.isdir(resolved_cwd):
        raise FatalError(f"Working directory '{resolved_cwd}' does not exist.")

    tmux_bin = resolve_tmux_bin()
    harness_bin = resolve_harness_bin(harness, bin_cfg)
    session_name = config.tmux_session

    session_exists = _tmux_has_session(tmux_bin, session_name)
    existing = _existing_ghpr_windows(tmux_bin, session_name) if session_exists else {}
    # All windows count, not only ghpr ones: manual or prompt windows must not share a name.
    existing_names = _list_session_window_names(tmux_bin, session_name) if session_exists else set()
    # An explicit -w wins over managed checkouts.
    use_worktrees = config.worktrees_enabled and cwd is None
    busy = _live_ghpr_cwds(tmux_bin, session_name) if session_exists else set()

    results: list[LaunchResult] = []
    first_window_id: str | None = None

    for pr in prs:
        prev = existing.get(pr.url)
        if prev is not None and not prev[2]:
            win_id, win_name, _ = prev
            results.append(
                LaunchResult(
                    pr_url=pr.url,
                    window_id=win_id,
                    window_name=win_name,
                    status="already_open",
                    harness=harness,
                )
            )
            if first_window_id is None:
                first_window_id = win_id
            continue

        pr_cwd, release_cmd = resolved_cwd, None
        if use_worktrees:
            try:
                outcome = acquire_slot(pr, config, busy)
                pr_cwd = outcome.path
                # Two PRs of the same repo in one launch must get different slots.
                busy.add(os.path.realpath(pr_cwd))
                if outcome.slot >= 2:
                    release_cmd = [
                        sys.executable,
                        "-m",
                        "ghpr",
                        "-c",
                        config.config_path,
                        "worktree",
                        "release",
                        pr_cwd,
                    ]
                if outcome.action == "kept_dirty":
                    warn(f"Worktree {pr_cwd} has local changes; not updated to the new PR head.")
            except FatalError as exc:
                warn(
                    f"Worktree for {pr.repo}#{pr.number} unavailable ({exc}); using {resolved_cwd}."
                )

        rendered_prompt = render_prompt(prompt_template, pr)
        cmd = _build_harness_shell_cmd(
            harness,
            harness_bin,
            harness_args,
            pr_cwd,
            rendered_prompt,
            release_cmd=release_cmd,
        )

        if prev is not None and prev[2]:
            # Reuse the existing dead-pane window via respawn-pane.
            win_id, win_name, _ = prev
            proc = subprocess.run(
                [tmux_bin, "respawn-pane", "-k", "-t", win_id, "-c", pr_cwd, *cmd],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                raise FatalError(
                    f"Failed to respawn tmux window '{win_name}' in session '{session_name}': "
                    f"{proc.stderr.strip()}"
                )
            _configure_window(tmux_bin, win_id, pr.url, pr_cwd)
            existing_names.add(win_name)
            results.append(
                LaunchResult(
                    pr_url=pr.url,
                    window_id=win_id,
                    window_name=win_name,
                    status="launched",
                    harness=harness,
                    cwd=pr_cwd,
                )
            )
            if first_window_id is None:
                first_window_id = win_id
            continue

        win_name = format_window_name(pr, existing_names)
        if not session_exists:
            proc = subprocess.run(
                [
                    tmux_bin,
                    "new-session",
                    "-d",
                    "-P",
                    "-F",
                    "#{window_id}",
                    "-s",
                    session_name,
                    "-n",
                    win_name,
                    "-c",
                    pr_cwd,
                    *cmd,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                raise FatalError(
                    f"Failed to create tmux session '{session_name}': {proc.stderr.strip()}"
                )
            win_id = proc.stdout.strip().splitlines()[0].strip() if proc.stdout.strip() else ""
            session_exists = True
        else:
            proc = subprocess.run(
                [
                    tmux_bin,
                    "new-window",
                    "-d",
                    "-P",
                    "-F",
                    "#{window_id}",
                    "-t",
                    f"={session_name}:",
                    "-n",
                    win_name,
                    "-c",
                    pr_cwd,
                    *cmd,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                raise FatalError(
                    f"Failed to open tmux window '{win_name}' in session '{session_name}': "
                    f"{proc.stderr.strip()}"
                )
            win_id = proc.stdout.strip().splitlines()[0].strip() if proc.stdout.strip() else ""

        _configure_window(tmux_bin, win_id, pr.url, pr_cwd)
        existing_names.add(win_name)
        existing[pr.url] = (win_id, win_name, False)
        results.append(
            LaunchResult(
                pr_url=pr.url,
                window_id=win_id,
                window_name=win_name,
                status="launched",
                harness=harness,
                cwd=pr_cwd,
            )
        )
        if first_window_id is None:
            first_window_id = win_id

    if attach and results:
        _attach_to_session(tmux_bin, session_name, first_window_id)

    return results


def launch_prompt_in_tmux(
    prompt: str,
    config: AppConfig,
    *,
    cwd: str | None = None,
    attach: bool = False,
) -> LaunchResult:
    harness, bin_cfg, harness_args, effective_cwd = resolve_harness_settings(
        config,
        cwd_override=cwd,
    )
    resolved_cwd = os.path.abspath(os.path.expanduser(effective_cwd))
    if not os.path.isdir(resolved_cwd):
        raise FatalError(f"Working directory '{resolved_cwd}' does not exist.")

    tmux_bin = resolve_tmux_bin()
    harness_bin = resolve_harness_bin(harness, bin_cfg)
    session_name = config.tmux_session

    cmd = _build_harness_shell_cmd(
        harness,
        harness_bin,
        harness_args,
        resolved_cwd,
        prompt,
    )

    session_exists = _tmux_has_session(tmux_bin, session_name)
    existing_names = _list_session_window_names(tmux_bin, session_name) if session_exists else set()
    win_name = _next_prompt_window_name(existing_names)

    if not session_exists:
        proc = subprocess.run(
            [
                tmux_bin,
                "new-session",
                "-d",
                "-P",
                "-F",
                "#{window_id}",
                "-s",
                session_name,
                "-n",
                win_name,
                "-c",
                resolved_cwd,
                *cmd,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    else:
        proc = subprocess.run(
            [
                tmux_bin,
                "new-window",
                "-d",
                "-P",
                "-F",
                "#{window_id}",
                "-t",
                f"={session_name}:",
                "-n",
                win_name,
                "-c",
                resolved_cwd,
                *cmd,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    if proc.returncode != 0:
        raise FatalError(
            f"Failed to open tmux window '{win_name}' in session '{session_name}': "
            f"{proc.stderr.strip()}"
        )
    window_id = proc.stdout.strip()

    if attach:
        _attach_to_session(tmux_bin, session_name, window_id)

    return LaunchResult(
        pr_url="",
        window_id=window_id,
        window_name=win_name,
        status="launched",
        harness=harness,
    )
