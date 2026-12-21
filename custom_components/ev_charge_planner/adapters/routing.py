"""Road distance and driving time for calendar legs (no Home Assistant imports).

Two providers:

* **HERE** – Geocoding & Search v1 turns a location text into coordinates
  (cached per text), Routing v8 gives the road distance and driving time.
  The API key comes from the HERE Travel Time integration's config entry, so
  it is never stored in this integration or in YAML.
* **Waze** – Home Assistant's ``waze_travel_time.get_travel_times`` action
  (no API key), handled in the coordinator.

``provider_order`` decides which providers a leg tries, in order: with
``auto`` HERE first when a key is available, Waze as fallback.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .calendar import Leg

ROUTING_AUTO = "auto"
ROUTING_HERE = "here"
ROUTING_WAZE = "waze"
ROUTING_PROVIDERS = [ROUTING_AUTO, ROUTING_HERE, ROUTING_WAZE]

HERE_GEOCODE_URL = "https://geocode.search.hereapi.com/v1/geocode"
HERE_ROUTE_URL = "https://router.hereapi.com/v8/routes"
HERE_TIMEOUT_SECONDS = 20

_COORD = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")


def provider_order(setting: str | None, here_key: bool, waze_available: bool) -> list[str]:
    """Providers to try for a leg, in order."""
    setting = setting or ROUTING_AUTO
    if setting == ROUTING_HERE:
        return [ROUTING_HERE] if here_key else []
    if setting == ROUTING_WAZE:
        return [ROUTING_WAZE] if waze_available else []
    order = []
    if here_key:
        order.append(ROUTING_HERE)
    if waze_available:
        order.append(ROUTING_WAZE)
    return order


def as_coordinate(text: str) -> str | None:
    """'lat,lng' when the text already is a coordinate pair, else None."""
    m = _COORD.match(text or "")
    if not m:
        return None
    lat, lng = float(m.group(1)), float(m.group(2))
    if -90 <= lat <= 90 and -180 <= lng <= 180:
        return f"{lat},{lng}"
    return None


def parse_here_geocode(data: Mapping[str, Any] | None) -> str | None:
    """First hit of a HERE geocode response as 'lat,lng'."""
    items = (data or {}).get("items") or []
    if not items:
        return None
    pos = items[0].get("position") or {}
    try:
        return f"{float(pos['lat'])},{float(pos['lng'])}"
    except (KeyError, TypeError, ValueError):
        return None


def parse_here_route(data: Mapping[str, Any] | None) -> Leg | None:
    """Road distance (km) and driving time (min) of the first HERE route.

    Sums the sections' summary ``length`` (m) and ``duration`` (s).
    """
    routes = (data or {}).get("routes") or []
    if not routes:
        return None
    metres = seconds = 0.0
    sections = routes[0].get("sections") or []
    if not sections:
        return None
    for sec in sections:
        summary = sec.get("summary") or {}
        try:
            metres += float(summary["length"])
            seconds += float(summary["duration"])
        except (KeyError, TypeError, ValueError):
            return None
    return Leg(km=round(metres / 1000, 1), minutes=round(seconds / 60, 1))


def parse_waze_response(data: Mapping[str, Any] | None) -> Leg | None:
    """Fastest route of a ``waze_travel_time.get_travel_times`` response."""
    routes = [r for r in (data or {}).get("routes", []) if r.get("duration") is not None and r.get("distance") is not None]
    if not routes:
        return None
    best = min(routes, key=lambda r: float(r["duration"]))
    return Leg(km=float(best["distance"]), minutes=float(best["duration"]))


class HereRouter:
    """HERE geocoding and routing over an aiohttp session.

    Geocoded locations are cached for the lifetime of the router (a location
    text does not move); failed look-ups are not cached so they are retried.
    The API key is only sent to HERE and never logged.
    """

    def __init__(self, session: Any, api_key: str) -> None:
        self._session = session
        self._key = api_key
        self._geo: dict[str, str] = {}

    async def _get(self, url: str, params: dict[str, str]) -> Mapping[str, Any] | None:
        try:
            import aiohttp  # noqa: PLC0415 – only needed when HERE is used

            timeout = aiohttp.ClientTimeout(total=HERE_TIMEOUT_SECONDS)
        except ImportError:  # tests without aiohttp
            timeout = None
        async with self._session.get(url, params={**params, "apiKey": self._key}, timeout=timeout) as resp:
            if resp.status != 200:
                raise HereError(f"HERE answered HTTP {resp.status}")
            return await resp.json()

    async def position(self, place: str) -> str | None:
        """'lat,lng' of a coordinate pair or a location text."""
        if (coord := as_coordinate(place)) is not None:
            return coord
        if place in self._geo:
            return self._geo[place]
        pos = parse_here_geocode(await self._get(HERE_GEOCODE_URL, {"q": place, "limit": "1"}))
        if pos is not None:
            self._geo[place] = pos
        return pos

    async def leg(self, origin: str, destination: str) -> Leg | None:
        """Road distance and driving time from origin to destination."""
        a = await self.position(origin)
        b = await self.position(destination)
        if a is None or b is None:
            return None
        return parse_here_route(
            await self._get(HERE_ROUTE_URL, {"transportMode": "car", "origin": a, "destination": b, "return": "summary"})
        )


class HereError(Exception):
    """HERE did not answer with a usable response."""
