"""HERE / Waze routing adapter."""

import asyncio

import pytest

from ev_charge_planner.adapters.calendar import Leg
from ev_charge_planner.adapters.routing import (
    HERE_GEOCODE_URL,
    HERE_ROUTE_URL,
    HereError,
    HereRouter,
    as_coordinate,
    parse_here_geocode,
    parse_here_route,
    parse_waze_response,
    provider_order,
)


def test_provider_order():
    assert provider_order("auto", True, True) == ["here", "waze"]
    assert provider_order("auto", False, True) == ["waze"]
    assert provider_order("auto", True, False) == ["here"]
    assert provider_order(None, True, True) == ["here", "waze"]
    assert provider_order("here", True, True) == ["here"]
    assert provider_order("here", False, True) == []
    assert provider_order("waze", True, True) == ["waze"]
    assert provider_order("waze", True, False) == []


def test_as_coordinate():
    assert as_coordinate("55.78, 12.35") == "55.78,12.35"
    assert as_coordinate("-33.9,151.2") == "-33.9,151.2"
    assert as_coordinate("Telegade 2, 2630 Høje Taastrup") is None
    assert as_coordinate("95,12") is None
    assert as_coordinate("") is None


def test_parse_here_geocode():
    assert parse_here_geocode({"items": [{"position": {"lat": 55.65, "lng": 12.27}}]}) == "55.65,12.27"
    assert parse_here_geocode({"items": []}) is None
    assert parse_here_geocode(None) is None
    assert parse_here_geocode({"items": [{"title": "no position"}]}) is None


def test_parse_here_route_sums_sections():
    data = {
        "routes": [
            {"sections": [{"summary": {"length": 12000, "duration": 900}}, {"summary": {"length": 3400, "duration": 300}}]},
            {"sections": [{"summary": {"length": 1, "duration": 1}}]},
        ]
    }
    assert parse_here_route(data) == Leg(km=15.4, minutes=20.0)


@pytest.mark.parametrize("data", [None, {}, {"routes": []}, {"routes": [{"sections": []}]}, {"routes": [{"sections": [{"summary": {}}]}]}])
def test_parse_here_route_unusable(data):
    assert parse_here_route(data) is None


def test_parse_waze_response_fastest():
    data = {"routes": [{"duration": 40, "distance": 30}, {"duration": 35, "distance": 38}, {"duration": None, "distance": 1}]}
    assert parse_waze_response(data) == Leg(km=38.0, minutes=35.0)
    assert parse_waze_response({"routes": []}) is None


class _Resp:
    def __init__(self, status, data):
        self.status = status
        self._data = data

    async def json(self):
        return self._data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    """Fake aiohttp session answering HERE geocode and route requests."""

    def __init__(self, status=200):
        self.calls = []
        self.status = status

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        if url == HERE_GEOCODE_URL:
            return _Resp(self.status, {"items": [{"position": {"lat": 55.65, "lng": 12.27}}]})
        assert url == HERE_ROUTE_URL
        return _Resp(self.status, {"routes": [{"sections": [{"summary": {"length": 22100, "duration": 1500}}]}]})


def test_here_router_geocodes_once_and_routes():
    session = _Session()
    router = HereRouter(session, "KEY")

    async def run():
        first = await router.leg("55.78,12.35", "Telegade 2, 2630 Høje Taastrup")
        second = await router.leg("Telegade 2, 2630 Høje Taastrup", "55.78,12.35")
        return first, second

    first, second = asyncio.run(run())
    assert first == Leg(km=22.1, minutes=25.0)
    assert second == Leg(km=22.1, minutes=25.0)
    geocodes = [c for c in session.calls if c[0] == HERE_GEOCODE_URL]
    routes = [c for c in session.calls if c[0] == HERE_ROUTE_URL]
    assert len(geocodes) == 1  # cached per location text
    assert len(routes) == 2
    assert routes[0][1]["origin"] == "55.78,12.35"
    assert routes[0][1]["destination"] == "55.65,12.27"
    assert all(c[1]["apiKey"] == "KEY" for c in session.calls)


def test_here_router_http_error():
    router = HereRouter(_Session(status=401), "BAD")
    with pytest.raises(HereError):
        asyncio.run(router.leg("55.78,12.35", "Somewhere"))
