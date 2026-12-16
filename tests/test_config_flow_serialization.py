"""Guard options-flow schemas against non-serializable validators."""

import ast
from pathlib import Path
import unittest


CONFIG_FLOW_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "mealie_recipe_voting"
    / "config_flow.py"
)


class ConfigFlowSerializationTests(unittest.TestCase):
    def test_options_flow_validates_planning_time_after_submission(self) -> None:
        tree = ast.parse(CONFIG_FLOW_PATH.read_text(encoding="utf-8"))
        options_method = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_step_init"
        )
        method_source = ast.get_source_segment(
            CONFIG_FLOW_PATH.read_text(encoding="utf-8"), options_method
        )
        self.assertIsNotNone(method_source)
        assert method_source is not None
        self.assertIn("parse_planning_time", method_source)
        self.assertNotIn("_validate_planning_time", method_source)

    def test_options_flow_exposes_editable_lead_days(self) -> None:
        source = CONFIG_FLOW_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        options_method = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_step_init"
        )
        method_source = ast.get_source_segment(source, options_method)
        self.assertIsNotNone(method_source)
        assert method_source is not None
        self.assertIn("CONF_LEAD_DAYS", method_source)
        self.assertIn("MIN_LEAD_DAYS", method_source)
        self.assertIn("MAX_LEAD_DAYS", method_source)
        schema_source = method_source[method_source.index("schema = vol.Schema") :]
        self.assertLess(
            schema_source.index("CONF_LEAD_DAYS"),
            schema_source.index("CONF_PLAN_TIME"),
        )


if __name__ == "__main__":
    unittest.main()
