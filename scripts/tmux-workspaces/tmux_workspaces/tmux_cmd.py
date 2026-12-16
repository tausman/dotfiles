"""Local tmux subprocess helpers and remote SSH command builders."""

from __future__ import annotations

import os
import shlex
import subprocess
from typing import Sequence

from .models import DEFAULT_DDTOOL_DATACENTER, REMOTE_TTY_OPTION

# Mirrors ssh/.ssh/workspaces/01-auth.config:
#   - Non-login SSH commands don't have ~/.nix-profile/bin on PATH, so prefer the
#     nix-managed tmux explicitly before falling back to PATH.
#   - Containers without logind can inherit a non-writable TMUX_TMPDIR (/run/user/$UID),
#     which prevents tmux from creating/finding its socket; fall back to /tmp.
REMOTE_TMUX_PREAMBLE = (
    'T="$HOME/.nix-profile/bin/tmux"; '
    '[ -x "$T" ] || T=$(command -v tmux); '
    '[ -x "$T" ] || exit 127; '
    '[ -n "${TMUX_TMPDIR:-}" ] && [ ! -w "$TMUX_TMPDIR" ] && export TMUX_TMPDIR=/tmp'
)

REMOTE_SESSION_FORMAT = (
    "#{session_name}\t#{session_windows}\t#{session_attached}\t#{session_activity}"
)

# Exit status returned by `remote_switch_client_cmd` when no remote tmux client is
# currently attached (meaning the local bridge is stale and should be respawned).
NO_REMOTE_CLIENT_EXIT = 2


def _single_quote(value: str) -> str:
    """Always wrap `value` in POSIX single quotes.

    Unlike `shlex.quote`, this quotes strings such as `=dogweb` that look safe to
    POSIX sh but trigger special expansion in zsh (EQUALS expansion: `=cmd`).
    """
    return "'" + value.replace("'", "'\"'\"'") + "'"


def _wrap_posix_sh(body: str) -> str:
    """Run a remote snippet under `/bin/sh -c` so remote login shells (e.g. zsh) don't alter syntax."""
    return f"/bin/sh -c {_single_quote(body)}"


def ssh_env() -> dict[str, str]:
    """Return an environment dict with WS_TMUX removed so 01-auth.config never hijacks SSH."""
    env = os.environ.copy()
    env.pop("WS_TMUX", None)
    return env


def run_tmux(
    args: Sequence[str],
    *,
    check: bool = False,
    timeout: float = 5.0,
) -> subprocess.CompletedProcess[str]:
    """Execute a local `tmux` subcommand and capture stdout/stderr."""
    return subprocess.run(
        ["tmux", *args],
        text=True,
        capture_output=True,
        check=check,
        timeout=timeout,
    )


def remote_list_sessions_cmd() -> str:
    """Build the remote shell snippet that lists running tmux sessions."""
    fmt = _single_quote(REMOTE_SESSION_FORMAT)
    return _wrap_posix_sh(
        f'{REMOTE_TMUX_PREAMBLE}; "$T" list-sessions -F {fmt} 2>/dev/null || true'
    )


def remote_create_session_cmd(session_name: str) -> str:
    """Build the remote shell snippet that creates a detached tmux session if missing."""
    exact_target = _single_quote(f"={session_name}")
    quoted_name = _single_quote(session_name)
    return _wrap_posix_sh(
        f"{REMOTE_TMUX_PREAMBLE}; "
        f'"$T" has-session -t {exact_target} 2>/dev/null '
        f'|| "$T" new-session -d -c "$HOME" -s {quoted_name}'
    )


def remote_attach_cmd(session_name: str) -> str:
    """Build the remote shell snippet that attaches to a session with wssh-style auth refresh.

    Mirrors ssh/.ssh/workspaces/01-auth.config: refreshes a focused `auth` window running
    `ddtool auth login --datacenter us1.ddbuild.io` on new bridge connect / reconnect, and
    records the bridge tty in `@ws_bridge_tty` so subsequent session switches can target
    this exact remote client in place.
    """
    target = _single_quote(f"={session_name}")
    opt = _single_quote(REMOTE_TTY_OPTION)
    auth_cmd = _single_quote(
        'PATH="$HOME/.nix-profile/bin:/opt/dogbrew/bin:$PATH" '
        f'ddtool auth login --datacenter {DEFAULT_DDTOOL_DATACENTER}; exec "${{SHELL:-/bin/sh}}"'
    )
    return _wrap_posix_sh(
        f"{REMOTE_TMUX_PREAMBLE}; "
        f"TARGET={target}; "
        f'"$T" set-option -g {opt} "$(tty)" 2>/dev/null || true; '
        f'"$T" kill-window -t "$TARGET:auth" 2>/dev/null || true; '
        f'"$T" new-window -t "$TARGET" -n auth {auth_cmd}; '
        f'exec "$T" attach-session -t "$TARGET"'
    )


def remote_switch_client_cmd(session_name: str) -> str:
    """Build the remote shell snippet that switches our attached workspace client to a session.

    Targets the tty recorded in `@ws_bridge_tty` when that client is still attached,
    falling back to the most recently active attached client. Exits with
    `NO_REMOTE_CLIENT_EXIT` (2) if no remote client is attached at all.
    """
    target = _single_quote(f"={session_name}")
    opt = _single_quote(REMOTE_TTY_OPTION)
    return _wrap_posix_sh(
        f"{REMOTE_TMUX_PREAMBLE}; "
        f"TARGET={target}; "
        f'C=$("$T" show-option -gv {opt} 2>/dev/null || true); '
        f'if [ -n "$C" ] && "$T" list-clients -F \'#{{client_tty}}\' 2>/dev/null | grep -qxF "$C"; then '
        f'  "$T" switch-client -c "$C" -t "$TARGET"; '
        f"else "
        f'  C=$("$T" list-clients -F \'#{{client_activity}} #{{client_tty}}\' 2>/dev/null '
        f'    | sort -rn | head -n1 | cut -d" " -f2-); '
        f'  if [ -n "$C" ]; then '
        f'    "$T" set-option -g {opt} "$C" 2>/dev/null || true; '
        f'    "$T" switch-client -c "$C" -t "$TARGET"; '
        f"  else "
        f"    exit {NO_REMOTE_CLIENT_EXIT}; "
        f"  fi; "
        f"fi"
    )


def local_bridge_shell_cmd(ssh_host: str, session_name: str) -> list[str]:
    """Command run inside a local bridge tmux session.

    Keeps `~/.ssh/config`'s normal `ProxyCommand` (`workspaces resume-if-paused`) as well
    as 00-common.config (ForwardAgent, daemon.sock, ControlMaster) and 02-broker.config
    (127.0.0.1:9077), so future `workspaces-ssh-cert-only` cert refresh and auto-resume
    keep working on interactive connects. Only unsets `WS_TMUX` so `01-auth.config` does
    not override the chosen target session.

    Clean detaches (rc == 0) exit immediately so the bridge session closes cleanly.
    Unexpected SSH errors (rc != 0) pause so the user can read the error message.
    """
    remote_cmd = remote_attach_cmd(session_name)
    ssh_invocation = (
        f"env -u WS_TMUX ssh -t {shlex.quote(ssh_host)} {shlex.quote(remote_cmd)}"
    )
    script = (
        f"{ssh_invocation}; "
        "rc=$?; "
        'if [ "$rc" -ne 0 ]; then '
        '  printf "\\n[tmux-workspaces] ssh to %s exited with status %s. Press Enter to close." '
        f"{shlex.quote(ssh_host)} \"$rc\"; "
        "  read -r _; "
        "fi"
    )
    return ["sh", "-c", script]
