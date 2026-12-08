"""Explicit execution policy; productivity estimates never replace integrity checks."""
STRICT = "pilot_pass"
EXHAUST = "exhaust_pool_until_goal"
POLICIES = (STRICT, EXHAUST)
SOFT_REASONS = {
    "raw_productivity_below_7_per_repository",
    "conservative_selected_projection_insufficient; stratified_pilot_or_more_evidence_required",
}


def gate_allowed(gate, policy=STRICT):
    if policy not in POLICIES:
        raise ValueError("unknown expansion execution policy")
    reasons = gate.get("reasons")
    if not isinstance(reasons, list):
        return False
    return ((gate.get("decision") == "PASS" and not reasons)
            or (policy == EXHAUST and gate.get("decision") == "HOLD"
                and bool(reasons) and set(reasons) <= SOFT_REASONS))


def batch_size_allowed(count, policy=STRICT):
    return type(count) is int and (1 if policy == EXHAUST else 50) <= count <= 100


def available_repositories(ranked, old_ids, old_names, excluded, policy=STRICT):
    if policy not in POLICIES:
        raise ValueError("unknown expansion execution policy")
    return [r for r in ranked
            if r["status"] not in ("FAILED", "REJECTED", "ALREADY_PROCESSED", "RUNNING")
            and r.get("tier") != "Excluded"
            and (policy == EXHAUST or (r["pilot_eligible"] and r["tier"] in ("A", "B", "C")
                                      and r["status"] != "PARTIAL"))
            and str(r["repo_id"]) not in old_ids and r["repo"].lower() not in old_names
            and not excluded.matches(r["repo_id"], r["repo"])]
