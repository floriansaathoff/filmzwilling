"""FastAPI application: HTML pages and JSON API."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from fastapi import Body, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from filmzwilling import __version__
from filmzwilling.backup import write_ratings_csv
from filmzwilling.config import Settings
from filmzwilling.filters import RecFilter
from filmzwilling.placeholder import placeholder_svg
from filmzwilling.security import (
    SECURITY_HEADERS,
    SESSION_COOKIE,
    LoginLimiter,
    SessionSigner,
    cross_site,
    load_secret_key,
    safe_next,
    verify_password,
)
from filmzwilling.service import FilmService, ServiceError, TMDBUnavailableError
from filmzwilling.themes import SUGGESTIONS
from filmzwilling.tmdb import TMDBError, poster_url

HERE = Path(__file__).parent
FOOTER = (
    "Diese App nutzt die TMDB-API, wird aber nicht von TMDB unterstützt oder zertifiziert. "
    "Streaming-Verfügbarkeit: JustWatch."
)
NAV = [
    ("/", "Bewerten", "rate"),
    ("/empfehlungen", "Empfehlungen", "recs"),
    ("/suche", "Suchen", "search"),
    ("/bewertungen", "Meine Bewertungen", "ratings"),
    ("/zuordnung", "Zuordnung", "matching"),
    ("/zwillinge", "Zwillinge", "twins"),
    ("/einstellungen", "Einstellungen", "settings"),
]

Score = Annotated[int, Field(strict=True, ge=0, le=10)]


class FilmIn(BaseModel):
    film_id: int
    client_id: str | None = None


class RateIn(BaseModel):
    film_id: int
    score: Score
    context: str = "queue"
    client_id: str | None = None


class UndoIn(BaseModel):
    client_id: str | None = None


class ActionIn(BaseModel):
    type: Literal["rate", "not_seen", "later", "undo"]
    film_id: int | None = None
    score: Score | None = None
    client_id: str | None = None


class ActionsIn(BaseModel):
    actions: Annotated[list[ActionIn], Field(max_length=500)]


class ScoreIn(BaseModel):
    score: Score


class ResolveIn(BaseModel):
    tmdb_id: int


class SettingsIn(BaseModel):
    my_profiles: list[str] | None = None
    my_providers: list[int] | None = None
    queue_size: Annotated[int, Field(ge=0, le=100_000)] | None = None
    excluded_genres: list[str] | None = None


def _query_dict(request: Request) -> dict[str, Any]:
    params: dict[str, Any] = {}
    for key in request.query_params:
        values = request.query_params.getlist(key)
        params[key] = values if len(values) > 1 else values[0]
    return params


PUBLIC_PATHS = {"/login", "/healthz", "/favicon.ico"}
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def create_app(service: FilmService, limiter: LoginLimiter | None = None) -> FastAPI:
    settings = service.settings
    auth = settings.auth_enabled
    # The API docs load scripts from a CDN, which the CSP forbids; on a server they stay off.
    app = FastAPI(
        title="Filmzwilling",
        version=__version__,
        docs_url=None if auth else "/api/docs",
        openapi_url=None if auth else "/openapi.json",
        redoc_url=None,
    )
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    app.state.service = service
    repo = service.repo
    signer = None
    if auth:
        signer = SessionSigner(load_secret_key(settings.secret_key, settings.data_dir))
    limiter = limiter or LoginLimiter()

    def logged_in(request: Request) -> bool:
        return signer is None or signer.valid(request.cookies.get(SESSION_COOKIE))

    @app.middleware("http")
    async def _guard(request: Request, call_next: Any) -> Response:
        path = request.url.path
        response: Response
        if request.method in UNSAFE_METHODS and cross_site(
            request.headers.get("origin"),
            request.headers.get("sec-fetch-site"),
            request.headers.get("host"),
        ):
            response = JSONResponse({"detail": "Anfrage von fremder Seite abgelehnt"}, 403)
        elif path in PUBLIC_PATHS or path.startswith("/static/") or logged_in(request):
            response = await call_next(request)
        elif path.startswith("/api/"):
            response = JSONResponse({"detail": "Nicht angemeldet"}, status_code=401)
        else:
            target = path + (f"?{request.url.query}" if request.url.query else "")
            response = RedirectResponse("/login?" + urlencode({"next": target}), status_code=303)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if auth:
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(TMDBUnavailableError)
    async def _offline(_: Request, exc: TMDBUnavailableError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @app.exception_handler(ServiceError)
    async def _service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(TMDBError)
    async def _tmdb_error(_: Request, exc: TMDBError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=502)

    def page(request: Request, template: str, active: str, **context: Any) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            template,
            {
                "nav": NAV,
                "active": active,
                "footer": FOOTER,
                "version": __version__,
                "auth": auth,
                **context,
            },
        )

    def not_found(message: str = "Film nicht gefunden") -> HTTPException:
        return HTTPException(status_code=404, detail=message)

    # --- login (server mode) ---------------------------------------------------------------
    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    def login_page(request: Request, target: str, error: str | None, status: int) -> Response:
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "nav": [],
                "active": "login",
                "footer": FOOTER,
                "version": __version__,
                "auth": False,
                "next": target,
                "error": error,
            },
            status_code=status,
        )

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request, next: str | None = None) -> Response:
        if not auth or logged_in(request):
            return RedirectResponse(safe_next(next), status_code=303)
        return login_page(request, safe_next(next), None, 200)

    @app.post("/login")
    def login_submit(
        request: Request,
        password: Annotated[str, Form(max_length=1024)] = "",
        next: Annotated[str, Form(max_length=2048)] = "/",
    ) -> Response:
        target = safe_next(next)
        if signer is None or settings.password_hash is None:
            return RedirectResponse(target, status_code=303)
        client = request.client.host if request.client else "unknown"
        if limiter.blocked(client):
            minutes = max(1, round(limiter.retry_after(client) / 60))
            message = f"Zu viele Fehlversuche. Bitte in {minutes} Minuten erneut versuchen."
            response = login_page(request, target, message, 429)
            response.headers["Retry-After"] = str(limiter.retry_after(client))
            return response
        if not verify_password(password, settings.password_hash):
            limiter.fail(client)
            return login_page(request, target, "Falsches Passwort.", 401)
        limiter.reset(client)
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(
            SESSION_COOKIE,
            signer.issue(),
            max_age=signer.lifetime,
            httponly=True,
            secure=settings.secure_cookies,
            samesite="lax",
        )
        return response

    @app.get("/logout")
    @app.post("/logout")
    def logout() -> Response:
        response = RedirectResponse("/login" if auth else "/", status_code=303)
        response.delete_cookie(SESSION_COOKIE, httponly=True, samesite="lax")
        return response

    # --- pages ----------------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def rate_page(request: Request) -> HTMLResponse:
        return page(request, "rate.html", "rate", progress=service.progress().as_dict())

    def provider_chips() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Filter chips: my providers and all others."""
        defaults = set(service.default_provider_ids())
        chips = [
            {"id": p.provider_id, "name": p.name, "logo_url": poster_url(p.logo_path, "w92")}
            for p in repo.list_providers()
        ]
        return (
            [c for c in chips if c["id"] in defaults],
            [c for c in chips if c["id"] not in defaults],
        )

    @app.get("/empfehlungen", response_class=HTMLResponse)
    def recs_page(request: Request) -> HTMLResponse:
        count = repo.count_ratings()
        mine, others = provider_chips()
        return page(
            request,
            "recommendations.html",
            "recs",
            rating_count=count,
            min_ratings=service.config.min_own_ratings,
            has_data=service.data() is not None,
            my_providers=mine,
            other_providers=others,
            default_providers=sorted(service.default_provider_ids()),
            genres=repo.genres(),
            excluded_genres=repo.get_user_settings().excluded_genres,
            meta=repo.get_setting("recs_meta"),
        )

    @app.get("/suche", response_class=HTMLResponse)
    def search_page(request: Request, q: str = "") -> HTMLResponse:
        status, message = service.prediction_status()
        service.warm_predictions()
        return page(request, "search.html", "search", query=q[:200], status=status, message=message)

    @app.get("/bewertungen", response_class=HTMLResponse)
    def ratings_page(request: Request) -> HTMLResponse:
        return page(request, "ratings.html", "ratings", count=repo.count_ratings())

    @app.get("/zuordnung", response_class=HTMLResponse)
    def matching_page(request: Request) -> HTMLResponse:
        return page(
            request, "matching.html", "matching", items=repo.list_unmatched(), online=service.online
        )

    @app.get("/zwillinge", response_class=HTMLResponse)
    def twins_page(request: Request) -> HTMLResponse:
        return page(
            request,
            "twins.html",
            "twins",
            twins=service.twins(),
            meta=repo.get_setting("recs_meta"),
        )

    @app.get("/zwillinge/{rank}", response_class=HTMLResponse)
    def twin_page(request: Request, rank: int) -> HTMLResponse:
        detail = service.twin_detail(rank, limit=0)
        if detail is None:
            raise not_found("Zwilling nicht gefunden")
        mine, others = provider_chips()
        return page(
            request,
            "twin.html",
            "twins",
            twin=detail,
            genres=repo.genres(),
            my_providers=mine,
            other_providers=others,
            themes=SUGGESTIONS,
        )

    @app.get("/einstellungen", response_class=HTMLResponse)
    def settings_page(request: Request) -> HTMLResponse:
        return page(
            request,
            "settings.html",
            "settings",
            evaluation=repo.get_setting("evaluation"),
            meta=repo.get_setting("recs_meta"),
            online=service.online,
        )

    @app.get("/data-science", response_class=HTMLResponse)
    def data_science_page(request: Request) -> HTMLResponse:
        return page(
            request,
            "data_science.html",
            "datascience",
            has_data=service.data() is not None,
            rating_count=repo.count_ratings(),
        )

    @app.get("/poster/{film_id}.svg")
    def poster(film_id: int) -> Response:
        film = repo.get_film(film_id)
        if film is None:
            raise not_found()
        svg = placeholder_svg(film.display_title, film.display_year)
        return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})

    # --- queue ----------------------------------------------------------------------------
    @app.get("/api/queue")
    def queue(
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict[str, Any]:
        return {
            "items": service.queue_items(limit=limit, offset=offset),
            "progress": service.progress().as_dict(),
        }

    @app.get("/api/progress")
    def progress() -> dict[str, int]:
        return service.progress().as_dict()

    def _progress() -> dict[str, int]:
        return service.progress().as_dict()

    @app.post("/api/rate")
    def rate(body: RateIn) -> dict[str, Any]:
        from_queue = body.context == "queue"
        try:
            outcome = service.run_action(
                body.client_id,
                lambda: service.rate(body.film_id, body.score, from_queue=from_queue),
            )
        except KeyError as exc:
            raise not_found() from exc
        duplicate = outcome is service.DUPLICATE
        return {
            "ok": True,
            "duplicate": duplicate,
            "progress": _progress(),
            "recompute_started": False if duplicate else bool(outcome),
        }

    def _simple_action(action: Any, body: FilmIn) -> dict[str, Any]:
        try:
            outcome = service.run_action(body.client_id, lambda: action(body.film_id))
        except KeyError as exc:
            raise not_found() from exc
        return {"ok": True, "duplicate": outcome is service.DUPLICATE, "progress": _progress()}

    @app.post("/api/not-seen")
    def not_seen(body: FilmIn) -> dict[str, Any]:
        return _simple_action(service.not_seen, body)

    @app.post("/api/later")
    def later(body: FilmIn) -> dict[str, Any]:
        return _simple_action(service.later, body)

    @app.post("/api/not-interested")
    def not_interested(body: FilmIn) -> dict[str, Any]:
        return _simple_action(service.not_interested, body)

    @app.post("/api/undo")
    def undo(body: Annotated[UndoIn | None, Body()] = None) -> dict[str, Any]:
        client_id = body.client_id if body else None
        undone = service.run_action(client_id, service.undo)
        if undone is service.DUPLICATE:
            return {"undone": None, "item": None, "duplicate": True, "progress": _progress()}
        if undone is None:
            raise HTTPException(status_code=404, detail="Nichts zum Rückgängigmachen")
        item = undone.pop("item")
        return {"undone": undone, "item": item, "progress": _progress()}

    @app.post("/api/actions")
    def actions(body: ActionsIn) -> dict[str, Any]:
        """Several queue actions in order (used by the page when it is closed or hidden)."""
        results: list[dict[str, Any]] = []
        for action in body.actions:

            def run(a: ActionIn = action) -> Any:
                if a.type == "undo":
                    return service.undo()
                if a.film_id is None:
                    raise KeyError("film_id")
                if a.type == "rate":
                    if a.score is None:
                        raise ValueError("score fehlt")
                    return service.rate(a.film_id, a.score)
                if a.type == "not_seen":
                    return service.not_seen(a.film_id)
                return service.later(a.film_id)

            try:
                outcome = service.run_action(action.client_id, run)
            except (KeyError, ValueError) as exc:
                results.append({"type": action.type, "ok": False, "error": str(exc)})
                continue
            if outcome is service.DUPLICATE:
                results.append({"type": action.type, "ok": True, "duplicate": True})
            elif action.type == "undo" and outcome is None:
                results.append(
                    {"type": "undo", "ok": False, "error": "Nichts zum Rückgängigmachen"}
                )
            else:
                results.append({"type": action.type, "ok": True})
        return {"results": results, "progress": _progress()}

    # --- recommendations ------------------------------------------------------------------
    @app.get("/api/recommendations")
    def recommendations(
        request: Request, limit: Annotated[int, Query(ge=1, le=1000)] = 120
    ) -> dict[str, Any]:
        params = _query_dict(request)
        params.pop("limit", None)
        return service.recommendations(service.parse_filter(params), limit=limit)

    @app.post("/api/recompute")
    def recompute() -> dict[str, Any]:
        return {"status": "ok", **service.recompute()}

    @app.get("/api/new-releases")
    def new_releases(request: Request) -> dict[str, Any]:
        flt = service.parse_filter(_query_dict(request))
        return {"items": service.new_release_items(flt), "personalized": False}

    @app.post("/api/new-releases/refresh")
    async def refresh_new_releases() -> dict[str, Any]:
        return {"count": await service.refresh_new_releases()}

    @app.post("/api/availability/refresh")
    async def refresh_availability() -> dict[str, Any]:
        await service.refresh_providers()
        return {"updated": await service.refresh_availability()}

    @app.get("/api/films/{film_id}/media")
    async def film_media(film_id: int) -> dict[str, Any]:
        media = await service.film_media(film_id)
        if media is None:
            raise not_found()
        return media

    @app.get("/api/twins/{rank}")
    def twin_detail(
        rank: int,
        sort: Literal["score", "low", "title"] = "score",
        show: Literal["all", "common", "new"] = "all",
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=300)] = 120,
        genres: str | None = None,
        year_from: Annotated[int | None, Query(ge=1800, le=2200)] = None,
        year_to: Annotated[int | None, Query(ge=1800, le=2200)] = None,
        min_score: Annotated[float | None, Query(ge=0, le=10)] = None,
        min_runtime: Annotated[int | None, Query(ge=0, le=1000)] = None,
        max_runtime: Annotated[int | None, Query(ge=0, le=1000)] = None,
        providers: Annotated[str | None, Query(pattern=r"^[0-9,]*$", max_length=2000)] = None,
        rent_buy: bool = False,
        theme: Annotated[str | None, Query(max_length=200)] = None,
    ) -> dict[str, Any]:
        detail = service.twin_detail(
            rank,
            sort=sort,
            show=show,
            offset=offset,
            limit=limit,
            genres=[g for g in (genres or "").split(",") if g],
            year_from=year_from,
            year_to=year_to,
            min_score=min_score,
            min_runtime=min_runtime,
            max_runtime=max_runtime,
            providers=[int(p) for p in (providers or "").split(",") if p],
            rent_buy=rent_buy,
            theme=theme,
        )
        if detail is None:
            raise not_found("Zwilling nicht gefunden")
        return detail

    @app.get("/api/twins")
    def twins() -> dict[str, Any]:
        return {"items": service.twins()}

    @app.get("/api/insights")
    def insights() -> dict[str, Any]:
        return service.insights()

    @app.get("/api/genres")
    def genres() -> dict[str, Any]:
        return {"items": repo.genres()}

    # --- search ---------------------------------------------------------------------------
    @app.get("/api/search")
    async def search(
        q: Annotated[str, Query(max_length=200)] = "",
        limit: Annotated[int, Query(ge=1, le=60)] = 24,
        tmdb: bool = True,
    ) -> dict[str, Any]:
        return await service.search(q, limit=limit, use_tmdb=tmdb)

    # --- my ratings -----------------------------------------------------------------------
    @app.get("/api/ratings")
    def ratings(q: str | None = None) -> dict[str, Any]:
        items = repo.list_ratings(q)
        for item in items:
            item["poster_url"] = (
                poster_url(item.pop("poster_path"), "w92") or f"/poster/{item['film_id']}.svg"
            )
        return {"items": items, "total": len(items)}

    @app.put("/api/ratings/{film_id}")
    def update_rating(film_id: int, body: ScoreIn) -> dict[str, Any]:
        try:
            service.rate(film_id, body.score, from_queue=False)
        except KeyError as exc:
            raise not_found() from exc
        return {"ok": True}

    @app.delete("/api/ratings/{film_id}")
    def delete_rating(film_id: int) -> dict[str, Any]:
        if not repo.delete_rating(film_id):
            raise not_found("Keine Bewertung für diesen Film")
        return {"ok": True}

    @app.get("/api/ratings/export.csv")
    def export_csv() -> Response:
        buffer = io.StringIO()
        write_ratings_csv(repo, buffer)
        return Response(
            buffer.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="bewertungen.csv"'},
        )

    # --- matching -------------------------------------------------------------------------
    @app.get("/api/unmatched")
    def unmatched() -> dict[str, Any]:
        return {
            "items": [
                {
                    "id": u.id,
                    "raw_title": u.raw_title,
                    "year": u.year,
                    "source": u.source,
                    "best_score": u.best_score,
                    "best_title": u.best_title,
                    "profiles": u.profiles,
                }
                for u in repo.list_unmatched()
            ]
        }

    @app.get("/api/tmdb/search")
    async def tmdb_search(
        q: Annotated[str, Query(min_length=1)], year: int | None = None
    ) -> dict[str, Any]:
        return {"items": await service.search_tmdb(q, year)}

    @app.post("/api/unmatched/{unmatched_id}/resolve")
    async def resolve(unmatched_id: int, body: ResolveIn) -> dict[str, Any]:
        try:
            film_id = await service.resolve_unmatched(unmatched_id, body.tmdb_id)
        except KeyError as exc:
            raise not_found("Eintrag nicht gefunden") from exc
        return {"ok": True, "film_id": film_id}

    @app.post("/api/unmatched/{unmatched_id}/ignore")
    def ignore(unmatched_id: int) -> dict[str, Any]:
        try:
            repo.ignore_unmatched(unmatched_id)
        except KeyError as exc:
            raise not_found("Eintrag nicht gefunden") from exc
        return {"ok": True}

    # --- settings -------------------------------------------------------------------------
    @app.get("/api/settings")
    def get_settings() -> dict[str, Any]:
        settings = repo.get_user_settings()
        mine = set(service.default_provider_ids())
        return {
            "my_profiles": settings.my_profiles,
            "all_profiles": repo.profiles(),
            "my_providers": settings.my_providers
            if settings.my_providers is not None
            else sorted(mine),
            "providers": [
                {
                    "id": p.provider_id,
                    "name": p.name,
                    "logo_url": poster_url(p.logo_path, "w92"),
                    "mine": p.provider_id in mine,
                }
                for p in repo.list_providers()
            ],
            "queue_size": settings.queue_size,
            "excluded_genres": settings.excluded_genres,
            "all_genres": repo.genres(),
            "evaluation": repo.get_setting("evaluation"),
            "recs": repo.get_setting("recs_meta"),
            "online": service.online,
        }

    @app.put("/api/settings")
    def put_settings(body: SettingsIn) -> dict[str, Any]:
        if body.my_profiles is not None:
            unknown = set(body.my_profiles) - set(repo.profiles())
            if unknown:
                raise HTTPException(
                    status_code=422, detail=f"Unbekannte Profile: {', '.join(sorted(unknown))}"
                )
        repo.update_user_settings(
            my_profiles=body.my_profiles,
            my_providers=body.my_providers,
            queue_size=body.queue_size,
            excluded_genres=body.excluded_genres,
        )
        return get_settings()

    @app.post("/api/evaluate")
    def evaluate() -> dict[str, Any]:
        return service.evaluate().to_dict()

    return app


def create_app_from_settings(settings: Settings) -> FastAPI:
    return create_app(FilmService(settings))


__all__ = ["RecFilter", "create_app", "create_app_from_settings"]
