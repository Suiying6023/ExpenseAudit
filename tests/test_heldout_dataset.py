"""测试 held-out 评测集数据质量与格式规范。

校验项：
1. 行数恰为 20 行，claim_id 唯一（H-01 至 H-20），输入与答案严格一一对应。
2. 字段格式完全符合 CLAIM_FORMAT.md 规范（日期、职级、城市、报销类别等）。
3. 金额为两位小数字符串，且均能被 Decimal 无损解析。
4. 所有附件 XML 存在且能被 xml.etree.ElementTree 正确解析，根节点为 EInvoice。
5. 所有 expected_clause_ids 均真实存在于 travel_policy_v2026.md 制度库。
6. 分布要求：5 张 PASS、10 张 BLOCK、3 张 WARN、2 张 HUMAN_REVIEW，职级覆盖 3 级，城市覆盖 >= 8 个，硬规则 R1-R8 均有覆盖。
"""
from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from expense_audit.policy import load_policy

DATA_DIR = ROOT / "data" / "synthetic"
CLAIMS_PATH = DATA_DIR / "claims_heldout_20.jsonl"
GOLD_PATH = DATA_DIR / "_claims_gold_heldout_20.jsonl"

VALID_LEVELS = {"minister", "director", "staff"}
VALID_CATEGORIES = {
    "hotel",
    "meal_allowance",
    "local_transport",
    "intercity_transport",
    "entertainment",
    "other",
}
VALID_STATUSES = {"PASS", "WARN", "BLOCK", "HUMAN_REVIEW"}
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
AMOUNT_PATTERN = re.compile(r"^\d+\.\d{2}$")


@pytest.fixture(scope="module")
def dataset(request) -> tuple[list[dict], list[dict]]:
    if not request.config.getoption("--run-heldout"):
        pytest.skip("独立盲测金标未解封；需显式 --run-heldout")
    assert CLAIMS_PATH.exists(), f"未找到输入文件: {CLAIMS_PATH}"
    assert GOLD_PATH.exists(), f"未找到金标文件: {GOLD_PATH}"

    claims = [
        json.loads(line)
        for line in CLAIMS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    gold = [
        json.loads(line)
        for line in GOLD_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return claims, gold


def test_row_counts_and_ids(dataset):
    """校验 20 行、id 唯一、输入与答案一一对应。"""
    claims, gold = dataset
    assert len(claims) == 20, f"输入集应有 20 行，实际为 {len(claims)}"
    assert len(gold) == 20, f"金标集应有 20 行，实际为 {len(gold)}"

    claim_ids = [c["claim_id"] for c in claims]
    gold_ids = [g["claim_id"] for g in gold]

    # 唯一性
    assert len(set(claim_ids)) == 20, "输入集 claim_id 存在重复"
    assert len(set(gold_ids)) == 20, "金标集 claim_id 存在重复"

    # 命名规范与严格对齐
    expected_ids = [f"H-{i:02d}" for i in range(1, 21)]
    assert claim_ids == expected_ids, f"输入集 ID 顺序不符合 H-01..H-20: {claim_ids}"
    assert gold_ids == expected_ids, f"金标集 ID 顺序不符合 H-01..H-20: {gold_ids}"


def test_claim_format_conformance(dataset):
    """校验输入单字段严格符合 CLAIM_FORMAT.md 约束。"""
    claims, _ = dataset
    for c in claims:
        cid = c.get("claim_id")
        assert DATE_PATTERN.match(c.get("submitted_at", "")), f"{cid}: submitted_at 格式错误"

        # company
        company = c.get("company", {})
        assert isinstance(company.get("name"), str) and company["name"], f"{cid}: company.name 缺失"
        assert isinstance(company.get("tax_id"), str) and company["tax_id"], f"{cid}: company.tax_id 缺失"

        # employee
        emp = c.get("employee", {})
        assert emp.get("employee_id"), f"{cid}: employee_id 缺失"
        assert emp.get("name"), f"{cid}: employee.name 缺失"
        assert emp.get("level") in VALID_LEVELS, f"{cid}: employee.level 非法 ({emp.get('level')})"
        assert emp.get("department"), f"{cid}: employee.department 缺失"

        # trip
        trip = c.get("trip", {})
        assert trip.get("origin_city"), f"{cid}: origin_city 缺失"
        assert trip.get("destination_city"), f"{cid}: destination_city 缺失"
        assert DATE_PATTERN.match(trip.get("start_date", "")), f"{cid}: trip.start_date 格式错误"
        assert DATE_PATTERN.match(trip.get("end_date", "")), f"{cid}: trip.end_date 格式错误"
        assert trip.get("purpose"), f"{cid}: trip.purpose 缺失"

        # expense_lines
        lines = c.get("expense_lines", [])
        assert isinstance(lines, list) and len(lines) > 0, f"{cid}: expense_lines 必须为非空列表"
        for line in lines:
            lid = line.get("line_id")
            assert line.get("category") in VALID_CATEGORIES, f"{cid}-{lid}: category 非法"
            if line["category"] == "hotel":
                assert "nights" in line and isinstance(line["nights"], int) and line["nights"] >= 0, (
                    f"{cid}-{lid}: hotel 类别必须含 nights 整数"
                )
            if line["category"] in {"meal_allowance", "local_transport"}:
                assert "days" in line and isinstance(line["days"], int) and line["days"] > 0, (
                    f"{cid}-{lid}: {line['category']} 必须含 days 正整数"
                )
            assert isinstance(line.get("attachment_ids"), list), f"{cid}-{lid}: attachment_ids 必须为列表"

        # claimed_total & explanation
        assert "claimed_total" in c, f"{cid}: claimed_total 缺失"
        assert isinstance(c.get("explanation"), str), f"{cid}: explanation 必须为字符串"

        # attachments
        atts = c.get("attachments", [])
        assert isinstance(atts, list), f"{cid}: attachments 必须为列表"
        for att in atts:
            assert att.get("kind") == "einvoice_xml", f"{cid}: attachment.kind 必须为 einvoice_xml"
            assert att.get("file", "").startswith("claims_xml/"), f"{cid}: attachment.file 路径不合规范"


def test_gold_format_conformance(dataset):
    """校验金标答案字段规范。"""
    _, gold = dataset
    for g in gold:
        cid = g.get("claim_id")
        assert g.get("expected_status") in VALID_STATUSES, f"{cid}: expected_status 非法"
        assert isinstance(g.get("expected_rule_ids"), list), f"{cid}: expected_rule_ids 必须为列表"
        assert isinstance(g.get("expected_clause_ids"), list), f"{cid}: expected_clause_ids 必须为列表"
        assert isinstance(g.get("injected_defect"), str), f"{cid}: injected_defect 必须为字符串"
        assert isinstance(g.get("rationale"), str) and len(g["rationale"]) > 5, (
            f"{cid}: rationale 必须为有实际依据的字符串"
        )


def test_amounts_format_and_decimal(dataset):
    """金额必须是两位小数字符串，且能被 Decimal 解析。"""
    claims, _ = dataset
    for c in claims:
        cid = c["claim_id"]
        # claimed_total
        ct = c["claimed_total"]
        assert AMOUNT_PATTERN.match(ct), f"{cid}: claimed_total ({ct}) 不符合两位小数字符串格式"
        dec_total = Decimal(ct)
        assert dec_total >= 0

        # line amounts
        for line in c["expense_lines"]:
            amt = line["amount"]
            lid = line["line_id"]
            assert AMOUNT_PATTERN.match(amt), f"{cid}-{lid}: amount ({amt}) 不符合两位小数字符串格式"
            dec_amt = Decimal(amt)
            assert dec_amt >= 0


def test_xml_attachments_exist_and_parsable(dataset):
    """所有附件 XML 存在且可被 xml.etree 解析，格式符合数电票标准要求。"""
    claims, _ = dataset
    checked = 0
    for c in claims:
        cid = c["claim_id"]
        for att in c["attachments"]:
            rel_file = att["file"]
            xml_path = DATA_DIR / rel_file
            assert xml_path.exists(), f"{cid}: 附件 XML 文件不存在: {xml_path}"

            try:
                tree = ET.parse(xml_path)
            except Exception as e:
                pytest.fail(f"{cid}: 解析 XML 失败 {xml_path}: {e}")

            root = tree.getroot()
            assert root.tag == "EInvoice", f"{cid}: 根节点不是 EInvoice"

            # 校验基本节点存在
            assert root.find("Header") is not None, f"{cid}: 缺失 Header 节点"
            assert root.find("Buyer") is not None, f"{cid}: 缺失 Buyer 节点"
            assert root.find("Seller") is not None, f"{cid}: 缺失 Seller 节点"
            assert root.find("Items") is not None, f"{cid}: 缺失 Items 节点"
            assert root.find("Totals") is not None, f"{cid}: 缺失 Totals 节点"
            checked += 1

    assert checked >= 20, f"校验的 XML 文件数不足: {checked}"


def test_expected_clause_ids_exist_in_policy(dataset):
    """所有 expected_clause_ids 必须真实存在于制度库。"""
    _, gold = dataset
    policy = load_policy()
    assert len(policy) >= 30, f"制度库条款数量异常: {len(policy)}"

    for g in gold:
        cid = g["claim_id"]
        clause_ids = g.get("expected_clause_ids", [])
        for clause_id in clause_ids:
            assert policy.has(clause_id), (
                f"{cid}: expected_clause_id '{clause_id}' 不存在于制度库中！"
            )


def test_dataset_distribution(dataset):
    """校验评测集分布规范：
    - 5 张 PASS
    - 10 张硬规则 (BLOCK)
    - 3 张软规则 (WARN)
    - 2 张人工复核 (HUMAN_REVIEW)
    - 至少覆盖 8 个城市
    - 覆盖全部 3 个职级 (minister, director, staff)
    - 硬规则 R1-R8 全部覆盖
    """
    claims, gold = dataset

    status_counts = Counter(g["expected_status"] for g in gold)
    assert status_counts["PASS"] == 5, f"PASS 数量必须为 5，实际: {status_counts['PASS']}"
    assert status_counts["BLOCK"] == 10, f"BLOCK 数量必须为 10，实际: {status_counts['BLOCK']}"
    assert status_counts["WARN"] == 3, f"WARN 数量必须为 3，实际: {status_counts['WARN']}"
    assert status_counts["HUMAN_REVIEW"] == 2, f"HUMAN_REVIEW 数量必须为 2，实际: {status_counts['HUMAN_REVIEW']}"

    cities = {c["trip"]["destination_city"] for c in claims}
    assert len(cities) >= 8, f"覆盖城市数必须 >= 8，实际为 {len(cities)}: {sorted(cities)}"

    levels = {c["employee"]["level"] for c in claims}
    assert levels == {"minister", "director", "staff"}, f"必须覆盖全部3个职级，实际为: {levels}"

    # 硬规则覆盖性
    all_rules = {r for g in gold for r in g.get("expected_rule_ids", [])}
    for r_idx in range(1, 9):
        rid = f"R{r_idx}"
        assert rid in all_rules, f"硬规则 {rid} 未在金标中覆盖！"

    # 软规则覆盖性
    soft_rules = {r for r in all_rules if r.startswith("S")}
    assert len(soft_rules) >= 3, f"软规则覆盖数不足 3 种: {soft_rules}"
