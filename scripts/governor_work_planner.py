#!/usr/bin/env python3
"""Turn structural findings into deterministic, evidence-bound review work orders.

Planning is not authorization to mutate source. Every order carries evidence,
preconditions, a verifier, rollback guidance, and acceptance criteria. Unknown
or incomplete scans remain blocked and are never silently promoted to repair.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from scripts.governor_repository_understanding import understand_repository


@dataclass(frozen=True)
class PlannedWorkOrder:
    work_id: str
    finding_id: str
    kind: str
    status: str
    subject: str
    severity: str
    confidence: str
    evidence: tuple[str, ...]
    rationale: str
    dependencies: tuple[str, ...]
    preconditions: tuple[str, ...]
    verifier: str
    rollback: str
    acceptance_criteria: tuple[str, ...]


def _acceptance(kind: str) -> tuple[str, ...]:
    criteria = {
        "documentation_entrypoint_missing": (
            "Documented project purpose and usage are supported by repository evidence.",
            "README links resolve and instructions are exercised where executable.",
            "No existing documentation is overwritten.",
        ),
        "test_files_not_observed": (
            "Behavior-critical public interfaces have executable tests.",
            "Tests fail when the targeted behavior is deliberately broken.",
            "The complete configured test suite passes.",
        ),
        "license_file_not_observed": (
            "The intended license is established from authoritative project evidence.",
            "No license text is invented or added without verified terms.",
            "Repository metadata and license documentation agree.",
        ),
        "python_source_unparseable": (
            "All affected Python files parse successfully.",
            "Relevant tests and static checks pass.",
            "The original failure is reproduced before and absent after the change.",
        ),
        "source_language_analysis_unsupported": (
            "A language-specific analyzer covers every affected source file.",
            "Analyzer completeness and failure behavior have tests.",
            "No unsupported source is represented as fully analyzed.",
        ),
        "project_metadata_unreadable": (
            "Project metadata parses under the supported parser.",
            "Required metadata fields are validated against packaging conventions.",
            "Repository understanding rerun reports no metadata parsing error.",
        ),
        "dynamic_code_execution": (
            "Every observed dynamic execution site has a documented threat model.",
            "Inputs are constrained or the behavior is removed with compatibility tests.",
            "Security tests cover the chosen control.",
        ),
        "unfinished_work_marker": (
            "The marker is resolved or retained with an explicit linked work item.",
            "The surrounding behavior is tested.",
            "No marker is deleted merely to silence the scanner.",
        ),
        "module_without_matching_test_name": (
            "Behavioral coverage for the module is reviewed.",
            "Relevant uncovered behavior receives focused tests or a documented rationale.",
            "The full configured test suite passes.",
        ),
        "python_project_metadata_missing": (
            "Distributable-project intent is established from evidence.",
            "Packaging metadata is added only when that intent is verified.",
            "Build/install checks pass if packaging is introduced.",
        ),
    }
    return criteria.get(kind, (
        "The finding is independently reproduced or explicitly reclassified with evidence.",
        "A minimal change addresses the verified cause without weakening checks.",
        "Relevant regression tests pass and the repository is rescanned.",
    ))


def plan_findings(findings: tuple[Any, ...] | list[Any], *, scan_status: str,
                  model_sha256: str) -> tuple[PlannedWorkOrder, ...]:
    """Create stable plans; no order is directly executable."""
    output = []
    for finding in sorted(findings, key=lambda item: item.finding_id):
        payload = {
            "finding_id": finding.finding_id,
            "model_sha256": model_sha256,
            "kind": finding.kind,
            "evidence": list(finding.evidence),
        }
        work_id = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:20]
        blocked = scan_status != "COMPLETE" or finding.confidence == "LOW"
        preconditions = [
            f"repository_model_sha256={model_sha256}",
            "finding evidence paths still exist and match the scanned revision",
            "change is made on an isolated branch from a recorded base SHA",
        ]
        if scan_status != "COMPLETE":
            preconditions.append("complete repository scan required before implementation")
        output.append(PlannedWorkOrder(
            work_id=work_id,
            finding_id=finding.finding_id,
            kind="REVIEW_AND_REPAIR",
            status="BLOCKED_INCOMPLETE_OR_LOW_CONFIDENCE" if blocked else "READY_FOR_TRIAGE",
            subject=finding.subject,
            severity=finding.severity,
            confidence=finding.confidence,
            evidence=tuple(finding.evidence),
            rationale=finding.detail,
            dependencies=(),
            preconditions=tuple(preconditions),
            verifier="Rerun repository understanding; execute the project-specific regression and full configured verification suite.",
            rollback="Revert the isolated PR commit only if its post-change SHA still matches; never overwrite concurrent changes.",
            acceptance_criteria=_acceptance(finding.kind),
        ))
    return tuple(output)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", nargs="?", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    model = understand_repository(args.repository)
    orders = plan_findings(model.findings, scan_status=model.scan_status,
                           model_sha256=model.model_sha256)
    result = {
        "repository": model.root,
        "scan_status": model.scan_status,
        "model_sha256": model.model_sha256,
        "planned_work_count": len(orders),
        "ready_for_triage": sum(x.status == "READY_FOR_TRIAGE" for x in orders),
        "blocked": sum(x.status != "READY_FOR_TRIAGE" for x in orders),
        "work_orders": [asdict(x) for x in orders],
    }
    rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0 if model.scan_status == "COMPLETE" else 2


if __name__ == "__main__":
    raise SystemExit(main())
