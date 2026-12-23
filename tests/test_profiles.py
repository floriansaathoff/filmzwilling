"""App profiles: migration of the old single-user database, separation, PIN and API."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from conftest import rate_movielens
from filmzwilling import cli
from filmzwilling.backup import backup_ratings
from filmzwilling.config import Settings
from filmzwilling.db import MIGRATIONS, Database, connect, migrate, schema_version
from filmzwilling.importers.common import WatchEvent
from filmzwilling.rating_queue import build_queue
from filmzwilling.repository import MAX_PROFILES, MovieLensFilm, Repository
from filmzwilling.security import (
    PROFILE_COOKIE,
    LoginLimiter,
    ProfileSigner,
    hash_password,
    verify_password,
)
from filmzwilling.service import FilmService
from filmzwilling.web.app import create_app

PIN = "1234"


@pytest.fixture(autouse=True)
def fast_hashes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "filmzwilling.web.app.hash_password", lambda pin: hash_password(pin, iterations=1000)
    )


# --- migration ------------------------------------------------------------------------------


def old_database(path: Path, my_profiles: str | None = '["Flo", "Kinder"]') -> None:
    """A schema version 2 database with one row of everything that belongs to a person."""
    conn = connect(path)
    for _, sql in MIGRATIONS[:2]:
        conn.executescript(sql)
    conn.executescript(
        """
        INSERT INTO films (id, tmdb_id, movielens_id, ml_title) VALUES
            (1, 11, 101, 'A'), (2, 12, 102, 'B'), (3, 13, 103, 'C'), (4, 14, 104, 'D');
        INSERT INTO ratings VALUES (1, 9, '2026-01-01 10:00:00'), (2, 0, '2026-01-02 10:00:00');
        INSERT INTO film_status VALUES (3, 'not_interested', '2026-01-03');
        INSERT INTO deferred VALUES (4, 7);
        INSERT INTO actions (id, film_id, action, prev, created_at) VALUES
            (41, 2, 'rate', '{"score": 4, "rated_at": "x", "status": null, "deferred": null}', 'd');
        INSERT INTO recommendations VALUES (104, 4, 8.5, 12, 8.8, 1);
        INSERT INTO twins VALUES (1, 77, 0.5, 20, '[]');
        INSERT INTO new_releases VALUES (4, 1, '2026-01-04');
        INSERT INTO settings VALUES ('queue_size', '300'), ('demo_mode', 'true'),
            ('recs_meta', '{"rating_count": 2}');
        PRAGMA user_version = 2;
        """
    )
    if my_profiles is not None:
        conn.execute("INSERT INTO settings VALUES ('my_profiles', ?)", (my_profiles,))
    conn.commit()
    conn.close()


def test_migration_moves_everything_to_the_first_profile(tmp_path: Path) -> None:
    path = tmp_path / "app.sqlite"
    old_database(path)
    db = Database(path)
    assert db.initialize() == MIGRATIONS[-1][0]
    repo = Repository(db)
    assert [(p.id, p.name, p.pin_hash) for p in repo.list_profiles()] == [(1, "Flo", None)]
    ratings = {r["film_id"]: (r["score"], r["rated_at"]) for r in repo.list_ratings()}
    assert ratings == {1: (9, "2026-01-01 10:00:00"), 2: (0, "2026-01-02 10:00:00")}
    assert repo.statuses() == {3: "not_interested"}
    assert repo.deferred_order() == {4: 7}
    assert repo.load_recommendations()[0].score == 8.5
    assert repo.load_twins()[0].ml_user_id == 77
    assert repo.list_new_releases() == [4]
    assert repo.get_user_settings().queue_size == 300
    assert repo.get_user_settings().my_profiles == ["Flo", "Kinder"]
    assert repo.get_setting("demo_mode") is True
    assert repo.undo_last() == {"action": "rate", "film_id": 2}
    assert repo.get_rating(2) == 4
    with db.connection() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert not [n for n in names if n.endswith("_v2")]


@pytest.mark.parametrize("chosen", [None, "[]", '[" "]'])
def test_migration_default_name(tmp_path: Path, chosen: str | None) -> None:
    old_database(tmp_path / "app.sqlite", chosen)
    assert Repository(Database(tmp_path / "app.sqlite")).list_profiles()[0].name == "Florian"


def test_old_database_is_copied_before_the_migration(tmp_path: Path) -> None:
    path = tmp_path / "app.sqlite"
    old_database(path)
    Database(path).initialize()
    copy = sqlite3.connect(tmp_path / "app-schema-v2.sqlite.bak")
    assert copy.execute("PRAGMA user_version").fetchone()[0] == 2
    assert copy.execute("SELECT COUNT(*), SUM(score) FROM ratings").fetchone() == (2, 9)
    copy.close()
    Database(path).initialize()
    assert len(list(tmp_path.glob("*.bak"))) == 1
    Database(tmp_path / "new.sqlite").initialize()
    assert not list(tmp_path.glob("new*.bak"))


def test_failed_migration_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "app.sqlite"
    old_database(path)
    broken = [*MIGRATIONS[:2], (3, MIGRATIONS[2][1] + "\nINSERT INTO missing VALUES (1);")]
    monkeypatch.setattr("filmzwilling.db.MIGRATIONS", broken)
    conn = connect(path)
    with pytest.raises(sqlite3.OperationalError):
        migrate(conn)
    assert schema_version(conn) == 2
    assert conn.execute("SELECT COUNT(*) FROM ratings").fetchone()[0] == 2
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'profiles'").fetchall()
    conn.close()


# --- repository -----------------------------------------------------------------------------


@pytest.fixture
def two(repo: Repository) -> tuple[Repository, Repository]:
    repo.upsert_movielens_films(
        [
            MovieLensFilm(i, 100 + i, f"Film {i}", 2000, ["Drama"], 100 - i, 3.5, i)
            for i in range(1, 6)
        ]
    )
    anna = repo.create_profile("Anna", 1, "hash")
    return repo, repo.for_profile(anna.id)


def test_profiles_do_not_see_each_other(two: tuple[Repository, Repository]) -> None:
    florian, anna = two
    florian.set_rating(1, 9)
    anna.set_rating(1, 2)
    anna.mark_not_interested(2)
    anna.defer(3)
    assert (florian.get_rating(1), anna.get_rating(1)) == (9, 2)
    assert florian.ratings_for_cf() == {1: 9} and anna.ratings_for_cf() == {1: 2}
    assert florian.statuses() == {} and florian.deferred_order() == {}
    assert (florian.undo_last() or {})["film_id"] == 1  # not Anna's later action
    assert florian.get_rating(1) is None and anna.get_rating(1) == 2
    assert florian.ratings_for_films([1]) == {} and anna.ratings_for_films([1]) == {1: 2}
    anna.set_setting("queue_size", 5)
    assert florian.get_user_settings().queue_size == 1000
    anna.save_new_releases([1, 2])
    florian.save_new_releases([3])
    assert anna.list_new_releases() == [1, 2] and florian.list_new_releases() == [3]


def test_imports_stay_out_of_a_new_profile_until_chosen(
    two: tuple[Repository, Repository],
) -> None:
    florian, anna = two
    for profile, tmdb in (("Florian", 104), ("Anna", 105)):
        florian.upsert_watch_event(
            WatchEvent(source="netflix", profile=profile, raw_title=profile, tmdb_id=tmdb)
        )
    assert {e.source for e in build_queue(florian)[:2]} == {2}
    assert {e.source for e in build_queue(anna)} == {4}
    anna.update_user_settings(my_profiles=["Anna"])
    assert [e.source for e in build_queue(anna)][:2] == [2, 3]


def test_profile_rules(two: tuple[Repository, Repository]) -> None:
    florian, anna = two
    for bad in ("", "   ", "x" * 21, "ANNA", "florian"):
        with pytest.raises(ValueError):
            florian.create_profile(bad, 0, "h")
    with pytest.raises(ValueError):
        anna.update_profile(name="Florian")
    anna.update_profile(name="  Anna   Lena ", color=3)
    assert florian.list_profiles()[1].name == "Anna Lena"
    with pytest.raises(ValueError):
        florian.delete_profile()
    for i in range(MAX_PROFILES - 2):
        florian.create_profile(f"P{i}", 0, "h")
    with pytest.raises(ValueError):
        florian.create_profile("Zu viel", 0, "h")


def test_delete_removes_only_that_profile(two: tuple[Repository, Repository]) -> None:
    florian, anna = two
    florian.set_rating(1, 9)
    anna.set_rating(1, 2)
    anna.delete_profile()
    assert florian.get_rating(1) == 9
    with florian.db.connection() as conn:
        for table in ("ratings", "actions", "profile_settings"):
            count = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE profile_id = ?", (anna.profile_id,)
            ).fetchone()[0]
            assert count == 0
    assert florian.create_profile("Ben", 0, "h").id > anna.profile_id  # ids are never reused


def test_backup_series_per_profile(two: tuple[Repository, Repository], tmp_path: Path) -> None:
    florian, anna = two
    day = date(2026, 12, 23)
    first = backup_ratings(florian, tmp_path, today=day, keep=1)
    second = backup_ratings(anna, tmp_path, today=day, keep=1)
    assert first.name == "ratings-2026-12-23.csv" and first.exists()
    assert second.name == f"ratings-profil{anna.profile_id}-2026-12-23.csv" and second.exists()


# --- service --------------------------------------------------------------------------------


def test_service_per_profile(service: FilmService, florian_ratings: dict[int, int]) -> None:
    rate_movielens(service, florian_ratings)
    service.recompute()
    anna = service.for_profile(service.repo.create_profile("Anna", 1, "h").id)
    assert anna is service.for_profile(anna.repo.profile_id)
    assert anna.for_profile(1) is service
    assert anna.data() is service.data()
    assert anna.twins() == [] and service.twins()
    assert anna.recommendations(anna.parse_filter({}))["status"] == "too_few_ratings"
    before = service.repo.load_twins()
    rate_movielens(anna, {m: 10 - n for m, n in florian_ratings.items()})
    anna.recompute()
    assert service.repo.load_twins() == before
    assert [t.ml_user_id for t in anna.repo.load_twins()] != [t.ml_user_id for t in before]
    anna._mark_items_dirty()
    assert service._items_dirty
    anna.delete_profile()
    assert len(service.all_profiles()) == 1
    assert list(service.settings.backups_dir.glob("ratings-profil*.csv"))


# --- tokens ---------------------------------------------------------------------------------


def test_profile_signer() -> None:
    signer = ProfileSigner(b"key", lifetime=100)
    token = signer.issue(2, "hash", now=1000)
    assert signer.read(token, {1: "x", 2: "hash"}, now=1050) == (2, 50)
    assert signer.read(token, {2: "hash"}, now=1100) is None
    assert signer.read(token, {2: "new pin"}, now=1050) is None
    assert signer.read(token, {2: None}, now=1050) is None
    assert signer.read(token, {1: "hash"}, now=1050) is None
    assert signer.read(token.replace(".2.", ".1."), {1: "hash"}, now=1050) is None
    for bad in (None, "", "1.2", "a.b.c", "1.2.3.4", "²1.2.x", "1.2.ä"):
        assert signer.read(bad, {2: "hash"}) is None


# --- API ------------------------------------------------------------------------------------


@pytest.fixture
def client(service: FilmService) -> TestClient:
    return TestClient(create_app(service))


def login(client: TestClient, profile_id: int, pin: str = PIN) -> int:
    return client.post(f"/api/profiles/{profile_id}/login", json={"pin": pin}).status_code


def with_anna(client: TestClient) -> int:
    assert login(client, 1) == 200
    r = client.post("/api/profiles", json={"name": "Anna", "color": 1, "pin": "9876"})
    assert r.status_code == 200, r.text
    return int(r.json()["id"])


def test_single_profile_without_pin_needs_no_choice(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200 and 'data-profile="1"' in page.text
    assert 'id="profile-link"' in page.text
    r = client.post("/api/profiles", json={"name": "Anna", "pin": PIN})
    assert r.status_code == 409 and "Florian" in r.json()["detail"]


def test_pin_is_required_once_set(client: TestClient, service: FilmService) -> None:
    assert login(client, 1) == 200
    stored = service.repo.list_profiles()[0].pin_hash
    assert stored and PIN not in stored and verify_password(PIN, stored)
    assert client.get("/api/progress").status_code == 200
    client.cookies.clear()
    r = client.get("/api/progress")
    assert r.status_code == 401 and r.json()["redirect"] == "/profil"
    page = client.get("/empfehlungen?sort=score", follow_redirects=False)
    assert page.headers["location"] == "/profil?next=%2Fempfehlungen%3Fsort%3Dscore"
    picker = client.get("/profil?next=https://evil.example")
    assert picker.status_code == 200 and 'data-next="/"' in picker.text
    assert client.get("/profil?edit=1", follow_redirects=False).status_code == 303
    listing = client.get("/api/profiles").text
    assert "pbkdf2" not in listing
    assert login(client, 1, "0000") == 403
    assert login(client, 99) == 404
    for bad in ("123", "12345", "abcd", "１２３４", "1234\n"):
        assert login(client, 1, bad) == 422
    assert login(client, 1) == 200


def test_profiles_are_separate_in_the_api(client: TestClient) -> None:
    film = client.get("/api/queue").json()["items"][0]["film_id"]
    assert client.post("/api/rate", json={"film_id": film, "score": 9}).status_code == 200
    anna = with_anna(client)
    assert client.get("/api/progress").json()["rated"] == 0
    assert client.get("/api/ratings").json()["total"] == 0
    # A tab still showing Florian must not write into Anna's profile.
    stale = client.post("/api/rate", json={"film_id": film, "score": 1}, headers={"X-Profile": "1"})
    assert stale.status_code == 409 and stale.json()["reload"] is True
    beacon = client.post("/api/actions?_profile=1", json={"actions": []})
    assert beacon.status_code == 409
    ok = client.post(
        "/api/rate", json={"film_id": film, "score": 1}, headers={"X-Profile": str(anna)}
    )
    assert ok.status_code == 200
    assert login(client, 1) == 200
    assert client.get("/api/ratings").json()["items"][0]["score"] == 9


def test_pin_attempts_are_limited_even_in_parallel(client: TestClient) -> None:
    anna = with_anna(client)
    with ThreadPoolExecutor(12) as pool:
        codes = list(pool.map(lambda i: login(client, 1, f"{i:04d}"), range(12)))
    assert codes.count(403) <= 5 and codes.count(429) >= 7
    assert login(client, 1) == 429  # the right PIN is blocked, too
    assert login(client, anna, "9876") == 200  # other profiles are not


def test_rename_change_pin_and_delete(client: TestClient, service: FilmService) -> None:
    anna = with_anna(client)
    assert client.put("/api/profile", json={"name": "Florian"}).status_code == 409
    assert client.put("/api/profile", json={"name": "Änni", "color": 4}).status_code == 200
    assert client.put("/api/profile", json={"color": 6}).status_code == 422
    page = client.get("/einstellungen").text
    assert "Profil Änni" in page and "keine Filme aus Sehverläufen" in page
    other = TestClient(client.app)
    assert login(other, anna, "9876") == 200
    assert client.put("/api/profile/pin", json={"new": "1111"}).status_code == 403
    assert client.put("/api/profile/pin", json={"old": "9876", "new": "1111"}).status_code == 200
    assert client.get("/api/progress").status_code == 200
    assert other.get("/api/progress").status_code == 401  # other devices are out
    assert client.request("DELETE", "/api/profile", json={"pin": "0000"}).status_code == 403
    assert client.request("DELETE", "/api/profile", json={"pin": "1111"}).status_code == 200
    assert [p.name for p in service.repo.list_profiles()] == ["Florian"]
    assert client.get("/api/progress").status_code == 401
    assert login(client, 1) == 200
    assert client.request("DELETE", "/api/profile", json={"pin": PIN}).status_code == 409


def test_profile_cookie_is_renewed_on_pages(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert login(client, 1) == 200
    assert "set-cookie" not in client.get("/").headers
    now = __import__("time").time()
    monkeypatch.setattr("filmzwilling.security.time.time", lambda: now + 7 * 3600)
    assert PROFILE_COOKIE in client.get("/").headers["set-cookie"]
    monkeypatch.setattr("filmzwilling.security.time.time", lambda: now + 40 * 3600)
    assert client.get("/", follow_redirects=False).status_code == 303


def test_password_stays_in_front_of_profiles(offline_settings: Settings) -> None:
    settings = replace(
        offline_settings,
        password_hash=hash_password("geheim", iterations=1000),
        secure_cookies=True,
    )
    app = create_app(FilmService(settings), limiter=LoginLimiter())
    client = TestClient(app, base_url="https://film.example")
    assert client.get("/api/profiles").status_code == 401
    assert login(client, 1) == 401
    assert client.get("/profil", follow_redirects=False).headers["location"].startswith("/login")
    client.post("/login", data={"password": "geheim"})
    r = client.post("/api/profiles/1/login", json={"pin": PIN})
    cookie = r.headers["set-cookie"].lower()
    for flag in ("httponly", "secure", "samesite=lax"):
        assert flag in cookie
    assert "max-age" not in cookie
    client.get("/logout")
    assert PROFILE_COOKIE not in client.cookies


# --- CLI ------------------------------------------------------------------------------------


def test_cli_profile_option_and_reset_pin(tmp_path: Path) -> None:
    repo = FilmService(Settings(data_dir=tmp_path, offline=True)).repo
    repo.set_pin_hash("h")
    repo.create_profile("Anna", 1, "h")
    runner = CliRunner()
    base = ["--data-dir", str(tmp_path)]
    out = tmp_path / "anna.csv"
    r = runner.invoke(cli.app, ["export-ratings", str(out), "--profile", "anna", *base])
    assert r.exit_code == 0 and out.exists()
    r = runner.invoke(cli.app, ["reset-pin", "Nobody", *base])
    assert r.exit_code == 1 and "Florian, Anna" in r.output
    assert runner.invoke(cli.app, ["reset-pin", "Anna", *base]).exit_code == 0
    assert [p.pin_hash for p in repo.list_profiles()] == ["h", None]
