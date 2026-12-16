"""Home Assistant orchestration for the Mealie voting workflow."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
import logging
import random
import uuid
from typing import Any, Mapping, Sequence

from aiohttp import ClientError
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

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
    MAX_HERMES_CANDIDATES,
    MAX_RECENT_DAYS,
    MIN_LEAD_DAYS,
    NOTIFICATION_ACTION_PREFIX,
    RECIPE_PAGE_SIZE,
    STORAGE_VERSION,
)
from .selection import (
    RecipeCandidate,
    build_selection_messages,
    extract_recipe_items,
    extract_mealie_recipe_uuid,
    filter_blocked_ingredients,
    mealie_recipe_lookup_key,
    normalize_recipe,
    parse_blocked_ingredients,
    parse_selection_response,
    proposal_action_id,
)
from .mealplan import (
    extract_created_mealplan_id,
    matches_managed_recipe,
    mealplan_entry_id,
    mealplan_recipe_id,
)
from .notify_targets import (
    discover_mobile_app_services,
    normalize_mobile_app_selection,
)
from .schedule import parse_planning_time, target_date_for

_LOGGER = logging.getLogger(__name__)
EVENT_NOTIFICATION_ACTION = "mobile_app_notification_action"


class ManualPlanChangeError(RuntimeError):
    """Raised when a Mealie entry no longer matches this workflow's last write."""


class RecipeVotingManager:
    """Run one independent, persisted proposal flow per target date."""

    def __init__(self, hass: HomeAssistant, entry: Any) -> None:
        self.hass = hass
        self.entry = entry
        self.config = {**entry.data, **entry.options}
        self.store = Store(hass, STORAGE_VERSION, f"{DOMAIN}_{entry.entry_id}")
        self.workflows: dict[str, dict[str, Any]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._timeout_cancel: dict[str, Any] = {}
        self._unsub_event: Any = None
        self._unsub_schedule: Any = None
        self._tasks: set[asyncio.Task[Any]] = set()

    async def async_setup(self) -> None:
        """Load state and start listeners/schedules."""
        saved = await self.store.async_load()
        if isinstance(saved, dict) and isinstance(saved.get("workflows"), dict):
            self.workflows = saved["workflows"]
        self._prune_old_workflows()

        self._unsub_event = self.hass.bus.async_listen(
            EVENT_NOTIFICATION_ACTION, self._handle_notification_action_event
        )
        plan_time = self._plan_time()
        self._unsub_schedule = async_track_time_change(
            self.hass,
            self._daily_tick,
            hour=plan_time.hour,
            minute=plan_time.minute,
            second=0,
        )
        await self._recover_workflows()
        now = dt_util.now()
        if (now.hour, now.minute) >= (plan_time.hour, plan_time.minute):
            target_date = target_date_for(now.date(), self._lead_days()).isoformat()
            self._spawn(self._start_for_date(target_date))

    async def async_unload(self) -> None:
        """Cancel subscriptions, timeouts, and in-flight work."""
        if self._unsub_event:
            self._unsub_event()
            self._unsub_event = None
        if self._unsub_schedule:
            self._unsub_schedule()
            self._unsub_schedule = None
        for cancel in self._timeout_cancel.values():
            cancel()
        self._timeout_cancel.clear()
        for task in tuple(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def _spawn(self, coro: Any) -> None:
        task = self.hass.async_create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @callback
    def _handle_notification_action_event(self, event: Event) -> None:
        """Track action handlers so an options reload can cancel/await them."""
        self._spawn(self._async_handle_notification_action(event))

    @callback
    def _daily_tick(self, _now: datetime) -> None:
        """Start today's proposal for the configured lead time."""
        target = target_date_for(dt_util.now().date(), self._lead_days()).isoformat()
        self._spawn(self._start_for_date(target))

    async def async_run_now(self) -> None:
        """Trigger a planning run for today's configured target date, off-schedule."""
        target_date = target_date_for(
            dt_util.now().date(), self._lead_days()
        ).isoformat()
        active_status: str | None = None
        verification_error: str | None = None
        changed_entry_remains = False
        async with self._date_lock(target_date):
            existing = self.workflows.get(target_date)
            status = existing.get("status") if existing else None
            if status in {"creating", "selecting"}:
                active_status = str(status)
            elif existing is not None and status == "pending":
                try:
                    current_entries = await self._get_mealplan(target_date, target_date)
                except Exception as err:
                    _LOGGER.exception(
                        "Could not verify pending Mealie entry before manual run for %s",
                        target_date,
                    )
                    verification_error = type(err).__name__
                else:
                    if any(
                        matches_managed_recipe(
                            item,
                            existing.get("mealplan_id"),
                            existing.get("current_recipe_id"),
                        )
                        for item in current_entries
                    ):
                        active_status = "pending"
                    else:
                        await self._mark_manual_override_locked(
                            target_date,
                            existing,
                            f"Mealie dinner entry for {target_date} was edited or removed",
                        )
                        self.workflows.pop(target_date, None)
                        await self._save()
                        changed_entry_remains = any(
                            self._entry_type(item) == "dinner" for item in current_entries
                        )
            elif existing:
                # An explicit button press may retry terminal/error state. The normal
                # Mealie dinner checks still prevent overwriting a surviving entry.
                self.workflows.pop(target_date, None)
                await self._save()

        if verification_error is not None:
            await self._persistent_notification(
                "Mealie konnte nicht geprüft werden",
                f"Der manuelle Lauf für {target_date} wurde nicht gestartet, weil der "
                "vorhandene Voting-Eintrag nicht verifiziert werden konnte. Es wurde "
                "nichts überschrieben.",
                f"manual_run_verify_{target_date}",
            )
            return
        if active_status is not None:
            await self._persistent_notification(
                "Manueller Lauf nicht gestartet",
                f"Für {target_date} gibt es bereits einen Workflow "
                f"(Status: {active_status}). Es wurde nichts geändert.",
                f"manual_run_skipped_{target_date}",
            )
            return
        if changed_entry_remains:
            return

        _LOGGER.info("Manually triggered recipe planning for %s", target_date)
        self._spawn(self._start_for_date(target_date))

    def _plan_time(self):
        value = str(self.config.get(CONF_PLAN_TIME, DEFAULT_PLAN_TIME))
        try:
            return parse_planning_time(value)
        except ValueError:
            _LOGGER.error("Invalid planning time %r; using %s", value, DEFAULT_PLAN_TIME)
            return parse_planning_time(DEFAULT_PLAN_TIME)

    def _vote_hours(self) -> int:
        try:
            return min(72, max(1, int(self.config.get(CONF_VOTE_HOURS, DEFAULT_VOTE_HOURS))))
        except (TypeError, ValueError):
            return DEFAULT_VOTE_HOURS

    def _lead_days(self) -> int:
        try:
            return min(
                MAX_LEAD_DAYS,
                max(MIN_LEAD_DAYS, int(self.config.get(CONF_LEAD_DAYS, DEFAULT_LEAD_DAYS))),
            )
        except (TypeError, ValueError):
            return DEFAULT_LEAD_DAYS

    def _mealie_entry_id(self) -> str:
        return str(self.config[CONF_MEALIE_ENTRY_ID])

    def _date_lock(self, target_date: str) -> asyncio.Lock:
        return self._locks.setdefault(target_date, asyncio.Lock())

    async def _save(self) -> None:
        await self.store.async_save({"workflows": self.workflows})

    def _prune_old_workflows(self) -> None:
        """Drop old terminal state while keeping every active voting round."""
        cutoff = dt_util.now().date() - timedelta(days=30)
        for target_date, workflow in tuple(self.workflows.items()):
            if workflow.get("status") not in {
                "accepted",
                "exhausted",
                "error",
                "manual_override",
            }:
                continue
            try:
                old = date.fromisoformat(target_date) < cutoff
            except ValueError:
                old = True
            if old:
                self.workflows.pop(target_date, None)

    async def _recover_workflows(self) -> None:
        """Restore deadlines after a Home Assistant restart."""
        for target_date, workflow in tuple(self.workflows.items()):
            status = workflow.get("status")
            if status == "pending":
                await self._resume_pending(target_date)
            elif status in {"selecting", "creating"}:
                self._spawn(self._recover_incomplete(target_date))

    async def _resume_pending(self, target_date: str) -> None:
        """Resume a pending vote only if the tracked Mealie entry is unchanged."""
        async with self._date_lock(target_date):
            workflow = self.workflows.get(target_date)
            if not workflow or workflow.get("status") != "pending":
                return
            try:
                await self._assert_managed_recipe(
                    target_date,
                    workflow.get("mealplan_id"),
                    workflow.get("current_recipe_id"),
                )
            except ManualPlanChangeError as err:
                await self._mark_manual_override_locked(target_date, workflow, str(err))
                return
            except Exception as err:
                _LOGGER.exception("Could not verify pending Mealie entry for %s", target_date)
                self._cancel_timeout(target_date)
                workflow["status"] = "error"
                workflow["action_id"] = None
                workflow["error"] = type(err).__name__
                await self._save()
                await self._persistent_notification(
                    "Mealie konnte nicht geprüft werden",
                    f"Das Voting für {target_date} wurde pausiert, weil der aktuelle "
                    "Mealie-Eintrag nicht verifiziert werden konnte.",
                    f"resume_verify_{target_date}",
                )
                return

            deadline = self._parse_datetime(workflow.get("deadline"))
            if deadline is None or deadline <= dt_util.utcnow():
                await self._mark_accepted_locked(target_date, workflow)
                return
            self._schedule_timeout(target_date, workflow)
            await self._notify_proposal(target_date, workflow)

    async def _recover_incomplete(self, target_date: str) -> None:
        """Recover interrupted work; stop rather than modifying an uncertain entry."""
        try:
            await self._recover_incomplete_locked(target_date)
        except ManualPlanChangeError as err:
            async with self._date_lock(target_date):
                workflow = self.workflows.get(target_date)
                if workflow:
                    await self._mark_manual_override_locked(target_date, workflow, str(err))
        except Exception as err:
            _LOGGER.exception("Could not recover recipe workflow for %s", target_date)
            async with self._date_lock(target_date):
                workflow = self.workflows.get(target_date)
                if workflow and workflow.get("status") in {"selecting", "creating"}:
                    workflow["status"] = "error"
                    workflow["error"] = type(err).__name__
                    workflow["action_id"] = None
                    self._cancel_timeout(target_date)
                    await self._save()
            await self._persistent_notification(
                "Rezept-Voting konnte nicht wiederhergestellt werden",
                f"Der Vorgang für {target_date} wurde nicht fortgesetzt, weil Mealie nicht "
                "erreichbar war oder der Zustand nicht sicher verifiziert werden konnte. "
                "Es wurde kein Mealie-Eintrag überschrieben.",
                f"recovery_{target_date}",
            )

    async def _recover_incomplete_locked(self, target_date: str) -> None:
        """Perform restart recovery while holding the per-date lock."""
        async with self._date_lock(target_date):
            workflow = self.workflows.get(target_date)
            if not workflow or workflow.get("status") not in {"selecting", "creating"}:
                return
            plan_id = workflow.get("mealplan_id")
            status = workflow.get("status")
            if status == "selecting" and plan_id is not None:
                await self._request_alternative(target_date, workflow)
                return

            if status != "creating":
                return
            if plan_id is None:
                current_recipe_id = workflow.get("current_recipe_id")
                if not current_recipe_id:
                    raise RuntimeError("No recipe ID was saved for the interrupted create")
                entries = await self._get_mealplan(target_date, target_date)
                if any(self._entry_type(item) == "dinner" for item in entries):
                    raise ManualPlanChangeError(
                        "A dinner exists but the interrupted workflow did not save its entry ID"
                    )
                result = await self._call_mealie(
                    "set_mealplan",
                    {
                        "config_entry_id": self._mealie_entry_id(),
                        "date": target_date,
                        "entry_type": "dinner",
                        "recipe_id": current_recipe_id,
                    },
                    return_response=True,
                )
                plan_id = self._plan_id_from_response(result)
                if plan_id is None:
                    raise RuntimeError("Mealie did not return an ID during recovery")
                workflow["mealplan_id"] = plan_id
                workflow["status"] = "pending"
                self._new_round(workflow, target_date)
                await self._save()
                self._schedule_timeout(target_date, workflow)
                await self._notify_proposal(target_date, workflow)
                return

            entries = await self._get_mealplan(target_date, target_date)
            entry = next(
                (item for item in entries if str(self._entry_id(item)) == str(plan_id)),
                None,
            )
            if entry is None or self._entry_type(entry) != "dinner":
                raise ManualPlanChangeError("Tracked Mealie plan entry was removed")

            pending_recipe_id = workflow.get("pending_recipe_id")
            previous_recipe_id = workflow.get("previous_recipe_id")
            actual_recipe_id = self._entry_recipe_id(entry)
            if pending_recipe_id:
                if actual_recipe_id == pending_recipe_id:
                    # The write succeeded; HA stopped before persisting the new state.
                    pass
                elif actual_recipe_id == previous_recipe_id:
                    candidate = RecipeCandidate(
                        str(pending_recipe_id),
                        str(workflow.get("pending_title") or "Rezeptvorschlag"),
                    )
                    await self._write_candidate(
                        target_date,
                        plan_id,
                        candidate,
                        expected_recipe_id=str(previous_recipe_id),
                    )
                else:
                    raise ManualPlanChangeError("Tracked Mealie recipe was changed")

                workflow["current_recipe_id"] = str(pending_recipe_id)
                workflow["current_title"] = str(
                    workflow.get("pending_title") or "Rezeptvorschlag"
                )
                workflow.pop("pending_recipe_id", None)
                workflow.pop("pending_title", None)
                workflow.pop("previous_recipe_id", None)
                workflow["status"] = "pending"
                self._new_round(workflow, target_date)
                await self._save()
                self._schedule_timeout(target_date, workflow)
                await self._notify_proposal(target_date, workflow)
                return

            if actual_recipe_id != workflow.get("current_recipe_id"):
                raise ManualPlanChangeError("Tracked Mealie recipe was changed")
            workflow["status"] = "pending"
            self._new_round(workflow, target_date)
            await self._save()
            self._schedule_timeout(target_date, workflow)
            await self._notify_proposal(target_date, workflow)

    async def _start_for_date(self, target_date: str) -> None:
        """Create the first candidate if the date has no existing dinner."""
        async with self._date_lock(target_date):
            existing = self.workflows.get(target_date)
            if existing and existing.get("status") in {
                "creating",
                "selecting",
                "pending",
                "accepted",
                "exhausted",
                "manual_override",
            }:
                return
            if existing and existing.get("status") == "error":
                # Let the next daily tick attempt a fresh create if Mealie is available again.
                self.workflows.pop(target_date, None)
                await self._save()

            targets = self._notify_targets()
            if not targets:
                await self._persistent_notification(
                    "Keine Home-Assistant-App-Benachrichtigungsziele",
                    "Es sind keine kompatiblen Notify-Aktionen ausgewählt oder verfügbar. "
                    "Wähle mindestens ein mobiles Gerät in den Integrationsoptionen.",
                    "no_notify_targets",
                )
                return

            try:
                current_entries = await self._get_mealplan(target_date, target_date)
            except Exception:  # service errors are reported without leaking credentials
                _LOGGER.exception("Could not read Mealie plan for %s", target_date)
                await self._persistent_notification(
                    "Mealie konnte nicht gelesen werden",
                    f"Der Mealplan für {target_date} wurde nicht geändert. Prüfe die "
                    "Mealie-Integration und ihre Verbindung.",
                    f"mealie_read_{target_date}",
                )
                return

            if any(self._entry_type(item) == "dinner" for item in current_entries):
                await self._persistent_notification(
                    "Mealie-Eintrag bereits vorhanden",
                    f"Für {target_date} existiert bereits ein Abendessen. Es wurde nicht "
                    "überschrieben; passe den Eintrag bei Bedarf manuell an.",
                    f"existing_dinner_{target_date}",
                )
                return

            proposal_id = uuid.uuid4().hex
            workflow: dict[str, Any] = {
                "target_date": target_date,
                "status": "creating",
                "mealplan_id": None,
                "current_recipe_id": None,
                "current_title": None,
                "proposal_id": proposal_id,
                "action_id": None,
                "rejected_recipe_ids": [],
                "round": 0,
                "deadline": None,
                "managed": True,
            }
            self.workflows[target_date] = workflow
            await self._save()

            write_attempted = False
            try:
                candidate, reason = await self._select_candidate(target_date, [])
                if candidate is None:
                    self.workflows.pop(target_date, None)
                    await self._save()
                    await self._notify_no_candidate(target_date, reason)
                    return

                # Re-check after Hermes has returned, immediately before the write.
                existing_at_write = await self._get_mealplan(target_date, target_date)
                if any(self._entry_type(item) == "dinner" for item in existing_at_write):
                    self.workflows.pop(target_date, None)
                    await self._save()
                    await self._persistent_notification(
                        "Mealie-Eintrag bereits vorhanden",
                        f"Für {target_date} wurde während der Vorschlagssuche ein Abendessen "
                        "eingetragen. Es wurde nicht überschrieben.",
                        f"existing_dinner_{target_date}",
                    )
                    return

                workflow["current_recipe_id"] = candidate.recipe_id
                workflow["current_title"] = candidate.name
                await self._save()
                write_attempted = True
                result = await self._call_mealie(
                    "set_mealplan",
                    {
                        "config_entry_id": self._mealie_entry_id(),
                        "date": target_date,
                        "entry_type": "dinner",
                        "recipe_id": candidate.recipe_id,
                    },
                    return_response=True,
                )
                plan_id = self._plan_id_from_response(result)
                if plan_id is None:
                    raise RuntimeError("Mealie did not return an ID for the created mealplan")

                workflow["mealplan_id"] = plan_id
                workflow["status"] = "pending"
                self._new_round(workflow, target_date)
                await self._save()
                self._schedule_timeout(target_date, workflow)
                await self._notify_proposal(target_date, workflow, reason=reason)
            except Exception as err:
                mealplan_id = workflow.get("mealplan_id")
                if mealplan_id is not None:
                    log_message = (
                        "Mealplan entry %s was created for %s, but proposal setup failed "
                        "(error_type=%s)"
                    )
                    notification_title = "Mealplan angelegt, Abstimmung fehlgeschlagen"
                    notification_message = (
                        f"Für {target_date} wurde ein Eintrag in Mealie angelegt "
                        f"(Mealplan-ID {mealplan_id}), aber die Abstimmung konnte nicht "
                        "gestartet werden. Der Eintrag bleibt bestehen; bitte prüfe die "
                        "Benachrichtigungen manuell. Es wurde kein weiterer Vorschlag "
                        "automatisch angelegt."
                    )
                    log_args = (mealplan_id, target_date, type(err).__name__)
                elif write_attempted:
                    log_message = (
                        "Mealie write outcome is unconfirmed for %s (recipe_id=%s, "
                        "error_type=%s)"
                    )
                    notification_title = "Mealie-Erstellung nicht bestätigt"
                    notification_message = (
                        f"Für {target_date} wurde der Anlegeaufruf an Mealie gesendet, "
                        "aber Home Assistant konnte das Ergebnis nicht bestätigen. "
                        "Prüfe zuerst den Mealplan, bevor du manuell einen weiteren "
                        "Versuch startest. Es wurde kein automatischer weiterer Versuch "
                        "gestartet."
                    )
                    log_args = (
                        target_date,
                        workflow.get("current_recipe_id"),
                        type(err).__name__,
                    )
                else:
                    log_message = (
                        "Failed before creating Mealie entry for %s (recipe_id=%s, "
                        "error_type=%s)"
                    )
                    notification_title = "Rezeptvorschlag fehlgeschlagen"
                    notification_message = (
                        f"Für {target_date} wurde kein Eintrag in Mealie angelegt. "
                        "Prüfe Mealie- und Hermes-Verbindung; es wurde kein weiterer "
                        "Versuch automatisch gestartet."
                    )
                    log_args = (
                        target_date,
                        workflow.get("current_recipe_id"),
                        type(err).__name__,
                    )
                _LOGGER.exception(
                    log_message,
                    *log_args,
                )
                workflow["status"] = "error"
                workflow["error"] = type(err).__name__
                await self._save()
                await self._persistent_notification(
                    notification_title,
                    notification_message,
                    f"proposal_error_{target_date}",
                )

    def _new_round(self, workflow: dict[str, Any], target_date: str) -> None:
        proposal_id = uuid.uuid4().hex
        workflow["proposal_id"] = proposal_id
        workflow["action_id"] = proposal_action_id(target_date, proposal_id)
        workflow["deadline"] = (
            dt_util.utcnow() + timedelta(hours=self._vote_hours())
        ).isoformat()
        workflow["round"] = int(workflow.get("round", 0)) + 1

    async def _select_candidate(
        self, target_date: str, rejected_ids: list[str]
    ) -> tuple[RecipeCandidate | None, str]:
        blocked_terms = parse_blocked_ingredients(
            str(self.config.get(CONF_BLOCKED_INGREDIENTS, ""))
        )
        candidates = await self._get_candidates(set(rejected_ids), blocked_terms)
        if not candidates:
            if blocked_terms:
                return None, "Keine Mealie-Rezepte ohne die hart ausgeschlossenen Zutaten gefunden."
            return None, "In Mealie wurden keine weiteren Rezepte mit Zutaten gefunden."

        recent_meals = await self._get_recent_meals(target_date)
        target = date.fromisoformat(target_date)
        messages = build_selection_messages(
            target_date=target_date,
            weekday=self._weekday_de(target),
            candidates=candidates,
            rejected_ids=rejected_ids,
            recent_meals=recent_meals,
            family_rules=(
                str(self.config.get(CONF_FAMILY_RULES, ""))
                + ("\nHart ausgeschlossene Zutaten: " + ", ".join(blocked_terms) if blocked_terms else "")
            ),
        )
        response = await self._call_hermes(messages)
        selection = parse_selection_response(response, candidates)
        if selection.recipe_id is None:
            return None, selection.reason or "Hermes fand kein passendes Gericht."
        candidate = next(
            item for item in candidates if item.recipe_id == selection.recipe_id
        )
        return candidate, selection.reason

    async def _get_candidates(
        self, rejected_ids: set[str], blocked_terms: Sequence[str]
    ) -> list[RecipeCandidate]:
        summaries: dict[str, Mapping[str, Any]] = {}
        response = await self._call_mealie(
            "get_recipes",
            {
                "config_entry_id": self._mealie_entry_id(),
                "result_limit": RECIPE_PAGE_SIZE,
            },
            return_response=True,
        )
        recipe_items = extract_recipe_items(response or {})
        for item in recipe_items:
            recipe_uuid = extract_mealie_recipe_uuid(item)
            lookup_key = mealie_recipe_lookup_key(item)
            if not lookup_key:
                continue
            if recipe_uuid and recipe_uuid in rejected_ids:
                continue
            summaries[lookup_key] = item

        if not summaries:
            _LOGGER.warning(
                "Mealie get_recipes returned %d summaries, but none had a usable "
                "ID or slug (response keys: %s)",
                len(recipe_items),
                sorted(str(key) for key in (response or {}).keys()),
            )
            return []
        selected_summaries = list(summaries.values())
        random.SystemRandom().shuffle(selected_summaries)

        semaphore = asyncio.Semaphore(5)
        detail_stats = {
            "loaded": 0,
            "lookup_errors": 0,
            "non_mapping": 0,
            "missing_uuid": 0,
            "missing_name": 0,
            "normalization_failed": 0,
            "missing_or_nonlist_ingredients": 0,
            "empty_ingredient_lists": 0,
            "raw_ingredient_items": 0,
            "no_recognized_ingredients": 0,
            "rejected": 0,
            "blocked": 0,
        }
        detail_error_types: dict[str, int] = {}
        sample_response_keys: list[str] = []
        sample_recipe_keys: list[str] = []
        sample_ingredient_item_keys: list[str] = []

        async def load_detail(summary: Mapping[str, Any]) -> RecipeCandidate | None:
            lookup_key = mealie_recipe_lookup_key(summary)
            if not lookup_key:
                return None
            async with semaphore:
                try:
                    detail_response = await self._call_mealie(
                        "get_recipe",
                        {
                            "config_entry_id": self._mealie_entry_id(),
                            "recipe_id": lookup_key,
                        },
                        return_response=True,
                    )
                except Exception as err:
                    detail_stats["lookup_errors"] += 1
                    error_type = type(err).__name__
                    detail_error_types[error_type] = (
                        detail_error_types.get(error_type, 0) + 1
                    )
                    _LOGGER.debug("Skipping unreadable Mealie recipe %s: %s", lookup_key, err)
                    return None
            if isinstance(detail_response, Mapping) and not sample_response_keys:
                sample_response_keys.extend(
                    sorted(str(key) for key in detail_response.keys())
                )
            recipe = (detail_response or {}).get("recipe", detail_response or {})
            if not isinstance(recipe, Mapping):
                detail_stats["non_mapping"] += 1
                return None
            detail_stats["loaded"] += 1
            if not sample_recipe_keys:
                sample_recipe_keys.extend(sorted(str(key) for key in recipe.keys()))

            if not extract_mealie_recipe_uuid(recipe):
                detail_stats["missing_uuid"] += 1
            if not (recipe.get("name") or recipe.get("title")):
                detail_stats["missing_name"] += 1

            raw_ingredients = (
                recipe.get("recipeIngredient")
                or recipe.get("recipe_ingredient")
                or recipe.get("ingredients")
            )
            if isinstance(raw_ingredients, list):
                if not raw_ingredients:
                    detail_stats["empty_ingredient_lists"] += 1
                else:
                    detail_stats["raw_ingredient_items"] += len(raw_ingredients)
                    if not sample_ingredient_item_keys:
                        for item in raw_ingredients:
                            if isinstance(item, Mapping):
                                sample_ingredient_item_keys.extend(
                                    sorted(str(key) for key in item.keys())
                                )
                                break
            else:
                detail_stats["missing_or_nonlist_ingredients"] += 1

            candidate = normalize_recipe(recipe)
            if candidate is None:
                detail_stats["normalization_failed"] += 1
                return None
            if not candidate.ingredients:
                detail_stats["no_recognized_ingredients"] += 1
                return None
            if candidate.recipe_id in rejected_ids:
                detail_stats["rejected"] += 1
                return None
            if not filter_blocked_ingredients([candidate], blocked_terms):
                detail_stats["blocked"] += 1
                return None
            return candidate

        candidates: list[RecipeCandidate] = []
        for offset in range(0, len(selected_summaries), MAX_HERMES_CANDIDATES):
            batch = selected_summaries[offset : offset + MAX_HERMES_CANDIDATES]
            results = await asyncio.gather(
                *(load_detail(summary) for summary in batch),
                return_exceptions=True,
            )
            for result in results:
                if isinstance(result, RecipeCandidate):
                    candidates.append(result)
                elif isinstance(result, Exception):
                    _LOGGER.debug("Skipping a Mealie candidate after detail error: %s", result)
            if len(candidates) >= MAX_HERMES_CANDIDATES:
                break
        if not candidates:
            uuid_summary_count = sum(
                1
                for summary in summaries.values()
                if extract_mealie_recipe_uuid(summary)
            )
            _LOGGER.warning(
                "Mealie returned %d summaries (%d with UUID IDs, %d requiring "
                "slug lookup), but none produced a usable recipe. Detail diagnostics: "
                "stats=%s, error_types=%s, response_keys=%s, recipe_keys=%s, "
                "ingredient_item_keys=%s",
                len(summaries),
                uuid_summary_count,
                len(summaries) - uuid_summary_count,
                detail_stats,
                detail_error_types,
                sample_response_keys,
                sample_recipe_keys,
                sample_ingredient_item_keys,
            )
        return candidates[:MAX_HERMES_CANDIDATES]

    async def _get_recent_meals(self, target_date: str) -> list[str]:
        end = date.fromisoformat(target_date) - timedelta(days=1)
        start = dt_util.now().date() - timedelta(days=MAX_RECENT_DAYS)
        if end < start:
            return []
        response = await self._call_mealie(
            "get_mealplan",
            {
                "config_entry_id": self._mealie_entry_id(),
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
            },
            return_response=True,
        )
        entries = (response or {}).get("mealplan", [])
        recent: list[str] = []
        for item in entries if isinstance(entries, list) else []:
            if not isinstance(item, Mapping) or self._entry_type(item) != "dinner":
                continue
            recipe = item.get("recipe")
            name = recipe.get("name") if isinstance(recipe, Mapping) else None
            name = name or item.get("title")
            if name and str(name) not in recent:
                recent.append(str(name))
        return recent[-40:]

    async def _call_hermes(
        self, messages: list[dict[str, str]]
    ) -> str | list[Mapping[str, Any]]:
        base_url = str(self.config[CONF_HERMES_URL]).strip().rstrip("/")
        if base_url.endswith("/v1/chat/completions"):
            endpoint = base_url
        elif base_url.endswith("/v1"):
            endpoint = f"{base_url}/chat/completions"
        else:
            endpoint = f"{base_url}/v1/chat/completions"
        api_key = str(self.config[CONF_HERMES_API_KEY])
        payload = {
            "model": str(self.config.get(CONF_HERMES_MODEL, DEFAULT_HERMES_MODEL)),
            "messages": messages,
            "temperature": 0.2,
            "stream": False,
        }
        session = async_get_clientsession(self.hass)
        try:
            async with asyncio.timeout(90):
                async with session.post(
                    endpoint,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                ) as response:
                    if response.status != 200:
                        # Do not log the request headers or credential-bearing URL.
                        raise RuntimeError(f"Hermes API returned HTTP {response.status}")
                    body = await response.json(content_type=None)
        except (ClientError, TimeoutError, asyncio.TimeoutError) as err:
            raise RuntimeError("Hermes API request failed") from err

        choices = body.get("choices", []) if isinstance(body, Mapping) else []
        if not choices or not isinstance(choices[0], Mapping):
            raise RuntimeError("Hermes API returned no chat completion")
        message = choices[0].get("message", {})
        content = message.get("content") if isinstance(message, Mapping) else None
        if not isinstance(content, (str, list)):
            raise RuntimeError("Hermes API returned no text selection")
        return content

    async def _call_mealie(
        self,
        service: str,
        data: dict[str, Any],
        *,
        return_response: bool,
    ) -> Mapping[str, Any]:
        result = await self.hass.services.async_call(
            "mealie",
            service,
            data,
            blocking=True,
            return_response=return_response,
        )
        return result if isinstance(result, Mapping) else {}

    async def _get_mealplan(self, start_date: str, end_date: str) -> list[Mapping[str, Any]]:
        response = await self._call_mealie(
            "get_mealplan",
            {
                "config_entry_id": self._mealie_entry_id(),
                "start_date": start_date,
                "end_date": end_date,
            },
            return_response=True,
        )
        entries = response.get("mealplan", [])
        return [item for item in entries if isinstance(item, Mapping)] if isinstance(entries, list) else []

    async def _assert_managed_recipe(
        self, target_date: str, mealplan_id: Any, expected_recipe_id: str | None
    ) -> None:
        """Fail closed if the mealplan was removed or changed outside this integration."""
        if expected_recipe_id is None:
            raise ManualPlanChangeError("No expected recipe is recorded")
        entries = await self._get_mealplan(target_date, target_date)
        entry = next(
            (
                item
                for item in entries
                if matches_managed_recipe(item, mealplan_id, expected_recipe_id)
            ),
            None,
        )
        if entry is None:
            raise ManualPlanChangeError(
                f"Mealie dinner entry for {target_date} was edited or removed"
            )

    @staticmethod
    def _plan_id_from_response(response: Mapping[str, Any]) -> Any | None:
        return extract_created_mealplan_id(response)

    async def _write_candidate(
        self,
        target_date: str,
        mealplan_id: Any,
        candidate: RecipeCandidate,
        *,
        expected_recipe_id: str,
    ) -> None:
        await self._assert_managed_recipe(target_date, mealplan_id, expected_recipe_id)
        await self._call_mealie(
            "update_mealplan",
            {
                "config_entry_id": self._mealie_entry_id(),
                "mealplan_id": mealplan_id,
                "date": target_date,
                "entry_type": "dinner",
                "recipe_id": candidate.recipe_id,
            },
            return_response=True,
        )

    async def _write_note(
        self,
        target_date: str,
        mealplan_id: Any,
        title: str,
        text: str,
        *,
        expected_recipe_id: str,
    ) -> None:
        await self._assert_managed_recipe(target_date, mealplan_id, expected_recipe_id)
        await self._call_mealie(
            "update_mealplan",
            {
                "config_entry_id": self._mealie_entry_id(),
                "mealplan_id": mealplan_id,
                "date": target_date,
                "entry_type": "dinner",
                "note_title": title,
                "note_text": text,
            },
            return_response=True,
        )

    async def _async_handle_notification_action(self, event: Event) -> None:
        action = str(event.data.get("action", ""))
        if not action.startswith(NOTIFICATION_ACTION_PREFIX):
            return
        target_date = self._date_from_action(action)
        if target_date is None:
            return
        async with self._date_lock(target_date):
            workflow = self.workflows.get(target_date)
            if (
                not workflow
                or workflow.get("status") != "pending"
                or action != workflow.get("action_id")
            ):
                return
            deadline = self._parse_datetime(workflow.get("deadline"))
            if deadline is None or deadline <= dt_util.utcnow():
                await self._mark_accepted_locked(target_date, workflow)
                return
            self._cancel_timeout(target_date)
            workflow["status"] = "selecting"
            workflow["rejected_recipe_ids"] = list(workflow.get("rejected_recipe_ids", []))
            recipe_id = workflow.get("current_recipe_id")
            if recipe_id and recipe_id not in workflow["rejected_recipe_ids"]:
                workflow["rejected_recipe_ids"].append(recipe_id)
            workflow["action_id"] = None
            await self._save()
            await self._request_alternative(target_date, workflow)

    async def _request_alternative(
        self, target_date: str, workflow: dict[str, Any]
    ) -> None:
        mealplan_id = workflow.get("mealplan_id")
        previous_recipe_id = workflow.get("current_recipe_id")
        if mealplan_id is None:
            workflow["status"] = "error"
            await self._save()
            await self._persistent_notification(
                "Alternative konnte nicht gespeichert werden",
                f"Für {target_date} fehlt die Mealie-Plan-ID. Bitte prüfe den Eintrag manuell.",
                f"missing_plan_id_{target_date}",
            )
            return
        if not previous_recipe_id:
            workflow["status"] = "error"
            await self._save()
            await self._persistent_notification(
                "Alternative konnte nicht gespeichert werden",
                f"Für {target_date} fehlt die aktive Rezept-ID. Bitte prüfe Mealie manuell.",
                f"missing_recipe_id_{target_date}",
            )
            return

        try:
            await self._assert_managed_recipe(target_date, mealplan_id, previous_recipe_id)
            rejected_ids = [str(item) for item in workflow.get("rejected_recipe_ids", [])]
            candidate, reason = await self._select_candidate(target_date, rejected_ids)
            if candidate is None:
                await self._write_note(
                    target_date,
                    mealplan_id,
                    "Bitte manuell planen",
                    "Alle geeigneten automatischen Vorschläge wurden abgelehnt oder "
                    "es wurden keine weiteren Mealie-Rezepte gefunden.",
                    expected_recipe_id=previous_recipe_id,
                )
                workflow["status"] = "exhausted"
                workflow["current_recipe_id"] = None
                workflow["current_title"] = None
                workflow["action_id"] = None
                await self._save()
                await self._broadcast(
                    title=f"Kein akzeptiertes Gericht für {target_date}",
                    message=(
                        "Es gibt keinen weiteren passenden Vorschlag. In Mealie steht "
                        "ein Hinweis zur manuellen Planung."
                    ),
                    target_date=target_date,
                )
                return

            workflow["previous_recipe_id"] = previous_recipe_id
            workflow["pending_recipe_id"] = candidate.recipe_id
            workflow["pending_title"] = candidate.name
            workflow["status"] = "creating"
            await self._save()
            await self._write_candidate(
                target_date,
                mealplan_id,
                candidate,
                expected_recipe_id=previous_recipe_id,
            )
            workflow["current_recipe_id"] = candidate.recipe_id
            workflow["current_title"] = candidate.name
            workflow.pop("previous_recipe_id", None)
            workflow.pop("pending_recipe_id", None)
            workflow.pop("pending_title", None)
            workflow["status"] = "pending"
            self._new_round(workflow, target_date)
            await self._save()
            self._schedule_timeout(target_date, workflow)
            await self._notify_proposal(target_date, workflow, reason=reason)
        except ManualPlanChangeError as err:
            await self._mark_manual_override_locked(target_date, workflow, str(err))
        except Exception as err:
            _LOGGER.exception("Failed to create an alternative for %s", target_date)
            self._cancel_timeout(target_date)
            workflow["status"] = "error"
            workflow["action_id"] = None
            workflow["error"] = type(err).__name__
            await self._save()
            await self._persistent_notification(
                "Alternativvorschlag fehlgeschlagen",
                f"Für {target_date} konnte nach dem Veto kein neuer Vorschlag gespeichert "
                "werden. Der bestehende Mealie-Eintrag wurde nicht überschrieben; bitte "
                "prüfe ihn manuell.",
                f"alternative_error_{target_date}",
            )

    async def _mark_manual_override_locked(
        self, target_date: str, workflow: dict[str, Any], reason: str
    ) -> None:
        """Stop automation without touching a Mealie entry changed by a person."""
        self._cancel_timeout(target_date)
        workflow["status"] = "manual_override"
        workflow["action_id"] = None
        workflow["error"] = "manual_mealie_change"
        workflow.pop("pending_recipe_id", None)
        workflow.pop("pending_title", None)
        workflow.pop("previous_recipe_id", None)
        await self._save()
        await self._persistent_notification(
            "Manuelle Mealie-Änderung erkannt",
            f"Der Mealie-Eintrag für {target_date} wurde geändert oder entfernt. "
            f"Das Voting wurde beendet, ohne den Eintrag zu überschreiben. {reason}",
            f"manual_override_{target_date}",
        )

    async def _accept(self, target_date: str, proposal_id: str) -> None:
        async with self._date_lock(target_date):
            workflow = self.workflows.get(target_date)
            if (
                not workflow
                or workflow.get("status") != "pending"
                or str(workflow.get("proposal_id", "")) != proposal_id
            ):
                return
            await self._mark_accepted_locked(target_date, workflow)

    async def _mark_accepted_locked(
        self, target_date: str, workflow: dict[str, Any]
    ) -> None:
        """Accept a proposal while the caller owns the date lock."""
        try:
            await self._assert_managed_recipe(
                target_date,
                workflow.get("mealplan_id"),
                workflow.get("current_recipe_id"),
            )
        except ManualPlanChangeError as err:
            await self._mark_manual_override_locked(target_date, workflow, str(err))
            return
        except Exception as err:
            _LOGGER.exception("Could not verify Mealie entry before accepting %s", target_date)
            self._cancel_timeout(target_date)
            workflow["status"] = "error"
            workflow["action_id"] = None
            workflow["error"] = type(err).__name__
            await self._save()
            await self._persistent_notification(
                "Mealie konnte nicht geprüft werden",
                f"Der Vorschlag für {target_date} wurde nicht automatisch angenommen, "
                "weil der aktuelle Mealie-Eintrag nicht überprüft werden konnte.",
                f"accept_verify_{target_date}",
            )
            return

        self._cancel_timeout(target_date)
        workflow["status"] = "accepted"
        workflow["accepted_at"] = dt_util.utcnow().isoformat()
        workflow["action_id"] = None
        await self._save()
        await self._broadcast(
            title=f"Gericht angenommen für {target_date}",
            message=(
                f"{workflow.get('current_title', 'Das Gericht')} wurde bestätigt: "
                f"Innerhalb von {self._vote_hours()} Stunden kam kein Gegenstimmen-Vote."
            ),
            target_date=target_date,
        )

    def _schedule_timeout(self, target_date: str, workflow: Mapping[str, Any]) -> None:
        self._cancel_timeout(target_date)
        deadline = self._parse_datetime(workflow.get("deadline"))
        if deadline is None:
            return
        delay = max(0.0, (deadline - dt_util.utcnow()).total_seconds())
        proposal_id = str(workflow.get("proposal_id", ""))

        @callback
        def _on_timeout(_now: datetime) -> None:
            self._spawn(self._accept(target_date, proposal_id))

        self._timeout_cancel[target_date] = async_call_later(
            self.hass,
            delay,
            _on_timeout,
        )

    def _cancel_timeout(self, target_date: str) -> None:
        cancel = self._timeout_cancel.pop(target_date, None)
        if cancel:
            cancel()

    async def _notify_proposal(
        self,
        target_date: str,
        workflow: dict[str, Any],
        *,
        reason: str = "",
    ) -> None:
        try:
            await self._assert_managed_recipe(
                target_date,
                workflow.get("mealplan_id"),
                workflow.get("current_recipe_id"),
            )
        except ManualPlanChangeError as err:
            await self._mark_manual_override_locked(target_date, workflow, str(err))
            return
        except Exception as err:
            _LOGGER.exception("Could not verify Mealie entry before notifying for %s", target_date)
            self._cancel_timeout(target_date)
            workflow["status"] = "error"
            workflow["action_id"] = None
            workflow["error"] = type(err).__name__
            await self._save()
            await self._persistent_notification(
                "Mealie konnte nicht geprüft werden",
                f"Der Vorschlag für {target_date} wurde nicht versendet, weil der aktuelle "
                "Mealie-Eintrag nicht verifiziert werden konnte.",
                f"notify_verify_{target_date}",
            )
            return

        title = f"Rezeptvorschlag für {target_date}"
        message = (
            f"{workflow.get('current_title', 'Neues Gericht')}\n\n"
            f"Für den geplanten Tag ({target_date}). Wenn das Gericht nicht passt, innerhalb von "
            f"{self._vote_hours()} Stunden auf „Dagegen“ tippen. Eine Gegenstimme reicht "
            "für einen neuen Vorschlag."
        )
        if reason:
            message += f"\n\nAuswahlgrund: {reason[:240]}"
        action_id = str(workflow.get("action_id", ""))
        successes = await self._broadcast(
            title=title,
            message=message,
            target_date=target_date,
            action_id=action_id,
        )
        if successes == 0:
            self._cancel_timeout(target_date)
            workflow["status"] = "error"
            workflow["action_id"] = None
            await self._save()
            await self._persistent_notification(
                "Rezeptvorschlag konnte nicht zugestellt werden",
                f"Der Vorschlag „{workflow.get('current_title')}“ ist in Mealie eingetragen, "
                "aber kein Home Assistant Companion App-Gerät konnte benachrichtigt werden. "
                "Die Abstimmung wurde abgebrochen. Der Mealie-Eintrag wurde nicht überschrieben.",
                f"notify_failure_{target_date}",
            )

    async def _notify_no_candidate(self, target_date: str, reason: str) -> None:
        message = (
            f"Für {target_date} wurde kein passendes Rezept aus Mealie gefunden. "
            "Es wurde kein neuer Mealplan-Eintrag angelegt."
        )
        if reason:
            message += f"\n\n{reason[:240]}"
        await self._broadcast(
            title="Kein Rezeptvorschlag verfügbar",
            message=message,
            target_date=target_date,
        )
        await self._persistent_notification(
            "Kein Rezeptvorschlag verfügbar",
            message,
            f"no_candidate_{target_date}",
        )

    async def _broadcast(
        self,
        *,
        title: str,
        message: str,
        target_date: str,
        action_id: str | None = None,
    ) -> int:
        services = self._notify_targets()
        successes = 0
        failures: list[str] = []
        data: dict[str, Any] = {
            "title": title,
            "message": message,
            "data": {
                "tag": f"mealie_recipe_{target_date.replace('-', '')}",
                "push": {"thread-id": f"mealie_recipe_{target_date}"},
            },
        }
        if action_id:
            data["data"]["actions"] = [{"action": action_id, "title": "Dagegen"}]

        for service in services:
            try:
                await self.hass.services.async_call(
                    "notify", service, data, blocking=True
                )
                successes += 1
            except Exception as err:
                _LOGGER.warning("Notification via notify.%s failed: %s", service, err)
                failures.append(service)
        if failures and successes:
            failed_targets = ", ".join(f"notify.{service}" for service in failures)
            await self._persistent_notification(
                "Einige Benachrichtigungen fehlgeschlagen",
                f"Für {target_date} konnten diese Geräte nicht benachrichtigt werden: "
                f"{failed_targets}.",
                f"notify_partial_{target_date}",
            )
        return successes

    def _notify_targets(self) -> list[str]:
        available = discover_mobile_app_services(
            self.hass.services.async_services().get("notify", {})
        )
        return normalize_mobile_app_selection(
            self.config.get(CONF_NOTIFY_SERVICES),
            available,
            self.hass.states.async_entity_ids("notify"),
        )

    async def _persistent_notification(
        self, title: str, message: str, notification_id: str
    ) -> None:
        try:
            await self.hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": title,
                    "message": message,
                    "notification_id": f"{DOMAIN}_{notification_id}",
                },
                blocking=True,
            )
        except Exception:
            _LOGGER.debug("Could not create persistent notification", exc_info=True)

    @staticmethod
    def _parse_datetime(value: Any) -> datetime | None:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value))
        except ValueError:
            return None
        return dt_util.as_utc(parsed)

    @staticmethod
    def _entry_type(entry: Mapping[str, Any]) -> str:
        return str(entry.get("entry_type") or entry.get("entryType") or "").lower()

    @staticmethod
    def _entry_recipe_id(entry: Mapping[str, Any]) -> str | None:
        recipe_id = mealplan_recipe_id(entry)
        return str(recipe_id) if recipe_id is not None else None

    @staticmethod
    def _entry_id(entry: Mapping[str, Any]) -> Any | None:
        return mealplan_entry_id(entry)

    @staticmethod
    def _date_from_action(action: str) -> str | None:
        parts = action.split("_", 3)
        if len(parts) != 4 or parts[0] != "MEALIE" or parts[1] != "REJECT":
            return None
        date_token = parts[2]
        if len(date_token) != 8 or not date_token.isdigit():
            return None
        return f"{date_token[:4]}-{date_token[4:6]}-{date_token[6:8]}"

    @staticmethod
    def _weekday_de(target: date) -> str:
        return ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"][
            target.weekday()
        ]
