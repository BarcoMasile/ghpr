"""Shared test fixtures and factories for ghpr tests."""

from __future__ import annotations

from ghpr.github import PRPage, PullRequest


def make_pr(
    number: int = 1,
    *,
    repo: str = "acme/api",
    title: str = "Fix bug",
    author: str = "alice",
    is_draft: bool = False,
    head_ref: str = "feat/fix",
    base_ref: str = "main",
    check_state: str | None = "SUCCESS",
    review_decision: str | None = "REVIEW_REQUIRED",
    body: str = "PR description",
) -> PullRequest:
    return PullRequest(
        number=number,
        title=title,
        url=f"https://github.com/{repo}/pull/{number}",
        body=body,
        state="OPEN",
        is_draft=is_draft,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-02T00:00:00Z",
        additions=12,
        deletions=3,
        changed_files=2,
        head_ref=head_ref,
        base_ref=base_ref,
        review_decision=review_decision,
        author=author,
        repo=repo,
        labels=["bug"],
        requested_reviewers=["bob"],
        check_state=check_state,
    )


def make_page(
    items: list[PullRequest],
    *,
    total_count: int | None = None,
    has_next_page: bool = False,
    end_cursor: str | None = None,
    viewer_login: str = "bob",
    query: str = "is:pr is:open",
) -> PRPage:
    return PRPage(
        items=items,
        total_count=len(items) if total_count is None else total_count,
        has_next_page=has_next_page,
        end_cursor=end_cursor,
        viewer_login=viewer_login,
        query=query,
    )
