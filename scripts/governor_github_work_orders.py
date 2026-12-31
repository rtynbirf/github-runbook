#!/usr/bin/env python3
"""Publish evidence-backed Governor work orders as idempotent GitHub Issues."""
from __future__ import annotations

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
_MARKER_PREFIX = "<!-- genesis-governor-work-order:"


def _marker(work_id: str) -> str:
    return f"{_MARKER_PREFIX}{work_id} -->"


def _issue_title(order: Mapping[str, Any]) -> str:
    kind = str(order.get("kind") or "REVIEW_AND_REPAIR").replace("_", " ")
    subject = str(order.get("subject") or "repository finding").strip()
    return f"[GOVERNOR] {kind}: {subject}"[:240]


def _issue_body(order: Mapping[str, Any], repository: str, model_sha256: str) -> str:
    work_id = str(order["work_id"])
    lines = [
        _marker(work_id), "## Evidence-bound work order", "",
        f"- Repository: `{repository}`",
        f"- Work ID: `{work_id}`",
        f"- Finding ID: `{order.get('finding_id', 'unknown')}`",
        f"- Model SHA-256: `{model_sha256}`",
        f"- Severity: **{order.get('severity', 'UNKNOWN')}**",
        f"- Confidence: **{order.get('confidence', 'UNKNOWN')}**", "",
        "## Finding", "", str(order.get("rationale") or "No rationale supplied."),
        "", "## Evidence", "",
    ]
    evidence = order.get("evidence") or ()
    lines.extend(f"- `{item}`" for item in evidence)
    if not evidence:
        lines.append("- No evidence paths supplied.")
    lines.extend(["", "## Preconditions", ""])
    preconditions = order.get("preconditions") or ()
    lines.extend(f"- {item}" for item in preconditions)
    if not preconditions:
        lines.append("- None supplied.")
    lines.extend(["", "## Dependencies", ""])
    dependencies = order.get("dependencies") or ()
    lines.extend(f"- `{item}`" for item in dependencies)
    if not dependencies:
        lines.append("- None declared.")
    lines.extend(["", "## Acceptance criteria", ""])
    criteria = order.get("acceptance_criteria") or ()
    lines.extend(f"- [ ] {item}" for item in criteria)
    if not criteria:
        lines.append("- [ ] Independently reproduce the finding and define verifiable acceptance criteria.")
    lines.extend([
        "", "## Verification and rollback", "",
        f"- Verifier: {order.get('verifier') or 'Project-specific independent verification required.'}",
        f"- Rollback: {order.get('rollback') or 'Revert only against the exact post-change SHA.'}", "",
        "This issue records work; it does not authorize a default-branch mutation. "
        "Implementation must use an isolated branch and independently verified pull request.", "",
    ])
    return "\n".join(lines)


def publish_work_orders(
    orders: Iterable[Any], *, repository: str, model_sha256: str,
    scan_status: str, list_issues: ListIssues, create_issue: CreateIssue,
) -> tuple[PublishReceipt, ...]:
    """Publish eligible work orders once; incomplete and low-confidence work is blocked."""
    if not repository or "/" not in repository:
        raise ValueError("repository must be owner/name")
    if len(model_sha256) != 64 or any(c not in "0123456789abcdef" for c in model_sha256):
        raise ValueError("model_sha256 must be a lowercase SHA-256 hex digest")

    existing = tuple(list_issues())
    existing_by_id: dict[str, Mapping[str, Any]] = {}
    for issue in existing:
        body = str(issue.get("body") or "")
        if _MARKER_PREFIX not in body or "-->" not in body.split(_MARKER_PREFIX, 1)[1]:
            continue
        work_id = body.split(_MARKER_PREFIX, 1)[1].split("-->", 1)[0].strip()
        if work_id:
            existing_by_id.setdefault(work_id, issue)

    receipts: list[PublishReceipt] = []
    for raw in orders:
        order = asdict(raw) if hasattr(raw, "__dataclass_fields__") else dict(raw)
        work_id = str(order.get("work_id") or "")
        if not work_id:
            receipts.append(PublishReceipt("", "BLOCKED", None, None, "missing work_id"))
            continue
        if scan_status != "COMPLETE":
            receipts.append(PublishReceipt(work_id, "BLOCKED", None, None,
                "repository scan is incomplete; no issue was published"))
            continue
        if order.get("status") != "READY_FOR_TRIAGE":
            receipts.append(PublishReceipt(work_id, "BLOCKED", None, None,
                "work order is not READY_FOR_TRIAGE"))
            continue
        if order.get("confidence") not in {"HIGH", "MEDIUM"}:
            receipts.append(PublishReceipt(work_id, "BLOCKED", None, None,
                "finding confidence is insufficient for publication"))
            continue
        if work_id in existing_by_id:
            match = existing_by_id[work_id]
            receipts.append(PublishReceipt(work_id, "EXISTS", match.get("number"),
                match.get("html_url") or match.get("url"),
                "stable work-order marker already exists"))
            continue
        created = create_issue(_issue_title(order), _issue_body(order, repository, model_sha256))
        number = created.get("number")
        url = created.get("html_url") or created.get("url")
        if not isinstance(number, int) or not url:
            receipts.append(PublishReceipt(work_id, "UNKNOWN", None, None,
                "GitHub response did not contain a verifiable issue number and URL"))
            continue
        existing_by_id[work_id] = created
        receipts.append(PublishReceipt(work_id, "CREATED", number, str(url),
            "GitHub issue created with stable idempotency marker"))
    return tuple(receipts)


__all__ = ["PublishReceipt", "publish_work_orders"]
