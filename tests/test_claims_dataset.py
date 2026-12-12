"""120 单报销单评测集的完整性测试。

这些测试只做**格式与自洽**校验，不去实现审核规则——规则由另一个人独立编写，
评测集的价值恰恰在于它是用另一套口径算出来的。这里校验的是：

1. 结构：120 行、单号唯一、输入与答案一一对应、字段符合 CLAIM_FORMAT v1。
2. 金额：能被 `Decimal` 精确解析、恰好两位小数（禁止 float）。
3. 附件：文件存在、能被 `xml.etree` 解析、票面算术自洽（R1 样本除外）。
4. 制度：所有 `expected_clause_ids` 都能在 `policy.py` 解析出的条款库里找到。
5. 分布：40 干净 + 80 问题（R1–R8 各 7、S1–S4 各 4、8 张组合单）、城市与淡旺季覆盖、边界单。
6. 语义抽查：R5/R6 的金额与限额方向一致；R3 的"更早提交"关系成立；R8 有豁免样本。

用法：
    .\\.venv\\Scripts\\python.exe -m pytest tests -q
"""
from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "src", ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from expense_audit.policy import load_policy  # noqa: E402

SYN = ROOT / "data" / "synthetic"
CLAIMS_PATH = SYN / "claims_eval_120.jsonl"
GOLD_PATH = SYN / "_claims_gold_120.jsonl"
POLICY_DIR = ROOT / "data" / "policy"

CATEGORIES = {"hotel", "meal_allowance", "local_transport", "intercity_transport",
              "entertainment", "other"}
STATUSES = {"PASS", "WARN", "BLOCK", "HUMAN_REVIEW"}
HARD_RULES = [f"R{i}" for i in range(1, 9)]
SOFT_RULES = [f"S{i}" for i in range(1, 5)]
MONEY = re.compile(r"^\d+\.\d{2}$")
CLAIM_ID = re.compile(r"^C-\d{4}$")

# 497 号第二条的 6 个淡旺季城市
PEAK_CITIES = {"大连", "哈尔滨", "青岛", "海口", "拉萨", "西宁"}
MEAL_120_PROVINCES = {"西藏自治区", "青海省", "新疆维吾尔自治区"}


# --------------------------------------------------------------------- 读取
def read_jsonl(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


@pytest.fixture(scope="module")
def claims() -> list[dict]:
    return read_jsonl(CLAIMS_PATH)


@pytest.fixture(scope="module")
def golds() -> list[dict]:
    return read_jsonl(GOLD_PATH)


@pytest.fixture(scope="module")
def city_table() -> dict:
    data = json.loads((POLICY_DIR / "city_hotel_limits.json").read_text(encoding="utf-8"))
    return data["cities"]


@pytest.fixture(scope="module")
def policy():
    return load_policy()


def xml_root(claim: dict, att: dict) -> ET.Element:
    return ET.parse(SYN / att["file"]).getroot()


def cap_per_night(city_table: dict, claim: dict) -> Decimal:
    city = claim["trip"]["destination_city"]
    lv = claim["employee"]["level"]
    month = int(claim["trip"]["start_date"][5:7])
    row = city_table[city]
    peak = row.get("peak")
    if peak and month in peak["months"]:
        return Decimal(peak["uplifted"][lv])
    return Decimal(row["base"][lv])


def line_of(claim: dict, category: str) -> dict:
    return next(x for x in claim["expense_lines"] if x["category"] == category)


def trip_days(claim: dict) -> int:
    d0 = date.fromisoformat(claim["trip"]["start_date"])
    d1 = date.fromisoformat(claim["trip"]["end_date"])
    return (d1 - d0).days + 1


def meal_standard(city_table: dict, claim: dict) -> Decimal:
    prov = city_table[claim["trip"]["destination_city"]]["province"]
    rate = Decimal("120") if prov in MEAL_120_PROVINCES else Decimal("100")
    return rate * trip_days(claim)


def transport_standard(claim: dict) -> Decimal:
    return Decimal("80") * trip_days(claim)


# ---------------------------------------------------------------- 1. 文件与单号
def test_file_shapes(claims, golds):
    assert CLAIMS_PATH.exists() and GOLD_PATH.exists()
    assert len(claims) == 120, "主集必须是 120 行"
    assert len(golds) == 120, "答案必须与输入等长"


def test_claim_ids_unique_and_aligned(claims, golds):
    ids = [c["claim_id"] for c in claims]
    assert len(set(ids)) == 120, "claim_id 必须唯一"
    assert all(CLAIM_ID.match(i) for i in ids), "claim_id 必须是 C-0001 形态"
    assert ids == sorted(ids), "claim_id 应按提交时间递增，便于人工核对"
    assert ids == [g["claim_id"] for g in golds], "输入与答案必须逐行一一对应"


# ---------------------------------------------------------------- 2. 输入结构
def test_claim_fields(claims, golds):
    gold_by_id = {g["claim_id"]: g for g in golds}
    for c in claims:
        g = gold_by_id[c["claim_id"]]
        assert set(c) == {"claim_id", "submitted_at", "company", "employee", "trip",
                          "expense_lines", "claimed_total", "explanation", "attachments"}, \
            f"{c['claim_id']} 字段集合不符合 CLAIM_FORMAT"
        date.fromisoformat(c["submitted_at"])
        assert c["company"]["name"] and c["company"]["tax_id"]
        emp = c["employee"]
        assert emp["level"] in {"minister", "director", "staff"}
        assert emp["employee_id"] and emp["name"] and emp["department"]
        trip = c["trip"]
        assert trip["origin_city"] != trip["destination_city"], "出差目的地不能等于常驻地"
        assert trip["purpose"].strip(), "事由不能为空"
        d0 = date.fromisoformat(trip["start_date"])
        d1 = date.fromisoformat(trip["end_date"])
        assert d0 <= d1

        assert MONEY.match(c["claimed_total"]), f"{c['claim_id']} claimed_total 不是两位小数"
        Decimal(c["claimed_total"])
        assert isinstance(c["explanation"], str)

        seen_lines = set()
        for line in c["expense_lines"]:
            assert line["line_id"] not in seen_lines, "line_id 不能重复"
            seen_lines.add(line["line_id"])
            assert line["category"] in CATEGORIES
            assert MONEY.match(line["amount"]), f"{c['claim_id']} 金额必须是两位小数字符串"
            Decimal(line["amount"])
            assert isinstance(line["attachment_ids"], list)
            assert isinstance(line["note"], str)
            if line["category"] == "hotel":
                assert isinstance(line["nights"], int) and line["nights"] >= 1
                assert line["nights"] == (d1 - d0).days, "住宿晚数应等于行程过夜数"
            if line["category"] in ("meal_allowance", "local_transport"):
                assert isinstance(line["days"], int)
                assert line["days"] == trip_days(c), "包干天数应为自然(日历)天数"

        # 申报合计必须等于明细行合计（R2 的"合计不符"样本是故意做错的）
        if "CLAIMED_TOTAL_MISMATCH" not in g["injected_defect"]:
            total = sum(Decimal(x["amount"]) for x in c["expense_lines"])
            assert Decimal(c["claimed_total"]) == total, f"{c['claim_id']} 申报合计与明细不符"

        att_ids = {a["att_id"] for a in c["attachments"]}
        assert len(att_ids) == len(c["attachments"]), "att_id 不能重复"
        for line in c["expense_lines"]:
            for aid in line["attachment_ids"]:
                assert aid in att_ids, f"{c['claim_id']} 引用了不存在的附件 {aid}"
        for att in c["attachments"]:
            assert att["kind"] == "einvoice_xml"
            assert att["file"].startswith(f"claims_xml/{c['claim_id']}/")


# ---------------------------------------------------------------- 3. 附件 XML
def test_attachments_exist_and_parse(claims):
    for c in claims:
        assert c["attachments"], f"{c['claim_id']} 至少应有一张数电票"
        for att in c["attachments"]:
            path = SYN / att["file"]
            assert path.is_file(), f"缺少附件文件 {att['file']}"
            root = ET.parse(path).getroot()
            assert root.tag == "EInvoice"
            number = root.findtext("Header/InvoiceNumber")
            assert number is not None and re.fullmatch(r"\d{20}", number), \
                f"{att['file']} 票号必须 20 位数字"
            assert root.findtext("Header/IssueDate")
            date.fromisoformat(root.findtext("Header/IssueDate"))
            assert root.findtext("Buyer/Name") and root.findtext("Buyer/TaxID")
            assert root.findtext("Seller/Name") and root.findtext("Seller/TaxID")
            assert root.find("Items/Item") is not None
            for tag in ("AmountWithoutTax", "TaxAmount", "TotalAmountWithTax",
                        "TotalAmountWithTaxInWords"):
                assert root.findtext(f"Totals/{tag}")


def test_invoice_arithmetic_consistent(claims, golds):
    """R1 样本以外，票面三条算术关系必须成立（ENT-09）。"""
    from gen_einvoice_xml import to_rmb_upper

    gold_by_id = {g["claim_id"]: g for g in golds}
    for c in claims:
        if "R1" in gold_by_id[c["claim_id"]]["expected_rule_ids"]:
            continue
        for att in c["attachments"]:
            root = xml_root(c, att)
            net = Decimal(root.findtext("Totals/AmountWithoutTax"))
            tax = Decimal(root.findtext("Totals/TaxAmount"))
            total = Decimal(root.findtext("Totals/TotalAmountWithTax"))
            assert net + tax == total, f"{att['file']} 不含税+税额 ≠ 价税合计"
            items_sum = sum(Decimal(it.findtext("Amount")) for it in root.findall("Items/Item"))
            assert items_sum == net, f"{att['file']} 明细合计 ≠ 不含税金额"
            words = root.findtext("Totals/TotalAmountWithTaxInWords")
            assert words == to_rmb_upper(total), f"{att['file']} 大写与小写不一致"
            for it in root.findall("Items/Item"):
                qty = Decimal(it.findtext("Quantity"))
                price = Decimal(it.findtext("UnitPrice"))
                amount = Decimal(it.findtext("Amount"))
                assert qty * price == amount, f"{att['file']} 数量×单价 ≠ 金额"


def test_buyer_matches_company_unless_r7(claims, golds):
    gold_by_id = {g["claim_id"]: g for g in golds}
    for c in claims:
        if "R7" in gold_by_id[c["claim_id"]]["expected_rule_ids"]:
            continue
        for att in c["attachments"]:
            root = xml_root(c, att)
            assert root.findtext("Buyer/Name") == c["company"]["name"]
            assert root.findtext("Buyer/TaxID") == c["company"]["tax_id"]


# ---------------------------------------------------------------- 4. 答案结构
def test_gold_fields(claims, golds, policy):
    for g in golds:
        assert set(g) == {"claim_id", "expected_status", "expected_rule_ids",
                          "expected_clause_ids", "injected_defect", "rationale"}
        assert g["expected_status"] in STATUSES
        assert isinstance(g["expected_rule_ids"], list)
        assert isinstance(g["expected_clause_ids"], list)
        for r in g["expected_rule_ids"]:
            assert r in HARD_RULES + SOFT_RULES, f"{g['claim_id']} 规则编号非法：{r}"
        assert len(set(g["expected_rule_ids"])) == len(g["expected_rule_ids"])
        for cid in g["expected_clause_ids"]:
            assert policy.has(cid), f"{g['claim_id']} 引用了制度库中不存在的条款 {cid}"
        assert g["injected_defect"], "injected_defect 不能为空"
        assert len(g["rationale"]) >= 20, "rationale 要写清条款号与算出的数字"


def test_rule_ids_and_status_agree(golds):
    """硬规则 BLOCK、软规则 WARN、干净单 PASS——四态没有被随意混用。"""
    for g in golds:
        rules = g["expected_rule_ids"]
        if not rules:
            assert g["expected_status"] == "PASS", f"{g['claim_id']} 无规则却不是 PASS"
            assert g["expected_clause_ids"] == []
            continue
        assert g["expected_clause_ids"], f"{g['claim_id']} 有问题却没给条款依据"
        if any(r.startswith("R") for r in rules):
            assert g["expected_status"] == "BLOCK"
        else:
            assert g["expected_status"] == "WARN"
        # rationale 至少要点出一条依据条款
        assert any(cid in g["rationale"] for cid in g["expected_clause_ids"]), \
            f"{g['claim_id']} rationale 没写条款号"


# ---------------------------------------------------------------- 5. 分布
def test_status_distribution(golds):
    st = Counter(g["expected_status"] for g in golds)
    assert st["PASS"] == 40, "必须是 40 张干净单"
    assert sum(v for k, v in st.items() if k != "PASS") == 80, "必须是 80 张问题单"


def test_rule_distribution(golds):
    single = Counter(g["expected_rule_ids"][0] for g in golds
                     if len(g["expected_rule_ids"]) == 1)
    for r in HARD_RULES:
        assert single[r] == 7, f"{r} 应各 7 张，实际 {single[r]}"
    for r in SOFT_RULES:
        assert single[r] == 4, f"{r} 应各 4 张，实际 {single[r]}"
    combos = [g for g in golds if len(g["expected_rule_ids"]) == 2]
    assert len(combos) == 8, "组合单应 8 张，每张含两个问题"
    assert all(len(g["expected_rule_ids"]) <= 2 for g in golds)


def test_city_coverage(claims):
    cities = {c["trip"]["destination_city"] for c in claims}
    assert len(cities) >= 15, f"至少覆盖 15 个城市，实际 {len(cities)}"
    assert PEAK_CITIES <= cities, f"缺少淡旺季城市：{PEAK_CITIES - cities}"


def test_peak_season_coverage(claims, city_table):
    """6 个淡旺季城市都要有旺季内与旺季外各至少 1 张。"""
    inside: Counter = Counter()
    outside: Counter = Counter()
    for c in claims:
        city = c["trip"]["destination_city"]
        if city not in PEAK_CITIES:
            continue
        month = int(c["trip"]["start_date"][5:7])
        assert c["trip"]["start_date"][:7] == c["trip"]["end_date"][:7], \
            "淡旺季城市的行程不应跨月（会让旺季判定产生歧义）"
        (inside if month in city_table[city]["peak"]["months"] else outside)[city] += 1
    for city in PEAK_CITIES:
        assert inside[city] >= 1, f"{city} 缺旺季内的单"
        assert outside[city] >= 1, f"{city} 缺旺季外的单"


def test_haikou_cross_year_peak(claims):
    """海口旺季跨自然年（11-2 月），必须有 12 月或 1 月的单。"""
    hit = [c for c in claims
           if c["trip"]["destination_city"] == "海口"
           and int(c["trip"]["start_date"][5:7]) in (12, 1)]
    assert hit, "海口必须有 12 月/1 月的跨年旺季单"
    december = [c for c in hit if c["trip"]["start_date"][5:7] == "12"]
    assert december, "跨年旺季单应落在 12 月（次年 1 月提交）"
    assert any(c["submitted_at"] > c["trip"]["end_date"] for c in december)


def test_level_coverage(claims):
    levels = Counter(c["employee"]["level"] for c in claims)
    for lv in ("minister", "director", "staff"):
        assert levels[lv] > 0, f"缺少职级 {lv}"


def test_boundary_claims(claims, golds, city_table):
    gold_by_id = {g["claim_id"]: g for g in golds}
    at_cap, over_cent, allowance_eq = 0, 0, 0
    for c in claims:
        g = gold_by_id[c["claim_id"]]
        hotel = line_of(c, "hotel")
        cap_total = cap_per_night(city_table, c) * hotel["nights"]
        amt = Decimal(hotel["amount"])
        if g["expected_status"] == "PASS" and amt == cap_total:
            at_cap += 1
        if amt == cap_total + Decimal("0.01"):
            over_cent += 1
            assert g["expected_status"] == "BLOCK" and "R5" in g["expected_rule_ids"]
        if g["expected_status"] == "PASS" and \
                Decimal(line_of(c, "meal_allowance")["amount"]) == meal_standard(city_table, c) and \
                Decimal(line_of(c, "local_transport")["amount"]) == transport_standard(c):
            allowance_eq += 1
    assert at_cap >= 1, "缺住宿恰好等于上限的 PASS 边界单"
    assert over_cent >= 1, "缺住宿超上限 0.01 元的 BLOCK 边界单"
    assert allowance_eq >= 1, "缺包干金额恰好等于标准的 PASS 边界单"


# ------------------------------------------------------- 6. R5 / R6 语义一致性
def test_r5_amount_direction(claims, golds, city_table):
    gold_by_id = {g["claim_id"]: g for g in golds}
    for c in claims:
        g = gold_by_id[c["claim_id"]]
        hotel = line_of(c, "hotel")
        cap_total = cap_per_night(city_table, c) * hotel["nights"]
        amt = Decimal(hotel["amount"])
        if "R5" in g["expected_rule_ids"] or "S1" in g["expected_rule_ids"]:
            assert amt > cap_total, f"{c['claim_id']} 标了 R5/S1 却没超上限"
        elif "R2" not in g["expected_rule_ids"]:
            assert amt <= cap_total, \
                f"{c['claim_id']} 住宿 {amt} 超上限 {cap_total} 却没标 R5"


def test_r6_amount_direction(claims, golds, city_table):
    gold_by_id = {g["claim_id"]: g for g in golds}
    for c in claims:
        g = gold_by_id[c["claim_id"]]
        meal = Decimal(line_of(c, "meal_allowance")["amount"])
        trans = Decimal(line_of(c, "local_transport")["amount"])
        if "R6" in g["expected_rule_ids"]:
            assert meal > meal_standard(city_table, c) or trans > transport_standard(c), \
                f"{c['claim_id']} 标了 R6 却没超包干"
        else:
            assert meal <= meal_standard(city_table, c), f"{c['claim_id']} 伙食超包干却没标 R6"
            assert trans <= transport_standard(c), f"{c['claim_id']} 交通超包干却没标 R6"


# ------------------------------------------------------------- 7. R3 判重语义
def test_r3_cross_claim_duplicates(claims, golds):
    """跨单重复：被判 R3 的单里，至少有一个票号出现在更早提交的单上。"""
    gold_by_id = {g["claim_id"]: g for g in golds}
    order = {c["claim_id"]: i for i, c in enumerate(claims)}
    numbers: dict[str, list[int]] = {}
    for idx, c in enumerate(claims):
        for att in c["attachments"]:
            num = xml_root(c, att).findtext("Header/InvoiceNumber")
            numbers.setdefault(num, []).append(idx)

    checked = 0
    for c in claims:
        g = gold_by_id[c["claim_id"]]
        if g["injected_defect"] != "DUPLICATE_INVOICE_CROSS_CLAIM":
            continue
        checked += 1
        nums = [xml_root(c, a).findtext("Header/InvoiceNumber") for a in c["attachments"]]
        earlier = [n for n in nums if min(numbers[n]) < order[c["claim_id"]]]
        assert earlier, f"{c['claim_id']} 的票号没有更早的报销记录，R3 不成立"
        partner = claims[min(numbers[earlier[0]])]
        assert partner["claim_id"] < c["claim_id"]
        assert partner["submitted_at"] <= c["submitted_at"]
        assert gold_by_id[partner["claim_id"]]["expected_status"] == "PASS", \
            "被重复的那张更早的单本身应保持干净"
    assert checked == 6, f"跨单重复样本应为 6 张，实际 {checked}"


def test_r3_in_claim_duplicate(claims, golds):
    gold_by_id = {g["claim_id"]: g for g in golds}
    hits = 0
    for c in claims:
        if gold_by_id[c["claim_id"]]["injected_defect"] != "DUPLICATE_INVOICE_IN_CLAIM":
            continue
        hits += 1
        nums = [xml_root(c, a).findtext("Header/InvoiceNumber") for a in c["attachments"]]
        dup = [n for n, cnt in Counter(nums).items() if cnt > 1]
        assert dup, "同单重复的样本里应有重复票号"
    assert hits == 1, "同单内重复样本应为 1 张"


# ---------------------------------------------------------- 8. R8 豁免样本
def test_r8_exemption_sample(claims, golds):
    """至少 1 张命中禁报词、但适用豁免条件的干净单（防误拦）。"""
    gold_by_id = {g["claim_id"]: g for g in golds}
    exempt = []
    for c in claims:
        if gold_by_id[c["claim_id"]]["expected_status"] != "PASS":
            continue
        text = "".join(
            (xml_root(c, a).findtext("Items/Item/Name") or "") +
            (xml_root(c, a).findtext("Seller/Name") or "")
            for a in c["attachments"])
        if "门票" in text:
            exempt.append((c, text))
    assert exempt, "缺少命中「门票」但应豁免的干净单"
    for c, text in exempt:
        assert any(k in text for k in ("机票", "航空", "运输", "铁路", "客运")), \
            f"{c['claim_id']} 的「门票」不在交通票语境，豁免不成立"


def test_r8_hits_are_real(claims, golds):
    """被判 R8 的单，票面确实含禁报词表里的词。"""
    words = json.loads((POLICY_DIR / "forbidden_items.json").read_text(encoding="utf-8"))
    vocab = {w for cat in words["categories"].values() for w in cat["words"]}
    gold_by_id = {g["claim_id"]: g for g in golds}
    for c in claims:
        if "R8" not in gold_by_id[c["claim_id"]]["expected_rule_ids"]:
            continue
        text = "".join(
            (xml_root(c, a).findtext("Items/Item/Name") or "") +
            (xml_root(c, a).findtext("Seller/Name") or "")
            for a in c["attachments"])
        assert any(w in text for w in vocab), f"{c['claim_id']} 标了 R8 但票面没有禁报词"


# ------------------------------------------------------------- 9. 可重复生成
def test_generator_is_deterministic():
    import gen_claims

    first = gen_claims.build_dataset()
    second = gen_claims.build_dataset()
    assert first[0] == second[0], "两次生成的输入不一致"
    assert first[1] == second[1], "两次生成的答案不一致"
    assert first[2] == second[2], "两次生成的 XML 不一致"
