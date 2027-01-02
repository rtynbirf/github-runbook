#!/usr/bin/env python3
"""Contract tests for the fail-closed GitHub executor pilot."""
import base64
import hashlib
import unittest

from scripts.governor_github_executor import ExecutorError, execute_create_file

BASE = "a" * 40
WORK = {
    "work_id": "0123456789abcdef",
    "kind": "create_file",
    "path": "governor-generated/proof.txt",
    "content": "proof\n",
    "rationale": "synthetic integration proof",
}


def blob_sha(payload):
    return hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()


class FakeGitHub:
    def __init__(self, *, corrupt_readback=False, truncated=False, existing=False, bad_pr=False):
        self.branch_sha = {}
        self.files = {}
        self.prs = {}
        self.writes = []
        self.corrupt_readback = corrupt_readback
        self.truncated = truncated
        self.existing = existing
        self.bad_pr = bad_pr

    def get_writer(self, path):
        if path.endswith("/git/ref/heads/main"):
            return 200, {"object": {"sha": BASE}}
        if "/git/trees/" in path:
            tree = [{"path": WORK["path"], "type": "blob"}] if self.existing else []
            return 200, {"truncated": self.truncated, "tree": tree}
        return self.get_verifier(path)

    def write(self, method, path, body):
        self.writes.append((method, path))
        if method == "POST" and path.endswith("/git/refs"):
            branch = body["ref"].removeprefix("refs/heads/")
            self.branch_sha[branch] = body["sha"]
            return 201, {"ref": body["ref"]}
        if method == "PUT" and "/contents/" in path:
            branch = body["branch"]
            raw = base64.b64decode(body["content"])
            commit = hashlib.sha1((BASE + raw.decode()).encode()).hexdigest()
            blob = blob_sha(raw)
            self.files[(branch, path.split("/contents/", 1)[1])] = (raw, blob)
            self.branch_sha[branch] = commit
            return 201, {"content": {"sha": blob}, "commit": {"sha": commit}}
        if method == "DELETE" and "/contents/" in path:
            branch = body["branch"]
            self.files.pop((branch, path.split("/contents/", 1)[1]), None)
            return 200, {"commit": {"sha": "c" * 40}}
        if method == "POST" and path.endswith("/pulls"):
            number = 7
            branch = body["head"]
            sha = self.branch_sha[branch]
            pr = {
                "number": number, "html_url": "https://github.com/rtynbirf/demo/pull/7",
                "state": "open", "draft": True,
                "head": {"ref": branch, "sha": ("f" * 40 if self.bad_pr else sha)},
                "base": {"ref": body["base"]},
            }
            self.prs[number] = pr
            return 201, pr
        return 404, {}

    def get_verifier(self, path):
        if path.endswith("/git/ref/heads/governor/0123456789abcdef"):
            return 200, {"object": {"sha": self.branch_sha["governor/0123456789abcdef"]}}
        if "/contents/" in path and "?ref=" in path:
            branch = "governor/0123456789abcdef"
            raw, blob = self.files[(branch, WORK["path"])]
            if self.corrupt_readback:
                raw = b"corrupted\n"
            return 200, {"content": base64.b64encode(raw).decode(), "encoding": "base64",
                         "sha": blob_sha(raw) if self.corrupt_readback else blob}
        if path.endswith("/pulls/7"):
            return 200, self.prs[7]
        return 404, {}


class GitHubExecutorTests(unittest.TestCase):
    def run_order(self, fake, work=WORK, base_sha=BASE):
        return execute_create_file(
            repository="rtynbirf/demo", base_ref="main", base_sha=base_sha,
            work_order=work, executor_get=fake.get_writer,
            executor_write=fake.write, verifier_get=fake.get_verifier,
            executor_principal="user:owner", verifier_principal="github-app-installation:42",
        )

    def test_creates_isolated_branch_and_verified_draft_pr(self):
        fake = FakeGitHub()
        result = self.run_order(fake)
        self.assertEqual(result.status, "VERIFIED_DRAFT_PR")
        self.assertEqual(result.branch, "governor/0123456789abcdef")
        self.assertEqual(result.pull_request, 7)
        self.assertIsNotNone(result.receipt)
        self.assertNotEqual(result.receipt["executor_implementation"], result.receipt["verifier_implementation"])
        self.assertTrue(result.receipt["verifier_read_only"])
        self.assertEqual(len(fake.writes), 3)

    def test_stale_base_sha_blocks_before_writes(self):
        fake = FakeGitHub()
        result = self.run_order(fake, base_sha="b" * 40)
        self.assertEqual(result.status, "BLOCKED")
        self.assertEqual(fake.writes, [])

    def test_truncated_tree_blocks_before_writes(self):
        fake = FakeGitHub(truncated=True)
        result = self.run_order(fake)
        self.assertEqual(result.status, "BLOCKED")
        self.assertEqual(fake.writes, [])

    def test_existing_target_blocks_before_writes(self):
        fake = FakeGitHub(existing=True)
        result = self.run_order(fake)
        self.assertEqual(result.status, "BLOCKED")
        self.assertEqual(fake.writes, [])

    def test_readback_mismatch_rolls_back_exact_file(self):
        fake = FakeGitHub(corrupt_readback=True)
        result = self.run_order(fake)
        self.assertEqual(result.status, "FAILED")
        self.assertIn("rollback accepted", result.reason)
        self.assertTrue(any(method == "DELETE" for method, _ in fake.writes))

    def test_draft_pr_must_be_verified_independently(self):
        fake = FakeGitHub(bad_pr=True)
        result = self.run_order(fake)
        self.assertEqual(result.status, "UNKNOWN_PR_VERIFICATION")

    def test_same_principal_is_rejected(self):
        fake = FakeGitHub()
        with self.assertRaises(ExecutorError):
            execute_create_file(
                repository="rtynbirf/demo", base_ref="main", base_sha=BASE,
                work_order=WORK, executor_get=fake.get_writer,
                executor_write=fake.write, verifier_get=fake.get_verifier,
                executor_principal="same", verifier_principal="same",
            )

    def test_paths_outside_governor_namespace_are_rejected(self):
        fake = FakeGitHub()
        work = dict(WORK, path="README.md")
        with self.assertRaises(ExecutorError):
            self.run_order(fake, work=work)
        self.assertEqual(fake.writes, [])

    def test_replace_file_is_not_in_pilot_allowlist(self):
        fake = FakeGitHub()
        work = dict(WORK, kind="replace_file")
        with self.assertRaises(ExecutorError):
            self.run_order(fake, work=work)
        self.assertEqual(fake.writes, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
