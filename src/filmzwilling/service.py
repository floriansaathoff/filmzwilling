"""Application service: glues repository, MovieLens data, TMDB and the recommender together."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from rapidfuzz import fuzz, process

from filmzwilling import matching
from filmzwilling.backup import backup_ratings
from filmzwilling.config import RecommenderConfig, Settings
from filmzwilling.db import Database
from filmzwilling.evaluate import EvalResult, cross_validate
from filmzwilling.filters import (
    RecFilter,
    RecItem,
    apply_filters,
    filter_to_params,
    item_matches,
    parse_filter,
)
from filmzwilling.genres import german_genres
from filmzwilling.importers.common import ImportReport, ParseResult, store_events
from filmzwilling.importers.generic_csv import parse_generic_csv
from filmzwilling.importers.netflix import parse_netflix
from filmzwilling.importers.prime import detect_mapping, load_mapping, parse_prime, read_records
from filmzwilling.insights import (
    InsightConfig,
    build_insights,
    genre_profile,
    rating_histograms,
    timeline,
)
from filmzwilling.movielens import (
    ProcessedData,
    clean_ml_title,
    load_processed,
    move_article,
    parse_ml_title,
)
from filmzwilling.providers import default_provider_ids
from filmzwilling.quality import rating_quality
from filmzwilling.rating_queue import (
    SOURCE_POPULAR,
    Progress,
    QueueEntry,
    build_queue,
    queue_progress,
)
from filmzwilling.recommender import (
    Predictions,
    format_reason,
    predict_with_taste,
    recommend,
    user_arrays,
)
from filmzwilling.repository import (
    Film,
    MovieLensFilm,
    Offer,
    Repository,
    StoredRecommendation,
    StoredTwin,
)
from filmzwilling.scale import (
    FACTOR,
    MAX_NOTE,
    MIN_NOTE,
    OFFSET,
    from_ml,
    from_ml_array,
    validate_note,
)
from filmzwilling.taste import informative_order
from filmzwilling.themes import FilmText, ThemeQuery
from filmzwilling.tmdb import (
    RELATED_KINDS,
    MovieDetails,
    Provider,
    ProviderOffer,
    TMDBClient,
    TMDBError,
    Video,
    keywords_key,
    parse_movie,
    parse_offers,
    parse_videos,
    poster_url,
)
from filmzwilling.watchlinks import fetch_links, pick_link, tmdb_watch_url

log = logging.getLogger(__name__)

# Searches someone waits for: one retry and a short timeout, then local results only.
INTERACTIVE_RETRIES = 2
INTERACTIVE_TIMEOUT = 5.0
# Films without MovieLens data: note from the films TMDB relates to them ("Nachbarfilme").
NEIGHBOR_COUNT = 10
NEIGHBOR_MIN = 3
NEIGHBOR_CONFIDENT = 6

# Stored with every computation; results of an older model are recomputed in the background.
MODEL_VERSION = "taste-1"

NO_DATA_MESSAGE = "MovieLens-Daten fehlen. Bitte zuerst 'filmzwilling setup' ausführen."
OFFLINE_MESSAGE = "TMDB ist nicht verfügbar (Offline- oder Demo-Modus)."
# Films per round when TMDB details and providers are loaded for all recommendations.
BACKFILL_BATCH = 500
# Same for the films of the twins; small, so the twin someone looks at gets its turn quickly.
TWIN_BATCH = 100
# After a TMDB failure the twin films are not asked for again on every page view.
TWIN_RETRY_SECONDS = 300.0
# At most this many open (and this many unseen) films are weighed when picking questions.
QUESTION_POOL = 1500
# While TMDB data streams in, the filter list is rebuilt in the background at most this often.
ITEMS_REBUILD_SECONDS = 15.0
NOT_FOUND_NOTE = "Nicht in MovieLens gefunden."
# Buttons in the film sheet; more would not fit next to the trailer on a phone.
WATCH_OPTIONS = 4
AD_TIER = re.compile(r"\s+(basic\s+|standard\s+)?with ads$", re.IGNORECASE)
TMDB_MOVIE_URL = "https://www.themoviedb.org/movie/{}"
CATEGORY_LABELS = {
    "flatrate": "Abo",
    "free": "Gratis",
    "ads": "Mit Werbung",
    "rent": "Leihen",
    "buy": "Kaufen",
}


class ServiceError(Exception):
    """User-facing error with a German message."""


class TMDBUnavailableError(ServiceError):
    """TMDB cannot be used (offline or demo mode)."""


@dataclass(frozen=True)
class CheckResult:
    query: str
    found: bool
    movielens_id: int | None = None
    title: str | None = None
    year: int | None = None
    tmdb_id: int | None = None
    rating_count: int | None = None
    mean_rating: float | None = None
    popularity_rank: int | None = None
    total_movies: int | None = None
    queue_position: int | None = None
    queue_size: int | None = None
    queue_status: str | None = None
    movielens_title: str | None = None
    own_rating: int | None = None
    note: str | None = None


def german_number(value: float, digits: int = 1) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


def offer_dict(offer: Offer) -> dict[str, Any]:
    return {
        "provider_id": offer.provider_id,
        "name": offer.provider_name,
        "category": offer.category,
        "category_label": CATEGORY_LABELS.get(offer.category, offer.category),
        "logo_url": poster_url(offer.logo_path, "w92"),
    }


class FilmService:
    def __init__(
        self,
        settings: Settings,
        *,
        repo: Repository | None = None,
        data: ProcessedData | None = None,
        config: RecommenderConfig | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        root: FilmService | None = None,
    ) -> None:
        self.settings = settings
        # One service per app profile; those of added profiles share data and locks with `root`.
        self._root = root or self
        self._others: dict[int, FilmService] = {}
        self._others_lock = threading.Lock()
        self.config = config or RecommenderConfig()
        if repo is None:
            database = Database(settings.db_path)
            database.initialize()
            repo = Repository(database)
        self.repo = repo
        if not settings.offline and repo.get_setting("demo_mode"):
            # Demo data uses made-up TMDB ids: never ask the real API about them.
            self.settings = replace(settings, offline=True)
        self._data = data
        self._data_checked = data is not None
        self._data_lock = threading.Lock()
        self._transport = transport
        self._threads: dict[str, threading.Thread] = {}
        self._thread_lock = threading.Lock()
        # Shared: two profiles never compute at the same time (memory on a small server).
        self._compute_lock = root._compute_lock if root else threading.Lock()
        self._items_cache: list[RecItem] | None = None
        self._items_dirty = False
        self._items_built_at = 0.0
        self._tmdb_missing: set[int] = root._tmdb_missing if root else set()
        self._twin_first: int | None = None
        self._twin_failed_at: float | None = None
        # Shared: the jobs of several profiles take turns, so TMDB's rate limit holds.
        self._twin_lock: threading.Lock = root._twin_lock if root else threading.Lock()
        self._title_index: tuple[list[str], list[int]] | None = None
        self._insights_cache: tuple[Any, dict[str, Any]] | None = None
        self.last_error: str | None = None
        self._action_lock = threading.RLock()
        self._done_client_ids: OrderedDict[str, None] = OrderedDict()
        # Predictions for every MovieLens film from the last computation (search looks them up).
        self._model: tuple[str | None, Predictions] | None = None
        self._model_lock = threading.Lock()
        self._tmdb_columns: tuple[np.ndarray, np.ndarray] | None = None

    # --- profiles -------------------------------------------------------------------------
    def for_profile(self, profile_id: int) -> FilmService:
        """The service for another app profile (created once, then kept)."""
        root = self._root
        if profile_id == root.repo.profile_id:
            return root
        with root._others_lock:
            service = root._others.get(profile_id)
            if service is None:
                service = FilmService(
                    root.settings,
                    repo=root.repo.for_profile(profile_id),
                    config=root.config,
                    transport=root._transport,
                    root=root,
                )
                root._others[profile_id] = service
            return service

    def all_profiles(self) -> list[FilmService]:
        return [self.for_profile(p.id) for p in self.repo.list_profiles()]

    def delete_profile(self) -> None:
        """Delete this profile; its ratings stay as a CSV file in the backup folder."""
        backup_ratings(self.repo, self.settings.backups_dir)
        self.repo.delete_profile()
        with self._root._others_lock:
            self._root._others.pop(self.repo.profile_id, None)

    def _family(self) -> list[FilmService]:
        with self._root._others_lock:
            return [self._root, *self._root._others.values()]

    # --- infrastructure -------------------------------------------------------------------
    def data(self) -> ProcessedData | None:
        if self._root is not self:
            return self._root.data()
        if self._data_checked:
            return self._data
        with self._data_lock:
            if not self._data_checked:
                meta = Path(self.settings.processed_dir) / "meta.json"
                self._data = load_processed(self.settings.processed_dir) if meta.exists() else None
                self._data_checked = True
        return self._data

    def require_data(self) -> ProcessedData:
        data = self.data()
        if data is None:
            raise ServiceError(NO_DATA_MESSAGE)
        return data

    @property
    def online(self) -> bool:
        return not self.settings.offline

    def tmdb(self, *, interactive: bool = False) -> TMDBClient | None:
        """TMDB client; `interactive` fails fast (someone waits for the answer, e.g. the search)."""
        if self.settings.offline:
            return None
        extra: dict[str, Any] = (
            {"max_retries": INTERACTIVE_RETRIES, "timeout": INTERACTIVE_TIMEOUT}
            if interactive
            else {}
        )
        return TMDBClient(
            self.settings.tmdb_token,
            base_url=self.settings.tmdb_base_url,
            cache=self.repo,
            transport=self._transport,
            **extra,
        )

    def _client(self, *, interactive: bool = False) -> TMDBClient:
        client = self.tmdb(interactive=interactive)
        if client is None:
            raise TMDBUnavailableError(OFFLINE_MESSAGE)
        return client

    def sync_movielens_films(self) -> int:
        data = self.require_data()
        movies = data.movies
        tmdb = movies["tmdbId"].astype("Float64").to_numpy(dtype=np.float64, na_value=np.nan)
        years = movies["year"].astype("Float64").to_numpy(dtype=np.float64, na_value=np.nan)
        means = movies["mean"].to_numpy(dtype=np.float64)
        films = [
            MovieLensFilm(
                movielens_id=int(mid),
                tmdb_id=None if math.isnan(tmdb[i]) else int(tmdb[i]),
                title=str(title),
                year=None if math.isnan(years[i]) else int(years[i]),
                genres=[str(g) for g in genres],
                count=int(count),
                mean=None if math.isnan(means[i]) else float(means[i]),
                popularity_rank=int(rank),
            )
            for i, (mid, title, genres, count, rank) in enumerate(
                zip(
                    movies["movieId"],
                    movies["title"],
                    movies["genres"],
                    movies["count"],
                    movies["popularity_rank"],
                    strict=True,
                )
            )
        ]
        n = self.repo.upsert_movielens_films(films)
        self.repo.relink_movielens_ids()
        self._items_cache = None
        return n

    def _run_in_background(self, name: str, target: Any) -> bool:
        with self._thread_lock:
            running = self._threads.get(name)
            if running is not None and running.is_alive():
                return False

            def runner() -> None:
                try:
                    target()
                except Exception as exc:  # pragma: no cover - logged, never raised in a thread
                    self.last_error = str(exc)
                    log.exception("Hintergrundaufgabe %s fehlgeschlagen", name)

            thread = threading.Thread(target=runner, name=f"filmzwilling-{name}", daemon=True)
            self._threads[name] = thread
            thread.start()
            return True

    def _running(self, name: str) -> bool:
        with self._thread_lock:
            thread = self._threads.get(name)
            return thread is not None and thread.is_alive()

    def wait_for_background(self, timeout: float | None = None) -> None:
        for service in self._family() if self._root is self else [self]:
            for thread in list(service._threads.values()):
                thread.join(timeout)

    # --- rating queue ---------------------------------------------------------------------
    def film_card(self, film: Film, entry: QueueEntry | None = None) -> dict[str, Any]:
        original = film.original_title
        if not original and film.ml_title and film.title:
            original = clean_ml_title(film.ml_title)
        return {
            "film_id": film.id,
            "tmdb_id": film.tmdb_id,
            "movielens_id": film.movielens_id,
            "title": film.display_title,
            "original_title": original if original and original != film.display_title else None,
            "year": film.display_year,
            "runtime": film.runtime,
            "genres": film.display_genres,
            "poster_url": poster_url(film.poster_path) or f"/poster/{film.id}.svg",
            "tmdb_url": TMDB_MOVIE_URL.format(film.tmdb_id) if film.tmdb_id else None,
            "vote_average": film.vote_average,
            "source": entry.source if entry else None,
            "hints": list(entry.hints) if entry else [],
            "highlight_low": bool(entry.highlight_low) if entry else False,
        }

    def queue_items(self, limit: int = 20, offset: int = 0) -> list[dict[str, Any]]:
        self._refresh_old_model()
        entries = build_queue(self.repo)
        window = entries[offset : offset + limit]
        films = self.repo.get_films(e.film_id for e in window)
        if self.online:
            upcoming = [e.film_id for e in entries[offset : offset + limit * 3]]
            self._prefetch_metadata(upcoming)
        return [self.film_card(films[e.film_id], e) for e in window if e.film_id in films]

    def _prefetch_metadata(self, film_ids: list[int]) -> None:
        missing = self.repo.films_missing_metadata(film_ids)
        if missing:
            self._run_in_background("prefetch", lambda: asyncio.run(self.sync_metadata(missing)))

    def progress(self) -> Progress:
        return queue_progress(self.repo)

    def rating_quality(self) -> dict[str, Any]:
        return rating_quality(self.repo.rated_genres(), self.config.min_own_ratings)

    def rate(self, film_id: int, score: int, *, from_queue: bool = True) -> bool:
        """Store a rating; returns True if a background recomputation was started."""
        self.repo.set_rating(film_id, validate_note(score), log_action=from_queue)
        return self.maybe_recompute_in_background()

    DUPLICATE: Any = object()

    def run_action(self, client_id: str | None, action: Callable[[], Any]) -> Any:
        """Run a queue action once per client id (the browser may resend it after a page close).

        Actions are serialised, so a rating and a following undo never overtake each other.
        Returns `FilmService.DUPLICATE` if the client id was already processed.
        """
        with self._action_lock:
            if client_id and client_id in self._done_client_ids:
                return self.DUPLICATE
            result = action()
            if client_id:
                self._done_client_ids[client_id] = None
                while len(self._done_client_ids) > 5000:
                    self._done_client_ids.popitem(last=False)
            return result

    def not_seen(self, film_id: int) -> None:
        self.repo.mark_not_seen(film_id)

    def later(self, film_id: int) -> None:
        self.repo.defer(film_id)

    def not_interested(self, film_id: int) -> None:
        self.repo.mark_not_interested(film_id)

    def undo(self) -> dict[str, Any] | None:
        undone = self.repo.undo_last()
        if undone is None:
            return None
        film = self.repo.get_film(undone["film_id"])
        entry = next((e for e in build_queue(self.repo) if e.film_id == undone["film_id"]), None)
        return {**undone, "item": self.film_card(film, entry) if film else None}

    # --- recommendations ------------------------------------------------------------------
    def recompute(self) -> dict[str, Any]:
        data = self.require_data()
        with self._compute_lock:
            started = time.perf_counter()
            total_ratings = self.repo.count_ratings()
            ratings = self.repo.ratings_for_cf()
            statuses = self.repo.statuses()
            hidden = [f for f, s in statuses.items() if s == "not_interested"]
            excluded_ml = [
                f.movielens_id for f in self.repo.get_films(hidden).values() if f.movielens_id
            ]
            result = recommend(data, ratings, self.config, exclude_movie_ids=excluded_ml)
            ml_map = self.repo.movielens_film_map()
            stored = [
                StoredRecommendation(
                    movielens_id=r.movielens_id,
                    film_id=ml_map.get(r.movielens_id),
                    score=r.score,
                    support=r.support,
                    twin_mean=r.twin_mean,
                    rank=rank,
                )
                for rank, r in enumerate(result.recommendations, start=1)
            ]
            duration = time.perf_counter() - started
            meta = {
                "computed_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "rating_count": total_ratings,
                "cf_rating_count": len(ratings),
                "n_twins": len(result.twins),
                "count": len(stored),
                "duration_seconds": round(duration, 2),
                "model": MODEL_VERSION,
            }
            self.repo.save_recommendations(stored, meta)
            self.repo.save_twins(self._twin_rows(data, ratings, result.twins, ml_map))
            self.repo.save_question_order(self._question_order(data, ratings, statuses))
            self._items_cache = None
            if result.predictions is not None:
                self._model = (str(meta["computed_at"]), result.predictions)
        self.start_twin_backfill()
        if self.online and stored:
            self._run_in_background(
                "availability", lambda: asyncio.run(self._availability_after_recompute())
            )
        return {
            "count": len(stored),
            "rating_count": len(ratings),
            "n_twins": len(result.twins),
            "duration": round(duration, 2),
        }

    def _question_order(
        self, data: ProcessedData, ratings: dict[int, int], statuses: dict[int, str]
    ) -> list[int]:
        """Film ids of the open popular queue films, most informative question first."""
        entries = [e for e in build_queue(self.repo) if e.source == SOURCE_POPULAR]
        not_seen = [f for f, s in statuses.items() if s == "not_seen"]
        films = self.repo.get_films([e.film_id for e in entries] + not_seen)
        index = data.movie_index

        def columns(film_ids: Iterable[int]) -> dict[int, int]:
            return {
                index[film.movielens_id]: film_id
                for film_id in film_ids
                if (film := films.get(film_id)) is not None and film.movielens_id in index
            }

        rated, _ = user_arrays(data, ratings)
        pool = columns([e.film_id for e in entries][:QUESTION_POOL])
        missed = [c for c in columns(not_seen) if c not in set(rated.tolist())]
        missed.sort(key=lambda c: -int(data.movie_counts[c]))
        order = informative_order(
            data,
            rated,
            np.array(missed[:QUESTION_POOL], dtype=np.int64),
            np.array(list(pool), dtype=np.int64),
            self.config,
        )
        return [pool[int(c)] for c in order]

    def _refresh_old_model(self) -> None:
        """Recompute in the background if the stored results come from an older model."""
        meta = self.repo.get_setting("recs_meta")
        if meta is None or meta.get("model") == MODEL_VERSION or self.data() is None:
            return
        if self.repo.count_ratings() >= self.config.min_own_ratings:
            self._run_in_background("recompute", self.recompute)

    def _twin_rows(
        self, data: ProcessedData, ratings: dict[int, int], twins: Any, ml_map: dict[int, int]
    ) -> list[StoredTwin]:
        index = data.movie_index
        own = {index[m]: n for m, n in ratings.items() if m in index}
        if not own:
            return []
        own_mean = float(np.mean([from_ml_note(n) for n in own.values()]))
        rows: list[StoredTwin] = []
        top = list(
            zip(twins.user_indices[:20], twins.similarities[:20], twins.overlaps[:20], strict=True)
        )
        film_ids: list[int] = []
        details: list[tuple[int, float, int, list[tuple[int, float, float]]]] = []
        for user, sim, overlap in top:
            start, end = data.matrix.indptr[user], data.matrix.indptr[user + 1]
            cols = data.matrix.indices[start:end]
            vals = data.matrix.data[start:end]
            common = [
                (int(c), float(v), (from_ml_note(own[int(c)]) - own_mean) * float(v))
                for c, v in zip(cols, vals, strict=True)
                if int(c) in own
            ]
            common.sort(key=lambda x: (-x[2], x[0]))
            picks = [(c, v, float(data.user_means[user])) for c, v, _ in common[:3]]
            details.append((int(user), float(sim), int(overlap), picks))
            film_ids.extend(ml_map.get(int(data.movie_ids[c]), -1) for c, _, _ in picks)
        films = self.repo.get_films(f for f in film_ids if f > 0)
        for rank, (user, sim, overlap, picks) in enumerate(details, start=1):
            movies = []
            for col, centered, mean in picks:
                ml_id = int(data.movie_ids[col])
                film = films.get(ml_map.get(ml_id, -1))
                title = (
                    film.display_title
                    if film
                    else clean_ml_title(str(data.movies.iloc[col]["title"]))
                )
                movies.append(
                    {
                        "title": title,
                        "film_id": film.id if film else None,
                        "your_score": own[col],
                        "their_score": round(from_ml(centered + mean), 1),
                    }
                )
            rows.append(
                StoredTwin(
                    rank=rank,
                    ml_user_id=int(data.user_ids[user]),
                    similarity=sim,
                    overlap=overlap,
                    top_movies=movies,
                )
            )
        return rows

    def maybe_recompute_in_background(self) -> bool:
        if self.data() is None:
            return False
        count = self.repo.count_ratings()
        if count < self.config.min_own_ratings:
            return False
        meta = self.repo.get_setting("recs_meta")
        if (
            meta is not None
            and count - int(meta.get("rating_count", 0)) < self.config.recompute_after_new_ratings
        ):
            return False
        return self._run_in_background("recompute", self.recompute)

    def recommendation_items(self) -> list[RecItem]:
        """Lightweight filter rows for all recommendations (cards are built per page).

        After TMDB updates the old list stays in use while a new one is built in the
        background, so the page never waits for a rebuild."""
        cached = self._items_cache
        if cached is None:
            return self._build_items()
        if self._items_dirty and time.monotonic() - self._items_built_at > ITEMS_REBUILD_SECONDS:
            self._run_in_background("items", self._build_items)
        return cached

    def _build_items(self) -> list[RecItem]:
        self._items_dirty = False
        self._items_built_at = time.monotonic()
        offers = self.repo.offer_pairs()
        genre_cache: dict[tuple[str | None, str | None], tuple[str, ...]] = {}
        items: list[RecItem] = []
        for row in self.repo.recommendation_rows():
            film_id, score, support, twin_mean, year, runtime, tmdb_g, ml_g, vote, checked = row
            key = (tmdb_g, ml_g)
            genres = genre_cache.get(key)
            if genres is None:
                tmdb_list = json.loads(tmdb_g or "[]")
                genres = tuple(tmdb_list or german_genres(json.loads(ml_g or "[]")))
                genre_cache[key] = genres
            items.append(
                RecItem(
                    film_id=film_id,
                    title="",
                    score=score,
                    support=support,
                    year=year,
                    runtime=runtime,
                    genres=genres,
                    offers=offers.get(film_id, ()),
                    vote_average=vote,
                    extra={"twin_mean": twin_mean},
                    checked=bool(checked),
                )
            )
        self._items_cache = items
        return items

    def _mark_items_dirty(self) -> None:
        for service in self._family():  # TMDB data is shared by all profiles
            service._items_dirty = True

    def _rec_cards(self, items: list[RecItem]) -> list[dict[str, Any]]:
        ids = [i.film_id for i in items]
        films = self.repo.get_films(ids)
        offers = self.repo.film_offers(ids)
        cards = []
        for item in items:
            film = films.get(item.film_id)
            if film is None:
                continue
            support, twin_mean = item.support, float(item.extra.get("twin_mean") or 0.0)
            twins_text = f"{support} Zwilling" + ("" if support == 1 else "e")
            card = self.film_card(film)
            card.update(
                {
                    "score": item.score,
                    "score_text": german_number(item.score or 0.0),
                    "support": support,
                    "support_text": twins_text,
                    "twin_mean": twin_mean,
                    "reason": f"{twins_text}, im Schnitt {german_number(twin_mean)}",
                    "offers": [offer_dict(o) for o in offers.get(film.id, [])],
                    "personalized": True,
                }
            )
            cards.append(card)
        return cards

    def default_provider_ids(self) -> list[int]:
        settings = self.repo.get_user_settings()
        if settings.my_providers is not None:
            return list(settings.my_providers)
        return default_provider_ids(self.repo.list_providers())

    def parse_filter(self, params: dict[str, Any]) -> RecFilter:
        defaults = self.default_provider_ids()
        if "providers" not in params and not defaults:
            params = {**params, "providers": "any"}
        excluded = self.repo.get_user_settings().excluded_genres
        return parse_filter(params, defaults, excluded)

    def _excluded_film_ids(self) -> set[int]:
        statuses = self.repo.statuses()
        return self.repo.rated_film_ids() | {
            f for f, s in statuses.items() if s == "not_interested"
        }

    def recommendations(self, flt: RecFilter, *, limit: int = 120) -> dict[str, Any]:
        base: dict[str, Any] = {
            "items": [],
            "total": 0,
            "computed_at": None,
            "filter": filter_to_params(flt),
            "message": None,
        }
        count = self.repo.count_ratings()
        base["rating_count"] = count
        if self.data() is None:
            return {**base, "status": "no_data", "message": NO_DATA_MESSAGE}
        if count < self.config.min_own_ratings:
            needed = self.config.min_own_ratings
            return {
                **base,
                "status": "too_few_ratings",
                "message": f"Bewerte mindestens {needed} Filme, dann erscheinen hier Empfehlungen. "
                f"Bisher: {count}.",
            }
        meta = self.repo.get_setting("recs_meta")
        if meta is None:
            self.recompute()
            meta = self.repo.get_setting("recs_meta") or {}
        self._refresh_old_model()
        if self._model is None and not self._running("recompute"):
            self.warm_predictions()  # after a restart, so that the first search does not wait
        excluded = self._excluded_film_ids()
        items = [i for i in self.recommendation_items() if i.film_id not in excluded]
        chosen = apply_filters(items, flt)
        unchecked = self._unchecked_count(items, flt)
        if self.online and any(
            not i.checked and i.film_id not in self._tmdb_missing for i in items
        ):
            self.start_availability_backfill()
        return {
            **base,
            "status": "ok",
            "items": self._rec_cards(chosen[:limit]),
            "total": len(chosen),
            "computed_at": meta.get("computed_at"),
            "unchecked": unchecked,
            "loading": unchecked > 0 and self._running("availability"),
        }

    def _unchecked_count(self, items: list[RecItem], flt: RecFilter) -> int:
        """How many recommendations pass every filter except providers and runtime, but have
        no TMDB data yet; the page says so instead of silently showing fewer films."""
        if flt.providers is None and flt.min_runtime is None and flt.max_runtime is None:
            return 0
        loose = replace(flt, providers=None, min_runtime=None, max_runtime=None)
        return sum(
            1
            for i in items
            if not i.checked and i.film_id not in self._tmdb_missing and item_matches(i, loose)
        )

    def new_release_items(self, flt: RecFilter, *, limit: int = 60) -> list[dict[str, Any]]:
        ids = self.repo.list_new_releases()
        if not ids:
            return []
        excluded = self._excluded_film_ids()
        films = self.repo.get_films(ids)
        offers = self.repo.film_offers(ids)
        items = []
        for film_id in ids:
            film = films.get(film_id)
            if film is None or film_id in excluded:
                continue
            film_offers = offers.get(film_id, [])
            card = self.film_card(film)
            card.update({"offers": [offer_dict(o) for o in film_offers], "personalized": False})
            items.append(
                RecItem(
                    film_id=film_id,
                    title=film.display_title,
                    score=None,
                    support=0,
                    year=film.display_year,
                    runtime=film.runtime,
                    genres=tuple(film.display_genres),
                    offers=tuple((o.provider_id, o.category) for o in film_offers),
                    vote_average=film.vote_average,
                    extra=card,
                )
            )
        tmdb_sorted = RecFilter(**{**flt.__dict__, "sort": "tmdb"})
        chosen = apply_filters(items, tmdb_sorted, personalized=False)
        return [i.extra for i in chosen[:limit]]

    def twins(self) -> list[dict[str, Any]]:
        return [
            {
                "rank": t.rank,
                "label": f"Zwilling {t.rank}",
                "user_label": f"MovieLens-Nutzer {t.ml_user_id}",
                "similarity": round(t.similarity, 3),
                "similarity_text": german_number(t.similarity, 2),
                "overlap": t.overlap,
                "top_movies": t.top_movies,
            }
            for t in self.repo.load_twins()
        ]

    def twin_detail(
        self,
        rank: int,
        *,
        sort: str = "score",
        show: str = "all",
        offset: int = 0,
        limit: int = 120,
        genres: list[str] | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        min_score: float | None = None,
        min_runtime: int | None = None,
        max_runtime: int | None = None,
        providers: list[int] | None = None,
        rent_buy: bool = False,
        theme: str | None = None,
    ) -> dict[str, Any] | None:
        """All MovieLens ratings of one twin (paged), with your own note where you have one.

        sort: "score" (best first), "low" (worst first), "title". show: "all", "common" (films
        you rated too), "new" (films you have not rated). genres (any of them), year_from,
        year_to and min_score (the twin's note) narrow the list further, as do providers (any
        of them, rent_buy also counts rental and purchase) and theme ("Weihnachtsfilme").

        `waiting` counts films whose TMDB data for these filters is not loaded yet.
        """
        twin = next((t for t in self.repo.load_twins() if t.rank == rank), None)
        data = self.data()
        if twin is None or data is None:
            return None
        hits = np.flatnonzero(data.user_ids == twin.ml_user_id)
        if not hits.size:
            return None
        user = int(hits[0])
        start, end = int(data.matrix.indptr[user]), int(data.matrix.indptr[user + 1])
        cols = data.matrix.indices[start:end]
        raw = data.matrix.data[start:end].astype(np.float64) + float(data.user_means[user])
        notes = np.clip((raw - OFFSET) / FACTOR, MIN_NOTE, MAX_NOTE)
        movie_ids = data.movie_ids[cols].astype(np.int64)
        own = self.repo.ratings_for_cf()
        own_ids = np.fromiter(own.keys(), dtype=np.int64, count=len(own))
        common = np.isin(movie_ids, own_ids)
        titles = data.movies["title"].to_numpy()[cols]
        if show == "common":
            sel = np.flatnonzero(common)
        elif show == "new":
            sel = np.flatnonzero(~common)
        else:
            sel = np.arange(len(cols))
        if min_score is not None:
            sel = sel[notes[sel] >= min_score - 1e-9]
        ml_map = self.repo.movielens_film_map()
        flt = RecFilter(
            providers=frozenset(providers) if providers else None,
            include_rent_buy=rent_buy,
            genres=tuple(genres or ()),
            year_from=year_from,
            year_to=year_to,
            min_runtime=min_runtime,
            max_runtime=max_runtime,
        )
        theme_query = ThemeQuery(theme or "")
        # Start first: a film that arrives in the meantime is then not counted as waiting.
        self.start_twin_backfill(first=rank)
        waiting = 0
        if flt != RecFilter() or theme_query:
            ids = {int(i): ml_map.get(int(movie_ids[i])) for i in sel}
            kept, waiting = self._filter_twin_films(
                [f for f in ids.values() if f is not None], flt, theme_query
            )
            sel = np.array([i for i in sel if ids[int(i)] in kept], dtype=np.int64)
        if sort == "title":
            order = sel[np.argsort(titles[sel].astype(str), kind="stable")]
        elif sort == "low":
            order = sel[np.lexsort((movie_ids[sel], notes[sel]))]
        else:
            order = sel[np.lexsort((movie_ids[sel], -notes[sel]))]
        page = order[offset : offset + limit]
        page_films = [ml_map.get(int(movie_ids[i])) for i in page]
        films = self.repo.get_films(f for f in page_films if f is not None)
        offers = self.repo.film_offers(films)
        items = []
        for i, film_id in zip(page, page_films, strict=True):
            film = films.get(film_id) if film_id is not None else None
            if film is None:
                continue
            card = self.film_card(film)
            card["their_score"] = round(float(notes[i]), 1)
            card["their_score_text"] = german_number(float(notes[i]), 1)
            card["your_score"] = own.get(int(movie_ids[i]))
            card["offers"] = [offer_dict(o) for o in offers.get(film.id, [])]
            items.append(card)
        histogram = np.bincount(np.rint(notes).astype(np.int64), minlength=11)[:11]
        their_common = notes[common]
        yours_common = np.array([own[int(m)] for m in movie_ids[common]], dtype=np.float64)
        diff = round(float(np.mean(their_common - yours_common)), 1) if len(yours_common) else 0.0
        return {
            "rank": twin.rank,
            "label": f"Zwilling {twin.rank}",
            "user_label": f"MovieLens-Nutzer {twin.ml_user_id}",
            "similarity_text": german_number(twin.similarity, 2),
            "overlap": twin.overlap,
            "n_ratings": len(cols),
            "n_common": int(common.sum()),
            "n_new": int((~common).sum()),
            "mean_text": german_number(float(notes.mean()) if len(notes) else 0.0, 1),
            "mean_diff": diff,
            "mean_diff_text": german_number(abs(diff), 1),
            "histogram": [int(h) for h in histogram],
            "sort": sort,
            "show": show,
            "total": len(sel),
            "waiting": waiting,
            "loading": waiting > 0 and self._running("twins"),
            "offset": offset,
            "items": items,
        }

    def _filter_twin_films(
        self, film_ids: list[int], flt: RecFilter, theme: ThemeQuery
    ) -> tuple[set[int], int]:
        """Films that pass the filter and the theme, and how many could still join them once
        their TMDB data is loaded."""
        films = self.repo.get_films(film_ids)
        offers = self.repo.film_offers(film_ids) if flt.providers is not None else {}
        unchecked: set[int] = set()
        if self.online:
            unchecked = set(self.repo.films_never_checked(film_ids)) - self._tmdb_missing
        loose = replace(flt, providers=None, min_runtime=None, max_runtime=None)
        needs_tmdb = loose != flt
        candidates: dict[int, bool] = {}
        for film in films.values():
            item = RecItem(
                film_id=film.id,
                title=film.display_title,
                score=None,
                support=0,
                year=film.display_year,
                runtime=film.runtime,
                genres=tuple(film.display_genres),
                offers=tuple((o.provider_id, o.category) for o in offers.get(film.id, [])),
            )
            if item_matches(item, flt, personalized=False):
                candidates[film.id] = True
            elif needs_tmdb and film.id in unchecked and item_matches(item, loose):
                candidates[film.id] = False
        if not theme:
            kept = {f for f, passed in candidates.items() if passed}
            return kept, len(candidates) - len(kept)
        chosen = [films[f] for f in candidates]
        tmdb_ids = [f.tmdb_id for f in chosen if f.tmdb_id is not None]
        cached = self.repo.cache_payloads(
            [keywords_key(t) for t in tmdb_ids] + [f"movie:{t}" for t in tmdb_ids]
        )
        kept, waiting = set(), 0
        for film in chosen:
            keywords = cached.get(keywords_key(film.tmdb_id or 0))
            text = FilmText(
                title=film.display_title,
                original_title=film.original_title or clean_ml_title(film.ml_title or ""),
                overview=str((cached.get(f"movie:{film.tmdb_id}") or {}).get("overview") or ""),
                genres=film.display_genres,
                keywords=(keywords or {}).get("names") or (),
            )
            if theme.matches(text):
                if candidates[film.id]:
                    kept.add(film.id)
                else:
                    waiting += 1
            elif self.online and film.tmdb_id is not None and keywords is None:
                waiting += 1
        return kept, waiting

    def insights(self) -> dict[str, Any]:
        """Data for the data-science page (cached until ratings or recommendations change)."""
        data = self.require_data()
        rated = self.repo.list_ratings()
        meta = self.repo.get_setting("recs_meta")
        key = (
            len(rated),
            sum(r["score"] for r in rated),
            rated[0]["rated_at"] if rated else None,
            (meta or {}).get("computed_at"),
        )
        cached = self._insights_cache
        if cached is not None and cached[0] == key:
            return cached[1]
        films = self.repo.get_films(r["film_id"] for r in rated)
        recs = [(r.movielens_id, r.score, r.support) for r in self.repo.load_recommendations()]

        def titles(film_ids: Any) -> dict[int, str]:
            return {f.id: f.display_title for f in self.repo.get_films(film_ids).values()}

        result = build_insights(
            data,
            self.repo.ratings_for_cf(),
            self.config,
            ml_to_film=self.repo.movielens_film_map(),
            titles=titles,
            recs=recs,
        )
        own = [r["score"] for r in rated]
        result.update(
            {
                "histogram": rating_histograms(data, own, InsightConfig()),
                "genres": genre_profile(
                    [
                        (r["score"], films[r["film_id"]].display_genres)
                        for r in rated
                        if r["film_id"] in films
                    ]
                ),
                "timeline": timeline(r["rated_at"] for r in rated),
                "summary": {
                    "ratings": len(rated),
                    "mean": round(float(np.mean(own)), 2) if own else None,
                    "recs": len(recs),
                },
                "evaluation": self.repo.get_setting("evaluation"),
                "meta": meta,
                # MovieLens user id -> rank of the stored twin page (/zwillinge/{rank}).
                "twin_pages": {str(t.ml_user_id): t.rank for t in self.repo.load_twins()},
            }
        )
        self._insights_cache = (key, result)
        return result

    def evaluate(self) -> EvalResult:
        data = self.require_data()
        ratings = self.repo.ratings_for_cf()
        if len(ratings) < 10:
            raise ServiceError(
                f"Für den Selbsttest braucht es mindestens 10 Bewertungen von MovieLens-Filmen "
                f"(bisher {len(ratings)})."
            )
        try:
            result = cross_validate(data, ratings, self.config, folds=5)
        except ValueError as exc:
            raise ServiceError(str(exc)) from exc
        stored = result.to_dict()
        stored["evaluated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
        self.repo.set_setting("evaluation", stored)
        return result

    def top_recommendations(self, n: int = 20) -> list[dict[str, Any]]:
        self.recompute()
        result = self.recommendations(RecFilter(), limit=n)
        return list(result["items"])

    # --- search with predictions -----------------------------------------------------------
    def prediction_status(self) -> tuple[str, str | None]:
        """("ok", None) if predictions are possible, otherwise a status and a German message."""
        if self.data() is None:
            return "no_data", NO_DATA_MESSAGE
        count = self.repo.count_ratings()
        needed = self.config.min_own_ratings
        if count < needed:
            return (
                "too_few_ratings",
                f"Für eine Vorhersage brauchst du mindestens {needed} Bewertungen. "
                f"Bisher: {count}.",
            )
        return "ok", None

    def _prediction_model(self) -> Predictions:
        """Predictions for all films from the last computation; rebuilt after a restart.

        Predicting every film once costs about as much as predicting a few (selecting the twins'
        rows dominates), so each search afterwards is a plain array lookup.
        """
        meta = self.repo.get_setting("recs_meta")
        if meta is None:
            self.recompute()
            meta = self.repo.get_setting("recs_meta") or {}
        key = meta.get("computed_at")
        model = self._model
        if model is not None and model[0] == key:
            return model[1]
        with self._model_lock:
            model = self._model
            if model is not None and model[0] == key:
                return model[1]
            data = self.require_data()
            cols, vals = user_arrays(data, self.repo.ratings_for_cf())
            _, pred = predict_with_taste(data, cols, vals, self.config)
            self._model = (key, pred)
            return pred

    def warm_predictions(self) -> bool:
        """Prepare the prediction model in the background (the search page calls this)."""
        if self.prediction_status()[0] != "ok":
            return False
        return self._run_in_background("predictions", self._prediction_model)

    def predict_films(self, films: Iterable[Film]) -> dict[int, dict[str, Any]]:
        """Predicted note per film id (films without MovieLens id get no entry)."""
        if self.prediction_status()[0] != "ok":
            return {}
        data = self.require_data()
        index = data.movie_index
        pairs = [
            (f.id, index[f.movielens_id])
            for f in films
            if f.movielens_id is not None and f.movielens_id in index
        ]
        if not pairs:
            return {}
        pred = self._prediction_model()
        columns = np.array([c for _, c in pairs], dtype=np.int64)
        scores = np.round(from_ml_array(pred.final_pred[columns]), 1)
        means = from_ml_array(pred.twin_mean[columns])
        supports = pred.support[columns]
        result: dict[int, dict[str, Any]] = {}
        for i, (film_id, _) in enumerate(pairs):
            support = int(supports[i])
            score = float(scores[i])
            if support > 0:
                twin_mean = round(float(means[i]), 1)
                reason = format_reason(support, twin_mean)
            else:
                twin_mean = None
                reason = "Keine Zwillinge kennen den Film: Schätzung aus deinem Schnitt"
            result[film_id] = {
                "score": score,
                "score_text": german_number(score),
                "support": support,
                "twin_mean": twin_mean,
                "reason": reason,
                "confident": support >= self.config.min_support,
                "method": "twins",
            }
        return result

    def _columns_for_tmdb(self, tmdb_ids: list[int]) -> list[int]:
        """MovieLens columns of the given TMDB ids, in the given order (unknown ids dropped)."""
        if self._tmdb_columns is None:
            data = self.require_data()
            raw = data.movies["tmdbId"].astype("Float64").to_numpy(np.float64, na_value=np.nan)
            known = np.flatnonzero(~np.isnan(raw))
            order = np.argsort(raw[known], kind="stable")
            self._tmdb_columns = (raw[known][order].astype(np.int64), known[order])
        keys, cols = self._tmdb_columns
        wanted = np.asarray(tmdb_ids, dtype=np.int64)
        pos = np.clip(np.searchsorted(keys, wanted), 0, max(keys.size - 1, 0))
        hit = keys.size > 0 and wanted.size > 0
        found = (keys[pos] == wanted) if hit else np.zeros(wanted.size, dtype=bool)
        return [int(c) for c in cols[pos[found]]]

    def neighbor_predictions(self, related: dict[int, list[int]]) -> dict[int, dict[str, Any]]:
        """Predicted note for films without MovieLens data, from related MovieLens films.

        `related` maps film id -> TMDB ids TMDB relates to the film, best first. The note is the
        mean over the first NEIGHBOR_COUNT related films that are in MovieLens: the own note
        where rated, otherwise the twins' prediction. In a 5-fold check on real ratings this
        came close to the twins themselves (docs/ENTSCHEIDUNGEN.md).
        """
        if not related or self.prediction_status()[0] != "ok":
            return {}
        data = self.require_data()
        pred = self._prediction_model()
        own_cols, own_vals = user_arrays(data, self.repo.ratings_for_cf())
        values = pred.final_pred.copy()
        values[own_cols] = own_vals
        result: dict[int, dict[str, Any]] = {}
        for film_id, tmdb_ids in related.items():
            cols = list(dict.fromkeys(self._columns_for_tmdb(tmdb_ids)))[:NEIGHBOR_COUNT]
            if len(cols) < NEIGHBOR_MIN:
                continue
            score = round(float(from_ml_array(np.array([values[cols].mean()]))[0]), 1)
            n = len(cols)
            result[film_id] = {
                "score": score,
                "score_text": german_number(score),
                "support": n,
                "twin_mean": None,
                "reason": f"Nicht in MovieLens: geschätzt über {n} ähnliche Filme",
                "confident": n >= NEIGHBOR_CONFIDENT,
                "method": "neighbors",
            }
        return result

    async def _related_tmdb_ids(
        self, tmdb_ids: list[int], *, network: bool
    ) -> dict[int, list[int]]:
        """Related TMDB ids per TMDB id: recommendations, plus similar films if too few.

        Without `network` only cached answers are used (the fast first round of the search).
        """

        def cached(tmdb_id: int, kind: str) -> list[int] | None:
            hit = self.repo.cache_get(f"{kind}:{tmdb_id}")
            return None if hit is None else [int(i) for i in hit[0].get("ids") or []]

        async def fetch(client: TMDBClient | None, tmdb_id: int) -> list[int]:
            ids: list[int] = []
            for kind in RELATED_KINDS:
                found = cached(tmdb_id, kind)
                if found is None and client is not None:
                    try:
                        found = await client.related(tmdb_id, kind)
                    except (TMDBError, httpx.HTTPError) as exc:
                        log.warning("TMDB-Nachbarfilme fehlgeschlagen: %s", exc)
                        found = None
                ids.extend(found or [])
                if len(self._columns_for_tmdb(ids)) >= NEIGHBOR_COUNT:
                    break
            return ids

        if not tmdb_ids:
            return {}
        client = self.tmdb(interactive=True) if network else None
        try:
            found = await asyncio.gather(*(fetch(client, t) for t in tmdb_ids))
        finally:
            if client is not None:
                await client.aclose()
        return dict(zip(tmdb_ids, found, strict=True))

    async def search(self, query: str, limit: int = 24, *, use_tmdb: bool = True) -> dict[str, Any]:
        """Films matching `query` with predicted note and own rating.

        Local titles (German, original, MovieLens) are searched in the database; online, TMDB
        results come first because TMDB ranks by relevance and knows every German title.
        With `use_tmdb=False` nothing goes over the network (the page shows that answer at
        once and asks again with TMDB).
        """
        q = query.strip()
        status, message = self.prediction_status()
        base: dict[str, Any] = {
            "query": q,
            "status": status,
            "message": message,
            "online": self.online,
            "items": [],
        }
        if len(q) < 2:
            return base
        ordered: list[int] = []
        network = self.online and use_tmdb
        if network:
            try:
                found = await self.search_tmdb(q)
            except (ServiceError, TMDBError, httpx.HTTPError) as exc:
                log.warning("TMDB-Suche fehlgeschlagen: %s", exc)
                found = []
            found = found[: limit // 2]
            known = self.repo.film_ids_for_tmdb(r["tmdb_id"] for r in found)
            for r in found:
                film_id = known.get(r["tmdb_id"])
                if film_id is None:
                    film_id = self.repo.ensure_film(r["tmdb_id"], r["title"], r["year"])
                ordered.append(film_id)
        # The twin model may need seconds after a restart: keep the event loop free.
        items = await asyncio.to_thread(self._search_items, q, ordered, limit)
        cold = {
            int(i["tmdb_id"]): i
            for i in items
            if i["prediction"] is None and i["tmdb_id"] and not i["in_movielens"]
        }
        if cold and status == "ok":
            related = await self._related_tmdb_ids(list(cold), network=network)
            by_film = {cold[t]["film_id"]: ids for t, ids in related.items()}
            predictions = await asyncio.to_thread(self.neighbor_predictions, by_film)
            for item in cold.values():
                prediction = predictions.get(item["film_id"])
                if prediction is not None:
                    item["prediction"] = prediction
                    item["score_text"] = prediction["score_text"]
                    item["reason"] = prediction["reason"]
        return {**base, "tmdb": network, "items": items}

    def _search_items(self, q: str, ordered: list[int], limit: int) -> list[dict[str, Any]]:
        for film in self.repo.search_films(q, limit=limit):
            if film.id not in ordered:
                ordered.append(film.id)
        ordered = ordered[:limit]
        films = self.repo.get_films(ordered)
        if self.online:
            self._prefetch_metadata(ordered)
        chosen = [films[f] for f in ordered if f in films]
        predictions = self.predict_films(chosen)
        ratings = self.repo.ratings_for_films(ordered)
        items = []
        for film in chosen:
            card = self.film_card(film)
            prediction = predictions.get(film.id)
            card["prediction"] = prediction
            card["own_score"] = ratings.get(film.id)
            card["in_movielens"] = film.movielens_id is not None
            if prediction is not None:
                card["score_text"] = prediction["score_text"]
                card["reason"] = prediction["reason"]
            items.append(card)
        return items

    # --- check ----------------------------------------------------------------------------
    def _titles(self, data: ProcessedData) -> tuple[list[str], list[int]]:
        """Normalised title variants (main title and alternative titles in parentheses)."""
        if self._title_index is None:
            choices: list[str] = []
            owners: list[int] = []
            for col, full in enumerate(data.movies["title"].astype(str)):
                name, _ = parse_ml_title(full)
                variants = {clean_ml_title(full)}
                for inner in re.findall(r"\(([^()]*)\)", name):
                    inner = re.sub(r"^(a\.k\.a\.|aka)\s+", "", inner.strip(), flags=re.IGNORECASE)
                    if inner and not inner.isdigit():
                        variants.add(move_article(inner))
                for variant in variants:
                    norm = matching.normalize_title(variant)
                    if norm:
                        choices.append(norm)
                        owners.append(col)
            self._title_index = (choices, owners)
        return self._title_index

    def _local_lookup(self, data: ProcessedData, title: str, year: int | None) -> int | None:
        choices, owners = self._titles(data)
        query = matching.normalize_title(title)
        if not query:
            return None
        years = data.movies["year"]
        best: tuple[float, int] | None = None
        for _, score, idx in process.extract(
            query, choices, scorer=fuzz.ratio, score_cutoff=85, limit=25
        ):
            col = owners[idx]
            movie_year = years.iloc[col]
            bonus = 0.0
            if year is not None and str(movie_year) != "<NA>":
                diff = abs(int(movie_year) - year)
                bonus = 5.0 if diff == 0 else 2.0 if diff == 1 else -30.0
            total = float(score) + bonus + float(np.log10(1 + data.movie_counts[col]))
            if best is None or total > best[0]:
                best = (total, col)
        if best is None or best[0] < 85:
            return None
        return best[1]

    def check_title(self, title: str, year: int | None = None) -> CheckResult:
        data = self.require_data()
        year = year or matching.year_from_title(title)
        title = matching.clean_query(title)
        col: int | None = None
        note = None
        client = self.tmdb()
        if client is not None:
            try:
                col = asyncio.run(self._tmdb_lookup(client, data, title, year))
            except Exception as exc:  # network problems only reduce the lookup to local search
                note = f"TMDB-Suche nicht möglich: {exc}"
        if col is None:
            col = self._local_lookup(data, title, year)
        if col is None:
            return CheckResult(
                query=title, found=False, note=note or "Nicht in MovieLens gefunden."
            )
        row = data.movies.iloc[col]
        ml_id = int(row["movieId"])
        tmdb_id = None if str(row["tmdbId"]) == "<NA>" else int(row["tmdbId"])
        film_id = self.repo.film_id_for_movielens(ml_id)
        position = None
        own = None
        queue = build_queue(self.repo)
        if film_id is not None:
            own = self.repo.get_rating(film_id)
            position = next((i + 1 for i, e in enumerate(queue) if e.film_id == film_id), None)
        film = self.repo.get_film(film_id) if film_id is not None else None
        german_title = film.title if film is not None and film.title else None
        settings = self.repo.get_user_settings()
        queue_size, min_year = settings.queue_size, settings.queue_min_year
        film_year = film.display_year if film is not None else None
        if tmdb_id is None:
            queue_status = "nicht möglich (keine tmdbId in links.csv)"
        elif own is not None:
            queue_status = f"schon bewertet (Note {own})"
        elif position is not None:
            queue_status = f"Platz {position} von {len(queue)}"
        elif self.repo.statuses().get(film_id or -1) == "not_seen":
            queue_status = "als „nicht gesehen“ markiert"
        elif film_year is not None and film_year < min_year:
            queue_status = f"nicht enthalten (Filme vor {min_year} sind beim Bewerten ausgeblendet)"
        else:
            queue_status = (
                f"nicht enthalten (nur die {queue_size} meistbewerteten Filme kommen hinein, "
                "Größe in den Einstellungen änderbar)"
            )
        mean = row["mean"]
        return CheckResult(
            query=title,
            found=True,
            movielens_id=ml_id,
            title=german_title or clean_ml_title(str(row["title"])),
            movielens_title=clean_ml_title(str(row["title"])),
            year=None if str(row["year"]) == "<NA>" else int(row["year"]),
            tmdb_id=tmdb_id,
            rating_count=int(row["count"]),
            mean_rating=None if mean != mean else round(float(mean), 2),
            popularity_rank=int(row["popularity_rank"]),
            total_movies=data.n_movies,
            queue_position=position,
            queue_size=len(queue),
            queue_status=queue_status,
            own_rating=own,
            note=note,
        )

    async def _tmdb_lookup(
        self, client: TMDBClient, data: ProcessedData, title: str, year: int | None
    ) -> int | None:
        async with client:
            outcome = await matching.match_title(
                client, title, year=year, threshold=self.settings.match_threshold
            )
        if outcome.tmdb_id is None:
            return None
        matches = np.flatnonzero(
            data.movies["tmdbId"].to_numpy(dtype="float64", na_value=np.nan) == outcome.tmdb_id
        )
        return int(matches[0]) if matches.size else None

    # --- imports --------------------------------------------------------------------------
    def store_import(
        self, result: ParseResult, thumbs: Iterable[dict[str, Any]] = ()
    ) -> ImportReport:
        report = store_events(self.repo, result.events)
        report.parse = result
        for thumb in thumbs:
            if self.repo.merge_event_hints(
                "netflix", thumb["profile"], thumb["title"], {"netflix_thumbs": thumb["thumbs"]}
            ):
                report.inserted += 1
        self.repo.relink_movielens_ids()
        return report

    def import_file(self, kind: str, path: Any, **options: Any) -> ImportReport:
        """kind in netflix|prime|csv; parses, stores and (if TMDB available) matches titles."""
        path = Path(path)
        thumbs: list[dict[str, Any]] = []
        if kind == "netflix":
            result, thumbs = parse_netflix(path, profile=options.get("profile"))
        elif kind == "prime":
            mapping = None
            if options.get("mapping"):
                _, headers, _ = read_records(path)
                mapping = load_mapping(Path(options["mapping"]), detect_mapping(headers))
            result = parse_prime(path, mapping)
        elif kind == "csv":
            result = parse_generic_csv(path)
        else:
            raise ValueError(f"Unbekannter Import-Typ: {kind}")
        report = self.store_import(result, thumbs)
        if self.online:
            stats = asyncio.run(self.match_pending())
            report.matched, report.unmatched, report.series = (
                stats.matched,
                stats.unmatched,
                stats.series,
            )
            tmdb_ids = [e.tmdb_id for e in self.repo.events_with_films() if e.tmdb_id is not None]
            film_ids = self.repo.film_ids_for_tmdb(tmdb_ids)
            asyncio.run(self.sync_metadata(film_ids.values()))
        else:
            report.notes.append(
                "TMDB nicht verfügbar: Die Titel werden mit 'filmzwilling tmdb-sync' zugeordnet."
            )
        return report

    # --- TMDB -----------------------------------------------------------------------------
    async def match_pending(self) -> matching.MatchStats:
        async with self._client() as client:
            stats = await matching.match_pending(
                self.repo, client, threshold=self.settings.match_threshold
            )
        self.repo.relink_movielens_ids()
        return stats

    def _store_details(self, details: MovieDetails) -> int:
        film_id = self.repo.upsert_tmdb_details(details)
        if details.offers is not None:
            self.repo.set_film_offers(film_id, details.offers)
        return film_id

    async def sync_metadata(self, film_ids: Iterable[int], *, force: bool = False) -> int:
        ids = list(film_ids)
        todo = ids if force else self.repo.films_missing_metadata(ids)
        if not todo:
            return 0
        films = self.repo.get_films(todo)
        tmdb_ids = [f.tmdb_id for f in films.values() if f.tmdb_id is not None]
        async with self._client() as client:
            details = await client.movies(tmdb_ids, force=force)
        for item in details.values():
            self._store_details(item)
        self._mark_items_dirty()
        return len(details)

    async def sync_queue_metadata(self, limit: int | None = None) -> int:
        entries = build_queue(self.repo)
        if limit is not None:
            entries = entries[:limit]
        return await self.sync_metadata([e.film_id for e in entries])

    async def refresh_providers(self) -> list[Provider]:
        async with self._client() as client:
            providers = await client.provider_list()
        if providers:
            self.repo.upsert_providers(providers)
        return providers

    async def refresh_availability(self, limit: int | None = None, *, force: bool = True) -> int:
        limit = limit or self.config.provider_candidates
        recs = self.repo.load_recommendations()
        excluded = self._excluded_film_ids()
        candidate_ids = [
            r.film_id for r in recs if r.film_id is not None and r.film_id not in excluded
        ]
        films = self.repo.get_films(candidate_ids)
        chosen = [fid for fid in candidate_ids if films[fid].tmdb_id is not None][:limit]
        return await self.fetch_availability(chosen, force=force)

    async def fetch_availability(self, film_ids: Iterable[int], *, force: bool = False) -> int:
        """Fetch providers (and details where missing) for these films; returns how many."""
        ids = list(film_ids)
        films = self.repo.get_films(ids)
        chosen = [fid for fid in ids if fid in films and films[fid].tmdb_id is not None]
        # Films outside the rating queue usually have no metadata yet (no poster, no German
        # title): for those one full details call also returns the providers.
        needs_meta = set(self.repo.films_missing_metadata(chosen))
        stale_offers = set(chosen) if force else set(self.repo.films_missing_offers(chosen))
        chosen = [fid for fid in chosen if fid in needs_meta or fid in stale_offers]
        if not chosen:
            return 0

        async def fetch(client: TMDBClient, film_id: int) -> tuple[int, MovieDetails | None, Any]:
            tmdb_id = films[film_id].tmdb_id or 0
            if film_id in needs_meta:
                return film_id, await client.movie(tmdb_id, force=force), None
            return film_id, None, await client.movie_offers(tmdb_id, force=force)

        async with self._client() as client:
            results = await asyncio.gather(*(fetch(client, fid) for fid in chosen))
        for film_id, details, offers in results:
            if details is not None:
                self._store_details(details)
                continue
            if film_id in needs_meta:
                # Unknown at TMDB: remember it, so the filters do not ask for it again.
                self._tmdb_missing.add(film_id)
            self.repo.set_film_offers(film_id, offers or [])
        self._mark_items_dirty()
        return len(chosen)

    def start_availability_backfill(self) -> bool:
        """Load TMDB data for every recommendation in the background (no-op offline or while
        it already runs)."""
        if not self.online:
            return False
        return self._run_in_background(
            "availability", lambda: asyncio.run(self.backfill_availability())
        )

    async def backfill_availability(self, batch: int = BACKFILL_BATCH) -> int:
        """Details and providers for all recommendations never checked at TMDB, best first,
        so every filter answers from the database at once. Runs after each recompute."""
        excluded = self._excluded_film_ids()
        todo = [
            row[0]
            for row in self.repo.recommendation_rows()
            if not row[-1] and row[0] not in excluded and row[0] not in self._tmdb_missing
        ]
        done = 0
        for start in range(0, len(todo), batch):
            done += await self.fetch_availability(todo[start : start + batch])
        return done

    # --- films of the twins ---------------------------------------------------------------
    def _twin_film_ids(self, twin: StoredTwin, ml_map: dict[int, int]) -> list[int]:
        data = self.require_data()
        hits = np.flatnonzero(data.user_ids == twin.ml_user_id)
        if not hits.size:
            return []
        start, end = data.matrix.indptr[hits[0]], data.matrix.indptr[hits[0] + 1]
        movie_ids = data.movie_ids[data.matrix.indices[start:end]]
        return [ml_map[int(m)] for m in movie_ids if int(m) in ml_map]

    def _films_without_keywords(self, film_ids: list[int]) -> list[int]:
        """TMDB ids of the films whose keywords were never fetched."""
        films = self.repo.get_films(film_ids)
        tmdb_ids = [films[f].tmdb_id for f in film_ids if f in films]
        known = self.repo.cache_payloads(keywords_key(t) for t in tmdb_ids if t is not None)
        return [t for t in tmdb_ids if t is not None and keywords_key(t) not in known]

    def _twin_films_pending(self, film_ids: list[int]) -> bool:
        stale = {
            *self.repo.films_never_checked(film_ids),
            *self.repo.films_missing_offers(film_ids),
        }
        return bool(stale - self._tmdb_missing) or bool(self._films_without_keywords(film_ids))

    def start_twin_backfill(self, first: int | None = None) -> bool:
        """Load details, providers and keywords for the films of all twins in the background.

        The 20 twins share about 2000 films, so this takes a few minutes once. `first` is the
        rank of the twin someone looks at: its films come next, also while the job runs.
        """
        if not self.online or self.data() is None:
            return False
        if first is not None:
            self._twin_first = first
        failed = self._twin_failed_at
        if self._running("twins") or (
            failed is not None and time.monotonic() - failed < TWIN_RETRY_SECONDS
        ):
            return False
        twins = self.repo.load_twins()
        ml_map = self.repo.movielens_film_map()
        ids = [f for t in twins for f in self._twin_film_ids(t, ml_map)]
        if not self._twin_films_pending(ids):
            return False

        def run() -> None:
            try:
                with self._twin_lock:
                    asyncio.run(self.backfill_twins())
                self._twin_failed_at = None
            except (TMDBError, httpx.HTTPError) as exc:
                self._twin_failed_at = time.monotonic()
                log.warning("Daten der Zwillings-Filme nicht geladen: %s", exc)

        return self._run_in_background("twins", run)

    async def backfill_twins(self, batch: int = TWIN_BATCH) -> int:
        """Fetch what is missing for the twins' films; returns how many films were looked at."""
        ml_map = self.repo.movielens_film_map()
        todo: dict[int, list[int]] = {}
        for twin in self.repo.load_twins():
            todo[twin.rank] = self._twin_film_ids(twin, ml_map)
        seen: set[int] = set()
        while todo:
            rank = self._twin_first if self._twin_first in todo else next(iter(todo))
            assert rank is not None
            rest = [f for f in todo[rank] if f not in seen]
            chunk = rest[:batch]
            if len(rest) <= batch:
                del todo[rank]
            if not chunk:
                continue
            seen.update(chunk)
            await self.fetch_availability(chunk)
            missing = self._films_without_keywords(chunk)
            if missing:
                async with self._client() as client:
                    await asyncio.gather(*(client.keywords(t) for t in missing))
        return len(seen)

    async def _availability_after_recompute(self) -> None:
        await self.refresh_availability(force=False)
        await self.backfill_availability()

    async def refresh_new_releases(self) -> int:
        providers = self.default_provider_ids()
        async with self._client() as client:
            results = await client.discover_new(providers)
            details = await client.movies([r.tmdb_id for r in results])
        film_ids = []
        for result in results:
            item = details.get(result.tmdb_id)
            if item is not None:
                film_ids.append(self._store_details(item))
        self.repo.save_new_releases(film_ids)
        return len(film_ids)

    async def film_media(self, film_id: int) -> dict[str, Any] | None:
        """Backdrop, plot and YouTube trailers for the spotlight and the trailer player.

        Online the data comes from TMDB (cached); offline only from what is already cached.
        TMDB errors are swallowed: a missing trailer must never break the page.
        """
        film = self.repo.get_film(film_id)
        if film is None:
            return None
        result: dict[str, Any] = {
            "film_id": film.id,
            "title": film.display_title,
            "year": film.display_year,
            "poster_url": poster_url(film.poster_path, "w500") or f"/poster/{film.id}.svg",
            "backdrop_url": None,
            "overview": None,
            "trailers": [],
            "watch": self._watch_options(film_id, None),
            "online": self.online,
        }
        if film.tmdb_id is None:
            return result
        details: MovieDetails | None = None
        videos: list[Video] = []
        if self.online:
            try:
                async with self._client() as client:
                    details, videos = await asyncio.gather(
                        client.movie(film.tmdb_id), client.videos(film.tmdb_id)
                    )
            except TMDBError as error:
                log.warning("TMDB media for %s failed: %s", film.tmdb_id, error)
        if details is None:
            cached = self.repo.cache_get(f"movie:{film.tmdb_id}")
            if cached and not cached[0].get("__missing__"):
                details = parse_movie(cached[0])
        if not videos:
            cached = self.repo.cache_get(f"videos:{film.tmdb_id}")
            videos = parse_videos(cached[0]) if cached else []
        if details is not None:
            result["backdrop_url"] = poster_url(details.backdrop_path, "w1280")
            result["overview"] = details.overview
            result["watch"] = self._watch_options(film_id, details.offers)
        result["trailers"] = [
            {
                "key": v.key,
                "name": v.name,
                "language": v.language,
                "type": v.type,
                "official": v.official,
            }
            for v in videos[:8]
        ]
        return result

    def _watch_options(
        self, film_id: int, offers: Sequence[ProviderOffer] | None
    ) -> list[dict[str, Any]]:
        """Where to watch a film, best first: my providers, then other subscriptions and free
        offers, then rent and buy. `offers` None means: use what the database knows."""
        known: Sequence[Any] = (
            offers if offers is not None else self.repo.film_offers([film_id]).get(film_id, [])
        )
        mine = set(self.default_provider_ids())

        def order(offer: Any) -> tuple[bool, bool, int]:
            paid = offer.category in ("rent", "buy")
            return paid, offer.provider_id not in mine, offer.display_priority

        # "Netflix" and "Netflix Standard with Ads" are the same page: one button.
        options: dict[str, dict[str, Any]] = {}
        for offer in sorted(known, key=order):
            options.setdefault(
                AD_TIER.sub("", offer.provider_name).strip().lower(),
                {
                    "provider_id": offer.provider_id,
                    "name": offer.provider_name,
                    "category_label": CATEGORY_LABELS.get(offer.category, offer.category),
                    "logo_url": poster_url(offer.logo_path, "w92"),
                    "url": f"/api/films/{film_id}/watch/{offer.provider_id}",
                },
            )
        return list(options.values())[:WATCH_OPTIONS]

    async def watch_url(self, film_id: int, provider_id: int) -> str | None:
        """The film's page at the provider, or TMDB's provider overview if it is unknown."""
        film = self.repo.get_film(film_id)
        if film is None or film.tmdb_id is None:
            return None
        cached = self.repo.cache_get(f"providers:{film.tmdb_id}")
        payload = cached[0] if cached else None
        key = self.settings.streaming_key
        if key and self.online:
            offers = self.repo.film_offers([film_id]).get(film_id, [])
            known: list[Any] = [*offers, *parse_offers(payload)]
            links = await fetch_links(film.tmdb_id, key, self.repo, transport=self._transport)
            for offer in known:
                if offer.provider_id != provider_id:
                    continue
                url = pick_link(links, offer.provider_name, offer.category)
                if url:
                    return url
        return tmdb_watch_url(film.tmdb_id, payload)

    async def search_tmdb(self, query: str, year: int | None = None) -> list[dict[str, Any]]:
        async with self._client(interactive=True) as client:
            results = await client.search_movie(query, year)
        return [
            {
                "tmdb_id": r.tmdb_id,
                "title": r.title,
                "original_title": r.original_title,
                "year": r.year,
                "poster_url": poster_url(r.poster_path, "w92"),
                "vote_average": r.vote_average,
            }
            for r in results
            if r.media_type == "movie"
        ]

    async def resolve_unmatched(self, unmatched_id: int, tmdb_id: int) -> int:
        if self.repo.get_unmatched(unmatched_id) is None:
            raise KeyError(unmatched_id)
        film_id: int | None = None
        if self.online:
            async with self._client() as client:
                details = await client.movie(tmdb_id)
            if details is not None:
                film_id = self._store_details(details)
        if film_id is None:
            film_id = self.repo.ensure_film(tmdb_id)
        self.repo.resolve_unmatched(unmatched_id, tmdb_id)
        return film_id


def from_ml_note(note: int) -> float:
    """MovieLens value of a note (helper for centering in the twin overview)."""
    return 0.5 + 0.45 * note
