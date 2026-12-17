"""Command-line interface and streaming fzf picker for tmux-workspaces."""

from __future__ import annotations

import argparse
import http.client
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

from . import cache
from .connect import (
    connect_local,
    connect_remote,
    connect_selection,
    create_and_connect_local,
    create_and_connect_remote,
)
from .discovery import (
    ProbeTracker,
    available_workspaces,
    fetch_remote_state,
    iter_all_sessions,
    list_active_workspaces,
    list_active_workspaces_result,
    load_cached_items,
)
from .models import (
    ACTION_DDTOOL_LOGIN,
    ANSI_CYAN,
    ANSI_RESET,
    ANSI_YELLOW,
    DEFAULT_DDTOOL_DATACENTER,
    Selection,
    Workspace,
)

DEFAULT_DDTOOL_FALLBACK = "/opt/dogbrew/bin/ddtool"


def _find_ddtool_bin() -> str | None:
    found = shutil.which("ddtool")
    if found:
        return found
    if os.access(DEFAULT_DDTOOL_FALLBACK, os.X_OK):
        return DEFAULT_DDTOOL_FALLBACK
    return None


def run_local_ddtool_login(*, verbose: bool = False) -> bool:
    """Force a fresh vaultless Ticino + Vault login via ddtool, then verify workspaces list.

    Passes `DDTOOL_ENABLE_VAULTLESS_AUTH=true`, `--mode=auth-code`, and `--force` so
    ddtool actually refreshes the Ticino session used by `rapid-devex-workspaces`
    instead of exiting 0 early on a cached legacy Vault credential.
    """
    ddtool_bin = _find_ddtool_bin()
    if not ddtool_bin:
        print("[tmux-workspaces] ddtool not found on PATH.", file=sys.stderr)
        input("Press Enter to continue...")
        return False

    cmd = [
        ddtool_bin,
        "auth",
        "login",
        "--mode=auth-code",
        f"--datacenter={DEFAULT_DDTOOL_DATACENTER}",
        "--force",
    ]
    env = os.environ.copy()
    env["DDTOOL_ENABLE_VAULTLESS_AUTH"] = "true"
    print(
        f"[tmux-workspaces] Running `DDTOOL_ENABLE_VAULTLESS_AUTH=true ddtool auth login "
        f"--mode=auth-code --datacenter={DEFAULT_DDTOOL_DATACENTER} --force`..."
    )
    result = subprocess.run(cmd, env=env)
    if result.returncode != 0:
        print(
            f"\n[tmux-workspaces] ddtool auth login exited with status {result.returncode}.",
            file=sys.stderr,
        )
        input("Press Enter to return to picker...")
        return False

    ws_check = list_active_workspaces_result(verbose=verbose)
    if ws_check.failed:
        print(
            f"\n[tmux-workspaces] workspaces list still failed after login: {ws_check.reason}",
            file=sys.stderr,
        )
        input("Press Enter to return to picker...")
        return False
    return True


def _self_list_command(*, cached: bool = False, verbose: bool = False) -> str:
    """Build the shell command fzf invokes on reload."""
    # Prefer the installed wrapper binary when on PATH; fall back to `python3 -m`.
    if shutil.which("tmux-workspaces"):
        base = "tmux-workspaces"
    else:
        base = f"{shlex.quote(sys.executable)} -m tmux_workspaces"
    parts = [base, "list"]
    if cached:
        parts.append("--cached")
    if verbose:
        parts.append("--verbose")
    return " ".join(parts)


class _UnixHTTPConnection(http.client.HTTPConnection):
    """Minimal stdlib HTTP-over-Unix-domain-socket client for `fzf --listen`."""

    def __init__(self, socket_path: str, timeout: float = 2.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def _post_fzf_action(socket_path: str, action: str) -> bool:
    """Send an action (e.g. `reload-sync(...)`) to a running `fzf --listen-unsafe` socket."""
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        if os.path.exists(socket_path):
            break
        time.sleep(0.02)
    try:
        conn = _UnixHTTPConnection(socket_path, timeout=2.0)
        try:
            conn.request("POST", "/", body=action.encode("utf-8"))
            resp = conn.getresponse()
            resp.read()
            return 200 <= resp.status < 300
        finally:
            conn.close()
    except OSError:
        return False


def cmd_list(*, cached: bool = False, verbose: bool = False) -> int:
    """Stream tab-delimited fzf rows for all local and workspace sessions."""
    tracker = ProbeTracker()
    try:
        if cached:
            loaded = load_cached_items()
            if loaded is not None:
                items, _ = loaded
                for item in items:
                    sys.stdout.write(item.to_fzf_line() + "\n")
                sys.stdout.flush()
                return 0

        for session in iter_all_sessions(tracker=tracker, verbose=verbose):
            sys.stdout.write(session.to_fzf_line() + "\n")
            sys.stdout.flush()
    except BrokenPipeError:
        tracker.cancel_all()
        # Prevent Python's shutdown flush from printing "BrokenPipeError" to stderr.
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)
        return 0
    except KeyboardInterrupt:
        tracker.cancel_all()
        return 130
    return 0


def _parse_expect_output(raw_out: str) -> tuple[str, str]:
    """Split `fzf --expect=...` output into `(key, chosen_line)`."""
    lines = raw_out.splitlines()
    if not lines:
        return "", ""
    key = lines[0].strip()
    chosen = lines[1].strip() if len(lines) >= 2 else ""
    return key, chosen


def _pick_new_session_target(workspaces: list[Workspace]) -> tuple[str, str] | None:
    """Open an fzf chooser for `[local]` + every active workspace. Returns `(source, ssh_host)`."""
    rows = [f"local\t\t{ANSI_CYAN}[local]{ANSI_RESET}"]
    for ws in sorted(workspaces, key=lambda w: w.name):
        rows.append(f"{ws.name}\t{ws.ssh_host}\t{ANSI_YELLOW}[{ws.name}]{ANSI_RESET}")

    fzf_cmd = [
        "fzf",
        "--ansi",
        "--delimiter=\t",
        "--with-nth=3",
        "--layout=reverse",
        "--border=none",
        "--prompt=target> ",
        "--header=Select workspace (or local) for new session  |  Esc: back",
    ]
    proc = subprocess.run(
        fzf_cmd,
        input="\n".join(rows) + "\n",
        text=True,
        stdout=subprocess.PIPE,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    parts = proc.stdout.strip().split("\t")
    if len(parts) < 2 or not parts[0]:
        return None
    return parts[0], parts[1]


def _prompt_new_session(*, client: str | None = None, verbose: bool = False) -> bool:
    """Interactive two-step flow: pick workspace/local, prompt for name, create & connect.

    Returns True when a session was created and connected, or False if the user cancelled
    (so the caller can return smoothly to the main session picker).
    """
    target = _pick_new_session_target(available_workspaces(verbose=verbose))
    if target is None:
        return False

    source, ssh_host = target
    try:
        raw_name = input(f"New session name on [{source}] (empty to cancel): ").strip()
    except (EOFError, KeyboardInterrupt):
        return False

    if not raw_name:
        return False

    if source == "local":
        create_and_connect_local(raw_name, client=client)
    else:
        create_and_connect_remote(source, ssh_host, raw_name, client=client)
    return True


def _pick_once(*, verbose: bool = False) -> tuple[int, str, str]:
    """Run one fzf invocation and return `(exit_code, expect_key, chosen_line)`.

    When a remote session cache exists, renders local + cached remote sessions
    immediately (~10ms) and probes live state in the background for this invocation
    only, posting `reload-sync` to fzf's private Unix socket only if anything changed.
    """
    reload_live_cmd = _self_list_command(cached=False, verbose=verbose)
    reload_cached_cmd = _self_list_command(cached=True, verbose=verbose)
    cached_bundle = load_cached_items()

    fzf_cmd = [
        "fzf",
        "--ansi",
        "--delimiter=\t",
        "--with-nth=5",
        "--layout=reverse",
        "--border=none",
        "--expect=ctrl-o",
        "--prompt=session> ",
        "--header=Enter: connect  |  Ctrl-O: new session  |  Ctrl-R: refresh  |  Esc: cancel",
        f"--bind=ctrl-r:reload({reload_live_cmd})",
    ]

    tracker = ProbeTracker()

    if cached_bundle is not None:
        cached_items, cached_remote = cached_bundle
        initial_fp = cache.remote_fingerprint(
            cached_remote.sessions,
            cached_remote.auth_failed,
            workspaces=cached_remote.workspaces,
        )
        with tempfile.TemporaryDirectory(prefix="tmux-ws-fzf-") as sock_dir:
            sock_path = os.path.join(sock_dir, "fzf.sock")
            fzf_cmd.append(f"--listen-unsafe={sock_path}")

            proc = subprocess.Popen(
                fzf_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            assert proc.stdin is not None
            try:
                for item in cached_items:
                    proc.stdin.write(item.to_fzf_line() + "\n")
                proc.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

            def _refresh_in_background() -> None:
                remote_sessions, remote_workspaces, auth_failed = fetch_remote_state(
                    tracker=tracker, verbose=verbose
                )
                if tracker.cancelled:
                    return
                fresh_fp = cache.remote_fingerprint(
                    remote_sessions, auth_failed, workspaces=remote_workspaces
                )
                if fresh_fp != initial_fp:
                    _post_fzf_action(sock_path, f"reload-sync({reload_cached_cmd})")

            refresher = threading.Thread(target=_refresh_in_background, daemon=True)
            refresher.start()

            try:
                assert proc.stdout is not None
                raw_out = proc.stdout.read()
                exit_code = proc.wait()
            finally:
                tracker.cancel_all()
                refresher.join(timeout=0.5)

            key, chosen_line = _parse_expect_output(raw_out)
            return exit_code, key, chosen_line

    # Cold start (no cache yet): stream live local + remote sessions directly into fzf.
    proc = subprocess.Popen(
        fzf_cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )

    def _feed_fzf() -> None:
        assert proc.stdin is not None
        try:
            for item in iter_all_sessions(tracker=tracker, verbose=verbose):
                if tracker.cancelled:
                    break
                proc.stdin.write(item.to_fzf_line() + "\n")
                proc.stdin.flush()
        except (BrokenPipeError, ValueError, OSError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    feeder = threading.Thread(target=_feed_fzf, daemon=True)
    feeder.start()

    try:
        assert proc.stdout is not None
        raw_out = proc.stdout.read()
        exit_code = proc.wait()
    finally:
        # Cancel any still-running SSH probes immediately once fzf exits.
        tracker.cancel_all()
        feeder.join(timeout=0.5)

    key, chosen_line = _parse_expect_output(raw_out)
    return exit_code, key, chosen_line


def cmd_pick(*, client: str | None = None, verbose: bool = False) -> int:
    """Open an interactive streaming fzf picker and connect to the chosen session."""
    while True:
        exit_code, key, chosen_line = _pick_once(verbose=verbose)

        if key == "ctrl-o":
            if _prompt_new_session(client=client, verbose=verbose):
                return 0
            continue

        # fzf returns 130 on Esc/Ctrl-C and 1 on empty match; both are normal cancellations.
        if exit_code in (1, 130) or not chosen_line:
            return 0
        if exit_code != 0:
            print(f"[tmux-workspaces] fzf exited with status {exit_code}", file=sys.stderr)
            return exit_code

        selection = Selection.from_fzf_line(chosen_line)
        if selection.is_action:
            if selection.source == ACTION_DDTOOL_LOGIN:
                if run_local_ddtool_login(verbose=verbose):
                    cache.clear_remote_cache()
                continue
            return 0

        connect_selection(selection, client=client)
        return 0


def cmd_new(
    source: str,
    session_name: str,
    *,
    client: str | None = None,
    verbose: bool = False,
) -> int:
    """Create a new session on local tmux or a workspace and connect to it."""
    if source == "local":
        create_and_connect_local(session_name, client=client)
        return 0

    ssh_host = f"workspace-{source}"
    for ws in available_workspaces(verbose=verbose):
        if ws.name == source:
            ssh_host = ws.ssh_host
            break

    create_and_connect_remote(source, ssh_host, session_name, client=client)
    return 0


def cmd_connect(
    source: str,
    session_name: str,
    *,
    client: str | None = None,
    verbose: bool = False,
) -> int:
    """Connect directly to a named local or workspace session."""
    if source == "local":
        connect_local(session_name, client=client)
        return 0

    ssh_host = f"workspace-{source}"
    for ws in list_active_workspaces(verbose=verbose):
        if ws.name == source:
            ssh_host = ws.ssh_host
            break

    connect_remote(source, ssh_host, session_name, client=client)
    return 0


def build_parser() -> argparse.ArgumentParser:
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument(
        "--client",
        default=argparse.SUPPRESS,
        help="Target local tmux client tty for switch-client.",
    )
    sub_common.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print probe diagnostics to stderr.",
    )

    parser = argparse.ArgumentParser(
        prog="tmux-workspaces",
        description="Pick and connect to tmux sessions across local tmux and active workspaces.",
    )
    parser.add_argument(
        "--client",
        default=None,
        help="Target local tmux client tty for switch-client.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print probe diagnostics to stderr.",
    )

    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser(
        "pick", parents=[sub_common], help="Open the interactive fzf picker (default)."
    )
    list_parser = subparsers.add_parser(
        "list", parents=[sub_common], help="Print tab-delimited fzf rows to stdout."
    )
    list_parser.add_argument(
        "--cached",
        action="store_true",
        help="Return live local sessions + cached remote sessions immediately.",
    )

    connect_parser = subparsers.add_parser(
        "connect",
        parents=[sub_common],
        help="Directly connect to a local or workspace session.",
    )
    connect_parser.add_argument("source", help="'local' or a workspace name (e.g. tausman5).")
    connect_parser.add_argument("session", help="Target tmux session name.")

    new_parser = subparsers.add_parser(
        "new",
        parents=[sub_common],
        help="Create a new tmux session on local or a workspace and connect to it.",
    )
    new_parser.add_argument("source", help="'local' or a workspace name (e.g. tausman5).")
    new_parser.add_argument("session", help="New tmux session name.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command or "pick"

    try:
        if command == "list":
            return cmd_list(cached=getattr(args, "cached", False), verbose=args.verbose)
        if command == "connect":
            return cmd_connect(
                args.source, args.session, client=args.client, verbose=args.verbose
            )
        if command == "new":
            return cmd_new(
                args.source, args.session, client=args.client, verbose=args.verbose
            )
        return cmd_pick(client=args.client, verbose=args.verbose)
    except Exception as exc:
        print(f"[tmux-workspaces] error: {exc}", file=sys.stderr)
        return 1
