"""Discover local tmux sessions and remote sessions across active workspaces."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Iterator

from . import cache
from .models import (
    ACTION_DDTOOL_LOGIN,
    BRIDGE_OPTION,
    ActionRow,
    EmptyWorkspaceRow,
    LocalBridge,
    Session,
    Workspace,
)
from .tmux_cmd import remote_list_sessions_cmd, run_tmux, ssh_env

LOCAL_SESSION_FORMAT = (
    "#{session_id}\t#{session_name}\t#{session_windows}\t"
    f"#{{session_attached}}\t#{{session_activity}}\t#{{{BRIDGE_OPTION}}}"
)

DEFAULT_WORKSPACES_FALLBACK = "/opt/dogbrew/bin/workspaces"


def _parse_int(value: str, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_local_sessions_output(
    stdout: str,
) -> tuple[list[Session], dict[str, LocalBridge]]:
    """Parse `tmux list-sessions` output into user local sessions and workspace bridges."""
    local_sessions: list[Session] = []
    bridges: dict[str, LocalBridge] = {}

    for line in stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        session_id = parts[0]
        name = parts[1]
        windows = _parse_int(parts[2])
        attached = _parse_int(parts[3]) > 0
        activity = _parse_int(parts[4])
        bridge_ws = parts[5].strip() if len(parts) >= 6 else ""

        if bridge_ws:
            bridges[bridge_ws] = LocalBridge(
                workspace=bridge_ws,
                session_id=session_id,
                session_name=name,
            )
        else:
            local_sessions.append(
                Session(
                    source="local",
                    name=name,
                    windows=windows,
                    attached=attached,
                    activity=activity,
                )
            )

    return local_sessions, bridges


def parse_remote_sessions_output(
    stdout: str,
    workspace: Workspace,
    *,
    bridge_live: bool = False,
) -> list[Session]:
    """Parse remote `tmux list-sessions` tab-delimited output into Session entries."""
    sessions: list[Session] = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        name = parts[0]
        if not name:
            continue
        sessions.append(
            Session(
                source=workspace.name,
                name=name,
                windows=_parse_int(parts[1]),
                attached=_parse_int(parts[2]) > 0,
                activity=_parse_int(parts[3]),
                ssh_host=workspace.ssh_host,
                bridge_live=bridge_live,
            )
        )
    return sessions


def parse_workspaces_json(raw_json: str) -> list[Workspace]:
    """Parse `workspaces list --json` and keep only active (`provisioned`) workspaces."""
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError:
        return []

    raw_list = payload.get("data", {}).get("workspaces", [])
    if not isinstance(raw_list, list):
        return []

    workspaces: list[Workspace] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        state = str(item.get("state", "")).lower()
        location = str(item.get("location", "remote")).lower()
        if isinstance(name, str) and name and state == "provisioned":
            workspaces.append(Workspace(name=name, location=location))
    return workspaces


def find_workspaces_bin() -> str | None:
    """Locate the `workspaces` CLI binary if installed on this machine."""
    found = shutil.which("workspaces")
    if found:
        return found
    if os.access(DEFAULT_WORKSPACES_FALLBACK, os.X_OK):
        return DEFAULT_WORKSPACES_FALLBACK
    return None


def list_local_state() -> tuple[list[Session], dict[str, LocalBridge]]:
    """Query the local tmux server for running sessions and existing workspace bridges."""
    result = run_tmux(["list-sessions", "-F", LOCAL_SESSION_FORMAT])
    if result.returncode != 0:
        return [], {}
    return parse_local_sessions_output(result.stdout)


class ProbeTracker:
    """Tracks in-flight subprocesses so early exit (Esc / fast pick) kills them cleanly."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: set[subprocess.Popen[str]] = set()
        self._cancelled = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def run(
        self,
        cmd: list[str],
        *,
        timeout: float,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str] | None:
        if self._cancelled.is_set():
            return None

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        with self._lock:
            if self._cancelled.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return None
            self._procs.add(proc)

        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return None
        finally:
            with self._lock:
                self._procs.discard(proc)

    def cancel_all(self) -> None:
        """Stop launching new probes and terminate any running subprocesses."""
        self._cancelled.set()
        with self._lock:
            procs = list(self._procs)
        for proc in procs:
            try:
                proc.terminate()
            except OSError:
                pass
        for proc in procs:
            try:
                proc.wait(timeout=0.3)
            except (subprocess.TimeoutExpired, OSError):
                try:
                    proc.kill()
                except OSError:
                    pass


@contextmanager
def _no_browser_env() -> Iterator[dict[str, str]]:
    """Build an env that prevents background `workspaces`/`ddtool` calls from opening browsers.

    `workspaces` calls `ddtool` for service tokens; if the laptop's Vault session is
    missing, `ddtool` invokes `open`/`xdg-open` and waits on a local OIDC callback port.
    Inside a short-lived background probe that timeout/cancel will kill, that creates a
    broken browser tab (`localhost:825x/oidc/callback` connection refused). Blocking the
    opener lets the probe fail cleanly instead.
    """
    with tempfile.TemporaryDirectory(prefix="tmux-ws-nobrowser-") as shim_dir:
        for opener in ("open", "xdg-open"):
            shim_path = os.path.join(shim_dir, opener)
            with open(shim_path, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\nexit 1\n")
            os.chmod(shim_path, stat.S_IRWXU)

        env = os.environ.copy()
        env["PATH"] = f"{shim_dir}:{env.get('PATH', '')}"
        env["BROWSER"] = "false"
        yield env


@dataclass(frozen=True)
class WorkspaceListResult:
    """Outcome of querying `workspaces list --json`."""

    workspaces: list[Workspace] = field(default_factory=list)
    failed: bool = False
    reason: str = ""


def list_active_workspaces_result(
    *,
    tracker: ProbeTracker | None = None,
    timeout: float = 10.0,
    verbose: bool = False,
) -> WorkspaceListResult:
    """Run `workspaces list --json` and distinguish success, CLI absence, and auth/CLI failure."""
    ws_bin = find_workspaces_bin()
    if not ws_bin:
        return WorkspaceListResult()

    cmd = [ws_bin, "list", "--json"]
    with _no_browser_env() as env:
        if tracker is not None:
            result = tracker.run(cmd, timeout=timeout, env=env)
            if result is None:
                if tracker.cancelled:
                    return WorkspaceListResult()
                return WorkspaceListResult(failed=True, reason="timed out")
        else:
            try:
                result = subprocess.run(
                    cmd, text=True, capture_output=True, timeout=timeout, env=env
                )
            except subprocess.TimeoutExpired:
                return WorkspaceListResult(failed=True, reason="timed out")
            except OSError as exc:
                return WorkspaceListResult(failed=True, reason=str(exc))

    if result.returncode != 0:
        detail = result.stderr.strip() or f"exit {result.returncode}"
        if verbose:
            print(f"[tmux-workspaces] workspaces list failed: {detail}", file=sys.stderr)
        return WorkspaceListResult(failed=True, reason=detail)
    return WorkspaceListResult(workspaces=parse_workspaces_json(result.stdout))


def list_active_workspaces(
    *,
    tracker: ProbeTracker | None = None,
    timeout: float = 10.0,
    verbose: bool = False,
) -> list[Workspace]:
    """Run `workspaces list --json` and return all provisioned workspaces."""
    return list_active_workspaces_result(
        tracker=tracker, timeout=timeout, verbose=verbose
    ).workspaces


def probe_control_path() -> str:
    """Return a short, user-private ControlPath for read-only probe multiplexing.

    Uses `/tmp/tmux-ws-<uid>/%C` directly rather than `$TMPDIR` (on macOS `$TMPDIR` is
    `/var/folders/.../T/`, which pushes `%C` + OpenSSH's 17-char temp bind suffix past
    macOS's 104-byte Unix domain socket path limit). Stays isolated from interactive
    `ws-%C.socket` connections.
    """
    sock_dir = os.path.join("/tmp", f"tmux-ws-{os.getuid()}")
    os.makedirs(sock_dir, mode=0o700, exist_ok=True)
    try:
        os.chmod(sock_dir, 0o700)
    except OSError:
        pass
    return os.path.join(sock_dir, "%C")


def build_auth_action_row() -> ActionRow:
    return ActionRow(
        action=ACTION_DDTOOL_LOGIN,
        message="Workspaces auth needed — press Enter to run `ddtool auth login`",
    )


def list_workspace_sessions(
    workspace: Workspace,
    *,
    bridge_live: bool = False,
    tracker: ProbeTracker | None = None,
    timeout: float = 5.0,
    verbose: bool = False,
) -> list[Session]:
    """Probe a single provisioned workspace over SSH for its running tmux sessions.

    Uses a dedicated read-only ControlMaster (`ControlPersist=5m`, `ProxyCommand=none`,
    `ClearAllForwardings=yes`, `ForwardAgent=no`) so repeat probes take ~60ms while
    never triggering OIDC popups or competing with interactive `daemon.sock` forwards.
    """
    cmd = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=3",
        "-o", "ServerAliveInterval=5",
        "-o", "ServerAliveCountMax=1",
        "-o", "ProxyCommand=none",
        "-o", "ClearAllForwardings=yes",
        "-o", "ForwardAgent=no",
        "-o", "ControlMaster=auto",
        "-o", f"ControlPath={probe_control_path()}",
        "-o", "ControlPersist=5m",
        workspace.ssh_host,
        remote_list_sessions_cmd(),
    ]
    env = ssh_env()
    if tracker is not None:
        result = tracker.run(cmd, timeout=timeout, env=env)
        if result is None:
            return []
    else:
        try:
            result = subprocess.run(
                cmd, text=True, capture_output=True, timeout=timeout, env=env
            )
        except (OSError, subprocess.TimeoutExpired):
            return []

    if result.returncode != 0:
        if verbose and result.stderr.strip():
            print(
                f"[tmux-workspaces] ssh probe {workspace.name} failed ({result.returncode}): "
                f"{result.stderr.strip()}",
                file=sys.stderr,
            )
        return []
    return parse_remote_sessions_output(
        result.stdout, workspace, bridge_live=bridge_live
    )


PickerItem = Session | EmptyWorkspaceRow | ActionRow


def _empty_workspace_rows(
    workspaces: list[Workspace], sessions: list[Session]
) -> list[EmptyWorkspaceRow]:
    """Build placeholder rows for provisioned workspaces that currently have 0 tmux sessions."""
    populated = {s.source for s in sessions}
    return [
        EmptyWorkspaceRow(workspace=ws)
        for ws in sorted(workspaces, key=lambda w: w.name)
        if ws.name not in populated
    ]


def load_cached_items() -> tuple[list[PickerItem], cache.CachedRemoteState] | None:
    """Return live local sessions + cached remote sessions (~10ms), or None if no cache exists."""
    cached = cache.load_remote_cache()
    if cached is None:
        return None

    local_sessions, bridges = list_local_state()
    items: list[PickerItem] = list(local_sessions)
    for session in cached.sessions:
        items.append(replace(session, bridge_live=(session.source in bridges)))
    items.extend(_empty_workspace_rows(cached.workspaces, cached.sessions))
    if cached.auth_failed:
        items.append(build_auth_action_row())
    return items, cached


def available_workspaces(*, verbose: bool = False) -> list[Workspace]:
    """Return provisioned workspaces from cache immediately, falling back to a live query."""
    cached = cache.load_remote_cache()
    if cached is not None and cached.workspaces:
        return list(cached.workspaces)
    return list_active_workspaces(verbose=verbose)


def fetch_remote_state(
    *,
    bridges: dict[str, LocalBridge] | None = None,
    tracker: ProbeTracker | None = None,
    max_workers: int = 8,
    verbose: bool = False,
) -> tuple[list[Session], list[Workspace], bool]:
    """Probe all active workspaces in parallel and persist the fresh snapshot to cache."""
    if bridges is None:
        _, bridges = list_local_state()

    ws_result = list_active_workspaces_result(tracker=tracker, verbose=verbose)
    if tracker and tracker.cancelled:
        return [], [], False

    if ws_result.failed:
        cache.save_remote_cache([], workspaces=[], auth_failed=True)
        return [], [], True

    workspaces = ws_result.workspaces
    if not workspaces:
        cache.save_remote_cache([], workspaces=[], auth_failed=False)
        return [], [], False

    collected: list[Session] = []
    workers = max(1, min(max_workers, len(workspaces)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(
                list_workspace_sessions,
                ws,
                bridge_live=(ws.name in bridges),
                tracker=tracker,
                verbose=verbose,
            ): ws
            for ws in workspaces
        }
        for future in as_completed(futures):
            if tracker and tracker.cancelled:
                return [], [], False
            try:
                collected.extend(future.result())
            except Exception as exc:
                if verbose:
                    ws = futures[future]
                    print(f"[tmux-workspaces] error probing {ws.name}: {exc}", file=sys.stderr)

    collected.sort(key=lambda s: (s.source, s.name))
    if not (tracker and tracker.cancelled):
        cache.save_remote_cache(collected, workspaces=workspaces, auth_failed=False)
    return collected, workspaces, False


def iter_all_sessions(
    *,
    tracker: ProbeTracker | None = None,
    max_workers: int = 8,
    verbose: bool = False,
) -> Iterator[PickerItem]:
    """Stream local sessions immediately, followed by remote workspace sessions in parallel.

    Updates the disk cache when the live scan finishes without cancellation. Emits an
    `EmptyWorkspaceRow` for any provisioned workspace with 0 running tmux sessions, and
    a selectable `[auth]` ActionRow if `workspaces list --json` fails.
    """
    local_sessions, bridges = list_local_state()
    for session in local_sessions:
        yield session

    if tracker and tracker.cancelled:
        return

    ws_result = list_active_workspaces_result(tracker=tracker, verbose=verbose)
    if tracker and tracker.cancelled:
        return

    if ws_result.failed:
        cache.save_remote_cache([], workspaces=[], auth_failed=True)
        yield build_auth_action_row()
        return

    workspaces = ws_result.workspaces
    if not workspaces:
        cache.save_remote_cache([], workspaces=[], auth_failed=False)
        return

    collected: list[Session] = []
    workers = max(1, min(max_workers, len(workspaces)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(
                list_workspace_sessions,
                ws,
                bridge_live=(ws.name in bridges),
                tracker=tracker,
                verbose=verbose,
            ): ws
            for ws in workspaces
        }
        for future in as_completed(futures):
            if tracker and tracker.cancelled:
                return
            ws = futures[future]
            try:
                sessions = future.result()
            except Exception as exc:
                if verbose:
                    print(f"[tmux-workspaces] error probing {ws.name}: {exc}", file=sys.stderr)
                yield EmptyWorkspaceRow(workspace=ws)
                continue
            if not sessions:
                yield EmptyWorkspaceRow(workspace=ws)
                continue
            collected.extend(sessions)
            for session in sessions:
                yield session

    collected.sort(key=lambda s: (s.source, s.name))
    if not (tracker and tracker.cancelled):
        cache.save_remote_cache(collected, workspaces=workspaces, auth_failed=False)
