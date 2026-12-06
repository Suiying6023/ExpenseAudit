"""Map OCR text to fields and verify total-amount grounding against recognized text."""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from ..llm_client import ResilientLLMClient
from ..schemas import AttachmentDoc, FieldGrounding
from .normalize import normalize_date_str


def _default_rapidocr_runner(image_path: str | Path) -> list[dict[str, Any]]:
    """【中文逻辑】默认本地 RapidOCR 识别器：调用 ONNX Runtime 进行文字检测与识别。"""
    try:
        from rapidocr_onnxruntime import RapidOCR

        engine = RapidOCR()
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
    """【中文逻辑】解析票据图片：本地 OCR -> LLM 字段提取 -> 原文 Grounding 回查。

    参数：
        image_path: 图片本地物理路径
        llm_client: 具备离线缓存与熔断保护的 LLM 客户端
        ocr_runner: 自定义 OCR 执行函数（单测注入或生产注入）

    返回：
        AttachmentDoc: 包含回查置信度与视觉定位坐标的附件对象
    """
    p = Path(image_path)
    # 【中文逻辑】读取图片二进制计算 SHA-256，用于跨单原图查重（ENT-07）
    raw_bytes = p.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    # =====================================================================
    # 一、本地 OCR 识别：提取文字框及其置信度
    # =====================================================================
    runner = ocr_runner or _default_rapidocr_runner
    boxes = runner(p)

    # =====================================================================
    # 二、构造 Prompt 并调用 LLM 执行结构化语义映射
    # =====================================================================
    ocr_lines = [f"[{idx}] {b.get('text', '')}" for idx, b in enumerate(boxes)]
    ocr_combined_text = "\n".join(ocr_lines)

    system_prompt = (
        "你是企业差旅报销票据抽取助手。从以下 OCR 识别文本中提取关键字段，输出严格 JSON：\n"
        '{"merchant": str|null, "issue_date": str|null, "total_amount": str, "invoice_number": str|null}\n'
        "要求：total_amount 提取最终实付/价税合计金额数字（如 '128.50'），不得包含货币符号。"
    )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": f"【票据 OCR 文本】:\n{ocr_combined_text}"},
    ]

    resp = llm_client.chat_completions(messages, temperature=0.0)
    raw_reply = resp["choices"][0]["message"].get("content") or "{}"

    # 【中文逻辑】安全解析 LLM 返回的 JSON 块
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

    # 【中文逻辑】金额转换
    try:
        total_amount = Decimal(str(total_amt_raw)) if total_amt_raw is not None else Decimal("0.00")
    except InvalidOperation:
        total_amount = Decimal("0.00")

    # =====================================================================
    # 三、防幻觉双向回查（Field Grounding）与置信度降级
    # =====================================================================
    field_grounding: dict[str, FieldGrounding] = {}
    clean_amt_str = str(total_amt_raw or "").strip()

    # 【中文逻辑】在所有 OCR 文本框中查找是否真实存在模型所说的金额数字
    matched_box: dict[str, Any] | None = None
    if clean_amt_str:
        for b in boxes:
            box_text = b.get("text", "")
            # 【中文逻辑】剔除货币符号与空格后检查子串包含
            sanitized_box_text = re.sub(r"[¥￥$,，元圆\s]", "", box_text)
            if (clean_amt_str in sanitized_box_text or clean_amt_str in box_text):
                matched_box = b
                break

    # 【中文逻辑】核心置信度判定：
    # 若模型提取的金额在所有 OCR 框中都找不到（发生幻觉），置信度直接降为 0.5（< 0.8）；
    # 若真实存在且识别置信度良好，保留高置信度（>= 0.85）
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
