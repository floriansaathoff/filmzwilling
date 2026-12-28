"""FastAPI application: HTML pages and JSON API."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from fastapi import Body, Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from filmzwilling import __version__
from filmzwilling.backup import write_ratings_csv
from filmzwilling.config import Settings
from filmzwilling.db import FIRST_PROFILE_ID
from filmzwilling.filters import RecFilter
from filmzwilling.placeholder import placeholder_svg
from filmzwilling.repository import MAX_MIN_YEAR, MAX_PROFILE_NAME, Profile
from filmzwilling.security import (
    PIN_FAILURES,
    PIN_WINDOW,
    PROFILE_COOKIE,
    SECURITY_HEADERS,
    SESSION_COOKIE,
    LoginLimiter,
    ProfileSigner,
    SessionSigner,
    cross_site,
    hash_password,
    load_secret_key,
    safe_next,
    verify_password,
)
from filmzwilling.service import FilmService, ServiceError, TMDBUnavailableError
from filmzwilling.themes import SUGGESTIONS
from filmzwilling.tmdb import TMDBError, poster_url

HERE = Path(__file__).parent
PROFILE_COLORS = 6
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


def _current_service(request: Request) -> FilmService:
    """The service of the profile this request belongs to (set by the middleware)."""
    service: FilmService = request.state.service
    return service


# Every route that reads or writes personal data takes this instead of a shared service.
Svc = Annotated[FilmService, Depends(_current_service)]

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
    queue_min_year: Annotated[int, Field(ge=0, le=MAX_MIN_YEAR)] | None = None
    excluded_genres: list[str] | None = None


Pin = Annotated[str, Field(pattern=r"^[0-9]{4}$")]
ProfileName = Annotated[str, Field(max_length=100)]
Color = Annotated[int, Field(ge=0, lt=PROFILE_COLORS)]


class ProfileIn(BaseModel):
    name: ProfileName
    color: Color = 0
    pin: Pin


class PinIn(BaseModel):
    pin: Pin


class ProfileUpdateIn(BaseModel):
    name: ProfileName | None = None
    color: Color | None = None


class PinChangeIn(BaseModel):
    old: Pin | None = None
    new: Pin


def _query_dict(request: Request) -> dict[str, Any]:
    params: dict[str, Any] = {}
    for key in request.query_params:
        values = request.query_params.getlist(key)
        params[key] = values if len(values) > 1 else values[0]
    return params


PUBLIC_PATHS = {"/login", "/healthz", "/favicon.ico"}
# Reachable without a chosen profile (but only after the login).
PROFILE_PATHS = ("/profil", "/logout", "/api/profiles")
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def create_app(root: FilmService, limiter: LoginLimiter | None = None) -> FastAPI:
    settings = root.settings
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
    app.state.service = root
    secret = load_secret_key(settings.secret_key, settings.data_dir)
    signer = SessionSigner(secret) if auth else None
    profile_signer = ProfileSigner(secret)
    pin_limiter = LoginLimiter(PIN_FAILURES, PIN_WINDOW)
    limiter = limiter or LoginLimiter()

    def logged_in(request: Request) -> bool:
        return signer is None or signer.valid(request.cookies.get(SESSION_COOKIE))

    def set_profile_cookie(response: Response, profile_id: int, pin_hash: str) -> None:
        # No max-age: closing the browser ends the profile session, as the token does after 12 h.
        response.set_cookie(
            PROFILE_COOKIE,
            profile_signer.issue(profile_id, pin_hash),
            httponly=True,
            secure=settings.secure_cookies,
            samesite="lax",
        )

    def choose_profile(request: Request) -> tuple[Profile | None, int]:
        """The active profile and the seconds its session has left.

        A single profile without a PIN needs no choice, so nothing changes until someone sets
        a PIN or adds a profile.
        """
        profiles = root.repo.list_profiles()
        if len(profiles) == 1 and profiles[0].pin_hash is None:
            return profiles[0], profile_signer.lifetime
        token = request.cookies.get(PROFILE_COOKIE)
        found = profile_signer.read(token, {p.id: p.pin_hash for p in profiles})
        if found is None:
            return None, 0
        return next(p for p in profiles if p.id == found[0]), found[1]

    async def with_profile(request: Request, call_next: Any) -> Response:
        path = request.url.path
        profile, left = choose_profile(request)
        request.state.profile = profile
        response: Response
        if any(path == p or path.startswith(p + "/") for p in PROFILE_PATHS):
            response = await call_next(request)
            return response
        if profile is None:
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Kein Profil gewählt", "redirect": "/profil"}, 401)
            return RedirectResponse(
                "/profil?" + urlencode({"next": own_url(request)}), status_code=303
            )
        # A page opened with another profile must not write into this one (second tab).
        expected = request.headers.get("x-profile") or request.query_params.get("_profile")
        if expected and expected != str(profile.id):
            return JSONResponse({"detail": "Das Profil wurde gewechselt", "reload": True}, 409)
        request.state.service = root.for_profile(profile.id)
        response = await call_next(request)
        if (
            profile.pin_hash is not None
            and request.method == "GET"
            and not path.startswith("/api/")
            and left < profile_signer.lifetime / 2
        ):
            set_profile_cookie(response, profile.id, profile.pin_hash)
        return response

    def own_url(request: Request) -> str:
        return request.url.path + (f"?{request.url.query}" if request.url.query else "")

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
        elif path in PUBLIC_PATHS or path.startswith("/static/"):
            response = await call_next(request)
        elif logged_in(request):
            response = await with_profile(request, call_next)
            response.headers.setdefault("Cache-Control", "no-store")
        elif path.startswith("/api/"):
            response = JSONResponse({"detail": "Nicht angemeldet", "redirect": "/login"}, 401)
        else:
            response = RedirectResponse(
                "/login?" + urlencode({"next": own_url(request)}), status_code=303
            )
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
                "profile": request.state.profile,
                "here": own_url(request),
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
        response.delete_cookie(PROFILE_COOKIE, httponly=True, samesite="lax")
        return response

    # --- profiles --------------------------------------------------------------------------
    def check_pin(profile: Profile, pin: str) -> None:
        """Raise unless the PIN fits. Counted before the slow check, so that parallel guesses
        cannot slip past the limit."""
        key = str(profile.id)
        if pin_limiter.blocked(key):
            wait = pin_limiter.retry_after(key)
            raise HTTPException(
                429,
                f"Zu viele falsche PINs. Bitte in {max(1, round(wait / 60))} Min. noch einmal.",
                headers={"Retry-After": str(wait)},
            )
        pin_limiter.fail(key)
        if not verify_password(pin, profile.pin_hash or ""):
            raise HTTPException(403, "Falsche PIN")
        pin_limiter.reset(key)

    def profile_dict(profile: Profile) -> dict[str, Any]:
        return {
            "id": profile.id,
            "name": profile.name,
            "color": profile.color,
            "has_pin": profile.pin_hash is not None,
        }

    def profile_response(profile_id: int, pin_hash: str) -> Response:
        response = JSONResponse({"ok": True, "id": profile_id})
        set_profile_cookie(response, profile_id, pin_hash)
        return response

    @app.get("/profil", response_class=HTMLResponse)
    def profile_page(request: Request, next: str | None = None, edit: bool = False) -> Response:
        current: Profile | None = request.state.profile
        if edit and current is None:
            return RedirectResponse("/profil", status_code=303)
        return page(
            request,
            "profile.html",
            "profile",
            nav=[],
            next=safe_next(next),
            edit=edit,
            first_profile=FIRST_PROFILE_ID,
            colors=PROFILE_COLORS,
            name_length=MAX_PROFILE_NAME,
        )

    @app.get("/api/profiles")
    def profiles() -> dict[str, Any]:
        return {"items": [profile_dict(p) for p in root.repo.list_profiles()]}

    @app.post("/api/profiles")
    def create_profile(body: ProfileIn) -> Response:
        open_profile = next((p for p in root.repo.list_profiles() if p.pin_hash is None), None)
        if open_profile is not None:
            raise HTTPException(409, f"Lege zuerst für {open_profile.name} eine PIN fest")
        pin_hash = hash_password(body.pin)
        try:
            created = root.repo.create_profile(body.name, body.color, pin_hash)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return profile_response(created.id, pin_hash)

    @app.post("/api/profiles/{profile_id}/login")
    def profile_login(profile_id: int, body: PinIn) -> Response:
        """Enter the PIN; for a profile without one this sets it."""
        profile = root.repo.get_profile(profile_id)
        if profile is None:
            raise not_found("Profil nicht gefunden")
        if profile.pin_hash is None:
            pin_hash = hash_password(body.pin)
            if not root.repo.for_profile(profile_id).set_pin_hash(pin_hash, only_if_unset=True):
                raise HTTPException(409, "Für dieses Profil gibt es schon eine PIN")
            return profile_response(profile_id, pin_hash)
        check_pin(profile, body.pin)
        return profile_response(profile_id, profile.pin_hash)

    @app.put("/api/profile")
    def update_profile(svc: Svc, body: ProfileUpdateIn) -> dict[str, Any]:
        try:
            svc.repo.update_profile(name=body.name, color=body.color)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.put("/api/profile/pin")
    def change_pin(request: Request, svc: Svc, body: PinChangeIn) -> Response:
        profile: Profile = request.state.profile
        if profile.pin_hash is not None:
            check_pin(profile, body.old or "")
        pin_hash = hash_password(body.new)
        svc.repo.set_pin_hash(pin_hash)
        return profile_response(profile.id, pin_hash)

    @app.delete("/api/profile")
    def delete_profile(request: Request, svc: Svc, body: PinIn) -> Response:
        profile: Profile = request.state.profile
        if profile.id == FIRST_PROFILE_ID:
            raise HTTPException(409, "Das erste Profil kann nicht gelöscht werden")
        check_pin(profile, body.pin)
        svc.delete_profile()
        response = JSONResponse({"ok": True})
        response.delete_cookie(PROFILE_COOKIE, httponly=True, samesite="lax")
        return response

    # --- pages ----------------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def rate_page(svc: Svc, request: Request) -> HTMLResponse:
        min_year = svc.repo.get_user_settings().queue_min_year
        return page(request, "rate.html", "rate", min_year=min_year, **_state(svc))

    def provider_chips(svc: FilmService) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Filter chips: my providers and all others."""
        defaults = set(svc.default_provider_ids())
        chips = [
            {"id": p.provider_id, "name": p.name, "logo_url": poster_url(p.logo_path, "w92")}
            for p in svc.repo.list_providers()
        ]
        return (
            [c for c in chips if c["id"] in defaults],
            [c for c in chips if c["id"] not in defaults],
        )

    @app.get("/empfehlungen", response_class=HTMLResponse)
    def recs_page(svc: Svc, request: Request) -> HTMLResponse:
        count = svc.repo.count_ratings()
        mine, others = provider_chips(svc)
        return page(
            request,
            "recommendations.html",
            "recs",
            rating_count=count,
            min_ratings=svc.config.min_own_ratings,
            has_data=svc.data() is not None,
            my_providers=mine,
            other_providers=others,
            default_providers=sorted(svc.default_provider_ids()),
            genres=svc.repo.genres(),
            excluded_genres=svc.repo.get_user_settings().excluded_genres,
            meta=svc.repo.get_setting("recs_meta"),
        )

    @app.get("/suche", response_class=HTMLResponse)
    def search_page(svc: Svc, request: Request, q: str = "") -> HTMLResponse:
        status, message = svc.prediction_status()
        svc.warm_predictions()
        return page(request, "search.html", "search", query=q[:200], status=status, message=message)

    @app.get("/bewertungen", response_class=HTMLResponse)
    def ratings_page(svc: Svc, request: Request) -> HTMLResponse:
        return page(request, "ratings.html", "ratings", count=svc.repo.count_ratings())

    @app.get("/zuordnung", response_class=HTMLResponse)
    def matching_page(svc: Svc, request: Request) -> HTMLResponse:
        return page(
            request, "matching.html", "matching", items=svc.repo.list_unmatched(), online=svc.online
        )

    @app.get("/zwillinge", response_class=HTMLResponse)
    def twins_page(svc: Svc, request: Request) -> HTMLResponse:
        return page(
            request,
            "twins.html",
            "twins",
            twins=svc.twins(),
            meta=svc.repo.get_setting("recs_meta"),
        )

    @app.get("/zwillinge/{rank}", response_class=HTMLResponse)
    def twin_page(svc: Svc, request: Request, rank: int) -> HTMLResponse:
        detail = svc.twin_detail(rank, limit=0)
        if detail is None:
            raise not_found("Zwilling nicht gefunden")
        mine, others = provider_chips(svc)
        return page(
            request,
            "twin.html",
            "twins",
            twin=detail,
            genres=svc.repo.genres(),
            my_providers=mine,
            other_providers=others,
            themes=SUGGESTIONS,
        )

    @app.get("/einstellungen", response_class=HTMLResponse)
    def settings_page(svc: Svc, request: Request) -> HTMLResponse:
        return page(
            request,
            "settings.html",
            "settings",
            evaluation=svc.repo.get_setting("evaluation"),
            meta=svc.repo.get_setting("recs_meta"),
            online=svc.online,
            imports_opt_in=svc.repo.get_user_settings().imports_opt_in,
        )

    @app.get("/data-science", response_class=HTMLResponse)
    def data_science_page(svc: Svc, request: Request) -> HTMLResponse:
        return page(
            request,
            "data_science.html",
            "datascience",
            has_data=svc.data() is not None,
            rating_count=svc.repo.count_ratings(),
        )

    @app.get("/poster/{film_id}.svg")
    def poster(svc: Svc, film_id: int) -> Response:
        film = svc.repo.get_film(film_id)
        if film is None:
            raise not_found()
        svg = placeholder_svg(film.display_title, film.display_year)
        return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})

    # --- queue ----------------------------------------------------------------------------
    @app.get("/api/queue")
    def queue(
        svc: Svc,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict[str, Any]:
        return {
            "items": svc.queue_items(limit=limit, offset=offset),
            **_state(svc),
        }

    @app.get("/api/progress")
    def progress(svc: Svc) -> dict[str, int]:
        return svc.progress().as_dict()

    def _state(svc: FilmService) -> dict[str, Any]:
        return {"progress": svc.progress().as_dict(), "quality": svc.rating_quality()}

    @app.post("/api/rate")
    def rate(svc: Svc, body: RateIn) -> dict[str, Any]:
        from_queue = body.context == "queue"
        try:
            outcome = svc.run_action(
                body.client_id,
                lambda: svc.rate(body.film_id, body.score, from_queue=from_queue),
            )
        except KeyError as exc:
            raise not_found() from exc
        duplicate = outcome is svc.DUPLICATE
        return {
            "ok": True,
            "duplicate": duplicate,
            **_state(svc),
            "recompute_started": False if duplicate else bool(outcome),
        }

    def _simple_action(svc: FilmService, action: Any, body: FilmIn) -> dict[str, Any]:
        try:
            outcome = svc.run_action(body.client_id, lambda: action(body.film_id))
        except KeyError as exc:
            raise not_found() from exc
        return {"ok": True, "duplicate": outcome is svc.DUPLICATE, **_state(svc)}

    @app.post("/api/not-seen")
    def not_seen(svc: Svc, body: FilmIn) -> dict[str, Any]:
        return _simple_action(svc, svc.not_seen, body)

    @app.post("/api/later")
    def later(svc: Svc, body: FilmIn) -> dict[str, Any]:
        return _simple_action(svc, svc.later, body)

    @app.post("/api/not-interested")
    def not_interested(svc: Svc, body: FilmIn) -> dict[str, Any]:
        return _simple_action(svc, svc.not_interested, body)

    @app.post("/api/undo")
    def undo(svc: Svc, body: Annotated[UndoIn | None, Body()] = None) -> dict[str, Any]:
        client_id = body.client_id if body else None
        undone = svc.run_action(client_id, svc.undo)
        if undone is svc.DUPLICATE:
            return {"undone": None, "item": None, "duplicate": True, **_state(svc)}
        if undone is None:
            raise HTTPException(status_code=404, detail="Nichts zum Rückgängigmachen")
        item = undone.pop("item")
        return {"undone": undone, "item": item, **_state(svc)}

    @app.post("/api/actions")
    def actions(svc: Svc, body: ActionsIn) -> dict[str, Any]:
        """Several queue actions in order (used by the page when it is closed or hidden)."""
        results: list[dict[str, Any]] = []
        for action in body.actions:

            def run(a: ActionIn = action) -> Any:
                if a.type == "undo":
                    return svc.undo()
                if a.film_id is None:
                    raise KeyError("film_id")
                if a.type == "rate":
                    if a.score is None:
                        raise ValueError("score fehlt")
                    return svc.rate(a.film_id, a.score)
                if a.type == "not_seen":
                    return svc.not_seen(a.film_id)
                return svc.later(a.film_id)

            try:
                outcome = svc.run_action(action.client_id, run)
            except (KeyError, ValueError) as exc:
                results.append({"type": action.type, "ok": False, "error": str(exc)})
                continue
            if outcome is svc.DUPLICATE:
                results.append({"type": action.type, "ok": True, "duplicate": True})
            elif action.type == "undo" and outcome is None:
                results.append(
                    {"type": "undo", "ok": False, "error": "Nichts zum Rückgängigmachen"}
                )
            else:
                results.append({"type": action.type, "ok": True})
        return {"results": results, **_state(svc)}

    # --- recommendations ------------------------------------------------------------------
    @app.get("/api/recommendations")
    def recommendations(
        svc: Svc, request: Request, limit: Annotated[int, Query(ge=1, le=1000)] = 120
    ) -> dict[str, Any]:
        params = _query_dict(request)
        params.pop("limit", None)
        return svc.recommendations(svc.parse_filter(params), limit=limit)

    @app.post("/api/recompute")
    def recompute(svc: Svc) -> dict[str, Any]:
        return {"status": "ok", **svc.recompute()}

    @app.get("/api/new-releases")
    def new_releases(svc: Svc, request: Request) -> dict[str, Any]:
        flt = svc.parse_filter(_query_dict(request))
        return {"items": svc.new_release_items(flt), "personalized": False}

    @app.post("/api/new-releases/refresh")
    async def refresh_new_releases(svc: Svc) -> dict[str, Any]:
        return {"count": await svc.refresh_new_releases()}

    @app.post("/api/availability/refresh")
    async def refresh_availability(svc: Svc) -> dict[str, Any]:
        await svc.refresh_providers()
        return {"updated": await svc.refresh_availability()}

    @app.get("/api/films/{film_id}/media")
    async def film_media(svc: Svc, film_id: int) -> dict[str, Any]:
        media = await svc.film_media(film_id)
        if media is None:
            raise not_found()
        return media

    @app.get("/api/films/{film_id}/watch/{provider_id}")
    async def watch(svc: Svc, film_id: int, provider_id: int) -> RedirectResponse:
        """Redirect, so the lookup (limited quota) only runs when someone opens the film."""
        url = await svc.watch_url(film_id, provider_id)
        if url is None:
            raise not_found()
        return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})

    @app.get("/api/twins/{rank}")
    def twin_detail(
        svc: Svc,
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
        detail = svc.twin_detail(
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
    def twins(svc: Svc) -> dict[str, Any]:
        return {"items": svc.twins()}

    @app.get("/api/insights")
    def insights(svc: Svc) -> dict[str, Any]:
        return svc.insights()

    @app.get("/api/genres")
    def genres(svc: Svc) -> dict[str, Any]:
        return {"items": svc.repo.genres()}

    # --- search ---------------------------------------------------------------------------
    @app.get("/api/search")
    async def search(
        svc: Svc,
        q: Annotated[str, Query(max_length=200)] = "",
        limit: Annotated[int, Query(ge=1, le=60)] = 24,
        tmdb: bool = True,
    ) -> dict[str, Any]:
        return await svc.search(q, limit=limit, use_tmdb=tmdb)

    # --- my ratings -----------------------------------------------------------------------
    @app.get("/api/ratings")
    def ratings(svc: Svc, q: str | None = None) -> dict[str, Any]:
        items = svc.repo.list_ratings(q)
        for item in items:
            item["poster_url"] = (
                poster_url(item.pop("poster_path"), "w92") or f"/poster/{item['film_id']}.svg"
            )
        return {"items": items, "total": len(items)}

    @app.put("/api/ratings/{film_id}")
    def update_rating(svc: Svc, film_id: int, body: ScoreIn) -> dict[str, Any]:
        try:
            svc.rate(film_id, body.score, from_queue=False)
        except KeyError as exc:
            raise not_found() from exc
        return {"ok": True}

    @app.delete("/api/ratings/{film_id}")
    def delete_rating(svc: Svc, film_id: int) -> dict[str, Any]:
        if not svc.repo.delete_rating(film_id):
            raise not_found("Keine Bewertung für diesen Film")
        return {"ok": True}

    @app.get("/api/ratings/export.csv")
    def export_csv(svc: Svc) -> Response:
        buffer = io.StringIO()
        write_ratings_csv(svc.repo, buffer)
        return Response(
            buffer.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="bewertungen.csv"'},
        )

    # --- matching -------------------------------------------------------------------------
    @app.get("/api/unmatched")
    def unmatched(svc: Svc) -> dict[str, Any]:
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
                for u in svc.repo.list_unmatched()
            ]
        }

    @app.get("/api/tmdb/search")
    async def tmdb_search(
        svc: Svc, q: Annotated[str, Query(min_length=1)], year: int | None = None
    ) -> dict[str, Any]:
        return {"items": await svc.search_tmdb(q, year)}

    @app.post("/api/unmatched/{unmatched_id}/resolve")
    async def resolve(svc: Svc, unmatched_id: int, body: ResolveIn) -> dict[str, Any]:
        try:
            film_id = await svc.resolve_unmatched(unmatched_id, body.tmdb_id)
        except KeyError as exc:
            raise not_found("Eintrag nicht gefunden") from exc
        return {"ok": True, "film_id": film_id}

    @app.post("/api/unmatched/{unmatched_id}/ignore")
    def ignore(svc: Svc, unmatched_id: int) -> dict[str, Any]:
        try:
            svc.repo.ignore_unmatched(unmatched_id)
        except KeyError as exc:
            raise not_found("Eintrag nicht gefunden") from exc
        return {"ok": True}

    # --- settings -------------------------------------------------------------------------
    @app.get("/api/settings")
    def get_settings(svc: Svc) -> dict[str, Any]:
        settings = svc.repo.get_user_settings()
        mine = set(svc.default_provider_ids())
        return {
            "my_profiles": settings.my_profiles,
            "all_profiles": svc.repo.profiles(),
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
                for p in svc.repo.list_providers()
            ],
            "queue_size": settings.queue_size,
            "queue_min_year": settings.queue_min_year,
            "excluded_genres": settings.excluded_genres,
            "all_genres": svc.repo.genres(),
            "evaluation": svc.repo.get_setting("evaluation"),
            "recs": svc.repo.get_setting("recs_meta"),
            "online": svc.online,
        }

    @app.put("/api/settings")
    def put_settings(svc: Svc, body: SettingsIn) -> dict[str, Any]:
        if body.my_profiles is not None:
            unknown = set(body.my_profiles) - set(svc.repo.profiles())
            if unknown:
                raise HTTPException(
                    status_code=422, detail=f"Unbekannte Profile: {', '.join(sorted(unknown))}"
                )
        svc.repo.update_user_settings(
            my_profiles=body.my_profiles,
            my_providers=body.my_providers,
            queue_size=body.queue_size,
            queue_min_year=body.queue_min_year,
            excluded_genres=body.excluded_genres,
        )
        return get_settings(svc)

    @app.post("/api/evaluate")
    def evaluate(svc: Svc) -> dict[str, Any]:
        return svc.evaluate().to_dict()

    return app


def create_app_from_settings(settings: Settings) -> FastAPI:
    return create_app(FilmService(settings))


__all__ = ["RecFilter", "create_app", "create_app_from_settings"]
