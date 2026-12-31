import tempfile
import unittest
from pathlib import Path

from scripts.governor_repository_understanding import understand_repository
from scripts.governor_work_planner import plan_findings


class WorkPlannerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_creates_evidence_bound_non_executable_orders(self):
        (self.root / "engine.py").write_text("VALUE = 1\\n", encoding="utf-8")
        model = understand_repository(self.root)
        orders = plan_findings(model.findings, scan_status=model.scan_status,
                               model_sha256=model.model_sha256)
        self.assertTrue(orders)
        self.assertTrue(all(x.kind == "REVIEW_AND_REPAIR" for x in orders))
        self.assertTrue(all(x.evidence is not None for x in orders))
        self.assertTrue(all(x.verifier and x.rollback and x.acceptance_criteria for x in orders))
        self.assertTrue(any(x.finding_id for x in orders))

    def test_incomplete_scan_blocks_all_plans(self):
        (self.root / "broken.py").write_text("def broken(:\\n", encoding="utf-8")
        model = understand_repository(self.root)
        orders = plan_findings(model.findings, scan_status=model.scan_status,
                               model_sha256=model.model_sha256)
        self.assertEqual(model.scan_status, "INCOMPLETE")
        self.assertTrue(orders)
        self.assertTrue(all(x.status == "BLOCKED_INCOMPLETE_OR_LOW_CONFIDENCE" for x in orders))

    def test_ids_are_deterministic_for_same_evidence_snapshot(self):
        (self.root / "engine.py").write_text("VALUE = 1\\n", encoding="utf-8")
        model = understand_repository(self.root)
        first = plan_findings(model.findings, scan_status=model.scan_status,
                              model_sha256=model.model_sha256)
        second = plan_findings(model.findings, scan_status=model.scan_status,
                               model_sha256=model.model_sha256)
        self.assertEqual([x.work_id for x in first], [x.work_id for x in second])

    def test_low_confidence_finding_is_not_promoted(self):
        (self.root / "engine.py").write_text("VALUE = 1\\n", encoding="utf-8")
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_other.py").write_text("def test_other(): pass\\n", encoding="utf-8")
        model = understand_repository(self.root)
        low = next(x for x in model.findings if x.confidence == "LOW")
        order = plan_findings([low], scan_status="COMPLETE",
                              model_sha256=model.model_sha256)[0]
        self.assertEqual(order.status, "BLOCKED_INCOMPLETE_OR_LOW_CONFIDENCE")


if __name__ == "__main__":
    unittest.main(verbosity=2)
