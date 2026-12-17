"""Lightweight disk cache for remote workspace session discovery."""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass, field

from .models import Session, Workspace

CACHE_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class CachedRemoteState:
    """Snapshot of remote workspace sessions saved from the last live probe."""

    sessions: list[Session] = field(default_factory=list)
    workspaces: list[Workspace] = field(default_factory=list)
    auth_failed: bool = False
    updated_at: float = 0.0


def cache_dir() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache"
    )
    return os.path.join(base, "tmux-workspaces")


def cache_file_path() -> str:
    return os.path.join(cache_dir(), "sessions.json")


def remote_fingerprint(
    sessions: list[Session],
    auth_failed: bool,
    *,
    workspaces: list[Workspace] | None = None,
) -> tuple[bool, tuple[str, ...], tuple[tuple[str, str, int, bool, str], ...]]:
    """Canonical key for comparing whether a live probe changed the remote list."""
    ws_names = tuple(sorted(ws.name for ws in (workspaces or [])))
    rows = tuple(
        sorted(
            (s.source, s.name, s.windows, s.attached, s.ssh_host)
            for s in sessions
        )
    )
    return (auth_failed, ws_names, rows)


def load_remote_cache(path: str | None = None) -> CachedRemoteState | None:
    """Read the last cached remote sessions snapshot, or None if missing/corrupt."""
    target = path or cache_file_path()
    try:
        with open(target, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None

    if not isinstance(payload, dict) or payload.get("version") != CACHE_SCHEMA_VERSION:
        return None

    raw_sessions = payload.get("sessions", [])
    if not isinstance(raw_sessions, list):
        return None

    sessions: list[Session] = []
    for item in raw_sessions:
        if not isinstance(item, dict):
            continue
        source = item.get("source")
        name = item.get("name")
        if not isinstance(source, str) or not source or not isinstance(name, str) or not name:
            continue
        sessions.append(
            Session(
                source=source,
                name=name,
                windows=int(item.get("windows", 0)),
                attached=bool(item.get("attached", False)),
                activity=int(item.get("activity", 0)),
                ssh_host=str(item.get("ssh_host", "")),
            )
        )

    raw_workspaces = payload.get("workspaces", [])
    workspaces: list[Workspace] = []
    if isinstance(raw_workspaces, list):
        for item in raw_workspaces:
            if not isinstance(item, dict):
                continue
            wname = item.get("name")
            if isinstance(wname, str) and wname:
                workspaces.append(
                    Workspace(
                        name=wname,
                        location=str(item.get("location", "remote")),
                    )
                )

    return CachedRemoteState(
        sessions=sessions,
        workspaces=workspaces,
        auth_failed=bool(payload.get("auth_failed", False)),
        updated_at=float(payload.get("updated_at", 0.0)),
    )


def save_remote_cache(
    sessions: list[Session],
    *,
    workspaces: list[Workspace] | None = None,
    auth_failed: bool = False,
    path: str | None = None,
) -> None:
    """Atomically write remote sessions snapshot to disk."""
    target = path or cache_file_path()
    parent = os.path.dirname(target)
    try:
        os.makedirs(parent, mode=0o700, exist_ok=True)
    except OSError:
        return

    payload = {
        "version": CACHE_SCHEMA_VERSION,
        "updated_at": time.time(),
        "auth_failed": auth_failed,
        "workspaces": [
            {"name": ws.name, "location": ws.location}
            for ws in (workspaces or [])
        ],
        "sessions": [
            {
                "source": s.source,
                "name": s.name,
                "windows": s.windows,
                "attached": s.attached,
                "activity": s.activity,
                "ssh_host": s.ssh_host,
            }
            for s in sessions
        ],
    }

    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=parent,
            prefix=".sessions.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = fh.name
            json.dump(payload, fh)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    except OSError:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def clear_remote_cache(path: str | None = None) -> None:
    """Remove the cached remote sessions snapshot if present."""
    target = path or cache_file_path()
    try:
        os.unlink(target)
    except OSError:
        pass
