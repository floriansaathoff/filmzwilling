"""Repository layer over the SQLite app database."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from filmzwilling.db import FIRST_PROFILE_ID, Database
from filmzwilling.genres import german_genres
from filmzwilling.movielens import clean_ml_title
from filmzwilling.scale import validate_note
from filmzwilling.tmdb import Provider

ACTION_RATE = "rate"
ACTION_NOT_SEEN = "not_seen"
ACTION_LATER = "later"
STATUS_NOT_SEEN = "not_seen"
STATUS_NOT_INTERESTED = "not_interested"
DEFAULT_QUEUE_SIZE = 1000
MAX_QUEUE_SIZE = 100_000
MAX_MIN_YEAR = 2100
MAX_PROFILES = 12
MAX_PROFILE_NAME = 20
# Everything else in get_setting/set_setting belongs to one profile.
GLOBAL_SETTINGS = frozenset({"demo_mode"})

FILM_COLUMNS = (
    "id, tmdb_id, movielens_id, ml_title, ml_year, ml_genres, ml_count, ml_mean, popularity_rank, "
    "title, original_title, year, runtime, genres, poster_path, vote_average, vote_count, "
    "release_date, popularity, meta_fetched_at, providers_fetched_at"
)


@dataclass
class Film:
    id: int
    tmdb_id: int | None = None
    movielens_id: int | None = None
    ml_title: str | None = None
    ml_year: int | None = None
    ml_genres: list[str] = field(default_factory=list)
    ml_count: int | None = None
    ml_mean: float | None = None
    popularity_rank: int | None = None
    title: str | None = None
    original_title: str | None = None
    year: int | None = None
    runtime: int | None = None
    genres: list[str] = field(default_factory=list)
    poster_path: str | None = None
    vote_average: float | None = None
    vote_count: int | None = None
    release_date: str | None = None
    popularity: float | None = None
    meta_fetched_at: str | None = None
    providers_fetched_at: str | None = None

    @property
    def display_title(self) -> str:
        if self.title:
            return self.title
        if self.ml_title:
            return clean_ml_title(self.ml_title)
        return f"Film {self.id}"

    @property
    def display_year(self) -> int | None:
        return self.year if self.year is not None else self.ml_year

    @property
    def display_genres(self) -> list[str]:
        """German genres from TMDB, else MovieLens genres mapped to German."""
        if self.genres:
            return list(self.genres)
        return german_genres(self.ml_genres)


@dataclass(frozen=True)
class MovieLensFilm:
    movielens_id: int
    tmdb_id: int | None
    title: str
    year: int | None
    genres: list[str]
    count: int
    mean: float | None
    popularity_rank: int


@dataclass(frozen=True)
class Offer:
    provider_id: int
    provider_name: str
    logo_path: str | None
    category: str
    display_priority: int = 0


@dataclass(frozen=True)
class UserSettings:
    my_profiles: list[str]
    my_providers: list[int] | None
    queue_size: int = DEFAULT_QUEUE_SIZE
    # Older films are not asked for on the rating page (0 = no limit).
    queue_min_year: int = 0
    excluded_genres: list[str] = field(default_factory=list)
    # Added profiles: imports count only after picking the own ones (my_profiles).
    imports_opt_in: bool = False


@dataclass(frozen=True)
class Profile:
    """App profile ("Wer schaut?"), not to be confused with imported Netflix/Prime profiles."""

    id: int
    name: str
    color: int
    pin_hash: str | None


@dataclass(frozen=True)
class StoredEvent:
    id: int
    source: str
    profile: str
    raw_title: str
    tmdb_id: int | None
    movielens_id: int | None
    first_seen: str | None
    last_seen: str | None
    total_watch_seconds: int | None
    max_position_seconds: int | None
    sessions: int
    hints: dict[str, Any]
    year: int | None
    kind: str


@dataclass(frozen=True)
class UnmatchedTitle:
    id: int
    raw_title: str
    year: int | None
    source: str
    best_score: float | None
    best_title: str | None
    status: str
    profiles: list[str]


@dataclass(frozen=True)
class StoredRecommendation:
    movielens_id: int
    film_id: int | None
    score: float
    support: int
    twin_mean: float
    rank: int


@dataclass(frozen=True)
class StoredTwin:
    rank: int
    ml_user_id: int
    similarity: float
    overlap: int
    top_movies: list[dict[str, Any]]


def clean_profile_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not cleaned or len(cleaned) > MAX_PROFILE_NAME:
        raise ValueError(f"Der Name braucht 1 bis {MAX_PROFILE_NAME} Zeichen")
    return cleaned


def utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat(sep=" ", timespec="seconds")


def _parse_dt(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _film(row: sqlite3.Row) -> Film:
    return Film(
        id=row["id"],
        tmdb_id=row["tmdb_id"],
        movielens_id=row["movielens_id"],
        ml_title=row["ml_title"],
        ml_year=row["ml_year"],
        ml_genres=json.loads(row["ml_genres"] or "[]"),
        ml_count=row["ml_count"],
        ml_mean=row["ml_mean"],
        popularity_rank=row["popularity_rank"],
        title=row["title"],
        original_title=row["original_title"],
        year=row["year"],
        runtime=row["runtime"],
        genres=json.loads(row["genres"] or "[]"),
        poster_path=row["poster_path"],
        vote_average=row["vote_average"],
        vote_count=row["vote_count"],
        release_date=row["release_date"],
        popularity=row["popularity"],
        meta_fetched_at=row["meta_fetched_at"],
        providers_fetched_at=row["providers_fetched_at"],
    )


def _event(row: sqlite3.Row) -> StoredEvent:
    return StoredEvent(
        id=row["id"],
        source=row["source"],
        profile=row["profile"],
        raw_title=row["raw_title"],
        tmdb_id=row["tmdb_id"],
        movielens_id=row["movielens_id"],
        first_seen=row["first_seen"],
        last_seen=row["last_seen"],
        total_watch_seconds=row["total_watch_seconds"],
        max_position_seconds=row["max_position_seconds"],
        sessions=row["sessions"],
        hints=json.loads(row["hints"] or "{}"),
        year=row["year"],
        kind=row["kind"],
    )


def _chunks(values: Sequence[int], size: int = 900) -> Iterable[Sequence[int]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


class Repository:
    """SQL access for one app profile.

    Films, offers, imports and the TMDB cache are shared; ratings, statuses, queue actions,
    recommendations, twins, new releases and settings belong to `profile_id`.
    """

    def __init__(
        self,
        db: Database,
        clock: Callable[[], datetime] = utcnow,
        *,
        profile_id: int = FIRST_PROFILE_ID,
    ) -> None:
        self.db = db
        self.clock = clock
        self.profile_id = profile_id

    def for_profile(self, profile_id: int) -> Repository:
        return Repository(self.db, self.clock, profile_id=profile_id)

    def _now(self) -> str:
        return _iso(self.clock()) or ""

    # --- profiles -------------------------------------------------------------------------
    def list_profiles(self) -> list[Profile]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT id, name, color, pin_hash FROM profiles ORDER BY id")
            return [Profile(r[0], r[1], r[2], r[3]) for r in rows]

    def get_profile(self, profile_id: int) -> Profile | None:
        return next((p for p in self.list_profiles() if p.id == profile_id), None)

    def create_profile(self, name: str, color: int, pin_hash: str) -> Profile:
        """New profile without any ratings. Imported watch histories stay out of its queue until
        the profile picks its own ones in the settings."""
        name = clean_profile_name(name)
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            names = {str(r[0]).casefold() for r in conn.execute("SELECT name FROM profiles")}
            if name.casefold() in names:
                raise ValueError(f"Das Profil „{name}“ gibt es schon")
            if len(names) >= MAX_PROFILES:
                raise ValueError(f"Mehr als {MAX_PROFILES} Profile gehen nicht")
            cur = conn.execute(
                "INSERT INTO profiles (name, color, pin_hash, created_at) VALUES (?, ?, ?, ?)",
                (name, int(color), pin_hash, self._now()),
            )
            profile_id = int(cur.lastrowid or 0)
            conn.execute(
                "INSERT INTO profile_settings (profile_id, key, value) "
                "VALUES (?, 'imports_opt_in', 'true')",
                (profile_id,),
            )
        return Profile(profile_id, name, int(color), pin_hash)

    def update_profile(self, *, name: str | None = None, color: int | None = None) -> None:
        """Rename or recolour this repository's own profile."""
        with self.db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if name is not None:
                name = clean_profile_name(name)
                others = conn.execute("SELECT name FROM profiles WHERE id <> ?", (self.profile_id,))
                if name.casefold() in {str(r[0]).casefold() for r in others}:
                    raise ValueError(f"Das Profil „{name}“ gibt es schon")
                conn.execute("UPDATE profiles SET name = ? WHERE id = ?", (name, self.profile_id))
            if color is not None:
                conn.execute(
                    "UPDATE profiles SET color = ? WHERE id = ?", (int(color), self.profile_id)
                )

    def set_pin_hash(self, pin_hash: str | None, *, only_if_unset: bool = False) -> bool:
        """Store the PIN hash of this profile; False if `only_if_unset` and there is one."""
        extra = " AND pin_hash IS NULL" if only_if_unset else ""
        with self.db.connection() as conn:
            cur = conn.execute(
                f"UPDATE profiles SET pin_hash = ? WHERE id = ?{extra}",
                (pin_hash, self.profile_id),
            )
            return cur.rowcount > 0

    def delete_profile(self) -> None:
        """Delete this profile with everything that belongs to it (foreign keys cascade)."""
        if self.profile_id == FIRST_PROFILE_ID:
            raise ValueError("Das erste Profil kann nicht gelöscht werden")
        with self.db.connection() as conn:
            conn.execute("DELETE FROM profiles WHERE id = ?", (self.profile_id,))

    # --- settings -------------------------------------------------------------------------
    def get_setting(self, key: str, default: Any = None) -> Any:
        """Setting of this profile (GLOBAL_SETTINGS are shared by all profiles)."""
        with self.db.connection() as conn:
            if key in GLOBAL_SETTINGS:
                row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT value FROM profile_settings WHERE profile_id = ? AND key = ?",
                    (self.profile_id, key),
                ).fetchone()
        return default if row is None else json.loads(row["value"])

    def set_setting(self, key: str, value: Any) -> None:
        with self.db.connection() as conn:
            self._put_setting(conn, key, value)

    def _put_setting(self, conn: sqlite3.Connection, key: str, value: Any) -> None:
        text = json.dumps(value, ensure_ascii=False)
        if key in GLOBAL_SETTINGS:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, text),
            )
            return
        conn.execute(
            "INSERT INTO profile_settings(profile_id, key, value) VALUES (?, ?, ?) "
            "ON CONFLICT(profile_id, key) DO UPDATE SET value = excluded.value",
            (self.profile_id, key, text),
        )

    def save_question_order(self, film_ids: list[int]) -> None:
        """Order in which the rating queue asks for popular films (most informative first)."""
        self.set_setting("question_order", [int(f) for f in film_ids])

    def question_order(self) -> list[int]:
        return [int(f) for f in self.get_setting("question_order", [])]

    def get_user_settings(self) -> UserSettings:
        return UserSettings(
            my_profiles=list(self.get_setting("my_profiles", [])),
            my_providers=self.get_setting("my_providers", None),
            queue_size=int(self.get_setting("queue_size", DEFAULT_QUEUE_SIZE)),
            queue_min_year=int(self.get_setting("queue_min_year", 0)),
            excluded_genres=[str(g) for g in self.get_setting("excluded_genres", [])],
            imports_opt_in=bool(self.get_setting("imports_opt_in", False)),
        )

    def update_user_settings(
        self,
        *,
        my_profiles: list[str] | None = None,
        my_providers: list[int] | None = None,
        queue_size: int | None = None,
        queue_min_year: int | None = None,
        excluded_genres: list[str] | None = None,
    ) -> UserSettings:
        if queue_size is not None and not 0 <= int(queue_size) <= MAX_QUEUE_SIZE:
            raise ValueError(f"Größe der Warteschlange muss zwischen 0 und {MAX_QUEUE_SIZE} liegen")
        if queue_min_year is not None and not 0 <= int(queue_min_year) <= MAX_MIN_YEAR:
            raise ValueError(f"Das früheste Jahr muss zwischen 0 und {MAX_MIN_YEAR} liegen")
        if my_profiles is not None:
            self.set_setting("my_profiles", list(my_profiles))
        if my_providers is not None:
            self.set_setting("my_providers", [int(p) for p in my_providers])
        if queue_size is not None:
            self.set_setting("queue_size", int(queue_size))
        if queue_min_year is not None:
            self.set_setting("queue_min_year", int(queue_min_year))
        if excluded_genres is not None:
            names = dict.fromkeys(g.strip() for g in excluded_genres)
            self.set_setting("excluded_genres", [g for g in names if g])
        return self.get_user_settings()

    # --- films ----------------------------------------------------------------------------
    def upsert_movielens_films(self, films: Iterable[MovieLensFilm]) -> int:
        items = list(films)
        with self.db.connection() as conn:
            by_ml = {
                r[0]: r[1]
                for r in conn.execute(
                    "SELECT movielens_id, id FROM films WHERE movielens_id IS NOT NULL"
                )
            }
            by_tmdb = {
                r[0]: (r[1], r[2])
                for r in conn.execute(
                    "SELECT tmdb_id, id, movielens_id FROM films WHERE tmdb_id IS NOT NULL"
                )
            }
            updates: list[tuple[Any, ...]] = []
            inserts: list[tuple[Any, ...]] = []
            for f in items:
                ml_fields = (
                    f.title,
                    f.year,
                    json.dumps(list(f.genres), ensure_ascii=False),
                    int(f.count),
                    None if f.mean is None else float(f.mean),
                    int(f.popularity_rank),
                )
                tmdb = int(f.tmdb_id) if f.tmdb_id is not None else None
                if f.movielens_id in by_ml:
                    film_id = by_ml[f.movielens_id]
                    owner = by_tmdb.get(tmdb) if tmdb is not None else None
                    tmdb_ok = tmdb if owner is None or owner[0] == film_id else None
                    updates.append((*ml_fields, f.movielens_id, tmdb_ok, film_id))
                elif tmdb is not None and tmdb in by_tmdb and by_tmdb[tmdb][1] is None:
                    film_id = by_tmdb[tmdb][0]
                    updates.append((*ml_fields, f.movielens_id, tmdb, film_id))
                    by_tmdb[tmdb] = (film_id, f.movielens_id)
                    by_ml[f.movielens_id] = film_id
                else:
                    tmdb_ok = tmdb if tmdb is not None and tmdb not in by_tmdb else None
                    inserts.append((f.movielens_id, tmdb_ok, *ml_fields))
                    if tmdb_ok is not None:
                        by_tmdb[tmdb_ok] = (-1, f.movielens_id)
            conn.executemany(
                "UPDATE films SET ml_title = ?, ml_year = ?, ml_genres = ?, ml_count = ?, "
                "ml_mean = ?, "
                "popularity_rank = ?, movielens_id = ?, tmdb_id = COALESCE(tmdb_id, ?) WHERE id "
                "= ?",
                updates,
            )
            conn.executemany(
                "INSERT INTO films (movielens_id, tmdb_id, ml_title, ml_year, ml_genres, ml_count, "
                "ml_mean, popularity_rank) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                inserts,
            )
        return len(items)

    def upsert_tmdb_details(self, details: Any, fetched_at: datetime | None = None) -> int:
        """Store TMDB metadata (a `tmdb.MovieDetails`); returns the film id."""
        fetched = _iso(fetched_at) if fetched_at is not None else self._now()
        values = (
            details.title,
            details.original_title,
            details.year,
            details.runtime,
            json.dumps(list(details.genres), ensure_ascii=False),
            details.poster_path,
            details.vote_average,
            details.vote_count,
            details.release_date,
            details.popularity,
            fetched,
        )
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT id FROM films WHERE tmdb_id = ?", (details.tmdb_id,)
            ).fetchone()
            if row is None:
                cur = conn.execute(
                    "INSERT INTO films (title, original_title, year, runtime, genres, poster_path, "
                    "vote_average, vote_count, release_date, popularity, meta_fetched_at, tmdb_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*values, details.tmdb_id),
                )
                return int(cur.lastrowid or 0)
            conn.execute(
                "UPDATE films SET title = ?, original_title = ?, year = ?, runtime = ?, genres "
                "= ?, "
                "poster_path = ?, vote_average = ?, vote_count = ?, release_date = ?, "
                "popularity = ?, meta_fetched_at = ? WHERE id = ?",
                (*values, row["id"]),
            )
            return int(row["id"])

    def set_film_offers(
        self, film_id: int, offers: Sequence[Any], fetched_at: datetime | None = None
    ) -> None:
        fetched = _iso(fetched_at) if fetched_at is not None else self._now()
        with self.db.connection() as conn:
            conn.execute("DELETE FROM film_offers WHERE film_id = ?", (film_id,))
            conn.executemany(
                "INSERT OR IGNORE INTO film_offers (film_id, provider_id, provider_name, "
                "logo_path, "
                "category, display_priority) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        film_id,
                        o.provider_id,
                        o.provider_name,
                        o.logo_path,
                        o.category,
                        o.display_priority,
                    )
                    for o in offers
                ],
            )
            conn.execute(
                "UPDATE films SET providers_fetched_at = ? WHERE id = ?", (fetched, film_id)
            )

    def ensure_film(self, tmdb_id: int, title: str | None = None, year: int | None = None) -> int:
        with self.db.connection() as conn:
            row = conn.execute("SELECT id FROM films WHERE tmdb_id = ?", (tmdb_id,)).fetchone()
            if row is not None:
                return int(row["id"])
            cur = conn.execute(
                "INSERT INTO films (tmdb_id, title, year) VALUES (?, ?, ?)", (tmdb_id, title, year)
            )
            return int(cur.lastrowid or 0)

    def get_film(self, film_id: int) -> Film | None:
        with self.db.connection() as conn:
            row = conn.execute(
                f"SELECT {FILM_COLUMNS} FROM films WHERE id = ?", (film_id,)
            ).fetchone()
        return None if row is None else _film(row)

    def get_films(self, film_ids: Iterable[int]) -> dict[int, Film]:
        ids = list(dict.fromkeys(int(i) for i in film_ids))
        result: dict[int, Film] = {}
        with self.db.connection() as conn:
            for chunk in _chunks(ids):
                marks = ",".join("?" * len(chunk))
                for row in conn.execute(
                    f"SELECT {FILM_COLUMNS} FROM films WHERE id IN ({marks})", chunk
                ):
                    result[row["id"]] = _film(row)
        return result

    def film_id_for_tmdb(self, tmdb_id: int) -> int | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT id FROM films WHERE tmdb_id = ?", (tmdb_id,)).fetchone()
        return None if row is None else int(row["id"])

    def film_ids_for_tmdb(self, tmdb_ids: Iterable[int]) -> dict[int, int]:
        """tmdb_id -> film_id for the given TMDB ids (unknown ids are left out)."""
        ids = list(dict.fromkeys(int(i) for i in tmdb_ids))
        result: dict[int, int] = {}
        with self.db.connection() as conn:
            for chunk in _chunks(ids):
                marks = ",".join("?" * len(chunk))
                for row in conn.execute(
                    f"SELECT tmdb_id, id FROM films WHERE tmdb_id IN ({marks})", chunk
                ):
                    result[int(row[0])] = int(row[1])
        return result

    def film_id_for_movielens(self, movielens_id: int) -> int | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT id FROM films WHERE movielens_id = ?", (int(movielens_id),)
            ).fetchone()
        return None if row is None else int(row["id"])

    def movielens_film_map(self) -> dict[int, int]:
        """movielens_id -> film_id for all films."""
        with self.db.connection() as conn:
            rows = conn.execute("SELECT movielens_id, id FROM films WHERE movielens_id IS NOT NULL")
            return {int(r[0]): int(r[1]) for r in rows}

    def film_offers(self, film_ids: Iterable[int]) -> dict[int, list[Offer]]:
        ids = list(dict.fromkeys(int(i) for i in film_ids))
        result: dict[int, list[Offer]] = {}
        with self.db.connection() as conn:
            for chunk in _chunks(ids):
                marks = ",".join("?" * len(chunk))
                rows = conn.execute(
                    "SELECT film_id, provider_id, provider_name, logo_path, category, "
                    "display_priority "
                    f"FROM film_offers WHERE film_id IN ({marks}) "
                    "ORDER BY display_priority, provider_name",
                    chunk,
                )
                for r in rows:
                    result.setdefault(r["film_id"], []).append(
                        Offer(
                            r["provider_id"],
                            r["provider_name"],
                            r["logo_path"],
                            r["category"],
                            r["display_priority"],
                        )
                    )
        return result

    def all_offers(self) -> dict[int, list[Offer]]:
        result: dict[int, list[Offer]] = {}
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT film_id, provider_id, provider_name, logo_path, category, display_priority "
                "FROM film_offers ORDER BY display_priority, provider_name"
            )
            for r in rows:
                result.setdefault(r["film_id"], []).append(
                    Offer(
                        r["provider_id"],
                        r["provider_name"],
                        r["logo_path"],
                        r["category"],
                        r["display_priority"],
                    )
                )
        return result

    def _stale(self, film_ids: Iterable[int], column: str, max_age_days: int) -> list[int]:
        ids = list(dict.fromkeys(int(i) for i in film_ids))
        cutoff = _iso(self.clock() - timedelta(days=max_age_days))
        stale: set[int] = set()
        with self.db.connection() as conn:
            for chunk in _chunks(ids):
                marks = ",".join("?" * len(chunk))
                rows = conn.execute(
                    f"SELECT id FROM films WHERE id IN ({marks}) AND tmdb_id IS NOT NULL "
                    f"AND ({column} IS NULL OR {column} < ?)",
                    (*chunk, cutoff),
                )
                stale.update(int(r[0]) for r in rows)
        return [i for i in ids if i in stale]

    def films_missing_metadata(self, film_ids: Iterable[int], max_age_days: int = 30) -> list[int]:
        return self._stale(film_ids, "meta_fetched_at", max_age_days)

    def films_missing_offers(self, film_ids: Iterable[int], max_age_days: int = 7) -> list[int]:
        return self._stale(film_ids, "providers_fetched_at", max_age_days)

    def films_never_checked(self, film_ids: Iterable[int]) -> list[int]:
        """Films with a TMDB id whose details or providers were never fetched (unlike stale
        data, the filters know nothing about runtime or providers for these)."""
        ids = list(dict.fromkeys(int(i) for i in film_ids))
        found: set[int] = set()
        with self.db.connection() as conn:
            for chunk in _chunks(ids):
                marks = ",".join("?" * len(chunk))
                rows = conn.execute(
                    f"SELECT id FROM films WHERE id IN ({marks}) AND tmdb_id IS NOT NULL "
                    "AND (meta_fetched_at IS NULL OR providers_fetched_at IS NULL)",
                    chunk,
                )
                found.update(int(r[0]) for r in rows)
        return [i for i in ids if i in found]

    def popular_film_ids(self, limit: int, min_year: int = 0) -> list[int]:
        """Films with movielens_id and tmdb_id ordered by popularity rank.

        Films from before `min_year` are left out; films without a known year stay."""
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM films WHERE movielens_id IS NOT NULL AND tmdb_id IS NOT NULL "
                "AND COALESCE(year, ml_year, ?) >= ? ORDER BY popularity_rank, id LIMIT ?",
                (int(min_year), int(min_year), int(limit)),
            )
            return [int(r[0]) for r in rows]

    def search_films(self, query: str, limit: int = 20) -> list[Film]:
        pattern = f"%{query.strip().lower()}%"
        with self.db.connection() as conn:
            rows = conn.execute(
                f"SELECT {FILM_COLUMNS} FROM films WHERE py_lower(title) LIKE ? "
                "OR py_lower(original_title) LIKE ? OR py_lower(ml_title) LIKE ? "
                "ORDER BY popularity_rank IS NULL, popularity_rank, id LIMIT ?",
                (pattern, pattern, pattern, int(limit)),
            ).fetchall()
        return [_film(r) for r in rows]

    def count_films(self) -> int:
        with self.db.connection() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM films").fetchone()[0])

    def genres(self) -> list[str]:
        names: set[str] = set()
        with self.db.connection() as conn:
            for row in conn.execute("SELECT genres, ml_genres FROM films"):
                tmdb = json.loads(row["genres"] or "[]")
                names.update(tmdb or german_genres(json.loads(row["ml_genres"] or "[]")))
        return sorted(n for n in names if n)

    # --- providers ------------------------------------------------------------------------
    def upsert_providers(self, providers: Sequence[Any]) -> None:
        with self.db.connection() as conn:
            conn.executemany(
                "INSERT INTO providers (provider_id, name, logo_path, display_priority) VALUES "
                "(?, ?, ?, ?) "
                "ON CONFLICT(provider_id) DO UPDATE SET name = excluded.name, "
                "logo_path = excluded.logo_path, display_priority = excluded.display_priority",
                [(p.provider_id, p.name, p.logo_path, p.display_priority) for p in providers],
            )

    def list_providers(self) -> list[Provider]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT provider_id, name, logo_path, display_priority FROM providers "
                "ORDER BY display_priority, name"
            )
            return [Provider(r[0], r[1], r[2], r[3]) for r in rows]

    # --- ratings and statuses -------------------------------------------------------------
    def _require_film(self, conn: sqlite3.Connection, film_id: int) -> None:
        if conn.execute("SELECT 1 FROM films WHERE id = ?", (film_id,)).fetchone() is None:
            raise KeyError(f"Film {film_id} nicht gefunden")

    def _state(self, conn: sqlite3.Connection, film_id: int) -> dict[str, Any]:
        key = (self.profile_id, film_id)
        rating = conn.execute(
            "SELECT score, rated_at FROM ratings WHERE profile_id = ? AND film_id = ?", key
        ).fetchone()
        status = conn.execute(
            "SELECT status FROM film_status WHERE profile_id = ? AND film_id = ?", key
        ).fetchone()
        deferred = conn.execute(
            "SELECT seq FROM deferred WHERE profile_id = ? AND film_id = ?", key
        ).fetchone()
        return {
            "score": None if rating is None else rating["score"],
            "rated_at": None if rating is None else rating["rated_at"],
            "status": None if status is None else status["status"],
            "deferred": None if deferred is None else deferred["seq"],
        }

    def _log(self, conn: sqlite3.Connection, film_id: int, action: str) -> None:
        conn.execute(
            "INSERT INTO actions (profile_id, film_id, action, prev, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                self.profile_id,
                film_id,
                action,
                json.dumps(self._state(conn, film_id)),
                self._now(),
            ),
        )

    def set_rating(self, film_id: int, score: int, *, log_action: bool = True) -> None:
        note = validate_note(score)
        with self.db.connection() as conn:
            self._require_film(conn, film_id)
            if log_action:
                self._log(conn, film_id, ACTION_RATE)
            conn.execute(
                "INSERT INTO ratings (profile_id, film_id, score, rated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(profile_id, film_id) DO UPDATE SET score = excluded.score, "
                "rated_at = excluded.rated_at",
                (self.profile_id, film_id, note, self._now()),
            )
            conn.execute(
                "DELETE FROM film_status WHERE profile_id = ? AND film_id = ?",
                (self.profile_id, film_id),
            )

    def delete_rating(self, film_id: int) -> bool:
        with self.db.connection() as conn:
            cur = conn.execute(
                "DELETE FROM ratings WHERE profile_id = ? AND film_id = ?",
                (self.profile_id, film_id),
            )
            return cur.rowcount > 0

    def get_rating(self, film_id: int) -> int | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT score FROM ratings WHERE profile_id = ? AND film_id = ?",
                (self.profile_id, film_id),
            ).fetchone()
        return None if row is None else int(row["score"])

    def ratings_for_films(self, film_ids: Iterable[int]) -> dict[int, int]:
        """film_id -> note for the given films (unrated films are left out)."""
        ids = list(dict.fromkeys(int(i) for i in film_ids))
        result: dict[int, int] = {}
        with self.db.connection() as conn:
            for chunk in _chunks(ids):
                marks = ",".join("?" * len(chunk))
                for row in conn.execute(
                    "SELECT film_id, score FROM ratings WHERE profile_id = ? "
                    f"AND film_id IN ({marks})",
                    (self.profile_id, *chunk),
                ):
                    result[int(row[0])] = int(row[1])
        return result

    def list_ratings(self, query: str | None = None) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            columns = ", ".join("f." + c.strip() for c in FILM_COLUMNS.split(","))
            rows = conn.execute(
                f"SELECT r.score, r.rated_at, {columns} "
                "FROM ratings r JOIN films f ON f.id = r.film_id WHERE r.profile_id = ? "
                "ORDER BY r.rated_at DESC, r.film_id DESC",
                (self.profile_id,),
            ).fetchall()
        needle = (query or "").strip().lower()
        result: list[dict[str, Any]] = []
        for row in rows:
            film = _film(row)
            haystack = " ".join(
                x for x in (film.display_title, film.original_title or "", film.ml_title or "") if x
            ).lower()
            if needle and needle not in haystack:
                continue
            result.append(
                {
                    "film_id": film.id,
                    "tmdb_id": film.tmdb_id,
                    "movielens_id": film.movielens_id,
                    "title": film.display_title,
                    "original_title": film.original_title,
                    "year": film.display_year,
                    "score": int(row["score"]),
                    "rated_at": row["rated_at"],
                    "poster_path": film.poster_path,
                }
            )
        return result

    def count_ratings(self) -> int:
        with self.db.connection() as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM ratings WHERE profile_id = ?", (self.profile_id,)
                ).fetchone()[0]
            )

    def ratings_for_cf(self) -> dict[int, int]:
        """{movielens_id: note} for all rated films with a MovieLens id."""
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT f.movielens_id, r.score FROM ratings r JOIN films f ON f.id = r.film_id "
                "WHERE r.profile_id = ? AND f.movielens_id IS NOT NULL",
                (self.profile_id,),
            )
            return {int(r[0]): int(r[1]) for r in rows}

    def rated_genres(self) -> list[tuple[int, list[str]]]:
        """(note, genres) of the rated films the taste model can use (with MovieLens id)."""
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT r.score, f.genres, f.ml_genres FROM ratings r "
                "JOIN films f ON f.id = r.film_id "
                "WHERE r.profile_id = ? AND f.movielens_id IS NOT NULL",
                (self.profile_id,),
            ).fetchall()
        return [
            (int(r[0]), json.loads(r[1] or "[]") or german_genres(json.loads(r[2] or "[]")))
            for r in rows
        ]

    def _set_status(self, film_id: int, status: str, log_action: str | None) -> None:
        with self.db.connection() as conn:
            self._require_film(conn, film_id)
            if log_action:
                self._log(conn, film_id, log_action)
            conn.execute(
                "INSERT INTO film_status (profile_id, film_id, status, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(profile_id, film_id) DO UPDATE SET status = excluded.status, "
                "updated_at = excluded.updated_at",
                (self.profile_id, film_id, status, self._now()),
            )

    def mark_not_seen(self, film_id: int, *, log_action: bool = True) -> None:
        self._set_status(film_id, STATUS_NOT_SEEN, ACTION_NOT_SEEN if log_action else None)

    def mark_not_interested(self, film_id: int) -> None:
        self._set_status(film_id, STATUS_NOT_INTERESTED, None)

    def defer(self, film_id: int, *, log_action: bool = True) -> None:
        with self.db.connection() as conn:
            self._require_film(conn, film_id)
            if log_action:
                self._log(conn, film_id, ACTION_LATER)
            seq = int(
                conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM deferred WHERE profile_id = ?",
                    (self.profile_id,),
                ).fetchone()[0]
            )
            conn.execute(
                "INSERT INTO deferred (profile_id, film_id, seq) VALUES (?, ?, ?) "
                "ON CONFLICT(profile_id, film_id) DO UPDATE SET seq = excluded.seq",
                (self.profile_id, film_id, seq),
            )

    def undo_last(self) -> dict[str, Any] | None:
        """Revert the most recent queue action; returns {"action", "film_id"} or None."""
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT id, film_id, action, prev FROM actions WHERE profile_id = ? "
                "ORDER BY id DESC LIMIT 1",
                (self.profile_id,),
            ).fetchone()
            if row is None:
                return None
            film_id = int(row["film_id"])
            prev = json.loads(row["prev"])
            if prev.get("score") is None:
                conn.execute(
                    "DELETE FROM ratings WHERE profile_id = ? AND film_id = ?",
                    (self.profile_id, film_id),
                )
            else:
                conn.execute(
                    "INSERT INTO ratings (profile_id, film_id, score, rated_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(profile_id, film_id) DO UPDATE SET score = excluded.score, "
                    "rated_at = excluded.rated_at",
                    (self.profile_id, film_id, prev["score"], prev.get("rated_at") or self._now()),
                )
            if prev.get("status") is None:
                conn.execute(
                    "DELETE FROM film_status WHERE profile_id = ? AND film_id = ?",
                    (self.profile_id, film_id),
                )
            else:
                conn.execute(
                    "INSERT INTO film_status (profile_id, film_id, status, updated_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(profile_id, film_id) DO UPDATE SET status = excluded.status",
                    (self.profile_id, film_id, prev["status"], self._now()),
                )
            if prev.get("deferred") is None:
                conn.execute(
                    "DELETE FROM deferred WHERE profile_id = ? AND film_id = ?",
                    (self.profile_id, film_id),
                )
            else:
                conn.execute(
                    "INSERT INTO deferred (profile_id, film_id, seq) VALUES (?, ?, ?) "
                    "ON CONFLICT(profile_id, film_id) DO UPDATE SET seq = excluded.seq",
                    (self.profile_id, film_id, prev["deferred"]),
                )
            conn.execute("DELETE FROM actions WHERE id = ?", (row["id"],))
            return {"action": row["action"], "film_id": film_id}

    def statuses(self) -> dict[int, str]:
        with self.db.connection() as conn:
            return {
                int(r[0]): str(r[1])
                for r in conn.execute(
                    "SELECT film_id, status FROM film_status WHERE profile_id = ?",
                    (self.profile_id,),
                )
            }

    def rated_film_ids(self) -> set[int]:
        with self.db.connection() as conn:
            return {
                int(r[0])
                for r in conn.execute(
                    "SELECT film_id FROM ratings WHERE profile_id = ?", (self.profile_id,)
                )
            }

    def deferred_order(self) -> dict[int, int]:
        """film_id -> defer sequence number (higher = deferred later)."""
        with self.db.connection() as conn:
            return {
                int(r[0]): int(r[1])
                for r in conn.execute(
                    "SELECT film_id, seq FROM deferred WHERE profile_id = ?", (self.profile_id,)
                )
            }

    def count_status(self, status: str) -> int:
        with self.db.connection() as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM film_status WHERE profile_id = ? AND status = ?",
                    (self.profile_id, status),
                ).fetchone()[0]
            )

    # --- watch events and matching --------------------------------------------------------
    def upsert_watch_event(self, event: Any) -> str:
        """Insert or update by (source, profile, raw_title). Returns inserted/updated/unchanged."""
        values = {
            "first_seen": _iso(event.first_seen),
            "last_seen": _iso(event.last_seen),
            "total_watch_seconds": event.total_watch_seconds,
            "max_position_seconds": event.max_position_seconds,
            "sessions": int(event.sessions),
            "year": event.year,
            "kind": event.kind,
        }
        key = (event.source, event.profile, event.raw_title)
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM watch_events WHERE source = ? AND profile = ? AND raw_title = ?", key
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO watch_events (source, profile, raw_title, tmdb_id, movielens_id, "
                    "first_seen, last_seen, total_watch_seconds, max_position_seconds, "
                    "sessions, hints, "
                    "year, kind, match_status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        *key,
                        event.tmdb_id,
                        event.movielens_id,
                        values["first_seen"],
                        values["last_seen"],
                        values["total_watch_seconds"],
                        values["max_position_seconds"],
                        values["sessions"],
                        json.dumps(event.hints, ensure_ascii=False),
                        values["year"],
                        values["kind"],
                        "matched" if event.tmdb_id else "pending",
                    ),
                )
                return "inserted"
            hints = json.loads(row["hints"] or "{}")
            merged = {**hints, **event.hints}
            changed = any(row[k] != v for k, v in values.items()) or merged != hints
            if not changed:
                return "unchanged"
            conn.execute(
                "UPDATE watch_events SET first_seen = ?, last_seen = ?, total_watch_seconds = ?, "
                "max_position_seconds = ?, sessions = ?, year = ?, kind = ?, hints = ?, "
                "tmdb_id = COALESCE(tmdb_id, ?), movielens_id = COALESCE(movielens_id, ?) WHERE "
                "id = ?",
                (
                    values["first_seen"],
                    values["last_seen"],
                    values["total_watch_seconds"],
                    values["max_position_seconds"],
                    values["sessions"],
                    values["year"],
                    values["kind"],
                    json.dumps(merged, ensure_ascii=False),
                    event.tmdb_id,
                    event.movielens_id,
                    row["id"],
                ),
            )
            return "updated"

    def merge_event_hints(
        self, source: str, profile: str, raw_title: str, hints: dict[str, Any]
    ) -> bool:
        """Merge hints into an event; creates a hint-only event if needed (returns True then)."""
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT id, hints FROM watch_events WHERE source = ? AND profile = ? AND "
                "raw_title = ?",
                (source, profile, raw_title),
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO watch_events (source, profile, raw_title, sessions, hints) "
                    "VALUES (?, ?, ?, 0, ?)",
                    (source, profile, raw_title, json.dumps(hints, ensure_ascii=False)),
                )
                return True
            merged = {**json.loads(row["hints"] or "{}"), **hints}
            conn.execute(
                "UPDATE watch_events SET hints = ? WHERE id = ?",
                (json.dumps(merged, ensure_ascii=False), row["id"]),
            )
            return False

    def list_watch_events(self) -> list[StoredEvent]:
        with self.db.connection() as conn:
            return [_event(r) for r in conn.execute("SELECT * FROM watch_events ORDER BY id")]

    def events_with_films(self) -> list[StoredEvent]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT * FROM watch_events WHERE tmdb_id IS NOT NULL ORDER BY id")
            return [_event(r) for r in rows]

    def count_watch_events(self) -> int:
        with self.db.connection() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM watch_events").fetchone()[0])

    def profiles(self) -> list[str]:
        with self.db.connection() as conn:
            return sorted(
                {str(r[0]) for r in conn.execute("SELECT DISTINCT profile FROM watch_events")}
            )

    def pending_titles(self) -> list[dict[str, Any]]:
        """Distinct raw titles without tmdb_id that are not ignored/unmatched."""
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT raw_title, MAX(year) AS year, MIN(source) AS source, MAX(last_seen) AS "
                "last_seen, "
                "MIN(CASE WHEN kind = 'movie' THEN 0 ELSE 1 END) AS ambiguous "
                "FROM watch_events WHERE tmdb_id IS NULL AND match_status = 'pending' "
                "GROUP BY raw_title ORDER BY MIN(id)"
            ).fetchall()
        return [
            {
                "raw_title": r["raw_title"],
                "year": r["year"],
                "source": r["source"],
                "last_seen": r["last_seen"],
                "kind": "ambiguous" if r["ambiguous"] else "movie",
            }
            for r in rows
        ]

    def assign_title(self, raw_title: str, tmdb_id: int) -> int:
        """Attach a TMDB id (and MovieLens id if known) to all events with this raw title."""
        film_id = self.ensure_film(tmdb_id)
        with self.db.connection() as conn:
            ml = conn.execute("SELECT movielens_id FROM films WHERE id = ?", (film_id,)).fetchone()[
                0
            ]
            cur = conn.execute(
                "UPDATE watch_events SET tmdb_id = ?, movielens_id = ?, match_status = 'matched' "
                "WHERE raw_title = ?",
                (tmdb_id, ml, raw_title),
            )
            return cur.rowcount

    def mark_title_series(self, raw_title: str) -> None:
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE watch_events SET match_status = 'series' WHERE raw_title = ?", (raw_title,)
            )

    def relink_movielens_ids(self) -> int:
        with self.db.connection() as conn:
            cur = conn.execute(
                "UPDATE watch_events SET movielens_id = (SELECT f.movielens_id FROM films f "
                "WHERE f.tmdb_id = watch_events.tmdb_id) WHERE tmdb_id IS NOT NULL AND "
                "movielens_id IS NULL "
                "AND EXISTS (SELECT 1 FROM films f WHERE f.tmdb_id = watch_events.tmdb_id "
                "AND f.movielens_id IS NOT NULL)"
            )
            return cur.rowcount

    def add_unmatched(
        self,
        raw_title: str,
        *,
        source: str,
        year: int | None,
        best_score: float | None,
        best_title: str | None,
    ) -> int:
        with self.db.connection() as conn:
            conn.execute(
                "INSERT INTO unmatched (raw_title, year, source, best_score, best_title, "
                "created_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(raw_title) DO UPDATE SET "
                "best_score = excluded.best_score, best_title = excluded.best_title, year = "
                "excluded.year",
                (raw_title, year, source, best_score, best_title, self._now()),
            )
            conn.execute(
                "UPDATE watch_events SET match_status = 'unmatched' WHERE raw_title = ? AND "
                "tmdb_id IS NULL",
                (raw_title,),
            )
            return int(
                conn.execute(
                    "SELECT id FROM unmatched WHERE raw_title = ?", (raw_title,)
                ).fetchone()[0]
            )

    def _unmatched_rows(self, where: str, params: tuple[Any, ...]) -> list[UnmatchedTitle]:
        with self.db.connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM unmatched WHERE {where} ORDER BY id", params
            ).fetchall()
            result = []
            for r in rows:
                profiles = sorted(
                    {
                        str(p[0])
                        for p in conn.execute(
                            "SELECT DISTINCT profile FROM watch_events WHERE raw_title = ?",
                            (r["raw_title"],),
                        )
                    }
                )
                result.append(
                    UnmatchedTitle(
                        id=r["id"],
                        raw_title=r["raw_title"],
                        year=r["year"],
                        source=r["source"],
                        best_score=r["best_score"],
                        best_title=r["best_title"],
                        status=r["status"],
                        profiles=profiles,
                    )
                )
            return result

    def list_unmatched(self, status: str = "open") -> list[UnmatchedTitle]:
        return self._unmatched_rows("status = ?", (status,))

    def get_unmatched(self, unmatched_id: int) -> UnmatchedTitle | None:
        rows = self._unmatched_rows("id = ?", (unmatched_id,))
        return rows[0] if rows else None

    def resolve_unmatched(self, unmatched_id: int, tmdb_id: int) -> int:
        item = self.get_unmatched(unmatched_id)
        if item is None:
            raise KeyError(f"Eintrag {unmatched_id} nicht gefunden")
        count = self.assign_title(item.raw_title, tmdb_id)
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE unmatched SET status = 'resolved', resolved_tmdb_id = ? WHERE id = ?",
                (tmdb_id, unmatched_id),
            )
        return count

    def ignore_unmatched(self, unmatched_id: int) -> None:
        item = self.get_unmatched(unmatched_id)
        if item is None:
            raise KeyError(f"Eintrag {unmatched_id} nicht gefunden")
        with self.db.connection() as conn:
            conn.execute("UPDATE unmatched SET status = 'ignored' WHERE id = ?", (unmatched_id,))
            conn.execute(
                "UPDATE watch_events SET match_status = 'ignored' WHERE raw_title = ? AND "
                "tmdb_id IS NULL",
                (item.raw_title,),
            )

    # --- recommendations, twins, new releases ---------------------------------------------
    def save_recommendations(self, recs: Sequence[Any], meta: dict[str, Any]) -> None:
        me = self.profile_id
        with self.db.connection() as conn:
            conn.execute("DELETE FROM recommendations WHERE profile_id = ?", (self.profile_id,))
            conn.executemany(
                "INSERT INTO recommendations (profile_id, movielens_id, film_id, score, support, "
                "twin_mean, rank) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (me, r.movielens_id, r.film_id, r.score, r.support, r.twin_mean, r.rank)
                    for r in recs
                ],
            )
            self._put_setting(conn, "recs_meta", meta)

    def recommendation_rows(self) -> list[tuple[Any, ...]]:
        """Everything the filters need about each recommendation, in rank order, in one query:
        (film_id, score, support, twin_mean, year, runtime, genres, vote_average, checked).
        year falls back to MovieLens, genres stay raw JSON (TMDB, else MovieLens)."""
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT f.id, r.score, r.support, r.twin_mean, COALESCE(f.year, f.ml_year), "
                "f.runtime, f.genres, f.ml_genres, f.vote_average, "
                "f.tmdb_id IS NULL OR (f.meta_fetched_at IS NOT NULL "
                "AND f.providers_fetched_at IS NOT NULL) "
                "FROM recommendations r JOIN films f ON f.id = r.film_id WHERE r.profile_id = ? "
                "ORDER BY r.rank",
                (self.profile_id,),
            ).fetchall()
        return [tuple(r) for r in rows]

    def offer_pairs(self) -> dict[int, tuple[tuple[int, str], ...]]:
        """(provider_id, category) per film, for filtering only."""
        result: dict[int, list[tuple[int, str]]] = {}
        with self.db.connection() as conn:
            for film_id, provider_id, category in conn.execute(
                "SELECT film_id, provider_id, category FROM film_offers"
            ):
                result.setdefault(film_id, []).append((provider_id, category))
        return {k: tuple(v) for k, v in result.items()}

    def load_recommendations(self) -> list[StoredRecommendation]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT movielens_id, film_id, score, support, twin_mean, rank FROM "
                "recommendations WHERE profile_id = ? ORDER BY rank",
                (self.profile_id,),
            )
            return [StoredRecommendation(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]

    def save_twins(self, twins: Sequence[StoredTwin]) -> None:
        with self.db.connection() as conn:
            conn.execute("DELETE FROM twins WHERE profile_id = ?", (self.profile_id,))
            conn.executemany(
                "INSERT INTO twins (profile_id, rank, ml_user_id, similarity, overlap, top_movies) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        self.profile_id,
                        t.rank,
                        t.ml_user_id,
                        t.similarity,
                        t.overlap,
                        json.dumps(t.top_movies, ensure_ascii=False),
                    )
                    for t in twins
                ],
            )

    def load_twins(self) -> list[StoredTwin]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT rank, ml_user_id, similarity, overlap, top_movies FROM twins "
                "WHERE profile_id = ? ORDER BY rank",
                (self.profile_id,),
            )
            return [StoredTwin(r[0], r[1], r[2], r[3], json.loads(r[4])) for r in rows]

    def save_new_releases(self, film_ids: Sequence[int]) -> None:
        now = self._now()
        with self.db.connection() as conn:
            conn.execute("DELETE FROM new_releases WHERE profile_id = ?", (self.profile_id,))
            conn.executemany(
                "INSERT OR IGNORE INTO new_releases (profile_id, film_id, rank, fetched_at) "
                "VALUES (?, ?, ?, ?)",
                [(self.profile_id, fid, rank, now) for rank, fid in enumerate(film_ids, start=1)],
            )

    def list_new_releases(self) -> list[int]:
        with self.db.connection() as conn:
            return [
                int(r[0])
                for r in conn.execute(
                    "SELECT film_id FROM new_releases WHERE profile_id = ? ORDER BY rank",
                    (self.profile_id,),
                )
            ]

    # --- TMDB response cache --------------------------------------------------------------
    def cache_get(self, key: str) -> tuple[Any, datetime] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT payload, fetched_at FROM tmdb_cache WHERE key = ?", (key,)
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["payload"]), _parse_dt(row["fetched_at"])

    def cache_payloads(self, keys: Iterable[str]) -> dict[str, Any]:
        """Payloads of all cached keys, however old (keys that were never fetched are left out)."""
        wanted = list(dict.fromkeys(keys))
        result: dict[str, Any] = {}
        with self.db.connection() as conn:
            for start in range(0, len(wanted), 900):
                chunk = wanted[start : start + 900]
                marks = ",".join("?" * len(chunk))
                rows = conn.execute(
                    f"SELECT key, payload FROM tmdb_cache WHERE key IN ({marks})", chunk
                )
                result.update((str(r[0]), json.loads(r[1])) for r in rows)
        return result

    def cache_put(self, key: str, payload: Any, fetched_at: datetime | None = None) -> None:
        fetched = (fetched_at or self.clock()).isoformat()
        with self.db.connection() as conn:
            conn.execute(
                "INSERT INTO tmdb_cache (key, payload, fetched_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET payload = excluded.payload, fetched_at = "
                "excluded.fetched_at",
                (key, json.dumps(payload, ensure_ascii=False), fetched),
            )
