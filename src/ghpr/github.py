"""GitHub token resolution, GraphQL PR client, query builder, and PR reference cache."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

import requests

from ghpr.config import DEFAULT_CACHE_PATH, AppConfig
from ghpr.errors import FatalError

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"

_PR_FIELDS_FRAGMENT = """
fragment PRFields on PullRequest {
  number
  title
  url
  body
  state
  isDraft
  createdAt
  updatedAt
  additions
  deletions
  changedFiles
  headRefName
  baseRefName
  reviewDecision
  author {
    login
  }
  repository {
    nameWithOwner
  }
  labels(first: 20) {
    nodes {
      name
    }
  }
  reviewRequests(first: 20) {
    nodes {
      requestedReviewer {
        __typename
        ... on User {
          login
        }
        ... on Bot {
          login
        }
        ... on Team {
          slug
          name
        }
      }
    }
  }
  latestReviews(first: 100) {
    nodes {
      author {
        login
      }
      state
    }
  }
  commits(last: 1) {
    nodes {
      commit {
        statusCheckRollup {
          state
        }
      }
    }
  }
}
"""

_SEARCH_PR_QUERY = (
    _PR_FIELDS_FRAGMENT
    + """
query SearchPullRequests($q: String!, $first: Int!, $after: String) {
  viewer {
    login
  }
  search(query: $q, type: ISSUE, first: $first, after: $after) {
    issueCount
    pageInfo {
      hasNextPage
      endCursor
    }
    nodes {
      ... on PullRequest {
        ...PRFields
      }
    }
  }
}
"""
)

_FETCH_PR_QUERY = (
    _PR_FIELDS_FRAGMENT
    + """
query FetchPullRequest($owner: String!, $name: String!, $number: Int!) {
  viewer {
    login
  }
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      ...PRFields
    }
  }
}
"""
)

_PR_URL_RE = re.compile(
    r"^https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/(\d+)(?:[/?#].*)?$"
)
_PR_SLUG_RE = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)#(\d+)$")


@dataclass
class PullRequest:
    number: int
    title: str
    url: str
    body: str
    state: str
    is_draft: bool
    created_at: str
    updated_at: str
    additions: int
    deletions: int
    changed_files: int
    head_ref: str
    base_ref: str
    review_decision: str | None
    author: str
    repo: str
    labels: list[str]
    requested_reviewers: list[str]
    check_state: str | None
    my_review_state: str | None = None
    other_reviews_count: int = 0


@dataclass
class PRPage:
    items: list[PullRequest]
    total_count: int
    has_next_page: bool
    end_cursor: str | None
    viewer_login: str
    query: str


def resolve_github_token(config: AppConfig) -> str:
    for env_var in ("GHPR_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        val = os.environ.get(env_var, "").strip()
        if val:
            return val

    if config.github_token and config.github_token.strip():
        return config.github_token.strip()

    gh_bin = shutil.which("gh")
    if gh_bin:
        try:
            proc = subprocess.run(
                [gh_bin, "auth", "token"],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass

    raise FatalError(
        "No GitHub authentication token found. Run 'gh auth login', export GH_TOKEN or "
        "GITHUB_TOKEN, or set 'github.token' in your ghpr config."
    )


def build_search_query(
    base_query: str,
    orgs: list[str],
    repos: list[str],
    include_drafts: bool,
) -> str:
    tokens = base_query.split()
    lower_tokens = {tok.lower() for tok in tokens}

    if "is:pr" not in lower_tokens and "type:pr" not in lower_tokens:
        tokens.insert(0, "is:pr")
        lower_tokens.add("is:pr")

    for org in orgs:
        clean = org.strip()
        if not clean:
            continue
        term = f"org:{clean}"
        if term.lower() not in lower_tokens:
            tokens.append(term)
            lower_tokens.add(term.lower())

    for repo in repos:
        clean = repo.strip()
        if not clean:
            continue
        term = f"repo:{clean}"
        if term.lower() not in lower_tokens:
            tokens.append(term)
            lower_tokens.add(term.lower())

    draft_qualifiers = {"is:draft", "-is:draft", "draft:true", "draft:false", "-draft:true"}
    if not include_drafts and not lower_tokens & draft_qualifiers:
        tokens.append("-is:draft")

    return " ".join(tokens)


def _parse_pr_node(node: dict[str, Any], *, viewer_login: str = "") -> PullRequest:
    author_obj = node.get("author") or {}
    repo_obj = node.get("repository") or {}
    labels_nodes = (node.get("labels") or {}).get("nodes") or []
    review_req_nodes = (node.get("reviewRequests") or {}).get("nodes") or []
    latest_review_nodes = (node.get("latestReviews") or {}).get("nodes") or []
    commit_nodes = (node.get("commits") or {}).get("nodes") or []

    requested_reviewers: list[str] = []
    for req in review_req_nodes:
        if not req:
            continue
        reviewer = req.get("requestedReviewer") or {}
        login = reviewer.get("login")
        slug = reviewer.get("slug")
        name = reviewer.get("name")
        if login:
            requested_reviewers.append(str(login))
        elif slug:
            requested_reviewers.append(f"team:{slug}")
        elif name:
            requested_reviewers.append(str(name))

    my_review_state: str | None = None
    other_reviews_count = 0
    viewer_lower = viewer_login.lower() if viewer_login else ""
    for rev in latest_review_nodes:
        if not rev:
            continue
        rev_state = rev.get("state")
        if not rev_state or rev_state == "PENDING":
            continue
        rev_author = ((rev.get("author") or {}).get("login") or "").lower()
        if viewer_lower and rev_author == viewer_lower:
            if my_review_state is None:
                my_review_state = str(rev_state)
        else:
            other_reviews_count += 1

    check_state: str | None = None
    if commit_nodes:
        commit_obj = (commit_nodes[0] or {}).get("commit") or {}
        rollup = commit_obj.get("statusCheckRollup") or {}
        raw_state = rollup.get("state")
        if raw_state:
            check_state = str(raw_state)

    return PullRequest(
        number=int(node["number"]),
        title=str(node.get("title") or ""),
        url=str(node.get("url") or ""),
        body=str(node.get("body") or ""),
        state=str(node.get("state") or "OPEN"),
        is_draft=bool(node.get("isDraft", False)),
        created_at=str(node.get("createdAt") or ""),
        updated_at=str(node.get("updatedAt") or ""),
        additions=int(node.get("additions") or 0),
        deletions=int(node.get("deletions") or 0),
        changed_files=int(node.get("changedFiles") or 0),
        head_ref=str(node.get("headRefName") or ""),
        base_ref=str(node.get("baseRefName") or ""),
        review_decision=(
            str(node["reviewDecision"]) if node.get("reviewDecision") is not None else None
        ),
        author=str(author_obj.get("login") or "ghost"),
        repo=str(repo_obj.get("nameWithOwner") or ""),
        labels=[str(lbl["name"]) for lbl in labels_nodes if lbl and lbl.get("name")],
        requested_reviewers=requested_reviewers,
        check_state=check_state,
        my_review_state=my_review_state,
        other_reviews_count=other_reviews_count,
    )


class GitHubClient:
    """Paginated GitHub GraphQL client for pull requests."""

    def __init__(self, token: str, *, api_url: str = GITHUB_GRAPHQL_URL) -> None:
        self.api_url = api_url
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "ghpr/0.1.0",
            }
        )

    def _post_graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self.session.post(
                self.api_url,
                json={"query": query, "variables": variables},
                timeout=20,
            )
            response.raise_for_status()
        except requests.HTTPError as exc:
            resp = exc.response
            status = resp.status_code if resp is not None else None
            if status == 401:
                raise FatalError(
                    "GitHub authentication failed (HTTP 401). "
                    "Refresh your token via 'gh auth login' or update GH_TOKEN / github.token."
                ) from exc
            if status == 403:
                detail = resp.text.strip()[:200] if resp is not None and resp.text else "Forbidden"
                raise FatalError(
                    f"GitHub API denied access or rate-limited request (HTTP 403): {detail}"
                ) from exc
            detail = resp.text.strip()[:200] if resp is not None and resp.text else str(exc)
            raise FatalError(f"GitHub API HTTP error ({status}): {detail}") from exc
        except requests.RequestException as exc:
            raise FatalError(f"GitHub API request failed: {exc}") from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise FatalError(f"Invalid JSON response from GitHub GraphQL API: {exc}") from exc

        if not isinstance(payload, dict):
            raise FatalError("Unexpected non-object JSON payload from GitHub GraphQL API.")

        errors = payload.get("errors")
        if errors:
            messages = [
                str(err.get("message") or err) if isinstance(err, dict) else str(err)
                for err in (errors if isinstance(errors, list) else [errors])
            ]
            raise FatalError(f"GitHub GraphQL error: {'; '.join(messages)}")

        data = payload.get("data")
        if not isinstance(data, dict):
            raise FatalError("GitHub GraphQL response is missing 'data'.")
        return data

    def fetch_pr_page(
        self,
        query: str,
        per_page: int,
        after: str | None = None,
    ) -> PRPage:
        data = self._post_graphql(
            _SEARCH_PR_QUERY,
            {"q": query, "first": per_page, "after": after},
        )
        viewer_login = str((data.get("viewer") or {}).get("login") or "")
        search = data.get("search") or {}
        page_info = search.get("pageInfo") or {}
        nodes = search.get("nodes") or []

        items = [
            _parse_pr_node(node, viewer_login=viewer_login)
            for node in nodes
            if isinstance(node, dict) and node.get("number") is not None
        ]

        return PRPage(
            items=items,
            total_count=int(search.get("issueCount") or len(items)),
            has_next_page=bool(page_info.get("hasNextPage", False)),
            end_cursor=page_info.get("endCursor"),
            viewer_login=viewer_login,
            query=query,
        )

    def fetch_pr_by_ref(self, owner: str, repo: str, number: int) -> PullRequest:
        data = self._post_graphql(
            _FETCH_PR_QUERY,
            {"owner": owner, "name": repo, "number": number},
        )
        viewer_login = str((data.get("viewer") or {}).get("login") or "")
        repo_data = data.get("repository")
        if not isinstance(repo_data, dict):
            raise FatalError(f"Repository '{owner}/{repo}' not found or not accessible.")
        pr_node = repo_data.get("pullRequest")
        if not isinstance(pr_node, dict) or pr_node.get("number") is None:
            raise FatalError(f"Pull request {owner}/{repo}#{number} not found.")
        return _parse_pr_node(pr_node, viewer_login=viewer_login)


def save_last_list_cache(
    prs: list[PullRequest],
    cache_path: str | None = None,
) -> None:
    resolved = os.path.expanduser(cache_path or DEFAULT_CACHE_PATH)
    parent = os.path.dirname(os.path.abspath(resolved))
    entries = [
        {
            "index": idx,
            "repo": pr.repo,
            "number": pr.number,
            "url": pr.url,
            "title": pr.title,
        }
        for idx, pr in enumerate(prs, start=1)
    ]
    try:
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{resolved}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(entries, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_path, resolved)
    except OSError:
        pass


def load_last_list_cache(cache_path: str | None = None) -> list[dict[str, Any]]:
    resolved = os.path.expanduser(cache_path or DEFAULT_CACHE_PATH)
    if not os.path.exists(resolved):
        return []
    try:
        with open(resolved, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise FatalError(f"Unable to read PR cache '{resolved}': {exc}") from exc
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def parse_pr_ref(ref: str, cache_path: str | None = None) -> tuple[str, str, int]:
    cleaned = ref.strip()
    if not cleaned:
        raise FatalError("Pull request reference must not be empty.")

    url_match = _PR_URL_RE.match(cleaned)
    if url_match:
        owner, repo, num_str = url_match.groups()
        return owner, repo, int(num_str)

    slug_match = _PR_SLUG_RE.match(cleaned)
    if slug_match:
        owner, repo, num_str = slug_match.groups()
        return owner, repo, int(num_str)

    if cleaned.isascii() and cleaned.isdigit():
        idx = int(cleaned)
        if idx < 1:
            raise FatalError(f"Pull request index must be >= 1, got '{cleaned}'.")
        cached = load_last_list_cache(cache_path)
        if not cached:
            raise FatalError(
                f"Cannot resolve index '{cleaned}': no cached PR list found. "
                "Run 'ghpr list' first or pass 'owner/repo#number' / PR URL."
            )
        if idx > len(cached):
            raise FatalError(
                f"Pull request index '{idx}' is out of range (last list has {len(cached)} items)."
            )
        entry = cached[idx - 1]
        repo_full = str(entry.get("repo") or "")
        number = entry.get("number")
        owner, _, repo = repo_full.partition("/")
        if (
            owner
            and repo
            and isinstance(number, int)
            and not isinstance(number, bool)
            and number > 0
        ):
            return owner, repo, number
        cached_url_match = _PR_URL_RE.match(str(entry.get("url") or "").strip())
        if cached_url_match:
            owner, repo, num_str = cached_url_match.groups()
            return owner, repo, int(num_str)
        raise FatalError(f"Cached entry #{idx} is malformed. Run 'ghpr list' to refresh it.")

    raise FatalError(
        f"Invalid pull request reference '{ref}'. "
        "Expected a GitHub PR URL, 'owner/repo#number', or a 1-based list index."
    )
