"""Lightweight atomic disk cache for GitHub PR listings."""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass, field

from .models import PullRequest

CACHE_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class CachedPRState:
    prs: list[PullRequest] = field(default_factory=list)
    updated_at: float = 0.0


def cache_dir() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache"
    )
    return os.path.join(base, "tmux-prs")


def cache_file_path(mode: str = "authored") -> str:
    safe_mode = "review-requested" if mode == "review-requested" else "authored"
    return os.path.join(cache_dir(), f"prs-{safe_mode}.json")


def pr_fingerprint(
    prs: list[PullRequest],
) -> tuple[tuple[str, str, bool, str, str, str], ...]:
    """Canonical key for detecting whether a live refresh changed the PR list."""
    return tuple(
        (pr.url, pr.title, pr.is_draft, pr.review_decision, pr.ci_state, pr.updated_at)
        for pr in prs
    )


def load_cache(mode: str = "authored", *, path: str | None = None) -> CachedPRState | None:
    target = path or cache_file_path(mode)
    try:
        with open(target, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None

    if not isinstance(payload, dict) or payload.get("version") != CACHE_SCHEMA_VERSION:
        return None

    raw_prs = payload.get("prs", [])
    if not isinstance(raw_prs, list):
        return None

    prs: list[PullRequest] = []
    for item in raw_prs:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        repo = item.get("repo")
        number = item.get("number")
        title = item.get("title")
        if (
            not isinstance(url, str)
            or not url
            or not isinstance(repo, str)
            or not isinstance(number, int)
            or not isinstance(title, str)
        ):
            continue
        prs.append(
            PullRequest(
                repo=repo,
                number=number,
                title=title,
                url=url,
                is_draft=bool(item.get("is_draft", False)),
                updated_at=str(item.get("updated_at", "")),
                head_ref=str(item.get("head_ref", "")),
                review_decision=str(item.get("review_decision", "")),
                ci_state=str(item.get("ci_state", "")),
                account=str(item.get("account", "")),
            )
        )

    return CachedPRState(prs=prs, updated_at=float(payload.get("updated_at", 0.0)))


def save_cache(
    prs: list[PullRequest],
    mode: str = "authored",
    *,
    path: str | None = None,
) -> None:
    target = path or cache_file_path(mode)
    parent = os.path.dirname(target)
    try:
        os.makedirs(parent, mode=0o700, exist_ok=True)
    except OSError:
        return

    payload = {
        "version": CACHE_SCHEMA_VERSION,
        "updated_at": time.time(),
        "prs": [
            {
                "repo": pr.repo,
                "number": pr.number,
                "title": pr.title,
                "url": pr.url,
                "is_draft": pr.is_draft,
                "updated_at": pr.updated_at,
                "head_ref": pr.head_ref,
                "review_decision": pr.review_decision,
                "ci_state": pr.ci_state,
                "account": pr.account,
            }
            for pr in prs
        ],
    }

    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=parent,
            prefix=".prs.",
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
