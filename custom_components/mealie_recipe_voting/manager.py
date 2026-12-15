"""Home Assistant orchestration for the Mealie voting workflow."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
import logging
import random
import uuid
from typing import Any, Mapping

from aiohttp import ClientError
from homeassistant.core import Event, HomeAssistant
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
    MAX_RECIPE_PAGES,
    MIN_LEAD_DAYS,
    NOTIFICATION_ACTION_PREFIX,
    RECIPE_PAGE_SIZE,
    STORAGE_VERSION,
)
from .selection import (
    RecipeCandidate,
    build_selection_messages,
    extract_recipe_items,
    filter_blocked_ingredients,
    normalize_recipe,
    parse_blocked_ingredients,
    parse_selection_response,
    proposal_action_id,
)
from .schedule import target_date_for

_LOGGER = logging.getLogger(__name__)
EVENT_NOTIFICATION_ACTION = "mobile_app_notification_action"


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
            EVENT_NOTIFICATION_ACTION, self._async_handle_notification_action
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

    def _daily_tick(self, _now: datetime) -> None:
        """Start today's proposal for the configured lead time."""
        target = target_date_for(dt_util.now().date(), self._lead_days()).isoformat()
        self._spawn(self._start_for_date(target))

    def _plan_time(self):
        value = str(self.config.get(CONF_PLAN_TIME, DEFAULT_PLAN_TIME))
        try:
            return datetime.strptime(value, "%H:%M").time()
        except ValueError:
            _LOGGER.error("Invalid planning time %r; using %s", value, DEFAULT_PLAN_TIME)
            return datetime.strptime(DEFAULT_PLAN_TIME, "%H:%M").time()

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
            if workflow.get("status") not in {"accepted", "exhausted", "error"}:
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
                deadline = self._parse_datetime(workflow.get("deadline"))
                if deadline is None or deadline <= dt_util.utcnow():
                    await self._accept(target_date, str(workflow.get("proposal_id", "")))
                    continue
                self._schedule_timeout(target_date, workflow)
                await self._notify_proposal(target_date, workflow)
            elif status in {"selecting", "creating"}:
                self._spawn(self._recover_incomplete(target_date))

    async def _recover_incomplete(self, target_date: str) -> None:
        """Recover an interrupted create/alternate operation conservatively."""
        async with self._date_lock(target_date):
            workflow = self.workflows.get(target_date)
            if not workflow or workflow.get("status") not in {"selecting", "creating"}:
                return
            plan_id = workflow.get("mealplan_id")
            if workflow.get("status") == "selecting" and plan_id is not None:
                await self._request_alternative(target_date, workflow)
                return

            if (
                workflow.get("status") == "creating"
                and plan_id is not None
                and workflow.get("current_recipe_id")
            ):
                # Updating the same recipe is idempotent if HA stopped after the
                # write but before persisting the new pending proposal.
                await self._call_mealie(
                    "update_mealplan",
                    {
                        "config_entry_id": self._mealie_entry_id(),
                        "mealplan_id": plan_id,
                        "date": target_date,
                        "entry_type": "dinner",
                        "recipe_id": workflow["current_recipe_id"],
                    },
                    return_response=True,
                )
                workflow["status"] = "pending"
                self._new_round(workflow, target_date)
                await self._save()
                self._schedule_timeout(target_date, workflow)
                await self._notify_proposal(target_date, workflow)
                return

            # A plan write may have succeeded just before HA stopped. Recover only
            # when the exact recipe created by this workflow is present.
            entries = await self._get_mealplan(target_date, target_date)
            recipe_id = str(workflow.get("current_recipe_id", ""))
            entry = next(
                (
                    item
                    for item in entries
                    if self._entry_type(item) == "dinner"
                    and self._entry_recipe_id(item) == recipe_id
                ),
                None,
            )
            if entry is None:
                workflow["status"] = "error"
                workflow["error"] = "Incomplete plan write could not be recovered"
                await self._save()
                await self._persistent_notification(
                    "Rezept-Voting konnte nicht wiederhergestellt werden",
                    f"Für {target_date} konnte der unterbrochene Mealie-Schreibvorgang "
                    "nicht sicher zugeordnet werden. Bitte den Eintrag prüfen.",
                    f"recovery_{target_date}",
                )
                return

            workflow["mealplan_id"] = self._entry_id(entry)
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
                    "Es wurden keine notify.mobile_app_* Dienste gefunden. "
                    "Installiere/aktiviere die Home Assistant Companion App oder "
                    "konfiguriere Notify-Dienste in den Integrationsoptionen.",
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
            # Re-check right before writing so we never silently overwrite a dinner
            # created manually after the tick started.
            existing_at_write = await self._get_mealplan(target_date, target_date)
            if any(self._entry_type(item) == "dinner" for item in existing_at_write):
                self.workflows.pop(target_date, None)
                await self._save()
                await self._persistent_notification(
                    "Mealie-Eintrag bereits vorhanden",
                    f"Für {target_date} existiert bereits ein Abendessen. Es wurde nicht "
                    "überschrieben; passe den Eintrag bei Bedarf manuell an.",
                    f"existing_dinner_{target_date}",
                )
                return
            self.workflows[target_date] = workflow
            await self._save()

            try:
                candidate, reason = await self._select_candidate(target_date, [])
                if candidate is None:
                    self.workflows.pop(target_date, None)
                    await self._save()
                    await self._notify_no_candidate(target_date, reason)
                    return

                workflow["current_recipe_id"] = candidate.recipe_id
                workflow["current_title"] = candidate.name
                await self._save()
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
                    plan_id = await self._find_plan_id(target_date, candidate.recipe_id)
                if plan_id is None:
                    raise RuntimeError("Mealie did not return an ID for the created mealplan")

                workflow["mealplan_id"] = plan_id
                workflow["status"] = "pending"
                self._new_round(workflow, target_date)
                await self._save()
                self._schedule_timeout(target_date, workflow)
                await self._notify_proposal(target_date, workflow, reason=reason)
            except Exception as err:
                _LOGGER.exception("Failed to create proposal for %s", target_date)
                workflow["status"] = "error"
                workflow["error"] = type(err).__name__
                await self._save()
                await self._persistent_notification(
                    "Rezeptvorschlag fehlgeschlagen",
                    f"Für {target_date} konnte kein Vorschlag in Mealie angelegt werden. "
                    "Prüfe Mealie- und Hermes-Verbindung; es wurde kein weiterer Versuch "
                    "automatisch gestartet.",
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
        candidates = await self._get_candidates(set(rejected_ids))
        blocked_terms = parse_blocked_ingredients(
            str(self.config.get(CONF_BLOCKED_INGREDIENTS, ""))
        )
        candidates = filter_blocked_ingredients(candidates, blocked_terms)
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
            family_rules=str(self.config.get(CONF_FAMILY_RULES, "")),
        )
        response = await self._call_hermes(messages)
        selection = parse_selection_response(response, candidates)
        if selection.recipe_id is None:
            return None, selection.reason or "Hermes fand kein passendes Gericht."
        candidate = next(
            item for item in candidates if item.recipe_id == selection.recipe_id
        )
        return candidate, selection.reason

    async def _get_candidates(self, rejected_ids: set[str]) -> list[RecipeCandidate]:
        summaries: dict[str, Mapping[str, Any]] = {}
        for page in range(1, MAX_RECIPE_PAGES + 1):
            response = await self._call_mealie(
                "get_recipes",
                {
                    "config_entry_id": self._mealie_entry_id(),
                    "result_limit": RECIPE_PAGE_SIZE,
                    "page": page,
                },
                return_response=True,
            )
            items = extract_recipe_items(response or {})
            if not items:
                break
            for item in items:
                key = str(item.get("id") or item.get("slug") or "")
                if key and key not in rejected_ids:
                    summaries[key] = item
            page_data = (response or {}).get("recipes", {})
            total_pages = page_data.get("total_pages", page_data.get("totalPages")) \
                if isinstance(page_data, Mapping) else None
            if total_pages is not None and page >= int(total_pages):
                break
            if total_pages is None and len(items) < RECIPE_PAGE_SIZE:
                break

        if not summaries:
            return []
        selected_summaries = list(summaries.values())
        if len(selected_summaries) > MAX_HERMES_CANDIDATES:
            selected_summaries = random.SystemRandom().sample(
                selected_summaries, MAX_HERMES_CANDIDATES
            )

        semaphore = asyncio.Semaphore(5)

        async def load_detail(summary: Mapping[str, Any]) -> RecipeCandidate | None:
            recipe_id = str(summary.get("id") or summary.get("slug") or "")
            if not recipe_id:
                return None
            async with semaphore:
                try:
                    response = await self._call_mealie(
                        "get_recipe",
                        {
                            "config_entry_id": self._mealie_entry_id(),
                            "recipe_id": recipe_id,
                        },
                        return_response=True,
                    )
                except Exception as err:
                    _LOGGER.debug("Skipping unreadable Mealie recipe %s: %s", recipe_id, err)
                    return None
            recipe = (response or {}).get("recipe", response or {})
            if not isinstance(recipe, Mapping):
                return None
            candidate = normalize_recipe(recipe)
            if candidate is None or not candidate.ingredients:
                return None
            if candidate.recipe_id in rejected_ids:
                return None
            return candidate

        results = await asyncio.gather(
            *(load_detail(summary) for summary in selected_summaries),
            return_exceptions=True,
        )
        candidates: list[RecipeCandidate] = []
        for result in results:
            if isinstance(result, RecipeCandidate):
                candidates.append(result)
            elif isinstance(result, Exception):
                _LOGGER.debug("Skipping a Mealie candidate after detail error: %s", result)
        return candidates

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

    async def _find_plan_id(self, target_date: str, recipe_id: str) -> Any | None:
        entries = await self._get_mealplan(target_date, target_date)
        for item in entries:
            if self._entry_type(item) == "dinner" and self._entry_recipe_id(item) == recipe_id:
                return self._entry_id(item)
        return None

    @staticmethod
    def _plan_id_from_response(response: Mapping[str, Any]) -> Any | None:
        mealplan = response.get("mealplan")
        if isinstance(mealplan, Mapping):
            return mealplan.get("id")
        if isinstance(mealplan, list) and mealplan and isinstance(mealplan[0], Mapping):
            return mealplan[0].get("id")
        return None

    async def _write_candidate(
        self, target_date: str, mealplan_id: Any, candidate: RecipeCandidate
    ) -> None:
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
        self, target_date: str, mealplan_id: Any, title: str, text: str
    ) -> None:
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
            if deadline is not None and deadline <= dt_util.utcnow():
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
        if mealplan_id is None:
            workflow["status"] = "error"
            await self._save()
            await self._persistent_notification(
                "Alternative konnte nicht gespeichert werden",
                f"Für {target_date} fehlt die Mealie-Plan-ID. Bitte prüfe den Eintrag manuell.",
                f"missing_plan_id_{target_date}",
            )
            return

        try:
            await self._write_note(
                target_date,
                mealplan_id,
                "Alternativvorschlag wird gesucht",
                "Der vorherige Rezeptvorschlag wurde abgelehnt.",
            )
            rejected_ids = [str(item) for item in workflow.get("rejected_recipe_ids", [])]
            candidate, reason = await self._select_candidate(target_date, rejected_ids)
            if candidate is None:
                await self._write_note(
                    target_date,
                    mealplan_id,
                    "Bitte manuell planen",
                    "Alle geeigneten automatischen Vorschläge wurden abgelehnt oder "
                    "es wurden keine weiteren Mealie-Rezepte gefunden.",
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

            workflow["current_recipe_id"] = candidate.recipe_id
            workflow["current_title"] = candidate.name
            workflow["status"] = "creating"
            await self._save()
            await self._write_candidate(target_date, mealplan_id, candidate)
            workflow["status"] = "pending"
            self._new_round(workflow, target_date)
            await self._save()
            self._schedule_timeout(target_date, workflow)
            await self._notify_proposal(target_date, workflow, reason=reason)
        except Exception as err:
            _LOGGER.exception("Failed to create an alternative for %s", target_date)
            workflow["status"] = "error"
            workflow["action_id"] = None
            workflow["error"] = type(err).__name__
            await self._save()
            await self._persistent_notification(
                "Alternativvorschlag fehlgeschlagen",
                f"Für {target_date} konnte nach dem Veto kein neuer Vorschlag gespeichert "
                "werden. Der Mealie-Eintrag wurde als manuell zu planender Hinweis markiert.",
                f"alternative_error_{target_date}",
            )
            try:
                await self._write_note(
                    target_date,
                    mealplan_id,
                    "Bitte manuell planen",
                    "Ein Rezept wurde abgelehnt, die automatische Alternative ist fehlgeschlagen.",
                )
            except Exception:
                _LOGGER.exception("Could not replace rejected recipe with a note for %s", target_date)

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
        self._timeout_cancel[target_date] = async_call_later(
            self.hass,
            delay,
            lambda _now: self._spawn(self._accept(target_date, proposal_id)),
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
            mealplan_id = workflow.get("mealplan_id")
            if mealplan_id is not None:
                try:
                    await self._write_note(
                        target_date,
                        mealplan_id,
                        "Bitte manuell planen",
                        "Die Benachrichtigung konnte nicht zugestellt werden; "
                        "dieser Vorschlag wurde nicht abgestimmt.",
                    )
                except Exception:
                    _LOGGER.exception("Could not mark undelivered proposal for %s", target_date)
            await self._save()
            await self._persistent_notification(
                "Rezeptvorschlag konnte nicht zugestellt werden",
                f"Der Vorschlag „{workflow.get('current_title')}“ ist in Mealie eingetragen, "
                "aber kein Home Assistant Companion App-Gerät konnte benachrichtigt werden. "
                "Die Abstimmung wurde abgebrochen; bitte plane manuell.",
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
        return successes

    def _notify_targets(self) -> list[str]:
        override = str(self.config.get(CONF_NOTIFY_SERVICES, "")).strip()
        if override:
            targets = [part.strip() for part in override.split(",") if part.strip()]
            return [target.removeprefix("notify.") for target in targets]

        available = self.hass.services.async_services().get("notify", {})
        return sorted(
            service for service in available if service.startswith("mobile_app_")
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
        recipe_id = entry.get("recipe_id") or entry.get("recipeId")
        recipe = entry.get("recipe")
        if recipe_id is None and isinstance(recipe, Mapping):
            recipe_id = recipe.get("id") or recipe.get("slug")
        return str(recipe_id) if recipe_id is not None else None

    @staticmethod
    def _entry_id(entry: Mapping[str, Any]) -> Any | None:
        return entry.get("id") or entry.get("mealplan_id") or entry.get("mealplanId")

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
