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


def test_next_page_keeps_navigation_when_read_ahead_fails():
    pages = {
        None: make_page([make_pr(1)], total_count=3, has_next_page=True, end_cursor="C1"),
        "C1": make_page([make_pr(2)], total_count=3, has_next_page=True, end_cursor="C2"),
    }

    def fetcher(after):
        if after in pages:
            return pages[after]
        raise FatalError("GitHub API request failed: offline")

    state = PaginatorState.from_page(pages[None], page_size=1)
    assert state.next_page(fetcher) is True
    assert state.page_index == 1
    assert state.current_pr() == make_pr(2)
    assert "offline" in state.status_message


def test_refresh_keeps_first_page_when_read_ahead_fails():
    first = make_page([make_pr(9)], total_count=2, has_next_page=True, end_cursor="C1")

    def fetcher(after):
        if after is None:
            return first
        raise FatalError("GitHub API request failed: offline")

    state = PaginatorState.from_page(make_page([make_pr(1)]), page_size=1)
    state.refresh(fetcher)
    assert state.current_pr() == make_pr(9)
    assert "offline" in state.status_message


def test_prefetch_stops_when_has_next_without_cursor():
    calls: list[str | None] = []
    first = make_page([make_pr(1)], total_count=5, has_next_page=True, end_cursor="C1")
    no_cursor = make_page([make_pr(2)], total_count=5, has_next_page=True, end_cursor=None)

    def fetcher(after):
        calls.append(after)
        return no_cursor

    state = PaginatorState.from_page(first, page_size=1)
    state.prefetch_pages(fetcher, 2)
    assert calls == ["C1"]
    assert len(state.loaded_pages) == 2
    assert state.has_next is False


def test_paginator_cycle_harness():
    state = PaginatorState.from_page(make_page([make_pr(1)]), page_size=15, harness="omp")
    assert state.cycle_harness() == "opencode"
    assert state.cycle_harness() == "antigravity"
    assert state.cycle_harness() == "claude"
    assert state.cycle_harness() == "omp"


def test_paginator_prefetch_initial_3_and_next_2():
    pages = {
        None: make_page([make_pr(1)], total_count=6, has_next_page=True, end_cursor="C1"),
        "C1": make_page([make_pr(2)], total_count=6, has_next_page=True, end_cursor="C2"),
        "C2": make_page([make_pr(3)], total_count=6, has_next_page=True, end_cursor="C3"),
        "C3": make_page([make_pr(4)], total_count=6, has_next_page=True, end_cursor="C4"),
        "C4": make_page([make_pr(5)], total_count=6, has_next_page=True, end_cursor="C5"),
        "C5": make_page([make_pr(6)], total_count=6, has_next_page=False, end_cursor=None),
    }
    calls: list[str | None] = []

    def fetcher(after: str | None):
        calls.append(after)
        return pages[after]

    first = fetcher(None)
    state = PaginatorState.from_page(first, page_size=1)
    state.prefetch_pages(fetcher, 2)
    assert len(state.loaded_pages) == 3
    assert calls == [None, "C1", "C2"]

    # Page 2 is not the last loaded page: no extra fetch.
    assert state.next_page(fetcher) is True
    assert state.page_index == 1
    assert calls == [None, "C1", "C2"]

    # Page 3 is the last loaded page: automatically prefetches next 2 pages (C3, C4).
    assert state.next_page(fetcher) is True
    assert state.page_index == 2
    assert len(state.loaded_pages) == 5
    assert calls == [None, "C1", "C2", "C3", "C4"]


def test_run_tui_requires_tty(monkeypatch):
    monkeypatch.setattr("ghpr.tui.sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("ghpr.tui.sys.stdout.isatty", lambda: False)
    cfg = AppConfig(config_path="/tmp/c.yaml")
    with pytest.raises(FatalError, match="requires a TTY"):
        run_tui(client=None, config=cfg, prompt_template="Review {url}")  # type: ignore[arg-type]
