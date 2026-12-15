"""Pure scheduling helpers."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from .const import MAX_LEAD_DAYS, MIN_LEAD_DAYS


def target_date_for(today: date, lead_days: int) -> date:
    """Return the planned date after validating the configured offset."""
    if isinstance(lead_days, bool) or not MIN_LEAD_DAYS <= int(lead_days) <= MAX_LEAD_DAYS:
        raise ValueError(
            f"lead_days must be between {MIN_LEAD_DAYS} and {MAX_LEAD_DAYS}"
        )
    return today + timedelta(days=int(lead_days))


def parse_planning_time(value: str) -> time:
    """Parse a strict 24-hour HH:MM value."""
    try:
        parsed = datetime.strptime(value, "%H:%M").time()
    except (TypeError, ValueError) as err:
        raise ValueError("planning time must use HH:MM") from err
    if parsed.strftime("%H:%M") != value:
        raise ValueError("planning time must use HH:MM")
    return parsed
