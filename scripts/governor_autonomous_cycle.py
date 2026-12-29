#!/usr/bin/env python3
"""Run a bounded understand -> plan -> produce -> re-understand cycle.

Only repairs with sufficient local evidence are automated. Unresolved findings
remain visible; an empty safe-work queue is never reported as a clean repository.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from scripts.governor_repository_understanding import (
    RepositoryModel,
    model_as_dict,
    understand_repository,
)
from scripts.governor_work_producer import (
    WorkOrder,
    _readme_from_evidence,
    run_production,
)


@dataclass(frozen=True)
class CycleResult:
    status: str
    cycles: int
    initial_model_sha256: str
    final_model_sha256: str
    repaired_work_ids: tuple[str, ...]
    receipts: tuple[dict[str, Any], ...]
    remaining_findings: tuple[dict[str, Any], ...]
    limitations: tuple[str, ...]


def _safe_readme_order(root: Path, model: RepositoryModel) -> WorkOrder | None:
    """Create one deterministic README order only from valid project metadata."""
    if model.scan_status != "COMPLETE":
        return None
    if not any(item.kind == "documentation_entrypoint_missing" for item in model.findings):
        return None

    metadata_path = root / "pyproject.toml"
    if not metadata_path.is_file():
        return None
    try:
        document = tomllib.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return None
    project = document.get("project")
    if not isinstance(project, dict) or not isinstance(project.get("name"), str):
        return None

    content = _readme_from_evidence(root, project)
    payload_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    work_id = hashlib.sha256(
        f"create-readme\0{model.model_sha256}\0{payload_hash}".encode("utf-8")
    ).hexdigest()[:20]
    return WorkOrder(
        work_id=work_id,
        subject=str(root),
        kind="create_file",
        path="README.md",
        content=content,
        rationale=(
            "Root README is absent and pyproject.toml contains a valid project name. "
            "The generated entrypoint is limited to repository facts."
        ),
        priority=20,
    )


def run_autonomous_cycle(
    root: Path,
    ledger_path: Path,
    *,
    max_cycles: int = 10,
) -> CycleResult:
    root = root.resolve()
    if max_cycles < 1:
        raise ValueError("max_cycles must be at least 1")

    initial = understand_repository(root)
    current = initial
    all_receipts: list[dict[str, Any]] = []
    repaired: list[str] = []
    limitations = [
        "Automatic repair is intentionally limited to a factual root README.",
        "Missing tests, licensing decisions, dynamic execution, and semantic defects require deeper project-specific reasoning.",
        "A complete structural scan does not prove runtime correctness or semantic completeness.",
    ]

    if current.scan_status != "COMPLETE":
        return CycleResult(
            "BLOCKED_INCOMPLETE_UNDERSTANDING", 0, initial.model_sha256,
            current.model_sha256, (), (), tuple(asdict(x) for x in current.findings),
            tuple(limitations),
        )

    cycles = 0
    while cycles < max_cycles:
        order = _safe_readme_order(root, current)
        if order is None:
            break

        cycles += 1
        receipts = run_production(root, [order], ledger_path)
        all_receipts.extend(asdict(item) for item in receipts)
        if not receipts or receipts[0].status != "VERIFIED":
            return CycleResult(
                "PRODUCTION_BLOCKED_OR_FAILED", cycles, initial.model_sha256,
                current.model_sha256, tuple(repaired), tuple(all_receipts),
                tuple(asdict(x) for x in current.findings), tuple(limitations),
            )

        repaired.append(order.work_id)
        current = understand_repository(root)
        if current.scan_status != "COMPLETE":
            return CycleResult(
                "BLOCKED_INCOMPLETE_RESCAN", cycles, initial.model_sha256,
                current.model_sha256, tuple(repaired), tuple(all_receipts),
                tuple(asdict(x) for x in current.findings), tuple(limitations),
            )

    if _safe_readme_order(root, current) is not None:
        status = "CYCLE_LIMIT_REACHED"
    elif repaired:
        status = "SAFE_WORK_COMPLETED_WITH_REMAINING_FINDINGS"
    else:
        status = "NO_SAFE_AUTOMATIC_WORK"

    return CycleResult(
        status, cycles, initial.model_sha256, current.model_sha256,
        tuple(repaired), tuple(all_receipts),
        tuple(asdict(x) for x in current.findings), tuple(limitations),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--ledger", type=Path, default=Path("artifacts/governor/work-receipts.jsonl"))
    parser.add_argument("--max-cycles", type=int, default=10)
    args = parser.parse_args()

    result = run_autonomous_cycle(args.workspace, args.ledger, max_cycles=args.max_cycles)
    print(json.dumps(asdict(result), indent=2, sort_keys=True))
    return 0 if result.status in {
        "SAFE_WORK_COMPLETED_WITH_REMAINING_FINDINGS",
        "NO_SAFE_AUTOMATIC_WORK",
    } else 2


if __name__ == "__main__":
    raise SystemExit(main())
