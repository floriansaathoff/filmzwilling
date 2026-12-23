"""Rough theme search ("Weihnachtsfilme", "Heist", "Zeitreise Komödie") without network access.

TMDB keywords are English, so well-known German themes are translated with THEMES. Every other
word is looked up directly in title, German plot, genres and keywords.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

MAX_QUERY = 200


@dataclass(frozen=True)
class Theme:
    label: str
    # Word starts (normalised) that name the theme in a query: "weihnacht" -> "Weihnachtsfilme".
    query: tuple[str, ...]
    # TMDB keywords or whole words in them; a plural s is accepted.
    keywords: tuple[str, ...]
    # Word starts in the German title or plot that are clear enough on their own.
    words: tuple[str, ...] = ()
    genres: tuple[str, ...] = ()


THEMES: tuple[Theme, ...] = (
    Theme(
        "Weihnachten",
        ("weihnacht", "xmas", "christmas", "advent"),
        ("christmas", "christmas eve", "santa claus", "holiday season"),
        ("weihnacht", "heiligabend", "christmas"),
    ),
    Theme("Halloween", ("halloween",), ("halloween",), ("halloween",)),
    Theme(
        "Heist",
        ("heist", "raubzug", "bankraub", "bankuberfall", "coup"),
        ("heist", "bank robbery", "bank heist", "robbery", "art theft", "jewel heist"),
        ("bankraub", "bankuberfall", "raububerfall"),
    ),
    Theme(
        "Zeitreise",
        ("zeitreis", "zeitschleif", "time travel", "time loop"),
        ("time travel", "time loop", "time machine", "time paradox"),
        ("zeitreis", "zeitschleif", "zeitmaschin"),
    ),
    Theme(
        "Weltraum",
        ("weltraum", "weltall", "raumschiff", "raumfahrt", "space", "astronaut"),
        ("space", "outer space", "spacecraft", "spaceship", "space travel", "astronaut"),
        ("weltraum", "weltall", "raumschiff", "raumstation", "astronaut"),
    ),
    Theme("Aliens", ("alien", "ausserirdisch"), ("alien",), ("alien", "ausserirdisch")),
    Theme(
        "Roboter und KI",
        ("roboter", "ki", "kunstliche intelligenz", "android", "cyborg", "robot"),
        ("robot", "artificial intelligence", "android", "cyborg"),
        ("roboter", "kunstliche intelligenz", "kunstlichen intelligenz", "androide", "cyborg"),
    ),
    Theme(
        "Superhelden",
        ("superheld", "marvel", "superhero"),
        ("superhero", "marvel cinematic universe", "dc universe", "super power"),
        ("superheld",),
    ),
    Theme("Zombies", ("zombie", "untot"), ("zombie", "undead"), ("zombie", "untote")),
    Theme("Vampire", ("vampir",), ("vampire", "dracula"), ("vampir", "dracula")),
    Theme(
        "Geister",
        ("geister", "spuk", "ghost", "haunted"),
        ("ghost", "haunted house", "haunting", "poltergeist"),
        ("spuk", "poltergeist", "geisterhaus"),
    ),
    Theme(
        "Serienkiller",
        ("serienkiller", "serienmord", "serial killer"),
        ("serial killer",),
        ("serienkiller", "serienmord"),
    ),
    Theme(
        "Mafia",
        ("mafia", "gangster", "mob"),
        ("mafia", "gangster", "mobster", "organized crime", "mafia boss"),
        ("mafia", "gangster"),
    ),
    Theme(
        "Spionage",
        ("spion", "agent", "geheimdienst", "geheimagent", "spy"),
        ("spy", "espionage", "secret agent", "cia", "mi6", "double agent"),
        ("spion", "geheimagent", "geheimdienst"),
    ),
    Theme(
        "Krieg",
        ("krieg", "weltkrieg", "vietnam"),
        ("war", "world war i", "world war ii", "vietnam war", "soldier"),
        ("weltkrieg", "vietnamkrieg"),
        ("Kriegsfilm",),
    ),
    Theme(
        "Dystopie",
        ("dystop", "endzeit", "apokalyp", "postapokalyp"),
        ("dystopia", "post-apocalyptic future", "apocalypse", "post-apocalyptic"),
        ("dystop", "apokalyp", "postapokalyp"),
    ),
    Theme(
        "Katastrophe",
        ("katastroph", "disaster"),
        ("disaster", "natural disaster", "disaster film", "tsunami", "earthquake", "asteroid"),
        ("naturkatastroph", "erdbeben", "tsunami", "asteroid"),
    ),
    Theme(
        "Wahre Geschichte",
        (
            "wahre geschicht",
            "wahren geschicht",
            "wahre begebenheit",
            "wahren begebenheit",
            "biografi",
            "biopic",
            "true story",
        ),
        ("based on true story", "based on a true story", "biography", "historical figure"),
        (
            "wahre geschicht",
            "wahren geschicht",
            "wahren begebenheit",
            "wahre begebenheit",
            "wahren ereignis",
        ),
    ),
    Theme(
        "Roadtrip",
        ("roadtrip", "road trip", "roadmovie", "road movie"),
        ("road trip", "road movie"),
        ("roadtrip", "roadmovie"),
    ),
    Theme(
        "Schule und Jugend",
        ("schule", "highschool", "high school", "coming of age", "erwachsenwerden", "teenager"),
        ("high school", "coming of age", "teenager", "boarding school"),
        ("highschool", "high school", "internat"),
    ),
    Theme(
        "Sport",
        ("sport", "boxen", "fussball", "football", "basketball", "baseball"),
        (
            "sports",
            "sport",
            "boxing",
            "boxer",
            "football",
            "american football",
            "basketball",
            "baseball",
            "soccer",
            "ice hockey",
            "wrestling",
        ),
        ("boxer", "fussball", "basketball", "baseball", "footballspiel"),
    ),
    Theme(
        "Musik",
        ("musik", "band", "musical", "music"),
        ("music", "musician", "musical", "rock band", "singer", "rock star", "concert"),
        ("musiker", "sangerin", "rockband", "rockstar"),
        ("Musik",),
    ),
    Theme(
        "Kochen",
        ("kochen", "koch", "essen", "kuche", "restaurant", "cooking"),
        ("cooking", "chef", "restaurant", "gastronomy"),
        ("kochin", "sternekoch", "chefkoch", "restaurant"),
    ),
    Theme(
        "Tiere",
        ("tier", "hund", "katze", "pferd", "animal"),
        ("animal", "dog", "cat", "horse", "human animal relationship", "talking animal"),
        ("hund ", "hunde ", "hundin", "katze", "pferd", "tiere "),
    ),
    Theme("Haie", ("hai", "shark"), ("shark", "shark attack"), ("haie", "haiangriff")),
    Theme(
        "Kinder und Familie",
        ("kinder", "familie"),
        ("children's movie", "family film"),
        genres=("Familie",),
    ),
    Theme(
        "Science Fiction",
        ("science fiction", "scifi", "sci fi", "sci-fi"),
        ("science fiction",),
        (),
        ("Science Fiction",),
    ),
    Theme(
        "Dinosaurier",
        ("dino",),
        ("dinosaur", "tyrannosaurus rex", "velociraptor"),
        ("dinosaurier",),
    ),
    Theme(
        "Piraten",
        ("pirat",),
        ("pirate", "pirate ship", "swashbuckler"),
        ("pirat",),
    ),
    Theme(
        "Magie",
        ("magie", "magisch", "zauber", "hexe", "magic"),
        ("magic", "wizard", "witch", "sorcerer", "witchcraft"),
        ("magie", "zauberer", "zauberin", "hexe", "zauberschul"),
    ),
    Theme(
        "Gericht",
        ("gericht", "anwalt", "justiz", "courtroom"),
        ("courtroom", "lawyer", "trial", "courtroom drama", "attorney"),
        ("anwalt", "gerichtsverhandlung", "gerichtssaal"),
    ),
    Theme(
        "Gefängnis",
        ("gefangnis", "knast", "ausbruch", "prison"),
        ("prison", "prison escape", "jail", "prisoner"),
        ("gefangnis", "knast", "haftling"),
    ),
    Theme(
        "Rache",
        ("rache", "racher", "vergeltung", "revenge"),
        ("revenge", "vengeance"),
        ("rache", "racht "),
    ),
    Theme(
        "Unerwartetes Ende",
        ("twist", "unerwartetes ende", "uberraschendes ende", "mindfuck"),
        ("twist ending", "plot twist", "surprise ending", "mindfuck", "twist"),
    ),
)

# Chips on the page: the themes someone is most likely to ask for.
SUGGESTIONS = (
    "Weihnachten",
    "Heist",
    "Zeitreise",
    "Weltraum",
    "Superhelden",
    "Wahre Geschichte",
    "Serienkiller",
    "Mafia",
    "Spionage",
    "Dystopie",
    "Roadtrip",
    "Unerwartetes Ende",
    "Zombies",
    "Halloween",
)

# German TMDB genres (normalised) that a word of the query can name.
GENRES = [
    "action",
    "abenteuer",
    "animation",
    "komodie",
    "krimi",
    "dokumentarfilm",
    "drama",
    "fantasy",
    "historie",
    "horror",
    "mystery",
    "liebesfilm",
    "thriller",
    "western",
]

_STOPWORDS = frozenset(
    [
        "film",
        "filme",
        "filmen",
        "movie",
        "movies",
        "kino",
        "etwas",
        "was",
        "mit",
        "uber",
        "von",
        "vom",
        "zum",
        "zur",
        "und",
        "oder",
        "im",
        "in",
        "am",
        "an",
        "auf",
        "fur",
        "der",
        "die",
        "das",
        "den",
        "dem",
        "des",
        "ein",
        "eine",
        "einen",
        "einem",
        "einer",
        "ich",
        "suche",
        "will",
        "wo",
        "es",
        "um",
        "geht",
        "nach",
        "the",
        "a",
        "of",
        "about",
        "with",
        "thema",
    ]
)
SHORT_END = r"(?:e|en|er|es|n|s)?(?:film\w*)?(?!\w)"
_FILM_SUFFIX = re.compile(r"(?<=\w{3})s?(?:filmen|filme|films|film|movies|movie)$")
_ENDING = re.compile(r"(?<=\w{3})(?:en|er|es|e|n|s)$")


@dataclass(frozen=True)
class FilmText:
    """What the theme search knows about one film."""

    title: str = ""
    original_title: str = ""
    overview: str = ""
    genres: Sequence[str] = ()
    keywords: Sequence[str] = ()


def normalize(text: str) -> str:
    """Lower case without accents ("Zaubersprüche" -> "zauberspruche", "ß" -> "ss")."""
    plain = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in plain if not unicodedata.combining(c))


def _alternatives(words: Iterable[str]) -> str:
    return "|".join(re.escape(normalize(w)) for w in sorted(words, key=len, reverse=True))


def _starts(words: Iterable[str]) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w)(?:{_alternatives(words)})")


@dataclass(frozen=True)
class _ThemeRule:
    query: re.Pattern[str]
    keywords: re.Pattern[str]
    words: re.Pattern[str] | None
    genres: frozenset[str]

    def matches(self, prose: str, genres: Sequence[str], keywords: str) -> bool:
        return (
            self.keywords.search(keywords) is not None
            or (self.words is not None and self.words.search(prose) is not None)
            or any(g in self.genres for g in genres)
        )


def _query_pattern(words: Iterable[str]) -> re.Pattern[str]:
    # Short names ("ki", "hund") only as whole words or "Hundefilme", others as word starts.
    parts = [re.escape(w) + (SHORT_END if len(w) <= 4 else r"\w*") for w in words]
    parts.sort(key=len, reverse=True)
    return re.compile(rf"(?<!\w)(?:{'|'.join(parts)})")


_RULES = tuple(
    _ThemeRule(
        query=_query_pattern(t.query),
        keywords=re.compile(rf"(?<!\w)(?:{_alternatives(t.keywords)})s?(?!\w)"),
        words=_starts(t.words) if t.words else None,
        genres=frozenset(normalize(g) for g in t.genres),
    )
    for t in THEMES
)
_LABELS = {normalize(t.label): i for i, t in enumerate(THEMES)}


class ThemeQuery:
    """A parsed query; every part has to match (theme and genre can be combined)."""

    def __init__(self, text: str) -> None:
        rest = normalize(text[:MAX_QUERY]).strip()
        self.rules: list[_ThemeRule] = []
        if rest in _LABELS:
            self.rules.append(_RULES[_LABELS[rest]])
            rest = ""
        for rule in _RULES:
            found, count = rule.query.subn(" ", rest)
            if count:
                self.rules.append(rule)
                rest = found
        self.genres: list[str] = []
        self.terms: list[re.Pattern[str]] = []
        for word in re.findall(r"\w+", rest):
            if word in _STOPWORDS:
                continue
            stem = _ENDING.sub("", _FILM_SUFFIX.sub("", word))
            if len(stem) >= 4 and any(g.startswith(stem) for g in GENRES):
                # "Liebesfilme" means the genre, not every plot with the word "liebt".
                self.genres.append(stem)
                continue
            end = SHORT_END if len(stem) <= 4 else ""
            self.terms.append(re.compile(rf"(?<!\w){re.escape(stem)}{end}"))

    def __bool__(self) -> bool:
        return bool(self.rules or self.genres or self.terms)

    def matches(self, film: FilmText) -> bool:
        prose = normalize(f"{film.title}\n{film.original_title}\n{film.overview}")
        genres = [normalize(g) for g in film.genres]
        keywords = "\n".join(normalize(k) for k in film.keywords)
        if not all(rule.matches(prose, genres, keywords) for rule in self.rules):
            return False
        if not all(any(g.startswith(stem) for g in genres) for stem in self.genres):
            return False
        everything = "\n".join((prose, *genres, keywords))
        return all(term.search(everything) for term in self.terms)
