"""Read allowlisted reports; bundled copies keep the offline dashboard portable."""
import json
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = {
    "gates_main.json": HERE.parent / "eval" / "reports" / "gates_main.json",
    "offline_eval_summary.md": HERE.parent / "eval" / "reports" / "offline_eval_summary.md",
    "qwen-benchmark.md": Path(os.environ.get("AUDIT_QWEN_BENCHMARK_PATH") or HERE / "reports" / "qwen-benchmark.md"),
}


def report_path(name):
    path = SOURCES[name]
    return path if path.is_file() else HERE / "reports" / name


def dashboard():
    gates = json.loads(report_path("gates_main.json").read_text(encoding="utf-8"))
    summary = report_path("offline_eval_summary.md").read_text(encoding="utf-8")
    benchmark = report_path("qwen-benchmark.md").read_text(encoding="utf-8")
    short = re.search(r"4线程（日常）\s*\|\s*([\d.]+)–([\d.]+)", benchmark)
    baseline = re.search(r"llama.cpp 256K 默认配置同类任务约 ([\d.]+)–([\d.]+)", benchmark)
    actual = re.findall(r"\| (?:中文资料整理|Python代码|金额资料汇总) \| ([\d.]+) \| ([\d.]+)", benchmark)
    tests = re.search(r"(\d+) 项[：，](\d+) 通过，(\d+) (?:项独立盲测)?跳过，(\d+) 失败", summary)
    context = re.search(r"实际输入 \*\*([\d,]+) token", benchmark)
    followup = re.search(r"连续追问耗时 \*\*([\d.]+) 秒", benchmark)
    return {
        "evaluation": gates,
        "pytest": dict(zip(("collected", "passed", "skipped", "failed"), map(int, tests.groups()))),
        "missed_claims": [row["claim_id"] for row in gates.get("status_mismatches", []) if row["expected"] == "BLOCK"],
        "r5_review": "R5 按关联住宿发票的价税合计核对限额。修复后，开发集 10 项预期 R5 均已命中。",
        "benchmark": {"date": "2026-12-04", "hardware": "RTX 3060 Laptop 6GB · Ryzen 7 6800H · 40GiB DDR5-4800",
                      "model": "Qwen4-35B-A3B UD-IQ4_XS", "engine": "Strata · 256K · Q4 KV · 保留全部专家",
                      "short_tokens_per_second": list(map(float, short.groups())),
                      "actual_tokens_per_second": [min(float(row[0]) for row in actual), max(float(row[0]) for row in actual)],
                      "llama_tokens_per_second": list(map(float, baseline.groups())),
                      "context_tokens": int(context.group(1).replace(",", "")),
                      "three_needles_passed": "首、中、尾三处编号检索 **通过**" in benchmark,
                      "followup_seconds": float(followup.group(1)),
                      "first_answer_seconds": float(re.search(r"首次完整回答 \*\*([\d.]+) 秒", benchmark).group(1))},
        "sources": [{"name": name, "url": f"/api/reports/source/{name}",
                     "bundled": report_path(name) == HERE / "reports" / name} for name in SOURCES],
    }
