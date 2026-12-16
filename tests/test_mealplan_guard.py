from __future__ import annotations

import unittest

from custom_components.mealie_recipe_voting.mealplan import (
    extract_created_mealplan_id,
    matches_managed_recipe,
    mealplan_recipe_id,
)


class ManagedMealplanGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.entry = {
            "id": 42,
            "entry_type": "dinner",
            "recipe": {"id": "recipe-1", "name": "Kartoffelsuppe"},
        }

    def test_extracts_id_from_asdict_mealie_response(self) -> None:
        response = {"mealplan": {"mealplan_id": 192, "recipe_id": "recipe-1"}}
        self.assertEqual(extract_created_mealplan_id(response), 192)

    def test_extracts_legacy_id_and_list_response(self) -> None:
        self.assertEqual(extract_created_mealplan_id({"mealplan": {"id": 42}}), 42)
        self.assertEqual(
            extract_created_mealplan_id(
                {"mealplan": [{"mealplanId": 43}, {"mealplan_id": 44}]}
            ),
            43,
        )

    def test_accepts_entry_only_when_id_type_and_recipe_match(self) -> None:
        self.assertTrue(matches_managed_recipe(self.entry, 42, "recipe-1"))

    def test_rejects_manual_recipe_change(self) -> None:
        changed = {**self.entry, "recipe": {"id": "manual-recipe", "name": "Manuell"}}
        self.assertFalse(matches_managed_recipe(changed, 42, "recipe-1"))

    def test_rejects_deleted_note_or_wrong_entry(self) -> None:
        note = {"id": 42, "entry_type": "dinner", "title": "Manuell geplant"}
        lunch = {**self.entry, "entry_type": "lunch"}
        self.assertFalse(matches_managed_recipe(note, 42, "recipe-1"))
        self.assertFalse(matches_managed_recipe(lunch, 42, "recipe-1"))
        self.assertFalse(matches_managed_recipe(self.entry, 99, "recipe-1"))

    def test_accepts_camel_case_native_api_fields(self) -> None:
        entry = {
            "id": 42,
            "entryType": "dinner",
            "recipeId": "recipe-1",
        }
        self.assertTrue(matches_managed_recipe(entry, "42", "recipe-1"))

    def test_accepts_serialized_mealie_nested_recipe_id(self) -> None:
        recipe_id = "1f2b41ad-1eb3-48bf-b71f-27fca6818799"
        entry = {
            "mealplan_id": 192,
            "entry_type": "dinner",
            "recipe": {
                "recipe_id": recipe_id,
                "name": "Cordon bleu",
                "slug": "cordon-bleu",
            },
        }
        self.assertEqual(mealplan_recipe_id(entry), recipe_id)
        self.assertTrue(matches_managed_recipe(entry, 192, recipe_id))


if __name__ == "__main__":
    unittest.main()
