#!/usr/bin/env python3
"""从 CC-OCR（HF ``wulipc/CC-OCR``, MIT）原始 TSV 构建 200 张中文票据抽取评测集。

用途：L1 抽取层 G1 闸的**金标**。金标只来自 TSV 的 ``answer`` 列（人工标注的 JSON 真值），
本脚本不跑 OCR、不调用任何模型/API、不做常识补全：原 answer 里没有的字段一律 ``null``。

设计约束
--------
* **确定性**：固定随机种子、固定候选排序、固定配额；同一份原始数据重复运行产出逐字节一致。
* **只读原始数据**：``data/raw/`` 只读，输出只写 ``data/processed/``。
* **可追溯**：每行记录 ``field_source``（归一化字段 ← 原 answer 的哪个键路径）
  与 ``*_raw``（规范化前的原始字符串），便于人工复核与错例分析。

用法
----
    .\\.venv\\Scripts\\python.exe scripts\\build_kie_subset.py            # 正式构建
    .\\.venv\\Scripts\\python.exe scripts\\build_kie_subset.py --dry-run   # 只统计，不落盘
    .\\.venv\\Scripts\\python.exe scripts\\build_kie_subset.py --dry-run --dump-samples DIR
"""

from __future__ import annotations

import argparse
import base64
import csv
import datetime as _dt
import json
import random
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

# ---------------------------------------------------------------- 路径与常量

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw" / "cc-ocr"
PROCESSED_DIR = DATA_DIR / "processed"
IMAGE_DIR = PROCESSED_DIR / "images"
OUT_JSONL = PROCESSED_DIR / "kie_eval_200.jsonl"
OUT_STATS = PROCESSED_DIR / "kie_eval_200.stats.json"

SOURCE_FILES = (
    "kie__open_category__COLD_CELL_600.tsv",
    "kie__open_category__COLD_SIBR_400.tsv",
)
FILE_TAG = {
    "kie__open_category__COLD_CELL_600.tsv": "cell",
    "kie__open_category__COLD_SIBR_400.tsv": "sibr",
}

SEED = 20261030
TOTAL_SAMPLES = 200
DEV_SAMPLES = 50  # 其余进 test

# 按报销相关度分层的抽取配额（池子不够就从别的类按轮次补，见 allocate_quotas）
QUOTA_TARGET = {
    "restaurant": 60,
    "retail": 45,
    "hotel": 25,
    "transport": 15,
    "medical": 40,
    "other": 15,
}
DOC_TYPES = ("restaurant", "retail", "hotel", "transport", "medical", "other")

# 中文判定阈值（见 NORMALIZATION.md「语种筛选」）
MIN_CJK_CHARS = 20        # answer 里至少这么多汉字
MIN_CJK_KEY_RATIO = 0.55  # 键名含汉字的比例（双语票的键是「合计 Total」这种，所以不用"纯中文键"）

# CSV 单元格里塞了 base64 图片，默认 131072 的字段上限会直接炸
csv.field_size_limit(10 ** 9)

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


# ---------------------------------------------------------------- 通用工具


def nfkc(text: str) -> str:
    """全角 → 半角（`￥`、`，`、全角数字、全角括号统一），便于正则处理。"""
    return unicodedata.normalize("NFKC", text)


def clean_text(value) -> str:
    """把 answer 里的叶子值转成去掉首尾空白的字符串。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    return str(value).strip()


@dataclass
class Leaf:
    """answer JSON 的一个叶子：完整键路径 + 键链 + 原值。"""

    path: str          # 例：`菜目小计.菜品总金额` / `费用详单[0].金额`
    chain: tuple       # 例：('菜目小计', '菜品总金额')，不含列表下标
    value: object

    @property
    def key(self) -> str:
        return self.chain[-1] if self.chain else ""

    @property
    def in_list(self) -> bool:
        return "[" in self.path


def flatten(node, path: str = "", chain: tuple = (), out: list | None = None) -> list:
    """递归展开 answer，返回全部叶子（保持 JSON 内顺序，保证确定性）。"""
    if out is None:
        out = []
    if isinstance(node, dict):
        for k, v in node.items():
            k = str(k)
            flatten(v, f"{path}.{k}" if path else k, chain + (k,), out)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            flatten(v, f"{path}[{i}]", chain, out)
    else:
        out.append(Leaf(path=path, chain=chain, value=node))
    return out


def cjk_count(text: str) -> int:
    return len(CJK_RE.findall(text))


def answer_text(answer) -> str:
    """answer 全部键 + 值的拼接文本，用于中文判定与关键词打分。"""
    return json.dumps(answer, ensure_ascii=False)


def is_chinese(answer, leaves: list) -> bool:
    """中文票据判定：汉字足够多 + 键名以中文为主（允许「合计 Total」这类双语键）。"""
    keys = [leaf.key for leaf in leaves if leaf.key]
    if not keys:
        return False
    zh_keys = sum(1 for k in keys if CJK_RE.search(k))
    if zh_keys / len(keys) < MIN_CJK_KEY_RATIO:
        return False
    return cjk_count(answer_text(answer)) >= MIN_CJK_CHARS


# ---------------------------------------------------------------- 金额归一化

# 负向：键名含这些词时，里面的数字不是"票面总额"，不参与候选。
# 同时，只要键链上任何一层命中黑名单，整个叶子就跳过
# （`现金支付.实收金额`、`汇总.西药费.小计.金额` 都是分项而不是票面总额）。
AMOUNT_KEY_BLOCK = (
    # 数量/单价/税额：明细行属性
    "大写", "数量", "人数", "客数", "单价", "价格", "原价", "成本价", "税额",
    "税率", "积分", "件数", "重量", "面积", "天数", "次数", "起点",
    # 结算附属项：不是票面总额
    "找零", "余额", "折扣", "折让", "优惠", "抹零", "封顶", "赠送", "押金",
    "手续费", "标准", "比例",
    # 标识类：号码不是金额
    "号码", "编号", "代码", "卡号", "账号", "日期", "时间", "备注", "页码", "序号",
    # 经办人/收款员：值往往是员工号
    "收款人", "收费员", "收款员", "收银员", "开票人", "经办人", "操作员", "服务员",
    # 单位/个人：值是机构名或个人信息，不是金额
    "单位", "个人",
    # 支付渠道拆分：个人自付/医保/现金/线上支付，都不是票面总额
    "个人支付", "个人账户", "个人自负", "个人自费", "统筹", "医保", "现金",
    "支付宝", "微信", "刷卡", "银联", "其他", "基金",
    # 预交/补交/起付：预缴押金、补缴款、报销起付线，都不是本次票面总额
    "预缴", "补缴", "起付", "预交", "充值", "退费", "退款", "项目及",
)

# 正向分层：层号越小越"权威"。同层内按元组里的先后顺序决定优先级。
AMOUNT_TIERS: tuple[tuple[str, ...], ...] = (
    # T0 —— 票面总额（收银台打印的"合计"类字段）
    (
        "合计", "合计金额", "合计(元)", "合计金额(元)", "合计(小写)", "合计小写",
        "合计人民币", "合计金额AMOUNT", "总计", "总金额", "总额", "金额合计",
        "金额总计", "总计金额", "价税合计", "TOTAL", "Total", "TOTAL合计",
        "总金额TOTAL", "本次合计", "本页合计小写", "本单总计金额小写",
        "合计(数字)", "应收合计", "消费合计", "收费合计", "费用合计", "收款总金额",
        "项目合计", "小计",
    ),
    # T1 —— 应付/应收（票面应付金额）
    (
        "应付金额", "应付", "应付款", "应付总额", "应交金额", "应缴金额",
        "本月应缴金额合计", "应收", "应收金额", "应收总额", "欠费总额",
    ),
    # T2 —— 实收/实付（实际收款）
    (
        "实收", "实收金额", "实付", "实付金额", "已收", "收费", "收费金额",
        "收款", "收款金额",
    ),
    # T3 —— 消费额（餐饮/零售小票习惯写法）
    (
        "消费", "消费金额", "消费总额", "消费总计", "实际消费金额", "当前消费总额",
        "当日消费", "菜品消费", "菜品金额", "交易金额", "AMOUNT交易金额",
        "最终金额", "Finalamount",
    ),
    # T4 —— 交通票据
    ("票价", "票价(元)", "车票金额", "金额Fare", "Fare"),
    # T5 —— 通用兜底：只有前面全都没有时才用
    ("金额", "AMOUNT", "Amount", "支付金额", "支付", "通行费", "总价"),
)

AMOUNT_DEMOTE = 2.0  # 纯整数且无货币符号的候选降权（多为"合计数量"这类误命中）
CURRENCY_HINT = re.compile(r"[￥¥$]|RMB|人民币|元|圆|整")

# 「XX费小计」是费用分类小计（中药费小计/西药费小计…），不是票面总额
SUBTOTAL_CATEGORY = (
    "药费", "检查费", "治疗费", "床位费", "材料费", "化验费", "诊察费",
    "手术费", "护理费", "费用", "项目", "类别", "明细", "分项", "当页",
)


def is_category_subtotal(key: str, depth: int) -> bool:
    """判断一个"小计/分类合计"键是不是分项（不是票面总额）。

    * 嵌套（depth > 1）且键名以「合计」结尾又不是裸「合计」→ 分类合计
      （`汇总.特色招牌菜合计.惠后` 是招牌菜这一类的小计）
    * 嵌套且键名含「小计」→ 分项小计
    * 顶层裸「小计」保留（很多小票只有这一个合计）；顶层「XX费小计」按分类小计处理
    """
    compact = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff()]", "", nfkc(key).replace(" ", ""))
    if depth > 1:
        if "小计" in compact:
            return True
        if compact.endswith("合计") and compact != "合计":
            return True
    if "小计" not in compact:
        return False
    if compact == "小计":
        return False
    return any(cat in compact for cat in SUBTOTAL_CATEGORY)


def amount_key_blocked(key: str) -> bool:
    """硬负向：键名命中这些词，说明这一层不是票面总额（数量/单价/现金/个人/单位…）。"""
    k = nfkc(key).replace(" ", "")
    compact = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff()]", "", k)
    if not compact:
        return True
    return any(bad in compact for bad in AMOUNT_KEY_BLOCK)


def amount_key_rank(key: str) -> float | None:
    """给 answer 里的一个键名（或路径片段）打分；越小的 rank 越优先。"""
    k = nfkc(key).replace(" ", "")
    if not k:
        return None
    compact = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff()]", "", k)
    if not compact:
        return None
    if amount_key_blocked(compact):
        return None
    # 顶层裸「小计」当总额用，但排在所有"合计/总金额"类之后
    if compact == "小计":
        return 4.0
    # 「应收小计 / 消费小计 / 菜目小计」是分项合计：不禁止，但整体降权，
    # 只在没有更权威的票面总额时才用
    subtotal = "小计" in compact

    def _demote(rank: float) -> float:
        return rank + 3.0 if subtotal else rank

    for tier, names in enumerate(AMOUNT_TIERS):
        for pos, name in enumerate(names):
            if compact == nfkc(name).replace(" ", ""):
                return _demote(tier + pos / 1000.0)
    best_sub: tuple[float, int] | None = None
    for tier, names in enumerate(AMOUNT_TIERS):
        for pos, name in enumerate(names):
            name_c = nfkc(name).replace(" ", "")
            if len(name_c) >= 2 and name_c in compact:
                # 子串命中排在同层精确命中之后；**长键优先**
                # （`菜品总金额` 该命中 `菜品总金额` 而不是更短的 `金额`）
                cand = (tier + 0.5 + pos / 1000.0 - len(name_c) / 10000.0, -len(name_c))
                if best_sub is None or cand < best_sub:
                    best_sub = cand
    if best_sub is not None:
        return _demote(best_sub[0])
    if "合计" in compact or "总计" in compact or "总金额" in compact or "总额" in compact:
        return _demote(0.45)
    if "金额" in compact or "AMOUNT" in compact.upper():
        return _demote(5.5)
    if subtotal:
        return 5.8
    return None


def parse_amount(value) -> Decimal | None:
    """把 `￥4350.00元` / `3，000.00` / `RMB:850.00元` / `整 65.00` 规范成两位小数。

    规则：NFKC → 去货币符号与千分位 → 取第一段数字 → Decimal → 量化到 0.01。
    负数、0、超过 1e9 的一律视为无效（避免把年份/编号当成金额）。
    """
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    raw = clean_text(value)
    if not raw:
        return None
    s = nfkc(raw)
    s = re.sub(r"(RMB|rmb|Rmb|人民币)", "", s)
    s = re.sub(r"[￥¥$，,\s]", "", s)
    s = re.sub(r"(元整|元|圆整|圆|整)", "", s)
    m = re.search(r"\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        d = Decimal(m.group(0))
    except InvalidOperation:  # pragma: no cover - 正则已保证格式
        return None
    if d <= 0 or d >= Decimal("1000000000"):
        return None
    return d.quantize(Decimal("0.01"))


def find_total_amount(leaves: list) -> tuple[Decimal | None, str | None, str | None]:
    """在 answer 里找票面总额，返回 (金额, 键路径, 原始字符串)。

    两条结构性排除（见 NORMALIZATION.md）：
    1. 路径含 `[i]`（明细行）的金额不当总额——那是菜品行/费用行的小计；
    2. 键链上任何一层命中负向词（数量/单价/找零/现金/医保/收款员…）整条跳过。
    通用兜底层（`金额`/`AMOUNT`）只接受**顶层**键，避免 `某套餐.金额` 这类子项被当成总额。
    """
    cands: list[tuple[float, int, Leaf, str]] = []
    for idx, leaf in enumerate(leaves):
        if leaf.in_list:
            continue
        if any(amount_key_blocked(seg) for seg in leaf.chain):
            continue
        if any(is_category_subtotal(seg, depth) for depth, seg in enumerate(leaf.chain, start=1)):
            continue
        raw = clean_text(leaf.value)
        if not raw:
            continue
        # 键链上任一片段命中金额词即可（`票价.金额` 用 `票价` 的优先级）
        best: float | None = None
        for seg in (leaf.key, *(reversed(leaf.chain[:-1]))):
            r = amount_key_rank(seg)
            if r is not None and (best is None or r < best):
                best = r
        if best is None:
            continue
        if best >= 5.0 and "." in leaf.path:
            continue  # 通用「金额」只认顶层键
        amount = parse_amount(raw)
        if amount is None:
            continue
        rank = best
        if "." not in nfkc(raw) and not CURRENCY_HINT.search(raw):
            rank += AMOUNT_DEMOTE
        cands.append((rank, idx, leaf, raw))
    if not cands:
        return None, None, None
    cands.sort(key=lambda c: (c[0], c[1]))
    _rank, _idx, leaf, raw = cands[0]
    return parse_amount(raw), leaf.path, raw


# ---------------------------------------------------------------- 日期归一化

DATE_KEY_PRIORITY = (
    # 明确的业务日期字段（住宿单里「入住日期」优先于「离店日期」：费用发生在入住日）
    ("日期", "开票日期", "开具日期", "交易日期", "消费日期", "结账日期", "结帐日期",
     "收费日期", "就诊日期", "入院日期", "出院日期", "入住日期", "抵店日期",
     "到店日期", "抵达日期", "离店日期",
     "乘车日期", "乘船日期", "出票日期", "打印日期", "填制日期", "申请日期",
     "开单日期", "单据日期", "订单日期", "送货日期", "抄表日期"),
    # 结算/打印时间戳（票据的记账日期）
    ("结账时间", "结帐时间", "结束时间", "付款时间", "制单时间", "印单时间",
     "打印时间", "出票时间", "交易时间", "收费时间", "消费时间", "售出时间",
     "开票时间", "发生时间"),
    # 业务开始时间（通常同一天，但没有结算时间时才用）
    ("开台时间", "开始时间", "下单时间", "点餐时间", "入住时间", "乘车时间",
     "开船时间", "发车时间", "就诊时间"),
    # 兜底
    ("日期时间", "时间", "DATE", "Date", "date"),
)
DATE_BLOCK = ("有效期", "至", "截止", "到期", "出生", "打印次数", "已打印")

DATE_FULL_RE = re.compile(
    r"(?P<y>(?:19|20)\d{2})\s*[-/.年]\s*(?P<m>\d{1,2})\s*[-/.月]\s*(?P<d>\d{1,2})\s*日?"
)
DATE_COMPACT_RE = re.compile(r"^(?P<y>(?:19|20)\d{2})(?P<m>\d{2})(?P<d>\d{2})$")


def date_key_rank(key: str) -> float | None:
    k = nfkc(key).replace(" ", "")
    if not k:
        return None
    for bad in DATE_BLOCK:
        if bad in k:
            return None
    for tier, names in enumerate(DATE_KEY_PRIORITY):
        for pos, name in enumerate(names):
            if k == nfkc(name).replace(" ", ""):
                return tier + pos / 1000.0
    best_sub: float | None = None
    for tier, names in enumerate(DATE_KEY_PRIORITY):
        for pos, name in enumerate(names):
            name_c = nfkc(name).replace(" ", "")
            if name_c and name_c in k:
                # 子串命中：**长键优先**（`入住日期` 胜 `日期`）
                cand = tier + 0.5 + pos / 1000.0 - len(name_c) / 10000.0
                if best_sub is None or cand < best_sub:
                    best_sub = cand
    return best_sub


def parse_date(raw: str) -> str | None:
    """只接受信息完整的日期，返回 YYYY-MM-DD；部分信息（缺年/缺日）返回 None。"""
    s = nfkc(raw).strip()
    if not s:
        return None
    m = DATE_FULL_RE.search(s)
    if m:
        try:
            return _dt.date(int(m.group("y")), int(m.group("m")), int(m.group("d"))).isoformat()
        except ValueError:
            return None
    m = DATE_COMPACT_RE.match(s)
    if m:
        try:
            return _dt.date(int(m.group("y")), int(m.group("m")), int(m.group("d"))).isoformat()
        except ValueError:
            return None
    return None


def find_date(leaves: list) -> tuple[str | None, str | None, str | None]:
    """返回 (YYYY-MM-DD 或 None, 键路径, 原始字符串)。

    先找"整串日期"字段；再找 `年`/`月`/`日` 拆分字段（顶层或某个 dict 内）；
    都不成立时保留原始字符串到 date_raw、`date` 置 None。
    """
    cands: list[tuple[float, int, str, str]] = []
    for idx, leaf in enumerate(leaves):
        if leaf.in_list:
            continue
        raw = clean_text(leaf.value)
        if not raw or not re.search(r"\d", nfkc(raw)):
            continue
        rank = date_key_rank(leaf.key)
        if rank is None:
            continue
        cands.append((rank, idx, leaf.path, raw))

    # 年/月/日 分组：按父路径归组
    groups: dict[str, dict[str, str]] = defaultdict(dict)
    for leaf in leaves:
        if leaf.in_list:
            continue
        if leaf.key in ("年", "月", "日"):
            parent = leaf.path.rsplit(".", 1)[0] if "." in leaf.path else ""
            groups[parent][leaf.key] = clean_text(leaf.value)
    for parent, parts in groups.items():
        y, mo, d = parts.get("年", ""), parts.get("月", ""), parts.get("日", "")
        if not (y and mo and d):
            continue
        raw = f"{y}年{mo}月{d}日"
        if parse_date(raw) is None:
            continue
        parent_key = parent.rsplit(".", 1)[-1] if parent else ""
        prank = date_key_rank(parent_key) if parent_key else None
        rank = (prank if prank is not None else 9.0) + 0.25
        path = f"{parent}(年,月,日)" if parent else "(年,月,日)"
        cands.append((rank, 100_000 + len(cands), path, raw))

    if not cands:
        return None, None, None
    cands.sort(key=lambda c: (c[0], c[1]))
    for _rank, _idx, path, raw in cands:
        iso = parse_date(raw)
        if iso:
            return iso, path, raw
    # 全都不完整：留下最高优先级那条的原文
    return None, cands[0][2], cands[0][3]


# ---------------------------------------------------------------- 商户名 / 票号

MERCHANT_KEYS = (
    "店名", "店铺名", "商户名称", "商家名称", "商户", "酒店名", "酒店名称",
    "医院名称", "医疗机构", "收款单位(章)", "收款单位(盖章)", "收款单位(套章)",
    "收款单位", "收费单位", "开票单位", "销售方", "销方名称", "承运单位",
    "承运方", "单位名称", "公司名", "公司名称", "企业名称", "购买方",
)
MERCHANT_BLOCK = ("(盖章)", "(签章)", "帐号", "账号", "电话", "地址", "纳税人", "类型", "代码")
MERCHANT_JUNK = re.compile(r"^(null|none|nil|n/?a|无|未知|-+|—+|/+|#+|\*+|\.+)$", re.I)


def clean_merchant(value: str) -> str:
    """去空白、去包裹括号（`(绍兴市汽车运输集团有限公司)` → 去掉括号）。"""
    s = re.sub(r"\s+", " ", value).strip()
    m = re.fullmatch(r"[（(](.+)[)）]", s)
    if m:
        s = m.group(1).strip()
    return s


def find_merchant(leaves: list) -> tuple[str | None, str | None]:
    """只认明确的"商户/收款单位"键；**不**拿 `标题` 兜底（见 NORMALIZATION.md）。"""
    cands: list[tuple[float, int, str, str]] = []
    for idx, leaf in enumerate(leaves):
        raw = clean_merchant(clean_text(leaf.value))
        if not raw or MERCHANT_JUNK.match(raw):
            continue
        k = nfkc(leaf.key).replace(" ", "")
        if any(bad in k for bad in MERCHANT_BLOCK):
            continue
        for pos, name in enumerate(MERCHANT_KEYS):
            name_c = nfkc(name).replace(" ", "")
            if k == name_c:
                cands.append((pos / 1000.0, idx, leaf.path, raw))
                break
            if len(name_c) >= 2 and name_c in k:
                cands.append((pos / 1000.0 + 0.5, idx, leaf.path, raw))
                break
    if not cands:
        return None, None
    cands.sort(key=lambda c: (c[0], c[1]))
    _rank, _idx, path, raw = cands[0]
    return raw, path


RECEIPT_EXACT = {
    "发票号码", "发票号", "收据号", "收据号码", "票据号", "收据编号", "发票编号",
    "单号", "单据编号", "票号", "小票号", "流水号", "业务流水号", "交易流水号",
    "NO", "No", "NO.", "No.", "№", "编号", "机打号码", "订单号", "账单号",
}
RECEIPT_BLOCK = (
    "电话", "手机", "传真", "卡号", "账号", "帐号", "信用", "身份", "车牌", "房间",
    "床位", "邮编", "病案", "处方", "座位", "座号", "批次", "代码", "日期", "时间",
    "次数", "页码", "姓名", "科室",
)


def receipt_key_rank(key: str) -> float | None:
    k = nfkc(key).replace(" ", "")
    if not k:
        return None
    for bad in RECEIPT_BLOCK:
        if bad in k:
            return None
    # 形如 `(2019) №` / `(05A)NO` 的键：剥掉前缀括号/方括号后比对
    stripped = re.sub(r"^(\([^)]*\)|\[[^\]]*\])+", "", k)
    for cand in (k, stripped):
        if cand in RECEIPT_EXACT:
            return 0.0
        for pos, name in enumerate(RECEIPT_EXACT):
            if len(cand) >= 3 and len(name) - len(cand) <= 2 and cand in name:
                return pos / 1000.0
        if cand.endswith("NO") or cand.endswith("№"):
            return 3.0
    for name in ("发票号", "收据号", "票据号", "单号", "票号", "流水号", "账单号"):
        if name in k:
            return 5.0
    return None


def find_receipt_no(leaves: list) -> tuple[str | None, str | None]:
    cands: list[tuple[float, int, str, str]] = []
    for idx, leaf in enumerate(leaves):
        if leaf.in_list:
            continue
        raw = clean_text(leaf.value)
        if not raw:
            continue
        rank = receipt_key_rank(leaf.key)
        if rank is None:
            continue
        norm = re.sub(r"\s+", "", nfkc(raw)).lstrip("№#:").strip()
        if len(norm) < 3 or not re.search(r"\d", norm):
            continue
        cands.append((rank, idx, leaf.path, norm))
    if not cands:
        return None, None
    cands.sort(key=lambda c: (c[0], c[1]))
    _rank, _idx, path, norm = cands[0]
    return norm, path


# ---------------------------------------------------------------- 单据类型判定

# 非报销单据：出现即整行剔除（行政处罚公开表、预算申请表、出入库单、菜单、合同……）
EXCLUDE_HINTS = (
    "行政处罚", "处罚决定", "违法事实", "违法单位", "违法行为",
    "预算", "政府采购", "招标", "投标", "中标", "开标", "评标",
    "出入库", "入库单", "出库单", "调拨单", "盘点", "领料", "领用", "出库通知",
    "送货单", "发货单", "配货", "装车", "报关", "提运单", "装箱",
    "检疫", "检定", "检测报告", "检验报告", "实验报告", "实验名称", "检测结果",
    "工作联系单", "会议纪要", "请示", "花名册", "考勤", "值班",
    "工程量", "竣工", "合同书", "协议书", "判决", "裁定", "立项",
    "采购合同", "销售合同", "合同价款", "采购清单", "报价单", "验收单",
    "定购单", "采购订单", "订购单",
    "菜谱", "价目表", "价格表", "菜单", "水费", "电费", "燃气费", "物业费",
    "宽带", "抄表", "土地估价", "备案表", "厨房",
    "演唱会", "门票", "景区", "电影票", "彩票",
)

# 单据类型关键词：权重越大越"签名级"（出现就基本能定性）
DOCTYPE_KEYWORDS: dict[str, tuple[tuple[str, int], ...]] = {
    "restaurant": (
        # 餐厅收银系统的招牌字段
        ("菜品详单", 8), ("菜目小计", 8), ("菜品名称", 6), ("菜品", 6),
        ("结账单", 7), ("结帐单", 7), ("预结单", 7), ("暂结单", 7),
        ("预打结账单", 7), ("结账清单", 7), ("点菜单", 7), ("开台时间", 6),
        ("餐桌", 6), ("桌台", 6), ("餐台", 6), ("餐位", 6), ("桌号", 6),
        ("台号", 5), ("就餐", 6), ("堂食", 5), ("服务员", 5), ("人数", 4),
        ("菜品总金额", 5), ("菜名", 5), ("品项", 4), ("餐厅", 4), ("餐饮", 4),
        ("饭店", 4), ("火锅", 3), ("料理", 3), ("后厨", 3), ("餐巾", 3),
        ("结账时间", 3), ("班次", 2),
    ),
    "retail": (
        # 超市/便利店/专柜收银小票
        ("商品详单", 5), ("货品详单", 5), ("商品清单", 5), ("商品名称", 4),
        ("超市", 6), ("便利店", 6), ("百货", 5), ("专柜", 4), ("会员卡", 5),
        ("贵宾卡", 5), ("签购单", 6), ("收银台", 4), ("条码", 4), ("便利店", 6),
        ("小票", 4), ("购物", 4), ("积分", 3), ("找零", 3), ("收银", 3),
        ("门店", 2), ("品牌", 2), ("单价", 1), ("数量", 1), ("收银员", 1),
    ),
    "hotel": (
        ("住宿详单", 8), ("入住日期", 8), ("离店日期", 8), ("房费", 6),
        ("房价", 6), ("房间号", 6), ("房号", 5), ("客房", 5), ("房型", 5),
        ("间夜", 5), ("间数", 4), ("夜数", 4), ("酒店", 4), ("HOTEL", 4),
        ("宾馆", 5), ("賓館", 5), ("旅馆", 4), ("宾客", 4), ("入住", 4),
        ("离店", 4), ("退房", 4), ("抵店", 5), ("床位费", 3), ("押金", 3),
        ("房型", 4),
    ),
    "transport": (
        ("票价", 8), ("车牌", 7), ("出租车", 8), ("乘车日期", 6), ("车次", 5),
        ("始站", 5), ("到站", 5), ("检票口", 5), ("里程", 5), ("承运", 5),
        ("客票", 5), ("船票", 5), ("车票", 5), ("上车站", 5), ("下车站", 5),
        ("座号", 4), ("舱位", 5), ("发车", 4), ("出票时间", 4), ("卧铺", 4),
        ("航班", 6), ("铁路", 5), ("机场", 3), ("地铁", 5), ("通行费", 5),
        ("高速", 4), ("路桥", 4), ("起点", 2), ("终点", 2), ("行程", 3),
        ("加油", 4), ("油费", 4), ("租车", 6), ("用车", 5), ("租赁", 3),
    ),
    "medical": (
        ("医保类型", 8), ("医保统筹支付", 7), ("个人账户支付", 6), ("费用详单", 6),
        ("费用祥单", 6), ("医疗费用详单", 6), ("医疗机构", 6), ("收据号", 6),
        ("病历号", 5), ("门诊号", 5), ("就诊科室", 6), ("住院号", 5),
        ("医院名称", 6), ("收费项目", 5), ("社会保障号码", 5), ("患者", 5),
        ("医疗门诊", 7), ("费用清单", 5), ("住院", 4), ("门诊", 4), ("医院", 4),
        ("科室", 4), ("药费", 5), ("诊察", 5), ("西药费", 5), ("中成药", 5),
        ("处方", 4), ("病人", 4), ("就诊", 4), ("收据联", 4), ("医药费", 5),
        ("医疗", 4), ("挂号", 4), ("性别", 1),
    ),
}


def classify(text: str) -> str:
    """返回 doc_type；被判定为非报销单据时返回空串。"""
    upper = nfkc(text).upper()
    for hint in EXCLUDE_HINTS:
        if nfkc(hint).upper() in upper:
            return ""
    # 保费缴款通知书/保单：是"要交多少钱"的通知，不是已发生的费用票据
    if "保险" in upper and "医保" not in upper and "医疗保险" not in upper:
        return ""
    scores = {}
    for doc_type in ("restaurant", "retail", "hotel", "transport", "medical"):
        scores[doc_type] = sum(
            weight for kw, weight in DOCTYPE_KEYWORDS[doc_type]
            if nfkc(kw).upper() in upper
        )
    # 同分按 DOC_TYPES 的顺序（= 报销相关度）决胜，保证确定性
    best_type, best_score = "other", 0
    for doc_type in DOC_TYPES:
        if doc_type == "other":
            continue
        if scores[doc_type] > best_score:
            best_type, best_score = doc_type, scores[doc_type]
    if best_score < 4:
        return "other"
    return best_type


# ---------------------------------------------------------------- 配额与切分


def allocate_quotas(pools: dict, total: int) -> dict:
    """配额：先按 QUOTA_TARGET 起算（不超过池子），缺口再按报销相关度顺序填满。

    顺序即 DOC_TYPES：餐饮 → 零售 → 酒店 → 交通 → 医疗 → 其他。
    即"优先级高的类先吃满自己的池子，剩下的名额才给低优先级类"。
    """
    quota = {t: min(QUOTA_TARGET.get(t, 0), len(pools.get(t, []))) for t in DOC_TYPES}
    assigned = sum(quota.values())
    for doc_type in DOC_TYPES:  # 按优先级顺序补缺口
        if assigned >= total:
            break
        spare = len(pools.get(doc_type, [])) - quota[doc_type]
        take = min(max(spare, 0), total - assigned)
        quota[doc_type] += take
        assigned += take
    return quota


def split_dev_counts(selected: dict, dev_total: int) -> dict:
    """按 doc_type 分层把 dev_total 张分到 dev，余数用最大余数法，结果确定。"""
    total = sum(len(v) for v in selected.values())
    if total == 0:
        return {t: 0 for t in selected}
    quotas, remainders = {}, []
    for doc_type, items in selected.items():
        if not items:
            quotas[doc_type] = 0
            continue
        exact = dev_total * len(items) / total
        quotas[doc_type] = int(exact)
        remainders.append((exact - int(exact), len(items), doc_type))
    left = dev_total - sum(quotas.values())
    remainders.sort(key=lambda r: (-r[0], -r[1], DOC_TYPES.index(r[2])))
    for _frac, _n, doc_type in remainders[: max(left, 0)]:
        quotas[doc_type] += 1
    return quotas


# ---------------------------------------------------------------- 读原始 TSV


def read_rows():
    for source_file in SOURCE_FILES:
        path = RAW_DIR / source_file
        if not path.exists():
            raise SystemExit(f"[FATAL] 缺少原始数据：{path}")
        with path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh, delimiter="\t", quotechar='"')
            for row in reader:
                yield source_file, row


def build_records() -> tuple[list, Counter]:
    """扫全量 TSV，产出"候选票据"记录 + 筛选统计。"""
    stats: Counter = Counter()
    candidates: list[dict] = []
    for source_file, row in read_rows():
        stats["rows_total"] += 1
        index_raw = (row.get("index") or "").strip()
        image_b64 = row.get("image") or ""
        answer_raw = row.get("answer") or ""
        image_name = (row.get("image_name") or "").strip()
        try:
            answer = json.loads(answer_raw)
        except json.JSONDecodeError:
            stats["dropped_answer_not_json"] += 1
            continue
        if not isinstance(answer, dict) or not answer:
            stats["dropped_answer_not_dict"] += 1
            continue
        leaves = flatten(answer)
        if not is_chinese(answer, leaves):
            stats["dropped_not_chinese"] += 1
            continue
        doc_type = classify(answer_text(answer))
        if not doc_type:
            stats["dropped_excluded_doc"] += 1
            continue
        total_amount, amount_path, amount_raw = find_total_amount(leaves)
        if total_amount is None:
            stats["dropped_no_total_amount"] += 1
            continue
        try:
            image_bytes = base64.b64decode(image_b64, validate=False)
        except Exception:
            stats["dropped_bad_image"] += 1
            continue
        if len(image_bytes) < 1024 or not image_bytes.startswith(b"\xff\xd8"):
            stats["dropped_bad_image"] += 1
            continue
        try:
            source_index = int(index_raw)
        except ValueError:
            stats["dropped_bad_index"] += 1
            continue

        date_iso, date_path, date_raw = find_date(leaves)
        merchant, merchant_path = find_merchant(leaves)
        receipt_no, receipt_path = find_receipt_no(leaves)

        candidates.append(
            {
                "sample_id": f"{doc_type}-{FILE_TAG[source_file]}-{source_index:03d}",
                "source_file": source_file,
                "source_index": source_index,
                "image_name": image_name,
                "doc_type": doc_type,
                "merchant": merchant,
                "date": date_iso,
                "total_amount": f"{total_amount:.2f}",
                "receipt_no": receipt_no,
                "field_source": {
                    "merchant": merchant_path,
                    "date": date_path,
                    "total_amount": amount_path,
                    "receipt_no": receipt_path,
                },
                "total_amount_raw": amount_raw,
                "date_raw": date_raw,
                "raw_answer": answer_raw,
                "split": "",
                "_image_bytes": image_bytes,
            }
        )
        stats[f"candidate_{doc_type}"] += 1
    return candidates, stats


def select_samples(candidates: list, rng: random.Random):
    pools: dict[str, list] = defaultdict(list)
    for rec in candidates:
        pools[rec["doc_type"]].append(rec)
    # 池内顺序固定（不依赖 TSV 行序），再按种子洗牌 → 结果只与数据 + 种子有关
    for items in pools.values():
        items.sort(key=lambda r: (r["source_file"], r["source_index"]))
        rng.shuffle(items)
    quota = allocate_quotas(pools, TOTAL_SAMPLES)
    selected: dict[str, list] = {}
    for doc_type in DOC_TYPES:
        n = min(quota.get(doc_type, 0), len(pools.get(doc_type, [])))
        selected[doc_type] = pools.get(doc_type, [])[:n]
    dev_quota = split_dev_counts(selected, DEV_SAMPLES)
    for doc_type, items in selected.items():
        n_dev = dev_quota.get(doc_type, 0)
        for i, rec in enumerate(items):
            rec["split"] = "dev" if i < n_dev else "test"
    return selected, quota


# ---------------------------------------------------------------- 落盘


def write_outputs(selected: dict) -> list:
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    records: list[dict] = []
    for doc_type in DOC_TYPES:
        for rec in selected.get(doc_type, []):
            image_bytes = rec.pop("_image_bytes")
            image_path = IMAGE_DIR / f"{rec['sample_id']}.jpg"
            image_path.write_bytes(image_bytes)
            row = dict(rec)
            row["image_path"] = image_path.relative_to(DATA_DIR).as_posix()
            records.append(row)
    with OUT_JSONL.open("w", encoding="utf-8", newline="\n") as fh:
        for row in records:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return records


def summarize(records: list, stats: Counter, quota: dict, pool_sizes: dict) -> dict:
    by_type = Counter(r["doc_type"] for r in records)
    by_split = Counter((r["doc_type"], r["split"]) for r in records)
    null_rate = {}
    for field_name in ("merchant", "date", "total_amount", "receipt_no"):
        nulls = sum(1 for r in records if r.get(field_name) is None)
        n = len(records)
        null_rate[field_name] = {
            "null": nulls, "total": n, "pct": round(nulls / max(n, 1) * 100, 2),
        }
    null_by_type = {}
    for doc_type in DOC_TYPES:
        rows = [r for r in records if r["doc_type"] == doc_type]
        if not rows:
            continue
        null_by_type[doc_type] = {
            field_name: round(sum(1 for r in rows if r.get(field_name) is None) / len(rows) * 100, 1)
            for field_name in ("merchant", "date", "total_amount", "receipt_no")
        }
    source_paths, source_keys = {}, {}
    for field_name in ("merchant", "date", "total_amount", "receipt_no"):
        paths = Counter(
            r["field_source"].get(field_name) for r in records
            if r.get(field_name) is not None
        )
        source_paths[field_name] = dict(paths.most_common())
        keys = Counter()
        for path, n in paths.items():
            top = str(path).split(".")[0].split("[")[0]
            keys[top] += n
        source_keys[field_name] = dict(keys.most_common())
    return {
        "seed": SEED,
        "total": len(records),
        "dev": sum(1 for r in records if r["split"] == "dev"),
        "test": sum(1 for r in records if r["split"] == "test"),
        "by_doc_type": dict(by_type),
        "by_doc_type_split": {f"{t}/{s}": c for (t, s), c in sorted(by_split.items())},
        "quota": quota,
        "pool_sizes": pool_sizes,
        "filter_stats": dict(stats),
        "null_rate": null_rate,
        "null_rate_by_doc_type": null_by_type,
        "field_source_paths": source_paths,
        "field_source_keys": source_keys,
    }


def print_summary(summary: dict) -> None:
    print(f"总行数 {summary['total']}（dev {summary['dev']} / test {summary['test']}）")
    print("doc_type 分布：")
    for doc_type in DOC_TYPES:
        n = summary["by_doc_type"].get(doc_type, 0)
        dev = summary["by_doc_type_split"].get(f"{doc_type}/dev", 0)
        test = summary["by_doc_type_split"].get(f"{doc_type}/test", 0)
        pool = summary["pool_sizes"].get(doc_type, 0)
        print(f"  {doc_type:<11} {n:>3}（dev {dev:>2} / test {test:>3}）  池子 {pool:>3}  配额 {summary['quota'].get(doc_type, 0):>3}")
    print("字段 null 率：")
    for field_name, info in summary["null_rate"].items():
        print(f"  {field_name:<13} null {info['null']:>3}/{info['total']}  {info['pct']:.1f}%")
    print("筛选统计：")
    for key, val in sorted(summary["filter_stats"].items()):
        print(f"  {key:<28} {val}")


def dump_samples(records: list, out_dir: Path, per_type: int = 6) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    seen: Counter = Counter()
    with (out_dir / "samples.txt").open("w", encoding="utf-8") as fh:
        for rec in records:
            if seen[rec["doc_type"]] >= per_type:
                continue
            seen[rec["doc_type"]] += 1
            fh.write("\n" + "=" * 90 + "\n")
            fh.write(f"{rec['sample_id']}  split={rec['split']}  src={rec['source_file']}#{rec['source_index']}\n")
            fh.write(json.dumps({k: v for k, v in rec.items() if k != "raw_answer"},
                                ensure_ascii=False, indent=1) + "\n")
            fh.write("RAW ANSWER:\n" + json.dumps(json.loads(rec["raw_answer"]),
                                                  ensure_ascii=False, indent=1)[:1500] + "\n")


# ---------------------------------------------------------------- 入口


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建 CC-OCR 200 张中文票据评测集")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写任何文件")
    parser.add_argument("--dump-samples", default="", help="把每类若干条样例打到该目录")
    args = parser.parse_args(argv)

    candidates, stats = build_records()
    rng = random.Random(SEED)
    selected, quota = select_samples(candidates, rng)
    pool_sizes = {t: sum(1 for c in candidates if c["doc_type"] == t) for t in DOC_TYPES}

    records: list[dict] = []
    for doc_type in DOC_TYPES:
        for rec in selected.get(doc_type, []):
            row = {k: v for k, v in rec.items() if k != "_image_bytes"}
            row["image_path"] = f"processed/images/{rec['sample_id']}.jpg"
            records.append(row)
    summary = summarize(records, stats, quota, pool_sizes)

    print_summary(summary)
    if args.dump_samples:
        dump_samples(records, Path(args.dump_samples))
        print(f"样例已写入 {args.dump_samples}")

    if args.dry_run:
        print("[dry-run] 未写任何文件")
        return 0

    final = write_outputs(selected)
    OUT_STATS.write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"写出 {OUT_JSONL}（{len(final)} 行）")
    print(f"写出 {OUT_STATS}")
    print(f"图片目录 {IMAGE_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
