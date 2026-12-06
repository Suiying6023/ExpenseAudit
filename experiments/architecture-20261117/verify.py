"""Recompute published historical summaries without network calls or file writes."""

import json
from decimal import Decimal
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def check_usage(arm):
    usage = arm["usage"]
    check(
        usage["prompt_tokens"] + usage["completion_tokens"] == usage["total_tokens"],
        "Prompt and completion usage do not sum to total_tokens",
    )
    check(arm["calls"] in (0, 1), "Unexpected historical call count")
    if arm["calls"] == 0:
        check(usage["total_tokens"] == 0, "Short-circuit row has model usage")


def verify():
    cases = read_json(HERE / "cases.json")
    results = read_json(HERE / "results.json")
    ablation = read_json(HERE / "retrieval-ablation.json")
    offline = read_json(HERE / "offline-checks.json")
    gates = read_json(ROOT / "eval/reports/gates_main.json")
    rows = results["rows"]
    check(len(cases) == len(rows) == 6, "Expected six diagnostic cases")
    check([c["name"] for c in cases] == [r["case"] for r in rows], "Case order differs")
    for case, row in zip(cases, rows):
        check(case["expected_status"] == row["expected"], "Expected status differs")
    totals = {}
    for arm in ("direct", "layered"):
        for row in rows:
            check_usage(row[arm])
        total = {
            "matched": sum(row[arm]["status"] == row["expected"] for row in rows),
            "cases": len(rows),
            "calls": sum(row[arm]["calls"] for row in rows),
            "seconds": sum((row[arm]["seconds"] for row in rows), Decimal(0)),
            "total_tokens": sum(row[arm]["usage"]["total_tokens"] for row in rows),
        }
        check(total == results[arm], f"{arm} summary differs from per-case records")
        totals[arm] = total
        print(
            f"{arm}: {total['matched']}/{total['cases']} matched; "
            f"{total['calls']} calls; {total['total_tokens']} tokens; "
            f"{total['seconds']:.3f} seconds"
        )
    check(totals["direct"]["matched"] == 5, "Unexpected direct match count")
    check(totals["layered"]["matched"] == 6, "Unexpected layered match count")
    for metric in ("total_tokens", "seconds"):
        reduction = (Decimal(totals["direct"][metric]) - Decimal(totals["layered"][metric]))
        reduction /= Decimal(totals["direct"][metric])
        print(f"{metric} reduction: {reduction * 100:.2f}%")

    baseline = next(row["direct"] for row in rows if row["case"] == ablation["case"])
    comparison = ablation["input_comparison"]
    check(results["model"] == ablation["model"], "Model identifiers differ")
    check(ablation["before"] == baseline["status"] == "PASS", "Unexpected baseline")
    check(ablation["after"]["status"] == "BLOCK", "Unexpected ablation status")
    check(comparison["changed_user_fields"] == ["policies"], "Unexpected input changes")
    for key in ("same_system_message", "same_non_policy_user_fields", "existing_policies_unchanged"):
        check(comparison[key] is True, f"Source comparison did not confirm {key}")
    before_ids = comparison["before_policy_ids"]
    after_ids = comparison["after_policy_ids"]
    check(len(before_ids) == len(set(before_ids)) == 12, "Expected 12 distinct clauses")
    check("ENT-08" not in before_ids, "Baseline already includes ENT-08")
    check(after_ids == before_ids + ["ENT-08"], "Unexpected added policy")
    check(comparison["added_policy"]["clause_id"] == "ENT-08", "Wrong added clause")
    check_usage(ablation["after"])
    check(ablation["after"]["calls"] == 1, "Expected one extra request")
    check(ablation["after"]["usage"]["total_tokens"] == 3637, "Ablation usage differs")
    check(ablation["after"]["seconds"] == Decimal("10.669"), "Ablation timing differs")
    print("ablation: PASS -> BLOCK; 1 extra call; 3637 tokens; 10.669 seconds")

    check([c["case"] for c in offline["cases"]] == [r["case"] for r in rows], "Offline cases differ")
    for case, recorded in zip(cases, offline["cases"]):
        check(recorded["retrieved"] == before_ids, "Historical retrieval list differs")
        expected_rules = [case["expected_rule"]] if case["expected_status"] == "BLOCK" else []
        check(recorded["hard_rules"] == expected_rules, "Historical hard rules differ")
    for key in ("fake_quote_rejected", "irrelevant_real_quote_passes", "idempotent_replay"):
        check(offline[key] is True, f"Historical check differs: {key}")
    print("offline history: 6 rule/retrieval records and 3 recorded checks consistent")

    check(gates["n_claims"] == 120 and gates["llm_calls"] == 0, "Unexpected evaluation scope")
    g1, g2, g3 = (gates[key] for key in ("G1_extraction", "G2_hard_rules", "G3_citation_grounding"))
    pairs = [
        (g1["exact_matches"], g1["n_samples"], g1["exact_match_rate"]),
        (g2["detected_blocks"], g2["gold_blocks"], g2["hard_block_recall"]),
        (g2["false_blocks"], g2["gold_cleans"], g2["clean_false_block_rate"]),
        (g2["status_exact_matches"], gates["n_claims"], g2["status_exact_accuracy"]),
        (g3["verified_findings"], g3["total_findings"], g3["grounding_rate"]),
    ]
    for matched, total, rate in pairs:
        check(round(Decimal(matched) / total, 4) == Decimal(rate), "Aggregate rate differs")
    check((g1["exact_matches"], g1["n_samples"]) == (20, 20), "XML aggregate differs")
    check((g2["detected_blocks"], g2["gold_blocks"]) == (61, 64), "Block aggregate differs")
    check((g2["false_blocks"], g2["gold_cleans"]) == (0, 40), "Clean aggregate differs")
    check((g3["verified_findings"], g3["total_findings"]) == (192, 192), "Citation aggregate differs")
    check(g3["hallucination_leaks"] == 0, "Unexpected failed citation count")
    for key, matched, total in (
        ("required_policy_binding", 515, 515),
        ("hotel_standard_lookup", 120, 120),
        ("hard_rule_id_recall", 68, 72),
    ):
        check(gates[key] == {"matched": matched, "total": total}, f"{key} differs")
    check(gates["pending_supplement_claims"] == 120, "Pending count differs")
    check(g2["status_exact_matches"] == 61, "Status match count differs")
    check(gates["final_status_counts"] == {"BLOCK": 61, "HUMAN_REVIEW": 59, "PASS": 0, "WARN": 0}, "Final status counts differ")
    check(sum(gates["reference_status_counts"].values()) == 120, "Reference counts differ")
    check(g1["passed"] and g2["passed"] and g3["passed"] and gates["all_passed"], "Recorded gate failed")
    check(g1["exact_match_rate"] == 1 and g2["hard_block_recall"] >= Decimal("0.95") and g2["clean_false_block_rate"] <= Decimal("0.05") and g3["hallucination_leaks"] == 0, "Gate threshold not met")
    print("120-claim aggregates: 61/64 blocks; 0/40 false blocks; 68/72 rule IDs;")
    print("192/192 citations; 515/515 clause pairs; 61/120 status matches;")
    print("59/120 human review; 120/120 pending supplements; 120/120 city lookups")
    print("PASS: published historical arithmetic and consistency checks; no model or claim rerun.")


if __name__ == "__main__":
    verify()
