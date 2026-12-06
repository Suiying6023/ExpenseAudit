"""Validate clause identifiers, quoted substrings and allowed soft-finding severity. This does not validate semantic relevance."""
from __future__ import annotations

from ..policy import PolicyBook, load_policy
from ..schemas import AuditStatus, RuleFinding
from .policy_rag import CandidateSoftFinding

FALLBACK_CLAUSE_ID = "531-25"
FALLBACK_QUOTE = "财务部门应当严格按规定审核差旅费开支"


def verify_soft_candidates(
    candidates: list[CandidateSoftFinding],
    policy_book: PolicyBook | None = None,
) -> list[RuleFinding]:
    """【中文逻辑】核验 L3 软规则候选结论：精确子串回查与安全降级。

    参数：
        candidates: L3 模型或智能体输出的待验真软规则列表
        policy_book: 制度知识库（默认加载本地差旅制度）

    返回：
        list[RuleFinding]: 经过验真转正或安全降级转人工的正式审计检出项列表
    """
    book = policy_book or load_policy()
    verified_findings: list[RuleFinding] = []

    for cand in candidates:
        cid = cand.policy_clause_id.lstrip("§").strip()
        quote = cand.policy_quote.strip() if cand.policy_quote else ""

        # 【中文逻辑】双重条件判断：
        # 1. 严重程度必须合法且在软规则权限内（只能是 WARN 或 HUMAN_REVIEW，不得越权 BLOCK）；
        # 2. 制度引用必须是指定条款正文的精确子串（通过 book.quote_ok 逐字核验）。
        is_severity_valid = cand.severity in ("WARN", "HUMAN_REVIEW")
        is_quote_valid = book.quote_ok(cid, quote)

        if is_severity_valid and is_quote_valid:
            # 【中文逻辑】验真通过：原汁原味转正为正式 L3_SOFT 审计结论
            verified_findings.append(
                RuleFinding(
                    rule_id=cand.rule_id,
                    layer="L3_SOFT",
                    severity=AuditStatus(cand.severity),
                    policy_clause_id=cid,
                    policy_quote=quote,
                    message=cand.message,
                )
            )
        else:
            # 【中文逻辑】验真失败（条款号不存在、大模型胡编乱造、擅自改写原文、或越权发 BLOCK）：
            # 绝不能静默放行！必须生成一条转人工复核结论，锚定合法条款 §531-25
            verified_findings.append(
                RuleFinding(
                    rule_id="G3_QUOTE_REJECTED",
                    layer="L3_VERIFIER",
                    severity=AuditStatus.HUMAN_REVIEW,
                    policy_clause_id=FALLBACK_CLAUSE_ID,
                    policy_quote=FALLBACK_QUOTE,
                    message=(
                        f"拦截未通过制度原文精确回查的软规则引用"
                        f"（模型原声称条款={cand.policy_clause_id!r}），降级人工复核: {cand.message}"
                    ),
                )
            )

    return verified_findings
