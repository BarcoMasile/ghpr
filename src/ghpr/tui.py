"""Interactive paginated curses TUI and testable paginator state for ghpr."""

from __future__ import annotations

import curses
import math
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from ghpr.config import DEFAULT_CACHE_PATH, SUPPORTED_HARNESSES, AppConfig
from ghpr.errors import FatalError
from ghpr.github import (
    GitHubClient,
    PRPage,
    PullRequest,
    build_search_query,
    save_last_list_cache,
)
from ghpr.views import format_pr_detail_text, format_review_state

PageFetcher = Callable[[str | None], PRPage]


@dataclass
class PaginatorState:
    loaded_pages: list[list[PullRequest]] = field(default_factory=list)
    cursors: list[str | None] = field(default_factory=list)
    has_next: bool = False
    total_count: int = 0
    page_index: int = 0
    cursor_row: int = 0
    selected_urls: dict[str, PullRequest] = field(default_factory=dict)
    detail_open: bool = False
    detail_scroll: int = 0
    status_message: str = ""
    viewer_login: str = ""
    page_size: int = 15
    harness: str = "omp"

    @classmethod
    def from_page(cls, page: PRPage, page_size: int, *, harness: str = "omp") -> PaginatorState:
        return cls(
            loaded_pages=[list(page.items)],
            cursors=[page.end_cursor],
            has_next=page.has_next_page,
            total_count=page.total_count,
            page_index=0,
            cursor_row=0,
            selected_urls={},
            detail_open=False,
            detail_scroll=0,
            status_message="",
            viewer_login=page.viewer_login,
            page_size=max(1, page_size),
            harness=harness,
        )

    def cycle_harness(self) -> str:
        try:
            idx = SUPPORTED_HARNESSES.index(self.harness)
            self.harness = SUPPORTED_HARNESSES[(idx + 1) % len(SUPPORTED_HARNESSES)]
        except ValueError:
            self.harness = SUPPORTED_HARNESSES[0]
        self.status_message = f"Harness: {self.harness}"
        return self.harness

    def current_page(self) -> list[PullRequest]:
        if 0 <= self.page_index < len(self.loaded_pages):
            return self.loaded_pages[self.page_index]
        return []

    def current_pr(self) -> PullRequest | None:
        items = self.current_page()
        if 0 <= self.cursor_row < len(items):
            return items[self.cursor_row]
        return None

    def move(self, delta: int) -> None:
        items = self.current_page()
        if not items:
            self.cursor_row = 0
            return
        self.cursor_row = max(0, min(len(items) - 1, self.cursor_row + delta))

    def toggle_current(self) -> None:
        pr = self.current_pr()
        if pr is None:
            return
        if pr.url in self.selected_urls:
            del self.selected_urls[pr.url]
        else:
            self.selected_urls[pr.url] = pr
        self.status_message = ""

    def toggle_page(self) -> None:
        items = self.current_page()
        if not items:
            return
        all_selected = all(pr.url in self.selected_urls for pr in items)
        if all_selected:
            for pr in items:
                self.selected_urls.pop(pr.url, None)
        else:
            for pr in items:
                if pr.url not in self.selected_urls:
                    self.selected_urls[pr.url] = pr
        self.status_message = ""

    def clear_selection(self) -> None:
        self.selected_urls.clear()
        self.status_message = "Cleared all selections."

    def prefetch_pages(self, fetcher: PageFetcher, count: int) -> int:
        fetched = 0
        while fetched < count and self.has_next:
            after = self.cursors[-1] if self.cursors else None
            next_p = fetcher(after)
            self.has_next = next_p.has_next_page
            self.total_count = next_p.total_count
            if not next_p.items:
                self.has_next = False
                break
            self.loaded_pages.append(list(next_p.items))
            self.cursors.append(next_p.end_cursor)
            fetched += 1
        return fetched

    def next_page(self, fetcher: PageFetcher) -> bool:
        if self.page_index + 1 < len(self.loaded_pages):
            self.page_index += 1
            self.cursor_row = 0
            self.detail_open = False
            self.detail_scroll = 0
            self.status_message = ""
            if self.page_index == len(self.loaded_pages) - 1 and self.has_next:
                self.prefetch_pages(fetcher, 2)
            return True

        if not self.has_next:
            self.status_message = "Already on the last page."
            return False

        if self.prefetch_pages(fetcher, 1) == 0:
            self.status_message = "No more pull requests."
            return False

        self.page_index += 1
        self.cursor_row = 0
        self.detail_open = False
        self.detail_scroll = 0
        self.status_message = ""
        if self.has_next:
            self.prefetch_pages(fetcher, 2)
        return True

    def prev_page(self) -> bool:
        if self.page_index <= 0:
            self.status_message = "Already on the first page."
            return False
        self.page_index -= 1
        self.cursor_row = 0
        self.detail_open = False
        self.detail_scroll = 0
        self.status_message = ""
        return True

    def open_detail(self) -> None:
        if self.current_pr() is not None:
            self.detail_open = True
            self.detail_scroll = 0

    def close_detail(self) -> None:
        self.detail_open = False
        self.detail_scroll = 0

    def scroll_detail(self, delta: int, max_scroll: int | None = None) -> None:
        next_scroll = max(0, self.detail_scroll + delta)
        if max_scroll is not None:
            next_scroll = min(max(0, max_scroll), next_scroll)
        self.detail_scroll = next_scroll

    def refresh(self, fetcher: PageFetcher) -> None:
        first = fetcher(None)
        self.loaded_pages = [list(first.items)]
        self.cursors = [first.end_cursor]
        self.has_next = first.has_next_page
        self.total_count = first.total_count
        self.viewer_login = first.viewer_login or self.viewer_login
        self.page_index = 0
        self.cursor_row = 0
        self.detail_open = False
        self.detail_scroll = 0
        self.status_message = "Refreshed."
        self.prefetch_pages(fetcher, 2)


def _clip(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return "…"
    return text[: width - 1] + "…"


def _init_colors() -> dict[str, int]:
    attrs = {
        "header": curses.A_BOLD,
        "selected": curses.A_BOLD,
        "cursor": curses.A_REVERSE,
        "badge_draft": curses.A_DIM,
        "badge_ok": curses.A_BOLD,
        "badge_fail": curses.A_BOLD,
        "footer": curses.A_DIM,
        "status": curses.A_BOLD,
    }
    if not curses.has_colors():
        return attrs
    try:
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_CYAN, -1)
        curses.init_pair(2, curses.COLOR_GREEN, -1)
        curses.init_pair(3, curses.COLOR_YELLOW, -1)
        curses.init_pair(4, curses.COLOR_RED, -1)
        attrs["header"] = curses.color_pair(1) | curses.A_BOLD
        attrs["selected"] = curses.color_pair(2) | curses.A_BOLD
        attrs["badge_draft"] = curses.color_pair(3)
        attrs["badge_ok"] = curses.color_pair(2)
        attrs["badge_fail"] = curses.color_pair(4)
        attrs["status"] = curses.color_pair(3) | curses.A_BOLD
    except curses.error:
        pass
    return attrs


def _safe_addstr(win: curses.window, y: int, x: int, text: str, attr: int = 0) -> None:
    max_y, max_x = win.getmaxyx()
    if y < 0 or y >= max_y or x < 0 or x >= max_x:
        return
    clipped = _clip(text, max_x - x)
    if not clipped:
        return
    try:
        win.addstr(y, x, clipped, attr)
    except curses.error:
        pass


def _render_list_view(
    stdscr: curses.window,
    state: PaginatorState,
    attrs: dict[str, int],
) -> None:
    stdscr.erase()
    max_y, max_x = stdscr.getmaxyx()

    total_pages = max(1, math.ceil(state.total_count / max(1, state.page_size)))
    user_part = f"user:@{state.viewer_login}" if state.viewer_login else "user:@me"
    header = (
        f" ghpr | {user_part} | {state.harness} | "
        f"Page {state.page_index + 1}/{total_pages} ({state.total_count} PRs) | "
        f"Selected: {len(state.selected_urls)}"
    )
    _safe_addstr(stdscr, 0, 0, header.ljust(max_x), attrs["header"])
    _safe_addstr(stdscr, 1, 0, "─" * max_x, curses.A_DIM)

    items = state.current_page()
    body_top = 2
    footer_height = 2
    body_height = max(1, max_y - body_top - footer_height)

    if not items:
        _safe_addstr(stdscr, body_top, 2, "No pull requests on this page.", curses.A_DIM)
    else:
        scroll_top = 0
        if state.cursor_row >= body_height:
            scroll_top = state.cursor_row - body_height + 1

        start_index = state.page_index * state.page_size + 1
        for row_idx in range(body_height):
            item_idx = scroll_top + row_idx
            if item_idx >= len(items):
                break
            pr = items[item_idx]
            is_cur = item_idx == state.cursor_row
            is_sel = pr.url in state.selected_urls
            marker = "[x]" if is_sel else "[ ]"
            global_num = start_index + item_idx
            repo_ref = f"{pr.repo}#{pr.number}" if pr.repo else f"#{pr.number}"

            badges: list[str] = []
            if pr.is_draft:
                badges.append("DRAFT")
            my_rev = format_review_state(pr.my_review_state)
            if my_rev:
                badges.append(f"YOU:{my_rev}")
            if pr.other_reviews_count > 0:
                badges.append(f"REV:{pr.other_reviews_count}")
            if pr.review_decision:
                badges.append(pr.review_decision)
            if pr.check_state:
                badges.append(f"CI:{pr.check_state}")
            badge_str = f" [{' '.join(badges)}]" if badges else ""
            author_str = f"@{pr.author}"

            prefix = f" {marker} {global_num:>2}. {repo_ref:<28} "
            suffix = f" {author_str:<16}{badge_str}"
            title_width = max(10, max_x - len(prefix) - len(suffix) - 1)
            line = f"{prefix}{_clip(pr.title, title_width):<{title_width}}{suffix}"

            attr = 0
            if is_cur:
                attr = attrs["cursor"]
                line = line.ljust(max_x)
            elif is_sel:
                attr = attrs["selected"]
            _safe_addstr(stdscr, body_top + row_idx, 0, line, attr)

    status_y = max(body_top, max_y - 2)
    footer_y = max(body_top, max_y - 1)
    if state.status_message:
        _safe_addstr(stdscr, status_y, 1, state.status_message, attrs["status"])
    else:
        _safe_addstr(stdscr, status_y, 0, "─" * max_x, curses.A_DIM)

    footer = (
        " j/k: move | Space: toggle | a: page | A: clear | "
        "n/p: page | v: detail | h: harness | r: refresh | Enter/l: launch | q: quit"
    )
    _safe_addstr(stdscr, footer_y, 0, footer, attrs["footer"])
    stdscr.refresh()


def _render_detail_view(
    stdscr: curses.window,
    state: PaginatorState,
    attrs: dict[str, int],
) -> int:
    stdscr.erase()
    max_y, max_x = stdscr.getmaxyx()
    pr = state.current_pr()
    if pr is None:
        state.close_detail()
        return 0

    sel_badge = "[SELECTED]" if pr.url in state.selected_urls else "[not selected]"
    header = (
        f" ghpr detail | {pr.repo}#{pr.number} | {sel_badge} | "
        f"Total selected: {len(state.selected_urls)}"
    )
    _safe_addstr(stdscr, 0, 0, header.ljust(max_x), attrs["header"])
    _safe_addstr(stdscr, 1, 0, "─" * max_x, curses.A_DIM)

    detail_lines = format_pr_detail_text(pr, width=max(40, max_x - 4)).splitlines()
    body_top = 2
    footer_height = 2
    body_height = max(1, max_y - body_top - footer_height)
    max_scroll = max(0, len(detail_lines) - body_height)
    state.detail_scroll = min(state.detail_scroll, max_scroll)

    for row_idx in range(body_height):
        line_idx = state.detail_scroll + row_idx
        if line_idx >= len(detail_lines):
            break
        _safe_addstr(stdscr, body_top + row_idx, 2, detail_lines[line_idx])

    status_y = max(body_top, max_y - 2)
    footer_y = max(body_top, max_y - 1)
    if state.status_message:
        _safe_addstr(stdscr, status_y, 1, state.status_message, attrs["status"])
    else:
        scroll_info = f" Line {state.detail_scroll + 1}/{max(1, len(detail_lines))}"
        _safe_addstr(stdscr, status_y, 0, scroll_info, curses.A_DIM)

    footer = " j/k/↑/↓/PgUp/PgDn: scroll | Space: toggle | Enter/l: launch | v/Esc/q: back"
    _safe_addstr(stdscr, footer_y, 0, footer, attrs["footer"])
    stdscr.refresh()
    return max_scroll


def _tui_loop(
    stdscr: curses.window,
    state: PaginatorState,
    fetcher: PageFetcher,
    auto_refresh_seconds: int | None = None,
) -> list[PullRequest]:
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    stdscr.keypad(True)
    if auto_refresh_seconds is not None and auto_refresh_seconds > 0:
        stdscr.timeout(1000)
    attrs = _init_colors()
    next_refresh_at = (
        time.monotonic() + auto_refresh_seconds
        if auto_refresh_seconds is not None and auto_refresh_seconds > 0
        else None
    )

    while True:
        max_y, _ = stdscr.getmaxyx()
        body_height = max(1, max_y - 4)

        if state.detail_open:
            max_scroll = _render_detail_view(stdscr, state, attrs)
        else:
            max_scroll = 0
            _render_list_view(stdscr, state, attrs)

        key = stdscr.getch()
        if key == -1:
            if (
                next_refresh_at is not None
                and not state.detail_open
                and time.monotonic() >= next_refresh_at
            ):
                try:
                    state.refresh(fetcher)
                    state.status_message = "Auto-refreshed."
                    if state.current_page():
                        save_last_list_cache(state.current_page(), DEFAULT_CACHE_PATH)
                except FatalError as exc:
                    state.status_message = str(exc)
                next_refresh_at = time.monotonic() + auto_refresh_seconds  # type: ignore[operator]
            continue
        if key == curses.KEY_RESIZE:
            continue

        if state.detail_open:
            if key in (ord("j"), curses.KEY_DOWN):
                state.scroll_detail(1, max_scroll)
            elif key in (ord("k"), curses.KEY_UP):
                state.scroll_detail(-1, max_scroll)
            elif key in (curses.KEY_NPAGE, ord("d")):
                state.scroll_detail(max(1, body_height // 2), max_scroll)
            elif key in (curses.KEY_PPAGE, ord("u")):
                state.scroll_detail(-max(1, body_height // 2), max_scroll)
            elif key == ord(" "):
                state.toggle_current()
            elif key in (10, 13, curses.KEY_ENTER, ord("l")):
                if not state.selected_urls:
                    state.status_message = "No PRs selected — press Space to toggle, v to view"
                else:
                    return list(state.selected_urls.values())
            elif key in (ord("v"), ord("q"), 27):
                state.close_detail()
            continue

        if key in (ord("j"), curses.KEY_DOWN):
            state.move(1)
        elif key in (ord("k"), curses.KEY_UP):
            state.move(-1)
        elif key == ord(" "):
            state.toggle_current()
        elif key == ord("a"):
            state.toggle_page()
        elif key == ord("A"):
            state.clear_selection()
        elif key in (ord("n"), curses.KEY_RIGHT, curses.KEY_NPAGE):
            try:
                changed = state.next_page(fetcher)
                if changed:
                    save_last_list_cache(state.current_page(), DEFAULT_CACHE_PATH)
            except FatalError as exc:
                state.status_message = str(exc)
        elif key in (ord("p"), curses.KEY_LEFT, curses.KEY_PPAGE):
            changed = state.prev_page()
            if changed:
                save_last_list_cache(state.current_page(), DEFAULT_CACHE_PATH)
        elif key == ord("v"):
            state.open_detail()
        elif key == ord("h"):
            state.cycle_harness()
        elif key == ord("r"):
            try:
                state.refresh(fetcher)
                if state.current_page():
                    save_last_list_cache(state.current_page(), DEFAULT_CACHE_PATH)
            except FatalError as exc:
                state.status_message = str(exc)
            if auto_refresh_seconds is not None and auto_refresh_seconds > 0:
                next_refresh_at = time.monotonic() + auto_refresh_seconds
        elif key in (10, 13, curses.KEY_ENTER, ord("l")):
            if not state.selected_urls:
                state.status_message = "No PRs selected — press Space to toggle, v to view"
            else:
                return list(state.selected_urls.values())
        elif key in (ord("q"), 27):
            return []


def run_tui(
    client: GitHubClient,
    config: AppConfig,
    prompt_template: str,
) -> list[PullRequest]:
    del prompt_template  # Template is applied during tmux launch.
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise FatalError("Interactive TUI requires a TTY. Use 'ghpr list' or 'ghpr launch'.")

    query = build_search_query(
        config.query,
        config.orgs,
        config.repos,
        config.include_drafts,
    )

    def _fetch(after: str | None) -> PRPage:
        return client.fetch_pr_page(query=query, per_page=config.page_size, after=after)

    first_page = _fetch(None)
    if not first_page.items:
        print(f"No pull requests matched query: {query}")
        return []

    save_last_list_cache(first_page.items, DEFAULT_CACHE_PATH)
    state = PaginatorState.from_page(
        first_page,
        page_size=config.page_size,
        harness=config.harness,
    )
    try:
        state.prefetch_pages(_fetch, 2)
    except FatalError as exc:
        state.status_message = str(exc)
    selected = curses.wrapper(_tui_loop, state, _fetch, config.auto_refresh_seconds)
    config.harness = state.harness
    return selected
