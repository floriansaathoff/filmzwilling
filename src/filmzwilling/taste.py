"""Learned taste model: Gaussian process over films (kriging) instead of a plain twin average.

Two films are similar if MovieLens users deviate from their own mean in the same direction on both
(shrunk covariance), and if the same people watch them (co-watching). The own ratings are fitted
with that film kernel, so every rating counts according to how much it says about the target film.
The same model knows how uncertain it is, which gives the films worth asking about.
All values are on the MovieLens scale.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy import sparse

from filmzwilling.config import RecommenderConfig
from filmzwilling.movielens import ProcessedData

Floats = NDArray[np.float64]
Ints = NDArray[np.int64]

# Own ratings per dense block: bounds the memory to about n_users * _BLOCK * 8 bytes.
_BLOCK = 64
_WORKERS = 2
_GRAM_ROWS = 20_000
# Enough users to rank questions; the predictions themselves use everyone.
_SAMPLE_USERS = 40_000
_EPS = 1e-9
# Several profiles may recompute at once; one full pass at a time keeps the memory bounded.
_FULL_PASS = threading.Lock()


@dataclass(frozen=True)
class ItemKernel:
    """Prior covariance between films plus their mean deviation from the users' averages."""

    values: Floats
    bias: Floats
    cowatch: Floats


@dataclass(frozen=True)
class _Fit:
    mean: float
    alpha: Floats


def item_bias(
    matrix: sparse.csr_matrix, config: RecommenderConfig, exclude: Ints | None = None
) -> Floats:
    """Mean centered rating per film, shrunk to 0 for films with few ratings."""
    n_movies = matrix.shape[1]
    total = np.bincount(matrix.indices, weights=matrix.data, minlength=n_movies)
    count = np.bincount(matrix.indices, minlength=n_movies).astype(np.float64)
    if exclude is not None and exclude.size:
        gone = matrix[exclude]
        total -= np.bincount(gone.indices, weights=gone.data, minlength=n_movies)
        count -= np.bincount(gone.indices, minlength=n_movies)
    return np.asarray(total / (count + config.taste_bias_prior), dtype=np.float64)


def _combine(
    cov_sum: NDArray[np.floating],
    common: NDArray[np.floating],
    bias: tuple[Floats, Floats],
    root_count: tuple[Floats, Floats],
    n_users: int,
    config: RecommenderConfig,
) -> tuple[Floats, Floats]:
    """Film kernel and co-watching part from co-rating sums (rows x columns)."""
    shrinkage = config.taste_shrinkage_users + config.taste_shrinkage_share * n_users
    covariance = cov_sum / (common + shrinkage + _EPS)
    together = common / np.maximum(np.outer(*root_count), _EPS)
    values = np.asarray(
        config.taste_mean_variance
        + config.taste_bias_variance * np.outer(*bias)
        + config.taste_covariance_weight * covariance
        + config.taste_cowatch_weight * together,
        dtype=np.float64,
    )
    return values, np.asarray(together, dtype=np.float64)


def _residuals(columns: sparse.csc_matrix, bias: Floats) -> sparse.csc_matrix:
    result = columns.copy()
    result.data = result.data - np.repeat(bias, np.diff(columns.indptr)).astype(np.float32)
    return result


def _ones_like(columns: sparse.csc_matrix) -> sparse.csc_matrix:
    result = columns.copy()
    result.data = np.ones_like(result.data, dtype=np.float32)
    return result


def _select(matrix: sparse.csr_matrix, cols: Ints, exclude: Ints | None) -> sparse.csc_matrix:
    selected = sparse.csr_matrix(matrix[:, cols])
    if exclude is not None and exclude.size:
        keep = np.ones(selected.shape[0], dtype=bool)
        keep[exclude] = False
        selected = selected[keep]
    return sparse.csc_matrix(selected)


def _gram(columns: sparse.csc_matrix) -> Floats:
    """columns.T @ columns, dense per chunk of users (much faster than a sparse product)."""
    rows = sparse.csr_matrix(columns)
    total = np.zeros((columns.shape[1], columns.shape[1]), dtype=np.float64)
    for start in range(0, rows.shape[0], _GRAM_ROWS):
        chunk = rows[start : start + _GRAM_ROWS].toarray()
        total += chunk.T @ chunk
    return total


def item_kernel(
    matrix: sparse.csr_matrix,
    cols: Ints,
    config: RecommenderConfig,
    *,
    bias: Floats | None = None,
    exclude_users: Ints | None = None,
) -> ItemKernel:
    """Kernel among the given film columns."""
    all_bias = item_bias(matrix, config, exclude_users) if bias is None else bias
    own_bias = all_bias[cols]
    selected = _select(matrix, cols, exclude_users)
    residual, ones = _residuals(selected, own_bias), _ones_like(selected)
    common, cov_sum = _gram(ones), _gram(residual)
    root = np.sqrt(np.diag(common))
    values, cowatch = _combine(
        cov_sum, common, (own_bias, own_bias), (root, root), selected.shape[0], config
    )
    return ItemKernel(values=values, bias=own_bias, cowatch=cowatch)


def _spectrum(kernel: Floats) -> tuple[Floats, Floats]:
    """Eigen decomposition; shrinking makes the kernel slightly indefinite, so clip at 0."""
    values, vectors = np.linalg.eigh((kernel + kernel.T) / 2.0)
    return np.maximum(values, 0.0), vectors


def _fit(kernel: Floats, bias: Floats, ratings: Floats, noise: float) -> _Fit:
    mean = float(np.mean(ratings - bias))
    values, vectors = _spectrum(kernel)
    alpha = vectors @ ((vectors.T @ (ratings - mean - bias)) / (values + noise))
    return _Fit(mean=mean, alpha=np.asarray(alpha, dtype=np.float64))


def predict_from_kernel(
    kernel: ItemKernel, train: Ints, ratings: Floats, target: Ints, config: RecommenderConfig
) -> Floats:
    """Predict `target` from `train` (positions inside the kernel), e.g. for cross-validation."""
    fit = _fit(kernel.values[np.ix_(train, train)], kernel.bias[train], ratings, config.taste_noise)
    predicted = fit.mean + kernel.bias[target] + kernel.values[np.ix_(target, train)] @ fit.alpha
    return np.asarray(predicted, dtype=np.float64)


def _blocks(n: int) -> Iterator[slice]:
    for start in range(0, n, _BLOCK):
        yield slice(start, min(start + _BLOCK, n))


def predict_taste(
    data: ProcessedData,
    cols: Ints,
    ratings: Floats,
    config: RecommenderConfig,
    exclude_users: Ints | None = None,
) -> Floats:
    """Predicted rating for every film column from the own ratings (`cols`, `ratings`)."""
    matrix = data.matrix
    bias = item_bias(matrix, config, exclude_users)
    if cols.size == 0:
        return np.asarray(data.global_mean + bias, dtype=np.float64)
    kernel = item_kernel(matrix, cols, config, bias=bias, exclude_users=exclude_users)
    fit = _fit(kernel.values, kernel.bias, ratings, config.taste_noise)

    selected = sparse.csc_matrix(matrix[:, cols])
    n_users = matrix.shape[0]
    if exclude_users is not None and exclude_users.size:
        weight = np.ones(n_users, dtype=np.float32)
        weight[exclude_users] = 0.0
        selected.data = selected.data.copy()
        n_users -= int(np.unique(exclude_users).size)
    else:
        weight = None
    residual, ones = _residuals(selected, bias[cols]), _ones_like(selected)
    if weight is not None:
        residual.data = residual.data * weight[residual.indices]
        ones.data = ones.data * weight[ones.indices]
    centered = sparse.csr_matrix(
        ((matrix.data - bias[matrix.indices]).astype(np.float32), matrix.indices, matrix.indptr),
        shape=matrix.shape,
    )
    pattern = sparse.csr_matrix(
        (np.ones_like(matrix.data, dtype=np.float32), matrix.indices, matrix.indptr),
        shape=matrix.shape,
    )
    root_all = np.sqrt(np.bincount(matrix.indices, minlength=matrix.shape[1]).astype(np.float64))
    predicted = fit.mean + bias

    def contribution(block: slice) -> Floats:
        cov_sum = np.asarray(centered.T @ residual[:, block].toarray())
        common = np.asarray(pattern.T @ ones[:, block].toarray())
        part, _ = _combine(
            cov_sum,
            common,
            (bias, bias[cols[block]]),
            (root_all, root_all[cols[block]]),
            n_users,
            config,
        )
        return np.asarray(part @ fit.alpha[block], dtype=np.float64)

    with _FULL_PASS, ThreadPoolExecutor(_WORKERS) as executor:
        for part_sum in executor.map(contribution, _blocks(cols.size)):
            predicted += part_sum
    return np.asarray(predicted, dtype=np.float64)


def seen_probability(
    together: Floats, labelled: Ints, seen: NDArray[np.bool_], pool: Ints
) -> Floats:
    """How likely each pool film was watched, from films marked as seen or not seen.

    `together` is the co-watching kernel (cosine of the audiences) over all involved films.
    """
    target = seen.astype(np.float64)
    if target.size == 0 or np.all(target == target[0]):
        return np.ones(pool.size, dtype=np.float64)
    mean = float(target.mean())
    inner = together[np.ix_(labelled, labelled)] + np.eye(labelled.size)
    weights = np.linalg.solve(inner, target - mean)
    chance = np.clip(mean + together[np.ix_(pool, labelled)] @ weights, 0.02, 1.0)
    return np.asarray(chance, dtype=np.float64)


def informative_order(
    data: ProcessedData,
    rated: Ints,
    not_seen: Ints,
    pool: Ints,
    config: RecommenderConfig,
    *,
    greedy: int = 100,
) -> Ints:
    """Order `pool` (film columns) so that the most useful questions come first.

    Usefulness is the chance that the film was watched times how much its rating would reduce the
    uncertainty about all pool films. The first `greedy` films are picked one after the other,
    each accounting for the ones before, so near-duplicates do not follow each other.
    """
    if pool.size == 0:
        return pool
    step = max(1, data.n_users // _SAMPLE_USERS)
    sample = sparse.csr_matrix(data.matrix[::step])
    cols = np.concatenate([rated, not_seen, pool])
    built = item_kernel(sample, cols, config)
    # A proper (semidefinite) covariance keeps the step-by-step updates below stable.
    strength, directions = _spectrum(built.values)
    kernel = (directions * strength) @ directions.T

    n_labelled = rated.size + not_seen.size
    labelled = np.arange(n_labelled, dtype=np.int64)
    own = labelled[: rated.size]
    ask = np.arange(n_labelled, cols.size, dtype=np.int64)
    chance = seen_probability(built.cowatch, labelled, labelled < rated.size, ask)

    cov = kernel[np.ix_(ask, ask)]
    if rated.size:
        values, vectors = _spectrum(kernel[np.ix_(own, own)])
        projected = kernel[np.ix_(ask, own)] @ vectors
        cov = cov - (projected / (values + config.taste_noise)) @ projected.T

    def usefulness() -> Floats:
        spread = np.maximum(np.diag(cov), 0.0) + config.taste_noise
        return np.asarray(chance * (cov**2).sum(axis=1) / spread, dtype=np.float64)

    order: list[int] = []
    open_ = np.ones(pool.size, dtype=bool)
    for _ in range(min(greedy, pool.size)):
        pick = int(np.argmax(np.where(open_, usefulness(), -np.inf)))
        order.append(pick)
        open_[pick] = False
        column = cov[:, pick].copy()
        spread = max(float(column[pick]), 0.0) + config.taste_noise
        cov = cov - chance[pick] * np.outer(column, column) / spread
    rest = np.flatnonzero(open_)
    score = usefulness()[rest]
    order.extend(int(i) for i in rest[np.argsort(-score, kind="stable")])
    return pool[np.array(order, dtype=np.int64)]
