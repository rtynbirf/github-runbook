#!/usr/bin/env python3
"""Fail-closed GitHub executor for bounded GENESIS Governor work orders.

Only creates a new file under governor-generated/ on an isolated branch, then
opens a draft PR after a separate read-only GitHub App installation verifies
the exact branch SHA, file bytes, blob SHA, and draft PR metadata. Never merges.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import PurePosixPath
from typing import Any, Callable

from scripts.governor_core import EvidenceStatus, VerificationReceipt, verify_receipt

API = "https://api.github.com"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
WORK_ID_RE = re.compile(r"^[a-f0-9]{16,64}$")
ALLOWED_PREFIX = "governor-generated/"
MAX_CONTENT_BYTES = 32 * 1024

ApiGet = Callable[[str], tuple[int, Any]]
ApiWrite = Callable[[str, str, dict[str, Any] | None], tuple[int, Any]]


class ExecutorError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExecutionResult:
    status: str
    repository: str
    branch: str | None
    commit_sha: str | None
    blob_sha: str | None
    pull_request: int | None
    pull_request_url: str | None
    receipt: dict[str, Any] | None
    reason: str


def _valid_path(value: str) -> bool:
    path = PurePosixPath(value)
    return (
        not path.is_absolute()
        and bool(path.parts)
        and all(part not in ("", ".", "..") for part in path.parts)
        and value.startswith(ALLOWED_PREFIX)
        and not value.endswith("/")
    )


def execute_create_file(
    *,
    repository: str,
    base_ref: str,
    base_sha: str,
    work_order: dict[str, Any],
    executor_get: ApiGet,
    executor_write: ApiWrite,
    verifier_get: ApiGet,
    executor_principal: str,
    verifier_principal: str,
) -> ExecutionResult:
    """Create one allowlisted file and independently verify a draft PR."""
    owner, sep, repo_name = repository.partition("/")
    if owner != "rtynbirf" or not sep or not repo_name or "/" in repo_name:
        raise ExecutorError("pilot is restricted to rtynbirf-owned repositories")
    if not SHA_RE.fullmatch(base_sha):
        raise ExecutorError("base_sha must be a full 40-character commit SHA")
    if not base_ref or any(x in base_ref for x in ("..", "@{", " ", "~", "^", ":")):
        raise ExecutorError("invalid base ref")
    if not executor_principal or not verifier_principal or executor_principal == verifier_principal:
        raise ExecutorError("executor and verifier must be distinct authenticated principals")

    work_id = str(work_order.get("work_id", ""))
    path = str(work_order.get("path", ""))
    content = work_order.get("content")
    rationale = str(work_order.get("rationale", "")).strip()
    if not WORK_ID_RE.fullmatch(work_id):
        raise ExecutorError("work_id must be 16-64 lowercase hexadecimal characters")
    if work_order.get("kind") != "create_file":
        raise ExecutorError("only create_file work orders are supported by this pilot")
    if not _valid_path(path):
        raise ExecutorError(f"path must be a new file under {ALLOWED_PREFIX}")
    if not isinstance(content, str) or not content:
        raise ExecutorError("content must be a non-empty UTF-8 string")
    payload = content.encode("utf-8")
    if len(payload) > MAX_CONTENT_BYTES:
        raise ExecutorError(f"content exceeds {MAX_CONTENT_BYTES} byte pilot limit")
    if not rationale or len(rationale) > 500:
        raise ExecutorError("rationale must contain 1-500 characters")

    branch = f"governor/{work_id}"
    root = f"/repos/{owner}/{repo_name}"
    ref_path = f"{root}/git/ref/heads/{urllib.parse.quote(base_ref, safe='')}"
    status, ref_data = executor_get(ref_path)
    current_sha = ref_data.get("object", {}).get("sha") if status == 200 and isinstance(ref_data, dict) else None
    if current_sha != base_sha:
        return ExecutionResult("BLOCKED", repository, None, None, None, None, None, None,
                               "base ref no longer points to the supplied base_sha")

    tree_status, tree = executor_get(f"{root}/git/trees/{base_sha}?recursive=1")
    if (tree_status != 200 or not isinstance(tree, dict)
            or tree.get("truncated") is not False or not isinstance(tree.get("tree"), list)):
        return ExecutionResult("BLOCKED", repository, None, None, None, None, None, None,
                               "complete base tree could not prove target absence")
    if any(item.get("path") == path for item in tree["tree"] if isinstance(item, dict)):
        return ExecutionResult("BLOCKED", repository, None, None, None, None, None, None,
                               "target already exists at the exact base SHA")

    create_status, _ = executor_write(
        "POST", f"{root}/git/refs",
        {"ref": f"refs/heads/{branch}", "sha": base_sha},
    )
    if create_status != 201:
        return ExecutionResult("BLOCKED", repository, None, None, None, None, None, None,
                               f"isolated branch creation rejected (HTTP {create_status})")

    put_status, put_data = executor_write(
        "PUT", f"{root}/contents/{urllib.parse.quote(path, safe='/')}",
        {
            "message": f"genesis governor: propose {work_id}",
            "content": base64.b64encode(payload).decode("ascii"),
            "branch": branch,
        },
    )
    commit_sha = (put_data.get("commit") or {}).get("sha") if isinstance(put_data, dict) else None
    blob_sha = (put_data.get("content") or {}).get("sha") if isinstance(put_data, dict) else None
    if put_status != 201 or not isinstance(commit_sha, str) or not SHA_RE.fullmatch(commit_sha) or not blob_sha:
        return ExecutionResult("FAILED", repository, branch, None, None, None, None, None,
                               f"file creation failed (HTTP {put_status}); isolated branch retained for diagnosis")

    verify_ref_status, verify_ref = verifier_get(
        f"{root}/git/ref/heads/{urllib.parse.quote(branch, safe='/')}"
    )
    verify_file_status, verify_file = verifier_get(
        f"{root}/contents/{urllib.parse.quote(path, safe='/')}?ref={commit_sha}"
    )
    observed_sha = verify_ref.get("object", {}).get("sha") if isinstance(verify_ref, dict) else None
    encoded = verify_file.get("content") if isinstance(verify_file, dict) else None
    try:
        observed_bytes = base64.b64decode(encoded, validate=True) if encoded else None
    except (ValueError, TypeError):
        observed_bytes = None
    observed_blob = verify_file.get("sha") if isinstance(verify_file, dict) else None
    expected_after = {
        "branch_sha": commit_sha,
        "blob_sha": blob_sha,
        "content_sha256": hashlib.sha256(payload).hexdigest(),
    }
    observed_after = {
        "branch_sha": observed_sha,
        "blob_sha": observed_blob,
        "content_sha256": hashlib.sha256(observed_bytes).hexdigest() if observed_bytes is not None else None,
    }
    if (verify_ref_status != 200 or verify_file_status != 200
            or observed_bytes != payload or observed_after != expected_after):
        rollback_status, _ = executor_write(
            "DELETE", f"{root}/contents/{urllib.parse.quote(path, safe='/')}",
            {"message": f"rollback unverified governor proposal {work_id}",
             "sha": blob_sha, "branch": branch},
        )
        suffix = "rollback accepted" if rollback_status == 200 else f"rollback not confirmed (HTTP {rollback_status})"
        return ExecutionResult("FAILED", repository, branch, commit_sha, blob_sha, None, None, None,
                               f"independent read-back mismatch; {suffix}")

    receipt = VerificationReceipt(
        action_id=work_id,
        executor_source="github_contents_write_api",
        verifier_source="github_contents_read_api",
        executor_principal=executor_principal,
        verifier_principal=verifier_principal,
        executor_implementation="governor_github_executor.v1",
        verifier_implementation="governor_github_readonly_client.v1",
        verifier_read_only=True,
        verification_status=EvidenceStatus.OBSERVED,
        verification_evidence_id=f"github-readback:{commit_sha}:{blob_sha}",
        observed_after=observed_after,
        expected_after=expected_after,
        artifact_change=True,
        after_sha=commit_sha,
    )
    accepted, receipt_reason = verify_receipt(receipt)
    if not accepted:
        return ExecutionResult("BLOCKED", repository, branch, commit_sha, blob_sha, None, None,
                               asdict(receipt), receipt_reason)

    pr_status, pr_data = executor_write(
        "POST", f"{root}/pulls",
        {
            "title": f"Governor proposal: {work_id}",
            "head": branch,
            "base": base_ref,
            "draft": True,
            "body": (
                "## GENESIS Governor controlled proposal\n\n"
                f"Work ID: {work_id}\n\n"
                f"Rationale: {rationale}\n\n"
                f"Base SHA: {base_sha}\n\n"
                f"Proposed commit: {commit_sha}\n\n"
                "This PR is deliberately draft and is never auto-merged by the pilot."
            ),
        },
    )
    if pr_status != 201 or not isinstance(pr_data, dict) or not isinstance(pr_data.get("number"), int):
        return ExecutionResult("VERIFIED_BRANCH_NO_PR", repository, branch, commit_sha, blob_sha,
                               None, None, asdict(receipt),
                               f"branch and bytes independently verified; draft PR creation failed (HTTP {pr_status})")

    pr_number = pr_data["number"]
    verify_pr_status, verify_pr = verifier_get(f"{root}/pulls/{pr_number}")
    head = verify_pr.get("head", {}) if isinstance(verify_pr, dict) else {}
    base = verify_pr.get("base", {}) if isinstance(verify_pr, dict) else {}
    pr_ok = (
        verify_pr_status == 200
        and verify_pr.get("state") == "open"
        and verify_pr.get("draft") is True
        and head.get("ref") == branch
        and head.get("sha") == commit_sha
        and base.get("ref") == base_ref
    )
    if not pr_ok:
        return ExecutionResult("UNKNOWN_PR_VERIFICATION", repository, branch, commit_sha, blob_sha,
                               pr_number, pr_data.get("html_url"), asdict(receipt),
                               "draft PR exists but independent read-only verification is incomplete")
    return ExecutionResult("VERIFIED_DRAFT_PR", repository, branch, commit_sha, blob_sha,
                           pr_number, pr_data.get("html_url"), asdict(receipt),
                           "isolated branch, exact file bytes, independent receipt, and draft PR verified")


class GitHubClient:
    def __init__(self, token: str):
        if not token:
            raise ExecutorError("required GitHub token is missing")
        self.token = token

    def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        request = urllib.request.Request(
            API + path,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
                "User-Agent": "genesis-governor-pilot",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                payload = json.loads(raw) if raw else {}
                return response.status, payload
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                payload = {}
            return error.code, payload
        except (TimeoutError, urllib.error.URLError):
            return 0, {}



class GitHubReadOnlyClient:
    """Independent GET-only implementation used for post-write verification."""

    def __init__(self, token: str):
        if not token:
            raise ExecutorError("required read-only verifier token is missing")
        self.token = token

    def get(self, path: str) -> tuple[int, Any]:
        request = urllib.request.Request(
            API + path,
            method="GET",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "genesis-governor-readonly-verifier",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                payload = {}
            return error.code, payload
        except (TimeoutError, urllib.error.URLError):
            return 0, {}



def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--base-ref", required=True)
    parser.add_argument("--base-sha", required=True)
    parser.add_argument("--work-order-json", required=True)
    args = parser.parse_args()
    try:
        work_order = json.loads(args.work_order_json)
        if not isinstance(work_order, dict):
            raise ExecutorError("work order must be a JSON object")
        writer = GitHubClient(os.environ.get("GOVERNOR_WRITE_TOKEN", ""))
        verifier = GitHubReadOnlyClient(os.environ.get("GITHUB_TOKEN", ""))
        writer_status, writer_identity = writer.request("GET", "/user")
        verifier_status, verifier_identity = verifier.get("/installation/repositories?per_page=100&page=1")
        if writer_status != 200 or not isinstance(writer_identity, dict) or not writer_identity.get("login"):
            raise ExecutorError("writer principal could not be authenticated")
        if verifier_status != 200 or not isinstance(verifier_identity, dict) or not isinstance(verifier_identity.get("repositories"), list):
            raise ExecutorError("read-only GitHub Actions installation token could not be authenticated")
        installed_repositories = {item.get("full_name") for item in verifier_identity["repositories"] if isinstance(item, dict)}
        if args.repository not in installed_repositories:
            raise ExecutorError("read-only verifier installation does not include the target repository")
        result = execute_create_file(
            repository=args.repository,
            base_ref=args.base_ref,
            base_sha=args.base_sha,
            work_order=work_order,
            executor_get=lambda path: writer.request("GET", path),
            executor_write=writer.request,
            verifier_get=verifier.get,
            executor_principal=f"user:{writer_identity['login']}",
            verifier_principal="github-actions[bot]:repository-installation",
        )
        print(json.dumps(asdict(result), ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if result.status == "VERIFIED_DRAFT_PR" else 2
    except (ExecutorError, ValueError, TypeError, json.JSONDecodeError) as error:
        print(json.dumps({"status": "BLOCKED", "reason": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
