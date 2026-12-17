"""Connect local tmux client to a local session or a remote workspace session."""

from __future__ import annotations

import os
import subprocess

from . import cache
from .discovery import list_local_state, probe_control_path
from .models import BRIDGE_OPTION, LocalBridge, Selection, Session
from .tmux_cmd import (
    NO_REMOTE_CLIENT_EXIT,
    local_bridge_shell_cmd,
    remote_create_session_cmd,
    remote_switch_client_cmd,
    run_tmux,
    ssh_env,
)


def sanitize_session_name(raw: str) -> str:
    """Normalize a user-provided tmux session name (replacing `.` and `:` with `_`)."""
    name = raw.strip().replace(".", "_").replace(":", "_")
    if not name:
        raise ValueError("Session name cannot be empty.")
    return name


def _switch_or_attach(target: str, *, client: str | None = None) -> None:
    """Switch the local tmux client to `target` (or attach if invoked outside tmux)."""
    if os.environ.get("TMUX") or client:
        cmd = ["switch-client"]
        if client:
            cmd.extend(["-c", client])
        cmd.extend(["-t", target])
        result = run_tmux(cmd)
        if result.returncode != 0:
            raise RuntimeError(
                f"tmux {' '.join(cmd)} failed: {result.stderr.strip() or result.returncode}"
            )
    else:
        os.execvp("tmux", ["tmux", "attach-session", "-t", target])


def _get_bridge_pane(session_id: str) -> tuple[str, bool]:
    """Return `(pane_id, pane_dead)` for the primary pane of a local bridge session."""
    result = run_tmux(
        ["list-panes", "-t", session_id, "-F", "#{pane_id}\t#{pane_dead}"]
    )
    if result.returncode != 0:
        return "", True
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            return parts[0], parts[1] == "1"
    return "", True


def _choose_bridge_session_name(workspace: str) -> str:
    """Pick a clean local tmux session name for a workspace bridge without colliding."""
    preferred = f"[{workspace}]"
    check = run_tmux(["has-session", "-t", f"={preferred}"])
    if check.returncode != 0:
        return preferred
    return f"[ws:{workspace}]"


def _find_bridge(workspace: str) -> LocalBridge | None:
    """Find an existing local bridge session for `workspace`, including pane liveness."""
    _, bridges = list_local_state()
    bridge = bridges.get(workspace)
    if bridge is None:
        return None
    pane_id, pane_dead = _get_bridge_pane(bridge.session_id)
    return LocalBridge(
        workspace=bridge.workspace,
        session_id=bridge.session_id,
        session_name=bridge.session_name,
        pane_id=pane_id,
        pane_dead=pane_dead,
    )


def _try_remote_switch(ssh_host: str, session_name: str, *, timeout: float = 5.0) -> int:
    """Ask the remote tmux server to switch our attached client to `session_name`.

    Returns the SSH exit code:
      - 0: remote client switched cleanly.
      - NO_REMOTE_CLIENT_EXIT (2): no client attached on remote -> bridge needs respawn.
      - other non-zero: SSH/remote error -> respawn so the user sees live output.
    """
    cmd = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=4",
        "-o", "ServerAliveInterval=5",
        "-o", "ServerAliveCountMax=1",
        "-o", "ProxyCommand=none",
        "-o", "ClearAllForwardings=yes",
        "-o", "ForwardAgent=no",
        ssh_host,
        remote_switch_client_cmd(session_name),
    ]
    try:
        result = subprocess.run(
            cmd,
            text=True,
            capture_output=True,
            timeout=timeout,
            env=ssh_env(),
        )
        return result.returncode
    except (OSError, subprocess.TimeoutExpired):
        return NO_REMOTE_CLIENT_EXIT


def connect_local(session_name: str, *, client: str | None = None) -> None:
    """Switch to an existing local tmux session."""
    _switch_or_attach(f"={session_name}", client=client)


def connect_remote(
    workspace: str,
    ssh_host: str,
    session_name: str,
    *,
    client: str | None = None,
) -> None:
    """Connect to a remote workspace session via a per-workspace local bridge session.

    Model (one local bridge session per workspace):
      1. If a bridge for `workspace` already exists and is alive, switch its remote tmux
         client in-place over the multiplexed ControlMaster socket (~50-100ms), then
         focus the local bridge session.
      2. If the bridge exists but its SSH client died/detached, respawn its pane with a
         fresh SSH attach directly to `session_name`.
      3. Otherwise create a new local bridge session tagged with `@ws_bridge=<workspace>`
         running SSH attach to `session_name`, and switch to it.
    """
    bridge = _find_bridge(workspace)
    attach_argv = local_bridge_shell_cmd(ssh_host, session_name)

    if bridge is not None:
        if not bridge.pane_dead:
            rc = _try_remote_switch(ssh_host, session_name)
            if rc == 0:
                _switch_or_attach(bridge.session_id, client=client)
                return

        if bridge.pane_id:
            respawn = run_tmux(
                ["respawn-pane", "-k", "-t", bridge.pane_id, "--", *attach_argv]
            )
            if respawn.returncode == 0:
                _switch_or_attach(bridge.session_id, client=client)
                return

    bridge_name = _choose_bridge_session_name(workspace)
    created = run_tmux(
        [
            "new-session",
            "-d",
            "-P",
            "-F",
            "#{session_id}",
            "-s",
            bridge_name,
            "--",
            *attach_argv,
        ]
    )
    if created.returncode != 0:
        raise RuntimeError(
            f"Failed to create bridge session {bridge_name}: "
            f"{created.stderr.strip() or created.returncode}"
        )

    session_id = created.stdout.strip()
    run_tmux(["set-option", "-t", session_id, BRIDGE_OPTION, workspace])
    _switch_or_attach(session_id, client=client)


def connect_selection(selection: Selection, *, client: str | None = None) -> None:
    """Dispatch a parsed fzf Selection to the appropriate local or remote connector."""
    if selection.is_local:
        connect_local(selection.session_name, client=client)
        return

    ssh_host = selection.ssh_host or f"workspace-{selection.source}"
    if selection.is_create:
        # Idempotent: attaches to an existing remote session of that name (e.g. `scratch`)
        # if it already exists, creating it only when missing.
        create_and_connect_remote(
            selection.source,
            ssh_host,
            selection.session_name,
            client=client,
        )
        return

    connect_remote(
        selection.source,
        ssh_host,
        selection.session_name,
        client=client,
    )


def _record_created_remote_session(
    workspace: str, ssh_host: str, session_name: str
) -> None:
    """Optimistically add a newly created remote session to the local cache."""
    cached = cache.load_remote_cache()
    if cached is None:
        return
    if any(s.source == workspace and s.name == session_name for s in cached.sessions):
        return
    updated = list(cached.sessions)
    updated.append(
        Session(
            source=workspace,
            name=session_name,
            windows=1,
            attached=False,
            activity=0,
            ssh_host=ssh_host,
        )
    )
    updated.sort(key=lambda s: (s.source, s.name))
    cache.save_remote_cache(
        updated, workspaces=cached.workspaces, auth_failed=cached.auth_failed
    )


def create_and_connect_local(session_name: str, *, client: str | None = None) -> str:
    """Create a local tmux session in `$HOME` (if missing) and switch to it."""
    name = sanitize_session_name(session_name)
    exists = run_tmux(["has-session", "-t", f"={name}"])
    if exists.returncode != 0:
        created = run_tmux(
            ["new-session", "-d", "-c", os.path.expanduser("~"), "-s", name]
        )
        if created.returncode != 0:
            raise RuntimeError(
                f"Failed to create local session {name}: "
                f"{created.stderr.strip() or created.returncode}"
            )
    connect_local(name, client=client)
    return name


def create_and_connect_remote(
    workspace: str,
    ssh_host: str,
    session_name: str,
    *,
    client: str | None = None,
    timeout: float = 10.0,
) -> str:
    """Create a detached tmux session on a remote workspace and connect to it."""
    name = sanitize_session_name(session_name)
    cmd = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=5",
        "-o", "ServerAliveInterval=5",
        "-o", "ServerAliveCountMax=1",
        "-o", "ProxyCommand=none",
        "-o", "ClearAllForwardings=yes",
        "-o", "ForwardAgent=no",
        "-o", "ControlMaster=auto",
        "-o", f"ControlPath={probe_control_path()}",
        "-o", "ControlPersist=5m",
        ssh_host,
        remote_create_session_cmd(name),
    ]
    result = subprocess.run(
        cmd,
        text=True,
        capture_output=True,
        timeout=timeout,
        env=ssh_env(),
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Failed to create session {name!r} on {workspace}: "
            f"{result.stderr.strip() or f'ssh exit {result.returncode}'}"
        )

    _record_created_remote_session(workspace, ssh_host, name)
    connect_remote(workspace, ssh_host, name, client=client)
    return name
