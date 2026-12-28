"""Network-free regression checks for write-only public forms.

RLS intentionally hides pending listings and private customer records.
Returning inserted rows is incompatible with those access restrictions.
"""
import ast
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "App.py"
PUBLIC_TABLES = {"properties", "property_images", "property_inquiries", "buyer_requests"}


class PublicWriteTests(unittest.TestCase):
    def test_public_inserts_do_not_request_private_rows(self):
        tree = ast.parse(APP.read_text(encoding="utf-8"))
        seen = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr != "insert":
                continue
            table = node.func.value
            if not isinstance(table, ast.Call) or not isinstance(table.func, ast.Attribute):
                continue
            if table.func.attr != "table" or not table.args or not isinstance(table.args[0], ast.Constant):
                continue
            name = table.args[0].value
            if name not in PUBLIC_TABLES:
                continue
            seen.add(name)
            with self.subTest(table=name, line=node.lineno):
                returning = next((kw.value for kw in node.keywords if kw.arg == "returning"), None)
                self.assertIsInstance(returning, ast.Constant)
                self.assertEqual(returning.value, "minimal")
        self.assertEqual(seen, PUBLIC_TABLES)


if __name__ == "__main__":
    unittest.main()
