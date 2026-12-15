from __future__ import annotations

from datetime import date
import unittest

from custom_components.mealie_recipe_voting.schedule import target_date_for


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


if __name__ == "__main__":
    unittest.main()
