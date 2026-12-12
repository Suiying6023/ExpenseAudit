"""制度库加载与引用回查。

`travel_policy_v2026.md` 是审核系统的唯一制度依据。本模块负责：

1. 把 markdown 解析成 `clause_id -> Clause`，条款正文**逐字保留**（以 `>` 开头的注解行剔除）。
2. 提供 `quote_ok(clause_id, quote)`，供 `verifier.py` 回查制度原文：
   LLM 声称"依据 §531-12 的这句话"，本函数检查这句话是否真的在该条款正文里。
3. 提供 `locate(quote)`——反查一句话属于哪些条款，用于发现"引对了原文但写错了条款号"。

**引用比对的归一化口径（重要）**
比对前双方都做 `re.sub(r"\\s+", "", s)`：去掉全部空白（含换行、全角空格）。
理由：markdown 正文里有换行，LLM 复述时不会带换行；若按原始字符串比，
一个跨段落的引用会假失败。代价是跨段落的拼接可能被误判为命中——已知且可接受，
因为条款正文本身很短，跨段落拼出来的句子在语义上也不成立。

**不做的事**
- 不做同义词替换、不做标点归一化（全角/半角括号不互换）。
  制度原文用哪种括号，引用就必须用哪种——这正是"精确引用"的含义。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DEFAULT_POLICY_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "policy" / "travel_policy_v2026.md"
)

_CLAUSE_HEAD = re.compile(r"^###\s+§([0-9A-Za-z\-]+)\s*$")
_WS = re.compile(r"\s+")


def normalize(text: str) -> str:
    """去掉全部空白，供引用比对使用。"""
    return _WS.sub("", text)


@dataclass(frozen=True)
class Clause:
    clause_id: str
    body: str
    line_start: int

    @property
    def source(self) -> str:
        """条款来源：531 / 497 / ENT。"""
        return self.clause_id.split("-", 1)[0]

    @property
    def normalized_body(self) -> str:
        return normalize(self.body)


class PolicyBook:
    def __init__(self, clauses: dict[str, Clause], raw_text: str):
        self.clauses = clauses
        self.raw_text = raw_text
        self._normalized_bodies = {cid: c.normalized_body for cid, c in clauses.items()}

    # ---- 查询 ----
    def get(self, clause_id: str) -> Clause:
        try:
            return self.clauses[clause_id]
        except KeyError:
            raise KeyError(
                f"制度库中不存在条款 {clause_id!r}；现有条款 {len(self.clauses)} 条："
                f"{sorted(self.clauses)[:8]}…"
            ) from None

    def has(self, clause_id: str) -> bool:
        return clause_id in self.clauses

    # ---- 引用回查 ----
    def quote_ok(self, clause_id: str, quote: str) -> bool:
        """quote 是否为该条款正文的精确子串（忽略空白）。

        条款不存在、quote 为空、quote 只有空白，一律返回 False——
        空引用不能算通过，否则 LLM 只要不写引用就能过闸。
        """
        if not clause_id or not quote:
            return False
        body = self._normalized_bodies.get(clause_id)
        if body is None:
            return False
        needle = normalize(quote)
        if not needle:
            return False
        return needle in body

    def locate(self, quote: str) -> list[str]:
        """反查：这句话出现在哪些条款里。空列表表示任何条款都没有这句原文。"""
        needle = normalize(quote or "")
        if not needle:
            return []
        return [cid for cid, body in self._normalized_bodies.items() if needle in body]

    def __len__(self) -> int:
        return len(self.clauses)


def parse_policy(text: str) -> PolicyBook:
    clauses: dict[str, Clause] = {}
    current_id: str | None = None
    current_start = 0
    buffer: list[str] = []

    def flush() -> None:
        if current_id is None:
            return
        body = "\n".join(buffer).strip()
        if not body:
            raise ValueError(f"条款 §{current_id} 正文为空（第 {current_start} 行）")
        if current_id in clauses:
            raise ValueError(f"条款 §{current_id} 重复定义（第 {current_start} 行）")
        clauses[current_id] = Clause(clause_id=current_id, body=body, line_start=current_start)

    for lineno, line in enumerate(text.splitlines(), start=1):
        m = _CLAUSE_HEAD.match(line)
        if m:
            flush()
            current_id = m.group(1)
            current_start = lineno
            buffer = []
            continue
        if line.startswith("## "):  # 二级标题，结束当前条款
            flush()
            current_id = None
            buffer = []
            continue
        if line.strip() == "---":  # 水平分隔线，结束当前条款
            flush()
            current_id = None
            buffer = []
            continue
        if current_id is None:
            continue
        if line.lstrip().startswith(">"):  # 注解行，不属于正文
            continue
        buffer.append(line)
    flush()

    if not clauses:
        raise ValueError("未解析到任何条款，检查 markdown 是否使用 '### §<id>' 格式")
    return PolicyBook(clauses, text)


@lru_cache(maxsize=1)
def load_policy(path: str | Path | None = None) -> PolicyBook:
    p = Path(path) if path else DEFAULT_POLICY_PATH
    return parse_policy(p.read_text(encoding="utf-8"))
