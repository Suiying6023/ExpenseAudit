"""Stage 4 黑盒验收测试：四态幂等流水线 `pipeline.py` + 三道闸指标公式 `eval/metrics.py`。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from expense_audit.ledger import AuditLedger
from expense_audit.llm_client import ResilientLLMClient
from expense_audit.policy import load_policy


class TestStage4Metrics:
    @pytest.fixture(autouse=True)
    def _load_metrics(self):
        self.metrics = pytest.importorskip(
            "eval.metrics",
            reason="缺少 eval.metrics",
        )
        self.book = load_policy()

    @pytest.mark.parametrize("detected,false_blocks,passed", [
        (19, 1, True),
        (18, 1, False),
        (19, 2, False),
    ])
    def test_g2_recall_and_false_block_thresholds(self, detected, false_blocks, passed):
        gold = [{"claim_id": str(i), "expected_status": "BLOCK" if i < 20 else "PASS"}
                for i in range(40)]
        predictions = [
            {"claim_id": str(i),
             "status": "BLOCK" if i < detected or 20 <= i < 20 + false_blocks else "PASS"}
            for i in range(40)
        ]
        result = self.metrics.compute_g2_rule_metrics(gold, predictions)
        assert result["passed"] is passed

    def test_g1_g2_g3_metric_denominators_and_gates(self):
        # G1
        g1 = self.metrics.compute_g1_xml_metrics(
            [{"file": "a.xml", "invoice_number": "123", "issue_date": "2026-09-08"}],
            [{"file": "a.xml", "invoice_number": "123", "issue_date": "2026-09-08"}],
        )
        assert g1["exact_match_rate"] == 1.0 and g1["passed"] is True

        # G2: 2 张金标 BLOCK 全拦住，2 张金标 PASS 零误拦
        gold = [
            {"claim_id": "1", "expected_status": "BLOCK"},
            {"claim_id": "2", "expected_status": "BLOCK"},
            {"claim_id": "3", "expected_status": "PASS"},
            {"claim_id": "4", "expected_status": "PASS"},
        ]
        preds = [
            {"claim_id": "1", "status": "BLOCK", "findings": []},
            {"claim_id": "2", "status": "BLOCK", "findings": []},
            {"claim_id": "3", "status": "PASS", "findings": []},
            {"claim_id": "4", "status": "WARN", "findings": []},  # 提示但不算误 BLOCK
        ]
        g2 = self.metrics.compute_g2_rule_metrics(gold, preds)
        assert g2["hard_block_recall"] == 1.0
        assert g2["clean_false_block_rate"] == 0.0
        assert g2["passed"] is True

        # G3: 混入 1 条伪造引用必须使 passed == False
        bad_verdicts = [
            {
                "claim_id": "1",
                "status": "WARN",
                "findings": [
                    {
                        "policy_clause_id": "ENT-05",
                        "policy_quote": "这句根本不在制度原文里",
                    }
                ],
            }
        ]
        g3_bad = self.metrics.compute_g3_citation_metrics(bad_verdicts, self.book)
        assert g3_bad["hallucination_leaks"] == 1
        assert g3_bad["passed"] is False


class TestStage4Pipeline:
    @pytest.fixture(autouse=True)
    def _load_pipeline(self):
        self.schemas = pytest.importorskip(
            "expense_audit.schemas",
            reason="缺少 expense_audit.schemas",
        )
        self.pipeline = pytest.importorskip(
            "expense_audit.pipeline",
            reason="缺少 expense_audit.pipeline",
        )

    def test_pipeline_clean_claim_idempotency_and_second_submission_r3_block(self):
        """验证：
        1. 正常报销单首次通过（PASS）；
        2. 同一 Idempotency-Key 重放返回相同 PASS（不触发自我查重误杀！）；
        3. 换一张新报销单复用同一张数电票 XML -> 被台账 R3 精准 BLOCK！
        """
        raw_claim = {
            "claim_id": "C-E2E-01",
            "submitted_at": "2026-09-15",
            "company": {"name": "杭州云栖智能科技有限公司", "tax_id": "91330106MA2H8XQK3T"},
            "employee": {"employee_id": "E100", "name": "王磊", "level": "director", "department": "研发"},
            "trip": {
                "origin_city": "上海",
                "destination_city": "杭州",
                "start_date": "2026-09-07",
                "end_date": "2026-09-09",
                "purpose": "赴杭州总部参加架构评审会议",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "848.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "",
                }
            ],
            "claimed_total": "848.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "einvoice_xml/01_normal_hotel_hangzhou.xml"},
                {"att_id": "F1", "kind": "hotel_folio", "line_id": "L1",
                 "file": str(ROOT / "tests" / "fixtures" / "hotel_folio.txt")},
            ],
        }
        no_soft_llm = ResilientLLMClient(
            transport=lambda _p: {"choices": [{"message": {"role": "assistant", "content": '{"findings": []}'}}]}
        )
        ledger = AuditLedger(":memory:")
        c1 = self.schemas.ExpenseClaim.model_validate(raw_claim)

        v1 = self.pipeline.audit_claim(
            c1,
            ledger=ledger,
            idempotency_key="idem-e2e-1",
            data_root=ROOT / "data" / "synthetic",
            llm_client=no_soft_llm,
        )
        assert v1.status == self.schemas.AuditStatus.PASS

        # 相同 Idempotency-Key 幂等重放：仍是 PASS
        v1_replay = self.pipeline.audit_claim(
            c1,
            ledger=ledger,
            idempotency_key="idem-e2e-1",
            data_root=ROOT / "data" / "synthetic",
            llm_client=no_soft_llm,
        )
        assert v1_replay.status == self.schemas.AuditStatus.PASS

        # 另一张报销单偷拿同一张 01_normal_hotel_hangzhou.xml 重复报销 -> R3 BLOCK！
        c2 = self.schemas.ExpenseClaim.model_validate({**raw_claim, "claim_id": "C-E2E-02"})
        v2 = self.pipeline.audit_claim(
            c2,
            ledger=ledger,
            idempotency_key="idem-e2e-2",
            data_root=ROOT / "data" / "synthetic",
            llm_client=no_soft_llm,
        )
        assert v2.status == self.schemas.AuditStatus.BLOCK
        assert any(f.rule_id == "R3" for f in v2.findings)
