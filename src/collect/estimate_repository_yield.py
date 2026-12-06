"""Capped beta-binomial posterior predictions for observed, bounded PR evidence."""
import math

VERSION = "capped-beta-binomial-v1"


def predictive(n, k, accepted, remaining, quota=10):
    if (not all(isinstance(v, int) for v in (n, k, accepted, remaining, quota))
            or not 0 <= k <= n or not 0 <= accepted <= quota or not 0 <= remaining <= 200):
        raise ValueError("invalid yield evidence")
    alpha, beta = k+1, n-k+1
    logs = [math.lgamma(remaining+1)-math.lgamma(x+1)-math.lgamma(remaining-x+1)
            +math.lgamma(x+alpha)+math.lgamma(remaining-x+beta)-math.lgamma(remaining+alpha+beta)
            -math.lgamma(alpha)-math.lgamma(beta)+math.lgamma(alpha+beta)
            for x in range(remaining+1)]
    offset = max(logs); weights = [math.exp(v-offset) for v in logs]; total = sum(weights)
    probabilities = [w/total for w in weights]
    expected = sum(min(quota, accepted+x)*p for x, p in enumerate(probabilities))
    def quantile(level):
        cumulative = 0
        for x, probability in enumerate(probabilities):
            cumulative += probability
            if cumulative >= level:
                return min(quota, accepted+x)
        return quota
    return {"mean": max(accepted, min(quota, expected)), "q10": quantile(.1), "q90": quantile(.9)}


def estimate(row, selected_yield=202/1640, minimum_evidence=5):
    n, k, a = (int(row.get(key, 0)) for key in ("linked_prs_checked", "successful_prs", "accepted_unique"))
    if not 0 <= k <= n or not 0 <= a <= 10:
        raise ValueError("invalid successful PR / accepted issue counts")
    exhausted = bool(row.get("scope_exhausted"))
    sufficient = a == 10 or exhausted or (n >= minimum_evidence and row.get("M_mid") is not None)
    sensitivity = {}
    for label in ("low", "mid", "high"):
        remaining = row.get("M_"+label)
        if a == 10 or exhausted:
            value = {"mean": a, "q10": a, "q90": a}
        elif not sufficient or remaining is None:
            value = {"mean": a, "q10": a, "q90": a}
        else:
            value = predictive(n, k, a, int(remaining))
        sensitivity[label] = value
    point = sensitivity["mid"]
    return {"estimator_version": VERSION, "expected_raw": point["mean"],
            "conservative_raw": max(a, sensitivity["low"]["q10"]),
            "raw_q90": point["q90"], "confirmed_lower_bound": a,
            "expected_selected": point["mean"]*selected_yield,
            "insufficient_evidence": not sufficient, "sensitivity": sensitivity,
            "success_definition": "PR contributes at least one previously unaccepted unique issue; multi-issue PR counts once",
            "assumptions": "bounded observed PRs; one new issue per success; non-IID history and duplicate effects require calibration"}
