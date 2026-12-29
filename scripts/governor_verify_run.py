#!/usr/bin/env python3
"""Independent structural verifier for a GENESIS Governor read-only run bundle.

This verifier does not trust the summary's completeness flag. It recomputes artifact
hashes, compares inventory and manifest membership, and checks SHA consistency.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def verify(directory: Path) -> tuple[bool, list[str]]:
    errors: list[str] = []
    manifest = load(directory / "run-manifest.json")
    inventory = load(directory / "inventory.json")
    summary = load(directory / "summary.json")
    evidence_path = directory / "fleet-evidence.jsonl"

    for filename in ("inventory.json", "fleet-evidence.jsonl", "summary.json"):
        expected = manifest.get("artifacts", {}).get(filename)
        actual = hashlib.sha256((directory / filename).read_bytes()).hexdigest()
        if expected != actual:
            errors.append(f"artifact hash mismatch: {filename}")

    inventory_names = [r.get("full_name") for r in inventory.get("repositories", [])]
    manifest_rows = manifest.get("repositories", [])
    manifest_names = [r.get("full_name") for r in manifest_rows]
    if len(inventory_names) != len(set(inventory_names)):
        errors.append("inventory contains duplicate repository names")
    if set(inventory_names) != set(manifest_names) or len(inventory_names) != len(manifest_names):
        errors.append("manifest membership differs from inventory")

    evidence_shas: dict[str, set[str]] = {}
    evidence_counts: dict[str, int] = {}
    with evidence_path.open("r", encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                errors.append(f"invalid JSONL at line {line_number}")
                continue
            subject = record.get("subject")
            if not isinstance(subject, str):
                errors.append(f"missing subject at line {line_number}")
                continue
            evidence_counts[subject] = evidence_counts.get(subject, 0) + 1
            sha = record.get("commit_sha")
            if isinstance(sha, str) and len(sha) == 40:
                evidence_shas.setdefault(subject, set()).add(sha)

    inventory_name_set = set(inventory_names)
    for subject in sorted(set(evidence_counts) - inventory_name_set):
        errors.append(f"evidence subject is outside inventory: {subject}")

    for row in manifest_rows:
        name = row.get("full_name")
        if not isinstance(name, str) or name not in inventory_name_set:
            errors.append(f"invalid manifest repository identity: {name!r}")
            continue
        shas = evidence_shas.get(name, set())
        if row.get("evidence_records") != evidence_counts.get(name, 0):
            errors.append(f"evidence count mismatch: {name}")
        if len(shas) > 1:
            errors.append(f"conflicting evidence SHAs: {name}")
        if any(not isinstance(sha, str) or len(sha) != 40
               or any(ch not in "0123456789abcdefABCDEF" for ch in sha)
               for sha in shas):
            errors.append(f"malformed evidence SHA: {name}")
        recorded = row.get("commit_sha")
        if recorded and (not isinstance(recorded, str) or len(recorded) != 40
                         or any(ch not in "0123456789abcdefABCDEF" for ch in recorded)):
            errors.append(f"malformed manifest SHA: {name}")
        if recorded and shas != {recorded}:
            errors.append(f"manifest SHA mismatch: {name}")
        if row.get("status") == "OBSERVED" and not recorded:
            errors.append(f"OBSERVED repository has no SHA: {name}")
        if row.get("status") == "UNKNOWN" and recorded:
            errors.append(f"UNKNOWN repository unexpectedly has SHA: {name}")
        if row.get("status") not in ("OBSERVED", "UNKNOWN"):
            errors.append(f"invalid repository status: {name}")

    expected_count = len(inventory_names)
    if manifest.get("repository_count") != expected_count:
        errors.append("manifest repository_count mismatch")
    if summary.get("repository_count") != expected_count:
        errors.append("summary repository_count mismatch")
    if manifest.get("mutations_performed") != 0 or manifest.get("mode") != "READ_ONLY":
        errors.append("run is not declared read-only with zero mutations")
    if manifest.get("complete") is not (inventory.get("discovery_complete") and
                                         len([r for r in manifest_rows if r.get("status") == "OBSERVED"]) == expected_count):
        errors.append("manifest completeness flag is inconsistent")
    return not errors, errors


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("artifacts/governor")
    ok, errors = verify(directory)
    print(json.dumps({"status": "PASS" if ok else "FAIL", "errors": errors}, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
