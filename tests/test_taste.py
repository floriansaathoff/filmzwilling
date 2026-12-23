from __future__ import annotations

import numpy as np
import pytest

from filmzwilling import taste
from filmzwilling.config import RecommenderConfig
from filmzwilling.movielens import ProcessedData
from filmzwilling.rating_queue import TASTE_HINTS, build_queue
from filmzwilling.recommender import user_arrays
from filmzwilling.repository import MovieLensFilm, Repository
from filmzwilling.service import MODEL_VERSION, FilmService
from filmzwilling.synthetic import SyntheticDataset, synthetic_user_ratings


@pytest.fixture
def own(
    synthetic_data: ProcessedData, synthetic_ds: SyntheticDataset
) -> tuple[np.ndarray, np.ndarray]:
    return user_arrays(synthetic_data, synthetic_user_ratings(synthetic_ds, 0, n=70, seed=5))


def naive_prediction(
    data: ProcessedData, cols: np.ndarray, vals: np.ndarray, cfg: RecommenderConfig
) -> np.ndarray:
    """Textbook version with dense matrices."""
    x = data.matrix.toarray().astype(np.float64)
    seen = np.zeros(x.shape, dtype=bool)
    coo = data.matrix.tocoo()
    seen[coo.row, coo.col] = True
    n = seen.sum(axis=0).astype(np.float64)
    bias = x.sum(axis=0) / (n + cfg.taste_bias_prior)
    res = np.where(seen, x - bias, 0.0)
    common = seen.T.astype(np.float64) @ seen
    shrink = cfg.taste_shrinkage_users + cfg.taste_shrinkage_share * x.shape[0]
    kernel = (
        cfg.taste_mean_variance
        + cfg.taste_bias_variance * np.outer(bias, bias)
        + cfg.taste_covariance_weight * (res.T @ res) / (common + shrink)
        + cfg.taste_cowatch_weight * common / np.maximum(np.sqrt(np.outer(n, n)), 1e-9)
    )
    w, q = np.linalg.eigh(kernel[np.ix_(cols, cols)])
    inner = (q * np.maximum(w, 0.0)) @ q.T + cfg.taste_noise * np.eye(cols.size)
    mean = (vals - bias[cols]).mean()
    return mean + bias + kernel[:, cols] @ np.linalg.solve(inner, vals - mean - bias[cols])


def test_matches_naive_version(
    synthetic_data: ProcessedData, own: tuple[np.ndarray, np.ndarray], config: RecommenderConfig
) -> None:
    cols, vals = own
    assert cols.size > taste._BLOCK  # more than one block
    fast = taste.predict_taste(synthetic_data, cols, vals, config)
    np.testing.assert_allclose(
        fast, naive_prediction(synthetic_data, cols, vals, config), rtol=1e-4, atol=1e-4
    )


def test_full_prediction_equals_kernel_prediction(
    synthetic_data: ProcessedData, own: tuple[np.ndarray, np.ndarray], config: RecommenderConfig
) -> None:
    """The self-test (kernel among rated films) and the app use the same model."""
    cols, vals = own
    kernel = taste.item_kernel(synthetic_data.matrix, cols, config)
    train, hidden = np.arange(50), np.arange(50, cols.size)
    small = taste.predict_from_kernel(kernel, train, vals[train], hidden, config)
    full = taste.predict_taste(synthetic_data, cols[train], vals[train], config)
    np.testing.assert_allclose(small, full[cols[hidden]], rtol=1e-4, atol=1e-4)


def test_excluded_users_do_not_count(
    synthetic_data: ProcessedData, own: tuple[np.ndarray, np.ndarray], config: RecommenderConfig
) -> None:
    cols, vals = own
    gone = np.arange(40, dtype=np.int64)
    excluded = taste.predict_taste(synthetic_data, cols, vals, config, gone)
    assert np.isfinite(excluded).all()
    assert np.abs(excluded - taste.predict_taste(synthetic_data, cols, vals, config)).max() > 1e-3
    kernel = taste.item_kernel(synthetic_data.matrix, cols, config, exclude_users=gone)
    direct = taste.item_kernel(synthetic_data.matrix[40:], cols, config)
    np.testing.assert_allclose(kernel.values, direct.values, rtol=1e-5, atol=1e-6)


def test_without_ratings_only_the_film_counts(
    synthetic_data: ProcessedData, config: RecommenderConfig
) -> None:
    none = np.zeros(0, dtype=np.int64)
    pred = taste.predict_taste(synthetic_data, none, np.zeros(0), config)
    assert pred.shape == (synthetic_data.n_movies,)
    assert np.isfinite(pred).all()


def test_seen_probability_learns_from_audiences() -> None:
    # Films 0-2 and 4 share an audience, films 3 and 5 share another one.
    group = np.array([0, 0, 0, 1, 0, 1])
    together = np.where(group[:, None] == group[None, :], 0.8, 0.05)
    np.fill_diagonal(together, 1.0)
    chance = taste.seen_probability(
        together, np.arange(4), np.array([True, True, True, False]), np.array([4, 5])
    )
    assert chance[0] > chance[1]
    everything_seen = taste.seen_probability(together, np.arange(2), np.ones(2, bool), np.arange(4))
    assert (everything_seen == 1.0).all()


def test_informative_order_is_a_permutation_and_beats_a_bad_order(
    synthetic_data: ProcessedData, own: tuple[np.ndarray, np.ndarray], config: RecommenderConfig
) -> None:
    rated = own[0][:30]
    pool = np.setdiff1d(np.arange(synthetic_data.n_movies), rated)
    none = np.zeros(0, dtype=np.int64)
    order = taste.informative_order(synthetic_data, rated, none, pool, config, greedy=20)
    assert sorted(order) == sorted(pool)
    again = taste.informative_order(synthetic_data, rated, none, pool, config, greedy=20)
    np.testing.assert_array_equal(order, again)

    def uncertainty(extra: np.ndarray) -> float:
        known = np.concatenate([rated, extra])
        kernel = taste.item_kernel(
            synthetic_data.matrix, np.arange(synthetic_data.n_movies), config
        ).values
        inner = kernel[np.ix_(known, known)] + config.taste_noise * np.eye(known.size)
        gain = kernel[:, known] @ np.linalg.solve(inner, kernel[known])
        return float((np.diag(kernel) - np.diag(gain))[pool].mean())

    assert uncertainty(order[:10]) < uncertainty(order[-10:])
    assert taste.informative_order(synthetic_data, rated, none, none, config).size == 0


def test_queue_asks_informative_films_first(repo: Repository) -> None:
    repo.upsert_movielens_films(
        [
            MovieLensFilm(i, 500 + i, f"Film {i}", 2000, ["Drama"], 1000 - i, 3.5, i)
            for i in range(1, 41)
        ]
    )
    popular = [e.film_id for e in build_queue(repo)]
    wanted = popular[::-1][:30]
    repo.save_question_order(wanted)
    queue = build_queue(repo)
    assert [e.film_id for e in queue] == wanted + popular[:10]
    hinted = [e.film_id for e in queue if any(h["kind"] == "taste" for h in e.hints)]
    assert hinted == wanted[:TASTE_HINTS]
    repo.set_rating(wanted[0], 8)
    assert build_queue(repo)[0].film_id == wanted[1]


def test_recompute_stores_question_order(
    service: FilmService, synthetic_ds: SyntheticDataset
) -> None:
    ml_map = service.repo.movielens_film_map()
    ratings = synthetic_user_ratings(synthetic_ds, 0, n=40, seed=1)
    for movielens_id, note in ratings.items():
        service.repo.set_rating(ml_map[movielens_id], note)
    service.recompute()
    order = service.repo.question_order()
    assert order
    assert not set(order) & service.repo.rated_film_ids()
    assert service.queue_items(limit=1)[0]["film_id"] == order[0]

    # Results of an older model are replaced in the background.
    meta = service.repo.get_setting("recs_meta")
    assert meta["model"] == MODEL_VERSION
    service.repo.set_setting("recs_meta", {k: v for k, v in meta.items() if k != "model"})
    service.repo.save_question_order([])
    service.queue_items(limit=1)
    service.wait_for_background(timeout=60)
    assert service.repo.get_setting("recs_meta")["model"] == MODEL_VERSION
    assert service.repo.question_order() == order
