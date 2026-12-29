#!/usr/bin/env python3
"""GENESIS Governor work-production engine.

Turns bounded, evidence-backed work orders into real repository changes.
All writes are confined to an isolated workspace; each action is journaled,
verified after execution, and rejected on stale preconditions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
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


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_target(root: Path, relative: str) -> Path:
    pure = PurePosixPath(relative)
    if pure.is_absolute() or not pure.parts or any(p in ("", ".", "..") for p in pure.parts):
        raise ProductionError(f"unsafe repository path: {relative!r}")
    target = root.joinpath(*pure.parts)
    resolved_root = root.resolve()
    # Resolve the parent too: a symlink inside the workspace must not escape it.
    parent = target.parent.resolve()
    if parent != resolved_root and resolved_root not in parent.parents:
        raise ProductionError(f"path escapes workspace: {relative!r}")
    if target.is_symlink():
        raise ProductionError(f"refusing symlink target: {relative!r}")
    return target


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
    before = digest(target.read_bytes()) if target.is_file() else None

    if order.kind == "create_file":
        if target.exists():
            return WorkReceipt(order.work_id, "BLOCKED", order.path, before, None,
                               "NOT_RUN", "target already exists; refusing overwrite")
    else:
        if not target.is_file():
            return WorkReceipt(order.work_id, "BLOCKED", order.path, None, None,
                               "NOT_RUN", "replacement target does not exist")
        if not order.expected_sha256 or before != order.expected_sha256:
            return WorkReceipt(order.work_id, "BLOCKED", order.path, before, None,
                               "NOT_RUN", "precondition SHA mismatch; refusing stale write")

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

    verification = "PASS"
    if order.verify_command:
        if order.verify_command not in allow_commands:
            return WorkReceipt(order.work_id, "BLOCKED", order.path, before, after,
                               "NOT_RUN", "verification command is not allowlisted")
        completed = subprocess.run(
            list(order.verify_command), cwd=root, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300, check=False,
        )
        verification = "PASS" if completed.returncode == 0 else "FAIL"
        if completed.returncode:
            return WorkReceipt(order.work_id, "FAILED", order.path, before, after,
                               verification, completed.stdout[-4000:])
    return WorkReceipt(order.work_id, "VERIFIED", order.path, before, after,
                       verification, "content read-back and SHA-256 verification passed")


def run_production(root: Path, orders_path: Path, ledger_path: Path,
                   *, allow_commands: frozenset[tuple[str, ...]] = frozenset()) -> list[WorkReceipt]:
    root = root.resolve()
    receipts: list[WorkReceipt] = []
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    for order in load_orders(orders_path):
        try:
            receipt = execute_order(root, order, allow_commands=allow_commands)
        except (ProductionError, OSError, subprocess.SubprocessError) as exc:
            receipt = WorkReceipt(order.work_id, "BLOCKED", order.path, None, None,
                                  "NOT_RUN", str(exc))
        receipts.append(receipt)
        row: dict[str, Any] = asdict(receipt)
        row["recorded_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with ledger_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    return receipts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--orders", type=Path, required=True)
    parser.add_argument("--ledger", type=Path, default=Path("artifacts/governor/work-receipts.jsonl"))
    args = parser.parse_args()
    receipts = run_production(args.workspace, args.orders, args.ledger)
    print(json.dumps([asdict(item) for item in receipts], indent=2))
    return 0 if receipts and all(item.status == "VERIFIED" for item in receipts) else 2


if __name__ == "__main__":
    raise SystemExit(main())
