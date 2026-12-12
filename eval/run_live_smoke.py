"""Run six boundary claims through the full audit pipeline; mock is the default."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from expense_audit import pipeline  # noqa: E402
from expense_audit.llm_client import ResilientLLMClient, read_wincred_utf8  # noqa: E402
from expense_audit.policy import PolicyBook, load_policy  # noqa: E402
from expense_audit.schemas import ExpenseClaim  # noqa: E402

CASES_DIR = ROOT / "experiments" / "architecture-20261117"
ENV_NAMES = {
    "EXPENSE_AUDIT_BASE_URL",
    "EXPENSE_AUDIT_API_KEY",
    "EXPENSE_AUDIT_MODEL",
    "EXPENSE_AUDIT_ALLOW_LIVE_LLM",
}


def load_project_env() -> None:
    path = ROOT / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.strip().removeprefix("export ").partition("=")
        name = name.strip()
        if not separator or name not in ENV_NAMES or name in os.environ:
            continue
        value = value.strip()
        if value.startswith(("'", '"')):
            content, closing, trailing = value[1:].partition(value[0])
            if not closing or (trailing.strip() and not trailing.lstrip().startswith("#")):
                raise ValueError(f"Invalid quoted value for {name}")
            value = content
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        os.environ[name] = value


class MockTransport:
    """Return deterministic, grounded findings without opening a connection."""

    def __init__(self, book: PolicyBook) -> None:
        self.book = book
        self.calls = 0

    def __call__(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        prompt = payload["messages"][1]["content"]
        claim, _ = json.JSONDecoder().raw_decode(prompt[prompt.index("{"):])
        findings = []
        if claim["trip"]["purpose"] == "办事":
            findings.append(self.finding("S2", "WARN", "531-04"))
        submitted = date.fromisoformat(claim["submitted_at"])
        ended = date.fromisoformat(claim["trip"]["end_date"])
        if (submitted - ended).days > 30:
            findings.append(self.finding("S4", "WARN", "ENT-01"))
        if any(line["category"] == "hotel" for line in claim["expense_lines"]):
            if not any(att["kind"] == "hotel_folio" for att in claim["attachments"]):
                findings.append(self.finding("S5", "HUMAN_REVIEW", "ENT-06"))
        return {"choices": [{"message": {
            "role": "assistant",
            "content": json.dumps({"findings": findings}, ensure_ascii=False),
        }}]}

    def finding(self, rule_id: str, severity: str, clause_id: str) -> dict[str, str]:
        return {
            "rule_id": rule_id,
            "severity": severity,
            "policy_clause_id": clause_id,
            "policy_quote": self.book.get(clause_id).body,
            "message": f"Mock check: {rule_id}",
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mock", action="store_true", help="Run offline self-check (default)")
    mode.add_argument("--live", action="store_true", help="Load .env and call the configured model")
    parser.add_argument("--out", type=Path, help="Also write the JSON report to this path")
    args = parser.parse_args()

    if args.live:
        load_project_env()
    book = load_policy()
    transport = None if args.live else MockTransport(book)
    api_key = None
    if args.live:
        api_key = (os.environ.get("EXPENSE_AUDIT_API_KEY")
                   or os.environ.get("OPENAI_API_KEY") or read_wincred_utf8())
    client = ResilientLLMClient(
        transport=transport,
        api_key=api_key,
        allow_live=None if args.live else False,
        max_retries=0,
        timeout_seconds=60,
    )
    cases = json.loads((CASES_DIR / "cases.json").read_text(encoding="utf-8"))
    rows = []
    started = perf_counter()
    for case in cases:
        claim = ExpenseClaim.model_validate(case["claim"])
        case_started = perf_counter()
        verdict = pipeline.audit_claim(
            claim, data_root=CASES_DIR, llm_client=client, enable_soft_rules=True,
        )
        elapsed_ms = round((perf_counter() - case_started) * 1000, 2)
        findings = [{
            "rule_id": finding.rule_id,
            "layer": finding.layer,
            "severity": finding.severity.value,
            "policy_clause_id": finding.policy_clause_id,
            "quote_ok": book.quote_ok(finding.policy_clause_id, finding.policy_quote),
            **({"message": finding.message} if finding.rule_id == "L3_DEGRADED" else {}),
        } for finding in verdict.findings]
        rows.append({
            "case_id": claim.claim_id,
            "expected_status": case["expected_status"],
            "actual_status": verdict.status.value,
            "status_matched": verdict.status.value == case["expected_status"],
            "soft_rules_status": verdict.soft_rules_status,
            "findings": findings,
            "elapsed_ms": elapsed_ms,
        })

    all_findings = [finding for row in rows for finding in row["findings"]]
    model_findings = [finding for finding in all_findings if finding["layer"] == "L3_SOFT"]
    soft_rows = [row for row in rows if row["soft_rules_status"] != "skipped_hard_block"]
    matched = sum(row["status_matched"] for row in rows)
    rejected = sum(finding["rule_id"] == "G3_QUOTE_REJECTED" for finding in all_findings)
    degraded = sum(row["soft_rules_status"] == "degraded" for row in soft_rows)
    passed = (
        matched == len(rows)
        and all(finding["quote_ok"] for finding in all_findings)
        and not rejected
        and all(row["soft_rules_status"] == "completed" for row in soft_rows)
        and all((row["expected_status"] == "BLOCK")
                == (row["soft_rules_status"] == "skipped_hard_block") for row in rows)
    )
    if transport is not None:
        passed = passed and transport.calls == len(soft_rows)
    report = {
        "mode": "live" if args.live else "mock",
        "model": client.model if args.live else "mock",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "passed": passed,
        "summary": {
            "cases": len(rows),
            "status_matched": matched,
            "status_match_rate": matched / len(rows) if rows else None,
            "hard_rule_short_circuits": len(rows) - len(soft_rows),
            "soft_rules_cases": len(soft_rows),
            "soft_rules_status_matched": sum(row["status_matched"] for row in soft_rows),
            "soft_rules_completed": sum(row["soft_rules_status"] == "completed" for row in soft_rows),
            "soft_rules_degraded": degraded,
            "findings": len(all_findings),
            "quotes_ok": sum(finding["quote_ok"] for finding in all_findings),
            "model_findings": len(model_findings),
            "model_quotes_ok": sum(finding["quote_ok"] for finding in model_findings),
            "rejected_model_findings": rejected,
            "elapsed_ms": round((perf_counter() - started) * 1000, 2),
        },
        "rows": rows,
    }
    if transport is not None:
        report["summary"].update(transport_calls=transport.calls, network_requests=0)
    output = json.dumps(report, ensure_ascii=False, indent=2)
    for secret in (api_key, os.environ.get("EXPENSE_AUDIT_API_KEY"), os.environ.get("OPENAI_API_KEY")):
        if secret:
            output = output.replace(json.dumps(secret, ensure_ascii=False)[1:-1], "[REDACTED]")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
