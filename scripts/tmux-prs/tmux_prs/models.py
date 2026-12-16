"""Pull request domain model and ANSI fzf row formatting."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

ANSI_RESET = "\033[0m"
ANSI_DIM = "\033[2m"
ANSI_RED = "\033[31m"
ANSI_GREEN = "\033[32m"
ANSI_YELLOW = "\033[33m"
ANSI_CYAN = "\033[36m"


def _sanitize_field(value: str) -> str:
    return value.replace("\t", " ").replace("\n", " ").replace("\r", " ")


def format_relative_age(iso_timestamp: str, *, now: datetime | None = None) -> str:
    """Format an ISO-8601 UTC timestamp like `2026-12-15T14:22:00Z` into a short age."""
    if not iso_timestamp:
        return ""
    try:
        parsed = datetime.fromisoformat(iso_timestamp.replace("Z", "+00:00"))
    except ValueError:
        return ""
    ref = now or datetime.now(timezone.utc)
    seconds = max(0, int((ref - parsed).total_seconds()))
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h"
    days = hours // 24
    if days < 30:
        return f"{days}d"
    months = days // 30
    return f"{months}mo"


@dataclass(frozen=True)
class PullRequest:
    """Normalized active GitHub pull request."""

    repo: str  # e.g. "ddoghq/web-ui"
    number: int
    title: str
    url: str
    is_draft: bool = False
    updated_at: str = ""
    head_ref: str = ""
    review_decision: str = ""  # APPROVED | CHANGES_REQUESTED | REVIEW_REQUIRED | ""
    ci_state: str = ""  # SUCCESS | FAILURE | ERROR | PENDING | EXPECTED | ""
    account: str = ""

    def _state_badge(self) -> str:
        if self.is_draft:
            return f"{ANSI_DIM}DRAFT{ANSI_RESET}"
        return f"{ANSI_GREEN}OPEN {ANSI_RESET}"

    def _ci_badge(self) -> str:
        state = self.ci_state.upper()
        if state == "SUCCESS":
            return f"{ANSI_GREEN}✓CI{ANSI_RESET}"
        if state in ("FAILURE", "ERROR"):
            return f"{ANSI_RED}✗CI{ANSI_RESET}"
        if state in ("PENDING", "EXPECTED"):
            return f"{ANSI_YELLOW}●CI{ANSI_RESET}"
        return f"{ANSI_DIM}·CI{ANSI_RESET}"

    def _review_badge(self) -> str:
        decision = self.review_decision.upper()
        if decision == "APPROVED":
            return f"{ANSI_GREEN}✓Appr{ANSI_RESET}"
        if decision == "CHANGES_REQUESTED":
            return f"{ANSI_RED}!Chgd{ANSI_RESET}"
        if decision == "REVIEW_REQUIRED":
            return f"{ANSI_YELLOW}○Rev {ANSI_RESET}"
        return f"{ANSI_DIM}·    {ANSI_RESET}"

    def format_display(self, *, now: datetime | None = None) -> str:
        """Render the scannable ANSI column shown in fzf."""
        ref = f"[{self.repo}#{self.number}]"
        age = format_relative_age(self.updated_at, now=now)
        age_part = f"  {ANSI_DIM}{age}{ANSI_RESET}" if age else ""
        return (
            f"{ANSI_CYAN}{ref:<34}{ANSI_RESET} "
            f"{self._state_badge()} {self._ci_badge()} {self._review_badge()}  "
            f"{self.title}{age_part}"
        )

    def to_fzf_line(self, *, now: datetime | None = None) -> str:
        """Serialize as a 4-field tab-delimited line (`--with-nth=4`)."""
        return "\t".join(
            [
                _sanitize_field(self.url),
                _sanitize_field(self.repo),
                str(self.number),
                _sanitize_field(self.format_display(now=now)),
            ]
        )

    @staticmethod
    def url_from_fzf_line(line: str) -> str:
        parts = line.rstrip("\r\n").split("\t")
        if not parts or not parts[0].startswith(("http://", "https://")):
            raise ValueError(f"Invalid PR selection line: {line!r}")
        return parts[0]
