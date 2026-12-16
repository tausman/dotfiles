{ pkgs, liveLink, ... }:
let
  tmuxWorkspaces = pkgs.writeShellApplication {
    name = "tmux-workspaces";
    # Keep host `ssh` and `/opt/dogbrew/bin/workspaces` on PATH instead of overriding
    # ssh with pkgs.openssh (macOS /usr/bin/ssh integrates with keychain & workspace configs).
    runtimeInputs = with pkgs; [
      python3
      fzf
      tmux
    ];
    text = ''
      export PYTHONPATH="${../../scripts/tmux-workspaces}''${PYTHONPATH:+:$PYTHONPATH}"
      exec python3 -B -m tmux_workspaces "$@"
    '';
  };
  tmuxPrs = pkgs.writeShellApplication {
    name = "tmux-prs";
    runtimeInputs = with pkgs; [
      python3
      fzf
      gh
    ];
    text = ''
      export PYTHONPATH="${../../scripts/tmux-prs}''${PYTHONPATH:+:$PYTHONPATH}"
      exec python3 -B -m tmux_prs "$@"
    '';
  };
in
{
  home.packages = with pkgs; [
    tmux
    tmuxWorkspaces
    tmuxPrs
    (writeScriptBin "tmux-sessionizer" (builtins.readFile ../../scripts/.local/bin/tmux-sessionizer))
    (writeScriptBin "tmux-bootstrap-session" (builtins.readFile ../../scripts/.local/bin/tmux-bootstrap-session))
    (writeScriptBin "tmux-place-pane" (builtins.readFile ../../scripts/.local/bin/tmux-place-pane))
  ];

  home.file.".config/tmux/dotfiles.tmux.conf".source = liveLink "tmux/.tmux.conf";
  home.file.".config/tmux-sessionizer/tmux-sessionizer.conf".source =
    liveLink "config/.config/tmux-sessionizer/tmux-sessionizer.conf";

  programs.tmux = {
    enable = true;

    plugins = with pkgs.tmuxPlugins; [
      # Per-plugin extraConfig is emitted BEFORE the plugin's run-shell, so these
      # options are set before each plugin loads and reads them.
      {
        plugin = vim-tmux-navigator;
        # When @prefix_alt is active (outer nested-tmux mode via M-A, grey status bar),
        # forward C-h/j/k/l/\ straight through to the inner tmux instead of switching
        # outer panes. Otherwise keep the default vim/fzf process check.
        extraConfig = ''
          set -g @vim_navigator_check "[ -n '#{@prefix_alt}' ] || ps -o state= -o comm= -t '#{pane_tty}' | grep -iqE '^[^TXZ ]+ +@vim_navigator_pattern$'"
        '';
      }
      {
        plugin = resurrect;
        extraConfig = ''
          set -g @resurrect-capture-pane-contents 'on'
          set -g @resurrect-save 'S'
          set -g @resurrect-restore 'R'
        '';
      }
      {
        plugin = continuum;
        extraConfig = ''
          set -g @continuum-restore 'on'
        '';
      }
      fzf-tmux-url
    ];

    extraConfig = ''
      source-file ~/.config/tmux/dotfiles.tmux.conf
      set -gw copy-mode-line-numbers relative
    '';
  };
}
