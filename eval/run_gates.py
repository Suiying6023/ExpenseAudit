"""发布门禁入口；指标实现在 expense_audit.eval.metrics。

--check-readiness 只检查模块入口，不读数据集或写报告。
--dataset main/heldout 会读取对应金标并覆盖 eval/reports 中的结果，
仅在明确授权该数据集且输出目录允许写入时执行。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from expense_audit.ledger import AuditLedger  # noqa: E402
from expense_audit.policy import load_policy  # noqa: E402

DATA_DIR = ROOT / "data"
REPORTS_DIR = ROOT / "eval" / "reports"


def check_readiness() -> dict[str, Any]:
    stages = {
        name: callable(getattr(import_module(module), function, None))
        for name, module, function in (
            ("L1", "expense_audit.extractors.einvoice_xml", "parse_einvoice_xml"),
            ("L2", "expense_audit.rules.hard_rules", "evaluate_hard_rules"),
            ("L3", "expense_audit.rag_soft.verifier", "verify_soft_candidates"),
            ("L4", "expense_audit.pipeline", "audit_claim"),
        )
    }
    metrics_ready = callable(getattr(import_module("eval.metrics"), "compute_g2_rule_metrics", None))
    return {
        "stages": stages,
        "eval_metrics_module": metrics_ready,
        "ready_for_full_gates": all(stages.values()) and metrics_ready,
    }


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def run_all_gates(*, dataset: str = "main") -> tuple[bool, dict[str, Any]]:
    if dataset not in {"main", "heldout"}:
        raise ValueError("dataset 必须为 main 或 heldout")
    readiness = check_readiness()
    if not readiness["ready_for_full_gates"]:
        return False, {
            "error": "核心模块入口未就绪，无法运行全量门禁；请检查 readiness 中未就绪的模块",
            "readiness": readiness,
        }

    from eval import metrics  # type: ignore[import-not-found]
    from expense_audit import pipeline  # type: ignore[import-not-found]
    from expense_audit.extractors.einvoice_xml import parse_einvoice_xml  # type: ignore[import-not-found]
    from expense_audit.schemas import ExpenseClaim  # type: ignore[import-not-found]

    policy_book = load_policy()

    # ---- G1: 数电票 XML 确定性抽取核验（20 份样本） ----
    xml_gold = _load_jsonl(DATA_DIR / "synthetic" / "einvoice_xml" / "_gold.jsonl")
    xml_preds: list[dict[str, Any]] = []
    for row in xml_gold:
        doc = parse_einvoice_xml(DATA_DIR / "synthetic" / "einvoice_xml" / row["file"])
        xml_preds.append(
            {
                "file": row["file"],
                "invoice_number": doc.invoice_number,
                "issue_date": doc.issue_date.isoformat() if doc.issue_date else None,
            }
        )
    g1_report = metrics.compute_g1_xml_metrics(xml_gold, xml_preds)

    # ---- G2 & G3: 报销单端到端流水线评测 ----
    if dataset == "heldout":
        claims_raw = _load_jsonl(DATA_DIR / "synthetic" / "claims_heldout_20.jsonl")
        gold_rows = _load_jsonl(DATA_DIR / "synthetic" / "_claims_gold_heldout_20.jsonl")
    else:
        claims_raw = _load_jsonl(DATA_DIR / "synthetic" / "claims_eval_120.jsonl")
        gold_rows = _load_jsonl(DATA_DIR / "synthetic" / "_claims_gold_120.jsonl")

    ledger = AuditLedger(":memory:")
    verdicts: list[dict[str, Any]] = []
    for idx, c_dict in enumerate(claims_raw):
        claim = ExpenseClaim.model_validate(c_dict)
        v = pipeline.audit_claim(
            claim,
            ledger=ledger,
            idempotency_key=f"gate-{dataset}-{idx:04d}",
            data_root=DATA_DIR / "synthetic",
            enable_soft_rules=False,
        )
        verdicts.append(v.model_dump(mode="json") if hasattr(v, "model_dump") else dict(v))
    ledger.close()

    g2_report = metrics.compute_g2_rule_metrics(gold_rows, verdicts)
    g3_report = metrics.compute_g3_citation_metrics(verdicts, policy_book)

    from expense_audit.llm_client import ResilientLLMClient
    from expense_audit.rag_soft.policy_rag import CATEGORY_CLAUSES, SoftRuleAgent

    agent = SoftRuleAgent(ResilientLLMClient(allow_live=False))
    required_count = bound_count = hotel_count = hotel_limit_count = 0
    for claim in claims_raw:
        required = {cid for line in claim["expense_lines"] for cid in CATEGORY_CLAUSES.get(line["category"], ())}
        context = agent.policy_context(claim)
        actual = {clause["clause_id"] for clause in context["clauses"]}
        required_count += len(required)
        bound_count += len(required & actual)
        if any(line["category"] == "hotel" for line in claim["expense_lines"]):
            hotel_count += 1
            hotel_limit_count += int(bool(context["hotel_standards"] and context["hotel_standards"][0].get("daily_limit")))

    expected_rule_pairs = matched_rule_pairs = 0
    preds = {v["claim_id"]: v for v in verdicts}
    for gold in gold_rows:
        expected = {rid for rid in gold["expected_rule_ids"] if rid.startswith("R")}
        actual = {f["rule_id"] for f in preds[gold["claim_id"]]["findings"]}
        expected_rule_pairs += len(expected)
        matched_rule_pairs += len(expected & actual)

    all_passed = bool(
        g1_report.get("passed")
        and g2_report.get("passed")
        and g3_report.get("passed")
    )
    summary = {
        "dataset": dataset,
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "offline_deterministic",
        "llm_calls": 0,
        "n_claims": len(claims_raw),
        "all_passed": all_passed,
        "G1_extraction": g1_report,
        "G2_hard_rules": g2_report,
        "G3_citation_grounding": g3_report,
        "required_policy_binding": {"matched": bound_count, "total": required_count},
        "hotel_standard_lookup": {"matched": hotel_limit_count, "total": hotel_count},
        "hard_rule_id_recall": {"matched": matched_rule_pairs, "total": expected_rule_pairs},
        "pending_supplement_claims": sum(bool(v["pending_materials"]) for v in verdicts),
        "status_mismatches": [
            {"claim_id": g["claim_id"], "expected": g["expected_status"], "actual": preds[g["claim_id"]]["status"]}
            for g in gold_rows if g["expected_status"] != preds[g["claim_id"]]["status"]
        ],
        "limitations": [
            "开发集离线运行；未调用在线 LLM，未测模型软规则一致率、模型引用伪造率、在线耗时或 token。",
            "引用回查只验证条款号和逐字子串；不评估论据与结论的语义相关性。",
            "缺水单检查已启用；旧开发集仅列发票附件，四态金标未包含全部缺水单情形。",
        ],
    }
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    out_file = REPORTS_DIR / f"gates_{dataset}.json"
    out_file.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (REPORTS_DIR / f"verdicts_{dataset}.jsonl").write_text(
        "".join(json.dumps(v, ensure_ascii=False) + "\n" for v in verdicts), encoding="utf-8",
    )
    return all_passed, summary


def main() -> int:
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser(description="运行 expense-audit 三道质量门禁（G1/G2/G3）")
    ap.add_argument("--dataset", choices=["main", "heldout"], default="main")
    ap.add_argument("--check-readiness", action="store_true", help="仅检查 L1–L4 模块入口就绪情况")
    args = ap.parse_args()

    if args.check_readiness:
        info = check_readiness()
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0

    passed, report = run_all_gates(dataset=args.dataset)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
