"""Config flow: pick the entities the planner reads; options for departure and horizon."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .alerts import ALL_ALERTS
from .adapters.prices import ADAPTER_ENERGI_DATA_SERVICE, ADAPTER_GENERIC, ADAPTER_NORDPOOL
from .const import (
    ALERT_LANGUAGES,
    CONF_ALERT_LANGUAGE,
    CONF_AWAY_HOURS_ENTITY,
    CONF_AWAY_NIGHTS_ENTITY,
    CONF_CALENDAR_ENTITIES,
    CONF_CHARGE_SPEED_ENTITY,
    CONF_DEFAULT_DEPARTURE_HOUR,
    CONF_EFFICIENCY_ENTITY,
    CONF_EFFICIENCY_FALLBACK,
    CONF_FORECAST_ENTITY,
    CONF_FORECAST_MAE_ENTITIES,
    CONF_HOLIDAY_CALENDAR,
    CONF_HOME_WORDS,
    CONF_HORIZON_DAYS,
    CONF_IGNORE_WORDS,
    CONF_KM_ENTITY,
    CONF_LAST_CALIBRATION_ENTITY,
    CONF_LOCATION_ENTITY,
    CONF_MIN_HOME_MINUTES,
    CONF_NOTIFY_ABOUT,
    CONF_NOTIFY_TARGETS,
    CONF_PLUGGED_ENTITY,
    CONF_PRICE_ADAPTER,
    CONF_PRICE_ENTITY,
    CONF_SOC_ENTITY,
    CONF_ROUTING_PROVIDER,
    CONF_WAZE_REGION,
    DEFAULT_OPTIONS,
    DOMAIN,
    ROUTING_PROVIDERS,
    WAZE_REGIONS,
)

TEXT_DOMAINS = ["input_text", "text", "sensor"]
# Charging speed in %/h (e.g. EV Smart Charging's charging speed), kW or W.
CHARGE_SPEED_DOMAINS = ["number", "input_number", "sensor"]


def _entity(domain: str | list[str]) -> selector.EntitySelector:
    return selector.EntitySelector(selector.EntitySelectorConfig(domain=domain))


def _calendars() -> selector.EntitySelector:
    return selector.EntitySelector(selector.EntitySelectorConfig(domain="calendar", multiple=True))


USER_SCHEMA = vol.Schema(
    {
        vol.Required("name", default="EV Charge Planner"): str,
        vol.Required(CONF_SOC_ENTITY): _entity("sensor"),
        vol.Optional(CONF_PLUGGED_ENTITY): _entity("binary_sensor"),
        vol.Optional(CONF_LOCATION_ENTITY): _entity("device_tracker"),
        vol.Optional(CONF_CHARGE_SPEED_ENTITY): _entity(CHARGE_SPEED_DOMAINS),
        vol.Required(CONF_PRICE_ADAPTER, default=ADAPTER_ENERGI_DATA_SERVICE): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[ADAPTER_ENERGI_DATA_SERVICE, ADAPTER_NORDPOOL, ADAPTER_GENERIC],
                translation_key=CONF_PRICE_ADAPTER,
            )
        ),
        vol.Required(CONF_PRICE_ENTITY): _entity("sensor"),
        vol.Optional(CONF_FORECAST_ENTITY): _entity("sensor"),
        vol.Optional(CONF_FORECAST_MAE_ENTITIES): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="sensor", multiple=True)
        ),
        vol.Optional(CONF_EFFICIENCY_ENTITY): _entity("sensor"),
        vol.Optional(CONF_CALENDAR_ENTITIES): _calendars(),
        vol.Optional(CONF_KM_ENTITY): _entity(TEXT_DOMAINS),
        vol.Optional(CONF_AWAY_HOURS_ENTITY): _entity(TEXT_DOMAINS),
        vol.Optional(CONF_AWAY_NIGHTS_ENTITY): _entity(TEXT_DOMAINS),
        vol.Optional(CONF_HOLIDAY_CALENDAR): _entity("calendar"),
        vol.Optional(CONF_LAST_CALIBRATION_ENTITY): _entity(["input_datetime", "sensor"]),
    }
)


def _hour() -> selector.NumberSelector:
    return selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=23, step=1, mode=selector.NumberSelectorMode.BOX))


class EvChargePlannerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            name = user_input.pop("name")
            return self.async_create_entry(title=name, data=user_input)
        return self.async_show_form(step_id="user", data_schema=USER_SCHEMA)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return EvChargePlannerOptionsFlow()


class EvChargePlannerOptionsFlow(OptionsFlow):
    """Calendar trips, charging speed entity, forecast error sensors, default departure hour, horizon and efficiency fallback."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            # Emptied fields: no calendars (text helpers are used), charging power parameter, no forecast error sensors.
            user_input.setdefault(CONF_CALENDAR_ENTITIES, [])
            user_input.setdefault(CONF_CHARGE_SPEED_ENTITY, None)
            user_input.setdefault(CONF_FORECAST_MAE_ENTITIES, [])
            user_input.setdefault(CONF_HOME_WORDS, "")
            user_input.setdefault(CONF_IGNORE_WORDS, "")
            user_input.setdefault(CONF_NOTIFY_TARGETS, [])
            user_input.setdefault(CONF_NOTIFY_ABOUT, [])
            return self.async_create_entry(data=user_input)
        cur = {**DEFAULT_OPTIONS, **self.config_entry.data, **self.config_entry.options}
        speed = cur.get(CONF_CHARGE_SPEED_ENTITY)
        calendars = cur.get(CONF_CALENDAR_ENTITIES) or []
        targets = [{"value": "persistent_notification", "label": "Home Assistant"}] + [
            {"value": f"notify.{name}", "label": name}
            for name in sorted(self.hass.services.async_services_for_domain("notify"))
            if name not in ("send_message", "persistent_notification")
        ]
        schema = vol.Schema(
            {
                vol.Optional(CONF_NOTIFY_TARGETS, description={"suggested_value": cur[CONF_NOTIFY_TARGETS]}): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=targets, multiple=True, custom_value=True)
                ),
                vol.Optional(CONF_NOTIFY_ABOUT, description={"suggested_value": cur[CONF_NOTIFY_ABOUT]}): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=list(ALL_ALERTS), multiple=True, translation_key=CONF_NOTIFY_ABOUT)
                ),
                vol.Required(CONF_ALERT_LANGUAGE, default=cur[CONF_ALERT_LANGUAGE]): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=ALERT_LANGUAGES, translation_key=CONF_ALERT_LANGUAGE)
                ),
                vol.Optional(CONF_CALENDAR_ENTITIES, description={"suggested_value": calendars}): _calendars(),
                vol.Optional(CONF_HOME_WORDS, description={"suggested_value": cur[CONF_HOME_WORDS]}): selector.TextSelector(),
                vol.Optional(CONF_IGNORE_WORDS, description={"suggested_value": cur[CONF_IGNORE_WORDS]}): selector.TextSelector(),
                vol.Required(CONF_MIN_HOME_MINUTES, default=cur[CONF_MIN_HOME_MINUTES]): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=0, max=240, step=5, unit_of_measurement="min", mode=selector.NumberSelectorMode.BOX)
                ),
                vol.Required(CONF_ROUTING_PROVIDER, default=cur[CONF_ROUTING_PROVIDER]): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=ROUTING_PROVIDERS, translation_key=CONF_ROUTING_PROVIDER)
                ),
                vol.Required(CONF_WAZE_REGION, default=cur[CONF_WAZE_REGION]): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=WAZE_REGIONS, translation_key=CONF_WAZE_REGION)
                ),
                vol.Optional(
                    CONF_CHARGE_SPEED_ENTITY, description={"suggested_value": speed} if speed else None
                ): _entity(CHARGE_SPEED_DOMAINS),
                vol.Optional(
                    CONF_FORECAST_MAE_ENTITIES, description={"suggested_value": cur.get(CONF_FORECAST_MAE_ENTITIES) or []}
                ): selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor", multiple=True)),
                vol.Required(CONF_DEFAULT_DEPARTURE_HOUR, default=cur[CONF_DEFAULT_DEPARTURE_HOUR]): _hour(),
                vol.Required(CONF_HORIZON_DAYS, default=cur[CONF_HORIZON_DAYS]): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=1, max=7, step=1, mode=selector.NumberSelectorMode.BOX)
                ),
                vol.Required(CONF_EFFICIENCY_FALLBACK, default=cur[CONF_EFFICIENCY_FALLBACK]): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=0.05, max=0.5, step=0.001, unit_of_measurement="kWh/km", mode=selector.NumberSelectorMode.BOX)
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
