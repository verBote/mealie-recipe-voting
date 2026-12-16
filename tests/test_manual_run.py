from __future__ import annotations

import ast
from pathlib import Path
import unittest

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "mealie_recipe_voting"
BUTTON_PATH = COMPONENT / "button.py"
INIT_PATH = COMPONENT / "__init__.py"
MANAGER_PATH = COMPONENT / "manager.py"


class ManualRunTests(unittest.TestCase):
    def test_button_invokes_the_manager_manual_run(self) -> None:
        tree = ast.parse(BUTTON_PATH.read_text(encoding="utf-8"))
        press = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_press"
        )
        source = ast.get_source_segment(BUTTON_PATH.read_text(encoding="utf-8"), press)
        self.assertIsNotNone(source)
        assert source is not None
        self.assertIn("manager.async_run_now()", source)

    def test_button_platform_is_loaded_with_the_config_entry(self) -> None:
        source = INIT_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        setup = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_setup_entry"
        )
        setup_source = ast.get_source_segment(source, setup)
        self.assertIsNotNone(setup_source)
        assert setup_source is not None
        self.assertIn("async_forward_entry_setups", setup_source)
        self.assertIn("Platform.BUTTON", setup_source)

    def test_manual_run_uses_configured_lead_and_guarded_start_path(self) -> None:
        source = MANAGER_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        method = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_run_now"
        )
        method_source = ast.get_source_segment(source, method)
        self.assertIsNotNone(method_source)
        assert method_source is not None
        self.assertIn("dt_util.now().date()", method_source)
        self.assertIn("self._lead_days()", method_source)
        self.assertIn("self._get_mealplan(target_date, target_date)", method_source)
        self.assertIn("matches_managed_recipe", method_source)
        self.assertIn("self._start_for_date(target_date)", method_source)
        self.assertIn("self.workflows.pop(target_date, None)", method_source)
        self.assertIn('"pending"', method_source)


if __name__ == "__main__":
    unittest.main()
