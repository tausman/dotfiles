{ pkgs, liveLink, ... }:
{
  home.packages = [ pkgs.codex ];

  # Global instructions. Codex reads ~/.codex/AGENTS.md (never ~/.claude/CLAUDE.md).
  # Point it at the same live-linked file as claude.nix and pi.nix so all three
  # harnesses share one set of global instructions without drifting.
  home.file.".codex/AGENTS.md" = {
    source = liveLink "claude/.claude/CLAUDE.md";
    force = true;
  };
}
