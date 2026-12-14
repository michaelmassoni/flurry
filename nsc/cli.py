"""`nsc`: the core from the command line, for testing and scripting."""

import argparse
import os
import sys
import textwrap
import time
from pathlib import Path

from .core import paths
from .core.index import build
from .core.index.query import CATEGORIES, Index, IndexMissing


def _progress(msg: str) -> None:
    print(f"… {msg}", file=sys.stderr)


def _open_index() -> Index:
    try:
        return Index()
    except IndexMissing:
        sys.exit("No package index yet. Build it with: nsc index build")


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
        print("Note: NSC_APPSTREAM_DIR is not set, so there are no app details.", file=sys.stderr)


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


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="nsc", description="Nix Software Center core")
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

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
