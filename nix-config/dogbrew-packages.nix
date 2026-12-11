# Shared by macOS and Ubuntu. Run `nix run ~/dotfiles/nix-config#dogbrew`
# to install/update these tools using the existing /opt/dogbrew/bin/dogbrew.
{ lib, isDarwin }:
[
  "atlas"
  "bzl"
  "dd-auth"
  "dd-gopls"
  "ddcall"
  "ddr"
  "ddtool"
  "devkube"
  "git-dd"
  "kubectl-template"
  "latest-image"
  "orgstore"
  "rapid"
  "supportdog"
  "ukvcli"
] ++ lib.optionals isDarwin [
  # Homebrew's datadog-workspaces was renamed in Dogbrew.
  # macOS-only: Linux post-install runs `systemctl --user daemon-reload`,
  # which fails in non-systemd workspace containers.
  "workspaces"
]
