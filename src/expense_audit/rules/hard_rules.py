"""Eight deterministic expense checks using Decimal and cited policy clauses."""
from __future__ import annotations

import json
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from ..extractors.normalize import (
    normalize_company_name,
    normalize_tax_id,
    to_rmb_upper,
)
from ..ledger import AuditLedger
from ..policy import PolicyBook, load_policy
from ..schemas import AuditStatus, ExpenseCategory, ExpenseClaim, RuleFinding

POLICY_DIR = Path(__file__).resolve().parents[3] / "data" / "policy"


def _load_default_city_limits() -> dict[str, Any]:
    """【中文逻辑】加载 36 个主要城市住宿费标准配置（含淡旺季与职级）。"""
    path = POLICY_DIR / "city_hotel_limits.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def _load_default_forbidden_spec() -> dict[str, Any]:
    """【中文逻辑】加载禁报商品品类及豁免规则配置。"""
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
    """【中文逻辑】核心硬规则评估函数：按序执行 R1 至 R8 规则核查。

    参数：
        claim: 报销单 Pydantic 对象
        attachments: 附件字典，键为附件 ID（如 'A1'），值为 AttachmentDoc
        ledger: 跨单发票查重台账实例（可选）
        policy_book: 制度库对象（可选，默认加载本地制度）
        city_limits: 城市住宿限额字典（可选）
        forbidden_spec: 禁报敏感词规格字典（可选）

    返回：
        list[RuleFinding]: 命中的硬规则违规列表，无违规返回空列表 []
    """
    findings: list[RuleFinding] = []
    book = policy_book or load_policy()
    limits = city_limits or _load_default_city_limits()
    f_spec = forbidden_spec or _load_default_forbidden_spec()

    # =====================================================================
    # R1: 票据自身完整性与算术平衡
    # 【制度依据】：§ENT-09 "不含税金额与税额之和必须等于价税合计"
    # =====================================================================
    for att_id, att in attachments.items():
        # 1. 负数发票（红字发票）拦截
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

        # 2. 算术不平核对：不含税金额 + 税额 == 价税合计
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

        # 3. 发票行项目金额汇总核对：各明细行不含税金额之和 == 发票不含税合计
        if att.items and att.amount_without_tax is not None:
            items_sum = sum(it.amount for it in att.items)
            if items_sum != att.amount_without_tax:
                findings.append(
                    RuleFinding(
                        rule_id="R1",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-09",
                        policy_quote="不含税金额与税额之和必须等于价税合计",
                        message=f"附件 {att_id} 明细项金额之和 {items_sum} 不等于不含税金额 {att.amount_without_tax}",
                    )
                )

        # 4. 人民币大写金额核对
        if att.total_in_words:
            expected_words = to_rmb_upper(att.total_amount)
            if att.total_in_words.strip() != expected_words:
                findings.append(
                    RuleFinding(
                        rule_id="R1",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-09",
                        policy_quote="不含税金额与税额之和必须等于价税合计",
                        message=(
                            f"附件 {att_id} 票面大写金额 {att.total_in_words!r} 与 "
                            f"小写金额换算值 {expected_words!r} 不一致"
                        ),
                    )
                )

        # 5. 数字签名防篡改校验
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

        # 6. 发票号码前两位年份与开票年份比对（数电票 20 位编码规则）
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

    # =====================================================================
    # R2: 报销金额与附件明细核对
    # 总额勾稽引用一般审核职责；费用行按费用类型选择报销口径。
    # =====================================================================
    line_sum = sum(line.amount for line in claim.expense_lines)
    # 【中文逻辑】若员工填报的申请总额 claimed_total 大于各明细行金额之和，属于多报拦截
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

    # 【中文逻辑】逐行检查挂载了附件的费用行：申报金额严禁大于附件发票金额（多报拦截；少报允许）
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
                        policy_quote=("住宿费在标准限额之内凭发票据实报销"
                                      if line.category == ExpenseCategory.hotel
                                      else "财务部门应当严格按规定审核差旅费开支"),
                        message=(
                            f"费用行 {line.line_id}（{line.category.value}）申报金额 {line.amount} "
                            f"大于关联附件总额 {att_total}，属于超额虚报"
                        ),
                    )
                )

    # =====================================================================
    # R3: 跨单与单内发票重复报销查重
    # 【制度依据】：§ENT-07 "同一张发票（以发票号码为准）或同一张票据图片（以图片文件 SHA-256 为准）只允许报销一次"
    # =====================================================================
    # 1. 单内发票号码与图片哈希查重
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

    # 2. 跨单历史台账查重（通过 AuditLedger）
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

    # =====================================================================
    # R4: 开票日期在出差行程容差窗口内
    # 【制度依据】：§531-03 "差旅费是指工作人员临时到常驻地以外地区公务出差所发生的"
    # =====================================================================
    # 【中文逻辑】出差行程容差窗：[开始日期 - 1天, 结束日期 + 1天]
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

    # =====================================================================
    # R5: 住宿费城市 × 职级 × 淡旺季限额核对
    # 【制度依据】：§497-03 "在限额标准内据实报销"
    # =====================================================================
    dest_city = claim.trip.destination_city
    city_data = limits.get("cities", {}).get(dest_city)

    if city_data:
        emp_level = claim.employee.level.value
        base_cap = Decimal(str(city_data["base"][emp_level]))
        peak_info = city_data.get("peak")

        for line in claim.expense_lines:
            if line.category == ExpenseCategory.hotel:
                nights = line.nights if line.nights is not None and line.nights > 0 else 1

                # 【中文逻辑】确定住宿月份（优先使用附件开票月份，否则取行程开始月份）
                stay_month = claim.trip.start_date.month
                for aid in line.attachment_ids:
                    if aid in attachments and attachments[aid].issue_date is not None:
                        stay_month = attachments[aid].issue_date.month
                        break

                # 【中文逻辑】判定是否属于旺季（注意海口跨年旺季 [11, 12, 1, 2]，必须用集合 in 判定）
                is_peak = bool(peak_info and stay_month in set(peak_info.get("months", [])))
                if is_peak and "uplifted" in peak_info:
                    cap_per_night = Decimal(str(peak_info["uplifted"][emp_level]))
                else:
                    cap_per_night = base_cap

                total_allowed = cap_per_night * nights

                # 【中文逻辑】核对住宿费用金额（优先取发票不含税金额以还原真实房费净价，无发票时取申报金额）
                att_hotel_amts = []
                for aid in line.attachment_ids:
                    if aid in attachments:
                        att_doc = attachments[aid]
                        if att_doc.amount_without_tax is not None:
                            att_hotel_amts.append(att_doc.amount_without_tax)
                        else:
                            att_hotel_amts.append(att_doc.total_amount)
                actual_spent = sum(att_hotel_amts) if att_hotel_amts else line.amount

                if actual_spent > total_allowed:
                    # 【中文逻辑】若没有提供书面说明（explanation 为空），直接 R5 BLOCK 阻断
                    if not claim.explanation or not claim.explanation.strip():
                        findings.append(
                            RuleFinding(
                                rule_id="R5",
                                layer="L2_HARD",
                                severity=AuditStatus.BLOCK,
                                policy_clause_id="497-03",
                                policy_quote="在限额标准内据实报销",
                                message=(
                                    f"住宿费申报 {actual_spent} 超出 {dest_city} {emp_level} 限额 "
                                    f"{total_allowed}（{cap_per_night}元/晚 × {nights}晚）且无事由说明"
                                ),
                            )
                        )
                    else:
                        # 【中文逻辑】若附带非空书面事由说明，根据制度不阻断，留给 L3 产出 WARN 提请审批
                        pass

    # =====================================================================
    # R6: 伙食补助与市内交通包干上限
    # 【制度依据】：§ENT-08 "均按出差自然(日历)天数包干"
    # =====================================================================
    # 【中文逻辑】出差自然日历天数 = 结束日期 - 开始日期 + 1
    trip_days = (claim.trip.end_date - claim.trip.start_date).days + 1

    for line in claim.expense_lines:
        if line.category == ExpenseCategory.meal_allowance:
            # 【中文逻辑】西藏/青海/新疆按 120 元/天包干，其余城市按 100 元/天包干
            if dest_city in ("拉萨", "西宁", "乌鲁木齐"):
                daily_rate = Decimal("120.00")
            else:
                daily_rate = Decimal("100.00")

            max_meal = daily_rate * trip_days
            # 【中文逻辑】包干超标属于硬性违规，哪怕写了书面说明也必须直接 BLOCK 驳回
            if line.amount > max_meal or (line.days is not None and line.days > trip_days):
                findings.append(
                    RuleFinding(
                        rule_id="R6",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-08",
                        policy_quote="均按出差自然(日历)天数包干",
                        message=(
                            f"伙食补助 {line.amount} 超出包干上限 {max_meal} "
                            f"（标准 {daily_rate}元/天 × 行程天数 {trip_days}天）"
                        ),
                    )
                )

        elif line.category == ExpenseCategory.local_transport:
            # 【中文逻辑】市内交通费按 80 元/天包干
            daily_trans_rate = Decimal("80.00")
            max_trans = daily_trans_rate * trip_days
            if line.amount > max_trans or (line.days is not None and line.days > trip_days):
                findings.append(
                    RuleFinding(
                        rule_id="R6",
                        layer="L2_HARD",
                        severity=AuditStatus.BLOCK,
                        policy_clause_id="ENT-08",
                        policy_quote="均按出差自然(日历)天数包干",
                        message=(
                            f"市内交通费 {line.amount} 超出包干上限 {max_trans} "
                            f"（标准 80元/天 × 行程天数 {trip_days}天）"
                        ),
                    )
                )

    # =====================================================================
    # R7: 购买方企业抬头与统一社会信用代码核对
    # 【制度依据】：§ENT-02 "名称或税号任一不符的，不予报销"
    # =====================================================================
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

    # =====================================================================
    # R8: 禁报品类与敏感品项拦截（含否定词与上下文豁免）
    # 【制度依据】：§ENT-03 "下列品类不予报销"
    # =====================================================================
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
                        # 【中文逻辑】豁免检查 1：检查是否含有否定词（如“不含门票”、“免门票”、“非烟酒”）
                        is_negated = any(neg in text for neg in ("不含", "免", "非", "除外", "不包括"))

                        # 【中文逻辑】豁免检查 2：上下文语境规则豁免（如交通客票中包含“门票”字样）
                        is_context_exempt = False
                        for rule in f_spec.get("exemptions", {}).get("context_rules", []):
                            if rule.get("word") == sensitive_word:
                                if any(allow_kw in text for allow_kw in rule.get("allow_if_item_contains", [])):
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

    return findings
