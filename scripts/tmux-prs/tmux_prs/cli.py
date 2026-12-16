"""CLI and instant-open floating fzf picker for active GitHub PRs."""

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
from .github import fetch_all_prs
from .models import PullRequest


def _self_list_command(*, mode: str = "authored", cached: bool = False, verbose: bool = False) -> str:
    if shutil.which("tmux-prs"):
        base = "tmux-prs"
    else:
        base = f"{shlex.quote(sys.executable)} -m tmux_prs"
    parts = [base, "list"]
    if mode == "review-requested":
        parts.append("--review-requested")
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


def open_urls(urls: list[str]) -> None:
    """Open one or more PR URLs in the user's default browser."""
    opener = shutil.which("open") or shutil.which("xdg-open")
    if not opener:
        for url in urls:
            print(url)
        return
    for url in urls:
        subprocess.run([opener, url], check=False)


def copy_urls(urls: list[str]) -> None:
    """Copy PR URL(s) to the system clipboard."""
    text = "\n".join(urls)
    if shutil.which("pbcopy"):
        subprocess.run(["pbcopy"], input=text, text=True, check=False)
    elif shutil.which("wl-copy"):
        subprocess.run(["wl-copy"], input=text, text=True, check=False)
    elif shutil.which("xclip"):
        subprocess.run(["xclip", "-selection", "clipboard"], input=text, text=True, check=False)
    else:
        print(text)


def cmd_list(*, mode: str = "authored", cached: bool = False, verbose: bool = False) -> int:
    """Print tab-delimited fzf rows for active PRs."""
    try:
        prs: list[PullRequest]
        if cached:
            loaded = cache.load_cache(mode=mode)
            prs = loaded.prs if loaded is not None else fetch_all_prs(mode=mode, verbose=verbose)
        else:
            prs = fetch_all_prs(mode=mode, verbose=verbose)

        for pr in prs:
            sys.stdout.write(pr.to_fzf_line() + "\n")
        sys.stdout.flush()
    except BrokenPipeError:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)
        return 0
    except KeyboardInterrupt:
        return 130
    return 0


def cmd_pick(*, mode: str = "authored", verbose: bool = False) -> int:
    """Open an interactive instant-load fzf picker and open selected PR(s) in browser."""
    reload_live_cmd = _self_list_command(mode=mode, cached=False, verbose=verbose)
    reload_cached_cmd = _self_list_command(mode=mode, cached=True, verbose=verbose)
    cached_state = cache.load_cache(mode=mode)

    fzf_cmd = [
        "fzf",
        "-m",
        "--ansi",
        "--delimiter=\t",
        "--with-nth=4",
        "--layout=reverse",
        "--border=none",
        "--expect=ctrl-y",
        "--prompt=pr> ",
        "--header=Enter: open in browser  |  Tab: multi-select  |  Ctrl-Y: copy URL  |  Ctrl-R: refresh",
        f"--bind=ctrl-r:reload({reload_live_cmd})",
    ]

    if cached_state is not None:
        initial_fp = cache.pr_fingerprint(cached_state.prs)
        with tempfile.TemporaryDirectory(prefix="tmux-prs-fzf-") as sock_dir:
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
                for pr in cached_state.prs:
                    proc.stdin.write(pr.to_fzf_line() + "\n")
                proc.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

            cancelled = threading.Event()

            def _refresh_in_background() -> None:
                fresh = fetch_all_prs(mode=mode, verbose=verbose)
                if cancelled.is_set():
                    return
                if cache.pr_fingerprint(fresh) != initial_fp:
                    _post_fzf_action(sock_path, f"reload-sync({reload_cached_cmd})")

            refresher = threading.Thread(target=_refresh_in_background, daemon=True)
            refresher.start()

            try:
                assert proc.stdout is not None
                raw_out = proc.stdout.read()
                exit_code = proc.wait()
            finally:
                cancelled.set()
                refresher.join(timeout=0.3)
    else:
        proc = subprocess.Popen(
            fzf_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )

        def _feed_live() -> None:
            assert proc.stdin is not None
            try:
                for pr in fetch_all_prs(mode=mode, verbose=verbose):
                    proc.stdin.write(pr.to_fzf_line() + "\n")
                    proc.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        feeder = threading.Thread(target=_feed_live, daemon=True)
        feeder.start()
        try:
            assert proc.stdout is not None
            raw_out = proc.stdout.read()
            exit_code = proc.wait()
        finally:
            feeder.join(timeout=0.3)

    if exit_code in (1, 130) or not raw_out.strip():
        return 0
    if exit_code != 0:
        print(f"[tmux-prs] fzf exited with status {exit_code}", file=sys.stderr)
        return exit_code

    lines = raw_out.splitlines()
    # First line is the `--expect` key (`""` for Enter, `"ctrl-y"` for Ctrl-Y).
    key = lines[0] if lines else ""
    selected_lines = [ln for ln in lines[1:] if ln.strip()]
    urls = [PullRequest.url_from_fzf_line(ln) for ln in selected_lines]
    if not urls:
        return 0

    if key == "ctrl-y":
        copy_urls(urls)
    else:
        open_urls(urls)
    return 0


def build_parser() -> argparse.ArgumentParser:
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument(
        "--review-requested",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Show PRs requesting your review instead of PRs you authored.",
    )
    sub_common.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print diagnostics to stderr.",
    )

    parser = argparse.ArgumentParser(
        prog="tmux-prs",
        description="View and open active GitHub PRs across all authenticated gh accounts.",
    )
    parser.add_argument(
        "--review-requested",
        action="store_true",
        help="Show PRs requesting your review instead of PRs you authored.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print diagnostics to stderr.",
    )

    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("pick", parents=[sub_common], help="Open interactive fzf picker (default).")
    list_parser = subparsers.add_parser(
        "list", parents=[sub_common], help="Print tab-delimited fzf rows to stdout."
    )
    list_parser.add_argument(
        "--cached",
        action="store_true",
        help="Read from disk cache immediately if available.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command or "pick"
    mode = "review-requested" if args.review_requested else "authored"

    try:
        if command == "list":
            return cmd_list(
                mode=mode,
                cached=getattr(args, "cached", False),
                verbose=args.verbose,
            )
        return cmd_pick(mode=mode, verbose=args.verbose)
    except Exception as exc:
        print(f"[tmux-prs] error: {exc}", file=sys.stderr)
        return 1
