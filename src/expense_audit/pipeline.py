"""L4 端到端预审流水线：串联 L1 抽取、L2 硬规则、L3 软核验与四态裁决。

核心约束：
- 幂等执行：携带 `ledger` 和 `idempotency_key` 时，同键已完成直接回放，异常记录 `FAILED` 允许重试；
- 硬规则短路：L2 命中 `BLOCK` 直接跳过 L3 模型调用；
- 最终状态按 `BLOCK > HUMAN_REVIEW > WARN > PASS` 合成并登记发票查重台账。
"""
from __future__ import annotations

from pathlib import Path

from .extractors.einvoice_xml import parse_einvoice_xml
from .extractors.receipt_ocr import extract_receipt_image
from .ledger import AuditLedger
from .llm_client import ResilientLLMClient
from .rag_soft.policy_rag import SoftRuleAgent
from .rag_soft.verifier import verify_soft_candidates
from .rules.hard_rules import evaluate_hard_rules
from .schemas import (
    AttachmentDoc,
    AuditStatus,
    AuditVerdict,
    ExpenseCategory,
    ExpenseClaim,
    MissingMaterial,
    RuleFinding,
)

DEFAULT_DATA_ROOT = Path(__file__).resolve().parents[2] / "data" / "synthetic"


def audit_claim(
    claim: ExpenseClaim,
    *,
    ledger: AuditLedger | None = None,
    idempotency_key: str | None = None,
    data_root: str | Path | None = None,
    llm_client: ResilientLLMClient | None = None,
    enable_soft_rules: bool = True,
    material_version: int = 1,
) -> AuditVerdict:
    """对单张报销单执行 L1–L4 预审并返回最终裁决。"""
    if ledger is not None and idempotency_key is not None:
        state = ledger.acquire_or_replay(
            idempotency_key,
            claim.claim_id,
            claim_payload=claim.model_dump(mode="json"),
            material_version=material_version,
        )
        if state.state == "DONE" and state.verdict is not None:
            return AuditVerdict.model_validate(state.verdict)
        idempotency_key = state.idempotency_key

    base_dir = Path(data_root) if data_root else DEFAULT_DATA_ROOT
    attachments_map: dict[str, AttachmentDoc] = {}
    findings: list[RuleFinding] = []
    pending_materials: list[MissingMaterial] = []
    folio_ids: set[str] = set()
    soft_rules_status = "disabled"

    try:
        # L1：附件解析（数电票 XML / 票据 OCR / 酒店水单）
        for att_ref in claim.attachments:
            file_path = Path(att_ref.file)
            if not file_path.is_absolute():
                file_path = base_dir / att_ref.file

            # 水单只作为附件完整性证据，不参与发票金额加总或重复票据登记
            if att_ref.kind == "hotel_folio":
                if file_path.is_file() and file_path.stat().st_size > 0:
                    folio_ids.add(att_ref.att_id)
                continue

            if att_ref.kind == "einvoice_xml":
                doc = parse_einvoice_xml(file_path)
            elif att_ref.kind == "receipt_image":
                doc = extract_receipt_image(file_path, llm_client=llm_client or ResilientLLMClient())
            else:
                doc = parse_einvoice_xml(file_path)

            attachments_map[att_ref.att_id] = doc

            if doc.confidence < 0.8:
                findings.append(
                    RuleFinding(
                        rule_id="L1_LOW_CONF",
                        layer="L3_VERIFIER",
                        severity=AuditStatus.HUMAN_REVIEW,
                        policy_clause_id="531-25",
                        policy_quote="财务部门应当严格按规定审核差旅费开支",
                        message=(
                            f"附件 {att_ref.att_id} 抽取置信度 {doc.confidence:.2f} "
                            f"低于安全阈值 0.80（存在金额幻觉或模糊），转人工复核"
                        ),
                    )
                )

        # L2：确定性硬规则（R1–R8）与酒店水单完整性核查
        hard_findings = evaluate_hard_rules(claim, attachments_map, ledger=ledger)
        findings.extend(hard_findings)

        for line in claim.expense_lines:
            if line.category != ExpenseCategory.hotel:
                continue
            linked = set(line.attachment_ids) | {
                att.att_id for att in claim.attachments if att.line_id == line.line_id
            }
            if not linked.intersection(folio_ids):
                pending_materials.append(
                    MissingMaterial(
                        line_id=line.line_id,
                        kind="hotel_folio",
                        description="请补充酒店水单（结账单）",
                    )
                )
                findings.append(
                    RuleFinding(
                        rule_id="S5",
                        layer="L3_MATERIALS",
                        severity=AuditStatus.HUMAN_REVIEW,
                        policy_clause_id="ENT-06",
                        policy_quote="住宿费报销须同时提供住宿费发票与酒店水单（结账单）",
                        message=f"住宿费用行 {line.line_id} 缺少酒店水单（结账单），待补件后续审",
                    )
                )

        # L3：硬规则无 BLOCK 时才进入软规则核查
        has_hard_block = any(f.severity == AuditStatus.BLOCK for f in hard_findings)
        if has_hard_block:
            soft_rules_status = "skipped_hard_block"

        if not has_hard_block and enable_soft_rules:
            if llm_client is not None:
                soft_agent = SoftRuleAgent(llm_client, max_steps=3)
                soft_result = soft_agent.evaluate(claim.model_dump(mode="json"))
                soft_rules_status = "degraded" if soft_result.degraded_to_human else "completed"

                if soft_result.degraded_to_human:
                    findings.append(
                        RuleFinding(
                            rule_id="L3_DEGRADED",
                            layer="L3_VERIFIER",
                            severity=AuditStatus.HUMAN_REVIEW,
                            policy_clause_id="531-25",
                            policy_quote="财务部门应当严格按规定审核差旅费开支",
                            message=soft_result.degrade_reason or "L3 软规则通道异常，降级人工复核",
                        )
                    )

                if soft_result.candidates:
                    verified_soft = verify_soft_candidates(soft_result.candidates)
                    findings.extend(verified_soft)
            else:
                soft_rules_status = "unavailable"
                findings.append(
                    RuleFinding(
                        rule_id="L3_UNAVAILABLE",
                        layer="L3_VERIFIER",
                        severity=AuditStatus.HUMAN_REVIEW,
                        policy_clause_id="531-25",
                        policy_quote="财务部门应当严格按规定审核差旅费开支",
                        message="未配置可用模型客户端，软规则尚未审核，请人工复核",
                    )
                )

        # L4：四态合成（BLOCK > HUMAN_REVIEW > WARN > PASS）
        if any(f.severity == AuditStatus.BLOCK for f in findings):
            final_status = AuditStatus.BLOCK
        elif any(f.severity == AuditStatus.HUMAN_REVIEW for f in findings):
            final_status = AuditStatus.HUMAN_REVIEW
        elif any(f.severity == AuditStatus.WARN for f in findings):
            final_status = AuditStatus.WARN
        else:
            final_status = AuditStatus.PASS

        verdict = AuditVerdict(
            claim_id=claim.claim_id,
            status=final_status,
            findings=findings,
            idempotency_key=idempotency_key,
            material_version=material_version,
            pending_materials=pending_materials,
            workflow_status="PENDING_SUPPLEMENT" if pending_materials else "REVIEWED",
            soft_rules_status=soft_rules_status,
        )

        if ledger is not None:
            for doc in attachments_map.values():
                ledger.register_invoice(
                    claim.claim_id,
                    invoice_number=doc.invoice_number,
                    file_sha256=doc.file_sha256,
                )
            if idempotency_key is not None:
                ledger.mark_done(idempotency_key, verdict.model_dump(mode="json"))

        return verdict

    except Exception as exc:
        if ledger is not None and idempotency_key is not None:
            ledger.mark_failed(idempotency_key, str(exc))
        raise
