"""端到端 VLM 票据抽取对照位（仅保留接口，当前未实现）。

主线方案在 `receipt_ocr.py`：本地 RapidOCR 提取文字与坐标 → 语言模型映射字段 → 金额逐框回查。
本模块为 `eval/run_ablation.py --arm vlm` 预留同一 `AttachmentDoc` 返回接口，方便后续接入
本地视觉模型（如 4-bit `Qwen2.5-VL-3B-Instruct`）做准确率、耗时与可追溯性对照。
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..schemas import AttachmentDoc


class VlmArmNotImplemented(NotImplementedError):
    """调用方捕获后将该对照臂记为 skipped。"""


def is_available() -> bool:
    return False


def extract(image_path: str | Path, *, model: str = "Qwen/Qwen2.5-VL-3B-Instruct") -> "AttachmentDoc":
    """端到端 VLM 票据抽取占位接口，返回与 `receipt_ocr.py` 一致的 `AttachmentDoc`。"""
    raise VlmArmNotImplemented(
        "端到端 VLM 对照臂未实现；评测脚本请捕获本异常并跳过该臂。"
    )
