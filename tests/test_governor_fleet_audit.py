#!/usr/bin/env python3
"""Tests for paginated read-only fleet discovery."""
import unittest
from scripts.governor_fleet_audit import discover_owned_repositories


def _is_page(path: str, n: int) -> bool:
    """Exact page match — 'page=1' is a substring of 'page=10', 'page=11', ..."""
    marker = f"page={n}"
    return f"{marker}&" in path or path.endswith(marker)


class FleetDiscoveryTests(unittest.TestCase):
    def test_discovers_only_requested_owner_and_paginates(self):
        calls = []

        def get(path):
            calls.append(path)
            if _is_page(path, 1):
                return 200, [
                    {"full_name": "rtynbirf/a", "owner": {"login": "rtynbirf"}},
                    {"full_name": "other/b", "owner": {"login": "other"}},
                ] + [
                    {"full_name": f"other/x{i}", "owner": {"login": "other"}}
                    for i in range(98)
                ]
            return 200, [
                {"full_name": "rtynbirf/c", "owner": {"login": "rtynbirf"}}
            ]

        rows, complete = discover_owned_repositories(get, "rtynbirf")
        self.assertTrue(complete)
        self.assertEqual([row["full_name"] for row in rows],
                         ["rtynbirf/a", "rtynbirf/c"])
        self.assertEqual(len(calls), 2)

    def test_failed_page_marks_inventory_incomplete(self):
        def get(path):
            if _is_page(path, 1):
                return 200, [{"full_name": "rtynbirf/a",
                              "owner": {"login": "rtynbirf"}}] * 100
            return 403, {"message": "forbidden"}

        rows, complete = discover_owned_repositories(get, "rtynbirf")
        self.assertFalse(complete)
        self.assertEqual(len(rows), 1)

    def test_empty_final_page_completes_inventory(self):
        def get(path):
            return 200, []

        rows, complete = discover_owned_repositories(get, "rtynbirf")
        self.assertTrue(complete)
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
