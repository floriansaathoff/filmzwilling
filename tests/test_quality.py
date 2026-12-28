from __future__ import annotations

from filmzwilling.quality import HIGH, LOW, MEDIUM, rating_quality

GENRES = ["Drama", "Komödie", "Action", "Horror", "Thriller", "Krimi", "Western", "Musik"]


def varied(n: int) -> list[tuple[int, list[str]]]:
    return [((i * 7) % 11, [GENRES[i % 8]]) for i in range(n)]


def test_empty_is_red() -> None:
    q = rating_quality([], 30)
    assert (q["score"], q["level"]) == (0, LOW)
    assert q["hint"] == "Noch 30 Bewertungen bis zu den ersten Empfehlungen"


def test_red_until_the_first_recommendations() -> None:
    q = rating_quality(varied(29), 30)
    assert q["level"] == LOW
    assert q["hint"] == "Noch 1 Bewertung bis zu den ersten Empfehlungen"


def test_grows_with_the_number_of_ratings() -> None:
    scores = [rating_quality(varied(n), 30)["score"] for n in (0, 10, 40, 100, 200, 300, 900)]
    assert scores == sorted(scores)
    assert scores[-1] == 100
    assert rating_quality(varied(60), 30)["level"] == MEDIUM
    assert rating_quality(varied(200), 30)["level"] == HIGH


def test_hint_names_the_number_that_turns_the_bar_green() -> None:
    q = rating_quality(varied(60), 30)
    missing = int(q["hint"].split()[2])
    assert rating_quality(varied(60 + missing), 30)["level"] == HIGH
    assert rating_quality(varied(60 + missing - 3), 30)["level"] == MEDIUM


def test_similar_notes_and_few_genres_lower_the_score() -> None:
    best = rating_quality(varied(150), 30)["score"]
    same = rating_quality([(8, g) for _, g in varied(150)], 30)
    narrow = rating_quality([(n, ["Drama"]) for n, _ in varied(150)], 30)
    assert same["score"] < best and "schlecht fandest" in same["hint"]
    assert narrow["score"] < best and "anderen Genres" in narrow["hint"]
