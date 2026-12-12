"""发布质量门禁指标：XML 抽取、硬规则检出与制度引用回查。

G1 要求发票号码与日期完全匹配；G2 要求违规召回率至少 95%、干净单误拦率至多 5%；
G3 要求制度引用泄漏数为零。
"""
from __future__ import annotations

from typing import Any

from ..policy import PolicyBook


def compute_g1_xml_metrics(
    gold_rows: list[dict[str, Any]],
    pred_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """按文件对齐金标与预测，统计发票号码和日期的精确匹配率。"""
    n_samples = len(gold_rows)
    pred_by_file = {str(p.get("file")): p for p in pred_rows}

    exact_matches = 0
    for idx, gold in enumerate(gold_rows):
        file_key = str(gold.get("file"))
        pred = pred_by_file.get(file_key)
        # 文件名未匹配时，使用同序号预测。
        if pred is None and idx < len(pred_rows):
            pred = pred_rows[idx]

        if pred is not None:
            inv_match = str(pred.get("invoice_number")) == str(gold.get("invoice_number"))
            date_match = str(pred.get("issue_date")) == str(gold.get("issue_date"))
            if inv_match and date_match:
                exact_matches += 1

    exact_match_rate = exact_matches / max(n_samples, 1)
    passed = bool(n_samples > 0 and exact_match_rate == 1.0)

    return {
        "n_samples": n_samples,
        "exact_matches": exact_matches,
        "exact_match_rate": round(exact_match_rate, 4),
        "passed": passed,
    }


def compute_g2_rule_metrics(
    gold_rows: list[dict[str, Any]],
    verdicts: list[dict[str, Any]],
) -> dict[str, Any]:
    """按报销单 ID 统计违规拦截召回率、干净单误拦率与四态匹配率。"""
    preds_by_id = {str(v.get("claim_id")): v for v in verdicts}

    gold_blocks = [g for g in gold_rows if g.get("expected_status") == "BLOCK"]
    gold_cleans = [g for g in gold_rows if g.get("expected_status") == "PASS"]

    # 金标 BLOCK 单据中实际被拦截的比例。
    blocked_count = sum(
        1
        for g in gold_blocks
        if preds_by_id.get(str(g.get("claim_id")), {}).get("status") == "BLOCK"
    )
    hard_block_recall = blocked_count / max(len(gold_blocks), 1)

    # 金标 PASS 单据中实际被拦截的比例。
    false_blocked_count = sum(
        1
        for g in gold_cleans
        if preds_by_id.get(str(g.get("claim_id")), {}).get("status") == "BLOCK"
    )
    clean_false_block_rate = false_blocked_count / max(len(gold_cleans), 1)

    # 全部单据的四态匹配率。
    status_exact_matches = sum(
        1
        for g in gold_rows
        if preds_by_id.get(str(g.get("claim_id")), {}).get("status") == g.get("expected_status")
    )
    status_exact_accuracy = status_exact_matches / max(len(gold_rows), 1)

    passed = bool(hard_block_recall >= 0.95 and clean_false_block_rate <= 0.05)

    return {
        "total_claims": len(gold_rows),
        "gold_blocks": len(gold_blocks),
        "detected_blocks": blocked_count,
        "hard_block_recall": round(hard_block_recall, 4),
        "gold_cleans": len(gold_cleans),
        "false_blocks": false_blocked_count,
        "clean_false_block_rate": round(clean_false_block_rate, 4),
        "status_exact_accuracy": round(status_exact_accuracy, 4),
        "status_exact_matches": status_exact_matches,
        "passed": passed,
    }


def compute_g3_citation_metrics(
    verdicts: list[dict[str, Any]],
    policy_book: PolicyBook,
) -> dict[str, Any]:
    """逐条核对制度条款与引用原文，统计引用回查率和泄漏数。"""
    total_findings = 0
    verified_findings = 0
    hallucination_leaks = 0

    for v in verdicts:
        for finding in v.get("findings", []):
            total_findings += 1
            cid = str(finding.get("policy_clause_id", "")).lstrip("§").strip()
            quote = str(finding.get("policy_quote", ""))

            # 条款须存在，引用须为该条款原文的精确子串。
            if policy_book.quote_ok(cid, quote):
                verified_findings += 1
            else:
                hallucination_leaks += 1

    grounding_rate = (verified_findings / max(total_findings, 1)) if total_findings else 1.0
    passed = bool(hallucination_leaks == 0)

    return {
        "total_findings": total_findings,
        "verified_findings": verified_findings,
        "hallucination_leaks": hallucination_leaks,
        "grounding_rate": round(grounding_rate, 4),
        "passed": passed,
    }
