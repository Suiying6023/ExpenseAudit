"""L1a 数电票 XML 解析器。

职责边界：
- 使用 `defusedxml` 防止 XXE 实体展开攻击；
- 只负责忠实抽取字段，不对价税不平或红字负数抛异常，交由 L2 硬规则 R1 出具带条款依据的驳回结论；
- 同时计算物理原件 SHA-256（供 ENT-07 查重）并核验内置 `<Signature><DigestValue>` 摘要。

摘要校验仅用于合成 XML 占位，生产环境对接税务查验接口。
"""
from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path

import defusedxml.ElementTree as ET

from ..schemas import AttachmentDoc, InvoiceLineItem


def parse_einvoice_xml(xml_path: str | Path) -> AttachmentDoc:
    """解析数电票 XML 并返回结构化的 `AttachmentDoc`（确定性抽取，置信度固定为 1.0）。"""
    p = Path(xml_path)
    raw_bytes = p.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    root = ET.fromstring(raw_bytes)

    # 摘要校验前统一归一化 CRLF，避免 Windows 换行符导致误判篡改
    normalized_text = raw_bytes.decode("utf-8").replace("\r\n", "\n")
    signature_valid: bool | None = None
    if "<Signature>" in normalized_text:
        content_before_signature = normalized_text.split("<Signature>")[0]
        expected_digest = hashlib.sha256(content_before_signature.encode("utf-8")).hexdigest()
        sig_node = root.find("Signature")
        digest_val = sig_node.findtext("DigestValue") if sig_node is not None else None
        signature_valid = bool(digest_val and digest_val.strip() == expected_digest)

    header_node = root.find("Header")
    invoice_number = header_node.findtext("InvoiceNumber") if header_node is not None else None
    invoice_type = header_node.findtext("InvoiceType") if header_node is not None else None

    issue_date_str = header_node.findtext("IssueDate") if header_node is not None else None
    issue_date: date | None = None
    if issue_date_str and issue_date_str.strip():
        issue_date = date.fromisoformat(issue_date_str.strip())

    buyer_node = root.find("Buyer")
    buyer_name = buyer_node.findtext("Name") if buyer_node is not None else None
    buyer_tax_id = buyer_node.findtext("TaxID") if buyer_node is not None else None

    seller_node = root.find("Seller")
    seller_name = seller_node.findtext("Name") if seller_node is not None else None
    seller_tax_id = seller_node.findtext("TaxID") if seller_node is not None else None

    totals_node = root.find("Totals")
    amount_without_tax: Decimal | None = None
    tax_amount: Decimal | None = None
    total_amount = Decimal("0.00")
    total_in_words: str | None = None

    if totals_node is not None:
        raw_amt_no_tax = totals_node.findtext("AmountWithoutTax")
        if raw_amt_no_tax is not None and raw_amt_no_tax.strip():
            amount_without_tax = Decimal(raw_amt_no_tax.strip())

        raw_tax = totals_node.findtext("TaxAmount")
        if raw_tax is not None and raw_tax.strip():
            tax_amount = Decimal(raw_tax.strip())

        raw_total = totals_node.findtext("TotalAmountWithTax")
        if raw_total is not None and raw_total.strip():
            total_amount = Decimal(raw_total.strip())

        total_in_words = totals_node.findtext("TotalAmountWithTaxInWords")

    items: list[InvoiceLineItem] = []
    items_parent = root.find("Items")
    if items_parent is not None:
        for it_node in items_parent.findall("Item"):
            name = it_node.findtext("Name") or ""
            spec = it_node.findtext("Spec") or ""
            unit = it_node.findtext("Unit") or ""

            raw_qty = it_node.findtext("Quantity")
            quantity = Decimal(raw_qty.strip()) if raw_qty and raw_qty.strip() else None

            raw_price = it_node.findtext("UnitPrice")
            unit_price = Decimal(raw_price.strip()) if raw_price and raw_price.strip() else None

            raw_item_amt = it_node.findtext("Amount")
            amount = Decimal(raw_item_amt.strip()) if raw_item_amt and raw_item_amt.strip() else Decimal("0.00")

            raw_rate = it_node.findtext("TaxRate")
            tax_rate = Decimal(raw_rate.strip()) if raw_rate and raw_rate.strip() else None

            raw_item_tax = it_node.findtext("TaxAmount")
            item_tax_amount = Decimal(raw_item_tax.strip()) if raw_item_tax and raw_item_tax.strip() else None

            items.append(
                InvoiceLineItem(
                    name=name,
                    spec=spec,
                    unit=unit,
                    quantity=quantity,
                    unit_price=unit_price,
                    amount=amount,
                    tax_rate=tax_rate,
                    tax_amount=item_tax_amount,
                )
            )

    return AttachmentDoc(
        source_kind="einvoice_xml",
        file_path=str(p),
        file_sha256=file_sha256,
        invoice_number=invoice_number,
        invoice_type=invoice_type,
        issue_date=issue_date,
        buyer_name=buyer_name,
        buyer_tax_id=buyer_tax_id,
        seller_name=seller_name,
        seller_tax_id=seller_tax_id,
        amount_without_tax=amount_without_tax,
        tax_amount=tax_amount,
        total_amount=total_amount,
        total_in_words=total_in_words,
        items=items,
        confidence=1.0,
        signature_valid=signature_valid,
        field_grounding={},
    )
