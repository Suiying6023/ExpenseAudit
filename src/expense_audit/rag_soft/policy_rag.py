"""L3 制度 BM25 检索与有界工具调用循环（`max_steps=3` + 程序化终止）。

为什么 L3 不用“一次性塞全本制度”也不用“无界开放 Agent”（面试高频题直接答案）：
1. **对比纯 Workflow 拼接模板**：软规则单据往往同时牵涉多项上下文（例如“海口 12 月出差住宿超标但附说明，且次年 1 月 18 日跨年补报”），模型需要按需查 `ENT-05`、`ENT-01` 以及海口 12 月旺季上限。用有界工具调用让模型自主决定查哪几条，避免把无关的招待/团建条款塞进上下文干扰判断。
2. **对比开放长循环 Agent**：报销软规则的知识源高度收敛（仅 31 条制度 + 36 城限额表），`max_steps=3` 足够覆盖“检索条款 → 精确读取原文 → 核对限额”三步；达到步数上限强制 `tool_choice="none"` 收敛，若上游熔断或 JSON 解析失败，**程序化降级为 `degraded_to_human=True`（转人工复核）**，绝不死循环，也绝不在异常时静默放行（Fail-Safe，而非 Fail-Open）。
3. **输出只作为候选（Candidate）**：本模块产出的 `CandidateSoftFinding` **不直接生效**，必须经过用户亲手编写的 `rag_soft/verifier.py` 做 `policy_clause_id` 与 `policy_quote` 精确子串回查后，才能进入 L4 决策。
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..llm_client import LLMError, ResilientLLMClient
from ..policy import PolicyBook, load_policy

DEFAULT_LIMITS_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "policy" / "city_hotel_limits.json"
)

_TOKEN_RE = re.compile(r"[A-Za-z0-9\-]+|[\u4e00-\u9fff]")


def tokenize_zh(text: str) -> list[str]:
    """轻量中文分词：英文/数字词块 + 汉字单字与相邻二元词（bigram），零外部词典依赖。"""
    raw = _TOKEN_RE.findall(text.lower())
    tokens: list[str] = []
    cjk_buf: list[str] = []

    def flush_cjk() -> None:
        if not cjk_buf:
            return
        tokens.extend(cjk_buf)
        for i in range(len(cjk_buf) - 1):
            tokens.append(cjk_buf[i] + cjk_buf[i + 1])
        cjk_buf.clear()

    for tok in raw:
        if len(tok) == 1 and "\u4e00" <= tok <= "\u9fff":
            cjk_buf.append(tok)
        else:
            flush_cjk()
            tokens.append(tok)
    flush_cjk()
    return tokens


class PolicyBM25Index:
    """针对 `PolicyBook` 条款的 Okapi BM25 索引（k1=1.5, b=0.75）。"""

    def __init__(self, book: PolicyBook | None = None, *, k1: float = 1.5, b: float = 0.75) -> None:
        self.book = book or load_policy()
        self.k1 = k1
        self.b = b
        self._doc_ids: list[str] = sorted(self.book.clauses.keys())
        self._doc_tfs: list[Counter[str]] = []
        self._doc_lens: list[int] = []
        df: Counter[str] = Counter()

        for cid in self._doc_ids:
            clause = self.book.clauses[cid]
            toks = tokenize_zh(f"{cid} {clause.body}")
            tf = Counter(toks)
            self._doc_tfs.append(tf)
            self._doc_lens.append(len(toks))
            for term in tf:
                df[term] += 1

        n_docs = max(len(self._doc_ids), 1)
        self._avgdl = sum(self._doc_lens) / n_docs if self._doc_lens else 1.0
        self._idf: dict[str, float] = {
            term: math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5))
            for term, freq in df.items()
        }

    def search(self, query: str, top_k: int = 3) -> list[dict[str, Any]]:
        q_terms = tokenize_zh(query)
        if not q_terms:
            return []
        scored: list[tuple[float, str]] = []
        for idx, cid in enumerate(self._doc_ids):
            tf = self._doc_tfs[idx]
            dl = self._doc_lens[idx]
            score = 0.0
            for term in q_terms:
                f = tf.get(term, 0)
                if f == 0:
                    continue
                idf = self._idf.get(term, 0.0)
                denom = f + self.k1 * (1.0 - self.b + self.b * dl / self._avgdl)
                score += idf * (f * (self.k1 + 1.0)) / denom
            if score > 0.0:
                scored.append((score, cid))

        scored.sort(key=lambda x: (-x[0], x[1]))
        results: list[dict[str, Any]] = []
        for score, cid in scored[: max(1, min(top_k, 8))]:
            clause = self.book.clauses[cid]
            results.append(
                {
                    "clause_id": cid,
                    "score": round(score, 4),
                    "body": clause.body,
                }
            )
        return results


@dataclass(frozen=True)
class CandidateSoftFinding:
    """L3 模型输出的待验真软规则候选结论（须经 `verifier.py` 核验后方可转正）。"""

    rule_id: str  # S1..S5
    severity: str  # WARN | HUMAN_REVIEW
    policy_clause_id: str
    policy_quote: str
    message: str


@dataclass
class SoftStepTrace:
    step: int
    action: str  # "tool_call" | "final_answer" | "forced_stop" | "error_fallback"
    tool_name: str | None = None
    tool_args: dict[str, Any] | None = None
    summary: str = ""


@dataclass
class SoftAuditResult:
    candidates: list[CandidateSoftFinding] = field(default_factory=list)
    degraded_to_human: bool = False
    degrade_reason: str | None = None
    steps_used: int = 0
    trace: list[SoftStepTrace] = field(default_factory=list)


SOFT_AGENT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_policy",
            "description": "按关键词检索差旅报销制度条款原文（BM25 Top-K）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索词，如 '超标 书面说明' 或 '跨自然年 30日'"},
                    "top_k": {"type": "integer", "default": 3},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_clause",
            "description": "按条款号（如 ENT-01、ENT-05、531-04）精确读取条款全文，以便逐字复制 policy_quote。",
            "parameters": {
                "type": "object",
                "properties": {
                    "clause_id": {"type": "string"},
                },
                "required": ["clause_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_city_standard",
            "description": "查询指定城市、职级（minister/director/staff）与月份（1-12）的住宿限额标准。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string"},
                    "level": {"type": "string"},
                    "month": {"type": "integer"},
                },
                "required": ["city", "level", "month"],
            },
        },
    },
]

SYSTEM_PROMPT = (
    "你是企业差旅费用报销 L3 软规则审核员。你只审核软规则（S1 超标附书面说明、S2 事由笼统或不匹配、"
    "S3 招待/团建用餐合理性、S4 跨自然年或超 30 天补报、S5 附件完整性或特殊情况转人工）。\n"
    "硬性约束：\n"
    "1. 你引用的每一个 `policy_clause_id` 必须真实存在于制度库，`policy_quote` 必须是工具返回的条款原文中的**逐字精确子串**（含标点），禁止改写或概括！\n"
    "2. 软规则的 `severity` 只能是 `WARN` 或 `HUMAN_REVIEW`，不得输出 `BLOCK`。\n"
    "3. 完成核查后，直接输出严格 JSON（不要加 markdown 代码块以外的多余解释）：\n"
    '{"findings": [{"rule_id": "S1", "severity": "WARN", "policy_clause_id": "ENT-05", "policy_quote": "...", "message": "..."}]}\n'
    "若无任何软规则问题，输出：{\"findings\": []}"
)


CATEGORY_CLAUSES = {
    "meal_allowance": ("ENT-08",),
    "local_transport": ("ENT-08",),
    "hotel": ("497-03", "ENT-05", "ENT-06"),
    "intercity_transport": ("531-23", "ENT-06"),
    "entertainment": ("ENT-04", "ENT-06", "ENT-10"),
}


class SoftRuleAgent:
    """有界工具调用软规则审核器（默认 `max_steps=3`）。"""

    def __init__(
        self,
        llm_client: ResilientLLMClient,
        *,
        policy_book: PolicyBook | None = None,
        limits_path: str | Path | None = None,
        max_steps: int = 3,
    ) -> None:
        if max_steps < 1 or max_steps > 6:
            raise ValueError("L3 有界循环 max_steps 必须在 [1, 6] 范围内")
        self.client = llm_client
        self.book = policy_book or load_policy()
        self.bm25 = PolicyBM25Index(self.book)
        p = Path(limits_path) if limits_path else DEFAULT_LIMITS_PATH
        self._limits = json.loads(p.read_text(encoding="utf-8"))["cities"]
        self.max_steps = max_steps

    def _exec_tool(self, name: str, args: dict[str, Any]) -> str:
        if name == "search_policy":
            hits = self.bm25.search(str(args.get("query", "")), int(args.get("top_k", 3)))
            return json.dumps(hits, ensure_ascii=False)
        if name == "get_clause":
            cid = str(args.get("clause_id", "")).lstrip("§").strip()
            if not self.book.has(cid):
                return json.dumps({"error": f"条款 {cid} 不存在"}, ensure_ascii=False)
            return json.dumps({"clause_id": cid, "body": self.book.get(cid).body}, ensure_ascii=False)
        if name == "query_city_standard":
            city = str(args.get("city", "")).strip()
            level = str(args.get("level", "staff")).strip()
            month = int(args.get("month", 1))
            info = self._limits.get(city)
            if not info:
                return json.dumps({"error": f"城市 {city} 不在 36 城限额表中"}, ensure_ascii=False)
            if level not in info["base"] or not 1 <= month <= 12:
                return json.dumps({"error": "职级或月份无效"}, ensure_ascii=False)
            base_limit = info["base"][level]
            peak = info.get("peak")
            is_peak = bool(peak and month in peak.get("months", []))
            effective = peak["uplifted"][level] if is_peak else base_limit
            return json.dumps(
                {"city": city, "level": level, "month": month, "is_peak": is_peak, "daily_limit": effective},
                ensure_ascii=False,
            )
        return json.dumps({"error": f"未知工具 {name}"}, ensure_ascii=False)

    def policy_context(self, claim_payload: dict[str, Any]) -> dict[str, Any]:
        """必要条款固定绑定，BM25 只补充其他上下文。"""
        categories = {line["category"] for line in claim_payload.get("expense_lines", [])}
        required = {"ENT-01", "531-04"}
        for category in categories:
            required.update(CATEGORY_CLAUSES.get(category, ()))
        clauses = [
            {"clause_id": cid, "body": self.book.get(cid).body, "source": "required"}
            for cid in sorted(required)
        ]
        query = json.dumps(claim_payload, ensure_ascii=False)
        clauses.extend(
            {**hit, "source": "bm25"}
            for hit in self.bm25.search(query, top_k=3)
            if hit["clause_id"] not in required
        )
        standards = []
        trip = claim_payload.get("trip", {})
        if "hotel" in categories and trip.get("start_date"):
            standards.append(json.loads(self._exec_tool("query_city_standard", {
                "city": trip.get("destination_city", ""),
                "level": claim_payload.get("employee", {}).get("level", "staff"),
                "month": int(trip["start_date"][5:7]),
            })))
        return {"clauses": clauses, "hotel_standards": standards}

    @staticmethod
    def _parse_findings_json(text: str) -> list[CandidateSoftFinding]:
        cleaned = text.strip()
        if "```" in cleaned:
            m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.S)
            if m:
                cleaned = m.group(1)
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end < start:
            raise ValueError("未找到 JSON 对象边界")
        obj = json.loads(cleaned[start : end + 1])
        raw_list = obj.get("findings")
        if not isinstance(raw_list, list):
            raise ValueError("JSON 缺少 findings 列表")

        out: list[CandidateSoftFinding] = []
        for item in raw_list:
            out.append(
                CandidateSoftFinding(
                    rule_id=str(item.get("rule_id", "S0")),
                    severity=str(item.get("severity", "HUMAN_REVIEW")),
                    policy_clause_id=str(item.get("policy_clause_id", "")).lstrip("§").strip(),
                    policy_quote=str(item.get("policy_quote", "")),
                    message=str(item.get("message", "")),
                )
            )
        return out

    def evaluate(self, claim_payload: dict[str, Any]) -> SoftAuditResult:
        """对单张报销单执行有界软规则核查。任何通信/解析越界均安全降级 `degraded_to_human=True`。"""
        result = SoftAuditResult()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": "请核查以下报销单是否触发软规则（按需调用工具核实条款原文）：\n"
                + json.dumps(claim_payload, ensure_ascii=False)
                + "\n已绑定的必要条款、住宿标准与补充检索结果：\n"
                + json.dumps(self.policy_context(claim_payload), ensure_ascii=False),
            },
        ]

        try:
            for step in range(1, self.max_steps + 1):
                result.steps_used = step
                resp = self.client.chat_completions(messages, tools=SOFT_AGENT_TOOLS, temperature=0.0)
                msg = resp["choices"][0]["message"]
                tool_calls = msg.get("tool_calls") or []

                if not tool_calls:
                    content = msg.get("content") or ""
                    result.candidates = self._parse_findings_json(content)
                    result.trace.append(
                        SoftStepTrace(step=step, action="final_answer", summary=f"产出 {len(result.candidates)} 条候选")
                    )
                    return result

                messages.append(msg)
                for tc in tool_calls:
                    fn_name = tc["function"]["name"]
                    raw_args = tc["function"].get("arguments") or "{}"
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    obs = self._exec_tool(fn_name, args)
                    result.trace.append(
                        SoftStepTrace(step=step, action="tool_call", tool_name=fn_name, tool_args=args, summary=obs[:120])
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": obs,
                        }
                    )

            # 达到 max_steps 仍未收敛：强制最后一次无工具汇总
            messages.append(
                {
                    "role": "user",
                    "content": "已达工具调用步数上限，请立即基于已有制度原文输出最终 JSON 结果。",
                }
            )
            final_resp = self.client.chat_completions(messages, tool_choice="none", temperature=0.0)
            final_text = final_resp["choices"][0]["message"].get("content") or ""
            result.candidates = self._parse_findings_json(final_text)
            result.trace.append(
                SoftStepTrace(step=self.max_steps, action="forced_stop", summary=f"强制收敛产出 {len(result.candidates)} 条候选")
            )
            return result

        except (LLMError, KeyError, ValueError, json.JSONDecodeError) as exc:
            result.degraded_to_human = True
            result.degrade_reason = f"L3 软规则通道或解析异常，安全降级人工复核: {exc}"
            result.trace.append(
                SoftStepTrace(step=result.steps_used, action="error_fallback", summary=result.degrade_reason)
            )
            return result
