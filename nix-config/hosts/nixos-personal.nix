{ lib, pkgs, ... }:
{
  imports = [ ../profiles/linux-desktop.nix ];

  home.username = "t";
  home.homeDirectory = "/home/t";

  # NixOS has no /usr/bin/gcc, so provide GCC/Clang here instead of modules/dev.nix
  # (where Nix's hermetic wrappers would shadow /usr/bin/gcc on Ubuntu/macOS).
  home.packages = with pkgs; [
    (lib.hiPrio gcc) # both compiler wrappers export cc/c++; resolve that collision
    clang
  ];

  _module.args = {
    profileName = lib.mkForce "personal";
  };
}
