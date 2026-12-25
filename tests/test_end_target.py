"""End target: aim for end_soc at the end of the horizon, the cheapest way (DESIGN §5.1b)."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from ev_charge_planner.planner import DayInfo, Settings, plan

TZ = ZoneInfo("Europe/Copenhagen")
NORMAL = 2.0


def oct(day: int) -> date:
    return date(2026, 10, day)


def at(day: int, hour: int) -> datetime:
    return datetime(2026, 10, day, hour, tzinfo=TZ)


def prices(cheap: dict[tuple[date, int], float]) -> dict[tuple[date, int], float]:
    out = {(oct(19) + timedelta(days=i), h): NORMAL for i in range(6) for h in range(24)}
    out.update(cheap)
    return out


S = Settings(
    battery_kwh=82,
    efficiency_kwh_per_km=0.22,
    floor_weekday=30,
    floor_weekend=30,
    max_level=90,
    buffer_km=0,
    charge_kw=11,
    horizon_days=4,
    max_level_long_trip=90,
    cheap_fill_advantage_pct=0,
    end_soc=90,
)
# A cheap night late in the horizon (forecast) and normal prices elsewhere.
LATE_CHEAP = {(oct(22), h): 1.5 for h in range(1, 5)}
# A long trip on the last full day drains the battery towards the end.
DAYS = {oct(21): DayInfo(oct(21), km=250, away_hours=[(8, 18)])}


def test_ends_at_the_end_target():
    p = plan(at(19, 20), 50, DAYS, prices(LATE_CHEAP), S, known_until=oct(20))
    assert p.end_target == 90
    assert p.soc_end == pytest.approx(90, abs=0.1)
    assert p.end_unmet == 0
    assert p.unmet == 0


def test_without_the_end_target_the_battery_may_end_low():
    off = Settings(**{**S.__dict__, "end_soc": 0})
    p = plan(at(19, 20), 50, DAYS, prices(LATE_CHEAP), off, known_until=oct(20))
    assert p.end_target == 0
    assert p.soc_end < 50


def test_charges_the_end_target_in_the_cheapest_hours():
    """The energy for the end target goes to the cheap night after the trip."""
    p = plan(at(19, 20), 50, DAYS, prices(LATE_CHEAP), S, known_until=oct(20))
    late = [c for c in p.hours if c.start.date() == oct(22)]
    assert late and all(c.raw_price == 1.5 for c in late)
    # Before the trip only the trip's requirement is charged, not the end target.
    off = Settings(**{**S.__dict__, "end_soc": 0})
    before = plan(at(19, 20), 50, DAYS, prices(LATE_CHEAP), off, known_until=oct(20))
    assert {r.day: r.soc_departure for r in p.rows}[oct(21)] == pytest.approx(
        {r.day: r.soc_departure for r in before.rows}[oct(21)], abs=0.1
    )


def test_cheap_known_hours_now_take_the_end_target():
    """When the cheapest hours are known ones, the end target is handed over now."""
    cheap_now = {(oct(20), h): 1.0 for h in range(1, 5)}
    p = plan(at(19, 20), 50, {}, prices(cheap_now), S, known_until=oct(20))
    assert p.soc_end == pytest.approx(90, abs=0.1)
    assert p.target_soc == 90
    assert all(c.start.date() == oct(20) and c.known for c in p.hours)


def test_end_target_is_adjustable():
    s80 = Settings(**{**S.__dict__, "end_soc": 80})
    p = plan(at(19, 20), 50, DAYS, prices(LATE_CHEAP), s80, known_until=oct(20))
    assert p.end_target == 80
    assert p.soc_end == pytest.approx(80, abs=0.1)


def test_end_target_never_above_the_max_level():
    s = Settings(**{**S.__dict__, "end_soc": 100, "max_level": 85})
    p = plan(at(19, 20), 50, {}, prices(LATE_CHEAP), s, known_until=oct(20))
    assert p.end_target == 85
    assert p.soc_end == pytest.approx(85, abs=0.1)
    assert p.end_unmet == 0


def test_end_target_that_cannot_be_reached_is_not_an_unmet_requirement():
    """Away for the rest of the horizon: the end target is reported apart from unmet."""
    away = {oct(19) + timedelta(days=i): DayInfo(oct(19) + timedelta(days=i), away_hours=[(0, 24)]) for i in range(1, 6)}
    p = plan(at(19, 23), 50, away, prices({}), S, known_until=oct(20))
    assert p.end_unmet > 0
    assert p.unmet == 0
