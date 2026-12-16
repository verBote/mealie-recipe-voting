"""Pure helpers for protecting manually edited Mealie plan entries."""

from __future__ import annotations

from typing import Any, Mapping


def mealplan_entry_id(entry: Mapping[str, Any]) -> Any | None:
    """Extract a mealplan ID from native or serialized Mealie field names."""
    for key in ("id", "mealplan_id", "mealplanId"):
        value = entry.get(key)
        if value is not None:
            return value
    return None


def mealplan_recipe_id(entry: Mapping[str, Any]) -> Any | None:
    """Extract a recipe ID from native or serialized Mealie mealplan fields."""
    for key in ("recipe_id", "recipeId"):
        value = entry.get(key)
        if value is not None:
            return value

    recipe = entry.get("recipe")
    if isinstance(recipe, Mapping):
        for key in ("id", "recipe_id", "recipeId"):
            value = recipe.get(key)
            if value is not None:
                return value
        return recipe.get("slug")
    return None


def extract_created_mealplan_id(response: Mapping[str, Any]) -> Any | None:
    """Read the ID returned by HA's Mealie set_mealplan response."""
    mealplan = response.get("mealplan")
    if isinstance(mealplan, Mapping):
        return mealplan_entry_id(mealplan)
    if isinstance(mealplan, list):
        for entry in mealplan:
            if isinstance(entry, Mapping):
                entry_id = mealplan_entry_id(entry)
                if entry_id is not None:
                    return entry_id
    return None


def matches_managed_recipe(
    entry: Mapping[str, Any], mealplan_id: Any, expected_recipe_id: str | None
) -> bool:
    """Return whether a Mealie entry still matches the recipe tracked by the workflow."""
    if expected_recipe_id is None:
        return False

    entry_id = mealplan_entry_id(entry)
    if entry_id is None or str(entry_id) != str(mealplan_id):
        return False

    entry_type = str(entry.get("entry_type") or entry.get("entryType") or "").lower()
    if entry_type != "dinner":
        return False

    recipe_id = mealplan_recipe_id(entry)
    return recipe_id is not None and str(recipe_id) == str(expected_recipe_id)
