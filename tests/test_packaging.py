"""The frozen builds must name every module the command line loads by name."""

import ast
import unittest
from pathlib import Path

from oc_optimize.__main__ import TOOLS

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"


class EntryPointTests(unittest.TestCase):
    def test_both_entry_points_name_every_command_module(self):
        wanted = {f"oc_optimize.{module}" for module, _ in TOOLS.values()} | {"oc_optimize.campaigns"}
        for name in ("oc_optimize_entry.py", "oc_optimize_gui_entry.py"):
            with self.subTest(name):
                tree = ast.parse((PACKAGING / name).read_text(encoding="utf-8"))
                named = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
                self.assertEqual(wanted - named, set())


if __name__ == "__main__":
    unittest.main()
