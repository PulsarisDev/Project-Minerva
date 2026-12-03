from minerva.compute.acceptance import assess_output
from minerva.compute.models import Claim, EvidenceSummary


def test_symbolic_equivalence_does_not_upgrade_numeric_upstream_claim():
    upstream = EvidenceSummary.model_validate({
        "basis": "verification_passed", "acceptance_status": "accepted",
        "policy_version": "minerva.acceptance/1", "check_refs": ["sample-check"],
        "claims": [{"claim_id": "claim-1", "proposition": {"sym": "sym_x"},
                    "assumptions": [], "evidence_kind": "numeric", "scope": "sampled",
                    "depends_on": [], "independent_check_refs": ["sample-check"]}],
    })
    local = Claim(
        claim_id="equality", proposition={"port": "result", "relation": "equivalent"},
        assumptions=[], evidence_kind="symbolic", scope="operator_relation",
        depends_on=["claim-1"], independent_check_refs=["equality-check"],
    )
    acceptance, support = assess_output(
        check_status="passed", evidence_kind="symbolic", generated_status="satisfiable",
        solver_outcome="computed", check_ids=["equality-check"], upstream=[upstream],
        local_claim=local,
    )
    assert acceptance.status == "accepted"
    assert acceptance.check_ids == ["equality-check"]
    assert support.claims[0].evidence_kind == "numeric"
    assert support.claims[0].scope == "sampled"
    assert support.claims[1].evidence_kind == "symbolic"
    assert support.claims[1].scope == "operator_relation"
    assert all(claim.scope != "global" for claim in support.claims)
    assert support.check_refs == ["sample-check", "equality-check"]


def test_unknown_generated_condition_cannot_be_accepted():
    acceptance, support = assess_output(
        check_status="passed", evidence_kind="symbolic", generated_status="unknown",
        solver_outcome="computed", check_ids=["check-1"], upstream=[],
    )
    assert acceptance.status == "needs_review"
    assert support is None
