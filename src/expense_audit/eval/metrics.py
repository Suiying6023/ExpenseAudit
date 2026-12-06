"""【质量门禁指标层】三道发布质量门禁（G1 / G2 / G3）核心计算指标公式。

本模块定义整个智能审核系统在简历中呈现的全部关键指标计算公式：
- G1 抽取闸（XML Extraction Exact Match）：发票代码、号码与日期 100% 精确匹配率
- G2 硬规则检出闸（Hard Rule Recall & Clean False Block Rate）：
  - 违规单拦截召回率 hard_block_recall >= 95%
  - 干净单误判拦截率 clean_false_block_rate <= 5%
- G3 零伪造引用闸（Hallucination Leaks & Grounding Rate）：
  - 伪造制度泄漏数 hallucination_leaks == 0（硬性零容忍）
  - 制度原文回查率 grounding_rate == 100%

【为什么拒绝报“单一大模型总准确率”？（高频面试答辩考点）】：
1. 样本不均衡刷分陷阱：若数据集中 90% 都是合规干净单，一个什么违规都查不出来的“全放行傻瓜模型”
   总准确率也能高达 90%，但企业会因此遭遇严重的财税违规审计风险！
2. 拆解召回与误伤：必须将“违规单抓取率（Recall）”与“合规单误伤率（False Block Rate）”分别统计，
   证明系统既有“杀伤力”又有“安全性”。
"""
from __future__ import annotations

from typing import Any

from ..policy import PolicyBook


def compute_g1_xml_metrics(
    gold_rows: list[dict[str, Any]],
    pred_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """【中文逻辑】计算 G1 数电票 XML 确定性抽取精确匹配率。

    参数：
        gold_rows: 金标样本列表，每项包含 file, invoice_number, issue_date
        pred_rows: 抽取预测结果列表，每项包含 file, invoice_number, issue_date

    返回：
        dict: 包含 n_samples, exact_matches, exact_match_rate, passed 的统计字典
    """
    n_samples = len(gold_rows)
    pred_by_file = {str(p.get("file")): p for p in pred_rows}

    exact_matches = 0
    for idx, gold in enumerate(gold_rows):
        file_key = str(gold.get("file"))
        pred = pred_by_file.get(file_key)
        # 【中文逻辑】若无法按文件名对齐，且长度一致，则按顺序对齐
        if pred is None and idx < len(pred_rows):
            pred = pred_rows[idx]

        if pred is not None:
            # 【中文逻辑】比对发票号码与开票日期是否完全一致
            inv_match = str(pred.get("invoice_number")) == str(gold.get("invoice_number"))
            date_match = str(pred.get("issue_date")) == str(gold.get("issue_date"))
            if inv_match and date_match:
                exact_matches += 1

    exact_match_rate = exact_matches / max(n_samples, 1)
    # 【中文逻辑】门禁通过条件：数电票抽取必须 100% 精确匹配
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
    """【中文逻辑】计算 G2 硬规则两项核心指标：违规单拦截召回率与合规单误拦截率。

    参数：
        gold_rows: 金标数据行，每项包含 claim_id, expected_status
        verdicts: 流水线实际裁决结果列表，每项包含 claim_id, status

    返回：
        dict: 包含 hard_block_recall, clean_false_block_rate, passed 等的指标字典
    """
    preds_by_id = {str(v.get("claim_id")): v for v in verdicts}

    # 【中文逻辑】分离金标违规单（BLOCK）与金标干净合规单（PASS）
    gold_blocks = [g for g in gold_rows if g.get("expected_status") == "BLOCK"]
    gold_cleans = [g for g in gold_rows if g.get("expected_status") == "PASS"]

    # 1. 违规单拦截召回率（Recall）：金标为 BLOCK 的单子中，系统也判为 BLOCK 的比例
    blocked_count = sum(
        1
        for g in gold_blocks
        if preds_by_id.get(str(g.get("claim_id")), {}).get("status") == "BLOCK"
    )
    hard_block_recall = blocked_count / max(len(gold_blocks), 1)

    # 2. 合规单误伤率（False Block Rate）：金标合规 PASS 的单子中，系统被误判为 BLOCK 的比例
    false_blocked_count = sum(
        1
        for g in gold_cleans
        if preds_by_id.get(str(g.get("claim_id")), {}).get("status") == "BLOCK"
    )
    clean_false_block_rate = false_blocked_count / max(len(gold_cleans), 1)

    # 3. 四态完全一致率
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
    """【中文逻辑】计算 G3 制度引用回查指标：严密统计大模型伪造引用泄漏数。

    参数：
        verdicts: 流水线裁决输出列表，包含各单的 findings
        policy_book: 差旅制度知识库实例

    返回：
        dict: 包含 total_findings, hallucination_leaks, grounding_rate, passed 的统计字典
    """
    total_findings = 0
    verified_findings = 0
    hallucination_leaks = 0

    for v in verdicts:
        for finding in v.get("findings", []):
            total_findings += 1
            cid = str(finding.get("policy_clause_id", "")).lstrip("§").strip()
            quote = str(finding.get("policy_quote", ""))

            # 【中文逻辑】使用 policy_book.quote_ok 对引用的条款与正文子串做精确校验
            if policy_book.quote_ok(cid, quote):
                verified_findings += 1
            else:
                # 【中文逻辑】一旦发现条款不存在或引用不是原文精确子串，记作一次伪造引用泄漏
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
