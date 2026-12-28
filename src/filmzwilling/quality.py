"""How good the own ratings are as a basis for predictions (traffic-light bar when rating).

A rule of thumb, not a measured error: the number of ratings counts most; notes that are all alike
or come from few genres say less about the taste and lower the result.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

import numpy as np

LOW, MEDIUM, HIGH = "low", "medium", "high"
MEDIUM_FROM = 33
HIGH_FROM = 67

# Number of ratings -> share of the full score (linear in between).
AMOUNT_COUNTS = (0.0, 30.0, 150.0, 300.0)
AMOUNT_SHARES = (0.0, 0.4, 0.8, 1.0)
FULL_SPREAD = 2.0  # standard deviation of the notes (0 to 10)
FULL_GENRES = 8
RATINGS_PER_GENRE = 5
LABELS = {LOW: "noch dünn", MEDIUM: "brauchbar", HIGH: "stark"}


def _hint(count: int, spread: float, breadth: float, factor: float, score: int, needed: int) -> str:
    if count < needed:
        missing = needed - count
        films = "1 Bewertung" if missing == 1 else f"{missing} Bewertungen"
        return f"Noch {films} bis zu den ersten Empfehlungen"
    if spread < 0.6:
        return "Bewerte auch Filme, die du schlecht fandest"
    if breadth < 0.6:
        return "Filme aus anderen Genres helfen jetzt am meisten"
    if score < HIGH_FROM:
        share = min(1.0, HIGH_FROM / 100 / factor)
        target = int(np.ceil(np.interp(share, AMOUNT_SHARES, AMOUNT_COUNTS)))
        return f"Noch etwa {max(1, target - count)} Bewertungen bis Grün"
    if score < 100:
        return "Jede weitere Bewertung macht die Prognosen etwas genauer"
    return "Mehr brauchst du nicht, alles Weitere ist Feinschliff"


def rating_quality(rated: Sequence[tuple[int, Sequence[str]]], min_ratings: int) -> dict[str, Any]:
    """Score 0 to 100, level, label and the most useful next step for (note, genres) pairs."""
    count = len(rated)
    spread = min(1.0, float(np.std([n for n, _ in rated])) / FULL_SPREAD) if count else 0.0
    per_genre = Counter(g for _, genres in rated for g in set(genres))
    covered = sum(1 for n in per_genre.values() if n >= RATINGS_PER_GENRE)
    breadth = min(1.0, covered / FULL_GENRES)
    factor = 0.6 + 0.2 * spread + 0.2 * breadth
    score = round(100 * float(np.interp(count, AMOUNT_COUNTS, AMOUNT_SHARES)) * factor)
    if count < min_ratings:
        score = min(score, MEDIUM_FROM - 1)  # no recommendations yet, so never yellow
    level = HIGH if score >= HIGH_FROM else MEDIUM if score >= MEDIUM_FROM else LOW
    return {
        "score": score,
        "level": level,
        "label": LABELS[level],
        "hint": _hint(count, spread, breadth, factor, score, min_ratings),
    }
