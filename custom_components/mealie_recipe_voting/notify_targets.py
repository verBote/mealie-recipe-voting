"""Helpers for selecting actionable Home Assistant notify services."""

from collections.abc import Iterable
from typing import Any


def discover_mobile_app_services(service_names: Iterable[str]) -> list[str]:
    """Return all per-device Companion App services, normalized to bare names."""
    return sorted(
        {
            normalized
            for name in service_names
            if isinstance(name, str)
            and (normalized := name.strip().removeprefix("notify.")).startswith(
                "mobile_app_"
            )
        }
    )


def mobile_app_service_options(
    service_names: Iterable[str], notify_entity_ids: Iterable[str]
) -> list[dict[str, str]]:
    """Build selector options, using the matching notify entity as its label."""
    entity_ids = set(notify_entity_ids)
    options: list[dict[str, str]] = []
    for service in discover_mobile_app_services(service_names):
        entity_candidates = (
            f"notify.{service.removeprefix('mobile_app_')}",
            f"notify.{service}",
        )
        label = next(
            (entity_id for entity_id in entity_candidates if entity_id in entity_ids),
            f"notify.{service}",
        )
        options.append({"value": service, "label": label})
    return options


def normalize_mobile_app_selection(
    value: Any,
    service_names: Iterable[str],
    notify_entity_ids: Iterable[str] = (),
) -> list[str]:
    """Normalize defaults and legacy comma-separated values to service names.

    An unset or legacy blank string means "all available devices". An explicit
    empty list means the user selected none.
    """
    available = discover_mobile_app_services(service_names)
    if value is None:
        return available
    if isinstance(value, str):
        if not value.strip():
            return available
        requested = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, (list, tuple, set)):
        requested = [str(part).strip() for part in value if str(part).strip()]
    else:
        return available

    entity_to_service: dict[str, str] = {}
    entity_ids = set(notify_entity_ids)
    for service in available:
        full_entity_id = f"notify.{service}"
        alias_entity_id = f"notify.{service.removeprefix('mobile_app_')}"
        if full_entity_id in entity_ids:
            entity_to_service[full_entity_id] = service
        if alias_entity_id in entity_ids:
            entity_to_service[alias_entity_id] = service

    selected: list[str] = []
    for original in requested:
        target = original.removeprefix("service:")
        if target in available:
            service = target
        else:
            service = entity_to_service.get(target)
            if service is None and target.startswith("notify."):
                bare_target = target.removeprefix("notify.")
                if bare_target in available:
                    service = bare_target
        if service is not None and service not in selected:
            selected.append(service)
    return selected
