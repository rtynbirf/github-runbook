#!/usr/bin/env python3
"""Create isolated GitHub PRs for explicitly specified, SHA-guarded file repairs.

This executor never merges. It accepts only replace_file work orders, verifies the
base ref and target blob, creates a unique branch, commits the requested bytes,
and opens a PR. CI/review remains the independent acceptance boundary.
"""
from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from pathlib import PurePosixPath
from urllib.parse import quote

from scripts.governor_work_producer import WorkOrder


ApiGet = Callable[[str], tuple[int, Any]]
ApiPost = Callable[[str, Mapping[str, Any]], tuple[int, Any]]
ApiPut = Callable[[str, Mapping[str, Any]], tuple[int, Any]]
_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_WORK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


@dataclass(frozen=True)
class PullRequestReceipt:
    work_id: str
    status: str
    branch: str | None
    base_sha: str | None
    before_sha: str | None
    after_sha: str | None
    pull_number: int | None
    pull_url: str | None
    reason: str


class GitHubPullRequestExecutor:
    """Injected GitHub REST transport; no credentials or network hidden in module."""

    def __init__(self, repository: str, api_get: ApiGet, api_post: ApiPost, api_put: ApiPut):
        parts = repository.split("/")
        if len(parts) != 2 or not all(parts):
            raise ValueError("repository must be owner/name")
        self.repository = repository
        self.api_get, self.api_post, self.api_put = api_get, api_post, api_put
        self.base = "/repos/" + "/".join(quote(part, safe="") for part in parts)

    def execute_replace(self, order: WorkOrder, *, base_branch: str = "main") -> PullRequestReceipt:
        if not isinstance(order.work_id, str) or not _WORK_ID.fullmatch(order.work_id):
            return PullRequestReceipt(str(getattr(order, "work_id", "")), "BLOCKED", None, None, None, None,
                                      None, None, "invalid work-order identifier")
        if order.kind != "replace_file":
            return PullRequestReceipt(order.work_id, "BLOCKED", None, None, None, None,
                                      None, None, "only replace_file work orders are supported")
        if (not isinstance(order.path, str) or not order.path or "\\" in order.path
                or order.path.startswith("/")
                or any(part in {"", ".", ".."} for part in order.path.split("/"))
                or any(ord(char) < 32 or ord(char) == 127 for char in order.path)):
            return PullRequestReceipt(order.work_id, "BLOCKED", None, None, None, None,
                                      None, None, "unsafe target path")
        relative = PurePosixPath(order.path)
        if relative.is_absolute() or not relative.parts:
            return PullRequestReceipt(order.work_id, "BLOCKED", None, None, None, None,
                                      None, None, "unsafe target path")
        if not order.expected_sha256 or not _DIGEST.fullmatch(order.expected_sha256):
            return PullRequestReceipt(order.work_id, "BLOCKED", None, None, None, None,
                                      None, None, "a valid expected_sha256 precondition is required")
        if not base_branch or "/" in base_branch:
            return PullRequestReceipt(order.work_id, "BLOCKED", None, None, None, None,
                                      None, None, "invalid base branch")

        status, ref = self.api_get(f"{self.base}/git/ref/heads/{quote(base_branch, safe='')}")
        base_sha = ref.get("object", {}).get("sha") if status == 200 and isinstance(ref, dict) else None
        if not isinstance(base_sha, str) or not _SHA.fullmatch(base_sha):
            return PullRequestReceipt(order.work_id, "UNKNOWN", None, None, None, None,
                                      None, None, f"base ref not verified (HTTP {status})")

        path = "/".join(quote(part, safe="") for part in order.path.split("/"))
        file_status, file_data = self.api_get(f"{self.base}/contents/{path}?ref={base_sha}")
        before_sha = file_data.get("sha") if file_status == 200 and isinstance(file_data, dict) else None
        if file_status != 200 or not isinstance(before_sha, str):
            return PullRequestReceipt(order.work_id, "BLOCKED", None, base_sha, None, None,
                                      None, None, f"target file not readable (HTTP {file_status})")
        # Git blob SHA-1 is not interchangeable with the work-order SHA-256.
        # Decode the authoritative GitHub content and compare exact bytes.
        encoded = file_data.get("content")
        if file_data.get("encoding") != "base64" or not isinstance(encoded, str):
            return PullRequestReceipt(order.work_id, "UNKNOWN", None, base_sha, before_sha, None,
                                      None, None, "target content is not available as base64")
        try:
            original = base64.b64decode("".join(encoded.split()), validate=True)
        except (ValueError, TypeError):
            return PullRequestReceipt(order.work_id, "UNKNOWN", None, base_sha, before_sha, None,
                                      None, None, "target content could not be decoded")
        if hashlib.sha256(original).hexdigest() != order.expected_sha256:
            return PullRequestReceipt(order.work_id, "BLOCKED", None, base_sha, before_sha, None,
                                      None, None, "target SHA-256 precondition mismatch")

        branch = f"governor/work-{order.work_id}-{base_sha[:8]}"
        create_status, created_ref = self.api_post(
            f"{self.base}/git/refs",
            {"ref": f"refs/heads/{branch}", "sha": base_sha},
        )
        created_sha = created_ref.get("object", {}).get("sha") if isinstance(created_ref, dict) else None
        created_name = created_ref.get("ref") if isinstance(created_ref, dict) else None
        if (create_status != 201 or created_sha != base_sha
                or created_name != f"refs/heads/{branch}"):
            return PullRequestReceipt(order.work_id, "UNKNOWN", branch, base_sha, before_sha, None,
                                      None, None, f"branch creation not confirmed (HTTP {create_status})")

        payload = base64.b64encode(order.content.encode("utf-8")).decode("ascii")
        put_status, committed = self.api_put(
            f"{self.base}/contents/{path}",
            {"message": f"fix(governor): {order.subject[:100]}",
             "content": payload, "sha": before_sha, "branch": branch},
        )
        commit = committed.get("commit", {}) if isinstance(committed, dict) else {}
        after_sha = commit.get("sha") if put_status == 200 else None
        if not isinstance(after_sha, str) or not _SHA.fullmatch(after_sha):
            return PullRequestReceipt(order.work_id, "UNKNOWN", branch, base_sha, before_sha, None,
                                      None, None, f"file commit not confirmed (HTTP {put_status})")

        # Read the branch back before opening a PR. A commit response alone does
        # not prove that the requested replacement bytes are present at the target.
        verify_status, verified_file = self.api_get(
            f"{self.base}/contents/{path}?ref={quote(branch, safe='')}"
        )
        verified_content = verified_file.get("content") if isinstance(verified_file, dict) else None
        verified_encoding = verified_file.get("encoding") if isinstance(verified_file, dict) else None
        try:
            actual_bytes = (
                base64.b64decode("".join(verified_content.split()), validate=True)
                if verify_status == 200 and verified_encoding == "base64"
                and isinstance(verified_content, str) else None
            )
        except (ValueError, TypeError):
            actual_bytes = None
        expected_bytes = order.content.encode("utf-8")
        if actual_bytes != expected_bytes:
            return PullRequestReceipt(order.work_id, "UNKNOWN", branch, base_sha, before_sha,
                                      after_sha, None, None,
                                      f"post-write content verification failed (HTTP {verify_status})")

        pr_status, pr = self.api_post(
            f"{self.base}/pulls",
            {"title": f"[GOVERNOR] {order.subject}"[:240],
             "head": branch, "base": base_branch,
             "body": (f"## Evidence-bound repair\n\nWork order: `{order.work_id}`\n\n"
                      f"Rationale: {order.rationale}\n\n"
                      f"Precondition SHA-256: `{order.expected_sha256}`\n\n"
                      "## Verification\n"
                      "- [ ] CI passes on this exact head SHA.\n"
                      "- [ ] Reviewer independently verifies acceptance criteria.\n\n"
                      "This PR is not auto-merged by the Governor.")},
        )
        number = pr.get("number") if isinstance(pr, dict) else None
        url = pr.get("html_url") if isinstance(pr, dict) else None
        pr_head = pr.get("head", {}).get("sha") if isinstance(pr, dict) else None
        pr_base = pr.get("base", {}).get("ref") if isinstance(pr, dict) else None
        pr_base_sha = pr.get("base", {}).get("sha") if isinstance(pr, dict) else None
        if (pr_status != 201 or not isinstance(number, int) or not isinstance(url, str)
                or pr_head != after_sha or pr_base != base_branch or pr_base_sha != base_sha):
            return PullRequestReceipt(order.work_id, "UNKNOWN", branch, base_sha, before_sha,
                                      after_sha, None, None,
                                      f"PR creation or head/base verification not confirmed (HTTP {pr_status})")
        return PullRequestReceipt(order.work_id, "PR_OPENED", branch, base_sha, before_sha,
                                  after_sha, number, url,
                                  "isolated branch and PR created; independent CI/review still required")


__all__ = ["GitHubPullRequestExecutor", "PullRequestReceipt"]
