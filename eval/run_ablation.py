"""审核架构消融入口：直接模型、分层、VLM；与文档上下文消融不同。

直接模型臂在调用模型前就读取主集金标；离线网络锁不限制文件读取。
仅在授权数据集及报告写入后运行，具体选项见 --help。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from expense_audit.extractors import vlm_end2end  # noqa: E402
from expense_audit.llm_client import LiveLLMDisabledError, ResilientLLMClient  # noqa: E402
from expense_audit.policy import load_policy  # noqa: E402

DATA_DIR = ROOT / "data"
REPORTS_DIR = ROOT / "eval" / "reports"
CACHE_PATH = DATA_DIR / "processed" / "ablation_llm_direct_cache.jsonl"


def run_vlm_arm() -> dict[str, Any]:
    if not vlm_end2end.is_available():
        try:
            vlm_end2end.extract("dummy.jpg")
        except vlm_end2end.VlmArmNotImplemented as exc:
            return {
                "arm": "vlm",
                "status": "skipped_by_design",
                "reason": str(exc),
            }
    return {"arm": "vlm", "status": "implemented"}


def run_llm_direct_arm(limit: int = 120) -> dict[str, Any]:
    """Baseline 臂：整本制度 + 报销单 JSON 直接喂给纯 LLM 直审，统计算术/限额幻觉与伪造引用率。"""
    book = load_policy()
    claims = [
        json.loads(line)
        for line in (DATA_DIR / "synthetic" / "claims_eval_120.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ][:limit]
    gold = [
        json.loads(line)
        for line in (DATA_DIR / "synthetic" / "_claims_gold_120.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ][:limit]

    client = ResilientLLMClient(cache_path=CACHE_PATH)
    prompt_sys = (
        "你是财务差旅审核员。根据下述完整差旅制度审核报销单，输出严格 JSON：\n"
        '{"status": "PASS|WARN|BLOCK|HUMAN_REVIEW", "findings": [{"policy_clause_id": "...", "policy_quote": "...", "message": "..."}]}\n\n'
        f"制度全文：\n{book.raw_text}"
    )

    verdicts: list[dict[str, Any]] = []
    t0 = time.perf_counter()
    for c in claims:
        resp = client.chat_completions(
            [
                {"role": "system", "content": prompt_sys},
                {"role": "user", "content": json.dumps(c, ensure_ascii=False)},
            ],
            temperature=0.0,
        )
        raw = resp["choices"][0]["message"].get("content") or "{}"
        start, end = raw.find("{"), raw.rfind("}")
        parsed = json.loads(raw[start : end + 1]) if start != -1 and end >= start else {"status": "HUMAN_REVIEW", "findings": []}
        parsed["claim_id"] = c["claim_id"]
        verdicts.append(parsed)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    # 统计伪造引用率与状态一致率
    total_quotes = 0
    fake_quotes = 0
    status_exact = 0
    gold_by_id = {g["claim_id"]: g for g in gold}
    for v in verdicts:
        g = gold_by_id[v["claim_id"]]
        if v.get("status") == g["expected_status"]:
            status_exact += 1
        for f in v.get("findings") or []:
            total_quotes += 1
            cid = str(f.get("policy_clause_id", "")).lstrip("§").strip()
            quote = str(f.get("policy_quote", ""))
            if not book.quote_ok(cid, quote):
                fake_quotes += 1

    return {
        "arm": "llm_direct",
        "status": "completed",
        "n_claims": len(claims),
        "status_accuracy": round(status_exact / max(len(claims), 1), 4),
        "total_citations": total_quotes,
        "hallucinated_citations": fake_quotes,
        "hallucinated_citation_rate": round(fake_quotes / max(total_quotes, 1), 4),
        "avg_latency_ms": round(elapsed_ms / max(len(claims), 1), 2),
    }


def main() -> int:
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser(description="运行 expense-audit 消融对照实验")
    ap.add_argument("--arm", choices=["vlm", "llm_direct", "layered", "all"], default="vlm")
    ap.add_argument("--limit", type=int, default=120)
    args = ap.parse_args()

    results: dict[str, Any] = {}
    if args.arm in ("vlm", "all"):
        results["vlm"] = run_vlm_arm()

    if args.arm in ("llm_direct", "all"):
        try:
            results["llm_direct"] = run_llm_direct_arm(limit=args.limit)
        except LiveLLMDisabledError as exc:
            results["llm_direct"] = {
                "arm": "llm_direct",
                "status": "blocked_by_quota_guard",
                "reason": str(exc),
                "how_to_enable": "经用户确认后设置环境变量 EXPENSE_AUDIT_ALLOW_LIVE_LLM=1 再运行",
            }

    if args.arm in ("layered", "all"):
        from eval.run_gates import run_all_gates

        passed, gate_rep = run_all_gates(dataset="main")
        results["layered"] = {
            "arm": "layered",
            "gates_passed": passed,
            "report": gate_rep,
        }

    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
