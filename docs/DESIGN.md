# EV Charge Planner – design

Status: draft v0.1 (design + skeleton). The algorithm described here is a
port of a planner that has been running as Jinja templates in a private Home
Assistant installation (Polestar 2 + go-e charger + EV Smart Charging,
Danish spot prices). This document is the reference for the Python port.

## 1. Goal

Charge an EV as cheaply as possible while guaranteeing that the car has
enough energy for the trips that are planned in the calendar – plus a
safety buffer – without the user having to think about it.

The planner answers one question every time something changes:

> *In which hours should the car charge, and how much, to have enough for
> every planned trip at the lowest price?*

It does that by looking up to 7 days ahead, **hour by hour**, at (a)
electricity prices and (b) planned driving. There are no fixed night or day
windows: prices vary from hour to hour, so every hour the car is at home is a
candidate.

Non-goals:

* Controlling the charger directly. The planner publishes a target SoC and a
  "charge until" time; an existing integration (EV Smart Charging, the
  charger's own integration, an automation) picks the exact quarters/hours
  and does the switching.
* Dashboards. The full plan is published as entity attributes; users build
  their own cards. An example Markdown card is provided in `docs/`.

## 2. Concepts

| Term | Meaning |
|---|---|
| **Hour slot** | One hour from now over the horizon, with its price (all-in incl. tariffs/VAT, whatever the price sensor reports) and its **capacity**: `charge_kw ÷ battery_kwh × 100` % if the car is home and the hour has a price, else 0. The current hour only counts its remaining minutes. |
| **Away hours** | Per date: hour intervals when the car is away from home (derived from the calendar incl. travel time). |
| **Away overnight** | The car is away the night *after* date *d* (e.g. hotel): from its departure until `default_departure_hour` the next day (or that day's away hours). The departure before it requires `max_level`. |
| **Departure** | The first time the car leaves on date *d*: its first away hour, else `default_departure_hour` (08). The date's consumption is drawn here. After an away night the car does not depart from home, so that date has no requirement. |
| **Requirement** | SoC needed at a departure: `max(floor, consumption + buffer% if consumption > 0, max_level if away the following night)`, capped at `max(max_level, floor)` – for a long trip at `max(max_level_long_trip, max_level, floor)` instead. |
| **Floor** | Minimum SoC at departure: `floor_weekday` or `floor_weekend` (weekend = Sat/Sun or a public holiday). |
| **Buffer** | Range that must remain *after* the planned trips: `buffer_km` (default 100 km) converted to %. |
| **Max level** | Upper cap for normal charging (default 90 %). A long trip may go up to the high cap; beyond that it may not keep the full buffer – this is accepted. |
| **End target** | `end_soc` (default 90 %, at most the max level): the SoC aimed for at the end of the horizon, charged in the cheapest hours (§5.1b). |
| **Long trip** | A departure whose consumption is at least `long_trip_km` (default 100 km). |
| **High cap** | `max_level_long_trip` (default 100 %): the cap in the home stay right before a long trip – when the trip needs more than the max level, or when charging there is much cheaper (§5.1). |
| **Consumption** | `km × efficiency_kwh_per_km ÷ battery_kwh × 100` (% of battery). |
| **Forecast accuracy** | Per date that only has forecast prices: `1 − MAE ÷ mean known price`, where MAE is the forecast's mean absolute error for that lead day (see §5.0). Known prices have accuracy 1. |
| **Safety margin** | Added to a forecast price before comparison: the MAE when the accuracy is below `forecast_min_accuracy`, or the forecasts' disagreement that date when larger (see §5.0). |
| **Adjusted price** | The price the planner compares hours by: the known price, or a forecast price plus its safety margin. A known price therefore weighs more than a forecast of the same size. |

## 3. Inputs

| Input | Source (configurable) | Notes |
|---|---|---|
| Current SoC | sensor entity | % |
| Car at home / plugged in | binary_sensor (optional) | planner still produces a plan when unplugged; plugged in ⇒ home |
| Car location | device_tracker (optional) | home or not, and the straight-line distance home from its latitude/longitude (§5.4) |
| Hourly prices | price adapter | layered: **known prices** (today/tomorrow) override **forecast** (e.g. Open Spot Forecast, next ~4 days) which override a **fallback forecast** (e.g. Energi Data Service forecast). The fallback only fills the hours after the forecast ends, calibrated to the forecast's level (§5.0). Missing hours have no price: the car cannot be planned to charge in them. |
| Forecast error per lead day | sensor(s), optional | MAE in currency/kWh for lead day 1–4, e.g. Open Spot Forecast's `forecast_mae_day_1…4` sensors or your own measured error. Lead days beyond the last sensor use the last value × `forecast_far_factor`. Missing ⇒ only the disagreement margin is used. |
| km per day and away hours | **calendars** (§3.1) or text helpers | Calendar entities: events with a location, routed with Waze Travel Time. Without calendars: legacy text `YYYY-MM-DD=km;…` and `YYYY-MM-DD=8-17;…`, e.g. produced with HERE routing – see [here-routing.md](here-routing.md). |
| Away overnight | calendar (timed events over midnight) and/or text helper | legacy text `YYYY-MM-DD,YYYY-MM-DD`; both are combined. |
| Public holidays | `workday` binary sensor or holiday calendar | optional |
| Efficiency | sensor (kWh/km) or fixed number | |
| Battery capacity | number (kWh) | |
| Charging speed | entity (optional), else the `charge_kw` number | e.g. EV Smart Charging's charging speed in %/h (converted with the battery capacity), or a charger power in kW/W. While the entity has no usable value, the number is used. |
| Parameters | `number` entities owned by the integration | see §6 |

### 3.1 Calendar trips

Any `calendar.*` entity works (Google, CalDAV/iCloud/Nextcloud, Local
Calendar, Remote Calendar/ICS, Microsoft 365 via HACS …) – the planner reads
the events with `calendar.get_events` every 15 minutes, for all chosen
calendars together.

1. **Car trips.** An event with a location, unless the location, title or
   description contains an *ignore word* (default: Teams, Zoom,
   meet.google, Webex, online, links, `#ingenbil`, `#tog`) or the location
   contains a *home word* or lies within 1 km of home.
2. **Routing.** Each leg (home → location, location → home, and between
   consecutive locations of a day) is looked up with the provider chosen in
   the options (`routing_provider`):
   * **HERE** – the API key of the *HERE Travel Time* integration (so no key
     is stored here): Geocoding & Search v1 turns the location text into
     coordinates (cached per text), Routing v8 gives road distance and
     driving time (sum of the route sections' summaries);
   * **Waze** – the Waze Travel Time action
     `waze_travel_time.get_travel_times` (no API key; the fastest of the
     returned routes);
   * **auto** (default) – HERE when a HERE Travel Time entry exists, Waze as
     fallback for a leg HERE cannot route.

   Legs are cached for 24 h; a leg that fails is retried after an hour and
   meanwhile counts 30 min and 0 km (listed in the plan sensor's
   `missing_legs`; `routing` counts the legs each provider answered).
3. **A day.** Timed events are driven in order. Between two events the car
   goes home when that leaves at least `min_home_minutes` (60) at home,
   otherwise it drives directly on. km = the sum of the driven legs; the car
   is away from (first start − travel there) to (last end + travel home) of
   every block, rounded out to whole hours.
4. **All-day events** with a location: away 06–20 on each date, with a
   round trip each date. **Timed events over midnight** (a hotel stay):
   the nights in between are away nights.

The plan sensor shows the result per date (`trips`: km, away hours, away
night, stops) so it can be checked against the calendar.

## 4. Hourly slots

The planner builds one slot per hour from the current hour over the horizon
(`horizon_days × 24` hours, continuous in UTC so DST changes are handled):

```
now ─ h0 ─ h1 ─ … ─ 08 depart(d1) ─ … ─ 08 depart(d2) ─ … ─ horizon
      price, capacity (0 when away / no price), departure: requirement + consumption
```

* The current hour's capacity is scaled by its remaining minutes. A
  departure in the current hour has already happened (its consumption is in
  the current SoC) unless it is exactly on the hour.
* Earlier versions used fixed night (00–08) and day (08–17) windows. That
  hid cheap hours outside the windows and made the planner compare a whole
  window by its cheapest hour; the hourly model has neither problem and no
  "night mode" special case.

## 5. Algorithm

### 5.0 Forecast price adjustment

A known (day-ahead) price is certain; a forecast is not. Comparing them
at face value makes the planner wait for a forecast night that is only
slightly cheaper and often turns out more expensive. Therefore every
forecast price gets a safety margin before any comparison: a forecast
hour is only preferred when it is cheaper by more than the forecast's
usual error.

The margin is added, not multiplied: a forecast's error is about the same
in currency/kWh at night and at the evening peak (measured: 0.3–0.5
kr/kWh per hour and per night in DK2, autumn 2026), so dividing by an
accuracy factor made cheap night prices – the ones that matter for
charging – far too certain.

1. `last_known` = the last date covered by known prices.
2. For each date *d* after `last_known`: `lead = d − last_known` (days),
   `mae = mae_day[min(lead, 4)]` (× `forecast_far_factor` when lead > 4),
   `accuracy = 1 − mae ÷ mean(known prices)`.
3. `disagreement[d]` = how far the forecast and the fallback forecast
   disagree that date, beyond their usual difference:
   `|mean(forecast − fallback − offset[h])|` over the hours both cover,
   with the raw fallback and the per-hour-of-day `offset` below. Two
   forecasts that disagree more than usual are a sign that the date is
   hard to forecast, whatever the MAE says.
4. `margin = max(mae if accuracy < forecast_min_accuracy else 0,
   disagreement[d])`, at most `mean(known prices)`.
5. Every hourly price of *d*: `adjusted = price + margin` (also a
   negative price, so an uncertain one is never made more attractive).
6. Known prices are never adjusted.

**Fallback forecast.** The fallback forecast (e.g. Energi Data Service's)
only fills the hours after the forecast ends (Open Spot Forecast reaches
about 4–5 days). It can be on another level than the forecast – Energi
Data Service's forecast is typically 0.3–1 kr/kWh lower at night and up to
2 kr/kWh lower at the evening peak – so it is first calibrated:

1. For every hour of day, `offset[h]` = mean of (forecast − fallback) over
   the hours both cover; an hour of day without overlap uses the overall
   mean, and without any overlap the offset is 0.
2. Each fallback hour after the forecast: `price = fallback + offset[h]`.
3. While the forecast is missing (e.g. not loaded yet right after a
   restart, or the forecast service is down), the offsets of the last
   update are used. Without any (the first update after a restart), the
   fallback hours are left without a price when a forecast is configured:
   its raw prices can be far too low, and a plan on them would charge at
   the wrong time.

It is also more uncertain than the forecast's last lead day, increasingly
so further out. Every fallback hour therefore *always* gets a margin (also
when the forecast itself is accurate enough):
`mae = mae_day[last] × forecast_far_factor ^ max(lead − last + 1, 1)` –
with 4 MAE sensors and the default 1.25: × 1.25 on lead day 4, × 1.56 on
day 5, × 1.95 on day 6 – at most `mean(known prices)`.

All comparisons in §5.1–5.3 (which hour is cheaper, calibration price
thresholds) use the adjusted price; the plan shows both the raw and the
adjusted price.

Example: tonight's known price is 0.74, tomorrow night's forecast is 0.65
with a day-1 MAE of 0.21 (accuracy 84 %) ⇒ adjusted 0.65 + 0.21 = 0.86 >
0.74, so tonight's hour is preferred and charges for tomorrow as well. The
same applies to a known 0.74 at noon against a forecast 0.66 tonight
(adjusted 0.87), and to a known 1.30 against a forecast 1.30. With an
accurate forecast (no MAE margin) but a disagreement of 0.2 that date, the
forecast 0.65 becomes 0.85 and tonight still wins.

### 5.1 Covering the requirements (greedy, cheapest hour first)

Requirements are covered in time order. For departure *j*:

1. Simulate the SoC at the start of every slot up to *j* from the current
   SoC, the charging planned so far and the consumption at departures.
2. `deficit = requirement(j) − SoC(j)`; done if ≤ 0.
3. Among the slots *i* before *j*, pick the one with the lowest adjusted
   price (the **latest** of equally cheap hours – it postpones the decision
   until more prices are known) that still has `room > 0`:
   `room = min(capacity(i) − planned(i), max_level − highest SoC between i and j)`.
4. Plan `min(deficit, room)` in that slot and repeat. If no slot has room,
   the rest of the deficit is **unmet** (reported, e.g. a long trip right
   after a short stop at home).

Consequences – exactly the behaviour asked for:

* An hour only charges what is needed until a **cheaper** hour can take
  over (the cheaper hour is chosen first for the later requirement).
* If nothing cheaper comes in time, the cheap hour **tops up** – but never
  beyond `max_level` before the departure that needs it.
* A capped charge that cannot cover a long trip later in the week is topped
  up in the cheapest hour before that trip (the cap check only looks at the
  SoC *before* the departure that needs the energy).

**High cap before long trips.** 90 % may not cover a long trip plus the
floor of the morning after, and the rest would then be charged expensively
after the trip. So a second candidate is found in step 3 with the cap
`max_level_long_trip` instead of `max_level`, but only for slots whose
**next departure is a long trip**, and the SoC must be back within
`max_level` after that trip:

`high_room = min(capacity − planned, max_level_long_trip − highest SoC between i and the long trip, max_level − highest SoC after it)`.

It is used instead of the best slot within the max level when it is at
least `long_trip_advantage_pct` (default 30 %) cheaper
(`price_high ≤ price − |price| × advantage`), or when no slot within the max
level has room. The latter is how a trip that needs more than the max level
is covered: the requirement of a long trip is capped at the high cap, not the
max level (seen in the private installation: a 477 km Saturday needing
~157 % was only charged to 90 %). Consequences:

* The battery is only above the max level in the home stay right before the
  long trip – never across an earlier departure, so it is not kept at 100 %
  for days (seen in the private installation: a cheap known night two
  nights before the trip filled the battery to 100 % for the floor of the
  morning *after* the trip).
* With only a small price difference the trip is charged to the max level
  as before and the rest after it.
* `max_level_long_trip ≤ max_level` disables the rule.

### 5.1a Cheap fill

The calendar does not know every trip. When an hour is much cheaper than the
following days, it is worth filling the battery then rather than charging
an unplanned trip later at a higher price. After §5.1:

* A home hour *i* **qualifies** when the window of the next 48 hours lies
  inside the horizon with prices and
  `price(i) ≤ m − |m| × cheap_fill_advantage_pct` (default 25 %), where *m* is
  the cheapest home hour in the window. Later qualifying hours that are not
  at least the same advantage cheaper than *i* are left out of *m* (decided
  backwards in time), so a cheap night qualifies as a whole, while a much
  cheaper night inside the window wins.
* Qualifying hours fill cheapest first (on equal prices the earlier) with
  `min(capacity − planned, max_level − highest SoC after the hour)`.
* Charging planned by §5.1 that the fill made redundant is removed: hours
  dearer than every fill hour, the most expensive first, by at most the
  smallest surplus over the requirement at every later departure
  (calibration hours are kept).
* Forecast hours fill too, but are not handed over (§5.3); the fill follows
  the prices as they become known. `cheap_fill_advantage_pct = 0` disables
  it.

### 5.1b End target

Without it the plan only covers the departures inside the horizon, so the
expected SoC can end very low after the last trip of the week – it looks as
if the car will be flat at the end of the forecast. After the departures
(§5.1), the last hour of the horizon gets the requirement
`min(end_soc, max_level)` (default 90 %), covered by the same greedy rule:
the cheapest earlier hours with room under the max level.

* It is a rolling target: the horizon moves every hour, so the energy for it
  is planned in the cheapest hours of the whole week and re-planned as the
  prices, the calendar trips and the forecast change. Only known hours are
  handed over (§5.3), so a target in forecast hours costs nothing yet.
* Departures are covered first, so the end target never takes a cheap hour
  away from a trip; the cheap fill (§5.1a) and its trim respect it.
* What cannot be charged in time (e.g. the car is away at the end of the
  horizon) is reported as `end_unmet`, not as **unmet** – it is no alert.
* `end_soc = 0` disables it; the plan reports `end_target` and `soc_end`
  (the SoC expected at the end of the horizon).

### 5.2 Calibration (optional)

Lithium batteries' SoC estimate drifts; periodically charging high
recalibrates it. Decided before §5.1, for the hand-over period (§5.3):

* `days_since` = days since the last calibration.
* `cheapest` = cheapest adjusted price among the home hours before the
  hand-over end.
* **Early grab**: `days_since ≥ early_days` and `cheapest ≤ threshold` and no
  later home hour in the horizon is cheaper.
* **Due**: `days_since ≥ interval_days` and `cheapest ≤ threshold × (1 + esc%)^weeks_over`.
* If either holds, charge to `calibration_soc` in the cheapest hours before
  the hand-over end (above `max_level` – that is the point); §5.1 then plans
  around it.
* `interval_days = 0` disables calibration.

### 5.3 Hand-over to the charger integration

Only part of the plan is acted on now: the slots before the **hand-over
end** = the next departure, the first hour without a known price, or
`handover_max_hours` (24), whichever comes first. Then:

* **Target SoC** = current SoC + the charging planned in those slots
  (+ calibration).
* **Charge until** = the hand-over end. Give both to e.g. EV Smart Charging
  (target + completion time, no start time); it picks the cheapest quarters
  in that period, which are the hours the plan chose.

Everything after the hand-over end is the *expected* plan. It is recomputed
on every update (every 5 minutes, new prices, new trips, SoC changes), so
forecast hours are only ever acted on once their prices are known.

### 5.4 Car away now

Each date's consumption is drawn at its departure, so after the car has left
it is already counted – except what is still to be driven today. When the
car is not at home (location tracker not `home`, not plugged in), the rest
of today's driving is subtracted from the current SoC before planning:

`remaining_km = max(1.3 × straight-line distance home, ½ × today's km while a calendar away interval is ongoing)`.

The half of today's km is the return leg of a round trip; the distance
covers trips that are not in the calendar. Unknown location ⇒ only the
calendar part. For today, only trips that have not started yet count as a
departure, so a second trip later in the day still gets its requirement.
Once today's trips are over and the car is home, today's km are no longer
shown in the plan.

### 5.5 Outputs

* **Target SoC** and **charge until** (§5.3), plus `charge_now` (the
  percentage handed over), `unmet`, a calibration flag, `remaining_km` and
  `soc_home` (the SoC expected when the car is home, §5.4).
* **Next charge** = the first planned hour (known or forecast).
* **Hours** = every planned hour: start, % and kWh charged, raw and adjusted
  price, known/forecast, calibration.
* **Totals** = planned kWh and cost (raw price × kWh, charging losses not
  included), split into hours with a known price and hours with a forecast
  price – the forecast part is an estimate until the prices are published.
* **Rows** = one per date: type (weekday/weekend/holiday), km, floor,
  departure hour, requirement, planned %, kWh, cost and hours, expected SoC at
  departure, forecast factor, calibration, away overnight and status
  (`charge`, `covered` = an earlier charge covers this date, `not_needed`).

### 5.6 Alerts

A **Problem** binary sensor is on while there is an issue (the issues are
its attributes). Optionally, alerts are sent to Home Assistant
notifications and/or notify services (e.g. the companion app on a phone),
chosen in the options flow together with which alerts to send. An issue is
notified only once it has lasted its grace period, repeated every 24 h while
it lasts, and followed by a short message when it is OK again (a Home
Assistant notification is dismissed; on the companion app the same tag
replaces the alert).

| Alert | Raised when | Grace |
|---|---|---|
| Plug in the car | charging is planned within 2 h, the car is home and the plugged-in sensor is off | – |
| Not enough time | a departure cannot reach its requirement (`unmet`) | 15 min |
| Battery level missing | the SoC sensor is unavailable | 1 h |
| Prices missing now | no known price for the current hour | 1 h |
| Tomorrow's prices missing | after 15:00 there are no known prices for tomorrow | – |
| No prices ahead | one of the next 3 days has neither a known nor a forecast price – forecasts are optional, so only a gap that lasts matters | 24 h |
| Calendar | the calendars could not be read | 1 h |
| Routing | legs could not be routed (`missing_legs`) | 1 h |
| Charging speed | the charging speed entity has no usable value (the number is used) | 1 h |

Texts are in Danish when Home Assistant's language is Danish, else English.

## 6. Parameters (number entities)

| Entity | Default | Unit |
|---|---|---|
| Floor weekday | 50 | % |
| Floor weekend/holiday | 40 | % |
| Max level | 90 | % |
| Max level before a long trip (`max_level_long_trip`) | 100 | % |
| Long trip from (`long_trip_km`) | 100 | km |
| Price advantage for the high cap (`long_trip_advantage_pct`) | 30 | % |
| Price advantage for cheap fill (`cheap_fill_advantage_pct`, 0 = off) | 25 | % |
| End target at the end of the horizon (`end_soc`, 0 = off) | 90 | % |
| Buffer after trips | 100 | km |
| Battery capacity | 75 | kWh |
| Charging power (`charge_kw`) – used when no charging speed entity is set or it is unavailable | 11 | kW |
| Calibration SoC | 100 | % |
| Calibration interval | 0 (off) | days |
| Calibration early grab | 0 | days |
| Calibration price threshold | 0 | currency/kWh |
| Calibration escalation | 10 | %/week |
| Forecast min. accuracy (`forecast_min_accuracy`) | 90 | % |
| Forecast far factor (`forecast_far_factor`, lead > 4 days) | 1.25 | × |

The default departure hour (08) and the horizon are options (config flow)
rather than entities; `handover_max_hours` (24) is fixed.

## 7. Integration architecture

```
custom_components/ev_charge_planner/
  planner/        pure Python, no Home Assistant imports – unit tested
    models.py     dataclasses (HourPrice, DayInfo, Settings, ChargeHour, PlanRow, Plan)
    core.py       hourly slots, greedy allocation, calibration, hand-over
  adapters/       translate HA states → planner inputs
    prices.py     Energi Data Service, Nordpool, Open Spot Forecast, generic
    trips.py      legacy text helpers (v0.1); calendar + routing (later)
  coordinator.py  DataUpdateCoordinator: collects inputs, runs planner
  config_flow.py  entity selection + options
  sensor.py       target SoC, next charge, charge until, plan (attributes)
  number.py       parameters (RestoreNumber)
```

Update triggers: every 5 minutes, on state change of any input entity, on
parameter change.

## 8. Roadmap

1. **v0.1** – this skeleton: planner core with tests reproducing the
   private installation, legacy text adapters, EDS/OSF price adapter,
   sensors + numbers. Side-by-side run against the private installation.
   Includes the forecast price adjustment (§5.0): `known_until` from the
   known price layer, MAE sensors in the config flow, the two parameters
   as number entities, and tests for the 0.74 known vs 0.65 forecast and
   the known noon hour vs forecast night cases. The planner is hourly
   (§4–5) – the night/day window model of the first draft was dropped.
2. **v0.2** – calendar trip adapter (§3.1, done: events with location → km
   and travel time via Waze Travel Time; events over midnight → away
   overnight), charging speed from an entity (done), Nordpool/Tibber
   adapters, workday holidays, HERE as an alternative routing provider.
3. **v0.3** – optional direct control helpers (blueprint for EV Smart
   Charging start/completion time), example dashboard card, HACS default
   listing (brands, docs, translations).

## 9. Open questions

* Forecast accuracy: the reference for `forecast_min_accuracy` is the mean
  of the currently known prices (today/tomorrow). The MAE sensors can be
  the forecast provider's own statistics or a log of forecast vs actual
  night prices per lead day (as the private installation does); the
  planner could keep that log itself.

* Charging power is a constant; a charge curve (slower above ~80 %) would
  make the capacity of high-SoC hours more realistic.
* The greedy allocation is optimal for a single requirement and very close
  for several; a small LP would be exact if it ever matters.
* Calibration "last done" – detect automatically (SoC ≥ calibration SoC) or
  require a helper? v0.1: optional datetime entity; v0.2: auto-detect.
