#!/usr/bin/env python3
"""Connect repository understanding and planning to idempotent GitHub work-order Issues.

The adapter is deliberately injected: callers must provide authenticated GitHub
GET/POST functions. A complete scan and complete issue pagination are required
before publishing. This module creates tracking Issues only; it never edits source
files, creates branches, or merges pull requests.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping
from urllib.parse import quote

from scripts.governor_github_work_orders import PublishReceipt, publish_work_orders
from scripts.governor_repository_understanding import understand_repository
from scripts.governor_work_planner import plan_findings


ApiGet = Callable[[str], tuple[int, Any]]
ApiPost = Callable[[str, Mapping[str, Any]], tuple[int, Any]]


@dataclass(frozen=True)
class GitHubCycleResult:
    repository: str
    scan_status: str
    model_sha256: str
    planned_count: int
    receipts: tuple[PublishReceipt, ...]
    status: str


class GitHubWorkOrderAdapter:
    """Minimal authenticated GitHub Issues adapter with complete pagination."""

    def __init__(self, repository: str, api_get: ApiGet, api_post: ApiPost) -> None:
        if repository.count("/") != 1 or any(not part for part in repository.split("/")):
            raise ValueError("repository must be owner/name")
        self.repository = repository
        self.api_get = api_get
        self.api_post = api_post
        self._base = "/repos/" + quote(repository.split("/")[0], safe="") + "/" + quote(repository.split("/")[1], safe="")

    def list_issues(self):
        issues: list[Mapping[str, Any]] = []
        page = 1
        while True:
            status, payload = self.api_get(
                f"{self._base}/issues?state=all&per_page=100&page={page}"
            )
            if status != 200 or not isinstance(payload, list):
                raise RuntimeError(
                    f"GitHub issue inventory incomplete: HTTP {status} on page {page}"
                )
            if any(not isinstance(item, dict) for item in payload):
                raise RuntimeError(f"GitHub issue inventory malformed on page {page}")
            issues.extend(payload)
            if len(payload) < 100:
                return tuple(issues)
            page += 1

    def create_issue(self, title: str, body: str) -> Mapping[str, Any]:
        status, payload = self.api_post(
            f"{self._base}/issues", {"title": title, "body": body}
        )
        if status != 201 or not isinstance(payload, dict):
            raise RuntimeError(f"GitHub issue creation not confirmed: HTTP {status}")
        if not isinstance(payload.get("number"), int) or not payload.get("html_url"):
            raise RuntimeError("GitHub issue creation response lacks number or html_url")
        return payload


def run_github_work_order_cycle(
    root,
    *,
    repository: str,
    api_get: ApiGet,
    api_post: ApiPost,
) -> GitHubCycleResult:
    """Scan, plan, and publish all eligible findings as idempotent Issues."""
    model = understand_repository(root)
    orders = plan_findings(
        model.findings,
        scan_status=model.scan_status,
        model_sha256=model.model_sha256,
    )
    adapter = GitHubWorkOrderAdapter(repository, api_get, api_post)
    receipts = publish_work_orders(
        orders,
        repository=repository,
        model_sha256=model.model_sha256,
        scan_status=model.scan_status,
        list_issues=adapter.list_issues,
        create_issue=adapter.create_issue,
    )
    if model.scan_status != "COMPLETE":
        status = "BLOCKED_INCOMPLETE_SCAN"
    elif any(item.status == "UNKNOWN" for item in receipts):
        status = "UNKNOWN_PUBLICATION_RESULT"
    elif any(item.status == "CREATED" for item in receipts):
        status = "WORK_ORDERS_PUBLISHED"
    elif any(item.status == "BLOCKED" for item in receipts):
        status = "WORK_ORDERS_PARTIALLY_BLOCKED"
    else:
        status = "NO_NEW_WORK_ORDERS"
    return GitHubCycleResult(
        repository, model.scan_status, model.model_sha256,
        len(orders), receipts, status,
    )


__all__ = ["GitHubCycleResult", "GitHubWorkOrderAdapter", "run_github_work_order_cycle"]
