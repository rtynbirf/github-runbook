#!/usr/bin/env python3
"""GENESIS Governor: discover bounded repository work and execute verified repairs.

The discovery policy is deliberately conservative: it proposes only a missing
README for a Python project with trustworthy project metadata. It never guesses
project purpose, overwrites files, or treats an incomplete scan as a clean state.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import tomllib
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any


class ProductionError(RuntimeError):
    pass


@dataclass(frozen=True)
class WorkOrder:
    work_id: str
    subject: str
    kind: str
    path: str
    content: str
    rationale: str
    expected_sha256: str | None = None
    priority: int = 100
    verify_command: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkReceipt:
    work_id: str
    status: str
    path: str
    before_sha256: str | None
    after_sha256: str | None
    verification: str
    reason: str


@dataclass(frozen=True)
class DiscoveryResult:
    status: str
    findings: tuple[dict[str, Any], ...]
    work_orders: tuple[WorkOrder, ...]
    scanned_files: int
    errors: tuple[str, ...]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_target(root: Path, relative: str) -> Path:
    pure = PurePosixPath(relative)
    if pure.is_absolute() or not pure.parts or any(p in ("", ".", "..") for p in pure.parts):
        raise ProductionError(f"unsafe repository path: {relative!r}")
    target = root.joinpath(*pure.parts)
    resolved_root = root.resolve()
    parent = target.parent.resolve()
    if parent != resolved_root and resolved_root not in parent.parents:
        raise ProductionError(f"path escapes workspace: {relative!r}")
    if target.is_symlink():
        raise ProductionError(f"refusing symlink target: {relative!r}")
    return target


def _read_project_metadata(root: Path) -> dict[str, Any]:
    path = root / "pyproject.toml"
    if not path.is_file():
        return {}
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    return data.get("project", {}) if isinstance(data, dict) else {}


def _readme_from_evidence(root: Path, metadata: dict[str, Any]) -> str:
    name = str(metadata.get("name") or root.name)
    description = str(metadata.get("description") or "").strip()
    modules = sorted(
        p.stem for p in root.glob("*.py")
        if p.is_file() and p.name not in {"setup.py", "conftest.py"}
    )
    packages = sorted(
        p.name for p in root.iterdir()
        if p.is_dir() and (p / "__init__.py").is_file()
    )
    lines = [f"# {name}", ""]
    if description:
        lines.extend([description, ""])
    lines.extend([
        "## Project contents", "",
        "This README was bootstrapped by GENESIS Governor from repository facts.",
        "It intentionally does not infer usage, guarantees, or project purpose.",
        "",
    ])
    if modules:
        lines.extend(["### Python modules", ""])
        lines.extend(f"- `{module}.py`" for module in modules)
        lines.append("")
    if packages:
        lines.extend(["### Python packages", ""])
        lines.extend(f"- `{package}/`" for package in packages)
        lines.append("")
    lines.extend([
        "## Development", "",
        "Project metadata is defined in `pyproject.toml`.",
        "Run the project's configured test and quality commands before relying on changes.",
        "",
        "## Documentation status", "",
        "This initial README is a factual scaffold. Add verified installation, usage,",
        "architecture, and contribution instructions as those contracts are established.",
        "",
    ])
    return "\n".join(lines)


def discover_work(root: Path) -> DiscoveryResult:
    root = root.resolve()
    errors: list[str] = []
    findings: list[dict[str, Any]] = []
    orders: list[WorkOrder] = []
    try:
        # Force traversal now so unreadable paths cannot be mistaken for absence.
        scanned = list(root.rglob("*"))
        unreadable = [str(p.relative_to(root)) for p in scanned if p.is_symlink()]
        if unreadable:
            findings.append({"kind": "symlinks_observed", "paths": unreadable[:100]})
        files = [p for p in scanned if p.is_file() and not p.is_symlink()]
        if (root / "README.md").exists():
            findings.append({"kind": "readme_present", "status": "OBSERVED"})
        else:
            metadata = _read_project_metadata(root)
            if metadata:
                content = _readme_from_evidence(root, metadata)
                work_id = hashlib.sha256(
                    ("create_readme\0" + str(root) + "\0" + digest(content.encode())).encode()
                ).hexdigest()[:16]
                orders.append(WorkOrder(
                    work_id=work_id, subject=str(root), kind="create_file",
                    path="README.md", content=content,
                    rationale="README.md is absent; pyproject.toml supplies project metadata. "
                              "Generated scaffold contains only observed facts.",
                    priority=20,
                ))
                findings.append({"kind": "missing_readme", "status": "ACTIONABLE",
                                 "evidence": "pyproject.toml", "proposed_work_id": work_id})
            else:
                findings.append({"kind": "missing_readme", "status": "UNKNOWN",
                                 "reason": "No pyproject.toml metadata; purpose cannot be inferred."})
        return DiscoveryResult("COMPLETE", tuple(findings), tuple(orders), len(files), tuple(errors))
    except (OSError, PermissionError, ValueError, tomllib.TOMLDecodeError) as exc:
        errors.append(str(exc))
        return DiscoveryResult("INCOMPLETE", tuple(findings), tuple(orders), 0, tuple(errors))


def load_orders(path: Path) -> list[WorkOrder]:
    orders: list[WorkOrder] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            orders.append(WorkOrder(
                work_id=row["work_id"], subject=row["subject"], kind=row["kind"],
                path=row["path"], content=row["content"], rationale=row["rationale"],
                expected_sha256=row.get("expected_sha256"),
                priority=int(row.get("priority", 100)),
                verify_command=tuple(row.get("verify_command", ())),
            ))
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ProductionError(f"invalid work order at line {line_number}: {exc}") from exc
    ids = [order.work_id for order in orders]
    if len(ids) != len(set(ids)):
        raise ProductionError("work_id values must be unique within a run")
    return sorted(orders, key=lambda order: (order.priority, order.work_id))


def execute_order(root: Path, order: WorkOrder, *, allow_commands: frozenset[tuple[str, ...]] = frozenset()) -> WorkReceipt:
    if order.kind not in {"create_file", "replace_file"}:
        raise ProductionError(f"unsupported production action: {order.kind}")
    target = safe_target(root, order.path)
    # Reject an unapproved verifier before any filesystem mutation. A BLOCKED
    # receipt must never describe a change that was already applied.
    if order.verify_command and order.verify_command not in allow_commands:
        before = digest(target.read_bytes()) if target.is_file() else None
        return WorkReceipt(order.work_id, "BLOCKED", order.path, before, None,
                           "NOT_RUN", "verification command is not allowlisted")
    order_original_bytes = target.read_bytes() if target.is_file() else None
    before = digest(order_original_bytes) if order_original_bytes is not None else None
    if order.kind == "create_file":
        if target.exists():
            return WorkReceipt(order.work_id, "BLOCKED", order.path, before, None,
                               "NOT_RUN", "target already exists; refusing overwrite")
    else:
        if not target.is_file() or not order.expected_sha256 or before != order.expected_sha256:
            return WorkReceipt(order.work_id, "BLOCKED", order.path, before, None,
                               "NOT_RUN", "replacement target missing or precondition SHA mismatch")
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = order.content.encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix=".governor-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    after = digest(target.read_bytes())
    if after != digest(payload):
        return WorkReceipt(order.work_id, "FAILED", order.path, before, after,
                           "FAIL", "post-write bytes differ from requested content")
    if order.verify_command:
        try:
            completed = subprocess.run(list(order.verify_command), cwd=root, text=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       timeout=300, check=False)
            verification_failed = completed.returncode != 0
            verification_detail = completed.stdout[-4000:]
        except subprocess.SubprocessError as exc:
            verification_failed = True
            verification_detail = f"{type(exc).__name__}: {exc}"
        if verification_failed:
            # Roll back only while the target still contains exactly our payload.
            # Never overwrite a concurrent change made by another process.
            try:
                if target.is_file() and digest(target.read_bytes()) == digest(payload):
                    if before is None:
                        target.unlink()
                    else:
                        original = order_original_bytes
                        fd, temporary = tempfile.mkstemp(prefix=".governor-rollback-", dir=str(target.parent))
                        try:
                            with os.fdopen(fd, "wb") as stream:
                                stream.write(original)
                                stream.flush()
                                os.fsync(stream.fileno())
                            os.replace(temporary, target)
                        finally:
                            if os.path.exists(temporary):
                                os.unlink(temporary)
                else:
                    verification_detail += "; rollback skipped: target changed concurrently"
            except OSError as exc:
                verification_detail += f"; rollback failed: {type(exc).__name__}: {exc}"
            return WorkReceipt(order.work_id, "FAILED", order.path, before, after,
                               "FAIL", verification_detail)
    return WorkReceipt(order.work_id, "VERIFIED", order.path, before, after,
                       "PASS", "content read-back and SHA-256 verification passed")


def run_production(root: Path, orders: list[WorkOrder] | Path, ledger_path: Path,
                   *, allow_commands: frozenset[tuple[str, ...]] = frozenset()) -> list[WorkReceipt]:
    root = root.resolve()
    # Accept a JSONL work-order file as well as an already parsed collection.
    # Both entry points pass through the same schema and duplicate-ID checks.
    if isinstance(orders, Path):
        orders = load_orders(orders)
    receipts: list[WorkReceipt] = []
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    for order in sorted(orders, key=lambda item: (item.priority, item.work_id)):
        try:
            receipt = execute_order(root, order, allow_commands=allow_commands)
        except (ProductionError, OSError, subprocess.SubprocessError) as exc:
            receipt = WorkReceipt(order.work_id, "BLOCKED", order.path, None, None, "NOT_RUN", str(exc))
        receipts.append(receipt)
        row = asdict(receipt)
        row["recorded_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with ledger_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    return receipts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--orders", type=Path, help="Optional externally supplied JSONL orders")
    parser.add_argument("--discover", action="store_true", help="Derive work from repository facts")
    parser.add_argument("--apply", action="store_true", help="Apply discovered work in this workspace")
    parser.add_argument("--ledger", type=Path, default=Path("artifacts/governor/work-receipts.jsonl"))
    args = parser.parse_args()
    if args.discover:
        result = discover_work(args.workspace)
        print(json.dumps({"discovery_status": result.status, "findings": result.findings,
                          "scanned_files": result.scanned_files, "errors": result.errors,
                          "proposed_work": [asdict(x) for x in result.work_orders]}, indent=2))
        if result.status != "COMPLETE":
            return 3
        if not args.apply:
            return 0
        receipts = run_production(args.workspace, list(result.work_orders), args.ledger)
    elif args.orders:
        receipts = run_production(args.workspace, load_orders(args.orders), args.ledger)
    else:
        parser.error("choose --discover or --orders")
    print(json.dumps([asdict(item) for item in receipts], indent=2))
    # An empty work queue is a successful no-op, not a failed production run.
    return 0 if all(item.status == "VERIFIED" for item in receipts) else 2


if __name__ == "__main__":
    raise SystemExit(main())
