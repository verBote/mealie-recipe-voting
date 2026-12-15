"""Guard the Mealie get_recipes call against unsupported service fields."""

import ast
from pathlib import Path
import unittest


MANAGER_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "mealie_recipe_voting"
    / "manager.py"
)


class MealieServiceSchemaTests(unittest.TestCase):
    def test_get_recipes_uses_only_supported_search_fields(self) -> None:
        tree = ast.parse(MANAGER_PATH.read_text(encoding="utf-8"))
        get_candidates = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_get_candidates"
        )
        calls = [
            node
            for node in ast.walk(get_candidates)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_call_mealie"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "get_recipes"
        ]

        self.assertEqual(len(calls), 1)
        service_data = calls[0].args[1]
        if not isinstance(service_data, ast.Dict):
            self.fail("get_recipes service data is not a dictionary literal")
        keys = {
            key.value
            for key in service_data.keys
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        }
        self.assertIn("config_entry_id", keys)
        self.assertIn("result_limit", keys)
        self.assertNotIn("page", keys)


if __name__ == "__main__":
    unittest.main()
