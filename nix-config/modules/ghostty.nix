{ liveLink, ... }:
{
  # Shared settings and themes, not the Ghostty application.
  # darwin.nix installs the app through Homebrew; linux-desktop.nix installs pkgs.ghostty.
  # The font it references (Hack Nerd Font Mono) is supplied by modules/alacritty.nix,
  # which every GUI host imports alongside this.
  home.file.".config/ghostty".source = liveLink "config/.config/ghostty";
}
