#!/usr/bin/env python3
"""Publish evidence-backed Governor work orders as idempotent GitHub Issues.

This module does not authorize or perform source mutations. It creates durable
tracking records only for complete scans and findings above the low-confidence
threshold. A stable marker prevents duplicate issues across repeated runs.
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from typing import Any, Callable, Iterable, Mapping


@dataclass(frozen=True)
class PublishReceipt:
    work_id: str
    status: str
    issue_number: int | None
    issue_url: str | None
    reason: str


ListIssues = Callable[[], Iterable[Mapping[str, Any]]]
CreateIssue = Callable[[str, str], Mapping[str, Any]]


def _marker(work_id: str) -> str:
    return f"<!-- genesis-governor-work-order:{work_id} -->"


def _issue_title(order: Mapping[str, Any]) -> str:
    kind = str(order.get("kind") or "REVIEW_AND_REPAIR").replace("_", " ")
    subject = str(order.get("subject") or "repository finding").strip()
    title = f"[GOVERNOR] {kind}: {subject}"
    return title[:240]


def _issue_body(order: Mapping[str, Any], repository: str, model_sha256: str) -> str:
    work_id = str(order["work_id"])
    evidence = order.get("evidence") or ()
    criteria = order.get("acceptance_criteria") or ()
    dependencies = order.get("dependencies") or ()
    preconditions = order.get("preconditions") or ()
    lines = [
        _marker(work_id),
        "## Evidence-bound work order",
        "",
        f"- Repository: `{repository}`",
        f"- Work ID: `{work_id}`",
        f"- Finding ID: `{order.get('finding_id', 'unknown')}`",
        f"- Model SHA-256: `{model_sha256}`",
        f"- Severity: **{order.get('severity', 'UNKNOWN')}**",
        f"- Confidence: **{order.get('confidence', 'UNKNOWN')}**",
        "",
        "## Finding",
        "",
        str(order.get("rationale") or "No rationale supplied."),
        "",
        "## Evidence",
        "",
    ]
    lines.extend(f"- `{item}`" for item in evidence)
    if not evidence:
        lines.append("- No evidence paths supplied.")
    lines.extend(["", "## Preconditions", ""])
    lines.extend(f"- {item}" for item in preconditions)
    if not preconditions:
        lines.append("- None supplied.")
    lines.extend(["", "## Dependencies", ""])
    lines.extend(f"- `{item}`" for item in dependencies)
    if not dependencies:
        lines.append("- None declared.")
    lines.extend(["", "## Acceptance criteria", ""])
    lines.extend(f"- [ ] {item}" for item in criteria)
    if not criteria:
        lines.append("- [ ] Independently reproduce the finding and define verifiable acceptance criteria.")
    lines.extend([
        "",
        "## Verification and rollback",
        "",
        f"- Verifier: {order.get('verifier') or 'Project-specific independent verification required.'}",
        f"- Rollback: {order.get('rollback') or 'Revert only against the exact post-change SHA.'}",
        "",
        "This issue records work; it does not authorize a default-branch mutation. "
        "Implementation must use an isolated branch and independently verified pull request.",
        "",
    ])
    return "\n".join(lines)


def publish_work_orders(
    orders: Iterable[Any],
    *,
    repository: str,
    model_sha256: str,
    scan_status: str,
    list_issues: ListIssues,
    create_issue: CreateIssue,
) -> tuple[PublishReceipt, ...]:
    """Publish eligible work orders once; retain blocked/unknown states explicitly."""
    if not repository or "/" not in repository:
        raise ValueError("repository must be owner/name")
    if len(model_sha256) != 64 or any(c not in "0123456789abcdef" for c in model_sha256):
        raise ValueError("model_sha256 must be a lowercase SHA-256 hex digest")

    existing = tuple(list_issues())
    existing_markers = {
        str(issue.get("body") or "").split(_marker_prefix(), 1)[1].split("-->", 1)[0]
        for issue in existing
        if _marker_prefix() in str(issue.get("body") or "")
        and "-->" in str(issue.get("body") or "").split(_marker_prefix(), 1)[1]
    }

    receipts: list[PublishReceipt] = []
    for raw in orders:
        order = asdict(raw) if hasattr(raw, "__dataclass_fields__") else dict(raw)
        work_id = str(order.get("work_id") or "")
        if not work_id:
            receipts.append(PublishReceipt("", "BLOCKED", None, None, "missing work_id"))
            continue
        marker = _marker(work_id)
        if scan_status != "COMPLETE":
            receipts.append(PublishReceipt(
                work_id, "BLOCKED", None, None,
                "repository scan is incomplete; no issue was published",
            ))
            continue
        if order.get("status") != "READY_FOR_TRIAGE":
            receipts.append(PublishReceipt(
                work_id, "BLOCKED", None, None,
                "work order is not READY_FOR_TRIAGE",
            ))
            continue
        if order.get("confidence") not in {"HIGH", "MEDIUM"}:
            receipts.append(PublishReceipt(
                work_id, "BLOCKED", None, None,
                "finding confidence is insufficient for publication",
            ))
            continue
        if work_id in existing_markers:
            match = next(
                issue for issue in existing
                if marker in str(issue.get("body") or "")
            )
            receipts.append(PublishReceipt(
                work_id, "EXISTS", match.get("number"), match.get("html_url"),
                "stable work-order marker already exists",
            ))
            continue
        body = _issue_body(order, repository, model_sha256)
        created = create_issue(_issue_title(order), body)
        number = created.get("number")
        url = created.get("html_url") or created.get("url")
        if not isinstance(number, int) or not url:
            receipts.append(PublishReceipt(
                work_id, "UNKNOWN", None, None,
                "GitHub response did not contain a verifiable issue number and URL",
            ))
            continue
        existing_markers.add(work_id)
        receipts.append(PublishReceipt(
            work_id, "CREATED", number, str(url),
            "GitHub issue created with stable idempotency marker",
        ))
    return tuple(receipts)


def _marker_prefix() -> str:
    return "<!-- genesis-governor-work-order:"


__all__ = ["PublishReceipt", "publish_work_orders"]
