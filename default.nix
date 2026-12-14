{
  pkgs ? import <nixpkgs> { },
  lib ? pkgs.lib,
  appstream-data ? (
    let
      src = pkgs.fetchFromGitHub {
        owner = "snowfallorg";
        repo = "nixos-appstream-data";
        rev = "df1a03d7d838026f3c70ca18b1d8867f605ed51c";
        hash = "sha256-uXNpJv687gJMITVYsfuGOywoElKxEcZMRd6HYVHFu24=";
      };
    in
    pkgs.symlinkJoin {
      name = "nixos-appstream-data-all";
      paths = map (section: pkgs.callPackage "${src}/default.nix" { inherit section; }) [
        "nixos-unstable"
        "nixos-unstable-unfree"
      ];
    }
  ),
}:
let
  inherit (pkgs) python3;
  appId = "dev.vlinkz.NixSoftwareCenter";
in
python3.pkgs.buildPythonApplication {
  pname = "nix-software-center";
  version = "0.3.0";
  pyproject = true;

  # Only what the build uses, so editing the README doesn't rebuild the app
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./pyproject.toml
      ./nsc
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

  nativeCheckInputs = [ python3.pkgs.pytestCheckHook ];
  preCheck = ''
    export NSC_NIX_GRAMMAR=${pkgs.tree-sitter-grammars.tree-sitter-nix}/parser
  '';

  # The compiled grammar is used directly (NSC_NIX_GRAMMAR) instead of its Python package
  pythonRemoveDeps = [ "tree-sitter-nix" ];

  postInstall = ''
    # The root helper: a plain script run by Python in isolated mode, so nothing in the
    # environment (PYTHONPATH and the like) changes what runs as root
    install -Dm755 nsc/helper/nsc_helper.py $out/libexec/nsc-helper
    sed -i "1s|.*|#!${python3.interpreter} -I|" $out/libexec/nsc-helper

    install -Dm644 data/${appId}.policy $out/share/polkit-1/actions/${appId}.policy
    substituteInPlace $out/share/polkit-1/actions/${appId}.policy --replace-fail "@helper@" "$out/libexec/nsc-helper"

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
      --set NSC_APP_ID ${appId}
      --set NSC_HELPER $out/libexec/nsc-helper
      --set NSC_APPSTREAM_DIR ${appstream-data}/share/swcatalog
      --set NSC_NIX_GRAMMAR ${pkgs.tree-sitter-grammars.tree-sitter-nix}/parser
    )
  '';

  # The helper must stay an unwrapped script
  postFixup = ''
    head -1 $out/libexec/nsc-helper | grep -q -- '-I$'
  '';

  meta = {
    description = "A graphical app store for NixOS";
    homepage = "https://github.com/michaelmassoni/nix-software-center";
    license = lib.licenses.gpl3Plus;
    mainProgram = "nix-software-center";
    platforms = lib.platforms.linux;
  };
}
