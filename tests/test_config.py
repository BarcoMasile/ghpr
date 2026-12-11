"""Tests for ghpr YAML configuration and prompt template rendering."""

from __future__ import annotations

import pytest
from conftest import make_pr

from ghpr.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_PAGE_SIZE,
    DEFAULT_PROMPT,
    DEFAULT_QUERY,
    DEFAULT_TMUX_SESSION,
    build_app_config,
    load_config,
    normalize_harness,
    parse_duration_seconds,
    render_prompt,
    resolve_config_path,
    resolve_harness_settings,
    save_config,
)
from ghpr.errors import FatalError


def test_resolve_config_path_precedence(monkeypatch, tmp_path):
    monkeypatch.setenv("GHPR_CONFIG", str(tmp_path / "env.yaml"))
    assert resolve_config_path(str(tmp_path / "cli.yaml")) == str(tmp_path / "cli.yaml")
    assert resolve_config_path(None) == str(tmp_path / "env.yaml")

    monkeypatch.delenv("GHPR_CONFIG", raising=False)
    assert resolve_config_path(None).endswith(DEFAULT_CONFIG_PATH.lstrip("~"))


def test_load_and_save_config(tmp_path):
    cfg_path = tmp_path / "sub" / "config.yaml"
    assert load_config(str(cfg_path)) == {}

    save_config(str(cfg_path), {"page_size": 25, "orgs": ["my-org"]})
    assert load_config(str(cfg_path)) == {"page_size": 25, "orgs": ["my-org"]}

    cfg_path.write_text("", encoding="utf-8")
    assert load_config(str(cfg_path)) == {}

    cfg_path.write_text("- not-a-mapping\n", encoding="utf-8")
    with pytest.raises(FatalError, match="YAML mapping"):
        load_config(str(cfg_path))

    cfg_path.write_text("bad: [unclosed\n", encoding="utf-8")
    with pytest.raises(FatalError, match="Invalid YAML"):
        load_config(str(cfg_path))


def test_build_app_config_defaults_and_overrides():
    cfg = build_app_config(
        {
            "orgs": ["org-a"],
            "repos": ["org-a/r1"],
            "page_size": 10,
            "prompts": {"sec": "Security review {url}"},
        },
        orgs=["org-b", "org-a"],
        page_size=20,
        include_drafts=True,
    )
    assert cfg.query == DEFAULT_QUERY
    assert cfg.orgs == ["org-a", "org-b"]
    assert cfg.repos == ["org-a/r1"]
    assert cfg.page_size == 20
    assert cfg.include_drafts is True
    assert cfg.tmux_session == DEFAULT_TMUX_SESSION
    assert cfg.prompt == DEFAULT_PROMPT
    assert cfg.prompts == {"sec": "Security review {url}"}

    defaults = build_app_config({})
    assert defaults.page_size == DEFAULT_PAGE_SIZE
    assert defaults.auto_refresh == "10m"
    assert defaults.auto_refresh_seconds == 600
    assert defaults.harness == "omp"


def test_normalize_and_resolve_harness_settings(tmp_path):
    assert normalize_harness("agy") == "antigravity"
    assert normalize_harness("claude-code") == "claude"
    assert normalize_harness("OpenCode") == "opencode"

    with pytest.raises(FatalError, match="Unsupported harness"):
        normalize_harness("unknown-agent")

    cfg = build_app_config(
        {
            "harness": "agy",
            "harnesses": {
                "antigravity": {"bin": "/opt/agy", "args": ["--mode", "plan"], "cwd": str(tmp_path)}
            },
            "harness_args": ["--model", "sonnet"],
        }
    )
    h, bin_name, args, cwd = resolve_harness_settings(cfg)
    assert h == "antigravity"
    assert bin_name == "/opt/agy"
    assert args == ["--mode", "plan", "--model", "sonnet"]
    assert cwd == str(tmp_path)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10m", 600),
        ("30s", 30),
        ("2h", 7200),
        ("45", 45),
        (120, 120),
        ("off", None),
        ("0", None),
        (0, None),
    ],
)
def test_parse_duration_seconds(raw, expected):
    assert parse_duration_seconds(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        {"page_size": 0},
        {"page_size": True},
        {"auto_refresh": "not-a-duration"},
        {"auto_refresh": True},
        {"orgs": "not-a-list"},
        {"repos": [123]},
        {"include_drafts": "yes"},
        {"auto_attach": "no"},
        {"prompts": {"sec": 42}},
        {"prompt": "   "},
    ],
)
def test_build_app_config_validation_errors(raw):
    with pytest.raises(FatalError):
        build_app_config(raw)


def test_render_prompt_placeholders_and_literal_braces():
    pr = make_pr(
        42,
        repo="BarcoMasile/ghpr",
        title="Add TUI",
        author="marco",
        head_ref="feat/tui",
        base_ref="main",
    )
    rendered = render_prompt(
        "Review {repo}#{number} ({title}) by @{author} [{head_ref}->{base_ref}] "
        'with JSON {"k": 1} at {url}',
        pr,
    )
    assert rendered == (
        "Review BarcoMasile/ghpr#42 (Add TUI) by @marco [feat/tui->main] "
        'with JSON {"k": 1} at https://github.com/BarcoMasile/ghpr/pull/42'
    )


def test_render_prompt_appends_url_when_missing():
    pr = make_pr(7, repo="acme/web")
    rendered = render_prompt("Focus on error handling and tests.", pr)
    assert rendered == ("Focus on error handling and tests.\n\nhttps://github.com/acme/web/pull/7")
