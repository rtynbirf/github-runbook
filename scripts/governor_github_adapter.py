#!/usr/bin/env python3
"""Read-only GitHub REST adapter for GENESIS GITHUB GOVERNOR.

It captures branch-pinned observations from the existing GitHub account.
The injected request function makes the adapter deterministic and testable.
No mutation endpoint is called from this module.
"""

from __future__ import annotations

import base64
import fnmatch
import re
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote

from scripts.governor_core import Evidence, EvidenceStatus


ApiGet = Callable[[str], tuple[int, Any]]

USES_RE = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)", re.M)
SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
PERMISSIONS_RE = re.compile(r"^permissions:", re.M)
PULL_REQUEST_TARGET_RE = re.compile(r"^\s*pull_request_target:", re.M)


class GitHubReadOnlyAdapter:
    """Collect a bounded, SHA-aware repository snapshot using GET requests only."""

    def __init__(self, api_get: ApiGet, owner: str = "rtynbirf") -> None:
        self.api_get = api_get
        self.owner = owner

    def _get(self, path: str) -> tuple[int, Any]:
        try:
            return self.api_get(path)
        except Exception as exc:  # transport failures are UNKNOWN, never absence
            return 0, {"error": type(exc).__name__}

    @staticmethod
    def _timestamp(value: str | None) -> str:
        return value or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    @staticmethod
    def _ruleset_applies(ruleset: dict[str, Any], branch: str) -> bool:
        if ruleset.get("target") != "branch" or ruleset.get("enforcement") != "active":
            return False
        ref_names = ruleset.get("conditions", {}).get("ref_name", {})
        includes = ref_names.get("include") or ["~ALL"]
        excludes = ref_names.get("exclude") or []

        def matches(pattern: str) -> bool:
            if pattern in ("~ALL", "~DEFAULT_BRANCH"):
                return True
            normalized = pattern.removeprefix("refs/heads/")
            return fnmatch.fnmatchcase(branch, normalized)

        return any(matches(pattern) for pattern in includes) and not any(
            matches(pattern) for pattern in excludes
        )

    @staticmethod
    def _workflow_metrics(texts: list[str]) -> dict[str, int]:
        mutable_uses = 0
        missing_permissions = 0
        pull_request_target = 0
        for text in texts:
            for match in USES_RE.finditer(text):
                reference = match.group(1)
                if reference.startswith("./") or "@" not in reference:
                    continue
                if not SHA_RE.fullmatch(reference.rsplit("@", 1)[1]):
                    mutable_uses += 1
            if not PERMISSIONS_RE.search(text):
                missing_permissions += 1
            if PULL_REQUEST_TARGET_RE.search(text):
                pull_request_target += 1
        return {
            "mutable_uses_count": mutable_uses,
            "workflow_permissions_missing_count": missing_permissions,
            "pull_request_target_count": pull_request_target,
        }

    def collect_repo(
        self,
        repository: str,
        *,
        observed_at: str | None = None,
    ) -> tuple[Evidence, ...]:
        """Collect evidence; any incomplete scan or moving ref remains UNKNOWN."""
        stamp = self._timestamp(observed_at)
        owner, name = repository.split("/", 1)
        if owner != self.owner or not name:
            raise ValueError(f"repository must be owned by {self.owner!r}")

        repo_path = f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}"
        status, metadata = self._get(repo_path)
        metadata_ok = status == 200 and isinstance(metadata, dict)
        branch = metadata.get("default_branch") if metadata_ok else None

        before_sha = None
        if branch:
            ref_path = f"{repo_path}/git/ref/heads/{quote(branch, safe='')}"
            ref_status, ref_data = self._get(ref_path)
            if ref_status == 200:
                before_sha = ref_data.get("object", {}).get("sha")

        workflow_status = 0
        workflow_items: list[dict[str, Any]] = []
        workflow_texts: list[str] = []
        workflow_complete = False
        if before_sha and SHA_RE.fullmatch(before_sha):
            workflow_path = f"{repo_path}/contents/.github/workflows?ref={before_sha}"
            workflow_status, workflow_data = self._get(workflow_path)
            if workflow_status == 200 and isinstance(workflow_data, list):
                workflow_items = [
                    item for item in workflow_data
                    if isinstance(item, dict)
                    and str(item.get("name", "")).endswith((".yml", ".yaml"))
                    and item.get("type") == "file"
                ]
                workflow_complete = True
            elif workflow_status == 404:
                # A missing Contents directory is ambiguous by itself. A complete,
                # SHA-pinned recursive tree can prove that no workflow YAML files
                # exist. Truncated or inaccessible trees remain UNKNOWN.
                tree_status, tree_data = self._get(
                    f"{repo_path}/git/trees/{before_sha}?recursive=1"
                )
                if (
                    tree_status == 200
                    and isinstance(tree_data, dict)
                    and tree_data.get("truncated") is False
                    and isinstance(tree_data.get("tree"), list)
                ):
                    workflow_paths = [
                        item for item in tree_data["tree"]
                        if isinstance(item, dict)
                        and item.get("type") == "blob"
                        and isinstance(item.get("path"), str)
                        and item["path"].startswith(".github/workflows/")
                        and item["path"].endswith((".yml", ".yaml"))
                    ]
                    if not workflow_paths:
                        workflow_complete = True
            if workflow_complete:
                for item in workflow_items:
                    path = item.get("path")
                    if not path:
                        workflow_complete = False
                        break
                    file_status, file_data = self._get(
                        f"{repo_path}/contents/{quote(path, safe='/')}?ref={before_sha}"
                    )
                    if file_status != 200 or not isinstance(file_data, dict):
                        workflow_complete = False
                        break
                    encoded = file_data.get("content")
                    if file_data.get("encoding") != "base64" or not encoded:
                        workflow_complete = False
                        break
                    try:
                        workflow_texts.append(
                            base64.b64decode(encoded).decode("utf-8", "replace")
                        )
                    except Exception:
                        workflow_complete = False
                        break

        protection_status = 0
        protection_enabled: bool | None = None
        if branch:
            protection_status, _ = self._get(
                f"{repo_path}/branches/{quote(branch, safe='')}/protection"
            )
            if protection_status == 200:
                protection_enabled = True
            # 404 is ambiguous across GitHub permission and resource visibility
            # boundaries; do not infer "unprotected" from an unavailable response.

        ruleset_status = 0
        deletion_guard: bool | None = None
        non_fast_forward_guard: bool | None = None
        if branch:
            rulesets: list[dict[str, Any]] = []
            ruleset_status = 200
            rulesets_complete = False
            page = 1
            while True:
                page_status, page_data = self._get(
                    f"{repo_path}/rulesets?per_page=100&page={page}"
                )
                if page_status != 200 or not isinstance(page_data, list):
                    ruleset_status = page_status
                    break
                rulesets.extend(item for item in page_data if isinstance(item, dict))
                if len(page_data) < 100:
                    rulesets_complete = True
                    break
                page += 1
            if ruleset_status == 200 and rulesets_complete:
                deletion_guard = False
                non_fast_forward_guard = False
                for item in rulesets:
                    if not isinstance(item, dict) or not item.get("id"):
                        deletion_guard = None
                        non_fast_forward_guard = None
                        break
                    detail_status, detail = self._get(
                        f"{repo_path}/rulesets/{item['id']}"
                    )
                    if detail_status != 200 or not isinstance(detail, dict):
                        deletion_guard = None
                        non_fast_forward_guard = None
                        break
                    if not self._ruleset_applies(detail, branch):
                        continue
                    rule_types = {
                        rule.get("type") for rule in detail.get("rules", [])
                        if isinstance(rule, dict)
                    }
                    deletion_guard = deletion_guard or "deletion" in rule_types
                    non_fast_forward_guard = (
                        non_fast_forward_guard or "non_fast_forward" in rule_types
                    )

        after_sha = None
        if branch:
            ref_status, ref_data = self._get(
                f"{repo_path}/git/ref/heads/{quote(branch, safe='')}"
            )
            if ref_status == 200:
                after_sha = ref_data.get("object", {}).get("sha")
        stable_ref = bool(
            before_sha and after_sha and before_sha == after_sha
            and SHA_RE.fullmatch(before_sha)
        )
        commit_sha = before_sha if stable_ref else None

        def add(key: str, value: Any, source: str, complete: bool) -> Evidence:
            status_value = (
                EvidenceStatus.OBSERVED if complete else EvidenceStatus.UNKNOWN
            )
            return Evidence(
                evidence_id=f"{repository}:{key}:{commit_sha or 'unknown'}",
                subject=repository,
                key=key,
                value=value if complete else None,
                source=source,
                observed_at=stamp,
                status=status_value,
                commit_sha=commit_sha,
            )

        evidence: list[Evidence] = [
            add("default_branch", branch, repo_path, metadata_ok and bool(branch)),
            add("is_private", metadata.get("private") if metadata_ok else None,
                repo_path, metadata_ok),
            add("is_archived", metadata.get("archived") if metadata_ok else None,
                repo_path, metadata_ok),
            add("workflow_count", len(workflow_items),
                f"{repo_path}/contents/.github/workflows",
                workflow_complete and stable_ref),
        ]

        metrics = self._workflow_metrics(workflow_texts) if workflow_complete else {}
        for key in (
            "mutable_uses_count",
            "workflow_permissions_missing_count",
            "pull_request_target_count",
        ):
            evidence.append(add(
                key, metrics.get(key),
                f"{repo_path}/contents/.github/workflows",
                workflow_complete and stable_ref,
            ))

        evidence.extend([
            add("branch_protection_enabled", protection_enabled,
                f"{repo_path}/branches/{quote(branch or '', safe='')}/protection",
                protection_status == 200 and stable_ref),
            add("ruleset_deletion_guard", deletion_guard,
                f"{repo_path}/rulesets", ruleset_status == 200
                and rulesets_complete and deletion_guard is not None and stable_ref),
            add("ruleset_non_fast_forward_guard", non_fast_forward_guard,
                f"{repo_path}/rulesets", ruleset_status == 200
                and rulesets_complete and non_fast_forward_guard is not None and stable_ref),
            add("ref_stable", stable_ref, f"{repo_path}/git/ref/heads",
                bool(before_sha and after_sha)),
        ])
        return tuple(evidence)
