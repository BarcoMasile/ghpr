"""Tests for CLI argparse routing and subcommand execution."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from conftest import make_page, make_pr

from ghpr.cli import main, parse_args
from ghpr.launcher import LaunchResult
from ghpr.worktrees import SlotInfo, WorktreeAction


def test_parse_args_routing():
    ns_default = parse_args([])
    assert ns_default.command == "tui"

    ns_flags_only = parse_args(["--query", "org:acme", "--per-page", "20"])
    assert ns_flags_only.command == "tui"
    assert ns_flags_only.query == "org:acme"
    assert ns_flags_only.per_page == 20

    ns_prefix_list = parse_args(["--org", "acme", "list", "--page", "2"])
    assert ns_prefix_list.command == "list"
    assert ns_prefix_list.orgs == ["acme"]
    assert ns_prefix_list.page == 2

    ns_view = parse_args(["view", "1"])
    assert ns_view.command == "view"
    assert ns_view.ref == "1"

    ns_launch = parse_args(["launch", "acme/api#1", "acme/api#2", "--no-attach"])
    assert ns_launch.command == "launch"
    assert ns_launch.refs == ["acme/api#1", "acme/api#2"]
    assert ns_launch.attach is False

    assert parse_args(["t", "-q", "org:acme"]).command == "t"
    assert parse_args(["l", "-n", "5"]).command == "l"
    assert parse_args(["v", "1"]).command == "v"
    assert parse_args(["r", "acme/api#1"]).command == "r"
    assert parse_args(["c", "p"]).command == "c"
    assert parse_args(["c", "p"]).config_action == "p"
    ns_short = parse_args(["-c", "/tmp/x.yaml", "-O", "acme", "-o", "json", "-H", "claude", "l"])
    assert ns_short.command == "l"
    assert ns_short.config == "/tmp/x.yaml"
    assert ns_short.orgs == ["acme"]
    assert ns_short.output == "json"
    assert ns_short.harness == "claude"

    ns_e_prompt = parse_args(["e", "-p", "Audit tests"])
    assert ns_e_prompt.command == "e"
    assert ns_e_prompt.prompt == "Audit tests"

    ns_flag_e = parse_args(["-e", "acme/api#4"])
    assert ns_flag_e.command == "enqueue"
    assert ns_flag_e.refs == ["acme/api#4"]

    ns_bundled = parse_args(["-ae", "acme/api#4"])
    assert ns_bundled.command == "enqueue"
    assert ns_bundled.attach is True
    assert ns_bundled.refs == ["acme/api#4"]

    ns_wt_rm = parse_args(["w", "r", "2", "-f"])
    assert (ns_wt_rm.command, ns_wt_rm.worktree_action) == ("w", "r")
    assert ns_wt_rm.targets == ["2"]
    assert ns_wt_rm.force is True
    assert parse_args(["worktree", "ls"]).worktree_action == "ls"
    assert parse_args(["w", "p", "--dry-run"]).dry_run is True


def test_cli_no_worktree_flag_overrides_config(tmp_path, capsys):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text("worktrees:\n  enabled: true\n", encoding="utf-8")
    assert main(["-c", str(cfg_path), "--no-worktree", "config", "show", "-o", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["worktrees_enabled"] is False


def test_cli_worktree_list_and_remove(monkeypatch, tmp_path, capsys):
    root = tmp_path / "root"
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(f"worktrees:\n  root: {root}\n", encoding="utf-8")
    slots = [
        SlotInfo("acme/api", 1, str(root / "repos/acme/api"), 7, 1.0, False, False),
        SlotInfo("acme/api", 2, str(root / "worktrees/acme/api/slot-2"), 9, None, True, False),
    ]
    monkeypatch.setattr("ghpr.cli.list_slots", lambda _root, repo=None: slots)
    monkeypatch.setattr("ghpr.cli.list_live_ghpr_cwds", lambda _session: set())

    assert main(["-c", str(cfg_path), "w", "ls", "-o", "json"]) == 0
    items = json.loads(capsys.readouterr().out)["items"]
    assert [(i["index"], i["slot"], i["pr"], i["dirty"]) for i in items] == [
        (1, "main", 7, False),
        (2, "slot-2", 9, True),
    ]

    assert main(["-c", str(cfg_path), "w", "rm", "9"]) == 2
    assert "Worktree index 9 not found" in capsys.readouterr().err

    seen: list[list] = []

    def fake_remove(config, targets, *, busy_paths, force):
        seen.append(targets)
        return [WorktreeAction(t[0], "not_found", "") for t in targets]

    monkeypatch.setattr("ghpr.cli.remove_targets", fake_remove)
    assert main(["-c", str(cfg_path), "w", "rm", "acme/api"]) == 1
    assert capsys.readouterr().out.strip() == "Not found: acme/api"

    # Index 1 is the main slot (whole repo), index 2 an extra worktree.
    assert main(["-c", str(cfg_path), "w", "rm", "1", "2"]) == 1
    capsys.readouterr()
    assert seen[-1] == [("acme/api", None), ("acme/api", 2)]


def test_cli_config_actions_work_with_broken_yaml(tmp_path, capsys, monkeypatch):
    cfg_path = tmp_path / "broken.yaml"
    cfg_path.write_text("bad: [unclosed\n", encoding="utf-8")

    assert main(["config", "path", "-c", str(cfg_path)]) == 0
    assert capsys.readouterr().out.strip() == str(cfg_path)

    monkeypatch.setenv("VISUAL", "true")
    assert main(["config", "edit", "-c", str(cfg_path)]) == 0

    assert main(["config", "show", "-c", str(cfg_path)]) == 2
    assert "Invalid YAML" in capsys.readouterr().err

    assert main(["config", "init", "--force", "-c", str(cfg_path)]) == 0
    capsys.readouterr()
    assert main(["config", "show", "-c", str(cfg_path), "-o", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["harness"] == "omp"


def test_cli_enqueue_pr_and_custom_prompt_without_attach(monkeypatch, tmp_path, capsys):
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text("tmux:\n  auto_attach: true\n", encoding="utf-8")

    pr_calls: list[tuple[list[str], bool]] = []
    prompt_calls: list[tuple[str, bool]] = []

    class FakeClient:
        def fetch_pr_by_ref(self, owner, repo, number):
            return make_pr(number, repo=f"{owner}/{repo}")

    monkeypatch.setattr("ghpr.cli._create_client", lambda cfg: FakeClient())
    monkeypatch.setattr(
        "ghpr.cli.launch_prs_in_tmux",
        lambda prs, cfg, prompt_template, cwd, attach: (
            pr_calls.append(([p.url for p in prs], attach))
            or [LaunchResult(prs[0].url, "@1", "api#9", "launched", "omp")]
        ),
    )
    monkeypatch.setattr(
        "ghpr.cli.launch_prompt_in_tmux",
        lambda prompt, cfg, cwd, attach: (
            prompt_calls.append((prompt, attach))
            or LaunchResult("", "@2", "prompt", "launched", "omp")
        ),
    )

    assert main(["-c", str(cfg_path), "e", "acme/api#9", "-o", "json"]) == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["results"][0]["window_name"] == "api#9"
    assert pr_calls == [(["https://github.com/acme/api/pull/9"], False)]

    assert main(["-c", str(cfg_path), "enqueue", "Check all unit tests"]) == 0
    out2 = capsys.readouterr().out
    assert "Opened [omp]: GHPRs:prompt" in out2
    assert prompt_calls == [("Check all unit tests", False)]


def test_cli_config_init_path_show(tmp_path, capsys):
    cfg_path = tmp_path / "ghpr.yaml"
    assert main(["config", "init", "--config", str(cfg_path)]) == 0
    assert cfg_path.exists()
    out = capsys.readouterr().out
    assert str(cfg_path) in out

    # Refuses overwrite without --force.
    assert main(["config", "init", "--config", str(cfg_path)]) == 2
    capsys.readouterr()

    assert main(["config", "path", "--config", str(cfg_path)]) == 0
    assert capsys.readouterr().out.strip() == str(cfg_path)

    cfg_path.write_text(
        'github:\n  token: "secret-token"\ntui:\n  page_size: 8\n',
        encoding="utf-8",
    )
    assert main(["config", "show", "--config", str(cfg_path), "--output", "json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["github_token"] == "***"
    assert shown["page_size"] == 8


def test_cli_list_view_and_launch(monkeypatch, tmp_path, capsys):
    cfg_path = tmp_path / "ghpr.yaml"
    cfg_path.write_text(
        'prompts:\n  presets:\n    sec: "Security review {url}"\n',
        encoding="utf-8",
    )
    cache_path = str(tmp_path / "last_list.json")
    monkeypatch.setattr("ghpr.cli.DEFAULT_CACHE_PATH", cache_path)

    pr1 = make_pr(10, repo="acme/api", title="First")
    pr2 = make_pr(20, repo="acme/api", title="Second")
    page1 = make_page([pr1], total_count=2, has_next_page=True, end_cursor="CUR1")
    page2 = make_page([pr2], total_count=2, has_next_page=False, end_cursor="CUR2")

    fake_client = MagicMock()
    fake_client.fetch_pr_page.side_effect = [page1, page2]
    fake_client.fetch_pr_by_ref.return_value = pr2
    monkeypatch.setattr("ghpr.cli._create_client", lambda _cfg: fake_client)

    rc = main(["list", "--config", str(cfg_path), "--page", "2", "--output", "json"])
    assert rc == 0
    list_out = json.loads(capsys.readouterr().out)
    assert list_out["page"] == 2
    assert list_out["items"][0]["number"] == 20

    # Index 1 resolves against the cache written by list --page 2.
    assert main(["view", "1", "--config", str(cfg_path)]) == 0
    view_out = capsys.readouterr().out
    assert "acme/api#20: Second" in view_out

    launch_calls: list[dict] = []

    def fake_launch(prs, config, *, prompt_template, cwd, attach):
        launch_calls.append(
            {
                "prs": prs,
                "prompt_template": prompt_template,
                "attach": attach,
            }
        )
        return [
            LaunchResult(
                pr_url=prs[0].url,
                window_id="@1",
                window_name="api#20",
                status="launched",
            )
        ]

    monkeypatch.setattr("ghpr.cli.launch_prs_in_tmux", fake_launch)
    rc_launch = main(
        [
            "launch",
            "acme/api#20",
            "--config",
            str(cfg_path),
            "--preset",
            "sec",
            "--output",
            "json",
        ]
    )
    assert rc_launch == 0
    launch_out = json.loads(capsys.readouterr().out)
    assert launch_out["results"][0]["status"] == "launched"
    assert launch_calls[0]["prompt_template"] == "Security review {url}"
    assert launch_calls[0]["attach"] is False

    # Mutually exclusive prompt flags return exit code 2.
    assert main(["launch", "acme/api#20", "--prompt", "hi", "--preset", "sec"]) == 2
    capsys.readouterr()
