"""Links to a film's page at the streaming provider (Streaming Availability API).

TMDB knows who streams a film but has no deep links. With a key from
https://developers.movieofthenight.com/ this client looks up the film page when it is needed;
without one (or without a match) the service falls back to TMDB's overview of providers.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx

from filmzwilling.tmdb import REGION, Cache

log = logging.getLogger(__name__)

BASE_URL = "https://api.movieofthenight.com/v4"
LINK_TTL = timedelta(days=14)
# The browser tab stays blank while we look the link up.
TIMEOUT = 6.0
TMDB_WATCH_URL = "https://www.themoviedb.org/movie/{}/watch?locale=" + REGION

# TMDB offer category -> option types of the API, best first.
_TYPES = {
    "flatrate": ("subscription", "addon", "free"),
    "free": ("free", "subscription"),
    "ads": ("free", "subscription"),
    "rent": ("rent", "buy"),
    "buy": ("buy", "rent"),
}
_CHANNEL = re.compile(r"^(?P<addon>.+?)\s+(?P<host>amazon|apple tv)\s+channel$", re.IGNORECASE)


@dataclass(frozen=True)
class WatchLink:
    service: str
    type: str
    url: str
    addon: str | None = None


def tmdb_watch_url(tmdb_id: int, payload: dict[str, Any] | None = None) -> str:
    """TMDB's page with all German providers (each links to the film), from watch/providers."""
    link = (((payload or {}).get("results") or {}).get(REGION) or {}).get("link")
    if isinstance(link, str) and link.startswith("https://www.themoviedb.org/"):
        return link
    return TMDB_WATCH_URL.format(tmdb_id)


def parse_links(payload: dict[str, Any], region: str = REGION) -> list[WatchLink]:
    """Parse the answer of /shows/{id}; only https links are kept."""
    links: list[WatchLink] = []
    for option in (payload.get("streamingOptions") or {}).get(region.lower()) or []:
        url = str(option.get("link") or "")
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.netloc:
            continue
        links.append(
            WatchLink(
                service=str((option.get("service") or {}).get("name") or ""),
                type=str(option.get("type") or ""),
                url=url,
                addon=(option.get("addon") or {}).get("name") or None,
            )
        )
    return links


def _norm(name: str) -> str:
    text = re.sub(r"[^a-z0-9]", "", name.lower().replace("+", "plus"))
    text = text.removeprefix("amazon")
    return "primevideo" if text == "video" else text


def _same_service(a: str, b: str) -> bool:
    """ "netflixstandardwithads" and "netflix", "ard" and "ardmediathek"."""
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


def pick_link(links: list[WatchLink], provider_name: str, category: str) -> str | None:
    """The link that belongs to a TMDB provider ("Netflix Standard with Ads" -> Netflix).

    Channels booked through Amazon or Apple only match the same add-on, never the plain service.
    """
    channel = _CHANNEL.match(provider_name.strip())
    if channel:
        host = "primevideo" if channel["host"].lower() == "amazon" else "appletv"
        addon = _norm(channel["addon"])
        found = [
            x for x in links if _norm(x.service) == host and x.addon and _norm(x.addon) == addon
        ]
    else:
        name = _norm(provider_name)
        found = [x for x in links if not x.addon and _same_service(name, _norm(x.service))]
    for kind in _TYPES.get(category, ()):
        for link in found:
            if link.type == kind:
                return link.url
    return found[0].url if found else None


async def fetch_links(
    tmdb_id: int,
    api_key: str,
    cache: Cache,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[WatchLink]:
    """Links for one film, cached for two weeks (the free plan has 1000 requests a month).

    Problems (quota used up, wrong key, no network) are logged and give an empty list.
    """
    key = f"watchlinks:{tmdb_id}"
    hit = cache.cache_get(key)
    if hit is not None and datetime.now(UTC) - hit[1] < LINK_TTL:
        return [WatchLink(**x) for x in hit[0]]
    try:
        async with httpx.AsyncClient(transport=transport, timeout=TIMEOUT) as client:
            response = await client.get(
                f"{BASE_URL}/shows/movie/{tmdb_id}",
                params={"country": REGION.lower()},
                headers={"X-API-Key": api_key, "Accept": "application/json"},
            )
        if response.status_code == 404:
            links: list[WatchLink] = []
        else:
            response.raise_for_status()
            links = parse_links(response.json())
    except (httpx.HTTPError, ValueError) as error:
        log.warning("Streaming links for %s failed: %s", tmdb_id, error)
        return []
    cache.cache_put(key, [asdict(x) for x in links])
    return links
