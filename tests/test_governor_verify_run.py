#!/usr/bin/env python3
"""Adversarial tests for the independent Governor run-bundle verifier."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.governor_verify_run import verify


class RunBundleVerifierTests(unittest.TestCase):
    def make_bundle(self, directory: Path):
        sha = "a" * 40
        inventory = {
            "discovery_complete": True,
            "repository_count": 1,
            "repositories": [{"full_name": "rtynbirf/example"}],
        }
        evidence = {
            "subject": "rtynbirf/example",
            "commit_sha": sha,
            "status": "OBSERVED",
        }
        evidence_bytes = (json.dumps(evidence) + "\n").encode()
        summary = {"repository_count": 1}
        (directory / "inventory.json").write_text(json.dumps(inventory), encoding="utf-8")
        (directory / "fleet-evidence.jsonl").write_bytes(evidence_bytes)
        (directory / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
        manifest = {
            "artifacts": {
                "inventory.json": hashlib.sha256((directory / "inventory.json").read_bytes()).hexdigest(),
                "fleet-evidence.jsonl": hashlib.sha256(evidence_bytes).hexdigest(),
                "summary.json": hashlib.sha256((directory / "summary.json").read_bytes()).hexdigest(),
            },
            "complete": True,
            "mode": "READ_ONLY",
            "mutations_performed": 0,
            "repository_count": 1,
            "repositories": [{
                "full_name": "rtynbirf/example",
                "commit_sha": sha,
                "evidence_records": 1,
                "status": "OBSERVED",
            }],
        }
        (directory / "run-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def test_valid_bundle_passes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            self.make_bundle(path)
            ok, errors = verify(path)
            self.assertTrue(ok, errors)

    def test_tampered_artifact_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            self.make_bundle(path)
            (path / "summary.json").write_text('{"repository_count":99}', encoding="utf-8")
            ok, errors = verify(path)
            self.assertFalse(ok)
            self.assertIn("artifact hash mismatch: summary.json", errors)

    def test_evidence_for_unknown_repository_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            self.make_bundle(path)
            with (path / "fleet-evidence.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"subject": "rtynbirf/not-in-inventory"}) + "\n")
            ok, errors = verify(path)
            self.assertFalse(ok)
            self.assertTrue(any("outside inventory" in error for error in errors))


if __name__ == "__main__":
    unittest.main(verbosity=2)
