{ config, ... }:
{
  # The shared bundle every host gets, regardless of role or platform.
  imports = [
    ../modules/core.nix
    ../modules/git.nix
    ../modules/bazel.nix
    ../modules/zsh.nix
    ../modules/tmux.nix
    ../modules/neovim.nix
    ../modules/jj.nix
    ../modules/claude.nix
    ../modules/antigravity.nix
    ../modules/codex.nix
    ../modules/pi.nix
    ../modules/dev.nix
    ../modules/nodejs.nix
    ../modules/ssh.nix
  ];

  # `liveLink` — an out-of-store symlink to the working copy in ~/dotfiles: the deployed
  # location points at the real repo file, so it's editable in place, tools can write to
  # it, and changes show up directly as git diffs (no `home-manager switch` after edits).
  # Used instead of read-only /nix/store copies (which break anything that writes to the
  # file: gitconfig, claude settings, jj config, lazy-lock, etc.).
  #
  # Published via _module.args so every module can take it as a plain argument
  # (`{ liveLink, ... }:`) without redefining it. The ~/dotfiles path is derived from
  # home.homeDirectory, which each host file sets.
  # `profileName` - a variable that is used to use different configurations for zshrc files
  _module.args = {
    liveLink = path:
      config.lib.file.mkOutOfStoreSymlink "${config.home.homeDirectory}/dotfiles/${path}";
    profileName = "default";
  };
}
