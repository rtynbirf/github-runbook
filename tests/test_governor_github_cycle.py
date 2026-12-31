import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.governor_github_cycle import (
    GitHubWorkOrderAdapter,
    run_github_work_order_cycle,
)


class GitHubWorkOrderCycleTests(unittest.TestCase):
    def test_scan_plan_publish_and_idempotent_second_run(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "pyproject.toml").write_text(
                '[project]\nname = "sample-project"\n', encoding="utf-8"
            )
            (root / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
            issues = []
            created = []

            def get(path):
                self.assertIn("state=all", path)
                return 200, list(issues)

            def post(path, payload):
                self.assertTrue(path.endswith("/issues"))
                number = len(issues) + 1
                issue = {
                    "number": number,
                    "html_url": f"https://github.com/rtynbirf/github-runbook/issues/{number}",
                    "title": payload["title"],
                    "body": payload["body"],
                }
                issues.append(issue)
                created.append(issue)
                return 201, issue

            first = run_github_work_order_cycle(
                root, repository="rtynbirf/github-runbook",
                api_get=get, api_post=post,
            )
            second = run_github_work_order_cycle(
                root, repository="rtynbirf/github-runbook",
                api_get=get, api_post=post,
            )

            self.assertEqual(first.scan_status, "COMPLETE")
            self.assertEqual(first.status, "WORK_ORDERS_PUBLISHED")
            self.assertTrue(created)
            self.assertTrue(all(item.status == "CREATED" for item in first.receipts))
            self.assertEqual(second.status, "NO_NEW_WORK_ORDERS")
            self.assertTrue(all(item.status == "EXISTS" for item in second.receipts))
            self.assertEqual(len(created), len(issues))

    def test_incomplete_issue_inventory_fails_closed(self):
        adapter = GitHubWorkOrderAdapter(
            "rtynbirf/github-runbook",
            lambda path: (403, {"message": "forbidden"}),
            lambda path, body: self.fail("must not create issue"),
        )
        with self.assertRaisesRegex(RuntimeError, "inventory incomplete"):
            adapter.list_issues()

    def test_issue_create_requires_confirmed_github_response(self):
        adapter = GitHubWorkOrderAdapter(
            "rtynbirf/github-runbook",
            lambda path: (200, []),
            lambda path, body: (202, {}),
        )
        with self.assertRaisesRegex(RuntimeError, "not confirmed"):
            adapter.create_issue("title", "body")

    def test_rejects_invalid_repository(self):
        with self.assertRaises(ValueError):
            GitHubWorkOrderAdapter("invalid", lambda p: (200, []), lambda p, b: (201, {}))


if __name__ == "__main__":
    unittest.main()
