"""Parse simplified synthetic invoice XML with entity-safe parsing and sample digest checks. Tax authority signature verification is not implemented."""
from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path

# 【中文逻辑】使用防范 XXE（XML外部实体展开注入攻击）的安全解析库
import defusedxml.ElementTree as ET

from ..schemas import AttachmentDoc, InvoiceLineItem


def parse_einvoice_xml(xml_path: str | Path) -> AttachmentDoc:
    """【中文逻辑】解析数电票 XML 文件并构造 AttachmentDoc 统一文档对象。

    参数：
        xml_path (str | Path): 数电发票 XML 文件的本地文件路径

    返回：
        AttachmentDoc: 包含发票号码、金额明细、验签结果与哈希的统一结构化数据
    """
    # 【中文逻辑】将传入路径标准化为 Path 对象
    p = Path(xml_path)

    # 【中文逻辑】读取原始二进制字节流，用于计算物理原件 SHA-256（查重依据）
    raw_bytes = p.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    # 【中文逻辑】使用 defusedxml 解析 XML 根节点，若含有恶意实体注入（XXE）将安全报错阻断
    root = ET.fromstring(raw_bytes)

    # =====================================================================
    # 一、数字签名与防篡改摘要（Signature Digest）验真
    # =====================================================================
    # 【中文逻辑】将字节解码为文本，并做换行符归一化（Windows 下 \\r\\n 统一替换为 \\n）
    raw_text = raw_bytes.decode("utf-8")
    normalized_text = raw_text.replace("\r\n", "\n")

    signature_valid: bool | None = None
    if "<Signature>" in normalized_text:
        # 【中文逻辑】截取 <Signature> 标签之前的所有正文文本作为摘要计算源
        content_before_signature = normalized_text.split("<Signature>")[0]
        expected_digest = hashlib.sha256(content_before_signature.encode("utf-8")).hexdigest()

        # 【中文逻辑】读取 XML 节点中的 <DigestValue>（预先写入的散列值）
        sig_node = root.find("Signature")
        digest_val = sig_node.findtext("DigestValue") if sig_node is not None else None

        # 【中文逻辑】比对计算所得摘要与票面记录摘要是否完全相等
        if digest_val and digest_val.strip() == expected_digest:
            signature_valid = True
        else:
            signature_valid = False

    # =====================================================================
    # 二、提取发票表头与主体信息（Header, Buyer, Seller）
    # =====================================================================
    header_node = root.find("Header")
    invoice_number = header_node.findtext("InvoiceNumber") if header_node is not None else None
    invoice_type = header_node.findtext("InvoiceType") if header_node is not None else None

    # 【中文逻辑】解析开票日期（如 "2026-09-08" -> date(2026, 9, 8)）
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

    # =====================================================================
    # 三、提取金额与价税合计（Totals）
    # =====================================================================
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

    # =====================================================================
    # 四、提取发票明细行（Items）
    # =====================================================================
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

    # =====================================================================
    # 五、组装返回 AttachmentDoc 对象（置信度固定 1.0）
    # =====================================================================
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
