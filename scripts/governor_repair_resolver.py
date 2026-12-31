#!/usr/bin/env python3
"""Resolve a reviewed repair proposal into a SHA-bound replace_file WorkOrder.

This module does not invent patches. It validates an explicit proposal against
the exact repository model and evidence revision before allowing the narrow
GitHub PR executor contract to receive it.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from scripts.governor_work_planner import PlannedWorkOrder
from scripts.governor_repository_understanding import understand_repository
from scripts.governor_work_producer import WorkOrder


@dataclass(frozen=True)
class RepairProposal:
    finding_id: str
    model_sha256: str
    target_path: str
    replacement_content: str
    rationale: str
    test_paths: tuple[str, ...]


@dataclass(frozen=True)
class RepairResolution:
    status: str
    work_order: WorkOrder | None
    reason: str


def _safe_file(root: Path, relative: str) -> Path | None:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        return None
    pure = PurePosixPath(relative)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        return None
    candidate = root.joinpath(*pure.parts)
    current = root
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            return None
    try:
        candidate.resolve(strict=True).relative_to(root)
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def resolve_repair(order: PlannedWorkOrder, proposal: RepairProposal,
                   repository_root: Path) -> RepairResolution:
    """Validate an explicit patch proposal; return UNKNOWN/BLOCKED without writes."""
    if order.status != "READY_FOR_TRIAGE":
        return RepairResolution("BLOCKED", None, "planned work order is not READY_FOR_TRIAGE")
    if order.confidence not in {"HIGH", "MEDIUM"}:
        return RepairResolution("BLOCKED", None, "finding confidence is insufficient")
    if proposal.finding_id != order.finding_id:
        return RepairResolution("BLOCKED", None, "proposal finding_id does not match planned finding")
    if proposal.model_sha256 != order_model_sha(order):
        return RepairResolution("BLOCKED", None, "proposal model SHA does not match planned precondition")
    if not proposal.rationale.strip() or not proposal.replacement_content:
        return RepairResolution("BLOCKED", None, "explicit rationale and replacement content are required")
    if not proposal.test_paths:
        return RepairResolution("BLOCKED", None, "at least one existing regression test path is required")

    root = repository_root.resolve()
    model = understand_repository(root)
    if model.scan_status != "COMPLETE" or model.model_sha256 != proposal.model_sha256:
        return RepairResolution("UNKNOWN", None, "repository changed or current scan is incomplete")

    target = _safe_file(root, proposal.target_path)
    if target is None or proposal.target_path not in order.evidence:
        return RepairResolution("BLOCKED", None, "target must be an existing, non-symlink evidence file")
    for evidence_path in order.evidence:
        if _safe_file(root, evidence_path) is None:
            return RepairResolution("UNKNOWN", None, f"evidence path is missing or unsafe: {evidence_path}")
    for test_path in proposal.test_paths:
        if _safe_file(root, test_path) is None:
            return RepairResolution("BLOCKED", None, f"regression test path is missing or unsafe: {test_path}")
    if proposal.target_path in proposal.test_paths:
        return RepairResolution("BLOCKED", None, "target file cannot be its own regression test")

    expected_sha256 = hashlib.sha256(target.read_bytes()).hexdigest()
    work_order = WorkOrder(
        work_id=order.work_id,
        subject=order.subject,
        kind="replace_file",
        path=proposal.target_path,
        content=proposal.replacement_content,
        rationale=proposal.rationale,
        expected_sha256=expected_sha256,
        priority=20 if order.severity == "HIGH" else 50,
        verify_command=(),
    )
    return RepairResolution("READY_FOR_EXECUTION", work_order,
                            "proposal is bound to the current complete model, evidence, and target SHA")


def order_model_sha(order: PlannedWorkOrder) -> str:
    prefix = "repository_model_sha256="
    for condition in order.preconditions:
        if condition.startswith(prefix):
            return condition[len(prefix):]
    return ""
