#!/usr/bin/env python3
"""Tests for real, bounded Governor work production."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.governor_work_producer import (
    ProductionError, WorkOrder, execute_order, load_orders, run_production, safe_target,
)


class WorkProducerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_unallowlisted_verifier_blocks_before_creating_target(self):
        order = WorkOrder(
            work_id="blocked-verifier", subject=str(self.root), kind="create_file",
            path="generated.txt", content="must not be written", rationale="test",
            verify_command=("python", "-m", "pytest"),
        )
        receipt = execute_order(self.root, order)
        self.assertEqual(receipt.status, "BLOCKED")
        self.assertFalse((self.root / "generated.txt").exists())

    def test_failed_verifier_rolls_back_created_file(self):
        command = ("python", "-c", "raise SystemExit(7)")
        order = WorkOrder(
            work_id="rollback-create", subject=str(self.root), kind="create_file",
            path="generated.txt", content="temporary", rationale="rollback test",
            verify_command=command,
        )
        receipt = execute_order(self.root, order, allow_commands=frozenset({command}))
        self.assertEqual(receipt.status, "FAILED")
        self.assertEqual(receipt.verification, "FAIL")
        self.assertFalse((self.root / "generated.txt").exists())

    def test_creates_real_file_and_verifies_bytes(self):
        order = WorkOrder("w1", "repo", "create_file", "docs/DELIVERY.md",
                          "Delivered\n", "close missing delivery note")
        receipt = execute_order(self.root, order)
        self.assertEqual(receipt.status, "VERIFIED")
        self.assertEqual((self.root / "docs/DELIVERY.md").read_text(), "Delivered\n")
        self.assertEqual(receipt.after_sha256, hashlib.sha256(b"Delivered\n").hexdigest())

    def test_create_never_overwrites_existing_file(self):
        target = self.root / "README.md"
        target.write_text("original")
        order = WorkOrder("w2", "repo", "create_file", "README.md",
                          "replacement", "test")
        receipt = execute_order(self.root, order)
        self.assertEqual(receipt.status, "BLOCKED")
        self.assertEqual(target.read_text(), "original")

    def test_replace_requires_exact_precondition_sha(self):
        target = self.root / "README.md"
        target.write_text("old")
        order = WorkOrder("w3", "repo", "replace_file", "README.md",
                          "new", "fix", expected_sha256="0" * 64)
        receipt = execute_order(self.root, order)
        self.assertEqual(receipt.status, "BLOCKED")
        self.assertEqual(target.read_text(), "old")

    def test_replace_with_matching_sha_verifies(self):
        target = self.root / "README.md"
        target.write_text("old")
        order = WorkOrder("w4", "repo", "replace_file", "README.md",
                          "new", "fix", expected_sha256=hashlib.sha256(b"old").hexdigest())
        receipt = execute_order(self.root, order)
        self.assertEqual(receipt.status, "VERIFIED")
        self.assertEqual(target.read_text(), "new")

    def test_path_traversal_is_rejected(self):
        with self.assertRaises(ProductionError):
            safe_target(self.root, "../outside.txt")

    def test_symlink_escape_is_rejected(self):
        outside = self.root.parent / (self.root.name + "-outside")
        outside.mkdir(exist_ok=True)
        (self.root / "escape").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ProductionError):
            safe_target(self.root, "escape/pwned.txt")

    def test_ordered_execution_and_append_only_receipts(self):
        orders = self.root / "orders.jsonl"
        orders.write_text("\n".join([
            json.dumps({"work_id":"b","subject":"repo","kind":"create_file","path":"b.txt","content":"b","rationale":"b","priority":20}),
            json.dumps({"work_id":"a","subject":"repo","kind":"create_file","path":"a.txt","content":"a","rationale":"a","priority":1}),
        ]))
        ledger = self.root / "ledger" / "work.jsonl"
        receipts = run_production(self.root, orders, ledger)
        self.assertEqual([r.work_id for r in receipts], ["a", "b"])
        self.assertEqual([json.loads(x)["status"] for x in ledger.read_text().splitlines()],
                         ["VERIFIED", "VERIFIED"])

    def test_duplicate_work_ids_rejected(self):
        orders = self.root / "orders.jsonl"
        row = {"work_id":"same","subject":"repo","kind":"create_file","path":"a","content":"x","rationale":"x"}
        orders.write_text(json.dumps(row) + "\n" + json.dumps(row))
        with self.assertRaises(ProductionError):
            load_orders(orders)


if __name__ == "__main__":
    unittest.main(verbosity=2)
