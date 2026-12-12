"""生成 20 份数电票 XML 样本 + 金标。

**关于真实性（写进 README 也要说清楚）**
真实数电票的 XML 是《电子凭证会计数据标准》（财会便函〔2023〕18 号）定义的，
含完整数字签名，由税务系统签发。本项目**没有真实票据样本**，因此这里的 XML 是
按该标准公布的**要素清单**建模的简化版本：

    发票号码、开票日期、购买方信息、销售方信息、项目名称、规格型号、单位、数量、
    单价、金额、税率/征收率、税额、合计、价税合计（大写、小写）、备注、开票人

差异点（诚实标注，不假装是真实样本）：
1. 不含真实数字签名。<Signature> 里只有 SHA-256 摘要，用来说明"原件可验真"这个位置在哪。
2. 不含动态二维码、不含特定业务（旅客运输/建筑服务等）的扩展字段。
3. 发票号码按 20 位规则编造：年度后两位 + 行政区划 + 渠道 + 顺序码。

**这个设计本身就是要讲的东西**：有结构的数据不该交给大模型读。
XML 里的金额、税额、价税合计是三个独立字段，算术关系可以精确校验；
让 VLM 去看图读这几个数，等于把确定性信息降级成概率输出。

用法：
    python scripts/gen_einvoice_xml.py
输出：
    data/synthetic/einvoice_xml/*.xml       20 份样本
    data/synthetic/einvoice_xml/_gold.jsonl 金标（缺陷类型 + 期望命中规则）
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "data" / "synthetic" / "_einvoice_cases.json"
OUT_DIR = ROOT / "data" / "synthetic" / "einvoice_xml"

# 缺陷类型 -> 期望被哪条规则抓到（规则名与 hard_rules.py 对齐）
EXPECTED_RULE = {
    "NORMAL": None,
    "TAX_SUM_MISMATCH": "R1",
    "ITEMS_SUM_MISMATCH": "R1",
    "AMOUNT_IN_WORDS_MISMATCH": "R1",
    "DUPLICATE_NUMBER": "R3",
    "CROSS_YEAR": "S4",
    "BUYER_TAXID_WRONG": "R7",
    "BUYER_NAME_WRONG": "R7",
    "FORBIDDEN_ITEM": "R8",
    "NUMBER_YEAR_MISMATCH": "R1",
    "RED_INVOICE": "R1",
}

DIGITS = "零壹贰叁肆伍陆柒捌玖"
UNITS = ["", "拾", "佰", "仟"]
SECTIONS = ["", "万", "亿"]


def _four(n: int) -> str:
    """0-9999 转中文大写，内部函数。"""
    out = []
    zero = False
    for i, ch in enumerate(f"{n:04d}"):
        d = int(ch)
        pos = 3 - i
        if d == 0:
            zero = True
            continue
        if zero and out:
            out.append("零")
        zero = False
        out.append(DIGITS[d] + UNITS[pos])
    return "".join(out)


def to_rmb_upper(amount: Decimal) -> str:
    """金额转中文大写，如 848.00 -> 捌佰肆拾捌元整。"""
    if amount < 0:
        return "负" + to_rmb_upper(-amount)
    yuan = int(amount)
    cents = int((amount - yuan) * 100)
    jiao, fen = cents // 10, cents % 10

    if yuan == 0:
        head = "零元"
    else:
        parts, idx, rest = [], 0, yuan
        while rest > 0:
            chunk = rest % 10000
            if chunk:
                parts.append(_four(chunk) + SECTIONS[idx])
            elif parts and not parts[-1].startswith("零"):
                parts.append("零")
            rest //= 10000
            idx += 1
        head = "".join(reversed(parts)).rstrip("零") + "元"

    if jiao == 0 and fen == 0:
        return head + "整"
    tail = ""
    if jiao:
        tail += DIGITS[jiao] + "角"
    elif fen:
        tail += "零"
    if fen:
        tail += DIGITS[fen] + "分"
    return head + tail


def build_xml(case: dict, buyer: dict) -> str:
    items_xml = []
    for it in case["items"]:
        items_xml.append(
            "    <Item>\n"
            f"      <Name>{escape(it['name'])}</Name>\n"
            f"      <Spec>{escape(it.get('spec', ''))}</Spec>\n"
            f"      <Unit>{escape(it.get('unit', ''))}</Unit>\n"
            f"      <Quantity>{it['quantity']}</Quantity>\n"
            f"      <UnitPrice>{it['unit_price']}</UnitPrice>\n"
            f"      <Amount>{it['amount']}</Amount>\n"
            f"      <TaxRate>{it['tax_rate']}</TaxRate>\n"
            f"      <TaxAmount>{it['tax_amount']}</TaxAmount>\n"
            "    </Item>"
        )

    t = case["totals"]
    total = Decimal(t["total"])
    words = t.get("total_in_words_override") or to_rmb_upper(total)
    buyer = case.get("buyer", buyer)

    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<EInvoice>\n'
        "  <Header>\n"
        f"    <InvoiceNumber>{case['invoice_number']}</InvoiceNumber>\n"
        f"    <InvoiceType>{escape(case['invoice_type'])}</InvoiceType>\n"
        f"    <IssueDate>{case['issue_date']}</IssueDate>\n"
        f"    <Issuer>{escape(case['issuer'])}</Issuer>\n"
        "  </Header>\n"
        "  <Buyer>\n"
        f"    <Name>{escape(buyer['name'])}</Name>\n"
        f"    <TaxID>{buyer['tax_id']}</TaxID>\n"
        "  </Buyer>\n"
        "  <Seller>\n"
        f"    <Name>{escape(case['seller']['name'])}</Name>\n"
        f"    <TaxID>{case['seller']['tax_id']}</TaxID>\n"
        "  </Seller>\n"
        "  <Items>\n" + "\n".join(items_xml) + "\n  </Items>\n"
        "  <Totals>\n"
        f"    <AmountWithoutTax>{t['amount_without_tax']}</AmountWithoutTax>\n"
        f"    <TaxAmount>{t['tax_amount']}</TaxAmount>\n"
        f"    <TotalAmountWithTax>{t['total']}</TotalAmountWithTax>\n"
        f"    <TotalAmountWithTaxInWords>{escape(words)}</TotalAmountWithTaxInWords>\n"
        "  </Totals>\n"
        f"  <Remark>{escape(case.get('remark', ''))}</Remark>\n"
        "  <Signature>\n"
        "    <DigestMethod>SHA-256</DigestMethod>\n"
        "    <DigestValue>{digest}</DigestValue>\n"
        "  </Signature>\n"
        "</EInvoice>\n"
    )
    # 摘要覆盖除 Signature 以外的全部内容，模拟"原件可验真"的位置
    digest = hashlib.sha256(body.split("<Signature>")[0].encode("utf-8")).hexdigest()
    return body.replace("{digest}", digest)


def main() -> None:
    spec = json.loads(CASES.read_text(encoding="utf-8"))
    buyer = spec["meta"]["buyer_company"]
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    gold_lines = []
    for case in spec["cases"]:
        xml = build_xml(case, buyer)
        (OUT_DIR / case["file"]).write_text(xml, encoding="utf-8")
        gold_lines.append(
            json.dumps(
                {
                    "file": case["file"],
                    "invoice_number": case["invoice_number"],
                    "issue_date": case["issue_date"],
                    "defect": case["defect"],
                    "expected_rule": EXPECTED_RULE[case["defect"]],
                    "note": case.get("note", ""),
                },
                ensure_ascii=False,
            )
        )

    (OUT_DIR / "_gold.jsonl").write_text("\n".join(gold_lines) + "\n", encoding="utf-8")

    from collections import Counter

    cnt = Counter(c["defect"] for c in spec["cases"])
    print(f"写出 {len(spec['cases'])} 份 XML -> {OUT_DIR}")
    print(f"金标 -> {OUT_DIR / '_gold.jsonl'}")
    print("缺陷分布：" + "，".join(f"{k}={v}" for k, v in sorted(cnt.items())))


if __name__ == "__main__":
    main()
