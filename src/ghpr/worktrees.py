"""Managed per-repository checkouts: one clone per repo plus on-demand git worktrees."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any, Literal

from ghpr.config import AppConfig
from ghpr.errors import FatalError, warn
from ghpr.github import PullRequest

_STATE_FILE = "worktrees.json"
_LIST_CACHE_FILE = "last_worktrees.json"
_SLOT_PREFIX = "slot-"


def repo_clone_dir(root: str, repo: str) -> str:
    owner, name = repo.split("/", 1)
    return os.path.join(root, "repos", owner, name)


def repo_slots_dir(root: str, repo: str) -> str:
    owner, name = repo.split("/", 1)
    return os.path.join(root, "worktrees", owner, name)


def slot_dir(root: str, repo: str, slot: int) -> str:
    if slot == 1:
        return repo_clone_dir(root, repo)
    return os.path.join(repo_slots_dir(root, repo), f"{_SLOT_PREFIX}{slot}")


def slot_label(slot: int) -> str:
    return "main" if slot == 1 else f"{_SLOT_PREFIX}{slot}"


def clone_url(repo: str, protocol: str) -> str:
    if protocol == "https":
        return f"https://github.com/{repo}.git"
    return f"git@github.com:{repo}.git"


def _git(args: list[str], *, cwd: str | None = None) -> str:
    git = shutil.which("git")
    if not git:
        raise FatalError("git executable not found in PATH.")
    proc = subprocess.run(
        [git, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        # Fail fast instead of hanging on an HTTPS credential prompt.
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if proc.returncode != 0:
        raise FatalError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


# --- state file -------------------------------------------------------------------------


def _write_json_atomic(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)


def _valid_state(data: Any) -> bool:
    if not isinstance(data, dict) or not isinstance(data.get("repos"), dict):
        return False
    for entry in data["repos"].values():
        if not isinstance(entry, dict) or not isinstance(entry.get("slots", {}), dict):
            return False
        if not all(isinstance(s, dict) for s in entry.get("slots", {}).values()):
            return False
    return True


def load_state(root: str) -> dict[str, Any]:
    path = os.path.join(root, _STATE_FILE)
    if not os.path.exists(path):
        return {"repos": {}}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = None
    if not _valid_state(data):
        warn(f"Ignoring corrupt worktree state file '{path}'.")
        return {"repos": {}}
    return data


def save_state(root: str, state: dict[str, Any]) -> None:
    _write_json_atomic(os.path.join(root, _STATE_FILE), state)


def _record_slot(root: str, repo: str, slot: int, pr_number: int | None) -> None:
    now = time.time()
    state = load_state(root)
    entry = state["repos"].setdefault(repo, {"slots": {}})
    entry.setdefault("slots", {})[str(slot)] = {"pr": pr_number, "last_used": now}
    entry["last_used"] = now
    save_state(root, state)


def _forget_slot(root: str, repo: str, slot: int) -> None:
    state = load_state(root)
    entry = state["repos"].get(repo)
    if entry is not None and entry.get("slots", {}).pop(str(slot), None) is not None:
        save_state(root, state)


def _forget_repo(root: str, repo: str) -> None:
    state = load_state(root)
    if state["repos"].pop(repo, None) is not None:
        save_state(root, state)


# --- inspection -------------------------------------------------------------------------


@dataclass
class SlotInfo:
    repo: str
    slot: int
    path: str
    pr: int | None
    last_used: float | None
    dirty: bool
    broken: bool


def _inspect(path: str) -> tuple[bool, bool]:
    # Without a .git entry, git would walk up and report an enclosing repository.
    if not os.path.exists(os.path.join(path, ".git")):
        return False, True
    try:
        return _git(["status", "--porcelain"], cwd=path) != "", False
    except FatalError:
        return False, True


def _list_dirs(path: str) -> list[str]:
    try:
        return sorted(e.name for e in os.scandir(path) if e.is_dir())
    except OSError:
        return []


def _disk_slot_numbers(root: str, repo: str) -> list[int]:
    numbers = [1]
    for name in _list_dirs(repo_slots_dir(root, repo)):
        suffix = name[len(_SLOT_PREFIX) :] if name.startswith(_SLOT_PREFIX) else ""
        if suffix.isdigit() and int(suffix) >= 2:
            numbers.append(int(suffix))
    return sorted(numbers)


def _cloned_repos(root: str) -> list[str]:
    base = os.path.join(root, "repos")
    return [
        f"{owner}/{name}"
        for owner in _list_dirs(base)
        for name in _list_dirs(os.path.join(base, owner))
        if os.path.exists(os.path.join(base, owner, name, ".git"))
    ]


def list_slots(root: str, repo: str | None = None) -> list[SlotInfo]:
    state = load_state(root)
    repos = _cloned_repos(root)
    if repo is not None:
        repos = [r for r in repos if r == repo]
    slots: list[SlotInfo] = []
    for name in repos:
        recorded = state["repos"].get(name, {}).get("slots", {})
        for num in _disk_slot_numbers(root, name):
            path = slot_dir(root, name, num)
            dirty, broken = _inspect(path)
            rec = recorded.get(str(num), {})
            slots.append(
                SlotInfo(
                    repo=name,
                    slot=num,
                    path=path,
                    pr=rec.get("pr"),
                    last_used=rec.get("last_used"),
                    dirty=dirty,
                    broken=broken,
                )
            )
    slots.sort(key=lambda s: (s.repo, s.slot))
    return slots


def _is_busy(path: str, busy_paths: set[str]) -> bool:
    return os.path.realpath(path) in busy_paths


# --- acquire / release ------------------------------------------------------------------


@dataclass
class WorktreeOutcome:
    path: str
    slot: int
    action: Literal["created", "updated", "unchanged", "kept_dirty"]


def acquire_slot(pr: PullRequest, config: AppConfig, busy_paths: set[str]) -> WorktreeOutcome:
    root = config.worktree_root
    clone = repo_clone_dir(root, pr.repo)
    if not os.path.exists(os.path.join(clone, ".git")):
        sys.stderr.write(f"[ghpr] Cloning {pr.repo} into {clone} (first use)...\n")
        os.makedirs(os.path.dirname(clone), exist_ok=True)
        try:
            # Full clone: agents need history for log/blame.
            _git(["clone", clone_url(pr.repo, config.clone_protocol), clone])
        except FatalError:
            shutil.rmtree(clone, ignore_errors=True)
            raise

    n = pr.number
    # The base goes to the remote-tracking ref: refs/heads/* may be checked out.
    base = [f"+refs/heads/{pr.base_ref}:refs/remotes/origin/{pr.base_ref}"] if pr.base_ref else []
    _git(
        ["-C", clone, "fetch", "--force", "origin", f"+refs/pull/{n}/head:refs/ghpr/pr/{n}", *base]
    )
    sha = _git(["-C", clone, "rev-parse", f"refs/ghpr/pr/{n}^{{commit}}"])

    candidates = [
        s for s in list_slots(root, pr.repo) if not s.broken and not _is_busy(s.path, busy_paths)
    ]
    chosen = next((s for s in candidates if s.pr == n), None)
    if chosen is None:
        # A dirty slot stays reserved to its recorded PR.
        chosen = next((s for s in candidates if not s.dirty), None)

    if chosen is None:
        taken = set(_disk_slot_numbers(root, pr.repo))
        taken.update(int(k) for k in load_state(root)["repos"].get(pr.repo, {}).get("slots", {}))
        slot = 2
        while slot in taken:
            slot += 1
        path = slot_dir(root, pr.repo, slot)
        _git(["-C", clone, "worktree", "prune"])
        os.makedirs(repo_slots_dir(root, pr.repo), exist_ok=True)
        _git(["-C", clone, "worktree", "add", "--detach", path, sha])
        outcome = WorktreeOutcome(path=path, slot=slot, action="created")
    elif chosen.dirty:
        outcome = WorktreeOutcome(path=chosen.path, slot=chosen.slot, action="kept_dirty")
    elif _git(["rev-parse", "HEAD"], cwd=chosen.path) == sha:
        outcome = WorktreeOutcome(path=chosen.path, slot=chosen.slot, action="unchanged")
    else:
        _git(["checkout", "--detach", sha], cwd=chosen.path)
        outcome = WorktreeOutcome(path=chosen.path, slot=chosen.slot, action="updated")

    _record_slot(root, pr.repo, outcome.slot, n)
    return outcome


def _rmdir_if_empty(path: str) -> None:
    try:
        os.rmdir(path)
    except OSError:
        pass


def _remove_extra_slot(root: str, repo: str, slot: int) -> None:
    clone = repo_clone_dir(root, repo)
    path = slot_dir(root, repo, slot)
    try:
        _git(["-C", clone, "worktree", "remove", "--force", path])
    except FatalError:
        shutil.rmtree(path, ignore_errors=True)
        try:
            _git(["-C", clone, "worktree", "prune"])
        except FatalError:
            pass
    _forget_slot(root, repo, slot)
    slots_dir = repo_slots_dir(root, repo)
    _rmdir_if_empty(slots_dir)
    _rmdir_if_empty(os.path.dirname(slots_dir))


def _delete_repo(root: str, repo: str) -> None:
    slots_dir = repo_slots_dir(root, repo)
    clone = repo_clone_dir(root, repo)
    shutil.rmtree(slots_dir, ignore_errors=True)
    shutil.rmtree(clone, ignore_errors=True)
    _rmdir_if_empty(os.path.dirname(slots_dir))
    _rmdir_if_empty(os.path.dirname(clone))
    _forget_repo(root, repo)


def release_slot(
    config: AppConfig, path: str
) -> tuple[Literal["removed", "kept_dirty", "kept_main", "not_found"], SlotInfo | None]:
    real = os.path.realpath(path)
    info = next(
        (s for s in list_slots(config.worktree_root) if os.path.realpath(s.path) == real), None
    )
    if info is None:
        return "not_found", None
    if info.slot == 1:
        return "kept_main", info
    if info.dirty:
        return "kept_dirty", info
    _remove_extra_slot(config.worktree_root, info.repo, info.slot)
    return "removed", info


# --- remove / prune ---------------------------------------------------------------------


@dataclass
class WorktreeAction:
    target: str
    status: str
    path: str
    detail: str = ""


def _repo_blocker(
    target: str, path: str, slots: list[SlotInfo], busy_paths: set[str]
) -> WorktreeAction | None:
    if any(_is_busy(s.path, busy_paths) for s in slots):
        return WorktreeAction(target, "skipped_in_use", path)
    dirty = [slot_label(s.slot) for s in slots if s.dirty]
    if dirty:
        return WorktreeAction(target, "skipped_dirty", path, ", ".join(dirty))
    return None


def remove_targets(
    config: AppConfig,
    targets: list[tuple[str, int | None]],
    *,
    busy_paths: set[str],
    force: bool,
) -> list[WorktreeAction]:
    root = config.worktree_root
    actions: list[WorktreeAction] = []
    for repo, slot in targets:
        if slot is None:
            path = repo_clone_dir(root, repo)
            if not os.path.isdir(path) and not os.path.isdir(repo_slots_dir(root, repo)):
                actions.append(WorktreeAction(repo, "not_found", path))
                continue
            if not force:
                blocker = _repo_blocker(repo, path, list_slots(root, repo), busy_paths)
                if blocker is not None:
                    actions.append(blocker)
                    continue
            _delete_repo(root, repo)
            actions.append(WorktreeAction(repo, "removed", path))
            continue

        target = f"{repo} {slot_label(slot)}"
        path = slot_dir(root, repo, slot)
        if not os.path.isdir(path):
            actions.append(WorktreeAction(target, "not_found", path))
            continue
        if not force:
            if _is_busy(path, busy_paths):
                actions.append(WorktreeAction(target, "skipped_in_use", path))
                continue
            if _inspect(path)[0]:
                actions.append(WorktreeAction(target, "skipped_dirty", path))
                continue
        _remove_extra_slot(root, repo, slot)
        actions.append(WorktreeAction(target, "removed", path))
    return actions


def prune_repos(
    config: AppConfig,
    *,
    busy_paths: set[str],
    dry_run: bool,
    force: bool,
    now: float | None = None,
) -> list[WorktreeAction]:
    threshold = config.prune_after_seconds
    if threshold is None:
        return []
    root = config.worktree_root
    now = time.time() if now is None else now
    state = load_state(root)
    actions: list[WorktreeAction] = []
    for repo in _cloned_repos(root):
        path = repo_clone_dir(root, repo)
        last = state["repos"].get(repo, {}).get("last_used") or os.path.getmtime(path)
        age = now - last
        if age < threshold:
            continue
        if not force:
            blocker = _repo_blocker(repo, path, list_slots(root, repo), busy_paths)
            if blocker is not None:
                actions.append(blocker)
                continue
        detail = f"last used {int(age // 86400)}d ago"
        if dry_run:
            actions.append(WorktreeAction(repo, "would_remove", path, detail))
            continue
        _delete_repo(root, repo)
        actions.append(WorktreeAction(repo, "removed", path, detail))
    return actions


# --- list index cache -------------------------------------------------------------------


def save_list_cache(root: str, slots: list[SlotInfo]) -> None:
    _write_json_atomic(
        os.path.join(root, _LIST_CACHE_FILE),
        [{"repo": s.repo, "slot": s.slot, "path": s.path} for s in slots],
    )


def load_list_cache(root: str) -> list[dict[str, Any]]:
    try:
        with open(os.path.join(root, _LIST_CACHE_FILE), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [
        e
        for e in data
        if isinstance(e, dict) and isinstance(e.get("repo"), str) and isinstance(e.get("slot"), int)
    ]
