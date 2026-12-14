<div align="center">

<img src="data/icons/dev.vlinkz.NixSoftwareCenter.svg"/>

Nix Software Center
===

[![Built with Nix][builtwithnix badge]][builtwithnix]
[![License: GPLv3][GPLv3 badge]][GPLv3]

A graphical app store for NixOS, built with Python, [GTK4](https://www.gtk.org/) and [libadwaita](https://gitlab.gnome.org/GNOME/libadwaita), and inspired by [GNOME Software](https://gitlab.gnome.org/GNOME/gnome-software).

<img src="data/screenshots/overview-light.png#gh-light-mode-only"/>
<img src="data/screenshots/overview-dark.png#gh-dark-mode-only"/>

</div>

## About this fork

This is a maintained fork of [snowfallorg/nix-software-center](https://github.com/snowfallorg/nix-software-center). Upstream downloads its package list from a database that stopped updating in 2025, so packages added to nixpkgs since then don't appear in it.

Changes in this fork:

- **Rewritten in Python (0.3):** the app starts in about a second instead of four, searches as you type in milliseconds and builds in seconds instead of minutes. The package list is a small search index that's rebuilt in about 10 seconds when your channel moves on, in the background.
- **Current package list:** built from the `packages.json` that [channels.nixos.org](https://channels.nixos.org) publishes for your channel. It's rebuilt automatically when the channel moves to a new release.
- **Newer app details:** icons, screenshots and descriptions come from [snowfallorg/nixos-appstream-data](https://github.com/snowfallorg/nixos-appstream-data), which covers about 1,500 apps. Packages it doesn't cover use a matching icon from your icon theme, if there is one.
- **Working updates:** the Updates page lists packages with newer versions, showing the installed and the available version. System packages update together with **Update**; `nix profile` and `nix-env` packages can also be updated one at a time.
- **Current Nix support:** fixes for `nix profile` manifests, `nix profile upgrade`/`remove`, `nix flake update` and `nixos-version --json` on current Nix and NixOS.
- **Flathub:** search also finds apps from Flathub, including ones nixpkgs doesn't have. Apps on both show as the nixpkgs package with a link to the Flatpak, and nixpkgs packages without app details of their own (Firefox, Obsidian…) borrow Flathub's name, icon, screenshots and description. Installed Flatpaks and their updates are listed too. Off by default; turn it on in Preferences.

## Features

- Browse recommended apps and categories, and search nixpkgs (and Flathub) as you type
- Install and remove packages in your `configuration.nix`, then rebuild the system. The change to your configuration is shown in the log, keeps your formatting and comments, and is undone if the rebuild fails. Flake-based systems are supported; set your flake in Preferences.
- Install packages for your user with `nix profile`; remove ones installed with `nix profile` or `nix-env`
- Choose in Preferences whether new packages install for your user or system-wide by default
- Try an app without installing it (`nix run`), or copy the `nix shell` command for a command-line program
- See and install updates: the system (updates your flake's inputs, then rebuilds), your profile, and Flatpak apps
- Optionally find and install apps from Flathub as Flatpaks
- A command-line tool, `nsc`, does everything the app does: see [Command line](#command-line)

## Installation on NixOS

Installing or removing system packages builds the new system as you, then switches to it as root through `pkexec` and a small helper that can do nothing else. Recent NixOS releases no longer install a setuid `pkexec` by default, so enable it in your configuration:

```nix
security.polkit.enablePkexecWrapper = true;
```

Your desktop needs a polkit authentication agent to ask for your password (GNOME, KDE and most desktop shells have one).

Flathub support needs Flatpak. Flatpaks are installed for your user unless you choose system-wide, and the Flathub remote is added if it's missing:

```nix
services.flatpak.enable = true;
```

### With flakes

Add the input to `flake.nix`:

```nix
{
  inputs = {
    nix-software-center.url = "github:michaelmassoni/nix-software-center";
    # ...
  };
}
```

Pass `inputs` to your modules (for example with `specialArgs = { inherit inputs; };`), then add the package in `configuration.nix`:

```nix
environment.systemPackages = [
  inputs.nix-software-center.packages.${pkgs.stdenv.hostPlatform.system}.default
];
```

### Without flakes

In `configuration.nix`:

```nix
{ config, pkgs, ... }:
let
  nix-software-center = import (builtins.fetchTarball
    "https://github.com/michaelmassoni/nix-software-center/archive/main.tar.gz") {
    inherit pkgs;
    inherit (pkgs) lib;
  };
in
{
  environment.systemPackages = [ nix-software-center ];
}
```

This always builds the latest `main`. To pin a version, replace `main` with a commit hash and add its `sha256`.

## Other ways to run it

Install for your user with `nix profile`:

```bash
nix profile install github:michaelmassoni/nix-software-center
```

Install for your user with `nix-env`:

```bash
git clone https://github.com/michaelmassoni/nix-software-center
nix-env -f nix-software-center -i nix-software-center
```

Run it once without installing:

```bash
nix run github:michaelmassoni/nix-software-center
```

If flakes aren't enabled on your system, add `--extra-experimental-features "nix-command flakes"` to the `nix run` command.

## Command line

The package also installs `nsc`, which uses the same code as the app:

```bash
nsc search firefox             # search the package list
nsc show gimp                  # details of one package
nsc installed                  # system, profile and Flatpak packages
nsc updates                    # what has a newer version
nsc install hello --user       # or --system; add --dry-run to see what would run
nsc remove hello --system
nsc update --system            # update flake inputs, then rebuild
nsc config add hello           # preview a change to environment.systemPackages (--write to save it)
nsc index build                # rebuild the package list now
```

## Known limitations

- Apps added to nixpkgs since February 2026 have no icons or screenshots until Snowfall regenerates its AppStream data (Flathub fills the gap for apps it has).
- Updating a channel-based (non-flake) system isn't done by the app: run `sudo nixos-rebuild switch --upgrade`.
- Packages listed in your configuration in ways other than plain names (`inputs.foo.packages.${system}.default`, `(foo.override { … })`) are left alone: they aren't listed and can't be removed from the app.

## Debugging

```bash
NSC_DEBUG=1 nix-software-center
```

## Development

```bash
nix develop          # Python, GTK and the AppStream data
python -m nsc.gui    # run the app from the checkout
python -m nsc search firefox
pytest               # the tests
nix build            # the package, with the tests run inside it
```

The code is in [nsc/](nsc/): `core/` knows nothing about GTK (the package index, installed state, editing the configuration, running installs), `gui/` is the interface, and `helper/` is the only part that runs as root.

## Screenshots

<p align="middle">
  <img src="data/screenshots/frontpage-light.png#gh-light-mode-only"/>
  <img src="data/screenshots/frontpage-dark.png#gh-dark-mode-only"/>
</p>

<p align="middle">
  <img src="data/screenshots/application-light.png#gh-light-mode-only"/>
  <img src="data/screenshots/application-dark.png#gh-dark-mode-only"/>
</p>

<p align="middle">
  <img src="data/screenshots/searchpage-light.png#gh-light-mode-only"/>
  <img src="data/screenshots/searchpage-dark.png#gh-dark-mode-only"/>
</p>

## License

The code is licensed under the [GPLv3](LICENSE).

Some icons in [data/icons](data/icons/) contain assets from the [NixOS logo](https://github.com/NixOS/nixos-artwork/tree/master/logo), licensed under [CC-BY 4.0](https://creativecommons.org/licenses/by/4.0/), and from [GNOME Software](https://gitlab.gnome.org/GNOME/gnome-software/-/tree/main/data/icons/hicolor/scalable), licensed under [CC0-1.0](https://creativecommons.org/publicdomain/zero/1.0/).

App icons, screenshots and descriptions shown in the app come from [snowfallorg/nixos-appstream-data](https://github.com/snowfallorg/nixos-appstream-data) and keep the licenses stated in each app's metadata.

[builtwithnix badge]: https://img.shields.io/badge/Built%20With-Nix-41439A?style=for-the-badge&logo=nixos&logoColor=white
[builtwithnix]: https://builtwithnix.org/
[GPLv3 badge]: https://img.shields.io/badge/License-GPLv3-blue.svg?style=for-the-badge
[GPLv3]: https://opensource.org/licenses/GPL-3.0
