"""Pure text and JSON formatting helpers for pull request lists and details."""

from __future__ import annotations

import math
import textwrap
from typing import Any

from ghpr.github import PullRequest


def pr_to_dict(pr: PullRequest) -> dict[str, Any]:
    return {
        "number": pr.number,
        "title": pr.title,
        "url": pr.url,
        "body": pr.body,
        "state": pr.state,
        "is_draft": pr.is_draft,
        "created_at": pr.created_at,
        "updated_at": pr.updated_at,
        "additions": pr.additions,
        "deletions": pr.deletions,
        "changed_files": pr.changed_files,
        "head_ref": pr.head_ref,
        "base_ref": pr.base_ref,
        "review_decision": pr.review_decision,
        "author": pr.author,
        "repo": pr.repo,
        "labels": list(pr.labels),
        "requested_reviewers": list(pr.requested_reviewers),
        "check_state": pr.check_state,
        "my_review_state": pr.my_review_state,
        "other_reviews_count": pr.other_reviews_count,
    }


def format_review_state(state: str | None) -> str | None:
    if not state:
        return None
    mapping = {
        "APPROVED": "APPROVE",
        "CHANGES_REQUESTED": "REQUEST CHANGES",
        "COMMENTED": "COMMENT",
    }
    return mapping.get(state, state)


def _truncate(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return "…"
    return text[: width - 1] + "…"


def format_pr_list_text(
    page_items: list[PullRequest],
    page_num: int,
    total_count: int,
    page_size: int,
    start_index: int = 1,
) -> str:
    total_pages = max(1, math.ceil(total_count / max(1, page_size)))
    lines = [f"Pull Requests (Page {page_num}/{total_pages}, {total_count} total)"]
    if not page_items:
        lines.append("  No pull requests found.")
        return "\n".join(lines)

    for offset, pr in enumerate(page_items):
        idx = start_index + offset
        badges: list[str] = []
        if pr.is_draft:
            badges.append("DRAFT")
        if pr.check_state:
            badges.append(f"CI:{pr.check_state}")
        my_rev = format_review_state(pr.my_review_state)
        if my_rev:
            badges.append(f"YOU:{my_rev}")
        if pr.other_reviews_count > 0:
            badges.append(f"REV:{pr.other_reviews_count}")
        if pr.review_decision:
            badges.append(pr.review_decision)
        badge_str = f" [{' '.join(badges)}]" if badges else ""
        ref = f"{pr.repo}#{pr.number}" if pr.repo else f"#{pr.number}"
        lines.append(f"{idx:>3}. {ref} — {_truncate(pr.title, 72)} (@{pr.author}){badge_str}")
        lines.append(f"     {pr.url}")

    return "\n".join(lines)


def format_pr_detail_text(pr: PullRequest, width: int = 96) -> str:
    wrap_width = max(40, width)
    ref = f"{pr.repo}#{pr.number}" if pr.repo else f"#{pr.number}"
    state_label = f"{pr.state} (DRAFT)" if pr.is_draft else pr.state
    labels_str = ", ".join(pr.labels) if pr.labels else "none"
    reviewers_str = (
        ", ".join(r if r.startswith("team:") else f"@{r}" for r in pr.requested_reviewers)
        if pr.requested_reviewers
        else "none"
    )
    my_review = format_review_state(pr.my_review_state) or "none"
    review_decision = pr.review_decision or "PENDING"
    check_state = pr.check_state or "UNKNOWN"

    lines: list[str] = [
        f"{ref}: {pr.title}",
        "=" * min(wrap_width, max(20, len(f"{ref}: {pr.title}"))),
        f"URL:       {pr.url}",
        f"Repo:      {pr.repo}",
        f"State:     {state_label}",
        f"Author:    @{pr.author}",
        f"Branches:  {pr.head_ref} -> {pr.base_ref}",
        f"Changes:   +{pr.additions} / -{pr.deletions} · {pr.changed_files} files",
        f"Review:    {review_decision}",
        f"My Review: {my_review}",
        f"Others:    {pr.other_reviews_count}",
        f"Checks:    {check_state}",
        f"Labels:    {labels_str}",
        f"Reviewers: {reviewers_str}",
        f"Updated:   {pr.updated_at}",
        "",
        "Description:",
        "-" * 12,
    ]

    body = pr.body.strip()
    if not body:
        lines.append("(no description)")
    else:
        for raw_line in body.splitlines():
            if not raw_line.strip():
                lines.append("")
            else:
                lines.extend(
                    textwrap.wrap(
                        raw_line,
                        width=wrap_width,
                        replace_whitespace=False,
                        drop_whitespace=False,
                    )
                    or [""]
                )

    return "\n".join(lines)
