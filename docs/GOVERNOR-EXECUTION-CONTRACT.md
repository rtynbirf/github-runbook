# GENESIS GITHUB GOVERNOR — criterion-only execution contract

## Governing principle

A decision is a deterministic function of observed state, applicable versioned norms,
evidence quality, risk bounds, execution capability, rollback capability, and independent
verification. A person is not an approval stage, exception source, or runtime arbiter.

`AUTO`, `CONTROLLED`, and `BLOCKED` are execution classes, not ranks of people.

- **AUTO**: the exact action is allowlisted; evidence is observed, fresh, and scope-bound;
  rollback is executable; independent verification is registered; risk is within its bound.
- **CONTROLLED**: the exact action is allowlisted for an isolated change; the change is
  reversible; a canary/PR boundary and independent verifier are available; automatic
  rollback conditions are defined. Eligibility is computed by the policy engine, not
  granted by a person.
- **BLOCKED**: evidence is missing, stale, inferred, conflicting, or unpinned; norms conflict;
  risk exceeds its bound; a required credential/capability is unavailable; or rollback or
  independent verification cannot be established.

No state named `WAITING_APPROVAL` exists. No `OWNER` authority class exists in the runtime
decision model. A technical dependency failure blocks only the affected action branch;
independent discovery and analysis continue.

## Non-negotiable invariants

1. Unknown never becomes PASS and never authorizes mutation.
2. Current account state is evidence, not the norm.
3. Norms have explicit source, version, class, applicability, scope, freshness, and exception
   predicates. An unmet applicability condition is NOT_APPLICABLE, not PASS.
   NormClass values are descriptive categories, not an implicit priority ladder. The
   evaluator does not resolve conflicting norms by declaration order or guessed class
   precedence: simultaneously applicable norms for the same subject/fact key with
   different expected values or different execution contracts (authority, action,
   rollback, verifier) are BLOCKED. UNKNOWN applicability/evidence blocks the
   corresponding shared fact group.
4. Every write is preceded by a recorded decision and a bounded execution plan.
5. Every mutation has a rollback plan and a distinct read-only verifier.
6. A verifier must differ from the executor by source, principal, and implementation.
7. No direct writes to the default branch. Controlled changes are isolated.
8. A failed or incomplete verification triggers rollback or BLOCKED; it never silently accepts.
9. Every run records source revision, repository ref, evidence, norm versions, decision,
   action receipt, post-state, and resulting artifact SHA where applicable.
10. No workflow is re-enabled merely because it was previously active or manually disabled.

## Existing HIVE workflows

The old HIVE auditor and autopilot are not dependencies of this implementation. Their
manual-disable state is retained as observed historical evidence. Their present code is
not admitted to execution because it has broad write permissions, direct default-branch
mutation paths, and incomplete error/absence distinctions. This is a code-based safety
finding, not a claim that those defects caused the earlier manual disable.

## Fleet discovery stage

`scripts/governor_fleet_audit.py` enumerates all repositories owned by the configured
account through paginated authenticated GET requests, then captures SHA-aware repository
evidence through `GitHubReadOnlyAdapter`. It writes inventory, JSONL evidence, and a
summary. The scheduled/manual workflow has `contents: read` only and performs zero writes
to repositories or settings. Missing API permissions remain UNKNOWN. Ruleset enumeration is paginated; a failed page invalidates the corresponding guard findings. Ambiguous 404 responses for workflow contents or branch protection remain UNKNOWN rather than being interpreted as an empty workflow set or an unprotected branch.

This stage intentionally does not apply generic baselines to every repository. It creates
the factual substrate from which scoped, conditional norms can be evaluated.
