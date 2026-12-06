"""Interface placeholder for an end-to-end vision extractor; not implemented."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # schemas.py 由 WP1 产出；此处仅用于类型标注，运行时不导入
    from .schemas import AttachmentDoc


class VlmArmNotImplemented(NotImplementedError):
    """调用方应捕获本异常并把该臂标记为 skipped，而不是让整次评测失败。"""


def is_available() -> bool:
    """该臂当前是否可用。评测脚本据此决定是否把它列进报告。"""
    return False


def extract(image_path: str | Path, *, model: str = "Qwen/Qwen2.5-VL-3B-Instruct") -> "AttachmentDoc":
    """端到端 VLM 抽取：图片 -> AttachmentDoc。

    Args:
        image_path: 票据图片路径（jpg/png）。
        model: 本地视觉模型标识，默认 3B 4-bit 版本以适配 6 GB 显存。

    Returns:
        AttachmentDoc，字段与 `receipt_ocr.py` 完全一致，便于两条臂互换。

    Raises:
        VlmArmNotImplemented: 当前未实现。

    Notes:
        实现时必须做的一件事：即使模型不给 bbox，也要把 `field_grounding` 填成
        「模型输出值 → 该值在 OCR 文本中的匹配位置」，否则这个臂无法与主线做公平对比。
        不做这一步的对照实验是没有意义的——等于让一个不能自证的系统和一个能自证的系统比准确率。
    """
    raise VlmArmNotImplemented(
        "端到端 VLM 臂未实现（2026-10-23 决定只留接口）。"
        "实现方法见本模块 docstring；评测时请捕获本异常并跳过该臂。"
    )
