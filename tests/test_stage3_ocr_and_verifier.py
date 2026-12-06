"""Stage 3 黑盒验收测试：图片 OCR 字段回查 `receipt_ocr.py` + 软规则引用验真 `rag_soft/verifier.py`。"""
from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from expense_audit.llm_client import ResilientLLMClient
from expense_audit.policy import load_policy
from expense_audit.rag_soft.policy_rag import CandidateSoftFinding


class TestStage3Verifier:
    @pytest.fixture(autouse=True)
    def _load_verifier(self):
        self.schemas = pytest.importorskip(
            "expense_audit.schemas",
            reason="请先完成 Stage 1 schemas.py",
        )
        self.v_mod = pytest.importorskip(
            "expense_audit.rag_soft.verifier",
            reason="Stage 3 待动手：请按 docs/STAGE3_HANDSON_GUIDE.md 创建 src/expense_audit/rag_soft/verifier.py",
        )
        self.book = load_policy()

    def test_valid_verbatim_quote_passes_through(self):
        cand = CandidateSoftFinding(
            rule_id="S1",
            severity="WARN",
            policy_clause_id="ENT-05",
            policy_quote="住宿费超过限额标准的，须附书面事由说明并经部门负责人审批",
            message="住宿超限但已附说明，提请审批",
        )
        findings = self.v_mod.verify_soft_candidates([cand], self.book)
        assert len(findings) == 1
        f = findings[0]
        assert f.rule_id == "S1"
        assert f.layer == "L3_SOFT"
        assert f.severity == self.schemas.AuditStatus.WARN
        assert self.book.quote_ok(f.policy_clause_id, f.policy_quote)

    def test_fabricated_quote_or_fake_clause_downgrades_to_human_review_with_valid_anchor(self):
        fake_clause = CandidateSoftFinding(
            rule_id="S2",
            severity="WARN",
            policy_clause_id="ENT-99",
            policy_quote="随便编的一条制度",
            message="伪造条款号",
        )
        paraphrased = CandidateSoftFinding(
            rule_id="S4",
            severity="WARN",
            policy_clause_id="ENT-01",
            policy_quote="出差回来一个月之内必须交报销单",  # 改写了原文“30 个自然日内提交”
            message="改写原文导致非精确子串",
        )
        findings = self.v_mod.verify_soft_candidates([fake_clause, paraphrased], self.book)
        assert len(findings) == 2
        for f in findings:
            assert f.layer == "L3_VERIFIER"
            assert f.severity == self.schemas.AuditStatus.HUMAN_REVIEW
            # 替换后的兜底引用自身必须 100% 通过制度原文回查（保证 G3 == 100%）！
            assert self.book.quote_ok(f.policy_clause_id, f.policy_quote)


class TestStage3ReceiptOcr:
    @pytest.fixture(autouse=True)
    def _load_ocr(self):
        self.schemas = pytest.importorskip(
            "expense_audit.schemas",
            reason="请先完成 Stage 1 schemas.py",
        )
        self.ocr_mod = pytest.importorskip(
            "expense_audit.extractors.receipt_ocr",
            reason="Stage 3 待动手：请按 docs/STAGE3_HANDSON_GUIDE.md 创建 src/expense_audit/extractors/receipt_ocr.py",
        )

    def test_grounded_amount_keeps_high_confidence_and_bbox(self, tmp_path: Path):
        img = tmp_path / "receipt.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0dummy-jpeg-bytes")

        fake_boxes = [
            {"text": "杏园餐饮结账单", "bbox": [10.0, 10.0, 200.0, 40.0], "confidence": 0.96},
            {"text": "结账时间: 2026-09-18 12:30", "bbox": [10.0, 50.0, 240.0, 75.0], "confidence": 0.94},
            {"text": "应付金额：¥128.50", "bbox": [10.0, 120.0, 220.0, 150.0], "confidence": 0.98},
        ]

        def grounded_llm(_payload):
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "merchant": "杏园餐饮",
                                    "issue_date": "2026-09-18",
                                    "total_amount": "128.50",
                                    "invoice_number": None,
                                },
                                ensure_ascii=False,
                            ),
                        }
                    }
                ]
            }

        doc = self.ocr_mod.extract_receipt_image(
            img,
            llm_client=ResilientLLMClient(transport=grounded_llm),
            ocr_runner=lambda _p: fake_boxes,
        )
        assert doc.total_amount == Decimal("128.50")
        assert doc.confidence >= 0.8
        assert "total_amount" in doc.field_grounding
        assert doc.field_grounding["total_amount"].bbox is not None

    def test_hallucinated_amount_not_in_ocr_boxes_downgrades_confidence_below_0_8(self, tmp_path: Path):
        img = tmp_path / "blurry.jpg"
        img.write_bytes(b"\xff\xd8\xff\xe0blurry-jpeg-bytes")

        fake_boxes = [
            {"text": "某某餐厅欢迎光临", "bbox": [10.0, 10.0, 180.0, 35.0], "confidence": 0.91},
            {"text": "实收：88.00", "bbox": [10.0, 90.0, 150.0, 115.0], "confidence": 0.93},
        ]

        def hallucinating_llm(_payload):
            # OCR 原文只有 88.00，但模型幻觉编造出 880.00！
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "merchant": "某某餐厅",
                                    "issue_date": None,
                                    "total_amount": "880.00",
                                    "invoice_number": None,
                                },
                                ensure_ascii=False,
                            ),
                        }
                    }
                ]
            }

        doc = self.ocr_mod.extract_receipt_image(
            img,
            llm_client=ResilientLLMClient(transport=hallucinating_llm),
            ocr_runner=lambda _p: fake_boxes,
        )
        assert doc.total_amount == Decimal("880.00")
        assert doc.confidence < 0.8, "模型抽出的金额不在任何 OCR 文本框内时，必须将 confidence 降级到 < 0.8！"
