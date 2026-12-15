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


if __name__ == "__main__":
    unittest.main()
