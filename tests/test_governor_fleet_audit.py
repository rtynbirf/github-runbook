#!/usr/bin/env python3
"""Tests for paginated read-only fleet discovery (owner-scoped and public fallback)."""
import unittest
from scripts.governor_fleet_audit import discover_owned_repositories


def _is_page(path: str, n: int) -> bool:
    """Exact page match — 'page=1' is a substring of 'page=10', 'page=11', ..."""
    marker = f"page={n}"
    return f"{marker}&" in path or path.endswith(marker)


OWNER_USER = (200, {"login": "rtynbirf", "type": "User"})
BOT_USER = (200, {"login": "github-actions[bot]", "type": "Bot"})


class FleetDiscoveryTests(unittest.TestCase):
    def test_discovers_only_requested_owner_and_paginates(self):
        calls = []

        def get(path):
            calls.append(path)
            if path == "/user":
                return OWNER_USER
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
        # /user + две страницы owner-листинга
        self.assertEqual(len(calls), 3)

    def test_failed_page_marks_inventory_incomplete(self):
        def get(path):
            if path == "/user":
                return OWNER_USER
            if _is_page(path, 1):
                return 200, [{"full_name": "rtynbirf/a",
                              "owner": {"login": "rtynbirf"}}] * 100
            return 403, {"message": "forbidden"}

        rows, complete = discover_owned_repositories(get, "rtynbirf")
        self.assertFalse(complete)
        self.assertEqual(len(rows), 1)

    def test_empty_final_page_completes_inventory(self):
        def get(path):
            if path == "/user":
                return OWNER_USER
            return 200, []

        rows, complete = discover_owned_repositories(get, "rtynbirf")
        self.assertTrue(complete)
        self.assertEqual(rows, [])

    def test_bot_token_falls_back_to_public_enumeration(self):
        """Repository-scoped token (github.token = installation bot) cannot
        prove owner-scoped completeness: honest public-only fallback."""
        calls = []

        def get(path):
            calls.append(path)
            if path == "/user":
                return BOT_USER
            if path.startswith("/users/rtynbirf/repos") and _is_page(path, 1):
                return 200, [
                    {"full_name": "rtynbirf/a", "owner": {"login": "rtynbirf"}},
                    {"full_name": "rtynbirf/b", "owner": {"login": "rtynbirf"}},
                ]
            if path.startswith("/users/rtynbirf/repos"):
                return 200, []
            return 404, {"message": "unexpected endpoint: " + path}

        rows, complete = discover_owned_repositories(get, "rtynbirf")
        self.assertFalse(complete)  # публичный режим честно неполный
        self.assertEqual([row["full_name"] for row in rows],
                         ["rtynbirf/a", "rtynbirf/b"])
        self.assertTrue(all(c.startswith("/user") for c in calls))

    def test_owner_endpoint_forbidden_falls_back_to_public(self):
        """Устаревший/слабый пользовательский токен: /user отвечает владельцем,
        но /user/repos запрещён — публичный fallback вместо пустого BLOCKED."""
        def get(path):
            if path == "/user":
                return OWNER_USER
            if path.startswith("/user/repos"):
                return 403, {"message": "resource not accessible"}
            if path.startswith("/users/rtynbirf/repos"):
                return 200, [{"full_name": "rtynbirf/x",
                              "owner": {"login": "rtynbirf"}}]
            return 404, {"message": "unexpected endpoint: " + path}

        rows, complete = discover_owned_repositories(get, "rtynbirf")
        self.assertFalse(complete)
        self.assertEqual([row["full_name"] for row in rows], ["rtynbirf/x"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
