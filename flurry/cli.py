"""`flurry`: opens the app; with a command, does it from the command line."""

import argparse
import difflib
import os
import sys
import textwrap
import time
from pathlib import Path

from .core import actions, configedit, flakeinputs, installed, paths, settings, updates
from .core.index import build
from .core.index.query import CATEGORIES, Index, IndexMissing


def _progress(msg: str) -> None:
    print(f"… {msg}", file=sys.stderr)


def _open_index() -> Index:
    try:
        return Index()
    except IndexMissing:
        sys.exit("No package index yet. Build it with: flurry index build")


def _print_summaries(rows, elapsed_ms: float | None = None) -> None:
    for r in rows:
        name = r.name if r.name == r.pname else f"{r.name} ({r.pname})"
        summary = f"  {r.summary}" if r.summary else ""
        print(f"{r.attr:<40} {r.version:<16} {name}{summary}"[:160])
    if elapsed_ms is not None:
        print(f"\n{len(rows)} results in {elapsed_ms:.1f} ms", file=sys.stderr)


def cmd_index_build(args) -> None:
    dest = paths.index_path()
    if args.from_file:
        src_path = Path(args.from_file)
        release = args.release or src_path.name
        with build.open_packages_file(src_path) as src:
            stats = build.build_index(
                src, dest, {"channel": "local", "release": release}, paths.appstream_dir(), _progress
            )
    else:
        try:
            result = build.update_index(
                dest, [args.channel] if args.channel else None, force=args.force, progress=_progress
            )
        except build.OfflineError as e:
            sys.exit(f"Could not reach channels.nixos.org: {e}")
        if not result.rebuilt:
            print(f"Already up to date: {result.release.name}")
            return
        stats = result.stats
    print(f"Indexed {stats.packages} packages and {stats.apps} apps in {stats.seconds:.1f} s → {dest}")
    if paths.appstream_dir() is None:
        print("Note: there are no app details: they couldn't be downloaded.", file=sys.stderr)


def cmd_index_status(_args) -> None:
    with _open_index() as idx:
        info = idx.info()
    built = time.strftime("%Y-%m-%d %H:%M", time.localtime(int(info.get("built_at", "0"))))
    size = os.path.getsize(paths.index_path()) / 1048576
    print(f"Release:  {info.get('release')} ({info.get('channel')})")
    print(f"Built:    {built}")
    print(f"Packages: {info.get('packages')}, apps: {info.get('apps')}")
    print(f"File:     {paths.index_path()} ({size:.0f} MiB)")


def cmd_search(args) -> None:
    with _open_index() as idx:
        start = time.perf_counter()
        rows = idx.search(" ".join(args.query), limit=args.limit)
        _print_summaries(rows, (time.perf_counter() - start) * 1000)


def cmd_show(args) -> None:
    with _open_index() as idx:
        pkg = idx.package(args.attr)
    if pkg is None:
        sys.exit(f"No package {args.attr}")
    print(f"{pkg.name} — {pkg.summary or ''}")
    print(f"  attribute: {pkg.attr}\n  version:   {pkg.version}")
    for label, value in (
        ("license", pkg.license), ("homepage", pkg.homepage), ("developer", pkg.developer),
        ("app id", pkg.app_id), ("icon", pkg.icon or pkg.icon_stock), ("program", pkg.main_program),
    ):
        if value:
            print(f"  {label + ':':<10} {value}")
    flags = [f for f, on in (("unfree", pkg.unfree), ("broken", pkg.broken), ("insecure", pkg.insecure)) if on]
    if flags:
        print(f"  flags:     {', '.join(flags)}")
    if pkg.categories:
        print(f"  categories: {', '.join(pkg.categories)}")
    for block in pkg.description:
        print()
        if "p" in block:
            print(textwrap.fill(block["p"], 88, initial_indent="  ", subsequent_indent="  "))
        for item in block.get("ul", []) + block.get("ol", []):
            print(textwrap.fill(item, 88, initial_indent="  • ", subsequent_indent="    "))
    if pkg.screenshots:
        print(f"\n  {len(pkg.screenshots)} screenshots, first: {pkg.screenshots[0]['url']}")


def cmd_recommended(args) -> None:
    with _open_index() as idx:
        start = time.perf_counter()
        rows = idx.recommended(args.count, os.environ.get("XDG_CURRENT_DESKTOP"))
        _print_summaries(rows, (time.perf_counter() - start) * 1000)


def cmd_category(args) -> None:
    with _open_index() as idx:
        start = time.perf_counter()
        rows = idx.category(args.name, args.limit)
        _print_summaries(rows, (time.perf_counter() - start) * 1000)


def _index_or_none() -> Index | None:
    try:
        return Index()
    except IndexMissing:
        print("Note: no package index, so versions and updates are unknown (flurry index build)", file=sys.stderr)
        return None


def cmd_installed(_args) -> None:
    s = settings.load()
    idx = _index_or_none()
    try:
        sys_pkgs = installed.system_packages(s, idx)
    except configedit.ConfigEditError as e:
        sys_pkgs = []
        print(f"System packages: can't read {s.system_config}: {e}", file=sys.stderr)
    print(f"System ({s.system_config or 'no configuration set'}): {len(sys_pkgs)}")
    for p in sys_pkgs:
        note = "" if p.in_index else "  (not in index)"
        print(f"  {p.attr:<36} {p.version or 'not built yet'}{note}")
    prof = installed.profile_packages(idx)
    print(f"User profile: {len(prof)}")
    for p in prof:
        print(f"  {p.name:<36} {p.version or '?':<16} {p.attr or p.source}")
    env = installed.env_packages()
    if env:
        print(f"nix-env: {len(env)}")
        for p in env:
            print(f"  {p.pname:<36} {p.version}")
    fps = installed.flatpaks()
    print(f"Flatpak: {len(fps)}")
    for f in fps:
        print(f"  {f.app_id:<36} {f.version or '?':<16} {f.installation}")
    if idx:
        idx.close()


def _find_updates(s, idx):
    try:
        sys_up = updates.system_updates(installed.system_packages(s, idx), idx)
    except configedit.ConfigEditError:
        sys_up = []
    return sys_up, updates.user_updates(installed.profile_packages(idx), idx)


def cmd_updates(_args) -> None:
    s = settings.load()
    with _open_index() as idx:
        sys_up, user_up = _find_updates(s, idx)
    for title, ups in (("System", sys_up), ("User", user_up)):
        print(f"{title}: {len(ups)} updates")
        for u in ups:
            print(f"  {u.name:<36} {u.installed} → {u.available}")
    if s.flake is not None:
        items = flakeinputs.read_inputs(s.flake)
        inputs_up = flakeinputs.updates(items, flakeinputs.latest_revs(items))
        print(f"Flake inputs: {len(inputs_up)} updates")
        for u in inputs_up:
            since = f"  (locked {u.locked_date:%Y-%m-%d})" if u.locked_date else ""
            print(f"  {u.name:<36} {u.locked[:7]} → {u.latest[:7]}{since}")


def cmd_config(args) -> None:
    s = settings.load()
    path = Path(args.file) if args.file else s.system_config
    if path is None:
        sys.exit("No system configuration file is set")
    text = path.read_text()
    try:
        if args.config_command == "list":
            for attr in configedit.list_packages(text):
                print(attr)
            return
        edit = configedit.add_package if args.config_command == "add" else configedit.remove_package
        new = edit(text, args.attr)
    except configedit.ConfigEditError as e:
        sys.exit(str(e))
    sys.stdout.writelines(difflib.unified_diff(text.splitlines(True), new.splitlines(True), str(path), str(path)))
    if args.write:
        configedit.write(path, new)
        print(f"Wrote {path}. Rebuild to apply it.", file=sys.stderr)


def _run_job(job: actions.Job, dry_run: bool) -> None:
    if dry_run:
        print(f"{job.title} would run:")
        for line in job.describe():
            print(f"  {line}")
        return
    ok = job.run(print)
    sys.exit(0 if ok else 1)


def cmd_install(args) -> None:
    s = settings.load()
    target = "system" if args.system else "user" if args.user else s.default_install
    with _open_index() as idx:
        pkg = idx.package(args.attr)
    if pkg is None:
        sys.exit(f"No package {args.attr} in the index")
    try:
        job = actions.install_system(args.attr, s) if target == "system" else actions.install_user(args.attr, pkg.unfree)
    except (actions.ActionError, configedit.ConfigEditError) as e:
        sys.exit(str(e))
    _run_job(job, args.dry_run)


def cmd_remove(args) -> None:
    s = settings.load()
    try:
        if args.system:
            job = actions.remove_system(args.name, s)
        elif args.env:
            job = actions.remove_env(args.name)
        else:
            prof = installed.profile_packages()
            match = next((p for p in prof if args.name in (p.name, p.attr)), None)
            if match is None:
                sys.exit(f"{args.name} isn't in your profile (use --system or --env for other installs)")
            job = actions.remove_user(match.name)
    except (actions.ActionError, configedit.ConfigEditError) as e:
        sys.exit(str(e))
    _run_job(job, args.dry_run)


def cmd_update(args) -> None:
    s = settings.load()
    both = not args.system and not args.user
    jobs = []
    with _open_index() as idx:
        sys_up, user_up = _find_updates(s, idx)
    try:
        if (args.system or both) and (sys_up or args.system):
            jobs.append(actions.update_system(s))
        if (args.user or both) and user_up:
            jobs.append(actions.upgrade_user([u.name for u in user_up]))
    except actions.ActionError as e:
        sys.exit(str(e))
    if not jobs:
        print("Everything is up to date")
        return
    for job in jobs:
        if args.dry_run:
            _run_job(job, True)
        elif not job.run(print):
            sys.exit(1)


def main(argv: list[str] | None = None) -> None:
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        from .gui.app import main as app  # GTK is only loaded for the app

        app()
        return
    parser = argparse.ArgumentParser(
        prog="flurry", description="A software center for NixOS. Run without a command to open the app.")
    sub = parser.add_subparsers(dest="command", required=True)

    index = sub.add_parser("index", help="the package index").add_subparsers(dest="index_command", required=True)
    b = index.add_parser("build", help="build or update the index")
    b.add_argument("--channel", help="channel to index (default: this system's)")
    b.add_argument("--force", action="store_true", help="rebuild even if up to date")
    b.add_argument("--from-file", metavar="PATH", help="use a local packages.json or packages.json.br")
    b.add_argument("--release", help="release name to record with --from-file")
    b.set_defaults(func=cmd_index_build)
    index.add_parser("status", help="show what the index holds").set_defaults(func=cmd_index_status)

    s = sub.add_parser("search", help="search packages")
    s.add_argument("query", nargs="+")
    s.add_argument("--limit", type=int, default=30)
    s.set_defaults(func=cmd_search)

    sh = sub.add_parser("show", help="show one package")
    sh.add_argument("attr")
    sh.set_defaults(func=cmd_show)

    r = sub.add_parser("recommended", help="front-page recommendations")
    r.add_argument("--count", type=int, default=12)
    r.set_defaults(func=cmd_recommended)

    c = sub.add_parser("category", help="apps in a category")
    c.add_argument("name", choices=sorted(CATEGORIES))
    c.add_argument("--limit", type=int)
    c.set_defaults(func=cmd_category)

    sub.add_parser("installed", help="list installed packages").set_defaults(func=cmd_installed)
    sub.add_parser("updates", help="list available updates").set_defaults(func=cmd_updates)

    cfg = sub.add_parser("config", help="the system configuration's package list")
    cfg.add_argument("--file", help="configuration file (default: from settings)")
    cfg_sub = cfg.add_subparsers(dest="config_command", required=True)
    cfg_sub.add_parser("list", help="list packages")
    for name in ("add", "remove"):
        p = cfg_sub.add_parser(name, help=f"{name} a package and show the change")
        p.add_argument("attr")
        p.add_argument("--write", action="store_true", help="save the change (default: only show it)")
    cfg.set_defaults(func=cmd_config)

    ins = sub.add_parser("install", help="install a package")
    ins.add_argument("attr")
    where = ins.add_mutually_exclusive_group()
    where.add_argument("--user", action="store_true", help="for your user (nix profile)")
    where.add_argument("--system", action="store_true", help="system-wide (configuration + rebuild)")
    ins.add_argument("--dry-run", action="store_true", help="show what would run")
    ins.set_defaults(func=cmd_install)

    rm = sub.add_parser("remove", help="remove a package")
    rm.add_argument("name", help="profile element, attribute, or nix-env name")
    where = rm.add_mutually_exclusive_group()
    where.add_argument("--system", action="store_true")
    where.add_argument("--env", action="store_true", help="a nix-env install")
    rm.add_argument("--dry-run", action="store_true")
    rm.set_defaults(func=cmd_remove)

    up = sub.add_parser("update", help="install updates")
    up.add_argument("--system", action="store_true", help="only the system (flake update + rebuild)")
    up.add_argument("--user", action="store_true", help="only user packages")
    up.add_argument("--dry-run", action="store_true")
    up.set_defaults(func=cmd_update)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
