"""Film search with predicted notes (Suchen page)."""

from __future__ import annotations

import asyncio

import numpy as np
from fastapi.testclient import TestClient

from conftest import rate_movielens
from filmzwilling.movielens import ProcessedData
from filmzwilling.recommender import predict_all
from filmzwilling.service import FilmService
from filmzwilling.similarity import compute_similarities
from filmzwilling.web.app import create_app


def test_predict_all_columns_match_full(
    synthetic_data: ProcessedData, florian_ratings: dict[int, int], config
) -> None:
    from filmzwilling.recommender import user_arrays

    cols, vals = user_arrays(synthetic_data, florian_ratings)
    twins = compute_similarities(synthetic_data.matrix, cols, vals, config)
    mean = float(vals.mean())
    full = predict_all(synthetic_data, twins, mean, config)
    pick = np.array([7, 0, 3, synthetic_data.n_movies - 1], dtype=np.int64)
    part = predict_all(synthetic_data, twins, mean, config, pick)
    np.testing.assert_allclose(part.final_pred, full.final_pred[pick])
    np.testing.assert_array_equal(part.support, full.support[pick])
    np.testing.assert_allclose(part.twin_mean, full.twin_mean[pick], equal_nan=True)


def test_search_needs_ratings(service: FilmService) -> None:
    result = asyncio.run(service.search("DE"))
    assert result["status"] == "too_few_ratings"
    assert "mindestens 30" in result["message"]
    assert result["items"]
    assert all(i["prediction"] is None for i in result["items"])
    assert asyncio.run(service.search(" a "))["items"] == []


def test_search_predictions_match_recommendations(
    service: FilmService, florian_ratings: dict[int, int]
) -> None:
    rate_movielens(service, florian_ratings)
    service.recompute()
    recs = service.repo.load_recommendations()[:3]
    for rec in recs:
        film = service.repo.get_film(rec.film_id)
        assert film is not None
        result = asyncio.run(service.search(film.display_title))
        assert result["status"] == "ok"
        item = next(i for i in result["items"] if i["film_id"] == rec.film_id)
        assert item["prediction"]["score"] == rec.score
        assert item["prediction"]["support"] == rec.support
        assert item["prediction"]["confident"] is True
        assert item["own_score"] is None
        assert item["score_text"] == item["prediction"]["score_text"]


def test_search_rated_film_and_restart(
    service: FilmService, florian_ratings: dict[int, int]
) -> None:
    rate_movielens(service, florian_ratings)
    service.recompute()
    movie_id, note = next(iter(florian_ratings.items()))
    film_id = service.repo.film_id_for_movielens(movie_id)
    film = service.repo.get_film(film_id)
    first = asyncio.run(service.search(film.display_title))
    item = next(i for i in first["items"] if i["film_id"] == film_id)
    assert item["own_score"] == note
    assert item["prediction"] is not None
    # After a restart the model is rebuilt from the stored ratings with the same result.
    fresh = FilmService(service.settings, repo=service.repo, data=service.data())
    again = asyncio.run(fresh.search(film.display_title))
    item2 = next(i for i in again["items"] if i["film_id"] == film_id)
    assert item2["prediction"] == item["prediction"]


def test_search_film_without_movielens(service: FilmService, florian_ratings) -> None:
    rate_movielens(service, florian_ratings)
    film_id = service.repo.ensure_film(99_999_999, "Ganz Neuer Film", 2026)
    result = asyncio.run(service.search("ganz neuer"))
    assert [i["film_id"] for i in result["items"]] == [film_id]
    assert result["items"][0]["prediction"] is None
    assert result["items"][0]["in_movielens"] is False


def test_search_online_uses_tmdb(online_service: FilmService) -> None:
    result = asyncio.run(online_service.search("Inception"))
    assert result["items"]
    first = result["items"][0]
    assert first["tmdb_id"] == 27205
    assert online_service.repo.film_id_for_tmdb(27205) == first["film_id"]


def test_search_api(service: FilmService, florian_ratings: dict[int, int]) -> None:
    client = TestClient(create_app(service))
    page = client.get("/suche", params={"q": "Film"})
    assert page.status_code == 200
    assert 'id="search-input"' in page.text
    assert 'href="/suche"' in page.text
    assert client.get("/api/search", params={"q": "x" * 201}).status_code == 422
    rate_movielens(service, florian_ratings)
    service.recompute()
    body = client.get("/api/search", params={"q": "DE", "limit": 5}).json()
    assert body["status"] == "ok"
    assert len(body["items"]) == 5
    target = next(i for i in body["items"] if i["own_score"] is None)
    assert client.put(f"/api/ratings/{target['film_id']}", json={"score": 9}).status_code == 200
    again = client.get("/api/search", params={"q": target["title"]}).json()
    assert next(i for i in again["items"] if i["film_id"] == target["film_id"])["own_score"] == 9


def test_search_gives_up_on_tmdb_quickly(
    tmp_path, synthetic_data: ProcessedData, monkeypatch
) -> None:
    """A broken TMDB must not hold the search for minutes: two tries, then local results."""
    import httpx

    from filmzwilling import tmdb
    from filmzwilling.config import Settings

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(503)

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(tmdb.asyncio, "sleep", no_sleep)
    settings = Settings(data_dir=tmp_path / "data-broken", offline=False, tmdb_token=None)
    svc = FilmService(settings, data=synthetic_data, transport=httpx.MockTransport(handler))
    svc.sync_movielens_films()
    title = str(synthetic_data.movies["title"].iloc[0])[:6]
    result = asyncio.run(svc.search(title))
    assert result["items"]
    assert calls.count("/3/search/movie") == 2
    svc.wait_for_background(timeout=30)


def _neighbor_service(tmp_path, synthetic_data: ProcessedData, florian_ratings, calls, extra):
    import httpx

    from conftest import tmdb_fixture_handler
    from filmzwilling.config import Settings

    inner = tmdb_fixture_handler(extra)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return inner(request)

    settings = Settings(data_dir=tmp_path / "data-nb", offline=False, tmdb_token=None)
    svc = FilmService(settings, data=synthetic_data, transport=httpx.MockTransport(handler))
    svc.sync_movielens_films()
    rate_movielens(svc, florian_ratings)
    return svc


def test_film_without_movielens_predicted_from_related_films(
    tmp_path, synthetic_data: ProcessedData, florian_ratings: dict[int, int]
) -> None:
    tmdb_ids = [int(t) for t in synthetic_data.movies["tmdbId"].dropna().iloc[40:52]]
    calls: list[str] = []
    extra = {
        "/movie/99999999/recommendations": {"results": [{"id": t} for t in tmdb_ids]},
        "/movie/99999999": {"id": 99999999, "title": "Ganz Neuer Film"},
    }
    svc = _neighbor_service(tmp_path, synthetic_data, florian_ratings, calls, extra)
    film_id = svc.repo.ensure_film(99_999_999, "Ganz Neuer Film", 2026)

    # Fast round: no network, nothing cached yet -> no prediction.
    fast = asyncio.run(svc.search("ganz neuer", use_tmdb=False))
    assert fast["online"] is True and fast["tmdb"] is False
    assert fast["items"][0]["prediction"] is None
    assert not [c for c in calls if "recommendations" in c or "search" in c]
    svc.wait_for_background(timeout=30)

    full = asyncio.run(svc.search("ganz neuer"))
    item = next(i for i in full["items"] if i["film_id"] == film_id)
    prediction = item["prediction"]
    assert prediction["method"] == "neighbors"
    assert prediction["support"] == 10
    assert prediction["confident"] is True

    # Same as the mean over the first ten related films (own note where rated).
    from filmzwilling.recommender import user_arrays
    from filmzwilling.scale import from_ml_array

    pred = svc._prediction_model()
    cols = svc._columns_for_tmdb(tmdb_ids)[:10]
    own_cols, own_vals = user_arrays(synthetic_data, svc.repo.ratings_for_cf())
    values = pred.final_pred.copy()
    values[own_cols] = own_vals
    expected = round(float(from_ml_array(np.array([values[cols].mean()]))[0]), 1)
    assert prediction["score"] == expected

    # Cached now: the fast round knows it too, without asking TMDB again.
    svc.wait_for_background(timeout=30)
    before = len(calls)
    again = asyncio.run(svc.search("ganz neuer", use_tmdb=False))
    assert next(i for i in again["items"] if i["film_id"] == film_id)["prediction"] == prediction
    assert not [c for c in calls[before:] if "recommendations" in c or "search" in c]
    svc.wait_for_background(timeout=30)


def test_too_few_related_films_give_no_prediction(
    tmp_path, synthetic_data: ProcessedData, florian_ratings: dict[int, int]
) -> None:
    tmdb_ids = [int(t) for t in synthetic_data.movies["tmdbId"].dropna().iloc[:2]]
    calls: list[str] = []
    extra = {
        "/movie/99999998/recommendations": {"results": [{"id": t} for t in tmdb_ids]},
        "/movie/99999998/similar": {"results": [{"id": 5}]},
    }
    svc = _neighbor_service(tmp_path, synthetic_data, florian_ratings, calls, extra)
    svc.repo.ensure_film(99_999_998, "Ganz Anderer Film", 2026)
    result = asyncio.run(svc.search("ganz anderer"))
    assert result["items"][0]["prediction"] is None
    assert "/3/movie/99999998/similar" in calls
    svc.wait_for_background(timeout=30)


def test_search_api_without_tmdb(service: FilmService, florian_ratings: dict[int, int]) -> None:
    rate_movielens(service, florian_ratings)
    client = TestClient(create_app(service))
    data = client.get("/api/search", params={"q": "Film", "tmdb": "0"}).json()
    assert data["tmdb"] is False
