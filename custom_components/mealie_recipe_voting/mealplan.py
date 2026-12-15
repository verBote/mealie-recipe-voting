"""Pure helpers for protecting manually edited Mealie plan entries."""

from __future__ import annotations

from typing import Any, Mapping


def matches_managed_recipe(
    entry: Mapping[str, Any], mealplan_id: Any, expected_recipe_id: str | None
) -> bool:
    """Return whether a Mealie entry still matches the recipe tracked by the workflow."""
    if expected_recipe_id is None:
        return False

    entry_id = entry.get("id") or entry.get("mealplan_id") or entry.get("mealplanId")
    if entry_id is None or str(entry_id) != str(mealplan_id):
        return False

    entry_type = str(entry.get("entry_type") or entry.get("entryType") or "").lower()
    if entry_type != "dinner":
        return False

    recipe_id = entry.get("recipe_id") or entry.get("recipeId")
    recipe = entry.get("recipe")
    if not recipe_id and isinstance(recipe, Mapping):
        recipe_id = recipe.get("id") or recipe.get("slug")
    return recipe_id is not None and str(recipe_id) == str(expected_recipe_id)
