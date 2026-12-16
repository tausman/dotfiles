"""Fetch active GitHub pull requests across all authenticated `gh` accounts."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import cache
from .models import PullRequest

PR_SEARCH_GRAPHQL = """query($q: String!) {
  search(query: $q, type: ISSUE, first: 100) {
    nodes {
      ... on PullRequest {
        number
        title
        url
        isDraft
        updatedAt
        headRefName
        reviewDecision
        repository { nameWithOwner }
        commits(last: 1) {
          nodes {
            commit {
              statusCheckRollup { state }
            }
          }
        }
      }
    }
  }
}"""


def parse_gh_hosts_accounts(hosts_yaml: str, *, host: str = "github.com") -> list[str]:
    """Extract all authenticated usernames under `<host>:` from `~/.config/gh/hosts.yml`.

    Minimal stdlib parser (no PyYAML dependency): reads keys under `users:` and
    falls back to the single `user:` key if `users:` isn't present.
    """
    accounts: list[str] = []
    fallback_user = ""
    in_host = False
    in_users = False
    users_indent = -1

    for raw_line in hosts_yaml.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue

        indent = len(raw_line) - len(raw_line.lstrip(" "))
        stripped = raw_line.strip()

        if indent == 0:
            in_host = stripped == f"{host}:"
            in_users = False
            users_indent = -1
            continue

        if not in_host:
            continue

        if in_users:
            if indent <= users_indent:
                in_users = False
            else:
                match = re.match(r"^([A-Za-z0-9_.-]+):\s*$", stripped)
                if match:
                    acct = match.group(1)
                    if acct not in accounts:
                        accounts.append(acct)
                continue

        if stripped == "users:":
            in_users = True
            users_indent = indent
        elif stripped.startswith("user:"):
            val = stripped.split(":", 1)[1].strip().strip("'\"")
            if val:
                fallback_user = val

    if not accounts and fallback_user:
        accounts.append(fallback_user)
    return accounts


def discover_gh_accounts(hosts_path: str | None = None) -> list[str]:
    """Return all logged-in `github.com` accounts from `gh`'s config, or `[""]` for default."""
    path = hosts_path or os.path.join(
        os.environ.get("GH_CONFIG_DIR")
        or os.path.join(os.path.expanduser("~"), ".config", "gh"),
        "hosts.yml",
    )
    try:
        with open(path, "r", encoding="utf-8") as fh:
            accounts = parse_gh_hosts_accounts(fh.read())
            if accounts:
                return accounts
    except OSError:
        pass
    return [""]


def parse_graphql_prs(raw_json: str, *, account: str = "") -> list[PullRequest]:
    """Parse GitHub GraphQL search response into PullRequest models."""
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError:
        return []

    nodes = payload.get("data", {}).get("search", {}).get("nodes", [])
    if not isinstance(nodes, list):
        return []

    prs: list[PullRequest] = []
    for node in nodes:
        if not isinstance(node, dict) or not node.get("url"):
            continue
        repo = (node.get("repository") or {}).get("nameWithOwner", "")
        number = node.get("number")
        title = node.get("title", "")
        if not repo or not isinstance(number, int):
            continue

        ci_state = ""
        commits = (node.get("commits") or {}).get("nodes") or []
        if commits and isinstance(commits[0], dict):
            commit_obj = commits[0].get("commit") or {}
            rollup = commit_obj.get("statusCheckRollup") or {}
            if isinstance(rollup, dict) and rollup.get("state"):
                ci_state = str(rollup["state"])

        prs.append(
            PullRequest(
                repo=repo,
                number=number,
                title=str(title),
                url=str(node["url"]),
                is_draft=bool(node.get("isDraft", False)),
                updated_at=str(node.get("updatedAt", "")),
                head_ref=str(node.get("headRefName", "")),
                review_decision=str(node.get("reviewDecision") or ""),
                ci_state=ci_state,
                account=account,
            )
        )
    return prs


def _token_for_account(account: str, *, timeout: float = 5.0) -> str | None:
    """Resolve an OAuth token for `account` via `gh auth token --user` without switching accounts."""
    if not account:
        return None
    try:
        res = subprocess.run(
            ["gh", "auth", "token", "--user", account],
            text=True,
            capture_output=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    token = res.stdout.strip()
    return token or None


def search_query_for_mode(mode: str) -> str:
    if mode == "review-requested":
        return "is:pr is:open review-requested:@me sort:updated-desc"
    return "is:pr is:open author:@me sort:updated-desc"


def fetch_prs_for_account(
    account: str,
    *,
    mode: str = "authored",
    timeout: float = 15.0,
    verbose: bool = False,
) -> list[PullRequest]:
    """Run one GraphQL search for a single `gh` account."""
    env = os.environ.copy()
    if account:
        token = _token_for_account(account)
        if not token:
            if verbose:
                print(f"[tmux-prs] could not get gh token for {account}", file=sys.stderr)
            return []
        env["GH_TOKEN"] = token

    cmd = [
        "gh",
        "api",
        "graphql",
        "-f",
        f"query={PR_SEARCH_GRAPHQL}",
        "-f",
        f"q={search_query_for_mode(mode)}",
    ]
    try:
        res = subprocess.run(
            cmd,
            text=True,
            capture_output=True,
            timeout=timeout,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        if verbose:
            print(f"[tmux-prs] gh query failed for {account or 'default'}: {exc}", file=sys.stderr)
        return []

    if res.returncode != 0:
        if verbose and res.stderr.strip():
            print(
                f"[tmux-prs] gh query error for {account or 'default'}: {res.stderr.strip()}",
                file=sys.stderr,
            )
        return []

    return parse_graphql_prs(res.stdout, account=account)


def fetch_all_prs(
    *,
    mode: str = "authored",
    accounts: list[str] | None = None,
    save_to_cache: bool = True,
    verbose: bool = False,
) -> list[PullRequest]:
    """Query all authenticated GitHub accounts in parallel, deduplicate, sort, and cache."""
    targets = accounts if accounts is not None else discover_gh_accounts()
    if not targets:
        return []

    seen: dict[str, PullRequest] = {}
    workers = max(1, min(4, len(targets)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(fetch_prs_for_account, acct, mode=mode, verbose=verbose): acct
            for acct in targets
        }
        for future in as_completed(futures):
            try:
                for pr in future.result():
                    seen.setdefault(pr.url, pr)
            except Exception as exc:
                if verbose:
                    print(f"[tmux-prs] error fetching PRs: {exc}", file=sys.stderr)

    prs = sorted(seen.values(), key=lambda p: p.updated_at, reverse=True)
    if save_to_cache:
        cache.save_cache(prs, mode=mode)
    return prs
