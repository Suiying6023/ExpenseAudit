"""L2 确定性硬规则引擎（R1–R9）。

基于精确 `Decimal` 与自然日期执行 9 条规则，命中输出 `BLOCK` 或 `WARN` 并绑定制度条款原文：
- R1：票据完整性与算术平衡（红字负数、价税合计、明细汇总、人民币大写、摘要签名、20 位发票号年份）
- R2：报销总额与明细/附件金额核对（允许少报，拦截多报）
- R3：单内与跨单票据查重（发票号码 + 附件文件 SHA-256）
- R4：开票日期在出差行程前后 ±1 天窗口内
- R5：住宿费按 36 城 × 职级 × 淡旺季标准核对发票价税合计（无书面说明拦截，有说明警告）
- R6：伙食补助与市内交通按自然日历天数包干上限（超标一律拦截）
- R7：购买方抬头与纳税人识别号一致性（归一化全半角与括号后比对）
- R8：禁报品类敏感词拦截（支持否定词与上下文豁免）
- R9：报销时限与跨年窗口核查（12 月出差次年 1 月 15 日前提交豁免）
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from ..extractors.normalize import (
    normalize_company_name,
    normalize_tax_id,
    to_rmb_upper,
)
from ..ledger import AuditLedger
from ..policy import PolicyBook
from ..schemas import AuditStatus, ExpenseCategory, ExpenseClaim, RuleFinding

POLICY_DIR = Path(__file__).resolve().parents[3] / "data" / "policy"


def _load_default_city_limits() -> dict[str, Any]:
    path = POLICY_DIR / "city_hotel_limits.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def _load_default_forbidden_spec() -> dict[str, Any]:
    path = POLICY_DIR / "forbidden_items.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def evaluate_hard_rules(
    claim: ExpenseClaim,
    attachments: dict[str, Any],
    *,
    ledger: AuditLedger | None = None,
    policy_book: PolicyBook | None = None,
    city_limits: dict[str, Any] | None = None,
    forbidden_spec: dict[str, Any] | None = None,
) -> list[RuleFinding]:
    """按序执行 R1–R9 硬规则核查，返回命中的违规列表。"""
    del policy_book
    findings: list[RuleFinding] = []
    limits = city_limits or _load_default_city_limits()
    f_spec = forbidden_spec or _load_default_forbidden_spec()

    # R1：票据自身完整性与算术平衡（§ENT-09）
    for att_id, att in attachments.items():
        if att.total_amount <= Decimal("0"):
            findings.append(
                RuleFinding(
                    rule_id="R1",
                    layer="L2_HARD",
                    severity=AuditStatus.BLOCK,
                    policy_clause_id="ENT-09",
                    policy_quote="不含税金额与税额之和必须等于价税合计",
                    message=f"附件 {att_id} 为红字负数发票或零元票据（金额 {att.total_amount}），系统严禁报销负数发票",
                )
            )

        if att.amount_without_tax is not None and att.tax_amount is not None:
            if att.amount_without_tax + att.tax_amount != att.total_amount:
                findings.append(
                    RuleFinding(
                        rule_id="R1",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-09",
                        policy_quote="不含税金额与税额之和必须等于价税合计",
                        message=(
                            f"附件 {att_id} 算术不平衡：不含税 {att.amount_without_tax} + "
                            f"税额 {att.tax_amount} != 价税合计 {att.total_amount}"
                        ),
                    )
                )

        if att.items and att.amount_without_tax is not None:
            items_sum = sum(it.amount for it in att.items)
            if items_sum != att.amount_without_tax:
                findings.append(
                    RuleFinding(
                        rule_id="R1",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-09",
                        policy_quote="明细行金额之和必须等于不含税金额",
                        message=f"附件 {att_id} 明细项金额之和 {items_sum} 不等于不含税金额 {att.amount_without_tax}",
                    )
                )

        if att.total_in_words:
            expected_words = to_rmb_upper(att.total_amount)
            if att.total_in_words.strip() != expected_words:
                findings.append(
                    RuleFinding(
                        rule_id="R1",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-09",
                        policy_quote="价税合计大写与小写必须一致",
                        message=(
                            f"附件 {att_id} 票面大写金额 {att.total_in_words!r} 与 "
                            f"小写金额换算值 {expected_words!r} 不一致"
                        ),
                    )
                )

        if att.signature_valid is False:
            findings.append(
                RuleFinding(
                    rule_id="R1",
                    layer="L2_HARD",
                    severity=AuditStatus.BLOCK,
                    policy_clause_id="ENT-09",
                    policy_quote="不含税金额与税额之和必须等于价税合计",
                    message=f"附件 {att_id} 数字签名摘要校验失败（DigestValue 不匹配），存在篡改伪造风险",
                )
            )

        if att.invoice_number and len(att.invoice_number) == 20 and att.issue_date:
            inv_yr_prefix = att.invoice_number[:2]
            actual_yr_prefix = f"{att.issue_date.year % 100:02d}"
            if inv_yr_prefix != actual_yr_prefix:
                findings.append(
                    RuleFinding(
                        rule_id="R1",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-09",
                        policy_quote="不含税金额与税额之和必须等于价税合计",
                        message=f"附件 {att_id} 发票号码年份前缀 {inv_yr_prefix} 与开票日期年份 {actual_yr_prefix} 不符",
                    )
                )

    # R2：申报总额与明细/附件核对（多报拦截，少报允许）
    line_sum = sum(line.amount for line in claim.expense_lines)
    if claim.claimed_total > line_sum:
        findings.append(
            RuleFinding(
                rule_id="R2",
                layer="L2_HARD",
                severity=AuditStatus.BLOCK,
                policy_clause_id="531-25",
                policy_quote="财务部门应当严格按规定审核差旅费开支",
                message=f"申请报销总额 {claim.claimed_total} 大于各明细行金额之和 {line_sum}",
            )
        )

    for line in claim.expense_lines:
        if line.attachment_ids:
            att_total = sum(
                attachments[aid].total_amount
                for aid in line.attachment_ids
                if aid in attachments
            )
            if line.amount > att_total:
                findings.append(
                    RuleFinding(
                        rule_id="R2",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="531-23" if line.category == ExpenseCategory.hotel else "531-25",
                        policy_quote=(
                            "住宿费在标准限额之内凭发票据实报销"
                            if line.category == ExpenseCategory.hotel
                            else "财务部门应当严格按规定审核差旅费开支"
                        ),
                        message=(
                            f"费用行 {line.line_id}（{line.category.value}）申报金额 {line.amount} "
                            f"大于关联附件总额 {att_total}，属于超额虚报"
                        ),
                    )
                )

    # R3：单内与跨单重复报销查重（§ENT-07）
    seen_local_invoices: set[str] = set()
    seen_local_shas: set[str] = set()
    for att_id, att in attachments.items():
        if att.invoice_number:
            if att.invoice_number in seen_local_invoices:
                findings.append(
                    RuleFinding(
                        rule_id="R3",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-07",
                        policy_quote="同一张发票（以发票号码为准）或同一张票据图片（以图片文件 SHA-256 为准）只允许报销一次",
                        message=f"单内存在重复发票号码: {att.invoice_number}",
                    )
                )
            seen_local_invoices.add(att.invoice_number)

        if att.file_sha256:
            if att.file_sha256 in seen_local_shas:
                findings.append(
                    RuleFinding(
                        rule_id="R3",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-07",
                        policy_quote="同一张发票（以发票号码为准）或同一张票据图片（以图片文件 SHA-256 为准）只允许报销一次",
                        message=f"单内存在重复附件文件哈希: {att.file_sha256}",
                    )
                )
            seen_local_shas.add(att.file_sha256)

    if ledger is not None:
        for att_id, att in attachments.items():
            hit = ledger.check_duplicate(
                claim.claim_id,
                invoice_number=att.invoice_number,
                file_sha256=att.file_sha256,
            )
            if hit is not None:
                findings.append(
                    RuleFinding(
                        rule_id="R3",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-07",
                        policy_quote="同一张发票（以发票号码为准）或同一张票据图片（以图片文件 SHA-256 为准）只允许报销一次",
                        message=(
                            f"附件 {att_id} 触发跨单重复报销：该{hit.match_kind} "
                            f"已在历史报销单 {hit.prior_claim_id} 中登记"
                        ),
                    )
                )
                break

    # R4：开票日期在行程容差窗口 [start - 1d, end + 1d] 内（§531-03）
    trip_start_window = claim.trip.start_date - timedelta(days=1)
    trip_end_window = claim.trip.end_date + timedelta(days=1)

    for att_id, att in attachments.items():
        if att.issue_date is not None:
            if att.issue_date < trip_start_window or att.issue_date > trip_end_window:
                findings.append(
                    RuleFinding(
                        rule_id="R4",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="531-03",
                        policy_quote="差旅费是指工作人员临时到常驻地以外地区公务出差所发生的",
                        message=(
                            f"附件 {att_id} 开票日期 {att.issue_date} 超出差旅有效窗口 "
                            f"[{trip_start_window}, {trip_end_window}]"
                        ),
                    )
                )

    # R5：住宿费城市 × 职级 × 淡旺季限额核对（§497-03）
    dest_city = claim.trip.destination_city
    city_data = limits.get("cities", {}).get(dest_city)

    if city_data:
        emp_level = claim.employee.level.value
        base_cap = Decimal(str(city_data["base"][emp_level]))
        peak_info = city_data.get("peak")

        for line in claim.expense_lines:
            if line.category == ExpenseCategory.hotel:
                nights = line.nights if line.nights is not None and line.nights > 0 else 1

                stay_month = claim.trip.start_date.month
                for aid in line.attachment_ids:
                    if aid in attachments and attachments[aid].issue_date is not None:
                        stay_month = attachments[aid].issue_date.month
                        break

                # 海口等城市旺季跨年（如 [11, 12, 1, 2]），按集合成员判断
                is_peak = bool(peak_info and stay_month in set(peak_info.get("months", [])))
                if is_peak and "uplifted" in peak_info:
                    cap_per_night = Decimal(str(peak_info["uplifted"][emp_level]))
                else:
                    cap_per_night = base_cap

                total_allowed = cap_per_night * nights

                # 住宿限额按关联发票的价税合计核对，无发票时取申报金额
                invoice_totals = [attachments[aid].total_amount for aid in line.attachment_ids if aid in attachments]
                actual_spent = sum(invoice_totals) if invoice_totals else line.amount

                if actual_spent > total_allowed:
                    if not claim.explanation or not claim.explanation.strip():
                        findings.append(
                            RuleFinding(
                                rule_id="R5",
                                layer="L2_HARD",
                                severity=AuditStatus.BLOCK,
                                policy_clause_id="497-03",
                                policy_quote="在限额标准内据实报销",
                                message=(
                                    f"住宿费 {actual_spent} 元超出 {dest_city} {emp_level} 限额 "
                                    f"{total_allowed}（{cap_per_night}元/晚 × {nights}晚）且无事由说明"
                                ),
                            )
                        )
                    else:
                        findings.append(
                            RuleFinding(
                                rule_id="R5",
                                layer="L2_HARD",
                                severity=AuditStatus.WARN,
                                policy_clause_id="ENT-05",
                                policy_quote="住宿费超过限额标准的，须附书面事由说明并经部门负责人审批",
                                message=(
                                    f"住宿费 {actual_spent} 元超出 {dest_city} {emp_level} 限额 "
                                    f"{total_allowed}（{cap_per_night}元/晚 × {nights}晚），"
                                    "已附书面说明，需核查说明内容及部门负责人审批"
                                ),
                            )
                        )

    # R6：伙食补助与市内交通包干上限（§ENT-08）
    trip_days = (claim.trip.end_date - claim.trip.start_date).days + 1

    meal_lines = [line for line in claim.expense_lines if line.category == ExpenseCategory.meal_allowance]
    if meal_lines:
        daily_rate = Decimal("120.00") if dest_city in ("拉萨", "西宁", "乌鲁木齐") else Decimal("100.00")
        max_meal = daily_rate * trip_days
        total_meal = sum((line.amount for line in meal_lines), Decimal("0"))
        if total_meal > max_meal or any(line.days is not None and line.days > trip_days for line in meal_lines):
            findings.append(
                RuleFinding(
                    rule_id="R6",
                    layer="L2_HARD",
                    severity=AuditStatus.BLOCK,
                    policy_clause_id="ENT-08",
                    policy_quote="均按出差自然(日历)天数包干",
                    message=(
                        f"伙食补助申报超出包干标准：合计 {total_meal}，上限 {max_meal} "
                        f"（标准 {daily_rate}元/天 × 行程天数 {trip_days}天）；明细："
                        + "、".join(f"{line.line_id}（{line.amount}元，{line.days}天）" for line in meal_lines)
                    ),
                )
            )

    trans_lines = [line for line in claim.expense_lines if line.category == ExpenseCategory.local_transport]
    if trans_lines:
        max_trans = Decimal("80.00") * trip_days
        total_trans = sum((line.amount for line in trans_lines), Decimal("0"))
        if total_trans > max_trans or any(line.days is not None and line.days > trip_days for line in trans_lines):
            findings.append(
                RuleFinding(
                    rule_id="R6",
                    layer="L2_HARD",
                    severity=AuditStatus.BLOCK,
                    policy_clause_id="ENT-08",
                    policy_quote="均按出差自然(日历)天数包干",
                    message=(
                        f"市内交通费合计 {total_trans} 超出包干上限 {max_trans} "
                        f"（标准 80元/天 × 行程天数 {trip_days}天）"
                    ),
                )
            )

    # R7：购买方抬头与纳税人识别号核对（§ENT-02）
    claim_company_norm = normalize_company_name(claim.company.name)
    claim_tax_norm = normalize_tax_id(claim.company.tax_id)

    for att_id, att in attachments.items():
        if att.buyer_name:
            doc_buyer_norm = normalize_company_name(att.buyer_name)
            if doc_buyer_norm != claim_company_norm:
                findings.append(
                    RuleFinding(
                        rule_id="R7",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-02",
                        policy_quote="名称或税号任一不符的，不予报销",
                        message=(
                            f"附件 {att_id} 购买方企业名称不符：发票抬头 {att.buyer_name!r} "
                            f"与申报主体 {claim.company.name!r} 不一致"
                        ),
                    )
                )

        if att.buyer_tax_id:
            doc_tax_norm = normalize_tax_id(att.buyer_tax_id)
            if doc_tax_norm != claim_tax_norm:
                findings.append(
                    RuleFinding(
                        rule_id="R7",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-02",
                        policy_quote="名称或税号任一不符的，不予报销",
                        message=(
                            f"附件 {att_id} 购买方税号不符：发票税号 {att.buyer_tax_id!r} "
                            f"与企业税号 {claim.company.tax_id!r} 不一致"
                        ),
                    )
                )

    # R8：禁报品类与敏感词拦截（§ENT-03）
    for att_id, att in attachments.items():
        items_to_check = [it.name for it in att.items]
        if att.seller_name:
            items_to_check.append(att.seller_name)

        for text in items_to_check:
            if not text:
                continue

            for cat_key, cat_info in f_spec.get("categories", {}).items():
                for sensitive_word in cat_info.get("words", []):
                    if sensitive_word in text:
                        is_negated = any(neg in text for neg in ("不含", "不包括", "除外")) or any(
                            neg in text for neg in (f"免{sensitive_word}", f"非{sensitive_word}")
                        )
                        is_context_exempt = False
                        for rule in f_spec.get("exemptions", {}).get("context_rules", []):
                            if rule.get("word") == sensitive_word:
                                if any(allow_kw in text for allow_kw in rule.get("allow_if_item_contains", [])) or any(
                                    allow_kw in (att.seller_name or "")
                                    for allow_kw in rule.get("allow_if_merchant_contains", [])
                                ):
                                    is_context_exempt = True

                        if not is_negated and not is_context_exempt:
                            findings.append(
                                RuleFinding(
                                    rule_id="R8",
                                    layer="L2_HARD",
                                    severity=AuditStatus.BLOCK,
                                    policy_clause_id="ENT-03",
                                    policy_quote="下列品类不予报销",
                                    message=(
                                        f"附件 {att_id} 包含企业明令禁报品类敏感词 {sensitive_word!r} "
                                        f"（所属品类: {cat_info.get('label', cat_key)}）"
                                    ),
                                )
                            )
                            break

    # R9：报销时限与跨年窗口（§ENT-01）
    elapsed = (claim.submitted_at - claim.trip.end_date).days
    exempt = (
        claim.trip.end_date.month == 12
        and claim.submitted_at.year == claim.trip.end_date.year + 1
        and claim.submitted_at <= date(claim.submitted_at.year, 1, 15)
    )
    if claim.submitted_at.year > claim.trip.end_date.year and not exempt:
        findings.append(
            RuleFinding(
                rule_id="R9",
                layer="L2_HARD",
                severity=AuditStatus.WARN,
                policy_clause_id="ENT-01",
                policy_quote="跨自然年的票据原则上不予报销",
                message=f"行程结束于 {claim.trip.end_date}，报销提交于 {claim.submitted_at}，超出跨年报销窗口",
            )
        )
    elif elapsed > 30 and not exempt:
        findings.append(
            RuleFinding(
                rule_id="R9",
                layer="L2_HARD",
                severity=AuditStatus.WARN,
                policy_clause_id="ENT-01",
                policy_quote="报销单应当在出差结束后 30 个自然日内提交",
                message=f"报销提交于 {claim.submitted_at}，距行程结束 {claim.trip.end_date} 已过 {elapsed} 天，超过 30 天时限",
            )
        )

    return findings
