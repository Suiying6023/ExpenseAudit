"""L1b 票据图片 OCR 抽取与金额逐框回查。

流程：本地 RapidOCR 提取文字与 bbox → 语言模型做纯文本字段映射 → 在 OCR 文本框中回查金额。
若模型抽取的金额不在任何 OCR 文本框内，或命中框自身置信度过低，则将整体置信度降为 0.5（< 0.8），
由上游流水线安全转人工复核。
"""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from ..llm_client import ResilientLLMClient
from ..schemas import AttachmentDoc, FieldGrounding
from .normalize import normalize_date_str


@lru_cache(maxsize=1)
def _get_rapidocr_engine() -> Any:
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR()


def _default_rapidocr_runner(image_path: str | Path) -> list[dict[str, Any]]:
    """调用本地 RapidOCR 提取文字框、坐标与识别置信度。"""
    try:
        engine = _get_rapidocr_engine()
        result, _ = engine(str(image_path))
        boxes: list[dict[str, Any]] = []
        if result:
            for item in result:
                pts = item[0]
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                boxes.append(
                    {
                        "text": str(item[1]),
                        "bbox": [float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))],
                        "confidence": float(item[2]),
                    }
                )
        return boxes
    except Exception:
        return []


def extract_receipt_image(
    image_path: str | Path,
    *,
    llm_client: ResilientLLMClient,
    ocr_runner: Callable[[str | Path], list[dict[str, Any]]] | None = None,
) -> AttachmentDoc:
    """解析票据图片并执行金额文本回查，返回带定位信息与置信度的 `AttachmentDoc`。"""
    p = Path(image_path)
    raw_bytes = p.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    runner = ocr_runner or _default_rapidocr_runner
    boxes = runner(p)

    ocr_lines = [f"[{idx}] {b.get('text', '')}" for idx, b in enumerate(boxes)]
    ocr_combined_text = "\n".join(ocr_lines)

    system_prompt = (
        "你是企业差旅报销票据抽取助手。从以下 OCR 识别文本中提取关键字段，输出严格 JSON：\n"
        '{"merchant": str|null, "issue_date": str|null, "total_amount": str, "invoice_number": str|null}\n'
        "要求：total_amount 提取最终实付/价税合计金额数字（如 '128.50'），不得包含货币符号。"
    )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": f"票据 OCR 文本：\n{ocr_combined_text}"},
    ]

    resp = llm_client.chat_completions(messages, temperature=0.0)
    raw_reply = resp["choices"][0]["message"].get("content") or "{}"

    extracted: dict[str, Any] = {}
    try:
        cleaned = raw_reply.strip()
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end >= start:
            extracted = json.loads(cleaned[start : end + 1])
    except Exception:
        extracted = {}

    merchant = extracted.get("merchant")
    issue_date_raw = extracted.get("issue_date")
    total_amt_raw = extracted.get("total_amount")
    invoice_number = extracted.get("invoice_number")

    try:
        total_amount = Decimal(str(total_amt_raw)) if total_amt_raw is not None else Decimal("0.00")
    except InvalidOperation:
        total_amount = Decimal("0.00")

    # 金额回查：确认模型输出的金额确实出现在 OCR 原始文本框中
    field_grounding: dict[str, FieldGrounding] = {}
    clean_amt_str = str(total_amt_raw or "").strip()

    matched_box: dict[str, Any] | None = None
    if clean_amt_str:
        for b in boxes:
            box_text = b.get("text", "")
            sanitized_box_text = re.sub(r"[¥￥$,，元圆\s]", "", box_text)
            if any(Decimal(token) == total_amount for token in re.findall(r"-?\d+(?:\.\d+)?", sanitized_box_text)):
                matched_box = b
                break

    if matched_box is not None:
        field_grounding["total_amount"] = FieldGrounding(
            field_name="total_amount",
            matched_text=matched_box.get("text", ""),
            bbox=matched_box.get("bbox"),
            ocr_confidence=matched_box.get("confidence"),
        )
        box_conf = matched_box.get("confidence", 0.95)
        confidence = 0.5 if box_conf < 0.7 else max(0.85, float(box_conf))
    else:
        confidence = 0.5

    return AttachmentDoc(
        source_kind="receipt_ocr",
        file_path=str(p),
        file_sha256=file_sha256,
        invoice_number=str(invoice_number) if invoice_number else None,
        issue_date=normalize_date_str(str(issue_date_raw)) if issue_date_raw else None,
        seller_name=str(merchant) if merchant else None,
        total_amount=total_amount,
        confidence=confidence,
        signature_valid=None,
        field_grounding=field_grounding,
    )
