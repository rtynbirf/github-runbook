#!/usr/bin/env python3
"""Read-only, paginated fleet discovery and evidence capture for GENESIS GITHUB GOVERNOR.

This program performs GET requests only. It never changes repositories, workflows,
rulesets, branches, issues, or account settings.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.governor_github_adapter import GitHubReadOnlyAdapter

API = "https://api.github.com"
OWNER = os.environ.get("GITHUB_OWNER", "rtynbirf")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
OUT = Path(os.environ.get("GOVERNOR_OUTPUT", "artifacts/governor"))


def api_get(path: str) -> tuple[int, Any]:
    request = urllib.request.Request(
        API + path,
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            **({"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}),
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read()
            return response.status, json.loads(payload) if payload else None
    except urllib.error.HTTPError as error:
        payload = error.read()
        try:
            body = json.loads(payload) if payload else {}
        except json.JSONDecodeError:
            body = {"message": "non-JSON GitHub error response"}
        return error.code, body
    except (TimeoutError, urllib.error.URLError) as error:
        return 0, {"message": type(error).__name__}


def _collect_repositories(get, path: str, owner: str,
                          extra_params: dict[str, str] | None = None
                          ) -> tuple[dict[str, dict[str, Any]], bool]:
    """Paginate a repository listing endpoint; a failed page marks it incomplete."""
    found: dict[str, dict[str, Any]] = {}
    page = 1
    while True:
        params = dict(extra_params or {})
        params.update({"per_page": 100, "page": page})
        query = urllib.parse.urlencode(params)
        status, payload = get(f"{path}?{query}")
        if status != 200 or not isinstance(payload, list):
            return found, False
        for item in payload:
            if not isinstance(item, dict):
                return found, False
            owner_login = item.get("owner", {}).get("login")
            full_name = item.get("full_name")
            if owner_login == owner and isinstance(full_name, str):
                found[full_name] = item
        if len(payload) < 100:
            break
        page += 1
    return found, True


_last_discovery_mode = "unknown"


def discover_owned_repositories(get=api_get, owner: str = OWNER) -> tuple[list[dict[str, Any]], bool]:
    """Enumerate all owned repositories; a failed page makes discovery incomplete.

    Owner-scoped enumeration (/user/repos?affiliation=owner) requires a user
    PAT (GOVERNOR_READ_TOKEN). When the token is repository-scoped (e.g. the
    built-in github.token, which authenticates as the installation bot), fall
    back to public enumeration (/users/{owner}/repos). The fallback is honest:
    discovery_complete stays False, because private repositories, if any,
    would remain invisible; but evidence for every public repository is still
    collected instead of aborting with nothing (see github-runbook#36).
    """
    # Distinguish a genuine owner token from an installation/bot token.
    status, me = get("/user")
    owner_scoped = (
        status == 200
        and isinstance(me, dict)
        and me.get("login") == owner
        and me.get("type") == "User"
    )
    global _last_discovery_mode
    if owner_scoped:
        _last_discovery_mode = "owner_scoped"
        found, ok = _collect_repositories(get, "/user/repos", owner,
                                          extra_params={"affiliation": "owner"})
        if ok or found:
            # Полный успех или частичные owner-данные (падение посреди
            # пагинации) — они owner-верифицированы, публичный перебор не нужен.
            return sorted(found.values(), key=lambda item: item["full_name"]), ok
        # Первый же запрос запрещён (нет скопа) — публичный fallback.
    _last_discovery_mode = "public_only"
    found, ok = _collect_repositories(get, f"/users/{owner}/repos", owner)
    # Public-only enumeration can never prove the absence of private
    # repositories: honest incompleteness, full public evidence.
    return sorted(found.values(), key=lambda item: item["full_name"]), False


def jsonable(value: Any) -> Any:
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, dict):
        return {key: jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [jsonable(item) for item in value]
    return value


def main() -> int:
    if not TOKEN:
        print("BLOCKED: GOVERNOR_READ_TOKEN is required for complete account-wide discovery.", file=sys.stderr)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    observed_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    repositories, inventory_complete = discover_owned_repositories()
    adapter = GitHubReadOnlyAdapter(api_get, owner=OWNER)
    evidence_path = OUT / "fleet-evidence.jsonl"
    inventory_path = OUT / "inventory.json"
    summary_path = OUT / "summary.json"

    with evidence_path.open("w", encoding="utf-8") as stream:
        for repository in repositories:
            full_name = repository["full_name"]
            try:
                observations = adapter.collect_repo(full_name, observed_at=observed_at)
                for item in observations:
                    stream.write(json.dumps(jsonable(item.__dict__), sort_keys=True) + "\n")
            except Exception as error:  # one repository cannot abort the remaining fleet
                stream.write(json.dumps({
                    "subject": full_name,
                    "key": "repository_scan",
                    "value": None,
                    "status": "UNKNOWN",
                    "reason": type(error).__name__,
                    "observed_at": observed_at,
                }, sort_keys=True) + "\n")

    inventory = {
        "owner": OWNER,
        "observed_at": observed_at,
        "discovery_complete": inventory_complete,
        "discovery_mode": _last_discovery_mode,
        "repository_count": len(repositories),
        "repositories": [
            {
                "full_name": item["full_name"],
                "default_branch": item.get("default_branch"),
                "private": item.get("private"),
                "archived": item.get("archived"),
                "visibility": item.get("visibility"),
            }
            for item in repositories
        ],
    }
    inventory_path.write_text(json.dumps(inventory, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    counts = {"OBSERVED": 0, "UNKNOWN": 0}
    total = 0
    with evidence_path.open("r", encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            counts[record.get("status", "UNKNOWN")] = counts.get(record.get("status", "UNKNOWN"), 0) + 1
            total += 1
    summary = {
        "owner": OWNER,
        "observed_at": observed_at,
        "inventory_complete": inventory_complete,
        "discovery_mode": _last_discovery_mode,
        "repository_count": len(repositories),
        "evidence_records": total,
        "evidence_status_counts": counts,
        "mode": "READ_ONLY",
        "mutations_performed": 0,
        "limitations": [
            "Repository and workflow observations are bound to a stable default-branch SHA where available.",
            "A missing permission, API error, malformed response, or moving ref remains UNKNOWN.",
            "This stage captures evidence; it does not infer a universal policy or execute repairs.",
        ],
    }
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # Portable run manifest: independent of GitHub Actions run metadata.
    import hashlib
    evidence_bytes = evidence_path.read_bytes()
    repository_sha_sets: dict[str, set[str]] = {}
    repository_evidence_counts: dict[str, int] = {}
    with evidence_path.open("r", encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            subject = record.get("subject")
            if not isinstance(subject, str):
                continue
            repository_evidence_counts[subject] = repository_evidence_counts.get(subject, 0) + 1
            sha = record.get("commit_sha")
            if isinstance(sha, str) and len(sha) == 40:
                repository_sha_sets.setdefault(subject, set()).add(sha)
    repository_shas = {
        subject: next(iter(shas))
        for subject, shas in repository_sha_sets.items()
        if len(shas) == 1
    }
    manifest = {
        "schema": "genesis-governor-run-manifest/v1",
        "run_id": os.environ.get("GOVERNOR_RUN_ID", "local-" + observed_at),
        "owner": OWNER,
        "mode": "READ_ONLY",
        "source_revision": os.environ.get("GOVERNOR_SOURCE_SHA") or None,
        "observed_at": observed_at,
        "inventory_complete": inventory_complete,
        "repository_count": len(repositories),
        "repositories_with_sha": len(repository_shas),
        "repositories": [
            {
                "full_name": item["full_name"],
                "default_branch": item.get("default_branch"),
                "commit_sha": repository_shas.get(item["full_name"]),
                "evidence_records": repository_evidence_counts.get(item["full_name"], 0),
                "status": "OBSERVED" if item["full_name"] in repository_shas else "UNKNOWN",
            }
            for item in repositories
        ],
        "artifacts": {
            "inventory.json": hashlib.sha256(inventory_path.read_bytes()).hexdigest(),
            "fleet-evidence.jsonl": hashlib.sha256(evidence_bytes).hexdigest(),
            "summary.json": hashlib.sha256(summary_path.read_bytes()).hexdigest(),
        },
        "mutations_performed": 0,
        "complete": inventory_complete and len(repository_shas) == len(repositories),
    }
    manifest_path = OUT / "run-manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps({"manifest": str(manifest_path), "complete": manifest["complete"]}, indent=2))
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if manifest["complete"] and repositories else 2


if __name__ == "__main__":
    sys.exit(main())
