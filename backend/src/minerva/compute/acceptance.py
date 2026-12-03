"""Pure, versioned assessment of one mathematical output."""

from __future__ import annotations

from minerva.compute.models import Acceptance, Claim, EvidenceSummary


def assess_output(
    *, check_status: str, evidence_kind: str, generated_status: str,
    solver_outcome: str, check_ids: list[str], upstream: list[EvidenceSummary],
    local_claim: Claim | None = None,
) -> tuple[Acceptance, EvidenceSummary | None]:
    if check_status == "failed" or generated_status == "inconsistent":
        status = "rejected"
    elif (check_status == "passed" and evidence_kind in {"symbolic", "numeric"}
          and generated_status == "satisfiable" and solver_outcome in {"computed", "empty_solution_set"}):
        status = "accepted"
    else:
        status = "needs_review"
    acceptance = Acceptance(
        status=status, basis="verification_passed", policy_version="minerva.acceptance/1",
        check_ids=check_ids,
    )
    if not upstream and (local_claim is None or status != "accepted"):
        return acceptance, None
    claims = [claim for evidence in upstream for claim in evidence.claims]
    if local_claim is not None and status == "accepted":
        claims.append(local_claim)
    refs = list(dict.fromkeys([ref for evidence in upstream for ref in evidence.check_refs] + check_ids))
    support = EvidenceSummary(
        basis="inherited_with_local_verification", acceptance_status=status,
        policy_version="minerva.acceptance/1", claims=claims, check_refs=refs,
    )
    return acceptance, support
