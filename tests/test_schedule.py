from __future__ import annotations

from datetime import date
import unittest

from custom_components.mealie_recipe_voting.schedule import (
    parse_planning_time,
    target_date_for,
)


class TargetDateTests(unittest.TestCase):
    def test_default_five_day_offset(self) -> None:
        self.assertEqual(
            target_date_for(date(2026, 12, 15), 5),
            date(2026, 12, 20),
        )

    def test_lead_days_can_be_changed(self) -> None:
        self.assertEqual(
            target_date_for(date(2026, 12, 15), 2),
            date(2026, 12, 17),
        )

    def test_rejects_lead_days_outside_supported_range(self) -> None:
        for value in (0, 31):
            with self.subTest(value=value), self.assertRaises(ValueError):
                target_date_for(date(2026, 12, 15), value)

    def test_parse_planning_time_requires_strict_hhmm(self) -> None:
        self.assertEqual(parse_planning_time("09:05").hour, 9)
        with self.assertRaises(ValueError):
            parse_planning_time("9:05")
        with self.assertRaises(ValueError):
            parse_planning_time("25:00")


if __name__ == "__main__":
    unittest.main()
