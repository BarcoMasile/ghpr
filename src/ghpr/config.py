"""Configuration loading, validation, and prompt template rendering for ghpr."""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ghpr.errors import FatalError

if TYPE_CHECKING:
    from ghpr.github import PullRequest

DEFAULT_CONFIG_PATH = "~/.config/ghpr/config.yaml"
DEFAULT_CACHE_PATH = "~/.cache/ghpr/last_list.json"
DEFAULT_TMUX_SESSION = "GHPRs"
DEFAULT_QUERY = "is:pr is:open archived:false review-requested:@me"
DEFAULT_PROMPT = "Review this pull request: {url}"
DEFAULT_PAGE_SIZE = 15
DEFAULT_AUTO_REFRESH = "10m"
DEFAULT_AUTO_REFRESH_SECONDS = 600
DEFAULT_HARNESS = "omp"
SUPPORTED_HARNESSES = ("omp", "opencode", "antigravity", "claude")
HARNESS_ALIASES = {
    "agy": "antigravity",
    "claude-code": "claude",
    "claude_code": "claude",
}
HARNESS_DEFAULT_BINS = {
    "omp": "omp",
    "opencode": "opencode",
    "antigravity": "agy",
    "claude": "claude",
}

DEFAULT_CONFIG_TEMPLATE = """\
# ghpr configuration
# Location: ~/.config/ghpr/config.yaml (override via --config or $GHPR_CONFIG)

# Optional explicit GitHub token (otherwise uses $GHPR_GITHUB_TOKEN, $GH_TOKEN,
# $GITHUB_TOKEN, or `gh auth token`).
# github_token: ""

# GitHub search query used when listing pull requests.
query: "is:pr is:open archived:false review-requested:@me"

# Optional organization and repository filters appended to the query.
# orgs:
#   - my-org
# repos:
#   - my-org/my-repo

# Include draft pull requests when listing (default: false).
include_drafts: false

# Number of pull requests fetched per page.
page_size: 15

# Auto-refresh interval while in interactive TUI mode (e.g. "10m", "30s", "1h", or "off").
auto_refresh: "10m"

# Target tmux session name for launched omp windows.
tmux_session: "GHPRs"

# Automatically attach/switch to the tmux session after launching.
auto_attach: true

# Agent harness to launch in tmux windows: omp, opencode, antigravity (or agy), claude.
harness: "omp"

# Optional override for the active harness binary path/command and extra CLI args.
# harness_bin: "claude"
# harness_cwd: "~/workspace"
# harness_args:
#   - "--model"
#   - "sonnet"

# Optional per-harness defaults (bin, cwd, args).
# harnesses:
#   omp:
#     bin: "omp"
#     args: ["--model", "sonnet"]
#   opencode:
#     bin: "opencode"
#     args: ["--model", "anthropic/claude-sonnet-4-5"]
#   antigravity:
#     bin: "agy"
#     args: ["--mode", "plan"]
#   claude:
#     bin: "claude"
#     args: ["--model", "sonnet"]

# Legacy omp-specific overrides (still supported when harness is "omp").
omp_bin: "omp"
# omp_cwd: "~/workspace"
# omp_args: []

# Default prompt template passed to omp.
# Supported placeholders: {url}, {number}, {repo}, {title}, {author}, {base_ref}, {head_ref}
# If {url} is omitted, the PR URL is automatically appended.
prompt: "Review this pull request: {url}"

# Named prompt presets selectable with --preset <name>.
# prompts:
#   security: "Perform a security-focused review of {url} ({repo}#{number}: {title})"
#   quick: "Summarize risks and test gaps for {url}"
"""

_PLACEHOLDER_RE = re.compile(r"\{(url|number|repo|title|author|base_ref|head_ref)\}")
_DURATION_RE = re.compile(
    r"^(\d+)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)?$"
)


def _import_yaml() -> Any:
    try:
        import yaml  # type: ignore

        return yaml
    except ImportError as exc:
        raise FatalError(
            f"Python module 'PyYAML' (yaml) is not available for {sys.executable}. Install PyYAML."
        ) from exc


def resolve_config_path(cli_config: str | None = None) -> str:
    if cli_config is not None and cli_config.strip():
        raw = cli_config.strip()
    else:
        env_path = os.environ.get("GHPR_CONFIG", "").strip()
        raw = env_path or DEFAULT_CONFIG_PATH
    return os.path.expanduser(raw)


def load_config(config_path: str) -> dict[str, Any]:
    expanded = os.path.expanduser(config_path)
    if not os.path.exists(expanded):
        return {}
    yaml = _import_yaml()
    try:
        with open(expanded, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except OSError as exc:
        raise FatalError(f"Unable to read config file '{expanded}': {exc}") from exc
    except Exception as exc:
        raise FatalError(f"Invalid YAML in '{expanded}': {exc}") from exc

    if data is None:
        return {}
    if not isinstance(data, dict):
        raise FatalError(f"Config file '{expanded}' must contain a YAML mapping.")
    return data


def save_config(config_path: str, config: dict[str, Any]) -> None:
    yaml = _import_yaml()
    expanded = os.path.expanduser(config_path)
    parent = os.path.dirname(os.path.abspath(expanded))
    try:
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(expanded, "w", encoding="utf-8") as fh:
            yaml.safe_dump(config, fh, sort_keys=False, allow_unicode=True)
    except OSError as exc:
        raise FatalError(f"Unable to save config file '{expanded}': {exc}") from exc


def _validate_str(raw: dict[str, Any], key: str, default: str) -> str:
    if key not in raw or raw[key] is None:
        return default
    val = raw[key]
    if not isinstance(val, str):
        raise FatalError(f"Config key '{key}' must be a string.")
    return val


def _validate_optional_str(raw: dict[str, Any], key: str) -> str | None:
    if key not in raw or raw[key] is None:
        return None
    val = raw[key]
    if not isinstance(val, str):
        raise FatalError(f"Config key '{key}' must be a string.")
    stripped = val.strip()
    return stripped or None


def _validate_bool(raw: dict[str, Any], key: str, default: bool) -> bool:
    if key not in raw or raw[key] is None:
        return default
    val = raw[key]
    if not isinstance(val, bool):
        raise FatalError(f"Config key '{key}' must be a boolean.")
    return val


def _validate_positive_int(raw: dict[str, Any], key: str, default: int) -> int:
    if key not in raw or raw[key] is None:
        return default
    val = raw[key]
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise FatalError(f"Config key '{key}' must be a positive integer.")
    return val


def _validate_str_list(raw: dict[str, Any], key: str) -> list[str]:
    if key not in raw or raw[key] is None:
        return []
    val = raw[key]
    if not isinstance(val, list) or not all(isinstance(item, str) for item in val):
        raise FatalError(f"Config key '{key}' must be a list of strings.")
    return [item.strip() for item in val if item.strip()]


def parse_duration_seconds(value: Any, *, key: str = "auto_refresh") -> int | None:
    if isinstance(value, bool):
        raise FatalError(
            f"Config key '{key}' must be a duration string (e.g. '10m', '30s') or integer seconds."
        )
    if isinstance(value, int):
        return value if value > 0 else None
    if not isinstance(value, str):
        raise FatalError(
            f"Config key '{key}' must be a duration string (e.g. '10m', '30s') or integer seconds."
        )

    cleaned = value.strip().lower()
    if cleaned in ("", "0", "off", "false", "none", "disabled"):
        return None

    match = _DURATION_RE.match(cleaned)
    if not match:
        raise FatalError(
            f"Invalid duration '{value}' for config key '{key}'. "
            "Use e.g. '30s', '10m', '1h', or 'off'."
        )
    amount = int(match.group(1))
    unit = match.group(2) or "s"
    if amount <= 0:
        return None
    if unit.startswith("h"):
        return amount * 3600
    if unit.startswith("m"):
        return amount * 60
    return amount


def normalize_harness(value: str) -> str:
    cleaned = value.strip().lower()
    resolved = HARNESS_ALIASES.get(cleaned, cleaned)
    if resolved not in SUPPORTED_HARNESSES:
        supported = ", ".join(SUPPORTED_HARNESSES)
        raise FatalError(f"Unsupported harness '{value}'. Supported harnesses: {supported}.")
    return resolved


def _validate_harnesses_map(raw: dict[str, Any], key: str) -> dict[str, dict[str, Any]]:
    if key not in raw or raw[key] is None:
        return {}
    val = raw[key]
    if not isinstance(val, dict):
        raise FatalError(f"Config key '{key}' must be a mapping of harness names to options.")
    result: dict[str, dict[str, Any]] = {}
    for name, opts in val.items():
        if not isinstance(name, str) or not isinstance(opts, dict):
            raise FatalError(f"Config key '{key}' must map harness names to option mappings.")
        norm_name = normalize_harness(name)
        entry: dict[str, Any] = {}
        if "bin" in opts and opts["bin"] is not None:
            if not isinstance(opts["bin"], str) or not opts["bin"].strip():
                raise FatalError(f"Config '{key}.{name}.bin' must be a non-empty string.")
            entry["bin"] = opts["bin"].strip()
        if "cwd" in opts and opts["cwd"] is not None:
            if not isinstance(opts["cwd"], str):
                raise FatalError(f"Config '{key}.{name}.cwd' must be a string.")
            if opts["cwd"].strip():
                entry["cwd"] = opts["cwd"].strip()
        if "args" in opts and opts["args"] is not None:
            raw_args = opts["args"]
            if not isinstance(raw_args, list) or not all(isinstance(a, str) for a in raw_args):
                raise FatalError(f"Config '{key}.{name}.args' must be a list of strings.")
            entry["args"] = [a.strip() for a in raw_args if a.strip()]
        result[norm_name] = entry
    return result


def _validate_str_map(raw: dict[str, Any], key: str) -> dict[str, str]:
    if key not in raw or raw[key] is None:
        return {}
    val = raw[key]
    if not isinstance(val, dict):
        raise FatalError(f"Config key '{key}' must be a mapping of string keys to string values.")
    out: dict[str, str] = {}
    for k, v in val.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise FatalError(
                f"Config key '{key}' must be a mapping of string keys to string values."
            )
        out[k] = v
    return out


@dataclass
class AppConfig:
    config_path: str
    github_token: str | None = None
    query: str = DEFAULT_QUERY
    orgs: list[str] = field(default_factory=list)
    repos: list[str] = field(default_factory=list)
    include_drafts: bool = False
    page_size: int = DEFAULT_PAGE_SIZE
    auto_refresh: str = DEFAULT_AUTO_REFRESH
    auto_refresh_seconds: int | None = DEFAULT_AUTO_REFRESH_SECONDS
    tmux_session: str = DEFAULT_TMUX_SESSION
    auto_attach: bool = True
    harness: str = DEFAULT_HARNESS
    harness_bin: str | None = None
    harness_cwd: str | None = None
    harness_args: list[str] = field(default_factory=list)
    harnesses: dict[str, dict[str, Any]] = field(default_factory=dict)
    omp_bin: str = "omp"
    omp_cwd: str | None = None
    omp_args: list[str] = field(default_factory=list)
    prompt: str = DEFAULT_PROMPT
    prompts: dict[str, str] = field(default_factory=dict)


def build_app_config(
    raw: dict[str, Any],
    *,
    config_path: str = "",
    query: str | None = None,
    orgs: list[str] | None = None,
    repos: list[str] | None = None,
    include_drafts: bool | None = None,
    page_size: int | None = None,
    tmux_session: str | None = None,
    auto_attach: bool | None = None,
    harness: str | None = None,
    harness_bin: str | None = None,
    omp_cwd: str | None = None,
    prompt: str | None = None,
) -> AppConfig:
    cfg_token = _validate_optional_str(raw, "github_token")
    cfg_query = _validate_str(raw, "query", DEFAULT_QUERY).strip() or DEFAULT_QUERY
    cfg_orgs = _validate_str_list(raw, "orgs")
    cfg_repos = _validate_str_list(raw, "repos")
    cfg_drafts = _validate_bool(raw, "include_drafts", False)
    cfg_page_size = _validate_positive_int(raw, "page_size", DEFAULT_PAGE_SIZE)
    if "auto_refresh" in raw and raw["auto_refresh"] is not None:
        raw_refresh = raw["auto_refresh"]
        cfg_auto_refresh_seconds = parse_duration_seconds(raw_refresh, key="auto_refresh")
        cfg_auto_refresh = str(raw_refresh) if cfg_auto_refresh_seconds else "off"
    else:
        cfg_auto_refresh = DEFAULT_AUTO_REFRESH
        cfg_auto_refresh_seconds = DEFAULT_AUTO_REFRESH_SECONDS
    cfg_session = (
        _validate_str(raw, "tmux_session", DEFAULT_TMUX_SESSION).strip() or DEFAULT_TMUX_SESSION
    )
    cfg_auto_attach = _validate_bool(raw, "auto_attach", True)
    cfg_harness = normalize_harness(_validate_str(raw, "harness", DEFAULT_HARNESS))
    cfg_harness_bin = _validate_optional_str(raw, "harness_bin")
    cfg_harness_cwd = _validate_optional_str(raw, "harness_cwd")
    cfg_harness_args = _validate_str_list(raw, "harness_args")
    cfg_harnesses = _validate_harnesses_map(raw, "harnesses")
    cfg_omp_bin = _validate_str(raw, "omp_bin", "omp").strip() or "omp"
    cfg_omp_cwd = _validate_optional_str(raw, "omp_cwd")
    cfg_omp_args = _validate_str_list(raw, "omp_args")
    cfg_prompt = _validate_str(raw, "prompt", DEFAULT_PROMPT)
    if not cfg_prompt.strip():
        raise FatalError("Config key 'prompt' must not be empty.")
    cfg_prompts = _validate_str_map(raw, "prompts")

    final_page_size = cfg_page_size if page_size is None else page_size
    if final_page_size <= 0:
        raise FatalError("Page size must be a positive integer.")

    final_query = cfg_query if query is None else (query.strip() or DEFAULT_QUERY)
    final_orgs = [*cfg_orgs, *(o.strip() for o in orgs if o.strip())] if orgs else cfg_orgs
    final_repos = [*cfg_repos, *(r.strip() for r in repos if r.strip())] if repos else cfg_repos
    final_drafts = cfg_drafts if include_drafts is None else include_drafts
    final_session = (
        cfg_session if tmux_session is None else (tmux_session.strip() or DEFAULT_TMUX_SESSION)
    )
    final_auto_attach = cfg_auto_attach if auto_attach is None else auto_attach
    final_harness = cfg_harness if harness is None else normalize_harness(harness)
    final_harness_bin = cfg_harness_bin if harness_bin is None else (harness_bin.strip() or None)
    final_cwd = (cfg_harness_cwd or cfg_omp_cwd) if omp_cwd is None else (omp_cwd.strip() or None)
    final_prompt = cfg_prompt if prompt is None else prompt
    if not final_prompt.strip():
        raise FatalError("Prompt template must not be empty.")

    return AppConfig(
        config_path=config_path or resolve_config_path(),
        github_token=cfg_token,
        query=final_query,
        orgs=list(dict.fromkeys(final_orgs)),
        repos=list(dict.fromkeys(final_repos)),
        include_drafts=final_drafts,
        page_size=final_page_size,
        auto_refresh=cfg_auto_refresh,
        auto_refresh_seconds=cfg_auto_refresh_seconds,
        tmux_session=final_session,
        auto_attach=final_auto_attach,
        harness=final_harness,
        harness_bin=final_harness_bin,
        harness_cwd=final_cwd,
        harness_args=cfg_harness_args,
        harnesses=cfg_harnesses,
        omp_bin=cfg_omp_bin,
        omp_cwd=final_cwd,
        omp_args=cfg_omp_args,
        prompt=final_prompt,
        prompts=cfg_prompts,
    )


def resolve_harness_settings(
    config: AppConfig,
    *,
    cwd_override: str | None = None,
) -> tuple[str, str, list[str], str]:
    harness = normalize_harness(config.harness)
    per_harness = config.harnesses.get(harness, {})

    bin_name = (
        config.harness_bin
        or per_harness.get("bin")
        or (config.omp_bin if harness == "omp" and config.omp_bin != "omp" else None)
        or HARNESS_DEFAULT_BINS[harness]
    )

    args = [
        *(per_harness.get("args") or []),
        *config.harness_args,
        *(config.omp_args if harness == "omp" and not config.harness_args else []),
    ]

    cwd = (
        cwd_override
        or config.harness_cwd
        or per_harness.get("cwd")
        or config.omp_cwd
        or os.getcwd()
    )
    return harness, bin_name, args, cwd


def render_prompt(template: str, pr: PullRequest) -> str:
    values = {
        "url": pr.url,
        "number": str(pr.number),
        "repo": pr.repo,
        "title": pr.title,
        "author": pr.author,
        "base_ref": pr.base_ref,
        "head_ref": pr.head_ref,
    }
    has_url = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal has_url
        key = match.group(1)
        if key == "url":
            has_url = True
        return values[key]

    rendered = _PLACEHOLDER_RE.sub(_replace, template)
    if not has_url:
        rendered = f"{rendered.rstrip()}\n\n{pr.url}"
    return rendered
