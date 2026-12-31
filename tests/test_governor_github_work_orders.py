import unittest

from scripts.governor_github_work_orders import publish_work_orders


MODEL_SHA = "a" * 64


def order(**overrides):
    value = {
        "work_id": "work-123",
        "finding_id": "finding-456",
        "kind": "REVIEW_AND_REPAIR",
        "status": "READY_FOR_TRIAGE",
        "subject": "src/engine.py",
        "severity": "HIGH",
        "confidence": "HIGH",
        "evidence": ("src/engine.py",),
        "rationale": "A verified finding was observed.",
        "dependencies": (),
        "preconditions": ("base SHA remains unchanged",),
        "verifier": "Run focused regression tests and rescan.",
        "rollback": "Revert the isolated PR commit.",
        "acceptance_criteria": ("Regression test passes.",),
    }
    value.update(overrides)
    return value


class GitHubWorkOrderPublisherTests(unittest.TestCase):
    def test_creates_issue_with_evidence_and_marker(self):
        created = []

        def create(title, body):
            created.append((title, body))
            return {"number": 17, "html_url": "https://github.com/acme/demo/issues/17"}

        receipts = publish_work_orders(
            [order()], repository="acme/demo", model_sha256=MODEL_SHA,
            scan_status="COMPLETE", list_issues=lambda: [], create_issue=create,
        )
        self.assertEqual(receipts[0].status, "CREATED")
        self.assertEqual(receipts[0].issue_number, 17)
        self.assertIn("genesis-governor-work-order:work-123", created[0][1])
        self.assertIn("src/engine.py", created[0][1])
        self.assertIn("Regression test passes.", created[0][1])

    def test_existing_marker_prevents_duplicate_creation(self):
        existing = [{
            "number": 17,
            "html_url": "https://github.com/acme/demo/issues/17",
            "body": "<!-- genesis-governor-work-order:work-123 -->\nprior record",
        }]
        called = []
        receipts = publish_work_orders(
            [order()], repository="acme/demo", model_sha256=MODEL_SHA,
            scan_status="COMPLETE", list_issues=lambda: existing,
            create_issue=lambda title, body: called.append((title, body)) or {},
        )
        self.assertEqual(receipts[0].status, "EXISTS")
        self.assertEqual(receipts[0].issue_number, 17)
        self.assertEqual(called, [])

    def test_incomplete_scan_blocks_all_publication(self):
        called = []
        receipts = publish_work_orders(
            [order()], repository="acme/demo", model_sha256=MODEL_SHA,
            scan_status="INCOMPLETE", list_issues=lambda: [],
            create_issue=lambda title, body: called.append((title, body)) or {},
        )
        self.assertEqual(receipts[0].status, "BLOCKED")
        self.assertEqual(called, [])

    def test_low_confidence_or_blocked_orders_are_not_published(self):
        called = []
        receipts = publish_work_orders(
            [order(confidence="LOW"), order(work_id="work-2", status="BLOCKED_INCOMPLETE_OR_LOW_CONFIDENCE")],
            repository="acme/demo", model_sha256=MODEL_SHA,
            scan_status="COMPLETE", list_issues=lambda: [],
            create_issue=lambda title, body: called.append((title, body)) or {},
        )
        self.assertEqual([item.status for item in receipts], ["BLOCKED", "BLOCKED"])
        self.assertEqual(called, [])

    def test_bad_model_hash_is_rejected(self):
        with self.assertRaises(ValueError):
            publish_work_orders(
                [order()], repository="acme/demo", model_sha256="bad",
                scan_status="COMPLETE", list_issues=lambda: [],
                create_issue=lambda title, body: {},
            )


if __name__ == "__main__":
    unittest.main()
