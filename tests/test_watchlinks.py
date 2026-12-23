from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import load_json, tmdb_fixture_handler
from filmzwilling.repository import Repository
from filmzwilling.service import FilmService
from filmzwilling.tmdb import parse_movie, parse_offers
from filmzwilling.watchlinks import fetch_links, parse_links, pick_link, tmdb_watch_url
from filmzwilling.web.app import create_app

TMDB_PAGE = "https://www.themoviedb.org/movie/27205-inception/watch?locale=DE"


def option(service: str, kind: str, url: str, addon: str | None = None) -> dict[str, Any]:
    """Shaped like StreamingOption in the official client (streaming-availability 4.5.0)."""
    data: dict[str, Any] = {"service": {"id": "x", "name": service}, "type": kind, "link": url}
    if addon:
        data["addon"] = {"id": "y", "name": addon}
    return data


PAYLOAD = {
    "streamingOptions": {
        "de": [
            option("Netflix", "subscription", "https://www.netflix.com/title/70131314/"),
            option("Prime Video", "buy", "https://www.amazon.de/gp/video/detail/BUY"),
            option("Prime Video", "rent", "https://www.amazon.de/gp/video/detail/RENT"),
            option("Prime Video", "addon", "https://www.amazon.de/gp/video/detail/ADD", "MGM+"),
            option("Disney+", "subscription", "https://www.disneyplus.com/movies/x/1"),
            option("Bad", "free", "javascript:alert(1)"),
        ],
        "us": [option("Hulu", "subscription", "https://www.hulu.com/movie/x")],
    }
}


def test_parse_links_keeps_german_https_links() -> None:
    links = parse_links(PAYLOAD)
    assert [x.service for x in links] == ["Netflix"] + ["Prime Video"] * 3 + ["Disney+"]
    assert links[3].addon == "MGM+"
    assert parse_links({}) == []


@pytest.mark.parametrize(
    ("provider", "category", "end"),
    [
        ("Netflix", "flatrate", "/70131314/"),
        ("Netflix Standard with Ads", "ads", "/70131314/"),
        ("Disney Plus", "flatrate", "/x/1"),
        ("Amazon Video", "rent", "/RENT"),
        ("Amazon Video", "buy", "/BUY"),
        ("MGM Plus Amazon Channel", "flatrate", "/ADD"),
    ],
)
def test_pick_link(provider: str, category: str, end: str) -> None:
    url = pick_link(parse_links(PAYLOAD), provider, category)
    assert url is not None and url.endswith(end)


@pytest.mark.parametrize(
    "provider", ["WOW", "Netflix Amazon Channel", "Disney Plus Apple TV Channel"]
)
def test_pick_link_without_match(provider: str) -> None:
    assert pick_link(parse_links(PAYLOAD), provider, "flatrate") is None


def test_tmdb_watch_url() -> None:
    assert tmdb_watch_url(5) == "https://www.themoviedb.org/movie/5/watch?locale=DE"
    assert tmdb_watch_url(27205, load_json("providers_27205.json")) == TMDB_PAGE
    evil = {"results": {"DE": {"link": "https://evil.example/"}}}
    assert "themoviedb.org" in tmdb_watch_url(5, evil)


def test_fetch_links_caches_and_survives_errors(repo: Repository) -> None:
    seen: list[httpx.Request] = []
    status = 200

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=PAYLOAD)

    transport = httpx.MockTransport(handler)
    links = asyncio.run(fetch_links(27205, "key", repo, transport=transport))
    assert len(links) == 5
    assert str(seen[0].url) == "https://api.movieofthenight.com/v4/shows/movie/27205?country=de"
    assert seen[0].headers["X-API-Key"] == "key"
    assert asyncio.run(fetch_links(27205, "key", repo, transport=transport)) == links
    assert len(seen) == 1

    status = 429  # quota used up: empty now, asked again next time
    assert asyncio.run(fetch_links(1, "key", repo, transport=transport)) == []
    assert asyncio.run(fetch_links(1, "key", repo, transport=transport)) == []
    assert len(seen) == 3

    status = 404  # unknown film: remembered
    assert asyncio.run(fetch_links(2, "key", repo, transport=transport)) == []
    assert asyncio.run(fetch_links(2, "key", repo, transport=transport)) == []
    assert len(seen) == 4

    repo.cache_put("watchlinks:2", [], datetime.now(UTC) - timedelta(days=15))
    asyncio.run(fetch_links(2, "key", repo, transport=transport))
    assert len(seen) == 5


def add_inception(service: FilmService) -> int:
    details = parse_movie(load_json("movie_27205.json"))
    film_id = service.repo.upsert_tmdb_details(details)
    service.repo.set_film_offers(film_id, parse_offers(load_json("providers_27205.json")))
    return film_id


def test_media_lists_providers_mine_first(service: FilmService) -> None:
    film_id = add_inception(service)
    watch = TestClient(create_app(service)).get(f"/api/films/{film_id}/media").json()["watch"]
    names = [w["name"] for w in watch]
    assert names[:2] == ["Netflix", "ARD Mediathek"]
    assert "Netflix basic with Ads" not in names
    assert len(watch) <= 4
    assert watch[0]["url"] == f"/api/films/{film_id}/watch/8"


def test_watch_redirect(online_service: FilmService) -> None:
    base = tmdb_fixture_handler()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.movieofthenight.com":
            return httpx.Response(200, json=PAYLOAD)
        return base(request)

    online_service._transport = httpx.MockTransport(handler)
    film_id = add_inception(online_service)
    client = TestClient(create_app(online_service), follow_redirects=False)

    # Without a key: TMDB's overview.
    response = client.get(f"/api/films/{film_id}/watch/8")
    assert response.status_code == 302
    assert response.headers["location"].startswith("https://www.themoviedb.org/movie/27205")

    online_service.settings = replace(online_service.settings, streaming_key="key")
    location = client.get(f"/api/films/{film_id}/watch/8").headers["location"]
    assert location == "https://www.netflix.com/title/70131314/"
    # ARD is not in the answer: overview again. Unknown film: 404.
    location = client.get(f"/api/films/{film_id}/watch/219").headers["location"]
    assert "themoviedb.org" in location
    assert client.get("/api/films/999999/watch/8").status_code == 404
