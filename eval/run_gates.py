"""Offline gates for caller-provided synthetic claims and independent references."""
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


def run_all_gates(*, claims: Path, reference: Path, xml_reference: Path, data_root: Path, report_dir: Path) -> tuple[bool, dict[str, Any]]:
    dataset = "supplied"
    readiness = check_readiness()
    if not readiness["ready_for_full_gates"]:
        return False, {
            "error": "尚有用户核心模块未完成，无法跑全量门禁（请先按 STAGE1..4_HANDSON_GUIDE 完成各关卡）",
            "readiness": readiness,
        }

    from eval import metrics  # type: ignore[import-not-found]
    from expense_audit import pipeline  # type: ignore[import-not-found]
    from expense_audit.extractors.einvoice_xml import parse_einvoice_xml  # type: ignore[import-not-found]
    from expense_audit.schemas import ExpenseClaim  # type: ignore[import-not-found]

    policy_book = load_policy()

    # ---- G1: 数电票 XML 确定性抽取核验（20 份样本） ----
    xml_gold = _load_jsonl(xml_reference)
    xml_preds: list[dict[str, Any]] = []
    for row in xml_gold:
        doc = parse_einvoice_xml(data_root / "einvoice_xml" / row["file"])
        xml_preds.append(
            {
                "file": row["file"],
                "invoice_number": doc.invoice_number,
                "issue_date": doc.issue_date.isoformat() if doc.issue_date else None,
            }
        )
    g1_report = metrics.compute_g1_xml_metrics(xml_gold, xml_preds)

    # ---- G2 & G3: 报销单端到端流水线评测 ----
    claims_raw = _load_jsonl(claims)
    gold_rows = _load_jsonl(reference)

    ledger = AuditLedger(":memory:")
    verdicts: list[dict[str, Any]] = []
    for idx, c_dict in enumerate(claims_raw):
        claim = ExpenseClaim.model_validate(c_dict)
        v = pipeline.audit_claim(
            claim,
            ledger=ledger,
            idempotency_key=f"gate-{dataset}-{idx:04d}",
            data_root=data_root,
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
    report_dir.mkdir(parents=True, exist_ok=True)
    out_file = report_dir / f"gates_{dataset}.json"
    out_file.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (report_dir / f"verdicts_{dataset}.jsonl").write_text(
        "".join(json.dumps(v, ensure_ascii=False) + "\n" for v in verdicts), encoding="utf-8",
    )
    return all_passed, summary


def main() -> int:
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser(description="运行 expense-audit 三道质量门禁（G1/G2/G3）")
    ap.add_argument("--claims", type=Path)
    ap.add_argument("--reference", type=Path)
    ap.add_argument("--xml-reference", type=Path)
    ap.add_argument("--data-root", type=Path, default=DATA_DIR / "synthetic")
    ap.add_argument("--report-dir", type=Path, default=ROOT / "runtime" / "evaluation")
    ap.add_argument("--check-readiness", action="store_true", help="仅探测 Stage 1-4 模块就绪情况")
    args = ap.parse_args()

    if args.check_readiness:
        info = check_readiness()
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0

    if not all((args.claims, args.reference, args.xml_reference)):
        ap.error("provide --claims, --reference and --xml-reference; private evaluation data is not bundled")
    passed, report = run_all_gates(claims=args.claims, reference=args.reference,
                                   xml_reference=args.xml_reference, data_root=args.data_root,
                                   report_dir=args.report_dir)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
