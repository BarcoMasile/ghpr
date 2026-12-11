"""Tests for GitHub token resolution, query building, GraphQL client, and PR refs."""

from __future__ import annotations

import subprocess
from unittest.mock import MagicMock

import pytest
import requests

from ghpr.config import AppConfig
from ghpr.errors import FatalError
from ghpr.github import (
    GitHubClient,
    build_search_query,
    parse_pr_ref,
    resolve_github_token,
    save_last_list_cache,
)


def test_build_search_query():
    q = build_search_query(
        "is:open review-requested:@me",
        orgs=["acme", "beta"],
        repos=["acme/api"],
        include_drafts=False,
    )
    assert q == ("is:pr is:open review-requested:@me org:acme org:beta repo:acme/api -is:draft")

    q_drafts = build_search_query(
        "type:pr is:open org:acme",
        orgs=["acme"],
        repos=[],
        include_drafts=True,
    )
    assert q_drafts == "type:pr is:open org:acme"

    q_draft_qualifier = build_search_query("is:open draft:true", [], [], include_drafts=False)
    assert q_draft_qualifier == "is:pr is:open draft:true"


def test_resolve_github_token_precedence(monkeypatch):
    monkeypatch.setenv("GHPR_GITHUB_TOKEN", "tok-ghpr")
    monkeypatch.setenv("GH_TOKEN", "tok-gh")
    monkeypatch.setenv("GITHUB_TOKEN", "tok-github")
    cfg = AppConfig(config_path="/tmp/c.yaml", github_token="tok-cfg")
    assert resolve_github_token(cfg) == "tok-ghpr"

    monkeypatch.delenv("GHPR_GITHUB_TOKEN")
    assert resolve_github_token(cfg) == "tok-gh"

    monkeypatch.delenv("GH_TOKEN")
    assert resolve_github_token(cfg) == "tok-github"

    monkeypatch.delenv("GITHUB_TOKEN")
    assert resolve_github_token(cfg) == "tok-cfg"

    cfg_no_tok = AppConfig(config_path="/tmp/c.yaml", github_token=None)
    monkeypatch.setattr("ghpr.github.shutil.which", lambda _: "/usr/bin/gh")
    monkeypatch.setattr(
        "ghpr.github.subprocess.run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout="tok-cli\n", stderr=""),
    )
    assert resolve_github_token(cfg_no_tok) == "tok-cli"

    monkeypatch.setattr(
        "ghpr.github.subprocess.run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 1, stdout="", stderr="nope"),
    )
    with pytest.raises(FatalError, match="No GitHub authentication token"):
        resolve_github_token(cfg_no_tok)


def _mock_response(status_code: int, payload: dict, text: str = "") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.json.return_value = payload
    if status_code >= 400:
        err = requests.HTTPError(response=resp)
        resp.raise_for_status.side_effect = err
    else:
        resp.raise_for_status.return_value = None
    return resp


def test_github_client_fetch_pr_page(monkeypatch):
    client = GitHubClient("tok")
    payload = {
        "data": {
            "viewer": {"login": "marco"},
            "search": {
                "issueCount": 2,
                "pageInfo": {"hasNextPage": True, "endCursor": "CUR1"},
                "nodes": [
                    {
                        "number": 10,
                        "title": "Fix race",
                        "url": "https://github.com/acme/api/pull/10",
                        "body": "Body",
                        "state": "OPEN",
                        "isDraft": False,
                        "createdAt": "2026-01-01T00:00:00Z",
                        "updatedAt": "2026-01-02T00:00:00Z",
                        "additions": 5,
                        "deletions": 1,
                        "changedFiles": 1,
                        "headRefName": "fix",
                        "baseRefName": "main",
                        "reviewDecision": "REVIEW_REQUIRED",
                        "author": {"login": "alice"},
                        "repository": {"nameWithOwner": "acme/api"},
                        "labels": {"nodes": [{"name": "bug"}]},
                        "reviewRequests": {
                            "nodes": [
                                {"requestedReviewer": {"login": "marco"}},
                                {"requestedReviewer": {"slug": "core"}},
                            ]
                        },
                        "latestReviews": {
                            "nodes": [
                                {"author": {"login": "alice"}, "state": "COMMENTED"},
                                {"author": {"login": "Marco"}, "state": "CHANGES_REQUESTED"},
                            ]
                        },
                        "commits": {
                            "nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS"}}}]
                        },
                    }
                ],
            },
        }
    }
    monkeypatch.setattr(client.session, "post", lambda *a, **kw: _mock_response(200, payload))

    page = client.fetch_pr_page("is:pr is:open", per_page=1)
    assert page.viewer_login == "marco"
    assert page.total_count == 2
    assert page.has_next_page is True
    assert page.end_cursor == "CUR1"
    assert len(page.items) == 1
    pr = page.items[0]
    assert pr.repo == "acme/api"
    assert pr.author == "alice"
    assert pr.labels == ["bug"]
    assert pr.requested_reviewers == ["marco", "team:core"]
    assert pr.check_state == "SUCCESS"
    assert pr.my_review_state == "CHANGES_REQUESTED"
    assert pr.other_reviews_count == 1


def test_github_client_errors(monkeypatch):
    client = GitHubClient("tok")

    monkeypatch.setattr(
        client.session, "post", lambda *a, **kw: _mock_response(401, {}, "Bad credentials")
    )
    with pytest.raises(FatalError, match="HTTP 401"):
        client.fetch_pr_page("is:pr", 10)

    monkeypatch.setattr(
        client.session,
        "post",
        lambda *a, **kw: _mock_response(200, {"errors": [{"message": "Bad query"}]}),
    )
    with pytest.raises(FatalError, match="Bad query"):
        client.fetch_pr_page("is:pr", 10)

    for raw_errors in (["rate limited"], "rate limited"):
        monkeypatch.setattr(
            client.session,
            "post",
            lambda *a, _e=raw_errors, **kw: _mock_response(200, {"errors": _e}),
        )
        with pytest.raises(FatalError, match="rate limited"):
            client.fetch_pr_page("is:pr", 10)

    monkeypatch.setattr(
        client.session,
        "post",
        lambda *a, **kw: _mock_response(200, {"data": {"repository": {"pullRequest": None}}}),
    )
    with pytest.raises(FatalError, match="not found"):
        client.fetch_pr_by_ref("acme", "api", 999)

    def _raise_req(*_a, **_kw):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(client.session, "post", _raise_req)
    with pytest.raises(FatalError, match="request failed"):
        client.fetch_pr_page("is:pr", 10)


def test_parse_pr_ref_and_cache(tmp_path):
    cache_path = str(tmp_path / "last_list.json")
    assert parse_pr_ref("https://github.com/acme/api/pull/42/files", cache_path) == (
        "acme",
        "api",
        42,
    )
    assert parse_pr_ref("acme/api#42", cache_path) == ("acme", "api", 42)

    with pytest.raises(FatalError, match="no cached PR list"):
        parse_pr_ref("1", cache_path)

    from conftest import make_pr

    save_last_list_cache([make_pr(11, repo="acme/web")], cache_path)
    assert parse_pr_ref("1", cache_path) == ("acme", "web", 11)

    with pytest.raises(FatalError, match="out of range"):
        parse_pr_ref("2", cache_path)

    with pytest.raises(FatalError, match="Invalid pull request reference"):
        parse_pr_ref("not-a-pr", cache_path)


@pytest.mark.parametrize(
    "entry",
    [
        {"repo": "", "number": None, "url": "1"},
        {"repo": "/api", "number": 5, "url": ""},
        {"repo": "acme/api", "number": True, "url": ""},
    ],
)
def test_parse_pr_ref_malformed_cache_entry(tmp_path, entry):
    import json

    cache_path = tmp_path / "last_list.json"
    cache_path.write_text(json.dumps([entry]), encoding="utf-8")
    with pytest.raises(FatalError, match="malformed"):
        parse_pr_ref("1", str(cache_path))


def test_parse_pr_ref_cache_entry_falls_back_to_url(tmp_path):
    import json

    cache_path = tmp_path / "last_list.json"
    entry = {"repo": "", "number": None, "url": "https://github.com/acme/api/pull/8"}
    cache_path.write_text(json.dumps([entry]), encoding="utf-8")
    assert parse_pr_ref("1", str(cache_path)) == ("acme", "api", 8)
