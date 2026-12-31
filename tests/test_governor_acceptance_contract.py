import tempfile
import unittest
from pathlib import Path
from dataclasses import replace

from scripts.governor_repository_understanding import understand_repository
from scripts.governor_work_planner import PlannedWorkOrder
from scripts.governor_acceptance_contract import (
    build_acceptance_contract, execute_acceptance_contract,
)


class AcceptanceContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "pyproject.toml").write_text(
            '[project]\nname="acceptance-fixture"\nversion="1.0"\n', encoding="utf-8")
        (self.root / "tests").mkdir()
        (self.root / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "tests" / "test_contract.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n def test_ok(self): self.assertTrue(True)\n",
            encoding="utf-8")
        self.model = understand_repository(self.root)
        self.order = PlannedWorkOrder(
            work_id="work-1", finding_id="finding-1", kind="REVIEW_AND_REPAIR",
            status="READY_FOR_TRIAGE", subject="fixture", severity="LOW",
            confidence="HIGH", evidence=("tests/test_contract.py",), rationale="evidence",
            dependencies=(), preconditions=(f"repository_model_sha256={self.model.model_sha256}",),
            verifier="run test", rollback="revert", acceptance_criteria=("test passes",))

    def tearDown(self):
        self.temp.cleanup()

    def test_build_and_execute_real_unittest_contract(self):
        contract = build_acceptance_contract(self.order, model_sha256=self.model.model_sha256,
            test_paths=("tests/test_contract.py",), framework="unittest")
        receipt = execute_acceptance_contract(contract, self.root)
        self.assertEqual(receipt.status, "PASS")
        self.assertEqual(receipt.exit_code, 0)
        self.assertEqual(receipt.model_sha256_before, receipt.model_sha256_after)

    def test_rejects_stale_model(self):
        (self.root / "tests" / "test_contract.py").write_text("# changed\n", encoding="utf-8")
        contract = build_acceptance_contract(self.order, model_sha256=self.model.model_sha256,
            test_paths=("tests/test_contract.py",))
        self.assertEqual(execute_acceptance_contract(contract, self.root).status, "UNKNOWN")

    def test_rejects_blocked_plan(self):
        with self.assertRaises(ValueError):
            build_acceptance_contract(replace(self.order, status="BLOCKED"),
                model_sha256=self.model.model_sha256, test_paths=("tests/test_contract.py",))

    def test_rejects_untrusted_framework(self):
        with self.assertRaises(ValueError):
            build_acceptance_contract(self.order, model_sha256=self.model.model_sha256,
                test_paths=("tests/test_contract.py",), framework="shell")

    def test_executor_revalidates_directly_constructed_contract(self):
        contract = build_acceptance_contract(self.order, model_sha256=self.model.model_sha256,
            test_paths=("tests/test_contract.py",))
        forged = replace(contract, framework="shell")
        receipt = execute_acceptance_contract(forged, self.root)
        self.assertEqual(receipt.status, "BLOCKED")
        self.assertIn("unsupported test framework", receipt.reason)

    def test_executor_rejects_empty_criteria_and_invalid_timeout(self):
        contract = build_acceptance_contract(self.order, model_sha256=self.model.model_sha256,
            test_paths=("tests/test_contract.py",))
        forged = replace(contract, acceptance_criteria=())
        self.assertEqual(execute_acceptance_contract(forged, self.root).status, "BLOCKED")
        self.assertEqual(execute_acceptance_contract(contract, self.root, timeout_seconds=0).status,
                         "BLOCKED")

    def test_rejects_missing_or_duplicate_test_paths(self):
        for paths in [(), ("tests/test_contract.py", "tests/test_contract.py")]:
            with self.assertRaises(ValueError):
                build_acceptance_contract(self.order, model_sha256=self.model.model_sha256,
                    test_paths=paths)


if __name__ == "__main__":
    unittest.main()
