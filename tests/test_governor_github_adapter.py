#!/usr/bin/env python3
"""Tests for the read-only GitHub REST adapter."""

import base64
import unittest

from scripts.governor_core import EvidenceStatus
from scripts.governor_github_adapter import GitHubReadOnlyAdapter


SHA = "a" * 40


def workflow_payload(text):
    return {
        "type": "file",
        "name": "ci.yml",
        "path": ".github/workflows/ci.yml",
        "encoding": "base64",
        "content": base64.b64encode(text.encode()).decode(),
    }


class FakeGitHub:
    def __init__(self, *, ruleset_status=200, branch_protection_status=404,
                 move_ref=False, workflows_status=200, rulesets=None,
                 tree_status=404, tree_truncated=False, tree_paths=None):
        self.ruleset_status = ruleset_status
        self.branch_protection_status = branch_protection_status
        self.move_ref = move_ref
        self.workflows_status = workflows_status
        self.rulesets = rulesets or []
        self.tree_status = tree_status
        self.tree_truncated = tree_truncated
        self.tree_paths = tree_paths or []
        self.ref_calls = 0

    def get(self, path):
        if path == "/repos/rtynbirf/demo":
            return 200, {"default_branch": "main", "private": True, "archived": False}
        if path.endswith("/git/ref/heads/main"):
            self.ref_calls += 1
            sha = SHA if not (self.move_ref and self.ref_calls > 1) else "b" * 40
            return 200, {"object": {"sha": sha}}
        if "/contents/.github/workflows?ref=" in path:
            if self.workflows_status == 404:
                return 404, {}
            if self.workflows_status != 200:
                return self.workflows_status, {}
            return 200, [{
                "type": "file", "name": "ci.yml",
                "path": ".github/workflows/ci.yml",
            }]
        if "/git/trees/" in path:
            if self.tree_status != 200:
                return self.tree_status, {}
            return 200, {"truncated": self.tree_truncated, "tree": self.tree_paths}
        if path.startswith("/repos/rtynbirf/demo/contents/.github/workflows/"):
            return 200, workflow_payload(
                "name: ci\npermissions:\n  contents: read\njobs:\n"
                "  test:\n    steps:\n      - uses: actions/checkout@v4\n"
                "      - uses: example/action@1234567890123456789012345678901234567890\n"
                "on:\n  pull_request_target:\n"
            )
        if path.endswith("/branches/main/protection"):
            return self.branch_protection_status, {}
        if path.startswith("/repos/rtynbirf/demo/rulesets?"):
            return self.ruleset_status, self.rulesets if self.ruleset_status == 200 else {}
        if path.startswith("/repos/rtynbirf/demo/rulesets/"):
            if self.ruleset_status != 200:
                return self.ruleset_status, {}
            # target=branch required by _ruleset_applies
            return 200, {
                "id": 7,
                "name": "guard",
                "target": "branch",
                "enforcement": "active",
                "conditions": {"ref_name": {"include": ["refs/heads/main"]}},
                "rules": [
                    {"type": "deletion"},
                    {"type": "non_fast_forward"},
                ],
            }
        return 404, {}


def by_key(observations):
    return {item.key: item for item in observations}


class GitHubAdapterTests(unittest.TestCase):
    def test_complete_scan_emits_sha_pinned_observations(self):
        fake = FakeGitHub(rulesets=[{"id": 7}])
        result = by_key(GitHubReadOnlyAdapter(fake.get).collect_repo("rtynbirf/demo"))
        self.assertEqual(result["default_branch"].value, "main")
        self.assertEqual(result["ref_stable"].value, True)
        self.assertEqual(result["workflow_count"].status, EvidenceStatus.OBSERVED)
        self.assertEqual(result["ruleset_deletion_guard"].value, True)
        self.assertEqual(result["ruleset_non_fast_forward_guard"].value, True)
        # 404 is ambiguous across GitHub permission and resource visibility
        # boundaries; it must remain UNKNOWN rather than claim no protection.
        self.assertEqual(result["branch_protection_enabled"].status, EvidenceStatus.UNKNOWN)
        self.assertIsNone(result["branch_protection_enabled"].value)

    def test_forbidden_ruleset_scan_is_unknown_not_unprotected(self):
        fake = FakeGitHub(ruleset_status=403)
        result = by_key(GitHubReadOnlyAdapter(fake.get).collect_repo("rtynbirf/demo"))
        self.assertEqual(result["ruleset_deletion_guard"].status, EvidenceStatus.UNKNOWN)
        self.assertIsNone(result["ruleset_deletion_guard"].value)

    def test_branch_protection_forbidden_is_unknown(self):
        fake = FakeGitHub(branch_protection_status=403)
        result = by_key(GitHubReadOnlyAdapter(fake.get).collect_repo("rtynbirf/demo"))
        self.assertEqual(result["branch_protection_enabled"].status, EvidenceStatus.UNKNOWN)

    def test_malformed_ruleset_listing_is_unknown(self):
        fake = FakeGitHub(rulesets=[{"name": "missing-id"}])
        result = by_key(GitHubReadOnlyAdapter(fake.get).collect_repo("rtynbirf/demo"))
        self.assertEqual(result["ruleset_deletion_guard"].status, EvidenceStatus.UNKNOWN)
        self.assertIsNone(result["ruleset_deletion_guard"].value)

    def test_missing_workflows_directory_is_observed_empty_when_tree_proves_absence(self):
        fake = FakeGitHub(
            workflows_status=404,
            tree_status=200,
            tree_paths=[{"path": "README.md", "type": "blob"}],
        )
        result = by_key(GitHubReadOnlyAdapter(fake.get).collect_repo("rtynbirf/demo"))
        self.assertEqual(result["workflow_count"].status, EvidenceStatus.OBSERVED)
        self.assertEqual(result["workflow_count"].value, 0)
        self.assertEqual(result["mutable_uses_count"].value, 0)
        self.assertEqual(result["workflow_permissions_missing_count"].value, 0)
        self.assertEqual(result["pull_request_target_count"].value, 0)

    def test_missing_workflows_directory_remains_unknown_when_tree_is_inaccessible(self):
        fake = FakeGitHub(workflows_status=404, tree_status=403)
        result = by_key(GitHubReadOnlyAdapter(fake.get).collect_repo("rtynbirf/demo"))
        self.assertEqual(result["workflow_count"].status, EvidenceStatus.UNKNOWN)
        self.assertIsNone(result["workflow_count"].value)

    def test_missing_workflows_directory_remains_unknown_when_tree_is_truncated(self):
        fake = FakeGitHub(
            workflows_status=404,
            tree_status=200,
            tree_truncated=True,
            tree_paths=[{"path": "README.md", "type": "blob"}],
        )
        result = by_key(GitHubReadOnlyAdapter(fake.get).collect_repo("rtynbirf/demo"))
        self.assertEqual(result["workflow_count"].status, EvidenceStatus.UNKNOWN)
        self.assertIsNone(result["workflow_count"].value)

    def test_moving_branch_ref_invalidates_branch_bound_evidence(self):
        fake = FakeGitHub(move_ref=True)
        result = by_key(GitHubReadOnlyAdapter(fake.get).collect_repo("rtynbirf/demo"))
        self.assertEqual(result["ref_stable"].value, False)
        # Workflow metrics require stable ref
        self.assertEqual(result["workflow_count"].status, EvidenceStatus.UNKNOWN)

    def test_ruleset_listing_is_paginated(self):
        calls = []
        fake = FakeGitHub()

        def get(path):
            calls.append(path)
            if path.startswith("/repos/rtynbirf/demo/rulesets?"):
                # Exact page: "page=1" is a substring of "page=10"+
                if "page=1&" in path or path.endswith("page=1"):
                    # ids must be truthy — id=0 is treated as missing by the adapter
                    return 200, [{"id": i} for i in range(1, 101)]
                return 200, [{"id": 101}]
            return fake.get(path)

        result = by_key(GitHubReadOnlyAdapter(get).collect_repo("rtynbirf/demo"))
        self.assertTrue(any("page=2" in path for path in calls))
        self.assertEqual(result["ruleset_deletion_guard"].status, EvidenceStatus.OBSERVED)
        self.assertEqual(result["ruleset_deletion_guard"].value, True)

    def test_owner_mismatch_is_rejected(self):
        with self.assertRaises(ValueError):
            GitHubReadOnlyAdapter(FakeGitHub().get).collect_repo("someone-else/demo")


if __name__ == "__main__":
    unittest.main(verbosity=2)
