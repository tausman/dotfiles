{ pkgs, liveLink, ... }:
{
  nixpkgs.config.allowUnfree = true;
  home.packages = with pkgs; [
    antigravity-cli
    antigravity-ide
  ];

  # Link only the managed files (never all of ~/.gemini or ~/.gemini/antigravity-cli,
  # which hold runtime state: OAuth tokens, sessions, artifacts, builtin skills, logs).
  # agy writes settings.json via atomic rename (/config, /model), which replaces the
  # symlink with a regular file; force = true restores the liveLink on rebuild instead
  # of colliding with a stale .before-home-manager backup.
  home.file.".gemini/antigravity-cli/settings.json" = {
    source = liveLink "antigravity/.gemini/antigravity-cli/settings.json";
    force = true;
  };

  # Global instructions. Antigravity (both CLI and IDE) reads ~/.gemini/GEMINI.md
  # (never ~/.claude/CLAUDE.md). Point it at the same live-linked file as claude.nix,
  # codex.nix, and pi.nix so all harnesses share one set of global instructions.
  home.file.".gemini/GEMINI.md".source = liveLink "claude/.claude/CLAUDE.md";
}
