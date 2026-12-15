"""Guard Home Assistant callbacks that schedule integration tasks."""

import ast
from pathlib import Path
import unittest


MANAGER_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "mealie_recipe_voting"
    / "manager.py"
)


def _decorator_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


class ThreadSafetyCallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tree = ast.parse(MANAGER_PATH.read_text(encoding="utf-8"))
        cls.functions = {
            node.name: node
            for node in ast.walk(cls.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

    def assert_callback_decorated(self, function: ast.FunctionDef) -> None:
        decorators = {_decorator_name(item) for item in function.decorator_list}
        self.assertIn("callback", decorators)

    def test_time_and_event_callbacks_are_marked_for_event_loop_execution(self) -> None:
        for name in ("_daily_tick", "_handle_notification_action_event"):
            with self.subTest(callback=name):
                self.assert_callback_decorated(self.functions[name])

    def test_vote_timeout_callback_is_marked_for_event_loop_execution(self) -> None:
        schedule_timeout = self.functions["_schedule_timeout"]
        timeout_callback = next(
            node
            for node in ast.walk(schedule_timeout)
            if isinstance(node, ast.FunctionDef) and node.name == "_on_timeout"
        )
        self.assert_callback_decorated(timeout_callback)


if __name__ == "__main__":
    unittest.main()
