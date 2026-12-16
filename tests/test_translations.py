from __future__ import annotations

import json
from pathlib import Path
import unittest


TRANSLATIONS = (
    Path(__file__).parents[1]
    / "custom_components"
    / "mealie_recipe_voting"
    / "translations"
)


class TranslationTests(unittest.TestCase):
    def test_all_locales_have_config_and_options_keys(self) -> None:
        required_config = {
            "mealie_config_entry_id",
            "hermes_url",
            "hermes_api_key",
            "planning_time",
            "vote_hours",
            "lead_days",
            "family_rules",
            "blocked_ingredients",
            "notify_services",
        }
        for locale in ("en", "de"):
            with self.subTest(locale=locale):
                data = json.loads((TRANSLATIONS / f"{locale}.json").read_text())
                config = data["config"]["step"]["user"]["data"]
                options = data["options"]["step"]["init"]["data"]
                self.assertTrue(required_config.issubset(config))
                self.assertTrue(required_config - {"mealie_config_entry_id", "hermes_url", "hermes_api_key"} <= options.keys())
                self.assertEqual(
                    data["entity"]["button"]["run_now"]["name"],
                    "Rezeptplanung jetzt starten"
                    if locale == "de"
                    else "Start recipe planning now",
                )


if __name__ == "__main__":
    unittest.main()
