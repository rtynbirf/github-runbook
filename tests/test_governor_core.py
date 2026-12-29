#!/usr/bin/env python3
"""Tests for the deterministic GENESIS GITHUB GOVERNOR core."""

import itertools
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from scripts.governor_core import (
    ActionClass, Authority, Evidence, EvidenceStatus, FindingStatus,
    GovernorFSM, InvalidTransition, Norm, NormClass, State,
    VerificationReceipt, decide, evaluate_norm, evaluate_and_decide, verify_receipt,
)


NOW = datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc)
STAMP = "2026-12-29T08:59:00Z"


def norm(**overrides):
    values = dict(
        norm_id="WF-001", version="1.0.0", statement="workflow permission baseline",
        source="account-policy:test", norm_class=NormClass.CONDITIONAL,
        authority=Authority.CONTROLLED, fact_key="workflow_permissions",
        expected="read", scope="*", max_age_seconds=3600, requires_sha=True,
        action_kind="set_workflow_permissions", rollback="restore previous blob",
        verifier_key="github_contents_api",
    )
    values.update(overrides)
    return Norm(**values)


def evidence(**overrides):
    values = dict(
        evidence_id="ev-1", subject="rtynbirf/example",
        key="workflow_permissions", value="write", source="github_contents_api",
        observed_at=STAMP, status=EvidenceStatus.OBSERVED,
        commit_sha="a" * 40,
    )
    values.update(overrides)
    return Evidence(**values)


class GovernorCoreTests(unittest.TestCase):
    def test_observed_matching_value_passes(self):
        finding = evaluate_norm(norm(expected="write"), "rtynbirf/example",
                                [evidence()], now=NOW)
        self.assertEqual(finding.status, FindingStatus.PASS)

    def test_observed_difference_is_drift(self):
        finding = evaluate_norm(norm(), "rtynbirf/example", [evidence()], now=NOW)
        self.assertEqual(finding.status, FindingStatus.DRIFT)

    def test_missing_evidence_is_unknown_not_pass(self):
        finding = evaluate_norm(norm(), "rtynbirf/example", [], now=NOW)
        self.assertEqual(finding.status, FindingStatus.UNKNOWN)

    def test_inferred_evidence_is_unknown(self):
        finding = evaluate_norm(norm(), "rtynbirf/example",
                                [evidence(status=EvidenceStatus.INFERRED)], now=NOW)
        self.assertEqual(finding.status, FindingStatus.UNKNOWN)

    def test_stale_evidence_is_unknown(self):
        finding = evaluate_norm(norm(max_age_seconds=10), "rtynbirf/example",
                                [evidence(observed_at="2026-12-28T08:00:00Z")], now=NOW)
        self.assertEqual(finding.status, FindingStatus.UNKNOWN)

    def test_sha_required(self):
        finding = evaluate_norm(norm(), "rtynbirf/example",
                                [evidence(commit_sha=None)], now=NOW)
        self.assertEqual(finding.status, FindingStatus.UNKNOWN)

    def test_conflicting_observations_are_unknown(self):
        finding = evaluate_norm(norm(), "rtynbirf/example",
                                [evidence(), evidence(evidence_id="ev-2", value="read")],
                                now=NOW)
        self.assertEqual(finding.status, FindingStatus.UNKNOWN)
        self.assertIn("conflicting", finding.reason)

    def test_conditional_norm_mismatch_is_not_applicable(self):
        n = norm(conditions=(("is_private", False),), norm_class=NormClass.CONDITIONAL)
        facts = [evidence(), evidence(evidence_id="ev-private", key="is_private",
                                      value=True, commit_sha=None)]
        finding = evaluate_norm(n, "rtynbirf/example", facts, now=NOW)
        self.assertEqual(finding.status, FindingStatus.NOT_APPLICABLE)

    def test_conditional_norm_requires_applicability_evidence(self):
        n = norm(conditions=(("is_private", False),), norm_class=NormClass.CONDITIONAL)
        finding = evaluate_norm(n, "rtynbirf/example", [evidence()], now=NOW)
        self.assertEqual(finding.status, FindingStatus.UNKNOWN)

    def test_conditional_norm_conflict_is_unknown(self):
        n = norm(conditions=(("is_private", False),), norm_class=NormClass.CONDITIONAL)
        facts = [
            evidence(),
            evidence(evidence_id="ev-private-a", key="is_private", value=False, commit_sha=None),
            evidence(evidence_id="ev-private-b", key="is_private", value=True, commit_sha=None),
        ]
        finding = evaluate_norm(n, "rtynbirf/example", facts, now=NOW)
        self.assertEqual(finding.status, FindingStatus.UNKNOWN)

    def test_matching_condition_evaluates_norm(self):
        n = norm(conditions=(("is_private", False),), norm_class=NormClass.CONDITIONAL)
        facts = [evidence(), evidence(evidence_id="ev-private", key="is_private",
                                      value=False, commit_sha=None)]
        finding = evaluate_norm(n, "rtynbirf/example", facts, now=NOW)
        self.assertEqual(finding.status, FindingStatus.DRIFT)

    def test_norm_scope_excludes_other_subject(self):
        n = norm(scope="rtynbirf/other")
        finding = evaluate_norm(n, "rtynbirf/example", [evidence()], now=NOW)
        self.assertEqual(finding.status, FindingStatus.NOT_APPLICABLE)

    def test_auto_requires_allowlist_rollback_and_verifier(self):
        n = norm(authority=Authority.AUTO, action_kind="safe_action")
        f = evaluate_norm(n, "rtynbirf/example", [evidence()], now=NOW)
        self.assertEqual(decide(n, f).action_class, ActionClass.BLOCKED)
        self.assertEqual(
            decide(n, f, allowed_auto_actions=frozenset({"safe_action"})).action_class,
            ActionClass.AUTO,
        )
        self.assertEqual(
            decide(norm(authority=Authority.AUTO, rollback=None), f,
                   allowed_auto_actions=frozenset({"set_workflow_permissions"})).action_class,
            ActionClass.BLOCKED,
        )

    def test_unknown_never_authorizes(self):
        n = norm(authority=Authority.AUTO)
        f = evaluate_norm(n, "rtynbirf/example", [], now=NOW)
        self.assertEqual(decide(n, f, allowed_auto_actions=frozenset({"set_workflow_permissions"})).action_class,
                         ActionClass.BLOCKED)

    def test_controlled_action_is_criterion_authorized_without_person(self):
        n = norm(authority=Authority.CONTROLLED, action_kind="isolated_pr_change")
        f = evaluate_norm(n, "rtynbirf/example", [evidence()], now=NOW)
        self.assertEqual(decide(n, f).action_class, ActionClass.BLOCKED)
        decision = decide(n, f, allowed_controlled_actions=frozenset({"isolated_pr_change"}))
        self.assertEqual(decision.action_class, ActionClass.CONTROLLED)

    def test_controlled_action_requires_rollback_and_verifier(self):
        n = norm(authority=Authority.CONTROLLED, action_kind="isolated_pr_change", rollback=None)
        f = evaluate_norm(n, "rtynbirf/example", [evidence()], now=NOW)
        decision = decide(n, f, allowed_controlled_actions=frozenset({"isolated_pr_change"}))
        self.assertEqual(decision.action_class, ActionClass.BLOCKED)

    def _fsm_at_plan(self):
        fsm = GovernorFSM()
        for event in ("start", "inventory_complete", "facts_complete", "classified",
                      "evaluated", "decided"):
            fsm.advance(event)
        self.assertEqual(fsm.state, State.PLAN)
        return fsm

    def test_no_personal_approval_state_or_owner_authority(self):
        self.assertFalse(hasattr(State, "WAITING_APPROVAL"))
        self.assertFalse(hasattr(Authority, "OWNER"))
        self.assertFalse(hasattr(ActionClass, "OWNER"))
        fsm = self._fsm_at_plan()
        with self.assertRaises(InvalidTransition):
            fsm.advance("controlled_eligible")
        with self.assertRaises(InvalidTransition):
            fsm.advance("auto_authorized")
        finding = evaluate_norm(norm(), "rtynbirf/example", [evidence()], now=NOW)
        decision = fsm.authorize_execution(
            norm(), finding,
            allowed_controlled_actions=frozenset({"set_workflow_permissions"}),
        )
        self.assertEqual(decision.action_class, ActionClass.CONTROLLED)
        self.assertEqual(fsm.state, State.EXECUTE)
        with self.assertRaises(InvalidTransition):
            fsm.advance("authorization_verified")

    def test_unknown_policy_result_blocks_fsm_execution(self):
        fsm = self._fsm_at_plan()
        n = norm(authority=Authority.AUTO)
        finding = evaluate_norm(n, "rtynbirf/example", [], now=NOW)
        decision = fsm.authorize_execution(
            n, finding,
            allowed_auto_actions=frozenset({"set_workflow_permissions"}),
        )
        self.assertEqual(decision.action_class, ActionClass.BLOCKED)
        self.assertEqual(fsm.state, State.BLOCKED)

    def test_fsm_policy_decision_is_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger" / "events.jsonl"
            fsm = GovernorFSM(path, run_id="policy-run")
            for event in ("start", "inventory_complete", "facts_complete", "classified",
                          "evaluated", "decided"):
                fsm.advance(event)
            n = norm()
            finding = evaluate_norm(n, "rtynbirf/example", [evidence()], now=NOW)
            fsm.authorize_execution(
                n, finding,
                allowed_controlled_actions=frozenset({"set_workflow_permissions"}),
            )
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[-1]["event"], "controlled_eligible")
            self.assertEqual(rows[-1]["evidence"]["policy_decision"]["action_class"], "CONTROLLED")

    def test_conflicting_applicable_norms_block_the_entire_fact_group(self):
        actual = evidence(value="write")
        first = norm(norm_id="N-1", expected="write")
        second = norm(norm_id="N-2", expected="read")
        results = evaluate_and_decide(
            [first, second], ["rtynbirf/example"], [actual],
            allowed_controlled_actions=frozenset({"set_workflow_permissions"}),
            now=NOW,
        )
        self.assertEqual(len(results), 2)
        self.assertTrue(all(decision.action_class is ActionClass.BLOCKED
                            for _, decision in results))
        self.assertTrue(all("conflicting applicable norms" in decision.reason
                            for _, decision in results))

    def test_non_applicable_conflicting_norm_does_not_block(self):
        first = norm(norm_id="N-1", expected="read", authority=Authority.AUTO,
                     action_kind="set_workflow_permissions")
        excluded = norm(norm_id="N-2", expected="write", scope="rtynbirf/other")
        results = evaluate_and_decide(
            [first, excluded], ["rtynbirf/example"], [evidence()],
            allowed_auto_actions=frozenset({"set_workflow_permissions"}),
            now=NOW,
        )
        self.assertEqual(results[0][1].action_class, ActionClass.AUTO)
        self.assertEqual(results[1][0].status, FindingStatus.NOT_APPLICABLE)

    def test_unknown_applicable_norm_blocks_sibling_action(self):
        first = norm(norm_id="N-1", expected="read", authority=Authority.AUTO,
                     action_kind="set_workflow_permissions")
        second = norm(norm_id="N-2", expected="read",
                      conditions=(("is_private", True),))
        results = evaluate_and_decide(
            [first, second], ["rtynbirf/example"], [evidence()],
            allowed_auto_actions=frozenset({"set_workflow_permissions"}),
            now=NOW,
        )
        self.assertEqual(results[0][1].action_class, ActionClass.BLOCKED)
        self.assertEqual(results[1][0].status, FindingStatus.UNKNOWN)
        self.assertIn("UNKNOWN", results[0][1].reason)

    def test_same_expected_value_does_not_create_norm_conflict(self):
        first = norm(norm_id="N-1", expected="read", authority=Authority.AUTO,
                     action_kind="set_workflow_permissions")
        second = norm(norm_id="N-2", expected="read", authority=Authority.AUTO,
                      action_kind="set_workflow_permissions")
        results = evaluate_and_decide(
            [first, second], ["rtynbirf/example"], [evidence()],
            allowed_auto_actions=frozenset({"set_workflow_permissions"}),
            now=NOW,
        )
        self.assertTrue(all(decision.action_class is ActionClass.AUTO
                            for _, decision in results))

    def test_same_expected_value_with_different_execution_contracts_blocks(self):
        first = norm(norm_id="N-1", expected="read", authority=Authority.AUTO,
                     action_kind="set_workflow_permissions")
        second = norm(norm_id="N-2", expected="read", authority=Authority.CONTROLLED,
                      action_kind="delete_workflow")
        results = evaluate_and_decide(
            [first, second], ["rtynbirf/example"], [evidence()],
            allowed_auto_actions=frozenset({"set_workflow_permissions"}),
            allowed_controlled_actions=frozenset({"delete_workflow"}),
            now=NOW,
        )
        self.assertTrue(all(decision.action_class is ActionClass.BLOCKED
                            for _, decision in results))
        self.assertTrue(all("execution contracts" in decision.reason
                            for _, decision in results))

    def test_evaluate_and_decide_is_permutation_invariant(self):
        norms = (
            norm(norm_id="N-1", expected="write"),
            norm(norm_id="N-2", expected="read"),
            norm(norm_id="N-3", expected="write", scope="rtynbirf/other"),
        )

        def normalized_results(ordered_norms):
            results = evaluate_and_decide(
                ordered_norms, ["rtynbirf/example"], [evidence(value="write")],
                allowed_controlled_actions=frozenset({"set_workflow_permissions"}),
                now=NOW,
            )
            return {
                decision.norm_id: (
                    finding.status.value,
                    decision.action_class.value,
                    decision.reason,
                    tuple(finding.evidence_ids),
                )
                for finding, decision in results
            }

        expected = normalized_results(norms)
        for permutation in itertools.permutations(norms):
            with self.subTest(order=tuple(item.norm_id for item in permutation)):
                self.assertEqual(normalized_results(permutation), expected)

    def test_self_verification_fails(self):
        receipt = VerificationReceipt(
            action_id="a1", executor_source="github_write_api",
            verifier_source="github_write_api", executor_principal="autopilot",
            verifier_principal="autopilot", executor_implementation="writer-v1",
            verifier_implementation="writer-v1", verifier_read_only=True,
            verification_status=EvidenceStatus.OBSERVED,
            verification_evidence_id="ev-2", observed_after="read", expected_after="read",
        )
        self.assertFalse(verify_receipt(receipt)[0])

    def test_independent_verification_requires_evidence(self):
        receipt = VerificationReceipt(
            action_id="a1", executor_source="github_write_api",
            verifier_source="github_contents_api", executor_principal="autopilot",
            verifier_principal="readonly-auditor", executor_implementation="writer-v1",
            verifier_implementation="reader-v1", verifier_read_only=True,
            verification_status=EvidenceStatus.OBSERVED,
            verification_evidence_id="ev-2", observed_after="read", expected_after="read",
            artifact_change=True,
        )
        self.assertFalse(verify_receipt(receipt)[0])

    def test_distinct_source_but_same_principal_is_not_independent(self):
        receipt = VerificationReceipt(
            action_id="a1", executor_source="github_write_api",
            verifier_source="github_contents_api", executor_principal="same-agent",
            verifier_principal="same-agent", executor_implementation="writer-v1",
            verifier_implementation="reader-v1", verifier_read_only=True,
            verification_status=EvidenceStatus.OBSERVED,
            verification_evidence_id="ev-2", observed_after="read", expected_after="read",
        )
        self.assertFalse(verify_receipt(receipt)[0])

    def test_verifier_must_be_read_only(self):
        receipt = VerificationReceipt(
            action_id="a1", executor_source="github_write_api",
            verifier_source="git_read_api", executor_principal="autopilot",
            verifier_principal="auditor", executor_implementation="writer-v1",
            verifier_implementation="reader-v1", verifier_read_only=False,
            verification_status=EvidenceStatus.OBSERVED,
            verification_evidence_id="ev-2", observed_after="read", expected_after="read",
        )
        self.assertFalse(verify_receipt(receipt)[0])

    def test_valid_independent_verification(self):
        receipt = VerificationReceipt(
            action_id="a1", executor_source="github_write_api",
            verifier_source="github_contents_api", executor_principal="autopilot",
            verifier_principal="readonly-auditor", executor_implementation="writer-v1",
            verifier_implementation="reader-v1", verifier_read_only=True,
            verification_status=EvidenceStatus.OBSERVED,
            verification_evidence_id="ev-2", observed_after="read", expected_after="read",
            artifact_change=True, after_sha="b" * 40,
        )
        self.assertTrue(verify_receipt(receipt)[0])

    def test_fsm_rejects_illegal_transition(self):
        fsm = GovernorFSM()
        with self.assertRaises(InvalidTransition):
            fsm.advance("execution_complete")

    def test_fsm_ledger_is_append_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger" / "events.jsonl"
            fsm = GovernorFSM(path, run_id="run-test-001")
            fsm.advance("start")
            fsm.advance("inventory_complete")
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 2)
            self.assertEqual([row["sequence"] for row in rows], [1, 2])
            self.assertEqual(rows[-1]["to"], "OBSERVE")
            self.assertEqual({row["run_id"] for row in rows}, {"run-test-001"})
            self.assertTrue(all(row["recorded_at"].endswith("Z") for row in rows))


if __name__ == "__main__":
    unittest.main(verbosity=2)
