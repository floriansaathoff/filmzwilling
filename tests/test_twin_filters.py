"""Provider filter, theme search and background loading of the films of the twins."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import rate_movielens, tmdb_fixture_handler
from filmzwilling.service import FilmService
from filmzwilling.tmdb import TMDBClient, keywords_key
from filmzwilling.web.app import create_app


@pytest.fixture
def client(service: FilmService, florian_ratings: dict[int, int]) -> TestClient:
    rate_movielens(service, florian_ratings)
    service.recompute()
    return TestClient(create_app(service))


def twin(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get("/api/twins/1", params={"limit": 300, **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_provider_filter(client: TestClient) -> None:
    everything = twin(client)

    def expected(ids: set[int], categories: set[str]) -> set[int]:
        return {
            i["film_id"]
            for i in everything["items"]
            if any(o["provider_id"] in ids and o["category"] in categories for o in i["offers"])
        }

    included = {"flatrate", "free", "ads"}
    netflix = twin(client, providers="8")
    assert {i["film_id"] for i in netflix["items"]} == expected({8}, included)
    assert 0 < netflix["total"] < everything["total"]
    both = twin(client, providers="8,219")
    assert {i["film_id"] for i in both["items"]} == expected({8, 219}, included)
    # Apple TV only rents: such films count with rent_buy alone.
    assert twin(client, providers="2")["total"] == 0
    paid = twin(client, providers="2", rent_buy="1")
    assert {i["film_id"] for i in paid["items"]} == expected({2}, included | {"rent", "buy"})
    assert paid["total"] > 0
    assert twin(client, providers="")["total"] == everything["total"]
    assert everything["waiting"] == 0 and everything["loading"] is False
    assert client.get("/api/twins/1", params={"providers": "x"}).status_code == 422


def test_theme_filter_uses_keywords_plot_and_title(
    client: TestClient, service: FilmService
) -> None:
    items = twin(client)["items"]
    by_keyword, by_plot = items[-1], items[0]
    service.repo.cache_put(keywords_key(by_keyword["tmdb_id"]), {"names": ["christmas"]})
    service.repo.cache_put(f"movie:{by_plot['tmdb_id']}", {"overview": "Es ist Heiligabend."})
    found = twin(client, theme="Weihnachtsfilme")
    assert {i["film_id"] for i in found["items"]} == {by_keyword["film_id"], by_plot["film_id"]}
    # Offline nothing is loaded later, so nothing is announced either.
    assert found["waiting"] == 0
    combined = twin(client, theme="Weihnachten", min_score=by_keyword["their_score"] + 0.1)
    assert [i["film_id"] for i in combined["items"]] == [by_plot["film_id"]]
    assert twin(client, theme="Film")["total"] == len(items)


def test_twin_page_shows_provider_and_theme_controls(client: TestClient) -> None:
    html = client.get("/zwillinge/1").text
    for part in ('id="providers-mine"', 'name="providers"', 'id="theme-input"', "Weihnachten"):
        assert part in html


def test_keywords_are_cached(service: FilmService) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/movie/1/keywords"):
            return httpx.Response(200, json={"id": 1, "keywords": [{"id": 5, "name": "heist"}]})
        return httpx.Response(404, json={})

    async def ask() -> list[list[str]]:
        async with TMDBClient(cache=service.repo, transport=httpx.MockTransport(handler)) as tmdb:
            return [await tmdb.keywords(i) for i in (1, 1, 2, 2)]

    assert asyncio.run(ask()) == [["heist"], ["heist"], [], []]
    assert len(calls) == 2
    keys = [keywords_key(1), keywords_key(2), keywords_key(3)]
    cached = service.repo.cache_payloads(keys)
    assert cached == {keys[0]: {"names": ["heist"]}, keys[1]: {"names": []}}


def forget_tmdb_data(service: FilmService) -> None:
    with service.repo.db.connection() as conn:
        conn.execute("UPDATE films SET meta_fetched_at = NULL, providers_fetched_at = NULL")
        conn.execute("DELETE FROM film_offers")


def test_backfill_loads_all_twin_films(
    online_service: FilmService, florian_ratings: dict[int, int]
) -> None:
    service = online_service
    paths: list[str] = []
    fixtures = tmdb_fixture_handler()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/3")
        paths.append(path)
        parts = path.split("/")
        if len(parts) == 4 and parts[3] == "keywords":
            return httpx.Response(200, json={"keywords": [{"id": 1, "name": "christmas"}]})
        if len(parts) == 3 and parts[1] == "movie":
            netflix = {"provider_id": 8, "provider_name": "Netflix", "logo_path": None}
            return httpx.Response(
                200,
                json={
                    "id": int(parts[2]),
                    "title": f"Film {parts[2]}",
                    "runtime": 100,
                    "watch/providers": {"results": {"DE": {"flatrate": [netflix]}}},
                },
            )
        return fixtures(request)

    rate_movielens(service, florian_ratings)
    service._twin_failed_at = float("inf")  # no background job yet
    service.recompute()
    service.wait_for_background(timeout=60)
    forget_tmdb_data(service)
    waiting = service.twin_detail(1, providers=[8], limit=1)
    assert waiting is not None
    assert waiting["total"] == 0 and waiting["waiting"] > 0 and not waiting["loading"]
    themed = service.twin_detail(1, theme="Weihnachten", limit=1)
    assert themed is not None and themed["waiting"] > 0

    service._transport = httpx.MockTransport(handler)
    service._twin_failed_at = None
    # The rate limit would only slow the test down.
    original = service.tmdb

    def fast(**kwargs: Any) -> TMDBClient | None:
        client = original(**kwargs)
        if client is not None:
            client.max_rps = 10_000
        return client

    service.tmdb = fast  # type: ignore[method-assign]
    assert service.start_twin_backfill(first=3)
    service.wait_for_background(timeout=60)
    done = service.twin_detail(1, providers=[8], theme="Weihnachtsfilme", limit=1)
    assert done is not None
    assert done["waiting"] == 0
    assert done["total"] == waiting["waiting"]
    # The requested twin came first, and every film was asked for once.
    ml_map = service.repo.movielens_film_map()
    third = next(t for t in service.repo.load_twins() if t.rank == 3)
    films = service.repo.get_films(service._twin_film_ids(third, ml_map))
    assert int(paths[0].split("/")[2]) in {f.tmdb_id for f in films.values()}
    keyword_paths = [p for p in paths if p.endswith("/keywords")]
    assert len(keyword_paths) == len(set(keyword_paths))
    # Nothing left to do: no new job.
    assert service.start_twin_backfill() is False


def test_backfill_pauses_after_a_failure(
    online_service: FilmService, florian_ratings: dict[int, int]
) -> None:
    service = online_service
    rate_movielens(service, florian_ratings)
    service._twin_failed_at = float("inf")
    service.recompute()
    service.wait_for_background(timeout=60)
    forget_tmdb_data(service)
    service._transport = httpx.MockTransport(lambda _: httpx.Response(401, json={}))
    service._twin_failed_at = None
    assert service.start_twin_backfill() is True
    service.wait_for_background(timeout=60)
    assert service._twin_failed_at is not None
    assert service.start_twin_backfill() is False
