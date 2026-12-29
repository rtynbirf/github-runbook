#!/usr/bin/env python3
"""Deterministic governance primitives for GENESIS GITHUB GOVERNOR.

This module deliberately contains no GitHub client and performs no network writes.
It is the policy/FSM layer that existing HIVE discovery and execution adapters
will call. Missing, stale, conflicting, or unpinned evidence never becomes PASS.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterable


class State(str, Enum):
    IDLE = "IDLE"
    DISCOVER = "DISCOVER"
    OBSERVE = "OBSERVE"
    CLASSIFY = "CLASSIFY"
    EVALUATE = "EVALUATE"
    DECIDE = "DECIDE"
    PLAN = "PLAN"
    EXECUTE = "EXECUTE"
    VERIFY = "VERIFY"
    RECOVER = "RECOVER"
    LEARN = "LEARN"
    ACCEPT = "ACCEPT"
    BLOCKED = "BLOCKED"


class EvidenceStatus(str, Enum):
    OBSERVED = "OBSERVED"
    INFERRED = "INFERRED"
    PROPOSED = "PROPOSED"
    UNKNOWN = "UNKNOWN"


class NormClass(str, Enum):
    MANDATORY = "MANDATORY"
    CONDITIONAL = "CONDITIONAL"
    RECOMMENDED = "RECOMMENDED"
    EXPERIMENTAL = "EXPERIMENTAL"


class Authority(str, Enum):
    AUTO = "AUTO"
    CONTROLLED = "CONTROLLED"


class FindingStatus(str, Enum):
    PASS = "PASS"
    DRIFT = "DRIFT"
    UNKNOWN = "UNKNOWN"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class ActionClass(str, Enum):
    NONE = "NONE"
    AUTO = "AUTO"
    CONTROLLED = "CONTROLLED"
    BLOCKED = "BLOCKED"


class InvalidTransition(ValueError):
    """An event is not defined for the current FSM state."""


TRANSITIONS: dict[State, dict[str, State]] = {
    State.IDLE: {"start": State.DISCOVER},
    State.DISCOVER: {"inventory_complete": State.OBSERVE, "fatal": State.BLOCKED},
    State.OBSERVE: {"facts_complete": State.CLASSIFY, "fatal": State.BLOCKED},
    State.CLASSIFY: {"classified": State.EVALUATE, "fatal": State.BLOCKED},
    State.EVALUATE: {"evaluated": State.DECIDE, "fatal": State.BLOCKED},
    State.DECIDE: {"decided": State.PLAN, "fatal": State.BLOCKED},
    State.PLAN: {
        "auto_authorized": State.EXECUTE,
        "controlled_eligible": State.EXECUTE,
        "no_action": State.LEARN,
        "blocked": State.BLOCKED,
    },
    State.EXECUTE: {
        "execution_complete": State.VERIFY,
        "execution_failed": State.RECOVER,
    },
    State.VERIFY: {
        "verified": State.LEARN,
        "mismatch": State.RECOVER,
        "unknown": State.BLOCKED,
    },
    State.RECOVER: {
        "recovered": State.VERIFY,
        "unrecoverable": State.BLOCKED,
    },
    State.LEARN: {"learned": State.ACCEPT, "fatal": State.BLOCKED},
    State.ACCEPT: {"next_cycle": State.DISCOVER},
    State.BLOCKED: {},
}


@dataclass(frozen=True)
class Evidence:
    evidence_id: str
    subject: str
    key: str
    value: Any
    source: str
    observed_at: str
    status: EvidenceStatus = EvidenceStatus.OBSERVED
    commit_sha: str | None = None

    def __post_init__(self) -> None:
        if not self.evidence_id or not self.subject or not self.key:
            raise ValueError("evidence_id, subject and key are required")
        if not self.source or not self.observed_at:
            raise ValueError("source and observed_at are required")
        _parse_time(self.observed_at)


@dataclass(frozen=True)
class Norm:
    norm_id: str
    version: str
    statement: str
    source: str
    norm_class: NormClass
    authority: Authority
    fact_key: str
    expected: Any
    scope: str = "*"
    conditions: tuple[tuple[str, Any], ...] = ()
    max_age_seconds: int | None = 86400
    requires_sha: bool = False
    action_kind: str | None = None
    rollback: str | None = None
    verifier_key: str | None = None

    def __post_init__(self) -> None:
        if not all((self.norm_id, self.version, self.statement, self.source, self.fact_key)):
            raise ValueError("norm identity, statement, source and fact_key are required")
        if self.max_age_seconds is not None and self.max_age_seconds < 0:
            raise ValueError("max_age_seconds cannot be negative")


@dataclass(frozen=True)
class Finding:
    norm_id: str
    subject: str
    status: FindingStatus
    actual: Any = None
    expected: Any = None
    evidence_ids: tuple[str, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class Decision:
    norm_id: str
    subject: str
    action_class: ActionClass
    action_kind: str | None
    reason: str
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class VerificationReceipt:
    action_id: str
    executor_source: str
    verifier_source: str
    executor_principal: str
    verifier_principal: str
    executor_implementation: str
    verifier_implementation: str
    verifier_read_only: bool
    verification_status: EvidenceStatus
    verification_evidence_id: str | None
    observed_after: Any
    expected_after: Any
    artifact_change: bool = False
    after_sha: str | None = None


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamps must include a timezone")
    return parsed.astimezone(timezone.utc)


def evaluate_norm(
    norm: Norm,
    subject: str,
    evidence: Iterable[Evidence],
    *,
    now: datetime | None = None,
) -> Finding:
    """Evaluate one norm without converting absence or uncertainty into PASS."""
    evidence_items = tuple(evidence)
    if norm.scope != "*" and norm.scope != subject:
        return Finding(norm.norm_id, subject, FindingStatus.NOT_APPLICABLE,
                       expected=norm.expected, reason="norm scope does not include subject")

    clock = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    condition_ids: list[str] = []
    for condition_key, condition_expected in norm.conditions:
        condition_items = [
            item for item in evidence_items
            if item.subject == subject and item.key == condition_key
        ]
        if not condition_items:
            return Finding(norm.norm_id, subject, FindingStatus.UNKNOWN,
                           expected=norm.expected,
                           reason=f"missing applicability evidence: {condition_key}")
        condition_values = {
            json.dumps(item.value, sort_keys=True, default=str)
            for item in condition_items
        }
        if len(condition_values) > 1:
            return Finding(norm.norm_id, subject, FindingStatus.UNKNOWN,
                           evidence_ids=tuple(item.evidence_id for item in condition_items),
                           expected=norm.expected,
                           reason=f"conflicting applicability evidence: {condition_key}")
        for item in condition_items:
            if item.status is not EvidenceStatus.OBSERVED:
                return Finding(norm.norm_id, subject, FindingStatus.UNKNOWN,
                               evidence_ids=tuple(x.evidence_id for x in condition_items),
                               expected=norm.expected,
                               reason=f"applicability evidence is {item.status.value}")
            if norm.max_age_seconds is not None:
                age = clock - _parse_time(item.observed_at)
                if age < timedelta(seconds=0) or age > timedelta(seconds=norm.max_age_seconds):
                    return Finding(norm.norm_id, subject, FindingStatus.UNKNOWN,
                                   evidence_ids=tuple(x.evidence_id for x in condition_items),
                                   expected=norm.expected,
                                   reason=f"stale applicability evidence: {condition_key}")
        condition_ids.extend(item.evidence_id for item in condition_items)
        if condition_items[0].value != condition_expected:
            return Finding(norm.norm_id, subject, FindingStatus.NOT_APPLICABLE,
                           expected=norm.expected, evidence_ids=tuple(condition_ids),
                           reason=f"applicability condition not met: {condition_key}")

    candidates = [
        item for item in evidence_items
        if item.subject == subject and item.key == norm.fact_key
    ]
    if not candidates:
        return Finding(norm.norm_id, subject, FindingStatus.UNKNOWN,
                       expected=norm.expected, reason="no evidence in applicable scope")

    ids = tuple(item.evidence_id for item in candidates)
    values = {json.dumps(item.value, sort_keys=True, default=str) for item in candidates}
    if len(values) > 1:
        return Finding(norm.norm_id, subject, FindingStatus.UNKNOWN,
                       expected=norm.expected, evidence_ids=ids,
                       reason="conflicting observations")

    ids = tuple(dict.fromkeys(condition_ids + list(ids)))
    for item in candidates:
        if item.status is not EvidenceStatus.OBSERVED:
            return Finding(norm.norm_id, subject, FindingStatus.UNKNOWN,
                           expected=norm.expected, evidence_ids=ids,
                           reason=f"evidence status is {item.status.value}")
        if norm.requires_sha and not item.commit_sha:
            return Finding(norm.norm_id, subject, FindingStatus.UNKNOWN,
                           expected=norm.expected, evidence_ids=ids,
                           reason="evidence is not bound to a commit SHA")
        if norm.max_age_seconds is not None:
            age = clock - _parse_time(item.observed_at)
            if age < timedelta(seconds=0) or age > timedelta(seconds=norm.max_age_seconds):
                return Finding(norm.norm_id, subject, FindingStatus.UNKNOWN,
                               expected=norm.expected, evidence_ids=ids,
                               reason="evidence is stale or from the future")

    actual = candidates[0].value
    status = FindingStatus.PASS if actual == norm.expected else FindingStatus.DRIFT
    return Finding(norm.norm_id, subject, status, actual, norm.expected, ids,
                   "observed value matches norm" if status is FindingStatus.PASS
                   else "observed value differs from norm")


def decide(
    norm: Norm,
    finding: Finding,
    *,
    allowed_auto_actions: frozenset[str] = frozenset(),
    allowed_controlled_actions: frozenset[str] = frozenset(),
) -> Decision:
    """Classify a response exclusively from criteria; never asks a person to approve it."""
    if finding.norm_id != norm.norm_id:
        raise ValueError("finding does not belong to norm")
    if finding.status in (FindingStatus.PASS, FindingStatus.NOT_APPLICABLE):
        return Decision(norm.norm_id, finding.subject, ActionClass.NONE, None,
                        "no corrective action is required", finding.evidence_ids)
    if finding.status is FindingStatus.UNKNOWN:
        return Decision(norm.norm_id, finding.subject, ActionClass.BLOCKED, None,
                        "uncertainty cannot authorize a change: " + finding.reason,
                        finding.evidence_ids)

    safe_contract = bool(norm.action_kind and norm.rollback and norm.verifier_key)
    if norm.authority is Authority.CONTROLLED:
        if safe_contract and norm.action_kind in allowed_controlled_actions:
            action_class = ActionClass.CONTROLLED
            reason = "criteria permit isolated execution with rollback and independent verification"
        else:
            action_class = ActionClass.BLOCKED
            reason = "CONTROLLED action lacks an allowlist entry or complete rollback/verifier contract"
    elif (
        norm.authority is Authority.AUTO
        and safe_contract
        and norm.action_kind in allowed_auto_actions
    ):
        action_class = ActionClass.AUTO
        reason = "AUTO action is allowlisted, reversible and independently verifiable"
    else:
        action_class = ActionClass.BLOCKED
        reason = "no registered action satisfies the applicable execution contract"

    return Decision(norm.norm_id, finding.subject, action_class, norm.action_kind,
                    reason, finding.evidence_ids)


def verify_receipt(receipt: VerificationReceipt) -> tuple[bool, str]:
    """Accept only a successful observation made by a source distinct from executor."""
    if not receipt.action_id:
        return False, "missing action identifier"
    if not receipt.executor_source or not receipt.verifier_source:
        return False, "missing executor or verifier identity"
    if receipt.executor_source == receipt.verifier_source:
        return False, "executor and verifier use the same observation source"
    if not receipt.executor_principal or not receipt.verifier_principal:
        return False, "missing executor or verifier principal"
    if receipt.executor_principal == receipt.verifier_principal:
        return False, "executor and verifier must be distinct principals"
    if not receipt.executor_implementation or not receipt.verifier_implementation:
        return False, "missing executor or verifier implementation identity"
    if receipt.executor_implementation == receipt.verifier_implementation:
        return False, "executor and verifier must use distinct implementations"
    if not receipt.verifier_read_only:
        return False, "verifier must use read-only access"
    if receipt.verification_status is not EvidenceStatus.OBSERVED:
        return False, "verification evidence is not OBSERVED"
    if not receipt.verification_evidence_id:
        return False, "missing verification evidence reference"
    if receipt.observed_after != receipt.expected_after:
        return False, "observed post-state does not match expected post-state"
    if receipt.artifact_change and not receipt.after_sha:
        return False, "artifact change is not bound to the resulting SHA"
    return True, "independent post-state observation matches the expected result"


class GovernorFSM:
    """Deterministic controller; eligibility is computed from criteria, never human approval."""

    def __init__(
        self,
        ledger_path: str | os.PathLike[str] | None = None,
        *,
        run_id: str | None = None,
    ) -> None:
        self.state = State.IDLE
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self.run_id = run_id or uuid.uuid4().hex
        self.sequence = 0

    def advance(self, event: str, **evidence: Any) -> State:
        if event in ("auto_authorized", "controlled_eligible"):
            raise InvalidTransition(
                "execution transitions must be computed by authorize_execution()"
            )
        return self._advance(event, evidence)

    def authorize_execution(
        self,
        norm: Norm,
        finding: Finding,
        *,
        allowed_auto_actions: frozenset[str] = frozenset(),
        allowed_controlled_actions: frozenset[str] = frozenset(),
    ) -> Decision:
        """Recompute policy at PLAN; only its result can enter EXECUTE."""
        if self.state is not State.PLAN:
            raise InvalidTransition(
                f"execution can only be evaluated from PLAN, not {self.state.value}"
            )
        decision = decide(
            norm,
            finding,
            allowed_auto_actions=allowed_auto_actions,
            allowed_controlled_actions=allowed_controlled_actions,
        )
        event_by_action = {
            ActionClass.AUTO: "auto_authorized",
            ActionClass.CONTROLLED: "controlled_eligible",
            ActionClass.NONE: "no_action",
            ActionClass.BLOCKED: "blocked",
        }
        event = event_by_action[decision.action_class]
        self._advance(event, {"policy_decision": asdict(decision)})
        return decision

    def _advance(self, event: str, evidence: dict[str, Any]) -> State:
        target = TRANSITIONS[self.state].get(event)
        if target is None:
            raise InvalidTransition(f"{self.state.value} does not accept {event!r}")
        previous = self.state
        self.state = target
        self.sequence += 1
        self._record({
            "run_id": self.run_id,
            "sequence": self.sequence,
            "recorded_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "from": previous.value,
            "event": event,
            "to": target.value,
            "evidence": evidence,
        })
        return self.state

    def _record(self, record: dict[str, Any]) -> None:
        if self.ledger_path is None:
            return
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str) + "\n"
        fd = os.open(self.ledger_path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        try:
            os.write(fd, payload.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)


def evaluate_and_decide(
    norms: Iterable[Norm],
    subjects: Iterable[str],
    evidence: Iterable[Evidence],
    *,
    allowed_auto_actions: frozenset[str] = frozenset(),
    allowed_controlled_actions: frozenset[str] = frozenset(),
    now: datetime | None = None,
) -> tuple[tuple[Finding, Decision], ...]:
    """Evaluate norms together; unresolved applicability or norm conflicts block the group.

    NormClass is descriptive, not an implicit precedence order. Conflicting
    applicable norms are BLOCKED until their source data supplies an explicit,
    governed resolution rule; input order never breaks a tie.
    """
    evidence_items = tuple(evidence)
    norm_items = tuple(norms)
    subject_items = tuple(subjects)
    output: list[tuple[Finding, Decision]] = []

    for subject in subject_items:
        evaluated = [
            (norm, evaluate_norm(norm, subject, evidence_items, now=now))
            for norm in norm_items
        ]
        groups: dict[str, list[tuple[Norm, Finding]]] = {}
        for norm, finding in evaluated:
            if finding.status is not FindingStatus.NOT_APPLICABLE:
                groups.setdefault(norm.fact_key, []).append((norm, finding))

        group_block_reasons: dict[str, str] = {}
        for fact_key, members in groups.items():
            execution_contracts = {
                (
                    json.dumps(norm.expected, sort_keys=True, default=str),
                    norm.authority.value,
                    norm.action_kind,
                    norm.rollback,
                    norm.verifier_key,
                )
                for norm, _ in members
            }
            has_unknown = any(
                finding.status is FindingStatus.UNKNOWN for _, finding in members
            )
            if len(execution_contracts) > 1:
                unknown_prefix = (
                    "UNKNOWN evidence/applicability and " if has_unknown else ""
                )
                group_block_reasons[fact_key] = (
                    unknown_prefix
                    + "conflicting applicable norms specify different expected values "
                    "or execution contracts; no implicit NormClass or input-order "
                    "precedence is permitted"
                )
            elif has_unknown:
                group_block_reasons[fact_key] = (
                    "UNKNOWN: an applicable norm has incomplete evidence/applicability; "
                    "the shared fact group is blocked"
                )

        for norm, finding in evaluated:
            reason = group_block_reasons.get(norm.fact_key)
            if reason and finding.status is not FindingStatus.NOT_APPLICABLE:
                decision = Decision(
                    norm.norm_id, subject, ActionClass.BLOCKED, None, reason,
                    finding.evidence_ids,
                )
            else:
                decision = decide(
                    norm, finding,
                    allowed_auto_actions=allowed_auto_actions,
                    allowed_controlled_actions=allowed_controlled_actions,
                )
            output.append((finding, decision))

    return tuple(output)
