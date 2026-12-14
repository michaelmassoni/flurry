"""Reads the package index. Every method is a small query, so the index is never loaded into memory.

A connection belongs to one thread: open one Index per thread that queries.
"""

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from .. import paths
from . import SCHEMA_VERSION

# Front-page categories and the AppStream categories each one covers
CATEGORIES: dict[str, tuple[str, ...]] = {
    "audio": ("Audio",),
    "development": ("Development",),
    "games": ("Game",),
    "graphics": ("Graphics",),
    "web": ("WebBrowser", "Network"),
    "video": ("Video",),
    "office": ("Office",),
    "education": ("Education", "Science"),
    "utilities": ("Utility", "System"),
}

# Packages built for one desktop, recommended only on that desktop
DESKTOP_PREFIXES = {
    "gnome.": "GNOME",
    "xfce.": "XFCE",
    "mate.": "MATE",
    "cinnamon.": "X-Cinnamon",
    "libsForQt5.": "KDE",
    "kdePackages.": "KDE",
    "pantheon.": "Pantheon",
}

# Trigram search needs at least three characters
MIN_TRIGRAM = 3


class IndexMissing(Exception):
    """There is no usable index yet."""


@dataclass(frozen=True)
class Summary:
    """One row of a list: search results, categories, recommendations."""

    attr: str
    pname: str
    version: str
    name: str  # the app's name, or the package name
    summary: str | None
    icon: str | None  # relative to the AppStream directory
    icon_stock: str | None
    is_app: bool
    icon_url: str | None = None  # for Flathub apps, and nixpkgs packages showing their Flathub app's icon
    source: str = "nixpkgs"  # or "flathub", when attr is "flathub:<app id>"
    icon_key: str | None = None  # the Flathub app ID icon_url is cached under


@dataclass(frozen=True)
class Package:
    attr: str
    pname: str
    version: str
    name: str
    summary: str | None
    description: list = field(default_factory=list)  # AppStream blocks, or [{"p": longDescription}]
    homepage: str | None = None
    license: str | None = None
    main_program: str | None = None
    unfree: bool = False
    broken: bool = False
    insecure: bool = False
    app_id: str | None = None
    icon: str | None = None
    icon_stock: str | None = None
    screenshots: list = field(default_factory=list)
    categories: list = field(default_factory=list)
    launchable: str | None = None
    developer: str | None = None


_SUMMARY_COLUMNS = """p.attr, p.pname, p.version, coalesce(a.name, p.pname) AS name,
    coalesce(a.summary, p.description) AS summary, a.icon, a.icon_stock, a.attr IS NOT NULL AS is_app"""


def _summary(row) -> Summary:
    return Summary(
        row["attr"], row["pname"], row["version"], row["name"], row["summary"],
        row["icon"], row["icon_stock"], bool(row["is_app"]),
    )


def _fts_phrase(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def _like_escape(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class Index:
    def __init__(self, path: Path | None = None):
        path = path or paths.index_path()
        if not path.exists():
            raise IndexMissing(str(path))
        self.path = path
        self.con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.con.row_factory = sqlite3.Row
        try:
            self._info = dict(self.con.execute("SELECT key, value FROM info").fetchall())
        except sqlite3.Error as e:
            self.con.close()
            raise IndexMissing(f"{path}: {e}") from e
        if self._info.get("schema_version") != str(SCHEMA_VERSION):
            self.con.close()
            raise IndexMissing(f"{path}: built by another version")

    def close(self) -> None:
        self.con.close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def info(self) -> dict[str, str]:
        return dict(self._info)

    def search(self, query: str, limit: int = 200) -> list[Summary]:
        """Packages whose attribute, name, summary or description contain every word of `query`.

        Exact and prefix name matches come first, then apps, then shorter attributes.
        """
        terms = query.split()
        if not terms:
            return []
        long_terms = [t for t in terms if len(t) >= MIN_TRIGRAM]
        short_terms = [t for t in terms if len(t) < MIN_TRIGRAM]
        q = " ".join(terms).lower()

        where: list[str] = []
        params: dict[str, object] = {}
        if long_terms:
            source = "search JOIN packages p ON p.rowid = search.rowid"
            where.append("search MATCH :match")
            params["match"] = " AND ".join(map(_fts_phrase, long_terms))
            # Too short for the trigram index: these must appear in the name
            pattern = "%{}%"
        else:
            # Only short words: match the start of the name
            source = "packages p"
            pattern = "{}%"
        for i, t in enumerate(short_terms):
            where.append(f"(p.pname LIKE :s{i} ESCAPE '\\' OR p.attr LIKE :s{i} ESCAPE '\\')")
            params[f"s{i}"] = pattern.format(_like_escape(t))

        # Top-level packages (no "." in the attribute) beat ones inside package sets such as
        # python3Packages, except where a nested package's name is exactly the query.
        # Then relevance: matches in the names count far more than in descriptions.
        # Exact matches first. Then apps: on a one-word search only apps whose name matches, on a
        # longer one ("text editor") any app, since those searches describe what it does. Among name
        # matches shorter names come first; the rest by relevance, where names count far more than
        # descriptions. Ranked once per row in a materialized CTE, then sorted.
        relevance = "bm25(search, 10.0, 10.0, 10.0, 2.0, 1.0)" if long_terms else "0"
        app_tier = 5 if len(terms) > 1 else 4
        sql = f"""
            WITH m AS MATERIALIZED (
                SELECT {_SUMMARY_COLUMNS}, p.broken, {relevance} AS relevance,
                    CASE
                        WHEN lower(p.attr) = :q OR lower(a.name) = :q THEN 0
                        WHEN lower(p.pname) = :q AND instr(p.attr, '.') = 0 THEN 1
                        WHEN instr(p.attr, '.') = 0 AND (lower(p.attr) LIKE :qp ESCAPE '\\'
                             OR lower(a.name) LIKE :qp ESCAPE '\\') THEN 2
                        WHEN lower(p.pname) = :q THEN 3
                        WHEN instr(p.attr, '.') = 0 AND (lower(p.attr) LIKE :qa ESCAPE '\\'
                             OR lower(a.name) LIKE :qa ESCAPE '\\') THEN 4
                        ELSE 5
                    END AS tier
                FROM {source} LEFT JOIN apps a ON a.attr = p.attr
                WHERE {" AND ".join(where)}
            )
            SELECT * FROM m
            ORDER BY
                tier > 1,
                NOT (is_app AND tier <= {app_tier}),
                tier,
                broken,
                CASE WHEN tier <= 2 THEN length(attr) END,
                relevance,
                instr(attr, '.') > 0,
                length(attr),
                attr
            LIMIT :limit
        """
        params.update(q=q, qp=_like_escape(q) + "%", qa="%" + _like_escape(q) + "%", limit=limit)
        return [_summary(r) for r in self.con.execute(sql, params)]

    def package(self, attr: str) -> Package | None:
        row = self.con.execute(
            """SELECT p.*, a.app_id, a.name AS app_name, a.summary AS app_summary,
                      a.description AS app_description, a.icon, a.icon_stock, a.screenshots,
                      a.categories, a.launchable, a.developer, a.homepage AS app_homepage,
                      a.license AS app_license
               FROM packages p LEFT JOIN apps a ON a.attr = p.attr
               WHERE p.attr = ?""",
            (attr,),
        ).fetchone()
        if row is None:
            return None
        if row["app_description"]:
            description = json.loads(row["app_description"])
        elif row["long_description"]:
            description = [{"p": " ".join(p.split())} for p in row["long_description"].split("\n\n") if p.strip()]
        else:
            description = []
        return Package(
            attr=row["attr"],
            pname=row["pname"],
            version=row["version"],
            name=row["app_name"] or row["pname"],
            summary=row["app_summary"] or row["description"],
            description=description,
            homepage=row["homepage"] or row["app_homepage"],
            license=row["license"] or row["app_license"],
            main_program=row["main_program"],
            unfree=bool(row["unfree"]),
            broken=bool(row["broken"]),
            insecure=bool(row["insecure"]),
            app_id=row["app_id"],
            icon=row["icon"],
            icon_stock=row["icon_stock"],
            screenshots=json.loads(row["screenshots"]) if row["screenshots"] else [],
            categories=[c for c in (row["categories"] or "").split(";") if c],
            launchable=row["launchable"],
            developer=row["developer"],
        )

    def summaries(self, attrs: list[str]) -> dict[str, Summary]:
        """Summaries for many attributes at once; ones not in the index are left out."""
        found = {}
        for i in range(0, len(attrs), 500):
            chunk = attrs[i : i + 500]
            marks = ",".join("?" * len(chunk))
            for row in self.con.execute(
                f"""SELECT {_SUMMARY_COLUMNS} FROM packages p LEFT JOIN apps a ON a.attr = p.attr
                    WHERE p.attr IN ({marks})""",
                chunk,
            ):
                found[row["attr"]] = _summary(row)
        return found

    def app_ids(self) -> dict[str, str]:
        """AppStream app ID (without ".desktop") -> attribute, for matching Flathub apps."""
        return {
            (app_id[: -len(".desktop")] if app_id.endswith(".desktop") else app_id): attr
            for app_id, attr in self.con.execute("SELECT app_id, attr FROM apps WHERE app_id IS NOT NULL")
        }

    def homepages(self, attrs: list[str]) -> dict[str, str | None]:
        found = {}
        for i in range(0, len(attrs), 500):
            chunk = attrs[i : i + 500]
            marks = ",".join("?" * len(chunk))
            found.update(self.con.execute(f"SELECT attr, homepage FROM packages WHERE attr IN ({marks})", chunk).fetchall())
        return found

    def recommended(self, count: int = 12, desktop: str | None = None) -> list[Summary]:
        """A random selection of complete apps, leaving out other desktops' apps."""
        rows = self.con.execute(
            f"""SELECT {_SUMMARY_COLUMNS} FROM apps a JOIN packages p ON p.attr = a.attr
                WHERE a.recommendable AND NOT p.broken ORDER BY random() LIMIT ?""",
            (count * 4,),
        ).fetchall()
        picks = []
        for row in rows:
            owner = next((d for prefix, d in DESKTOP_PREFIXES.items() if row["attr"].startswith(prefix)), None)
            if owner is None or owner == desktop:
                picks.append(_summary(row))
            if len(picks) == count:
                break
        return picks

    def category(self, category: str, limit: int | None = None) -> list[Summary]:
        """Apps in one of the front-page categories, most complete first."""
        names = CATEGORIES.get(category)
        if names is None:
            raise KeyError(category)
        match = " OR ".join("a.categories LIKE ?" for _ in names)
        rows = self.con.execute(
            f"""SELECT {_SUMMARY_COLUMNS} FROM apps a JOIN packages p ON p.attr = a.attr
                WHERE ({match}) AND NOT p.broken
                ORDER BY a.recommendable DESC, a.icon IS NULL, lower(coalesce(a.name, p.pname))
                LIMIT ?""",
            (*(f"%;{n};%" for n in names), -1 if limit is None else limit),
        ).fetchall()
        return [_summary(r) for r in rows]
