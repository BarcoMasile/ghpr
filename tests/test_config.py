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
)
from ghpr.errors import FatalError


def test_resolve_config_path_precedence(monkeypatch, tmp_path):
    monkeypatch.setenv("GHPR_CONFIG", str(tmp_path / "env.yaml"))
    assert resolve_config_path(str(tmp_path / "cli.yaml")) == str(tmp_path / "cli.yaml")
    assert resolve_config_path(None) == str(tmp_path / "env.yaml")

    monkeypatch.delenv("GHPR_CONFIG", raising=False)
    assert resolve_config_path(None).endswith(DEFAULT_CONFIG_PATH.lstrip("~"))


def test_load_config(tmp_path):
    cfg_path = tmp_path / "sub" / "config.yaml"
    assert load_config(str(cfg_path)) == {}

    cfg_path.parent.mkdir()
    cfg_path.write_text("tui:\n  page_size: 25\n", encoding="utf-8")
    assert load_config(str(cfg_path)) == {"tui": {"page_size": 25}}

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
            "github": {"orgs": ["org-a"], "repos": ["org-a/r1"]},
            "tui": {"page_size": 10},
            "prompts": {"presets": {"sec": "Security review {url}"}},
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


def test_build_app_config_nested_structure(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = build_app_config(
        {
            "github": {
                "token": "ghp_nested",
                "query": "is:pr is:open",
                "orgs": ["acme"],
                "repos": ["acme/web"],
                "include_drafts": True,
            },
            "tui": {
                "page_size": 25,
                "auto_refresh": "5m",
            },
            "tmux": {
                "session": "WORK",
                "auto_attach": False,
            },
            "harness": {
                "default": "claude",
                "profiles": {
                    "claude": {"bin": "/opt/claude", "args": ["--model", "opus"]},
                },
            },
            "prompts": {
                "default": "Review {url}",
                "presets": {"sec": "Security check {url}"},
            },
        }
    )
    assert cfg.github_token == "ghp_nested"
    assert cfg.query == "is:pr is:open"
    assert cfg.orgs == ["acme"]
    assert cfg.repos == ["acme/web"]
    assert cfg.include_drafts is True
    assert cfg.page_size == 25
    assert cfg.auto_refresh == "5m"
    assert cfg.auto_refresh_seconds == 300
    assert cfg.tmux_session == "WORK"
    assert cfg.auto_attach is False
    assert cfg.prompt == "Review {url}"
    assert cfg.prompts == {"sec": "Security check {url}"}

    h, bin_name, args, cwd = resolve_harness_settings(cfg)
    assert h == "claude"
    assert bin_name == "/opt/claude"
    assert args == ["--model", "opus"]
    assert cwd == str(tmp_path)


@pytest.mark.parametrize("raw_value", ["off", "no", "false"])
def test_unquoted_yaml_off_disables_auto_refresh(tmp_path, raw_value):
    cfg_path = tmp_path / "c.yaml"
    cfg_path.write_text(f"tui:\n  auto_refresh: {raw_value}\n", encoding="utf-8")
    cfg = build_app_config(load_config(str(cfg_path)))
    assert cfg.auto_refresh_seconds is None
    assert cfg.auto_refresh == "off"


def test_empty_harness_profile_is_accepted(tmp_path):
    cfg_path = tmp_path / "c.yaml"
    cfg_path.write_text("harness:\n  profiles:\n    omp:\n    claude:\n", encoding="utf-8")
    cfg = build_app_config(load_config(str(cfg_path)))
    assert cfg.harnesses == {"omp": {}, "claude": {}}


def test_default_config_template_is_valid():
    import yaml

    from ghpr.config import DEFAULT_CONFIG_TEMPLATE

    cfg = build_app_config(yaml.safe_load(DEFAULT_CONFIG_TEMPLATE))
    assert cfg.harness == "omp"
    assert cfg.auto_refresh_seconds == 600


def test_normalize_and_resolve_harness_settings(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert normalize_harness("agy") == "antigravity"
    assert normalize_harness("claude-code") == "claude"
    assert normalize_harness("OpenCode") == "opencode"

    with pytest.raises(FatalError, match="Unsupported harness"):
        normalize_harness("unknown-agent")

    cfg = build_app_config(
        {
            "harness": {
                "default": "agy",
                "profiles": {
                    "antigravity": {
                        "bin": "/opt/agy",
                        "args": ["--mode", "plan"],
                    },
                    "claude": {
                        "bin": "/opt/claude",
                        "cwd": "/srv/work",
                    },
                },
            },
        }
    )
    h, bin_name, args, cwd = resolve_harness_settings(cfg)
    assert h == "antigravity"
    assert bin_name == "/opt/agy"
    assert args == ["--mode", "plan"]
    assert cwd == str(tmp_path)

    cfg.harness = "claude"
    _, _, _, claude_cwd = resolve_harness_settings(cfg)
    assert claude_cwd == "/srv/work"
    _, _, _, override_cwd = resolve_harness_settings(cfg, cwd_override="/custom/dir")
    assert override_cwd == "/custom/dir"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10m", 600),
        ("30s", 30),
        ("2h", 7200),
        ("2d", 172800),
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
        {"github": "not-a-dict"},
        {"tui": {"page_size": 0}},
        {"tui": {"page_size": True}},
        {"tui": {"auto_refresh": "not-a-duration"}},
        {"tui": {"auto_refresh": True}},
        {"github": {"orgs": "not-a-list"}},
        {"github": {"repos": [123]}},
        {"github": {"include_drafts": "yes"}},
        {"tmux": {"auto_attach": "no"}},
        {"prompts": {"presets": {"sec": 42}}},
        {"prompts": {"default": "   "}},
        {"worktrees": {"clone_protocol": "ftp"}},
        {"worktrees": {"prune_after": "soon"}},
    ],
)
def test_build_app_config_validation_errors(raw):
    with pytest.raises(FatalError):
        build_app_config(raw)


def test_build_app_config_worktrees(tmp_path):
    defaults = build_app_config({}, config_path="c")
    assert defaults.worktrees_enabled is True
    assert defaults.clone_protocol == "ssh"
    assert defaults.prune_after_seconds == 1209600

    custom = build_app_config(
        {
            "worktrees": {
                "root": str(tmp_path / "wt"),
                "clone_protocol": " HTTPS ",
                "prune_after": "off",
            }
        },
        config_path="c",
    )
    assert custom.worktree_root == str(tmp_path / "wt")
    assert custom.clone_protocol == "https"
    assert (custom.prune_after, custom.prune_after_seconds) == ("off", None)

    disabled = build_app_config({"worktrees": {"enabled": True}}, config_path="c", worktrees=False)
    assert disabled.worktrees_enabled is False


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
