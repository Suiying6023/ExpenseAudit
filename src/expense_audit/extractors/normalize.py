"""票据字段归一化与人民币大写工具（供 L1 抽取评测与 L2 硬规则复用）。

口径对齐 `data/processed/NORMALIZATION.md` 与 `data/policy/travel_policy_v2026.md`：
1. **不猜原则**：日期缺少四位年份（如 POS 小票 `09-09 11:21`）一律返回 `None`，
   绝不用单号或当前年份硬凑，避免伪造日期触发错误的 `R4` 行程拦截。
2. **抬头归一化（`§ENT-02` / `R7`）**：统一全角/半角字母数字与中文括号 `（）-> ()`、剔除空白，
   消除 OCR 或开票系统全半角括号差异造成的假阳性误拦。
3. **人民币大写（`§ENT-09` / `R1`）**：纯确定性转换 `Decimal -> 中文大写`（如 `848.00 -> 捌佰肆拾捌元整`），
   供 `hard_rules.py` 核对数电票大写与小写是否一致。
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_WS_RE = re.compile(r"\s+")
_CURRENCY_CLEAN_RE = re.compile(r"[¥￥$,，元圆RMBrmb\s]")
_AMOUNT_EXTRACT_RE = re.compile(r"-?\d+(?:\.\d+)?")

_DATE_PATTERNS = [
    re.compile(r"(?P<y>(?:19|20)\d{2})[-/.年](?P<m>\d{1,2})[-/.月](?P<d>\d{1,2})日?"),
    re.compile(r"^(?P<y>(?:19|20)\d{2})(?P<m>\d{2})(?P<d>\d{2})$"),
]

_DIGITS = "零壹贰叁肆伍陆柒捌玖"
_UNITS = ["", "拾", "佰", "仟"]
_SECTIONS = ["", "万", "亿"]


def normalize_company_name(name: str | None) -> str:
    """公司抬头归一化：NFKC 全半角折叠 + 括号统一为半角 + 去全部空白。"""
    if not name:
        return ""
    folded = unicodedata.normalize("NFKC", name)
    folded = folded.replace("（", "(").replace("）", ")")
    return _WS_RE.sub("", folded)


def normalize_tax_id(tax_id: str | None) -> str:
    """纳税人识别号归一化：NFKC + 去空白 + 转大写。"""
    if not tax_id:
        return ""
    return _WS_RE.sub("", unicodedata.normalize("NFKC", tax_id)).upper()


def normalize_amount_str(raw: str | int | Decimal | None) -> Decimal | None:
    """将票面金额文本解析为两位小数 Decimal；无法唯一解析时返回 None（拒绝 float）。"""
    if raw is None:
        return None
    if isinstance(raw, float):
        raise TypeError("金额归一化拒绝二进制 float 输入，请传入 str 或 Decimal")
    if isinstance(raw, Decimal):
        return raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if isinstance(raw, int):
        return Decimal(raw).quantize(Decimal("0.01"))

    cleaned = _CURRENCY_CLEAN_RE.sub("", str(raw).strip())
    if not cleaned:
        return None
    try:
        val = Decimal(cleaned)
    except InvalidOperation:
        m = _AMOUNT_EXTRACT_RE.search(cleaned)
        if not m:
            return None
        try:
            val = Decimal(m.group(0))
        except InvalidOperation:
            return None
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def normalize_date_str(raw: str | None) -> date | None:
    """解析含完整四位年份的票面日期；缺年份或非法日历日期返回 None。"""
    if not raw:
        return None
    text = unicodedata.normalize("NFKC", raw.strip())
    for pat in _DATE_PATTERNS:
        m = pat.search(text)
        if m:
            try:
                return date(int(m.group("y")), int(m.group("m")), int(m.group("d")))
            except ValueError:
                return None
    return None


def _four_digits_to_upper(n: int) -> str:
    out: list[str] = []
    zero_pending = False
    for idx, ch in enumerate(f"{n:04d}"):
        digit = int(ch)
        pos = 3 - idx
        if digit == 0:
            zero_pending = True
            continue
        if zero_pending and out:
            out.append("零")
        zero_pending = False
        out.append(_DIGITS[digit] + _UNITS[pos])
    return "".join(out)


def to_rmb_upper(amount: Decimal | str) -> str:
    """金额转标准中文大写，如 `Decimal('848.00') -> '捌佰肆拾捌元整'`。"""
    if isinstance(amount, float):
        raise TypeError("to_rmb_upper 拒绝 float 输入")
    dec = Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if dec < 0:
        return "负" + to_rmb_upper(-dec)

    yuan = int(dec)
    cents = int((dec - Decimal(yuan)) * 100)
    jiao, fen = cents // 10, cents % 10

    if yuan == 0:
        head = "零元"
    else:
        parts: list[str] = []
        sec_idx = 0
        rest = yuan
        while rest > 0:
            chunk = rest % 10000
            if chunk:
                parts.append(_four_digits_to_upper(chunk) + _SECTIONS[sec_idx])
            elif parts and not parts[-1].startswith("零"):
                parts.append("零")
            rest //= 10000
            sec_idx += 1
        head = "".join(reversed(parts)).rstrip("零") + "元"

    if jiao == 0 and fen == 0:
        return head + "整"
    tail = ""
    if jiao:
        tail += _DIGITS[jiao] + "角"
    elif fen:
        tail += "零"
    if fen:
        tail += _DIGITS[fen] + "分"
    return head + tail
