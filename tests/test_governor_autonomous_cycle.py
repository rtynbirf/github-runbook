import tempfile
import unittest
from pathlib import Path

from scripts.governor_autonomous_cycle import run_autonomous_cycle
from scripts.governor_repository_understanding import understand_repository


class AutonomousCycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_repairs_readme_then_rescans_repository(self):
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "cycle-sample"\ndescription = "Verified description"\n',
            encoding="utf-8",
        )
        (self.root / "engine.py").write_text("VALUE = 1\n", encoding="utf-8")

        result = run_autonomous_cycle(
            self.root, self.root / "artifacts" / "receipts.jsonl"
        )

        self.assertEqual(result.status, "SAFE_WORK_COMPLETED_WITH_REMAINING_FINDINGS")
        self.assertEqual(result.cycles, 1)
        self.assertEqual(len(result.repaired_work_ids), 1)
        self.assertTrue((self.root / "README.md").is_file())
        self.assertNotEqual(result.initial_model_sha256, result.final_model_sha256)
        self.assertTrue(any(
            item["kind"] == "test_files_not_observed"
            for item in result.remaining_findings
        ))
        self.assertEqual(result.receipts[0]["status"], "VERIFIED")

    def test_no_metadata_means_no_guessed_repair(self):
        (self.root / "module.py").write_text("VALUE = 1\n", encoding="utf-8")

        result = run_autonomous_cycle(
            self.root, self.root / "receipts.jsonl"
        )

        self.assertEqual(result.status, "NO_SAFE_AUTOMATIC_WORK")
        self.assertEqual(result.cycles, 0)
        self.assertFalse((self.root / "README.md").exists())
        self.assertTrue(result.remaining_findings)

    def test_second_run_is_idempotent(self):
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "cycle-sample"\n', encoding="utf-8"
        )
        ledger = self.root / "receipts.jsonl"
        first = run_autonomous_cycle(self.root, ledger)
        second = run_autonomous_cycle(self.root, ledger)

        self.assertEqual(first.cycles, 1)
        self.assertEqual(second.cycles, 0)
        self.assertEqual(second.status, "NO_SAFE_AUTOMATIC_WORK")
        self.assertEqual(first.final_model_sha256, second.final_model_sha256)

    def test_interfile_unresolved_does_not_auto_repair_code(self):
        """Cross-file gaps are visible to Understanding but not auto-repaired.

        Fixture: caller imports a missing local symbol. Cycle must not invent
        a fix file or rewrite sources. Status remains NO_SAFE_AUTOMATIC_WORK
        when README already exists (no README class work either).
        """
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "interfile-sample"\n', encoding="utf-8"
        )
        (self.root / "README.md").write_text(
            "# interfile-sample\n", encoding="utf-8"
        )
        (self.root / "pkg").mkdir()
        (self.root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "pkg" / "service.py").write_text(
            "from pkg.helpers import normalize\n"
            "def run(value):\n    return normalize(value)\n",
            encoding="utf-8",
        )
        # helpers.py intentionally absent → unresolved import edge

        before = understand_repository(self.root)
        unresolved = set(before.python_unresolved_imports)
        self.assertTrue(
            any("helpers" in str(item) for item in unresolved),
            msg=f"expected unresolved helpers import, got {unresolved!r}",
        )

        result = run_autonomous_cycle(
            self.root, self.root / "receipts.jsonl"
        )

        self.assertEqual(result.status, "NO_SAFE_AUTOMATIC_WORK")
        self.assertEqual(result.cycles, 0)
        self.assertEqual(result.repaired_work_ids, ())
        self.assertFalse((self.root / "pkg" / "helpers.py").exists())
        self.assertEqual(
            (self.root / "pkg" / "service.py").read_text(encoding="utf-8"),
            "from pkg.helpers import normalize\n"
            "def run(value):\n    return normalize(value)\n",
        )
        after = understand_repository(self.root)
        self.assertEqual(before.model_sha256, after.model_sha256)


if __name__ == "__main__":
    unittest.main(verbosity=2)
