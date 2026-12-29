#!/usr/bin/env python3
import tempfile
import unittest
from pathlib import Path

from scripts.governor_work_producer import discover_work, run_production


class AutonomousDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_discovers_and_repairs_missing_readme_from_project_facts(self):
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "sample-engine"\ndescription = "Observed project description"\n'
        )
        (self.root / "engine.py").write_text("VALUE = 1\n")
        result = discover_work(self.root)
        self.assertEqual(result.status, "COMPLETE")
        self.assertEqual(len(result.work_orders), 1)
        self.assertIn("sample-engine", result.work_orders[0].content)
        receipts = run_production(self.root, list(result.work_orders), self.root / "ledger.jsonl")
        self.assertEqual(receipts[0].status, "VERIFIED")
        self.assertTrue((self.root / "README.md").is_file())

    def test_does_not_guess_when_project_metadata_is_absent(self):
        (self.root / "module.py").write_text("VALUE = 1\n")
        result = discover_work(self.root)
        self.assertEqual(result.status, "COMPLETE")
        self.assertEqual(result.work_orders, ())
        self.assertEqual(result.findings[0]["status"], "UNKNOWN")

    def test_discovery_is_idempotent_after_repair(self):
        (self.root / "pyproject.toml").write_text('[project]\nname = "sample"\n')
        first = discover_work(self.root)
        run_production(self.root, list(first.work_orders), self.root / "ledger.jsonl")
        second = discover_work(self.root)
        self.assertEqual(second.work_orders, ())
        self.assertEqual(second.findings[0]["kind"], "readme_present")


if __name__ == "__main__":
    unittest.main(verbosity=2)
