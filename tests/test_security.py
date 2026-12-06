from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from filmzwilling import cli
from filmzwilling.config import Settings, load_settings
from filmzwilling.security import (
    SESSION_COOKIE,
    LoginLimiter,
    SessionSigner,
    cross_site,
    hash_password,
    load_secret_key,
    safe_next,
    verify_password,
)
from filmzwilling.service import FilmService
from filmzwilling.web.app import create_app

PASSWORD = "sehr-geheimes-passwort"


# --- building blocks ------------------------------------------------------------------------


def test_hash_roundtrip_and_format() -> None:
    encoded = hash_password(PASSWORD, iterations=1000)
    assert encoded.startswith("pbkdf2_sha256:1000:")
    assert "$" not in encoded  # docker compose would interpolate it
    assert verify_password(PASSWORD, encoded)
    assert not verify_password("falsch", encoded)
    assert hash_password(PASSWORD, iterations=1000) != encoded  # random salt


@pytest.mark.parametrize("broken", ["", "kaputt", "md5:1:a:b", "pbkdf2_sha256:x:a:b"])
def test_verify_rejects_broken_hashes(broken: str) -> None:
    assert not verify_password(PASSWORD, broken)


def test_session_signer() -> None:
    signer = SessionSigner(b"key", lifetime=100)
    token = signer.issue(now=1000)
    assert signer.valid(token, now=1050)
    assert not signer.valid(token, now=1101)
    assert not SessionSigner(b"other").valid(token, now=1050)
    expiry, sig = token.split(".")
    assert not signer.valid(f"{int(expiry) + 999}.{sig}", now=1050)
    for bad in (None, "", "abc", "1.2.3", "x.y"):
        assert not signer.valid(bad, now=1050)


def test_login_limiter_blocks_and_expires() -> None:
    now = [0.0]
    limiter = LoginLimiter(max_failures=3, window=60, clock=lambda: now[0])
    assert limiter.retry_after("a") == 0
    for _ in range(3):
        assert not limiter.blocked("a")
        limiter.fail("a")
    assert limiter.blocked("a") and not limiter.blocked("b")
    assert 1 <= limiter.retry_after("a") <= 61
    now[0] = 61.0
    assert not limiter.blocked("a")
    limiter.fail("a")
    limiter.reset("a")
    assert not limiter.blocked("a")


def test_secret_key_is_created_once(tmp_path: Path) -> None:
    first = load_secret_key(None, tmp_path / "d")
    assert len(first) >= 48
    assert load_secret_key(None, tmp_path / "d") == first
    if os.name == "posix":
        assert (tmp_path / "d" / "secret_key").stat().st_mode & 0o777 == 0o600
    assert load_secret_key("from-env", tmp_path / "d") == b"from-env"


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (None, "/"),
        ("/empfehlungen?x=1", "/empfehlungen?x=1"),
        ("https://evil.example/", "/"),
        ("//evil.example/", "/"),
        ("/\\evil.example", "/"),
    ],
)
def test_safe_next(target: str | None, expected: str) -> None:
    assert safe_next(target) == expected


def test_cross_site() -> None:
    assert not cross_site(None, None, "film.example")
    assert not cross_site("https://film.example", "same-origin", "film.example")
    assert cross_site("https://evil.example", None, "film.example")
    assert cross_site("null", None, "film.example")
    assert cross_site(None, "cross-site", "film.example")


def test_settings_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FILMZWILLING_PASSWORD_HASH", "pbkdf2_sha256:1:a:b")
    monkeypatch.setenv("FILMZWILLING_SECURE_COOKIES", "1")
    monkeypatch.setenv("FILMZWILLING_SECRET_KEY", "k")
    settings = load_settings(data_dir=tmp_path, env_file=tmp_path / "missing.env")
    assert settings.auth_enabled and settings.secure_cookies and settings.secret_key == "k"
    assert not Settings(data_dir=tmp_path).auth_enabled


def test_hash_password_command() -> None:
    runner = CliRunner()
    r = runner.invoke(cli.app, ["hash-password"], input=f"{PASSWORD}\n{PASSWORD}\n")
    assert r.exit_code == 0, r.output
    assert verify_password(PASSWORD, r.output.strip().splitlines()[-1])
    short = runner.invoke(cli.app, ["hash-password"], input="kurz\nkurz\n")
    assert short.exit_code == 1


# --- the app in server mode -----------------------------------------------------------------


@pytest.fixture
def secured(offline_settings: Settings) -> FilmService:
    settings = replace(
        offline_settings,
        password_hash=hash_password(PASSWORD, iterations=1000),
        secure_cookies=True,
    )
    return FilmService(settings)


def test_local_mode_has_headers_but_no_login(service: FilmService) -> None:
    client = TestClient(create_app(service))
    r = client.get("/api/progress")
    assert r.status_code == 200
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert client.get("/login", follow_redirects=False).headers["location"] == "/"
    assert client.get("/api/docs").status_code == 200


def test_server_mode_requires_login(secured: FilmService) -> None:
    client = TestClient(create_app(secured), base_url="https://film.example")
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/static/favicon.svg").status_code == 200
    api = client.get("/api/progress")
    assert api.status_code == 401
    page = client.get("/empfehlungen?sort=score", follow_redirects=False)
    assert page.status_code == 303
    assert page.headers["location"] == "/login?next=%2Fempfehlungen%3Fsort%3Dscore"
    assert page.headers["cache-control"] == "no-store"
    assert client.get("/api/docs").status_code == 401
    form = client.get("/login?next=/empfehlungen")
    assert form.status_code == 200
    assert 'type="password"' in form.text and 'value="/empfehlungen"' in form.text
    assert "Abmelden" not in form.text


def test_login_success_sets_hardened_cookie(secured: FilmService) -> None:
    client = TestClient(create_app(secured), base_url="https://film.example")
    r = client.post(
        "/login", data={"password": PASSWORD, "next": "/zwillinge"}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == "/zwillinge"
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"{SESSION_COOKIE}=")
    for flag in ("HttpOnly", "Secure", "SameSite=lax", "Max-Age="):
        assert flag.lower() in cookie.lower()
    assert client.get("/api/progress").status_code == 200
    assert client.get("/login", follow_redirects=False).headers["location"] == "/"
    out = client.get("/logout", follow_redirects=False)
    assert out.headers["location"] == "/login"
    client.cookies.clear()
    assert client.get("/api/progress").status_code == 401


def test_login_rejects_offsite_next(secured: FilmService) -> None:
    client = TestClient(create_app(secured), base_url="https://film.example")
    r = client.post(
        "/login",
        data={"password": PASSWORD, "next": "https://evil.example"},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/"


def test_login_rate_limit(secured: FilmService) -> None:
    app = create_app(secured, limiter=LoginLimiter(max_failures=2, window=600))
    client = TestClient(app, base_url="https://film.example")
    for _ in range(2):
        r = client.post("/login", data={"password": "falsch"})
        assert r.status_code == 401 and "Falsches Passwort" in r.text
    blocked = client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0
    assert SESSION_COOKIE not in blocked.headers.get("set-cookie", "")


def test_csrf_origin_check(secured: FilmService) -> None:
    client = TestClient(create_app(secured), base_url="https://film.example")
    client.post("/login", data={"password": PASSWORD})
    evil = client.post(
        "/api/later", json={"film_id": 1}, headers={"Origin": "https://evil.example"}
    )
    assert evil.status_code == 403
    login = client.post(
        "/login", data={"password": PASSWORD}, headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert login.status_code == 403
    same = client.put(
        "/api/settings", json={"queue_size": 50}, headers={"Origin": "https://film.example"}
    )
    assert same.status_code == 200


def test_pages_show_logout_link_when_logged_in(
    secured: FilmService,
) -> None:
    client = TestClient(create_app(secured), base_url="https://film.example")
    client.post("/login", data={"password": PASSWORD})
    page = client.get("/einstellungen")
    assert page.status_code == 200 and 'href="/logout"' in page.text
