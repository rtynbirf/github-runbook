import base64
import hashlib
import unittest

from scripts.governor_github_pr_executor import GitHubPullRequestExecutor
from scripts.governor_work_producer import WorkOrder


class PullRequestExecutorTests(unittest.TestCase):
    def make_order(self, **changes):
        values = dict(work_id="abcdef0123456789abcdef01", subject="Repair verified behavior",
                      kind="replace_file", path="src/module.py", content="VALUE = 2\n",
                      rationale="Regression evidence", expected_sha256=hashlib.sha256(b"VALUE = 1\n").hexdigest())
        values.update(changes)
        return WorkOrder(**values)

    def test_creates_branch_commit_and_unmerged_pr_after_exact_precondition(self):
        calls = []
        def get(path):
            calls.append(("GET", path))
            if "/git/ref/" in path:
                return 200, {"object": {"sha": "a" * 40}}
            content = b"VALUE = 2\n" if "?ref=governor%2Fwork-" in path else b"VALUE = 1\n"
            return 200, {"sha": "b" * 40, "encoding": "base64",
                         "content": base64.b64encode(content).decode()}
        def post(path, body):
            calls.append(("POST", path, body))
            if path.endswith("/git/refs"):
                return 201, {"ref": body["ref"], "object": {"sha": "a" * 40}}
            return 201, {"number": 73, "html_url": "https://github.com/acme/demo/pull/73", "head": {"sha": "c" * 40}, "base": {"ref": "main", "sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}
        def put(path, body):
            calls.append(("PUT", path, body))
            return 200, {"commit": {"sha": "c" * 40}}
        receipt = GitHubPullRequestExecutor("acme/demo", get, post, put).execute_replace(self.make_order())
        self.assertEqual(receipt.status, "PR_OPENED")
        self.assertEqual(receipt.pull_number, 73)
        self.assertEqual(receipt.base_sha, "a" * 40)
        self.assertEqual(receipt.branch, "governor/work-abcdef0123456789abcdef01-" + "a" * 8)
        self.assertEqual(receipt.after_sha, "c" * 40)
        self.assertEqual([x[0] for x in calls], ["GET", "GET", "POST", "PUT", "GET", "POST"])
        self.assertEqual(calls[-1][2]["base"], "main")

    def test_pr_with_unexpected_head_sha_is_not_accepted(self):
        def get(path):
            if "/git/ref/" in path:
                return 200, {"object": {"sha": "a" * 40}}
            return 200, {"sha": "b" * 40, "encoding": "base64",
                         "content": base64.b64encode(b"VALUE = 1\n").decode()}
        def post(path, body):
            if path.endswith("/git/refs"):
                return 201, {"ref": body["ref"], "object": {"sha": "a" * 40}}
            return 201, {"number": 73, "html_url": "https://github.com/acme/demo/pull/73",
                         "head": {"sha": "d" * 40}, "base": {"ref": "main", "sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}
        receipt = GitHubPullRequestExecutor("acme/demo", get, post,
            lambda p,b: (200, {"commit": {"sha": "c" * 40}})).execute_replace(self.make_order())
        self.assertEqual(receipt.status, "UNKNOWN")
        self.assertIsNone(receipt.pull_number)

    def test_pr_with_unexpected_base_sha_is_not_accepted(self):
        def get(path):
            if "/git/ref/" in path:
                return 200, {"object": {"sha": "a" * 40}}
            return 200, {"sha": "b" * 40, "encoding": "base64",
                         "content": base64.b64encode(b"VALUE = 1\\n").decode()}
        def post(path, body):
            if path.endswith("/git/refs"):
                return 201, {"ref": body["ref"], "object": {"sha": "a" * 40}}
            return 201, {"number": 73, "html_url": "https://github.com/acme/demo/pull/73",
                         "head": {"sha": "c" * 40}, "base": {"ref": "main", "sha": "d" * 40}}
        receipt = GitHubPullRequestExecutor("acme/demo", get, post,
            lambda p,b: (200, {"commit": {"sha": "c" * 40}})).execute_replace(self.make_order())
        self.assertEqual(receipt.status, "UNKNOWN")
        self.assertIsNone(receipt.pull_number)

    def test_invalid_work_order_id_is_blocked_before_api_calls(self):
        calls = []
        executor = GitHubPullRequestExecutor("acme/demo", lambda p: calls.append(p) or (200, {}),
                                              lambda p,b: (201, {}), lambda p,b: (200, {}))
        receipt = executor.execute_replace(self.make_order(work_id="../malicious"))
        self.assertEqual(receipt.status, "BLOCKED")
        self.assertEqual(calls, [])

    def test_branch_ref_must_match_expected_name_and_base_sha(self):
        calls = []
        def get(path):
            if "/git/ref/" in path:
                return 200, {"object": {"sha": "a" * 40}}
            return 200, {"sha": "b" * 40, "encoding": "base64",
                         "content": base64.b64encode(b"VALUE = 1\n").decode()}
        def post(path, body):
            calls.append(path)
            if path.endswith("/git/refs"):
                return 201, {"ref": body["ref"], "object": {"sha": "d" * 40}}
            return 201, {}
        receipt = GitHubPullRequestExecutor("acme/demo", get, post,
            lambda p,b: (200, {})).execute_replace(self.make_order())
        self.assertEqual(receipt.status, "UNKNOWN")
        self.assertEqual(len(calls), 1)

    def test_post_write_content_mismatch_does_not_open_pr(self):
        post_calls = []
        get_count = 0
        def get(path):
            nonlocal get_count
            get_count += 1
            if "/git/ref/" in path:
                return 200, {"object": {"sha": "a" * 40}}
            if get_count == 2:
                return 200, {"sha": "b" * 40, "encoding": "base64",
                             "content": base64.b64encode(b"VALUE = 1\n").decode()}
            return 200, {"sha": "e" * 40, "encoding": "base64",
                         "content": base64.b64encode(b"UNEXPECTED = 9\n").decode()}
        def post(path, body):
            post_calls.append(path)
            if path.endswith("/git/refs"):
                return 201, {"ref": body["ref"], "object": {"sha": "a" * 40}}
            return 201, {"number": 73, "html_url": "https://github.com/acme/demo/pull/73",
                         "head": {"sha": "c" * 40}, "base": {"ref": "main", "sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}
        receipt = GitHubPullRequestExecutor("acme/demo", get, post,
            lambda p,b: (200, {"commit": {"sha": "c" * 40}})).execute_replace(self.make_order())
        self.assertEqual(receipt.status, "UNKNOWN")
        self.assertIsNone(receipt.pull_number)
        self.assertEqual(len(post_calls), 1)  # branch only; no PR opened

    def test_noncanonical_paths_are_blocked_before_api_calls(self):
        for path in ("src//module.py", "src/./module.py", "src\\module.py", "src/../module.py"):
            calls = []
            executor = GitHubPullRequestExecutor("acme/demo",
                lambda p: calls.append(p) or (200, {}), lambda p,b: (201, {}),
                lambda p,b: (200, {}))
            receipt = executor.execute_replace(self.make_order(path=path))
            self.assertEqual(receipt.status, "BLOCKED", path)
            self.assertEqual(calls, [], path)

    def test_precondition_mismatch_does_not_create_branch(self):
        posts = []
        def get(path):
            if "/git/ref/" in path:
                return 200, {"object": {"sha": "a" * 40}}
            return 200, {"sha": "b" * 40, "encoding": "base64",
                         "content": base64.b64encode(b"concurrent edit").decode()}
        receipt = GitHubPullRequestExecutor("acme/demo", get,
            lambda p,b: posts.append((p,b)) or (201,{}),
            lambda p,b: (200,{})).execute_replace(self.make_order())
        self.assertEqual(receipt.status, "BLOCKED")
        self.assertEqual(posts, [])

    def test_create_file_and_missing_precondition_are_blocked(self):
        executor = GitHubPullRequestExecutor("acme/demo", lambda p:(200,{}),
                                              lambda p,b:(201,{}), lambda p,b:(200,{}))
        self.assertEqual(executor.execute_replace(self.make_order(kind="create_file")).status, "BLOCKED")
        self.assertEqual(executor.execute_replace(self.make_order(expected_sha256=None)).status, "BLOCKED")

    def test_path_traversal_is_blocked_before_api_calls(self):
        calls = []
        executor = GitHubPullRequestExecutor("acme/demo", lambda p: calls.append(p) or (200, {}),
                                              lambda p,b: (201, {}), lambda p,b: (200, {}))
        receipt = executor.execute_replace(self.make_order(path="../outside.py"))
        self.assertEqual(receipt.status, "BLOCKED")
        self.assertEqual(calls, [])

    def test_unconfirmed_branch_creation_stops_before_file_write(self):
        writes = []
        executor = GitHubPullRequestExecutor(
            "acme/demo",
            lambda p: (200, {"object":{"sha":"a"*40}}) if "/git/ref/" in p else
                      (200, {"sha":"b"*40,"encoding":"base64","content":base64.b64encode(b"VALUE = 1\n").decode()}),
            lambda p,b: (403, {}),
            lambda p,b: writes.append((p,b)) or (200, {}),
        )
        self.assertEqual(executor.execute_replace(self.make_order()).status, "UNKNOWN")
        self.assertEqual(writes, [])


if __name__ == "__main__":
    unittest.main()
