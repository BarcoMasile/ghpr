"""Tests for PaginatorState and non-TTY TUI guard."""

from __future__ import annotations

import pytest
from conftest import make_page, make_pr

from ghpr.config import AppConfig
from ghpr.errors import FatalError
from ghpr.tui import PaginatorState, run_tui


def test_paginator_cross_page_selection_and_cache():
    p1 = [make_pr(1, repo="acme/a"), make_pr(2, repo="acme/a")]
    p2 = [make_pr(3, repo="acme/b"), make_pr(4, repo="acme/b")]
    page1 = make_page(p1, total_count=4, has_next_page=True, end_cursor="C1")
    page2 = make_page(p2, total_count=4, has_next_page=False, end_cursor="C2")

    fetch_calls: list[str | None] = []

    def fetcher(after: str | None):
        fetch_calls.append(after)
        if after == "C1":
            return page2
        return page1

    state = PaginatorState.from_page(page1, page_size=2)
    assert state.current_pr() == p1[0]

    state.toggle_current()  # select PR #1
    state.move(1)
    assert state.current_pr() == p1[1]

    assert state.next_page(fetcher) is True
    assert fetch_calls == ["C1"]
    assert state.page_index == 1
    assert state.cursor_row == 0
    assert state.current_pr() == p2[0]

    state.toggle_current()  # select PR #3
    assert list(state.selected_urls) == [p1[0].url, p2[0].url]

    # Moving back and forward uses cached pages without hitting fetcher again.
    assert state.prev_page() is True
    assert state.page_index == 0
    assert state.prev_page() is False
    assert state.next_page(fetcher) is True
    assert fetch_calls == ["C1"]

    # Toggle page selects remaining on page 2, then deselects only page 2.
    state.toggle_page()
    assert list(state.selected_urls) == [p1[0].url, p2[0].url, p2[1].url]
    state.toggle_page()
    assert list(state.selected_urls) == [p1[0].url]

    state.clear_selection()
    assert state.selected_urls == {}


def test_paginator_detail_and_refresh():
    p1 = [make_pr(1)]
    p1_refreshed = [make_pr(99)]
    page1 = make_page(p1, total_count=1, has_next_page=False)
    refreshed = make_page(p1_refreshed, total_count=1, has_next_page=False)

    state = PaginatorState.from_page(page1, page_size=15)
    state.open_detail()
    assert state.detail_open is True
    state.scroll_detail(5, max_scroll=3)
    assert state.detail_scroll == 3
    state.scroll_detail(-10, max_scroll=3)
    assert state.detail_scroll == 0
    state.close_detail()
    assert state.detail_open is False

    state.refresh(lambda _: refreshed)
    assert state.current_pr() == p1_refreshed[0]
    assert state.status_message == "Refreshed."


def test_run_tui_requires_tty(monkeypatch):
    monkeypatch.setattr("ghpr.tui.sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("ghpr.tui.sys.stdout.isatty", lambda: False)
    cfg = AppConfig(config_path="/tmp/c.yaml")
    with pytest.raises(FatalError, match="requires a TTY"):
        run_tui(client=None, config=cfg, prompt_template="Review {url}")  # type: ignore[arg-type]
