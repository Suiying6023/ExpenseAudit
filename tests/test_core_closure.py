"""费用边界、必要条款注入与补件续审；全部离线构造。"""
from __future__ import annotations

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from expense_audit import llm_client, schemas
from expense_audit.api import create_app
from expense_audit.ledger import AuditConflictError, AuditLedger
from expense_audit.llm_client import ResilientLLMClient
from expense_audit.pipeline import audit_claim
from expense_audit.policy import load_policy
from expense_audit.rag_soft.policy_rag import SoftRuleAgent
from expense_audit.rules.hard_rules import evaluate_hard_rules
from tests.test_stage2_hard_rules import _make_clean_bundle


def hotel_payload():
    claim, _ = _make_clean_bundle(schemas)
    claim.claim_id = "supplement-claim"
    claim.employee.level = schemas.EmployeeLevel.director
    claim.trip.destination_city = "杭州"
    claim.trip.start_date = date(2026, 9, 7)
    claim.trip.end_date = date(2026, 9, 9)
    claim.submitted_at = date(2026, 9, 15)
    claim.expense_lines = [claim.expense_lines[0]]
    claim.expense_lines[0].amount = Decimal("848.00")
    claim.claimed_total = Decimal("848.00")
    claim.attachments[0].file = "einvoice_xml/01_normal_hotel_hangzhou.xml"
    return claim.model_dump(mode="json")


def no_findings(_payload):
    return {"choices": [{"message": {"role": "assistant", "content": '{"findings": []}'}}]}


def supplement(version=2, file=None):
    return {"material_version": version, "attachments": [{
        "att_id": "F1", "kind": "hotel_folio", "line_id": "L1",
        "file": str(file or ROOT / "tests" / "fixtures" / "hotel_folio.txt"),
    }]}


def test_complete_clean_claim_auto_passes_with_soft_rules_disabled():
    payload = hotel_payload()
    payload["claim_id"] = "clean-complete"
    payload["attachments"].extend(supplement()["attachments"])
    claim = schemas.ExpenseClaim.model_validate(payload)

    verdict = audit_claim(claim, enable_soft_rules=False)

    assert verdict.status == schemas.AuditStatus.PASS
    assert verdict.findings == []
    assert verdict.pending_materials == []
    assert verdict.workflow_status == "REVIEWED"
    assert verdict.soft_rules_status == "disabled"


@pytest.mark.parametrize("start,end,amount,days,blocked", [
    ("2026-10-10", "2026-10-12", "300.00", 3, False),
    ("2026-10-10", "2026-10-12", "300.01", 3, True),
    ("2026-10-10", "2026-10-12", "301.00", 3, True),
    ("2026-10-31", "2026-11-02", "300.00", 3, False),
    ("2026-12-31", "2027-01-02", "300.01", 3, True),
    ("2026-12-31", "2027-01-01", "200.00", 2, False),
    ("2026-12-31", "2027-01-01", "200.01", 2, True),
    ("2026-10-10", "2026-10-10", "100.00", 1, False),
    ("2026-10-10", "2026-10-10", "100.01", 1, True),
    ("2026-10-10", "2026-10-12", "300.00", 4, True),
])
def test_meal_decimal_and_calendar_boundaries(start, end, amount, days, blocked):
    claim, _ = _make_clean_bundle(schemas)
    claim.trip.start_date, claim.trip.end_date = date.fromisoformat(start), date.fromisoformat(end)
    claim.expense_lines = [claim.expense_lines[1]]
    claim.expense_lines[0].amount = Decimal(amount)
    claim.expense_lines[0].days = days
    claim.claimed_total = Decimal(amount)
    claim.attachments = []
    findings = evaluate_hard_rules(claim, {})
    assert bool(findings) == blocked
    assert all(f.rule_id == "R6" and f.policy_clause_id == "ENT-08" for f in findings)


def test_required_policy_context_reaches_first_model_call():
    claim, _ = _make_clean_bundle(schemas)
    claim.expense_lines[1].amount = Decimal("301.00")
    requests = []

    def transport(payload):
        requests.append(payload)
        return no_findings(payload)

    agent = SoftRuleAgent(ResilientLLMClient(transport=transport))
    # 即使 BM25 一条都未命中，必要条款和城市标准仍进入首轮上下文。
    agent.bm25.search = lambda *args, **kwargs: []
    result = agent.evaluate(claim.model_dump(mode="json"))
    assert not result.degraded_to_human
    prompt = requests[0]["messages"][1]["content"]
    assert all(cid in prompt for cid in ("ENT-08", "ENT-06", "497-03", "ENT-05"))
    assert "每人每天 100 元" in prompt
    assert '"daily_limit": "500"' in prompt


def test_bm25_supplements_required_context_without_duplicates():
    agent = SoftRuleAgent(ResilientLLMClient(transport=no_findings))
    agent.bm25.search = lambda *a, **k: [
        {"clause_id": "ENT-08", "body": agent.book.get("ENT-08").body},
        {"clause_id": "ENT-03", "body": agent.book.get("ENT-03").body},
    ]
    context = agent.policy_context({"expense_lines": [{"category": "meal_allowance"}]})
    ids = [c["clause_id"] for c in context["clauses"]]
    assert ids.count("ENT-08") == 1 and "ENT-03" in ids


@pytest.mark.parametrize("month,limit,peak", [(1, "450", True), (12, "450", True), (6, "350", False)])
def test_city_standard_uses_actual_base_and_uplifted_fields(month, limit, peak):
    agent = SoftRuleAgent(ResilientLLMClient(transport=no_findings))
    result = json.loads(agent._exec_tool("query_city_standard", {"city": "海口", "level": "staff", "month": month}))
    assert result["daily_limit"] == limit and result["is_peak"] is peak


def test_r2_general_total_uses_general_review_clause():
    claim, _ = _make_clean_bundle(schemas)
    claim.expense_lines = [claim.expense_lines[1]]
    claim.claimed_total = Decimal("300.01")
    findings = evaluate_hard_rules(claim, {})
    assert len(findings) == 1 and findings[0].rule_id == "R2"
    assert findings[0].policy_clause_id == "531-25"
    assert "住宿" not in findings[0].policy_quote
    assert load_policy().quote_ok(findings[0].policy_clause_id, findings[0].policy_quote)


def test_optional_factory_offline_and_missing_credentials(monkeypatch):
    monkeypatch.setenv("EXPENSE_AUDIT_ALLOW_LIVE_LLM", "0")
    monkeypatch.setattr(llm_client, "read_wincred_utf8", lambda: pytest.fail("离线不应读取凭据"))
    assert llm_client.create_optional_llm_client() is None
    monkeypatch.setenv("EXPENSE_AUDIT_ALLOW_LIVE_LLM", "1")
    monkeypatch.delenv("EXPENSE_AUDIT_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(llm_client, "read_wincred_utf8", lambda: None)
    assert llm_client.create_optional_llm_client() is None


def test_default_factory_is_used_and_l3_verifier_runs(monkeypatch):
    calls = []

    def transport(payload):
        calls.append(payload)
        return {"choices": [{"message": {"content": json.dumps({"findings": [{
            "rule_id": "S2", "severity": "WARN", "policy_clause_id": "531-04",
            "policy_quote": load_policy().get("531-04").body, "message": "事由需补充",
        }]}, ensure_ascii=False)}}]}

    monkeypatch.setattr("expense_audit.api.create_optional_llm_client", lambda: ResilientLLMClient(transport=transport))
    payload = hotel_payload()
    payload["attachments"].extend(supplement()["attachments"])
    response = TestClient(create_app()).post("/claims/audit", json=payload, headers={"Idempotency-Key": "model"})
    assert response.status_code == 200
    verdict = response.json()["verdict"]
    assert verdict["status"] == "WARN" and verdict["soft_rules_status"] == "completed"
    assert verdict["findings"][0]["rule_id"] == "S2" and len(calls) == 1


def test_supplement_reaudit_replay_history_and_restart(tmp_path):
    calls = []

    def transport(payload):
        calls.append(payload)
        return no_findings(payload)

    db = tmp_path / "audit.db"
    app = create_app(db_path=db, llm_client_factory=lambda: ResilientLLMClient(transport=transport))
    client = TestClient(app)
    first = client.post("/claims/audit", json=hotel_payload(), headers={"Idempotency-Key": "initial"}).json()
    assert first["verdict"]["workflow_status"] == "PENDING_SUPPLEMENT"
    assert first["verdict"]["status"] == "HUMAN_REVIEW"
    review = client.post("/claims/supplement-claim/human-review", json={
        "reviewer": "finance", "decision": "APPROVED", "comment": "已核实第一版材料",
    })
    assert review.json()["human_resolution"] == "APPROVED"
    path = "/claims/supplement-claim/supplement"
    second = client.post(path, json=supplement())
    assert second.status_code == 200
    reviewed = second.json()["verdict"]
    assert reviewed["status"] == "PASS" and reviewed["pending_materials"] == []
    assert reviewed["material_version"] == 2
    replay = client.post(path, json=supplement(), headers={"Idempotency-Key": "different-key"})
    assert replay.json()["idempotent_replay"] and replay.json()["verdict"] == reviewed
    assert replay.headers["X-Trace-Id"] == second.headers["X-Trace-Id"]
    assert len(calls) == 2
    assert app.state.ledger._conn.execute("SELECT COUNT(*) FROM seen_invoices").fetchone()[0] == 1
    record = client.get("/claims/supplement-claim").json()
    assert record["human_resolution"] is None
    assert record["human_reviews"][0]["material_version"] == 1
    history = record["audit_history"]
    assert len(history) == 2 and history[0]["verdict"] == first["verdict"]
    assert len(history[0]["claim"]["attachments"]) == 1
    assert len(history[1]["claim"]["attachments"]) == 2
    app.state.ledger.close()
    restarted = create_app(db_path=db, llm_client_factory=lambda: None)
    response = TestClient(restarted).post(path, json=supplement())
    assert response.json()["idempotent_replay"] and response.json()["verdict"] == reviewed
    restarted.state.ledger.close()


def test_human_review_rejects_stale_material_version():
    app = create_app(llm_client_factory=lambda: ResilientLLMClient(transport=no_findings))
    client = TestClient(app)
    assert client.post("/claims/audit", json=hotel_payload(), headers={"Idempotency-Key": "initial"}).status_code == 200
    second = client.post("/claims/supplement-claim/supplement", json=supplement())
    assert second.status_code == 200 and second.json()["verdict"]["material_version"] == 2
    review = client.post("/claims/supplement-claim/human-review", json={
        "reviewer": "finance", "decision": "APPROVED", "comment": "已核实材料", "material_version": 1,
    })
    assert review.status_code == 409
    assert review.json()["detail"] == "仅允许对最新材料版本提交人工复核，请刷新页面"
    assert client.get("/claims/supplement-claim").json()["human_reviews"] == []
    app.state.ledger.close()


def test_supplement_validation_and_missing_file(tmp_path):
    app = create_app(llm_client_factory=lambda: ResilientLLMClient(transport=no_findings))
    client = TestClient(app)
    path = "/claims/supplement-claim/supplement"
    assert client.post(path, json=supplement()).status_code == 404
    client.post("/claims/audit", json=hotel_payload(), headers={"Idempotency-Key": "initial"})
    assert client.post(path, json=supplement(4)).status_code == 409
    bad = supplement()
    bad["attachments"][0]["line_id"] = "unknown"
    assert client.post(path, json=bad).status_code == 422
    missing = supplement(file=tmp_path / "absent.txt")
    result = client.post(path, json=missing)
    assert result.json()["verdict"]["workflow_status"] == "PENDING_SUPPLEMENT"
    assert client.post(path, json=supplement()).status_code == 409
    # 新版本修正缺失文件；回放旧版本仍保留原缺件结论。
    assert client.post(path, json=supplement(3)).json()["verdict"]["status"] == "PASS"
    replay = client.post(path, json=missing).json()
    assert replay["idempotent_replay"] and replay["verdict"]["material_version"] == 2
    assert replay["verdict"]["workflow_status"] == "PENDING_SUPPLEMENT"
    assert client.get("/claims/supplement-claim").json()["material_version"] == 3


def test_concurrent_supplement_calls_model_once():
    entered, release = threading.Event(), threading.Event()
    call_count = 0

    def transport(payload):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            entered.set()
            assert release.wait(5)
        return no_findings(payload)

    app = create_app(llm_client_factory=lambda: ResilientLLMClient(transport=transport))
    client = TestClient(app)
    client.post("/claims/audit", json=hotel_payload(), headers={"Idempotency-Key": "initial"})
    path = "/claims/supplement-claim/supplement"
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, path, json=supplement())
        try:
            assert entered.wait(5)
            assert client.post(path, json=supplement()).status_code == 409
        finally:
            release.set()
        assert pending.result().status_code == 200
    assert call_count == 2
    assert client.post(path, json=supplement()).json()["idempotent_replay"]


def test_ledger_rejects_cross_claim_idempotency_key():
    ledger = AuditLedger()
    ledger.acquire_or_replay("key", "one")
    ledger.mark_done("key", {"claim_id": "one", "status": "PASS"})
    with pytest.raises(AuditConflictError):
        ledger.acquire_or_replay("key", "two")


def test_offline_gate_readiness():
    from eval.run_gates import check_readiness
    assert check_readiness()["ready_for_full_gates"]
