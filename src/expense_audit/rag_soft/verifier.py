"""L3 软规则引用核验与安全降级。

用确定性代码复核模型给出的软规则候选结论：
1. 调用 `PolicyBook.quote_ok(clause_id, quote)` 在制度原文中做忽略空白的逐字子串比对；
2. 限制软规则权限：只允许输出 `WARN` 或 `HUMAN_REVIEW`，禁止越权输出 `BLOCK`；
3. 任一项不通过（编造条款号、改写原句、空引用或越权）时，不静默丢弃，统一替换为锚定
   `§531-25` 的 `HUMAN_REVIEW` 记录转人工复核。
"""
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
    """核验 L3 软规则候选结论，未通过原文回查或越权的统一降级转人工。"""
    book = policy_book or load_policy()
    verified_findings: list[RuleFinding] = []

    for cand in candidates:
        cid = cand.policy_clause_id.lstrip("§").strip()
        quote = cand.policy_quote.strip() if cand.policy_quote else ""

        is_severity_valid = cand.severity in ("WARN", "HUMAN_REVIEW")
        is_quote_valid = book.quote_ok(cid, quote)

        if is_severity_valid and is_quote_valid:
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
