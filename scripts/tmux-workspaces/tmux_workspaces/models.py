"""Domain models and fzf row serialization for tmux-workspaces."""

from __future__ import annotations

from dataclasses import dataclass

ANSI_RESET = "\033[0m"
ANSI_DIM = "\033[2m"
ANSI_RED = "\033[31m"
ANSI_GREEN = "\033[32m"
ANSI_YELLOW = "\033[33m"
ANSI_CYAN = "\033[36m"

BRIDGE_OPTION = "@ws_bridge"
REMOTE_TTY_OPTION = "@ws_bridge_tty"

ACTION_DDTOOL_LOGIN = "ddtool-login"
DEFAULT_DDTOOL_DATACENTER = "us1.ddbuild.io"
DEFAULT_REMOTE_SESSION = "scratch"


def _sanitize_field(value: str) -> str:
    """Ensure tab-delimited fzf fields never contain embedded tabs or newlines."""
    return value.replace("\t", " ").replace("\n", " ").replace("\r", " ")


@dataclass(frozen=True)
class Workspace:
    """An active Datadog workspace returned by `workspaces list --json`."""

    name: str
    location: str = "remote"

    @property
    def ssh_host(self) -> str:
        prefix = "local" if self.location == "local" else "workspace"
        return f"{prefix}-{self.name}"


@dataclass(frozen=True)
class LocalBridge:
    """Metadata for a local tmux session hosting an SSH connection to a workspace."""

    workspace: str
    session_id: str
    session_name: str
    pane_id: str = ""
    pane_dead: bool = False


@dataclass(frozen=True)
class Session:
    """A single selectable tmux session (either local or on a workspace)."""

    source: str  # "local" or workspace name (e.g. "tausman5")
    name: str
    windows: int = 0
    attached: bool = False
    activity: int = 0
    ssh_host: str = ""
    bridge_live: bool = False

    @property
    def is_local(self) -> bool:
        return self.source == "local"

    @property
    def kind(self) -> str:
        return "local" if self.is_local else "remote"

    @property
    def label(self) -> str:
        return f"[{self.source}]{self.name}"

    def format_display(self) -> str:
        """Render the ANSI display column shown inside fzf."""
        color = ANSI_CYAN if self.is_local else ANSI_YELLOW
        prefix = f"{color}[{self.source}]{ANSI_RESET}"

        meta_parts: list[str] = []
        if self.windows > 0:
            meta_parts.append(f"{ANSI_DIM}({self.windows}w){ANSI_RESET}")
        if self.attached:
            meta_parts.append(f"{ANSI_GREEN}●{ANSI_RESET}")
        elif self.bridge_live:
            meta_parts.append(f"{ANSI_DIM}○{ANSI_RESET}")

        suffix = f"  {' '.join(meta_parts)}" if meta_parts else ""
        return f"{prefix}{self.name}{suffix}"

    def to_fzf_line(self) -> str:
        """Serialize as a 5-field tab-delimited line for fzf (`--with-nth=5`)."""
        return "\t".join(
            [
                self.kind,
                _sanitize_field(self.source),
                _sanitize_field(self.ssh_host),
                _sanitize_field(self.name),
                _sanitize_field(self.format_display()),
            ]
        )


@dataclass(frozen=True)
class ActionRow:
    """A selectable non-session action row rendered in fzf (e.g. local ddtool login)."""

    action: str
    message: str

    def format_display(self) -> str:
        return f"{ANSI_RED}[auth]{ANSI_RESET} {self.message}"

    def to_fzf_line(self) -> str:
        return "\t".join(
            [
                "action",
                _sanitize_field(self.action),
                "",
                _sanitize_field(self.action),
                _sanitize_field(self.format_display()),
            ]
        )


@dataclass(frozen=True)
class EmptyWorkspaceRow:
    """Selectable row for a provisioned workspace that currently has no running tmux sessions."""

    workspace: Workspace
    default_session: str = DEFAULT_REMOTE_SESSION

    def format_display(self) -> str:
        return (
            f"{ANSI_YELLOW}[{self.workspace.name}]{ANSI_RESET}"
            f"{ANSI_DIM}(no tmux sessions — Enter to open '{self.default_session}'){ANSI_RESET}"
        )

    def to_fzf_line(self) -> str:
        return "\t".join(
            [
                "create",
                _sanitize_field(self.workspace.name),
                _sanitize_field(self.workspace.ssh_host),
                _sanitize_field(self.default_session),
                _sanitize_field(self.format_display()),
            ]
        )


@dataclass(frozen=True)
class Selection:
    """Parsed selection returned from fzf."""

    kind: str  # "local" | "remote" | "create" | "action"
    source: str  # "local" | workspace name | action id
    ssh_host: str
    session_name: str

    @property
    def is_local(self) -> bool:
        return self.kind == "local"

    @property
    def is_create(self) -> bool:
        return self.kind == "create"

    @property
    def is_action(self) -> bool:
        return self.kind == "action"

    @classmethod
    def from_fzf_line(cls, line: str) -> "Selection":
        parts = line.rstrip("\r\n").split("\t")
        if len(parts) < 4:
            raise ValueError(f"Invalid selection line (expected >=4 tab fields): {line!r}")
        kind, source, ssh_host, session_name = parts[0], parts[1], parts[2], parts[3]
        if kind not in ("local", "remote", "create", "action") or not source or not session_name:
            raise ValueError(f"Malformed selection fields: {parts[:4]!r}")
        return cls(
            kind=kind,
            source=source,
            ssh_host=ssh_host,
            session_name=session_name,
        )
