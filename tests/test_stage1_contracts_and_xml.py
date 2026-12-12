"""Stage 1 验收测试（黑盒契约测试，不含实现）。

覆盖两个核心模块：
1. `src/expense_audit/schemas.py`
2. `src/expense_audit/extractors/einvoice_xml.py`

说明：
- 对应模块缺失时跳过测试；模块存在时执行全部断言。
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

EINVOICE_DIR = ROOT / "data" / "synthetic" / "einvoice_xml"
HELDOUT_CLAIMS_PATH = ROOT / "data" / "synthetic" / "claims_heldout_20.jsonl"
MAIN_CLAIMS_PATH = ROOT / "data" / "synthetic" / "claims_eval_120.jsonl"


def _sample_claim_dict() -> dict:
    return {
        "claim_id": "C-TEST-01",
        "submitted_at": "2026-10-12",
        "company": {"name": "杭州云栖智能科技有限公司", "tax_id": "91330106MA2H8XQK3T"},
        "employee": {
            "employee_id": "E1023",
            "name": "张伟",
            "level": "staff",
            "department": "研发中心",
        },
        "trip": {
            "origin_city": "杭州",
            "destination_city": "北京",
            "start_date": "2026-10-08",
            "end_date": "2026-10-10",
            "purpose": "赴北京参加客户需求评审会",
        },
        "expense_lines": [
            {
                "line_id": "L1",
                "category": "hotel",
                "amount": "1000.00",
                "nights": 2,
                "attachment_ids": ["A1"],
                "note": "",
            },
            {
                "line_id": "L2",
                "category": "meal_allowance",
                "amount": "300.00",
                "days": 3,
                "attachment_ids": [],
                "note": "按天包干",
            },
        ],
        "claimed_total": "1300.00",
        "explanation": "",
        "attachments": [
            {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/C-0001/A1.xml"}
        ],
    }


class TestStage1Schemas:
    @pytest.fixture(autouse=True)
    def _load_schemas(self):
        self.schemas = pytest.importorskip(
            "expense_audit.schemas",
            reason="缺少 expense_audit.schemas",
        )

    def test_required_exports_exist(self):
        required = [
            "AuditStatus",
            "EmployeeLevel",
            "ExpenseCategory",
            "ExpenseLine",
            "ExpenseClaim",
            "InvoiceLineItem",
            "AttachmentDoc",
            "RuleFinding",
            "AuditVerdict",
        ]
        missing = [name for name in required if not hasattr(self.schemas, name)]
        assert not missing, f"schemas.py 缺少必要导出符号: {missing}"

    def test_decimal_enforced_and_float_rejected(self):
        ExpenseClaim = self.schemas.ExpenseClaim

        # 合法字符串金额 -> Decimal
        claim = ExpenseClaim.model_validate(_sample_claim_dict())
        assert isinstance(claim.claimed_total, Decimal)
        assert claim.claimed_total == Decimal("1300.00")
        assert isinstance(claim.expense_lines[0].amount, Decimal)

        # 传入二进制 float 必须显式报错，禁止静默转换
        bad_top = _sample_claim_dict()
        bad_top["claimed_total"] = 1300.10
        with pytest.raises(ValidationError):
            ExpenseClaim.model_validate(bad_top)

        bad_line = _sample_claim_dict()
        bad_line["expense_lines"][0]["amount"] = 999.95
        with pytest.raises(ValidationError):
            ExpenseClaim.model_validate(bad_line)

    def test_category_dependent_nights_and_days(self):
        ExpenseClaim = self.schemas.ExpenseClaim

        # hotel 缺少 nights -> 报错
        missing_nights = _sample_claim_dict()
        del missing_nights["expense_lines"][0]["nights"]
        with pytest.raises(ValidationError):
            ExpenseClaim.model_validate(missing_nights)

        # meal_allowance 缺少 days -> 报错
        missing_days = _sample_claim_dict()
        del missing_days["expense_lines"][1]["days"]
        with pytest.raises(ValidationError):
            ExpenseClaim.model_validate(missing_days)

    def test_trip_date_order_validated(self):
        ExpenseClaim = self.schemas.ExpenseClaim

        inverted = _sample_claim_dict()
        inverted["trip"]["start_date"] = "2026-10-12"
        inverted["trip"]["end_date"] = "2026-10-10"
        with pytest.raises(ValidationError):
            ExpenseClaim.model_validate(inverted)

    def test_real_dataset_claims_validate_cleanly(self, pytestconfig):
        """验证真实评测集输入（不读取 _claims_gold_*）可全部读入 ExpenseClaim。"""
        ExpenseClaim = self.schemas.ExpenseClaim

        paths = [MAIN_CLAIMS_PATH]
        if pytestconfig.getoption("--run-heldout"):
            paths.append(HELDOUT_CLAIMS_PATH)
        checked = 0
        for path in paths:
            if not path.exists():
                continue
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                if not line.strip():
                    continue
                claim = ExpenseClaim.model_validate(json.loads(line))
                assert isinstance(claim.claimed_total, Decimal), f"{path.name}:{lineno} 金额未转 Decimal"
                checked += 1
        assert checked >= 20, "至少应校验 20 张真实评测报销单"

    def test_verdict_and_finding_contracts(self):
        AuditStatus = self.schemas.AuditStatus
        RuleFinding = self.schemas.RuleFinding
        AuditVerdict = self.schemas.AuditVerdict

        finding = RuleFinding(
            rule_id="R1",
            layer="L2_HARD",
            severity=AuditStatus.BLOCK,
            policy_clause_id="ENT-09",
            policy_quote="不含税金额与税额之和必须等于价税合计",
            message="不含税 800.00 + 税额 48.00 != 价税合计 850.00",
        )
        verdict = AuditVerdict(
            claim_id="C-0001",
            status=AuditStatus.BLOCK,
            findings=[finding],
            idempotency_key="idem-001",
        )
        assert verdict.status == AuditStatus.BLOCK
        assert verdict.findings[0].policy_clause_id == "ENT-09"


class TestStage1EInvoiceXml:
    @pytest.fixture(autouse=True)
    def _load_parser(self):
        self.schemas = pytest.importorskip(
            "expense_audit.schemas",
            reason="缺少 expense_audit.schemas",
        )
        self.xml_mod = pytest.importorskip(
            "expense_audit.extractors.einvoice_xml",
            reason="缺少 expense_audit.extractors.einvoice_xml",
        )

    def test_parse_normal_hotel_xml_exact_fields(self):
        xml_path = EINVOICE_DIR / "01_normal_hotel_hangzhou.xml"
        doc = self.xml_mod.parse_einvoice_xml(xml_path)

        assert isinstance(doc, self.schemas.AttachmentDoc)
        assert doc.source_kind == "einvoice_xml"
        assert doc.invoice_number == "26330100000000000001"
        assert doc.issue_date == date(2026, 9, 8)
        assert doc.buyer_name == "杭州云栖智能科技有限公司"
        assert doc.buyer_tax_id == "91330106MA2H8XQK3T"
        assert doc.seller_name == "杭州西溪宾馆有限公司"
        assert doc.amount_without_tax == Decimal("800.00")
        assert doc.tax_amount == Decimal("48.00")
        assert doc.total_amount == Decimal("848.00")
        assert doc.total_in_words == "捌佰肆拾捌元整"
        assert len(doc.items) == 1
        assert doc.items[0].name == "*住宿服务*住宿费"
        assert doc.items[0].amount == Decimal("800.00")
        assert doc.confidence == 1.0
        assert doc.signature_valid is True
        assert doc.file_sha256 == hashlib.sha256(xml_path.read_bytes()).hexdigest()

    def test_all_20_einvoice_samples_extract_without_crashing(self):
        """L1a 职责是忠实抽取：哪怕存在算术不平或红字负数（留给 L2 R1 拦截），解析也不得崩溃。"""
        xml_files = sorted(EINVOICE_DIR.glob("*.xml"))
        assert len(xml_files) == 20

        docs_by_name = {p.name: self.xml_mod.parse_einvoice_xml(p) for p in xml_files}

        # 11 号算术不平样本：忠实抽出 800 + 48 vs 850
        d11 = docs_by_name["11_defect_tax_sum_mismatch.xml"]
        assert d11.amount_without_tax + d11.tax_amount != d11.total_amount

        # 19 号红字负数发票：忠实抽出负数 Decimal
        d19 = docs_by_name["19_defect_red_invoice.xml"]
        assert d19.total_amount < Decimal("0")

    def test_tampered_xml_detected_by_signature_digest(self, tmp_path: Path):
        src = EINVOICE_DIR / "01_normal_hotel_hangzhou.xml"
        tampered = tmp_path / "tampered.xml"
        # 篡改价税合计 848.00 -> 948.00 但不重算 DigestValue
        tampered.write_text(
            src.read_text(encoding="utf-8").replace("848.00", "948.00"),
            encoding="utf-8",
        )
        doc = self.xml_mod.parse_einvoice_xml(tampered)
        assert doc.total_amount == Decimal("948.00")
        assert doc.signature_valid is False

    def test_xxe_entity_expansion_blocked(self, tmp_path: Path):
        malicious = tmp_path / "xxe.xml"
        malicious.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE foo [ <!ENTITY xxe "boom"> ]>\n'
            "<EInvoice><Header><InvoiceNumber>&xxe;</InvoiceNumber></Header></EInvoice>\n",
            encoding="utf-8",
        )
        with pytest.raises(Exception):
            self.xml_mod.parse_einvoice_xml(malicious)
