"""Tests for tmux and omp launcher behavior."""

from __future__ import annotations

import os
import shlex
import subprocess
from types import SimpleNamespace

import pytest
from conftest import make_pr

from ghpr.config import AppConfig
from ghpr.errors import FatalError
from ghpr.launcher import (
    _build_harness_shell_cmd,
    format_window_name,
    launch_prompt_in_tmux,
    launch_prs_in_tmux,
)
from ghpr.worktrees import WorktreeOutcome


def test_format_window_name_disambiguation():
    pr1 = make_pr(42, repo="acme/api")
    pr2 = make_pr(42, repo="beta/api")

    existing: set[str] = set()
    name1 = format_window_name(pr1, existing)
    assert name1 == "api#42"
    existing.add(name1)

    name2 = format_window_name(pr2, existing)
    assert name2 == "beta/api#42"


def test_build_omp_shell_cmd_home_and_multiline_prompt():
    home = os.path.expanduser("~")
    cmd_home = _build_harness_shell_cmd(
        "omp", "/usr/bin/omp", ["--model", "sonnet"], home, "Line1\n'Line2'"
    )
    assert cmd_home[0:2] == ["sh", "-c"]
    assert cmd_home[3] == "ghpr-omp"
    assert cmd_home[4:] == [
        "/usr/bin/omp",
        "--model",
        "sonnet",
        "--allow-home",
        "--",
        "Line1\n'Line2'",
    ]

    cmd_other = _build_harness_shell_cmd("omp", "/usr/bin/omp", [], "/tmp", "Review")
    assert "--allow-home" not in cmd_other


def test_build_harness_shell_cmd_variants():
    opencode_cmd = _build_harness_shell_cmd(
        "opencode", "/usr/bin/opencode", ["--model", "m1"], "/tmp", "Review PR"
    )
    assert opencode_cmd[3] == "ghpr-opencode"
    assert opencode_cmd[4:] == ["/usr/bin/opencode", "--model", "m1", "--prompt=Review PR"]

    agy_cmd = _build_harness_shell_cmd(
        "antigravity", "/usr/bin/agy", ["--mode", "plan"], "/tmp", "Review PR"
    )
    assert agy_cmd[3] == "ghpr-antigravity"
    assert agy_cmd[4:] == [
        "/usr/bin/agy",
        "--mode",
        "plan",
        "--prompt-interactive=Review PR",
    ]

    claude_cmd = _build_harness_shell_cmd(
        "claude", "/usr/bin/claude", ["--model", "opus"], "/tmp", "Review PR"
    )
    assert claude_cmd[3] == "ghpr-claude"
    assert claude_cmd[4:] == ["/usr/bin/claude", "--model", "opus", "--", "Review PR"]


def test_build_harness_shell_cmd_dash_prompt_is_not_a_flag():
    prompt = "- check auth\n- check tests"
    for harness, expected_tail in (
        ("omp", ["--", prompt]),
        ("claude", ["--", prompt]),
        ("opencode", [f"--prompt={prompt}"]),
        ("antigravity", [f"--prompt-interactive={prompt}"]),
    ):
        cmd = _build_harness_shell_cmd(harness, f"/usr/bin/{harness}", [], "/tmp", prompt)
        assert cmd[-len(expected_tail) :] == expected_tail


def test_launch_prompt_in_tmux_opens_window_without_attach(monkeypatch, tmp_path):
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if cmd[1] == "has-session":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[1] == "list-windows":
            return SimpleNamespace(returncode=0, stdout="prompt\n", stderr="")
        if cmd[1] == "new-window":
            return SimpleNamespace(returncode=0, stdout="@9\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("ghpr.launcher.resolve_tmux_bin", lambda: "/usr/bin/tmux")
    monkeypatch.setattr("ghpr.launcher.resolve_harness_bin", lambda h, b=None: f"/usr/bin/{h}")
    monkeypatch.setattr("ghpr.launcher.subprocess.run", fake_run)

    cfg = AppConfig(config_path="c.yaml", harness="claude", tmux_session="GHPRs")
    res = launch_prompt_in_tmux("Audit unit tests", cfg, cwd=str(tmp_path), attach=False)
    assert res.window_id == "@9"
    assert res.window_name == "prompt-2"
    assert res.harness == "claude"
    assert res.pr_url == ""
    assert any(c[1] == "new-window" and "prompt-2" in c for c in calls)
    assert not any(c[1] in ("attach-session", "switch-client") for c in calls)


def test_launch_prs_avoids_names_of_non_ghpr_windows(monkeypatch, tmp_path):
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if cmd[1] == "list-windows" and cmd[-1] == "#{window_name}":
            # A window renamed by hand plus a prompt window, neither has @ghpr_url.
            return SimpleNamespace(returncode=0, stdout="api#7\nprompt\n", stderr="")
        if cmd[1] == "list-windows":
            return SimpleNamespace(
                returncode=0, stdout="@1\tapi#7\t\t0\n@2\tprompt\t\t0\n", stderr=""
            )
        if cmd[1] == "new-window":
            return SimpleNamespace(returncode=0, stdout="@3\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("ghpr.launcher.resolve_tmux_bin", lambda: "/usr/bin/tmux")
    monkeypatch.setattr("ghpr.launcher.resolve_harness_bin", lambda h, b=None: f"/usr/bin/{h}")
    monkeypatch.setattr("ghpr.launcher.subprocess.run", fake_run)

    cfg = AppConfig(config_path="c.yaml", tmux_session="GHPRs")
    pr = make_pr(7, repo="acme/api")
    results = launch_prs_in_tmux([pr], cfg, "Review {url}", cwd=str(tmp_path), attach=False)
    assert results[0].window_name == "acme/api#7"
    assert sum(c[1] == "has-session" for c in calls) == 1


def test_launch_prompt_in_tmux_attach_selects_window_and_reports_failure(monkeypatch, tmp_path):
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if cmd[1] == "has-session":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[1] == "list-windows":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[1] == "new-window":
            return SimpleNamespace(returncode=0, stdout="@7\n", stderr="")
        if cmd[1] == "display-message":
            return SimpleNamespace(returncode=0, stdout="other\n", stderr="")
        if cmd[1] == "switch-client":
            return SimpleNamespace(returncode=1, stdout="", stderr="no client")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("ghpr.launcher.resolve_tmux_bin", lambda: "/usr/bin/tmux")
    monkeypatch.setattr("ghpr.launcher.resolve_harness_bin", lambda h, b=None: f"/usr/bin/{h}")
    monkeypatch.setattr("ghpr.launcher.subprocess.run", fake_run)
    monkeypatch.setattr("ghpr.launcher.sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("ghpr.launcher.sys.stdin.isatty", lambda: True)
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,123,0")

    cfg = AppConfig(config_path="c.yaml", tmux_session="GHPRs")
    with pytest.raises(FatalError, match="Failed to switch tmux client"):
        launch_prompt_in_tmux("Audit", cfg, cwd=str(tmp_path), attach=True)
    assert any(c[1] == "select-window" and "@7" in c for c in calls)


def test_launch_prs_in_tmux_creates_session_skips_open_and_switches(monkeypatch, tmp_path):
    calls: list[list[str]] = []
    has_session_state = {"exists": False}

    monkeypatch.setattr("ghpr.launcher.resolve_tmux_bin", lambda: "/usr/bin/tmux")
    monkeypatch.setattr("ghpr.launcher.resolve_harness_bin", lambda h, b=None: f"/usr/bin/{h}")
    monkeypatch.setattr("ghpr.launcher.sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("ghpr.launcher.sys.stdin.isatty", lambda: True)
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,123,0")

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        sub = cmd[1]
        if sub == "has-session":
            return subprocess.CompletedProcess(cmd, 0 if has_session_state["exists"] else 1)
        if sub == "new-session":
            has_session_state["exists"] = True
            return subprocess.CompletedProcess(cmd, 0, stdout="@1\n", stderr="")
        if sub == "new-window":
            return subprocess.CompletedProcess(cmd, 0, stdout="@2\n", stderr="")
        if sub == "display-message":
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("ghpr.launcher.subprocess.run", fake_run)

    cfg = AppConfig(config_path="/tmp/c.yaml", tmux_session="GHPRs", auto_attach=True)
    pr1 = make_pr(1, repo="acme/api")
    pr2 = make_pr(1, repo="beta/api")

    results = launch_prs_in_tmux(
        [pr1, pr2],
        cfg,
        prompt_template="Review {url}",
        cwd=str(tmp_path),
        attach=True,
    )

    assert [(r.window_id, r.window_name, r.status) for r in results] == [
        ("@1", "api#1", "launched"),
        ("@2", "beta/api#1", "launched"),
    ]
    assert any(c[1] == "new-session" and "-s" in c and "GHPRs" in c for c in calls)
    assert any(c[1] == "new-window" and "=GHPRs:" in c for c in calls)
    assert any(c[1:5] == ["set-window-option", "-t", "@1", "@ghpr_url"] for c in calls)
    assert any(c[1:5] == ["set-window-option", "-t", "@2", "automatic-rename"] for c in calls)
    assert any(c[1] == "select-window" and "@1" in c for c in calls)
    assert any(c[1] == "switch-client" and "=GHPRs" in c for c in calls)


def test_launch_prs_in_tmux_skips_already_open_and_attaches_outside_tmux(monkeypatch, tmp_path):
    calls: list[list[str]] = []

    monkeypatch.setattr("ghpr.launcher.resolve_tmux_bin", lambda: "/usr/bin/tmux")
    monkeypatch.setattr("ghpr.launcher.resolve_harness_bin", lambda h, b=None: f"/usr/bin/{h}")
    monkeypatch.setattr("ghpr.launcher.sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("ghpr.launcher.sys.stdin.isatty", lambda: True)
    monkeypatch.delenv("TMUX", raising=False)

    pr_open = make_pr(5, repo="acme/api")
    pr_dead = make_pr(6, repo="acme/api")

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        sub = cmd[1]
        if sub == "has-session":
            return subprocess.CompletedProcess(cmd, 0)
        if sub == "list-windows":
            out = f"@10\tapi#5\t{pr_open.url}\t0\n@11\tapi#6\t{pr_dead.url}\t1\n"
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("ghpr.launcher.subprocess.run", fake_run)

    cfg = AppConfig(config_path="/tmp/c.yaml", tmux_session="GHPRs", auto_attach=True)
    results = launch_prs_in_tmux(
        [pr_open, pr_dead],
        cfg,
        prompt_template="Review {url}",
        cwd=str(tmp_path),
        attach=True,
    )

    assert [(r.window_id, r.status) for r in results] == [
        ("@10", "already_open"),
        ("@11", "launched"),
    ]
    assert any(c[1] == "respawn-pane" and "@11" in c for c in calls)
    assert any(c[1] == "attach-session" and "=GHPRs" in c for c in calls)


def _patch_new_session_tmux(monkeypatch, list_windows_out: str = "", session_exists=False):
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        sub = cmd[1]
        if sub == "has-session":
            return subprocess.CompletedProcess(cmd, 0 if session_exists else 1)
        if sub == "list-windows" and cmd[-1] == "#{@ghpr_cwd}\t#{pane_dead}":
            return subprocess.CompletedProcess(cmd, 0, stdout=list_windows_out, stderr="")
        if sub in ("new-session", "new-window"):
            return subprocess.CompletedProcess(cmd, 0, stdout="@1\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("ghpr.launcher.resolve_tmux_bin", lambda: "/usr/bin/tmux")
    monkeypatch.setattr("ghpr.launcher.resolve_harness_bin", lambda h, b=None: f"/usr/bin/{h}")
    monkeypatch.setattr("ghpr.launcher.subprocess.run", fake_run)
    return calls


def _script_of(cmd: list[str]) -> str:
    return cmd[cmd.index("sh") + 2]


def test_launch_uses_extra_worktree_and_releases_it(monkeypatch, tmp_path):
    wt = tmp_path / "root" / "worktrees" / "acme" / "api" / "slot-2"
    wt.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    calls = _patch_new_session_tmux(monkeypatch)
    monkeypatch.setattr(
        "ghpr.launcher.acquire_slot", lambda pr, cfg, busy: WorktreeOutcome(str(wt), 2, "created")
    )

    cfg = AppConfig(config_path="c.yaml")
    results = launch_prs_in_tmux([make_pr(1)], cfg, "Review {url}", cwd=None, attach=False)

    new_session = next(c for c in calls if c[1] == "new-session")
    assert new_session[new_session.index("-c") + 1] == str(wt)
    assert results[0].cwd == str(wt)
    assert ["set-window-option", "-t", "@1", "@ghpr_cwd", str(wt)] == next(
        c[1:] for c in calls if "@ghpr_cwd" in c
    )
    script = _script_of(new_session)
    assert "worktree release" in script
    assert shlex.quote(str(wt)) in script


def test_launch_main_slot_has_no_release(monkeypatch, tmp_path):
    clone = tmp_path / "root" / "repos" / "acme" / "api"
    clone.mkdir(parents=True)
    calls = _patch_new_session_tmux(monkeypatch)
    monkeypatch.setattr(
        "ghpr.launcher.acquire_slot",
        lambda pr, cfg, busy: WorktreeOutcome(str(clone), 1, "updated"),
    )

    cfg = AppConfig(config_path="c.yaml")
    launch_prs_in_tmux([make_pr(1)], cfg, "Review {url}", cwd=None, attach=False)
    new_session = next(c for c in calls if c[1] == "new-session")
    assert "worktree release" not in _script_of(new_session)


def test_launch_falls_back_when_worktree_fails(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    calls = _patch_new_session_tmux(monkeypatch)

    def boom(pr, cfg, busy):
        raise FatalError("boom")

    monkeypatch.setattr("ghpr.launcher.acquire_slot", boom)

    cfg = AppConfig(config_path="c.yaml")
    results = launch_prs_in_tmux([make_pr(1)], cfg, "Review {url}", cwd=None, attach=False)
    new_session = next(c for c in calls if c[1] == "new-session")
    assert new_session[new_session.index("-c") + 1] == str(tmp_path)
    assert results[0].status == "launched"
    assert "Worktree for acme/api#1 unavailable" in capsys.readouterr().err


def test_launch_explicit_cwd_skips_worktrees(monkeypatch, tmp_path):
    _patch_new_session_tmux(monkeypatch)

    def unexpected(pr, cfg, busy):
        raise AssertionError("acquire_slot must not run with an explicit cwd")

    monkeypatch.setattr("ghpr.launcher.acquire_slot", unexpected)
    cfg = AppConfig(config_path="c.yaml")
    launch_prs_in_tmux([make_pr(1)], cfg, "Review {url}", cwd=str(tmp_path), attach=False)


def test_launch_busy_set_ignores_dead_panes(monkeypatch, tmp_path):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    _patch_new_session_tmux(
        monkeypatch, list_windows_out=f"{dir_a}\t0\n{dir_b}\t1\n\t0\n", session_exists=True
    )
    seen: list[set[str]] = []

    def fake_acquire(pr, cfg, busy):
        seen.append(set(busy))
        return WorktreeOutcome(str(dir_b), 1, "unchanged")

    monkeypatch.setattr("ghpr.launcher.acquire_slot", fake_acquire)
    cfg = AppConfig(config_path="c.yaml")
    launch_prs_in_tmux([make_pr(1)], cfg, "Review {url}", cwd=None, attach=False)
    assert seen == [{os.path.realpath(dir_a)}]
