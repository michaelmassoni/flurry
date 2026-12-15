{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, utils, ... }:
    utils.lib.eachSystem [ "x86_64-linux" "aarch64-linux" ] (system:
      let
        pkgs = import nixpkgs {
          inherit system;
        };
      in
      rec
      {
        packages = let
          flurry = import ./default.nix { inherit pkgs; };
        in {
          inherit flurry;
          default = flurry;
        };

        checks = self.packages.${system};
        hydraJobs = self.packages.${system};

        # `nix develop`: Python with the app's dependencies and GTK
        devShells.default = pkgs.mkShell {
          packages = [
            (pkgs.python3.withPackages (ps: with ps; [
              brotli
              ijson
              pygobject3
              pytest
              tree-sitter
            ]))
            pkgs.ruff
          ];
          # GI_TYPELIB_PATH for PyGObject comes from gobject-introspection's setup hook
          nativeBuildInputs = [ pkgs.gobject-introspection ];
          buildInputs = [ pkgs.gtk4 pkgs.libadwaita ];
          FLURRY_NIX_GRAMMAR = "${pkgs.tree-sitter-grammars.tree-sitter-nix}/parser";
          shellHook = ''
            export PYTHONPATH="$PWD''${PYTHONPATH:+:$PYTHONPATH}"
            alias flurry="python -m flurry"
          '';
        };
      })
    // {
      overlays.default = final: prev: {
        flurry = self.packages.${final.stdenv.hostPlatform.system}.flurry;
      };
    };
}
