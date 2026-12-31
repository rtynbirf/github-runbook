import hashlib
import tempfile
import unittest
from pathlib import Path

from scripts.governor_repository_understanding import understand_repository
from scripts.governor_work_planner import PlannedWorkOrder
from scripts.governor_repair_resolver import RepairProposal, resolve_repair


class RepairResolverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "resolver-fixture"\nversion = "1.0.0"\n', encoding="utf-8")
        (self.root / "src").mkdir()
        (self.root / "src" / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_module.py").write_text(
            "from src.module import VALUE\ndef test_value(): assert VALUE == 1\n", encoding="utf-8")
        model = understand_repository(self.root)
        self.model_sha = model.model_sha256
        self.order = PlannedWorkOrder(
            work_id="0123456789abcdef0123", finding_id="finding-1",
            kind="REVIEW_AND_REPAIR", status="READY_FOR_TRIAGE",
            subject="Repair module behavior", severity="HIGH", confidence="HIGH",
            evidence=("src/module.py", "tests/test_module.py"), rationale="Observed regression",
            dependencies=(), preconditions=(f"repository_model_sha256={self.model_sha}",),
            verifier="run tests", rollback="revert exact SHA", acceptance_criteria=("test passes",))
        self.proposal = RepairProposal(
            finding_id="finding-1", model_sha256=self.model_sha,
            target_path="src/module.py", replacement_content="VALUE = 2\n",
            rationale="Explicit patch based on reproduced failure",
            test_paths=("tests/test_module.py",))

    def tearDown(self):
        self.temp.cleanup()

    def test_resolves_explicit_proposal_to_sha_bound_replace_order(self):
        result = resolve_repair(self.order, self.proposal, self.root)
        self.assertEqual(result.status, "READY_FOR_EXECUTION")
        self.assertEqual(result.work_order.kind, "replace_file")
        self.assertEqual(result.work_order.path, "src/module.py")
        self.assertEqual(result.work_order.expected_sha256,
                         hashlib.sha256(b"VALUE = 1\n").hexdigest())

    def test_rejects_mismatched_finding(self):
        proposal = RepairProposal(**{**self.proposal.__dict__, "finding_id": "other"})
        self.assertEqual(resolve_repair(self.order, proposal, self.root).status, "BLOCKED")

    def test_rejects_stale_model_before_emitting_work_order(self):
        (self.root / "src" / "module.py").write_text("VALUE = 9\n", encoding="utf-8")
        result = resolve_repair(self.order, self.proposal, self.root)
        self.assertEqual(result.status, "UNKNOWN")
        self.assertIsNone(result.work_order)

    def test_rejects_target_not_in_finding_evidence(self):
        proposal = RepairProposal(**{**self.proposal.__dict__, "target_path": "pyproject.toml"})
        self.assertEqual(resolve_repair(self.order, proposal, self.root).status, "BLOCKED")

    def test_rejects_missing_tests(self):
        proposal = RepairProposal(**{**self.proposal.__dict__, "test_paths": ()})
        self.assertEqual(resolve_repair(self.order, proposal, self.root).status, "BLOCKED")

    def test_incomplete_or_low_confidence_order_is_not_executable(self):
        from dataclasses import replace
        order = replace(self.order, status="BLOCKED_INCOMPLETE_OR_LOW_CONFIDENCE")
        self.assertEqual(resolve_repair(order, self.proposal, self.root).status, "BLOCKED")


if __name__ == "__main__":
    unittest.main()
