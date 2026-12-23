from __future__ import annotations

import pytest

from filmzwilling.themes import SUGGESTIONS, THEMES, FilmText, ThemeQuery, normalize

DIE_HARD = FilmText(
    title="Stirb langsam",
    original_title="Die Hard",
    overview="John McClane will an Heiligabend seine Frau besuchen, doch Terroristen …",
    genres=["Action", "Thriller"],
    keywords=["helicopter", "christmas party", "skyscraper"],
)
GRINCH = FilmText("Der Grinch", "", "", ["Familie", "Komödie"], ["christmas", "holiday"])
JAWS = FilmText("Der weiße Hai", "Jaws", "", ["Horror"], ["shark attack", "beach"])
AMELIE = FilmText("Amélie", "", "Sie liebt es, anderen zu helfen.", ["Komödie"], ["paris"])


def hits(query: str, *films: FilmText) -> list[str]:
    parsed = ThemeQuery(query)
    return [f.title for f in films if parsed.matches(f)]


ALL = (DIE_HARD, GRINCH, JAWS, AMELIE)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Weihnachtsfilme", ["Stirb langsam", "Der Grinch"]),
        ("weihnachten", ["Stirb langsam", "Der Grinch"]),
        ("Ich suche Weihnachtsfilme", ["Stirb langsam", "Der Grinch"]),
        ("Weihnachten Komödie", ["Der Grinch"]),
        ("filme über haie", ["Der weiße Hai"]),
        ("Horrorfilme", ["Der weiße Hai"]),
        ("amelie", ["Amélie"]),
        ("Paris", ["Amélie"]),
        ("skyscraper", ["Stirb langsam"]),
        # The genre, not the word "liebt" in the plot.
        ("Liebesfilme", []),
        ("Kinderfilme", ["Der Grinch"]),
        ("Quantenphysik", []),
    ],
)
def test_queries(query: str, expected: list[str]) -> None:
    assert hits(query, *ALL) == expected


@pytest.mark.parametrize("query", ["", "  ", "Filme", "ein Film mit", "?!"])
def test_queries_without_a_theme_do_not_filter(query: str) -> None:
    assert not ThemeQuery(query)


def test_keywords_match_whole_words_only() -> None:
    warehouse = FilmText("X", keywords=["warehouse", "award", "spacecraft"])
    assert hits("Krieg", warehouse) == []
    assert hits("Weltraum", warehouse) == ["X"]
    assert hits("KI", FilmText("Kinder", keywords=["kid"])) == []
    assert hits("Aliens", FilmText("Y", keywords=["aliens"])) == ["Y"]


def test_every_label_names_exactly_its_theme() -> None:
    for theme in THEMES:
        query = ThemeQuery(theme.label)
        assert len(query.rules) == 1 and not query.terms and not query.genres, theme.label
        assert query.matches(FilmText("X", keywords=[theme.keywords[0]])), theme.label
    assert set(SUGGESTIONS) <= {t.label for t in THEMES}
    # The query words are compared with normalised text.
    for theme in THEMES:
        assert all(w == normalize(w) for w in (*theme.query, *theme.words)), theme.label
