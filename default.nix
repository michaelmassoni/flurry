{
  pkgs ? import <nixpkgs> { },
  lib ? pkgs.lib,
}:
let
  inherit (pkgs) python3;
  appId = "io.github.michaelmassoni.Flurry";
in
python3.pkgs.buildPythonApplication {
  pname = "flurry";
  version = "0.2.1";
  pyproject = true;

  # Only what the build uses, so editing the README doesn't rebuild the app
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./pyproject.toml
      ./flurry
      ./data
      ./tests
    ];
  };

  build-system = [ python3.pkgs.setuptools ];

  dependencies = with python3.pkgs; [
    brotli
    ijson
    # Not the default (dev) output, which brings build tools along at runtime
    (lib.getOutput "out" pygobject3)
    tree-sitter
  ];

  nativeBuildInputs = with pkgs; [
    desktop-file-utils
    gobject-introspection
    wrapGAppsHook4
  ];

  buildInputs = with pkgs; [
    adwaita-icon-theme
    gtk4
    libadwaita
  ];

  nativeCheckInputs = [
    python3.pkgs.pytestCheckHook
    pkgs.git
  ];
  preCheck = ''
    export FLURRY_NIX_GRAMMAR=${pkgs.tree-sitter-grammars.tree-sitter-nix}/parser
  '';

  # The compiled grammar is used directly (FLURRY_NIX_GRAMMAR) instead of its Python package
  pythonRemoveDeps = [ "tree-sitter-nix" ];

  postInstall = ''
    # The root helper: a plain script run by Python in isolated mode, so nothing in the
    # environment (PYTHONPATH and the like) changes what runs as root
    install -Dm755 flurry/helper/flurry_helper.py $out/libexec/flurry-helper
    sed -i "1s|.*|#!${python3.interpreter} -I|" $out/libexec/flurry-helper

    install -Dm644 data/${appId}.policy $out/share/polkit-1/actions/${appId}.policy
    substituteInPlace $out/share/polkit-1/actions/${appId}.policy --replace-fail "@helper@" "$out/libexec/flurry-helper"

    install -Dm644 data/${appId}.desktop -t $out/share/applications
    desktop-file-validate $out/share/applications/${appId}.desktop
    install -Dm644 data/${appId}.metainfo.xml -t $out/share/metainfo
    install -Dm644 data/icons/${appId}.svg -t $out/share/icons/hicolor/scalable/apps
    install -Dm644 data/icons/${appId}-symbolic.svg -t $out/share/icons/hicolor/symbolic/apps
  '';

  # Wrap once, with the GTK environment and the app's own settings
  dontWrapGApps = true;
  preFixup = ''
    makeWrapperArgs+=(
      "''${gappsWrapperArgs[@]}"
      --set FLURRY_APP_ID ${appId}
      --prefix XDG_DATA_DIRS : $out/share
      --set FLURRY_HELPER $out/libexec/flurry-helper
      --set FLURRY_NIX_GRAMMAR ${pkgs.tree-sitter-grammars.tree-sitter-nix}/parser
      # For checking flake inputs; after the system's PATH, so its own git and settings come first
      --suffix PATH : ${lib.makeBinPath [ pkgs.git ]}
    )
  '';

  # The helper must stay an unwrapped script
  postFixup = ''
    head -1 $out/libexec/flurry-helper | grep -q -- '-I$'
  '';

  meta = {
    description = "Software center for NixOS";
    homepage = "https://github.com/michaelmassoni/flurry";
    license = lib.licenses.gpl3Plus;
    mainProgram = "flurry";
    platforms = lib.platforms.linux;
  };
}
