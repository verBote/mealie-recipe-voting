from __future__ import annotations

import unittest

from custom_components.mealie_recipe_voting.mealplan import matches_managed_recipe


class ManagedMealplanGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.entry = {
            "id": 42,
            "entry_type": "dinner",
            "recipe": {"id": "recipe-1", "name": "Kartoffelsuppe"},
        }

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


if __name__ == "__main__":
    unittest.main()
