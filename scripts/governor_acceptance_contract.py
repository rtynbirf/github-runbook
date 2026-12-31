#!/usr/bin/env python3
"""Execute a bounded regression-test contract and bind its receipt to repository state.

Only pytest and unittest are supported. Commands are argv-only (never shell),
test paths are confined to the checkout, and the repository model is rechecked
after execution so a passing test run cannot conceal test-time source mutation.
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from scripts.governor_repository_understanding import understand_repository
from scripts.governor_work_planner import PlannedWorkOrder


@dataclass(frozen=True)
class AcceptanceContract:
    work_id: str
    finding_id: str
    model_sha256: str
    test_paths: tuple[str, ...]
    framework: Literal["pytest", "unittest"]
    acceptance_criteria: tuple[str, ...]


@dataclass(frozen=True)
class VerificationReceipt:
    status: Literal["PASS", "FAIL", "UNKNOWN", "BLOCKED"]
    work_id: str
    finding_id: str
    model_sha256_before: str
    model_sha256_after: str | None
    command: tuple[str, ...]
    exit_code: int | None
    output_sha256: str | None
    reason: str


def _safe_test_path(root: Path, relative: str) -> Path | None:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        return None
    item = PurePosixPath(relative)
    if item.is_absolute() or any(part in {"", ".", ".."} for part in item.parts):
        return None
    candidate = root.joinpath(*item.parts)
    cursor = root
    for part in item.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            return None
    try:
        candidate.resolve(strict=True).relative_to(root)
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def build_acceptance_contract(order: PlannedWorkOrder, *, model_sha256: str,
                              test_paths: tuple[str, ...],
                              framework: str = "pytest") -> AcceptanceContract:
    if order.status != "READY_FOR_TRIAGE":
        raise ValueError("blocked planned work cannot receive an executable contract")
    if order.confidence not in {"HIGH", "MEDIUM"}:
        raise ValueError("low-confidence findings cannot receive an executable contract")
    if framework not in {"pytest", "unittest"}:
        raise ValueError("unsupported test framework")
    if not test_paths or len(set(test_paths)) != len(test_paths):
        raise ValueError("test paths must be non-empty and unique")
    expected = next((p.split("=", 1)[1] for p in order.preconditions
                     if p.startswith("repository_model_sha256=")), None)
    if not expected or expected != model_sha256:
        raise ValueError("contract model SHA does not match planned precondition")
    return AcceptanceContract(
        work_id=order.work_id, finding_id=order.finding_id,
        model_sha256=model_sha256, test_paths=tuple(test_paths),
        framework=framework, acceptance_criteria=tuple(order.acceptance_criteria),
    )


def execute_acceptance_contract(contract: AcceptanceContract, repository_root: Path,
                                *, timeout_seconds: int = 300) -> VerificationReceipt:
    root = repository_root.resolve()
    if contract.framework not in {"pytest", "unittest"}:
        return VerificationReceipt("BLOCKED", contract.work_id, contract.finding_id,
            contract.model_sha256, None, (), None, None,
            "unsupported test framework in executable contract")
    if (not contract.test_paths or len(set(contract.test_paths)) != len(contract.test_paths)
            or not contract.acceptance_criteria or timeout_seconds < 1):
        return VerificationReceipt("BLOCKED", contract.work_id, contract.finding_id,
            contract.model_sha256, None, (), None, None,
            "contract paths, acceptance criteria, or timeout are invalid")
    before = understand_repository(root)
    if before.scan_status != "COMPLETE" or before.model_sha256 != contract.model_sha256:
        return VerificationReceipt("UNKNOWN", contract.work_id, contract.finding_id,
            contract.model_sha256, before.model_sha256, (), None, None,
            "repository model is stale or scan is incomplete")
    paths = [_safe_test_path(root, path) for path in contract.test_paths]
    if any(path is None for path in paths):
        return VerificationReceipt("BLOCKED", contract.work_id, contract.finding_id,
            before.model_sha256, None, (), None, None,
            "one or more test paths are missing, unsafe, or symlinks")
    if contract.framework == "pytest":
        command = (sys.executable, "-m", "pytest", "-q", *contract.test_paths)
    else:
        modules = tuple(".".join(PurePosixPath(p).with_suffix("").parts)
                        for p in contract.test_paths)
        command = (sys.executable, "-m", "unittest", *modules)
    try:
        run = subprocess.run(command, cwd=root, capture_output=True, text=True,
                             timeout=timeout_seconds, check=False, shell=False)
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        output = stdout + stderr
        return VerificationReceipt("UNKNOWN", contract.work_id, contract.finding_id,
            before.model_sha256, None, command, None,
            hashlib.sha256(output.encode()).hexdigest(), "test execution timed out")
    output = run.stdout + run.stderr
    after = understand_repository(root)
    output_sha = hashlib.sha256(output.encode()).hexdigest()
    if after.scan_status != "COMPLETE":
        status, reason = "UNKNOWN", "post-test repository scan is incomplete"
    elif after.model_sha256 != before.model_sha256:
        status, reason = "UNKNOWN", "repository changed during test execution"
    elif run.returncode != 0:
        status, reason = "FAIL", "regression test command returned non-zero"
    else:
        status, reason = "PASS", ("declared regression tests executed; repository model unchanged; "
                                  "free-text acceptance criteria are recorded, not semantically evaluated")
    return VerificationReceipt(status, contract.work_id, contract.finding_id,
        before.model_sha256, after.model_sha256, command, run.returncode,
        output_sha, reason)
