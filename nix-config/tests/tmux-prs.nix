{ pkgs, flake }:
let
  inherit (pkgs) lib;
  homes = map (name: flake.homeConfigurations.${name}.config)
    [ "default" "ubuntu-aarch64" "ubuntu-x86_64" ];
  hasPackage = home:
    builtins.any (pkg: (pkg.pname or pkg.name or "") == "tmux-prs") home.home.packages;
  tests = {
    packagedOnAllHosts = builtins.all hasPackage homes;
  };
  failed = builtins.filter (name: !tests.${name}) (builtins.attrNames tests);
in
assert lib.assertMsg (failed == []) "Failed tmux-prs checks: ${lib.concatStringsSep ", " failed}";
pkgs.runCommand "tmux-prs-check" {
  nativeBuildInputs = [ pkgs.python3 ];
  preferLocalBuild = true;
  allowSubstitutes = false;
} ''
  PYTHONPATH=${../../scripts/tmux-prs} \
    python3 -B -m unittest discover -s ${../../scripts/tmux-prs/tests} -v
  touch "$out"
''
