"""Tests for the actionable Companion App target selector."""

import unittest

from custom_components.mealie_recipe_voting.notify_targets import (
    discover_mobile_app_services,
    mobile_app_service_options,
    normalize_mobile_app_selection,
)


class NotifyTargetSelectionTests(unittest.TestCase):
    services = {
        "send_message": object(),
        "notify": object(),
        "mobile_app_iphone": object(),
        "mobile_app_iphone_2": object(),
        "mobile_app_laura": object(),
    }
    entities = {
        "notify.iphone",
        "notify.iphone_2",
        "notify.laura",
    }

    def test_discovers_only_per_device_companion_services(self) -> None:
        self.assertEqual(
            discover_mobile_app_services(self.services),
            ["mobile_app_iphone", "mobile_app_iphone_2", "mobile_app_laura"],
        )

    def test_selector_uses_notify_entity_ids_as_device_labels(self) -> None:
        self.assertEqual(
            mobile_app_service_options(self.services, self.entities),
            [
                {"value": "mobile_app_iphone", "label": "notify.iphone"},
                {"value": "mobile_app_iphone_2", "label": "notify.iphone_2"},
                {"value": "mobile_app_laura", "label": "notify.laura"},
            ],
        )

    def test_missing_or_legacy_blank_value_defaults_to_all_services(self) -> None:
        expected = ["mobile_app_iphone", "mobile_app_iphone_2", "mobile_app_laura"]
        self.assertEqual(
            normalize_mobile_app_selection(None, self.services, self.entities), expected
        )
        self.assertEqual(
            normalize_mobile_app_selection("", self.services, self.entities), expected
        )

    def test_legacy_entity_names_map_to_actionable_service_names(self) -> None:
        self.assertEqual(
            normalize_mobile_app_selection(
                "notify.iphone, notify.iphone_2, notify.iphone",
                self.services,
                self.entities,
            ),
            ["mobile_app_iphone", "mobile_app_iphone_2"],
        )

    def test_explicit_multi_select_values_and_empty_selection_are_preserved(self) -> None:
        self.assertEqual(
            normalize_mobile_app_selection(
                ["mobile_app_laura", "notify.iphone_2"], self.services, self.entities
            ),
            ["mobile_app_laura", "mobile_app_iphone_2"],
        )
        self.assertEqual(
            normalize_mobile_app_selection([], self.services, self.entities), []
        )


if __name__ == "__main__":
    unittest.main()
