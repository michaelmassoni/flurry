<div align="center">

<img src="data/icons/io.github.michaelmassoni.Flurry.svg"/>

Flurry
===

[![Built with Nix][builtwithnix badge]][builtwithnix]
[![License: GPLv3][GPLv3 badge]][GPLv3]

A software center for NixOS, built with Python, [GTK4](https://www.gtk.org/) and [libadwaita](https://gitlab.gnome.org/GNOME/libadwaita), and inspired by [GNOME Software](https://gitlab.gnome.org/GNOME/gnome-software).

<img src="data/screenshots/overview-light.png#gh-light-mode-only"/>
<img src="data/screenshots/overview-dark.png#gh-dark-mode-only"/>

</div>

## About

Flurry finds, installs and updates software on NixOS: packages from nixpkgs, for your user or system-wide, and optionally apps from Flathub.

- **Fast:** it opens in about a second and searches as you type in milliseconds. The package list is a small search index built from the `packages.json` that [channels.nixos.org](https://channels.nixos.org) publishes for your channel, and it's rebuilt in the background, in about 10 seconds, when your channel moves on.
- **Safe system changes:** installing system-wide adds the package to `environment.systemPackages` in your configuration, keeping your formatting and comments, builds the new system as you, then switches to it. Your password is asked for once, when you click Install, so you can walk away from a long build. If the build fails, the change to your configuration is undone.
- **App details:** icons, screenshots and descriptions come from AppStream data for nixpkgs. With Flathub turned on, nixpkgs packages that have no app details of their own (Firefox, Obsidian…) use Flathub's.
- **Flathub:** search also finds apps from Flathub, including ones nixpkgs doesn't have. Installed Flatpaks and their updates are listed alongside your other software. Off by default; turn it on in Preferences.

Flurry started as a rewrite of [Nix Software Center](https://github.com/snowfallorg/nix-software-center) by Victor Fuentes and grew into its own project. If you used Nix Software Center, Flurry reads its settings the first time it runs.

## Features

- Browse recommended apps and categories, and search nixpkgs (and Flathub) as you type
- Install and remove packages in your `configuration.nix`, then rebuild the system. The change to your configuration is shown in the log, keeps your formatting and comments, and is undone if the rebuild fails. Flake-based systems are supported; set your flake in Preferences.
- Install packages for your user with `nix profile`; remove ones installed with `nix profile` or `nix-env`
- Choose in Preferences whether new packages install for your user or system-wide by default
- Try an app without installing it (`nix run`), or copy the `nix shell` command for a command-line program
- See and install updates: the system (updates your flake's inputs, then rebuilds), your profile, and Flatpak apps
- Optionally find and install apps from Flathub as Flatpaks
- Everything the app does also works from the command line: see [Command line](#command-line)

## Installation on NixOS

Installing or removing system packages asks for your password first, then builds the new system as you and switches to it as root, through `pkexec` and a small helper that can do nothing else. Recent NixOS releases no longer install a setuid `pkexec` by default, so enable it in your configuration:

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
    flurry.url = "github:michaelmassoni/flurry";
    # ...
  };
}
```

Pass `inputs` to your modules (for example with `specialArgs = { inherit inputs; };`), then add the package in `configuration.nix`:

```nix
environment.systemPackages = [
  inputs.flurry.packages.${pkgs.stdenv.hostPlatform.system}.default
];
```

### Without flakes

In `configuration.nix`:

```nix
{ config, pkgs, ... }:
let
  flurry = import (builtins.fetchTarball
    "https://github.com/michaelmassoni/flurry/archive/v0.2.1.tar.gz") {
    inherit pkgs;
    inherit (pkgs) lib;
  };
in
{
  environment.systemPackages = [ flurry ];
}
```

This builds the v0.2.1 release. Use `main.tar.gz` instead to follow the latest code.

## Other ways to run it

Install for your user with `nix profile`:

```bash
nix profile install github:michaelmassoni/flurry
```

Install for your user with `nix-env`:

```bash
git clone https://github.com/michaelmassoni/flurry
nix-env -f flurry -i flurry
```

Run it once without installing:

```bash
nix run github:michaelmassoni/flurry
```

If flakes aren't enabled on your system, add `--extra-experimental-features "nix-command flakes"` to the `nix run` command.

## Command line

`flurry` on its own opens the app. Given a command, it does the same things from the terminal:

```bash
flurry search firefox             # search the package list
flurry show gimp                  # details of one package
flurry installed                  # system, profile and Flatpak packages
flurry updates                    # what has a newer version
flurry install hello --user       # or --system; add --dry-run to see what would run
flurry remove hello --system
flurry update --system            # update flake inputs, then rebuild
flurry config add hello           # preview a change to environment.systemPackages (--write to save it)
flurry index build                # rebuild the package list now
```

## Known limitations

- App details are generated from the binary cache, which has no unfree packages. Unfree apps get their icon, screenshots and description from Flathub where it has them.
- Updating a channel-based (non-flake) system isn't done by the app: run `sudo nixos-rebuild switch --upgrade`.
- Packages listed in your configuration in ways other than plain names (`inputs.foo.packages.${system}.default`, `(foo.override { … })`) are left alone: they aren't listed and can't be removed from the app.

## Debugging

```bash
FLURRY_DEBUG=1 flurry
```

## Development

```bash
nix develop          # Python, GTK and the AppStream data
python -m flurry     # run the app from the checkout
python -m flurry search firefox
pytest               # the tests
nix build            # the package, with the tests run inside it
```

The code is in [flurry/](flurry/): `core/` knows nothing about GTK (the package index, installed state, editing the configuration, running installs), `gui/` is the interface, and `helper/` is the only part that runs as root.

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

The app icon and view icons contain assets from the [NixOS logo](https://github.com/NixOS/nixos-artwork/tree/master/logo), licensed under [CC-BY 4.0](https://creativecommons.org/licenses/by/4.0/), and from [GNOME Software](https://gitlab.gnome.org/GNOME/gnome-software/-/tree/main/data/icons/hicolor/scalable), licensed under [CC0-1.0](https://creativecommons.org/publicdomain/zero/1.0/).

App icons, screenshots and descriptions come from [flurry-appstream](https://github.com/michaelmassoni/flurry-appstream). It generates them weekly from the apps' own metadata in nixpkgs, and each keeps the license its metadata states. Flurry downloads them into `~/.cache/flurry/appstream` when it updates the package list; set `FLURRY_APPSTREAM_DIR` to a `swcatalog` directory to use another copy.

[builtwithnix badge]: https://img.shields.io/badge/Built%20With-Nix-41439A?style=for-the-badge&logo=nixos&logoColor=white
[builtwithnix]: https://builtwithnix.org/
[GPLv3 badge]: https://img.shields.io/badge/License-GPLv3-blue.svg?style=for-the-badge
[GPLv3]: https://opensource.org/licenses/GPL-3.0
