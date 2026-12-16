from __future__ import annotations

import unittest

from custom_components.mealie_recipe_voting.selection import (
    RecipeCandidate,
    build_selection_messages,
    extract_mealie_recipe_uuid,
    extract_recipe_items,
    filter_blocked_ingredients,
    is_mealie_recipe_id,
    mealie_recipe_lookup_key,
    normalize_recipe,
    parse_blocked_ingredients,
    parse_selection_response,
    proposal_action_id,
)


class RecipeNormalizationTests(unittest.TestCase):
    def test_extracts_mealie_service_recipe_items(self) -> None:
        response = {
            "recipes": {
                "items": [
                    {
                        "recipe_id": "1f2b41ad-1eb3-48bf-b71f-27fca6818799",
                        "name": "Kartoffelsuppe",
                        "slug": "kartoffelsuppe",
                    }
                ]
            }
        }
        summary = extract_recipe_items(response)[0]
        recipe_uuid = "1f2b41ad-1eb3-48bf-b71f-27fca6818799"
        self.assertEqual(extract_mealie_recipe_uuid(summary), recipe_uuid)
        self.assertEqual(mealie_recipe_lookup_key(summary), recipe_uuid)

    def test_normalizes_mealie_ingredient_objects(self) -> None:
        recipe = {
            "id": "a180b25e-14aa-431c-9f37-c8c0683afd62",
            "name": "Kartoffelsuppe",
            "recipeIngredient": [
                {"originalText": "500 g Kartoffeln"},
                {"food": {"name": "Karotten"}, "quantity": 2, "unit": None},
            ],
            "recipeCategory": [{"name": "Suppe"}],
            "recipeTags": [{"name": "vegetarisch"}],
        }
        candidate = normalize_recipe(recipe)
        self.assertIsNotNone(candidate)
        assert candidate is not None
        self.assertEqual(candidate.recipe_id, "a180b25e-14aa-431c-9f37-c8c0683afd62")
        self.assertEqual(candidate.ingredients, ["500 g Kartoffeln", "2 Karotten"])
        self.assertEqual(candidate.categories, ["Suppe"])
        self.assertEqual(candidate.tags, ["vegetarisch"])

    def test_normalizes_mealie_note_only_ingredient_lines(self) -> None:
        candidate = normalize_recipe(
            {
                "id": "a180b25e-14aa-431c-9f37-c8c0683afd62",
                "name": "Tomatensuppe",
                "recipe_ingredient": [{"note": "500 g Tomaten"}],
            }
        )
        self.assertIsNotNone(candidate)
        assert candidate is not None
        self.assertEqual(candidate.ingredients, ["500 g Tomaten"])

    def test_rejects_recipe_without_stable_id_or_name(self) -> None:
        self.assertIsNone(normalize_recipe({"name": "Ohne ID"}))
        self.assertIsNone(normalize_recipe({"id": "recipe-1"}))
        self.assertIsNone(
            normalize_recipe(
                {"slug": "kartoffelsuppe", "name": "Kartoffelsuppe"}
            )
        )

    def test_mealie_recipe_ids_must_be_uuids(self) -> None:
        self.assertTrue(is_mealie_recipe_id("a180b25e-14aa-431c-9f37-c8c0683afd62"))
        self.assertFalse(is_mealie_recipe_id("kartoffelsuppe"))

    def test_recipe_detail_lookup_prefers_uuid_id(self) -> None:
        self.assertEqual(
            mealie_recipe_lookup_key(
                {
                    "id": "a180b25e-14aa-431c-9f37-c8c0683afd62",
                    "slug": "kartoffelsuppe",
                }
            ),
            "a180b25e-14aa-431c-9f37-c8c0683afd62",
        )

    def test_recipe_detail_lookup_falls_back_to_slug_but_not_for_writes(self) -> None:
        summary = {"id": None, "slug": "kartoffelsuppe"}
        self.assertEqual(mealie_recipe_lookup_key(summary), "kartoffelsuppe")
        self.assertFalse(is_mealie_recipe_id(mealie_recipe_lookup_key(summary)))
        self.assertIsNone(mealie_recipe_lookup_key({}))

    def test_normalizes_recipe_id_alias_from_mealie_service(self) -> None:
        candidate = normalize_recipe(
            {
                "recipe_id": "1f2b41ad-1eb3-48bf-b71f-27fca6818799",
                "name": "Cordon bleu",
                "ingredients": [{"display": "Kalbfleisch"}],
                "categories": [],
                "tags": [],
            }
        )
        self.assertIsNotNone(candidate)
        assert candidate is not None
        self.assertEqual(candidate.recipe_id, "1f2b41ad-1eb3-48bf-b71f-27fca6818799")
        self.assertEqual(candidate.ingredients, ["Kalbfleisch"])

    def test_normalizes_snake_case_mealie_service_fields(self) -> None:
        candidate = normalize_recipe(
            {
                "id": "9c286eba-cdc0-46ef-a661-dcd20bb5bfc2",
                "name": "Tomatenreis",
                "recipe_ingredient": [{"original_text": "150 g Reis"}],
                "recipe_category": [{"name": "Hauptgericht"}],
                "recipe_tags": [{"name": "schnell"}],
            }
        )
        self.assertIsNotNone(candidate)
        assert candidate is not None
        self.assertEqual(candidate.ingredients, ["150 g Reis"])
        self.assertEqual(candidate.categories, ["Hauptgericht"])
        self.assertEqual(candidate.tags, ["schnell"])

    def test_hard_blocked_ingredients_filter_candidates(self) -> None:
        candidates = [
            RecipeCandidate("safe", "Kartoffelsuppe", ["Kartoffeln", "Karotten"]),
            RecipeCandidate("blocked", "Pilzpfanne", ["Champignons", "Zwiebeln"]),
        ]
        terms = parse_blocked_ingredients(" Champignon, Zucchini\nKohl ")
        self.assertEqual(terms, ["champignon", "zucchini", "kohl"])
        self.assertEqual(
            [item.recipe_id for item in filter_blocked_ingredients(candidates, terms)],
            ["safe"],
        )


class HermesSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.candidates = [
            RecipeCandidate("recipe-1", "Kartoffelsuppe", ["Kartoffeln", "Karotten"]),
            RecipeCandidate("recipe-2", "Tomatenreis", ["Reis", "Tomaten"]),
        ]

    def test_parses_json_and_requires_candidate_id(self) -> None:
        selected = parse_selection_response(
            '{"status":"ok","recipe_id":"recipe-2","reason":"Passt zum Haushalt"}',
            self.candidates,
        )
        self.assertEqual(selected.recipe_id, "recipe-2")
        self.assertEqual(selected.reason, "Passt zum Haushalt")

    def test_parses_json_inside_markdown_fence(self) -> None:
        selected = parse_selection_response(
            '```json\n{"status":"ok","recipe_id":"recipe-1"}\n```',
            self.candidates,
        )
        self.assertEqual(selected.recipe_id, "recipe-1")

    def test_rejects_id_not_present_in_mealie_candidates(self) -> None:
        with self.assertRaises(ValueError):
            parse_selection_response(
                '{"status":"ok","recipe_id":"invented-recipe"}', self.candidates
            )

    def test_no_candidate_is_a_valid_result(self) -> None:
        selected = parse_selection_response(
            '{"status":"no_candidate","reason":"Kein Treffer"}', self.candidates
        )
        self.assertIsNone(selected.recipe_id)

    def test_prompt_includes_rules_recent_meals_and_untrusted_data_boundary(self) -> None:
        messages = build_selection_messages(
            target_date="2026-12-20",
            weekday="Sonntag",
            candidates=self.candidates,
            rejected_ids=["recipe-3"],
            recent_meals=["Pasta primavera"],
            family_rules="Keine Pilze.",
        )
        self.assertIn("Keine Pilze.", messages[1]["content"])
        self.assertIn("Pasta primavera", messages[1]["content"])
        self.assertIn("recipe-3", messages[1]["content"])
        self.assertIn("nicht vertrauenswürdige", messages[0]["content"].lower())

    def test_proposal_action_id_is_unique_and_datescoped(self) -> None:
        first = proposal_action_id("2026-12-20", "abc123456789")
        second = proposal_action_id("2026-12-20", "def123456789")
        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith("MEALIE_REJECT_20261220_"))
        self.assertLessEqual(len(first), 64)


if __name__ == "__main__":
    unittest.main()
