"""L2 硬规则引擎 `rules/hard_rules.py` 验收测试（R1–R8 确定性边界测试）。

全部用例在内存中独立构造，不读取独立评测参考答案。
"""
from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from expense_audit.ledger import AuditLedger
from expense_audit.policy import load_policy


def _make_clean_bundle(schemas):
    claim = schemas.ExpenseClaim.model_validate(
        {
            "claim_id": "C-UT-01",
            "submitted_at": "2026-10-15",
            "company": {"name": "杭州云栖智能科技有限公司", "tax_id": "91330106MA2H8XQK3T"},
            "employee": {
                "employee_id": "E1001",
                "name": "李明",
                "level": "staff",
                "department": "研发中心",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "北京",
                "start_date": "2026-10-10",
                "end_date": "2026-10-12",
                "purpose": "赴北京客户现场联调系统接口",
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
                    "note": "",
                },
                {
                    "line_id": "L3",
                    "category": "local_transport",
                    "amount": "240.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "",
                },
            ],
            "claimed_total": "1540.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/C-UT-01/A1.xml"}
            ],
        }
    )
    att = schemas.AttachmentDoc(
        source_kind="einvoice_xml",
        file_path="claims_xml/C-UT-01/A1.xml",
        file_sha256="a" * 64,
        invoice_number="26110100000000008888",
        invoice_type="电子发票（普通发票）",
        issue_date=date(2026, 10, 12),
        buyer_name="杭州云栖智能科技有限公司",
        buyer_tax_id="91330106MA2H8XQK3T",
        seller_name="北京中关村快捷酒店有限公司",
        seller_tax_id="91110108MA0012345X",
        amount_without_tax=Decimal("943.40"),
        tax_amount=Decimal("56.60"),
        total_amount=Decimal("1000.00"),
        total_in_words="壹仟元整",
        items=[
            schemas.InvoiceLineItem(
                name="*住宿服务*住宿费",
                amount=Decimal("943.40"),
                tax_amount=Decimal("56.60"),
            )
        ],
        confidence=1.0,
        signature_valid=True,
    )
    return claim, {"A1": att}


class TestStage2HardRules:
    @pytest.fixture(autouse=True)
    def _load_modules(self):
        self.schemas = pytest.importorskip(
            "expense_audit.schemas",
            reason="缺少依赖模块 src/expense_audit/schemas.py",
        )
        self.hr = pytest.importorskip(
            "expense_audit.rules.hard_rules",
            reason="缺少依赖模块 src/expense_audit/rules/hard_rules.py",
        )
        self.book = load_policy()

    def _assert_quotes_grounded(self, findings):
        for f in findings:
            assert self.book.quote_ok(f.policy_clause_id, f.policy_quote), (
                f"规则 {f.rule_id} 引用的条款 {f.policy_clause_id!r} 子串 {f.policy_quote!r} 不在制度原文中！"
            )

    def test_clean_boundary_claim_passes_with_zero_findings(self):
        claim, atts = _make_clean_bundle(self.schemas)
        findings = self.hr.evaluate_hard_rules(claim, atts)
        assert findings == []

    def test_r1_arithmetic_and_words_mismatch(self):
        claim, atts = _make_clean_bundle(self.schemas)
        bad_att = atts["A1"].model_copy(update={"total_amount": Decimal("1002.00"), "total_in_words": "壹仟零贰元整"})
        claim = claim.model_copy(
            update={
                "expense_lines": [
                    claim.expense_lines[0].model_copy(update={"amount": Decimal("1000.00")}),
                    *claim.expense_lines[1:],
                ]
            }
        )
        findings = self.hr.evaluate_hard_rules(claim, {"A1": bad_att})
        r_ids = {f.rule_id for f in findings}
        assert "R1" in r_ids
        self._assert_quotes_grounded(findings)

    def test_r2_overclaim_blocked_while_underclaim_allowed(self):
        # 少报（发票 1000，员工只申报 900）-> 合规不拦
        claim_under, atts = _make_clean_bundle(self.schemas)
        claim_under.expense_lines[0] = claim_under.expense_lines[0].model_copy(update={"amount": Decimal("900.00")})
        claim_under = claim_under.model_copy(update={"claimed_total": Decimal("1440.00")})
        assert self.hr.evaluate_hard_rules(claim_under, atts) == []

        # 多报（发票 1000，员工申报 1050）-> R2 BLOCK
        claim_over, atts2 = _make_clean_bundle(self.schemas)
        claim_over.expense_lines[0] = claim_over.expense_lines[0].model_copy(update={"amount": Decimal("1050.00")})
        claim_over = claim_over.model_copy(update={"claimed_total": Decimal("1590.00")})
        findings = self.hr.evaluate_hard_rules(claim_over, atts2)
        assert any(f.rule_id == "R2" and f.severity == self.schemas.AuditStatus.BLOCK for f in findings)
        self._assert_quotes_grounded(findings)

    def test_r3_cross_claim_duplicate_via_ledger(self):
        ledger = AuditLedger(":memory:")
        ledger.register_invoice("C-OLD-01", invoice_number="26110100000000008888", file_sha256="z" * 64)
        claim, atts = _make_clean_bundle(self.schemas)
        findings = self.hr.evaluate_hard_rules(claim, atts, ledger=ledger)
        assert any(f.rule_id == "R3" and f.severity == self.schemas.AuditStatus.BLOCK for f in findings)
        self._assert_quotes_grounded(findings)

    def test_r4_date_outside_trip_tolerance(self):
        claim, atts = _make_clean_bundle(self.schemas)
        bad_att = atts["A1"].model_copy(update={"issue_date": date(2026, 10, 20)})
        findings = self.hr.evaluate_hard_rules(claim, {"A1": bad_att})
        assert any(f.rule_id == "R4" and f.severity == self.schemas.AuditStatus.BLOCK for f in findings)
        self._assert_quotes_grounded(findings)

    @pytest.mark.parametrize(("net", "gross", "expected_blocks"), [
        ("943.40", "1000.00", []),
        ("943.41", "1000.01", ["R5"]),
    ])
    def test_r5_uses_tax_inclusive_invoice_total(self, net, gross, expected_blocks):
        claim, _ = _make_clean_bundle(self.schemas)  # 北京两晚限额和住宿申报额均为 1000 元
        invoice = self.schemas.AttachmentDoc(
            source_kind="einvoice_xml",
            amount_without_tax=Decimal(net),
            tax_amount=Decimal("56.60"),
            total_amount=Decimal(gross),
        )
        findings = self.hr.evaluate_hard_rules(claim, {"A1": invoice})
        assert [f.rule_id for f in findings if f.severity == self.schemas.AuditStatus.BLOCK] == expected_blocks

    def test_r5_haikou_cross_year_peak_and_one_cent_over_limit_and_explanation_waiver(self):
        # 海口 1 月属于跨年旺季（staff 旺季上限为 455 元/晚，平季 350 元/晚）：住 2 晚报 900 元（450/晚）必须 PASS！
        claim_hk, atts_hk = _make_clean_bundle(self.schemas)
        claim_hk = claim_hk.model_copy(
            update={
                "submitted_at": date(2026, 1, 20),
                "trip": claim_hk.trip.model_copy(
                    update={"destination_city": "海口", "start_date": date(2026, 1, 10), "end_date": date(2026, 1, 12)}
                ),
                "expense_lines": [
                    claim_hk.expense_lines[0].model_copy(update={"amount": Decimal("900.00")}),
                    *claim_hk.expense_lines[1:],
                ],
                "claimed_total": Decimal("1440.00"),
            }
        )
        att_hk = atts_hk["A1"].model_copy(
            update={
                "issue_date": date(2026, 1, 12),
                "amount_without_tax": Decimal("900.00"),
                "tax_amount": Decimal("0.00"),
                "total_amount": Decimal("900.00"),
                "total_in_words": "玖佰元整",
                "items": [atts_hk["A1"].items[0].model_copy(update={"amount": Decimal("900.00"), "tax_amount": Decimal("0.00")})],
            }
        )
        assert self.hr.evaluate_hard_rules(claim_hk, {"A1": att_hk}) == []

        # 北京 2 晚上限 1000.00，报 1000.01 且无说明 -> R5 BLOCK
        claim_1c, atts_1c = _make_clean_bundle(self.schemas)
        claim_1c.expense_lines[0] = claim_1c.expense_lines[0].model_copy(update={"amount": Decimal("1000.01")})
        claim_1c = claim_1c.model_copy(update={"claimed_total": Decimal("1540.01")})
        att_1c = atts_1c["A1"].model_copy(
            update={
                "amount_without_tax": Decimal("1000.01"),
                "tax_amount": Decimal("0.00"),
                "total_amount": Decimal("1000.01"),
                "total_in_words": "壹仟元零壹分",
                "items": [atts_1c["A1"].items[0].model_copy(update={"amount": Decimal("1000.01"), "tax_amount": Decimal("0.00")})],
            }
        )
        f_no_exp = self.hr.evaluate_hard_rules(claim_1c, {"A1": att_1c})
        assert any(f.rule_id == "R5" and f.severity == self.schemas.AuditStatus.BLOCK for f in f_no_exp)

        # 同样超标但附非空书面说明 -> 不得产出 BLOCK（走 S1 WARN 或留给 L3）
        claim_with_exp = claim_1c.model_copy(update={"explanation": "全国展会期间协议酒店满房，经总监同意入住隔壁酒店"})
        f_with_exp = self.hr.evaluate_hard_rules(claim_with_exp, {"A1": att_1c})
        assert not any(f.severity == self.schemas.AuditStatus.BLOCK for f in f_with_exp)

    def test_r6_per_diem_over_limit_blocks_even_with_explanation(self):
        claim, atts = _make_clean_bundle(self.schemas)
        # 3 天北京伙食上限 300，报 360 且附说明 -> 仍必须 R6 BLOCK
        claim.expense_lines[1] = claim.expense_lines[1].model_copy(update={"amount": Decimal("360.00")})
        claim = claim.model_copy(
            update={"claimed_total": Decimal("1600.00"), "explanation": "客户晚宴后自行加餐"}
        )
        findings = self.hr.evaluate_hard_rules(claim, atts)
        assert any(f.rule_id == "R6" and f.severity == self.schemas.AuditStatus.BLOCK for f in findings)
        self._assert_quotes_grounded(findings)

    def test_r7_company_title_normalization_and_wrong_tax_id(self):
        claim, atts = _make_clean_bundle(self.schemas)
        wrong_tax = atts["A1"].model_copy(update={"buyer_tax_id": "91330106000000000X"})
        findings = self.hr.evaluate_hard_rules(claim, {"A1": wrong_tax})
        assert any(f.rule_id == "R7" and f.severity == self.schemas.AuditStatus.BLOCK for f in findings)
        self._assert_quotes_grounded(findings)

    def test_r8_forbidden_item_blocked_and_negated_exemption_respected(self):
        claim, atts = _make_clean_bundle(self.schemas)
        liquor_att = atts["A1"].model_copy(
            update={"items": [atts["A1"].items[0].model_copy(update={"name": "*餐饮服务*飞天茅台白酒"})]}
        )
        f_bad = self.hr.evaluate_hard_rules(claim, {"A1": liquor_att})
        assert any(f.rule_id == "R8" and f.severity == self.schemas.AuditStatus.BLOCK for f in f_bad)
        self._assert_quotes_grounded(f_bad)

        # 含“门票”字样但明确带有“不含景区门票”否定豁免语境 -> 不误拦
        exempt_att = atts["A1"].model_copy(
            update={"items": [atts["A1"].items[0].model_copy(update={"name": "*运输服务*景区接驳专线车票（不含景点门票）"})]}
        )
        f_ok = self.hr.evaluate_hard_rules(claim, {"A1": exempt_att})
        assert not any(f.rule_id == "R8" for f in f_ok)
