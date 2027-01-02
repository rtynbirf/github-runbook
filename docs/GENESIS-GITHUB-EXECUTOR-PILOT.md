# GENESIS Governor — GitHub executor pilot

Status: IMPLEMENTED ON A FEATURE BRANCH; not yet merged or exercised against a live write token.

## Scope

This pilot closes one explicit gap in the GENESIS Governor contract: a bounded GitHub executor that converts one already-approved work order into an isolated branch and a draft pull request.

The first adapter intentionally supports only:
- a single repository owned by rtynbirf and explicitly present in the workflow installation token's accessible-repositories response; the initial target is github-runbook;
- one new file under governor-generated/;
- UTF-8 payloads up to 32 KiB;
- a full base commit SHA that must still be the current base-ref head;
- a complete, non-truncated base tree proving the path is absent;
- a unique governor/<work_id> branch;
- independent read-back through the workflow's read-only GitHub App installation token;
- a draft PR that is independently read back and checked against the exact head SHA.

It does not replace existing HIVE discovery, the Governor FSM, evidence evaluation, or local work producer. It does not merge PRs, overwrite files, change repository settings, alter branch protection, or operate on arbitrary paths.

## Trust boundaries

- Writer: GOVERNOR_WRITE_TOKEN, a fine-grained token limited to this pilot repository with Contents read/write and Pull requests read/write.
- Verifier: the workflow-scoped GITHUB_TOKEN with only contents:read and pull-requests:read. The executor checks the installation-token type through GET /installation/repositories (not the JWT-only GET /installation endpoint) and records the workflow installation principal as github-actions[bot].
- The executor checks both authenticated principals and refuses if they are not distinct.
- A successful write is not its own proof. The verifier re-reads the branch ref, file bytes, blob SHA, and draft PR metadata.
- If read-back differs, the executor attempts to delete only the exact blob it created. If rollback cannot be confirmed, the result remains FAILED.
- The pilot never auto-merges.

## Activation

The workflow's manual dispatch defaults execute=false. Contract tests run on pull requests and manual dispatches. To exercise a live write, the repository owner must configure GOVERNOR_WRITE_TOKEN in GitHub Actions secrets and manually dispatch the workflow from main (the secret-bearing job refuses any other ref) with:
- execute=true;
- repository=rtynbirf/github-runbook;
- base_ref=main;
- base_sha equal to the current main HEAD;
- a JSON work order with work_id (16-64 lowercase hex), kind=create_file, path under governor-generated/, content, rationale.

No secret value is read back, printed, or stored in the repository. Missing credentials fail closed.

## Acceptance

Required before widening the pilot:
1. all deterministic tests pass on the PR head;
2. a manual synthetic work order creates exactly one isolated branch and one draft PR;
3. a separate read-only principal verifies branch SHA, file bytes, blob SHA, and PR head;
4. the PR remains unmerged for owner review;
5. the next run with the same work_id is rejected because its branch already exists (idempotent no-duplicate behavior);
6. logs and artifacts contain no credentials.

This pilot is not evidence that account-wide execution is complete. Cross-repository rollout remains blocked until the pilot is accepted and each target repository's local AGENTS.md, role contract, and membrane rules are checked.
