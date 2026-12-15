"""Config flow for Mealie Recipe Voting."""

from __future__ import annotations

from urllib.parse import urlsplit
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_BLOCKED_INGREDIENTS,
    CONF_FAMILY_RULES,
    CONF_HERMES_API_KEY,
    CONF_HERMES_MODEL,
    CONF_HERMES_URL,
    CONF_LEAD_DAYS,
    CONF_MEALIE_ENTRY_ID,
    CONF_NOTIFY_SERVICES,
    CONF_PLAN_TIME,
    CONF_VOTE_HOURS,
    DEFAULT_HERMES_MODEL,
    DEFAULT_LEAD_DAYS,
    DEFAULT_PLAN_TIME,
    DEFAULT_VOTE_HOURS,
    DOMAIN,
    MAX_LEAD_DAYS,
    MIN_LEAD_DAYS,
    NAME,
)
from .notify_targets import (
    discover_mobile_app_services,
    mobile_app_service_options,
    normalize_mobile_app_selection,
)
from .schedule import parse_planning_time


def _notify_service_selector(
    hass: Any, saved: Any = None
) -> tuple[list[str], list[str], Any]:
    """Build a multi-select for actionable Companion App services."""
    notify_services = discover_mobile_app_services(
        hass.services.async_services().get("notify", {})
    )
    notify_entity_ids = hass.states.async_entity_ids("notify")
    selected = normalize_mobile_app_selection(
        saved, notify_services, notify_entity_ids
    )
    control = selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=mobile_app_service_options(notify_services, notify_entity_ids),
            multiple=True,
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    )
    return notify_services, selected, control


class MealieRecipeVotingConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Set up Mealie Recipe Voting."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> MealieRecipeVotingOptionsFlow:
        """Return the options flow for editable scheduling settings."""
        return MealieRecipeVotingOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.FlowResult:
        """Select the existing Mealie integration and Hermes API settings."""
        mealie_entries = self.hass.config_entries.async_entries("mealie")
        if not mealie_entries:
            return self.async_abort(reason="mealie_not_configured")

        notify_services, default_notify_services, notify_selector = (
            _notify_service_selector(self.hass)
        )
        notify_entity_ids = self.hass.states.async_entity_ids("notify")

        errors: dict[str, str] = {}
        if user_input is not None:
            mealie_entry_ids = {entry.entry_id for entry in mealie_entries}
            if user_input[CONF_MEALIE_ENTRY_ID] not in mealie_entry_ids:
                errors[CONF_MEALIE_ENTRY_ID] = "invalid_mealie_entry"

            parsed_url = urlsplit(str(user_input.get(CONF_HERMES_URL, "")).strip())
            if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
                errors[CONF_HERMES_URL] = "invalid_url"
            if not str(user_input.get(CONF_HERMES_API_KEY, "")).strip():
                errors[CONF_HERMES_API_KEY] = "missing_api_key"
            try:
                parse_planning_time(str(user_input.get(CONF_PLAN_TIME, "")))
            except ValueError:
                errors[CONF_PLAN_TIME] = "invalid_time"
            try:
                vote_hours = int(user_input.get(CONF_VOTE_HOURS, DEFAULT_VOTE_HOURS))
                if not 1 <= vote_hours <= 72:
                    raise ValueError
            except (TypeError, ValueError):
                errors[CONF_VOTE_HOURS] = "invalid_vote_hours"
            try:
                lead_days = int(user_input.get(CONF_LEAD_DAYS, DEFAULT_LEAD_DAYS))
                if not MIN_LEAD_DAYS <= lead_days <= MAX_LEAD_DAYS:
                    raise ValueError
            except (TypeError, ValueError):
                errors[CONF_LEAD_DAYS] = "invalid_lead_days"

            if not errors:
                await self.async_set_unique_id(user_input[CONF_MEALIE_ENTRY_ID])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=NAME,
                    data={
                        CONF_MEALIE_ENTRY_ID: user_input[CONF_MEALIE_ENTRY_ID],
                        CONF_HERMES_URL: str(user_input[CONF_HERMES_URL]).strip().rstrip("/"),
                        CONF_HERMES_API_KEY: str(user_input[CONF_HERMES_API_KEY]).strip(),
                        CONF_HERMES_MODEL: str(
                            user_input.get(CONF_HERMES_MODEL, DEFAULT_HERMES_MODEL)
                        ).strip()
                        or DEFAULT_HERMES_MODEL,
                    },
                    options={
                        CONF_PLAN_TIME: str(user_input[CONF_PLAN_TIME]),
                        CONF_VOTE_HOURS: vote_hours,
                        CONF_LEAD_DAYS: lead_days,
                        CONF_FAMILY_RULES: str(user_input.get(CONF_FAMILY_RULES, "")).strip(),
                        CONF_BLOCKED_INGREDIENTS: str(
                            user_input.get(CONF_BLOCKED_INGREDIENTS, "")
                        ).strip(),
                        CONF_NOTIFY_SERVICES: normalize_mobile_app_selection(
                            user_input.get(CONF_NOTIFY_SERVICES, default_notify_services),
                            notify_services,
                            notify_entity_ids,
                        ),
                    },
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_MEALIE_ENTRY_ID): vol.In(
                    {entry.entry_id: entry.title for entry in mealie_entries}
                ),
                vol.Required(CONF_HERMES_URL): str,
                vol.Required(CONF_HERMES_API_KEY): selector.TextSelector(
                    selector.TextSelectorConfig(
                        type=selector.TextSelectorType.PASSWORD,
                    )
                ),
                vol.Optional(CONF_HERMES_MODEL, default=DEFAULT_HERMES_MODEL): str,
                vol.Required(CONF_PLAN_TIME, default=DEFAULT_PLAN_TIME): str,
                vol.Required(CONF_VOTE_HOURS, default=DEFAULT_VOTE_HOURS): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=72)
                ),
                vol.Required(CONF_LEAD_DAYS, default=DEFAULT_LEAD_DAYS): vol.All(
                    vol.Coerce(int), vol.Range(min=MIN_LEAD_DAYS, max=MAX_LEAD_DAYS)
                ),
                vol.Optional(CONF_FAMILY_RULES, default=""): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True)
                ),
                vol.Optional(CONF_BLOCKED_INGREDIENTS, default=""): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True)
                ),
                vol.Optional(
                    CONF_NOTIFY_SERVICES, default=default_notify_services
                ): notify_selector,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)


class MealieRecipeVotingOptionsFlow(config_entries.OptionsFlowWithReload):
    """Change scheduling and voting options after setup."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Manage the plan lead time and notification behavior."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                parse_planning_time(str(user_input.get(CONF_PLAN_TIME, "")))
            except ValueError:
                errors[CONF_PLAN_TIME] = "invalid_time"
            else:
                return self.async_create_entry(title="", data=user_input)

        options = dict(self.config_entry.options)
        if user_input is not None:
            options.update(user_input)
        _, default_notify_services, notify_selector = _notify_service_selector(
            self.hass,
            options.get(
                CONF_NOTIFY_SERVICES,
                self.config_entry.data.get(CONF_NOTIFY_SERVICES),
            ),
        )
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_PLAN_TIME,
                    default=options.get(CONF_PLAN_TIME, DEFAULT_PLAN_TIME),
                ): str,
                vol.Required(
                    CONF_VOTE_HOURS,
                    default=options.get(CONF_VOTE_HOURS, DEFAULT_VOTE_HOURS),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=72)),
                vol.Required(
                    CONF_LEAD_DAYS,
                    default=options.get(CONF_LEAD_DAYS, DEFAULT_LEAD_DAYS),
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_LEAD_DAYS, max=MAX_LEAD_DAYS)),
                vol.Optional(
                    CONF_FAMILY_RULES,
                    default=options.get(CONF_FAMILY_RULES, ""),
                ): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
                vol.Optional(
                    CONF_BLOCKED_INGREDIENTS,
                    default=options.get(CONF_BLOCKED_INGREDIENTS, ""),
                ): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
                vol.Optional(
                    CONF_NOTIFY_SERVICES,
                    default=default_notify_services,
                ): notify_selector,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
