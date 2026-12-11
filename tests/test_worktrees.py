"""Tests for managed clones and on-demand git worktrees (real git, no network)."""

from __future__ import annotations

import os
import subprocess

import pytest
from conftest import make_pr

from ghpr.config import AppConfig
from ghpr.errors import FatalError
from ghpr.worktrees import (
    acquire_slot,
    list_slots,
    load_state,
    prune_repos,
    release_slot,
    remove_targets,
)

REPO = "acme/api"


def git(*args: str, cwd: str | os.PathLike[str]) -> str:
    return subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def commit_file(repo, name: str, content: str) -> None:
    (repo / name).write_text(content, encoding="utf-8")
    git("add", name, cwd=repo)
    git("commit", "-q", "-m", f"add {name}", cwd=repo)


@pytest.fixture
def origin(tmp_path, monkeypatch):
    for var in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(var, "Test")
    for var in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(var, "test@example.com")
    repo = tmp_path / "origin"
    repo.mkdir()
    git("init", "-q", "-b", "main", cwd=repo)
    commit_file(repo, "a.txt", "a")
    git("checkout", "-q", "-b", "feat", cwd=repo)
    commit_file(repo, "b.txt", "b")
    git("update-ref", "refs/pull/7/head", "feat", cwd=repo)
    git("checkout", "-q", "main", cwd=repo)
    git("checkout", "-q", "-b", "fix", cwd=repo)
    commit_file(repo, "c.txt", "c")
    git("update-ref", "refs/pull/9/head", "fix", cwd=repo)
    git("checkout", "-q", "main", cwd=repo)
    monkeypatch.setattr("ghpr.worktrees.clone_url", lambda _repo, _proto: str(repo))
    return repo


@pytest.fixture
def cfg(tmp_path):
    return AppConfig(config_path="c", worktree_root=str(tmp_path / "root"))


def real(path) -> str:
    return os.path.realpath(path)


def test_slot_lifecycle(origin, cfg, tmp_path):
    root = tmp_path / "root"
    clone = root / "repos" / "acme" / "api"
    slot2 = root / "worktrees" / "acme" / "api" / "slot-2"
    slot3 = root / "worktrees" / "acme" / "api" / "slot-3"

    first = acquire_slot(make_pr(7), cfg, set())
    assert (first.slot, first.path) == (1, str(clone))
    assert (clone / "b.txt").exists()
    assert load_state(str(root))["repos"][REPO]["slots"]["1"]["pr"] == 7
    assert acquire_slot(make_pr(7), cfg, set()).action == "unchanged"

    # Slot 1 busy: a second PR gets a new worktree.
    second = acquire_slot(make_pr(9), cfg, {real(clone)})
    assert (second.slot, second.path, second.action) == (2, str(slot2), "created")
    assert (slot2 / "c.txt").exists()

    # Rule a: the slot already recorded for the PR wins.
    assert acquire_slot(make_pr(9), cfg, set()).slot == 2
    assert acquire_slot(make_pr(7), cfg, {real(slot2)}).slot == 1

    git("checkout", "-q", "feat", cwd=origin)
    commit_file(origin, "b2.txt", "b2")
    git("update-ref", "refs/pull/7/head", "feat", cwd=origin)
    git("checkout", "-q", "main", cwd=origin)
    updated = acquire_slot(make_pr(7), cfg, set())
    assert (updated.slot, updated.action) == (1, "updated")
    assert (clone / "b2.txt").exists()

    # A dirty slot stays reserved to its recorded PR.
    (clone / "scratch.txt").write_text("wip", encoding="utf-8")
    head_before = git("rev-parse", "HEAD", cwd=clone)
    third = acquire_slot(make_pr(9), cfg, {real(slot2)})
    assert (third.slot, third.path, third.action) == (3, str(slot3), "created")
    kept = acquire_slot(make_pr(7), cfg, set())
    assert (kept.slot, kept.action) == (1, "kept_dirty")
    assert git("rev-parse", "HEAD", cwd=clone) == head_before

    assert release_slot(cfg, str(slot2))[0] == "removed"
    assert not slot2.exists()
    assert str(slot2) not in git("worktree", "list", cwd=clone)
    assert "2" not in load_state(str(root))["repos"][REPO]["slots"]

    assert release_slot(cfg, str(clone))[0] == "kept_main"

    (slot3 / "wip.txt").write_text("wip", encoding="utf-8")
    assert release_slot(cfg, str(slot3))[0] == "kept_dirty"
    assert slot3.exists()

    slots = list_slots(str(root))
    assert [(s.repo, s.slot, s.dirty) for s in slots] == [(REPO, 1, True), (REPO, 3, True)]

    assert remove_targets(cfg, [(REPO, 3)], busy_paths=set(), force=False)[0].status == (
        "skipped_dirty"
    )
    assert remove_targets(cfg, [(REPO, 3)], busy_paths=set(), force=True)[0].status == "removed"
    assert not slot3.exists()

    in_use = remove_targets(cfg, [(REPO, None)], busy_paths={real(clone)}, force=False)
    assert in_use[0].status == "skipped_in_use"
    assert remove_targets(cfg, [(REPO, None)], busy_paths=set(), force=True)[0].status == (
        "removed"
    )
    assert not clone.exists()
    assert not (root / "worktrees" / "acme" / "api").exists()
    assert REPO not in load_state(str(root))["repos"]
    assert remove_targets(cfg, [(REPO, None)], busy_paths=set(), force=False)[0].status == (
        "not_found"
    )


def test_prune_repos(origin, cfg, tmp_path):
    root = tmp_path / "root"
    clone = root / "repos" / "acme" / "api"
    acquire_slot(make_pr(7), cfg, set())
    last_used = load_state(str(root))["repos"][REPO]["last_used"]
    later = last_used + 15 * 86400

    dry = prune_repos(cfg, busy_paths=set(), dry_run=True, force=False, now=later)
    assert [(a.status, a.detail) for a in dry] == [("would_remove", "last used 15d ago")]
    assert clone.exists()

    assert prune_repos(cfg, busy_paths=set(), dry_run=False, force=False, now=last_used + 60) == []
    disabled = AppConfig(
        config_path="c", worktree_root=str(root), prune_after="off", prune_after_seconds=None
    )
    assert prune_repos(disabled, busy_paths=set(), dry_run=False, force=False, now=later) == []

    (clone / "wip.txt").write_text("wip", encoding="utf-8")
    dirty = prune_repos(cfg, busy_paths=set(), dry_run=False, force=False, now=later)
    assert [(a.status, a.detail) for a in dirty] == [("skipped_dirty", "main")]
    assert clone.exists()

    forced = prune_repos(cfg, busy_paths=set(), dry_run=False, force=True, now=later)
    assert [a.status for a in forced] == ["removed"]
    assert not clone.exists()


def test_clone_failure_leaves_no_clone_dir(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr("ghpr.worktrees.clone_url", lambda _repo, _proto: str(tmp_path / "missing"))
    with pytest.raises(FatalError, match="git clone"):
        acquire_slot(make_pr(7), cfg, set())
    assert not (tmp_path / "root" / "repos" / "acme" / "api").exists()
