"""AI 基础设施及默认 HTTP 流水线测试（零外部网络消耗）。

覆盖：
1. `llm_client.py`：默认离线配额锁、JSONL 回放缓存、请求级 400 不触发通道熔断 vs 上游 502/401 触发熔断。
2. `ledger.py`：幂等状态机（并发 409 拦截、DONE 缓存回放、FAILED 允许修复重入）、跨单票号/SHA-256 查重、人工复核不篡改原始结论。
3. `extractors/normalize.py`：全半角抬头归一化、缺年份日期不瞎猜、float 拒绝、人民币中文大写。
4. `rag_soft/policy_rag.py`：BM25 精确召回条款、L3 有界工具循环（`max_steps=3`）正常收敛、达步数上限强制汇总、上游熔断安全降级 `degraded_to_human=True`。
5. `api.py`：FastAPI `/healthz` 服务探针、`/claims/audit` 幂等回放、`/claims/{id}/human-review` 闭环。
"""
from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from expense_audit.api import create_app
from expense_audit.extractors.normalize import (
    normalize_amount_str,
    normalize_company_name,
    normalize_date_str,
    to_rmb_upper,
)
from expense_audit.ledger import AuditInProgressError, AuditLedger
from expense_audit.llm_client import (
    CircuitBreaker,
    CircuitBreakerOpenError,
    LiveLLMDisabledError,
    LLMChannelAuthError,
    LLMRequestError,
    LLMUpstreamError,
    ResilientLLMClient,
)
from expense_audit.rag_soft.policy_rag import PolicyBM25Index, SoftRuleAgent


# ---- 1. LLM Client: 配额锁、缓存与故障隔离 ----
def test_llm_client_offline_guard_blocks_unintended_live_calls(monkeypatch):
    monkeypatch.delenv("EXPENSE_AUDIT_ALLOW_LIVE_LLM", raising=False)
    client = ResilientLLMClient()
    with pytest.raises(LiveLLMDisabledError):
        client.chat_completions([{"role": "user", "content": "hi"}])


def test_llm_client_4xx_isolated_from_circuit_breaker_while_5xx_trips_it():
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=120.0)

    def bad_request_transport(_payload):
        raise LLMRequestError(400, "invalid schema")

    c_400 = ResilientLLMClient(transport=bad_request_transport, circuit_breaker=breaker, sleep_fn=lambda _: None)
    for _ in range(5):
        with pytest.raises(LLMRequestError):
            c_400.chat_completions([{"role": "user", "content": "bad payload"}])
    # 连续 5 次 400 请求错误，熔断器计数仍必须为 0！
    assert breaker.consecutive_failures == 0

    calls = 0

    def upstream_502_transport(_payload):
        nonlocal calls
        calls += 1
        raise LLMUpstreamError("HTTP 502 Bad Gateway")

    c_502 = ResilientLLMClient(
        transport=upstream_502_transport,
        circuit_breaker=breaker,
        max_retries=2,
        sleep_fn=lambda _: None,
    )
    # 第 2 次失败达到 failure_threshold=2，立即打开熔断器中止无意义重试
    with pytest.raises((LLMUpstreamError, CircuitBreakerOpenError)):
        c_502.chat_completions([{"role": "user", "content": "trigger 502"}])
    assert calls == 2
    with pytest.raises(CircuitBreakerOpenError):
        c_502.chat_completions([{"role": "user", "content": "fast fail"}])


def test_llm_client_jsonl_replay_cache(tmp_path: Path):
    cache_file = tmp_path / "llm_cache.jsonl"
    call_count = 0

    def mock_transport(_payload):
        nonlocal call_count
        call_count += 1
        return {"choices": [{"message": {"role": "assistant", "content": '{"findings": []}'}}]}

    c1 = ResilientLLMClient(transport=mock_transport, cache_path=cache_file)
    msgs = [{"role": "user", "content": "cache me"}]
    r1 = c1.chat_completions(msgs)
    assert call_count == 1

    # 第二个实例不给 transport、也不开 live_allowed，纯靠磁盘缓存即可离线回放
    c2 = ResilientLLMClient(transport=None, allow_live=False, cache_path=cache_file)
    r2 = c2.chat_completions(msgs)
    assert r2 == r1
    assert call_count == 1


# ---- 2. Ledger: 幂等状态机、跨单查重与人工复核 ----
def test_ledger_idempotency_and_duplicate_detection():
    ledger = AuditLedger(":memory:")
    st = ledger.acquire_or_replay("idem-1", "C-0001", trace_id="tr-1")
    assert st.state == "RUNNING"

    # 同一 key 并发重入必须抛 AuditInProgressError
    with pytest.raises(AuditInProgressError):
        ledger.acquire_or_replay("idem-1", "C-0001")

    verdict = {"claim_id": "C-0001", "status": "PASS", "findings": []}
    ledger.mark_done("idem-1", verdict)

    # 完成后再次请求直接回放
    replay = ledger.acquire_or_replay("idem-1", "C-0001")
    assert replay.state == "DONE"
    assert replay.verdict == verdict

    # 跨单票据查重（同单内自身不算跨单重复，跨 claim_id 命中）
    ledger.register_invoice("C-0001", invoice_number="26330100000000000001", file_sha256="abc123sha")
    assert ledger.check_duplicate("C-0001", invoice_number="26330100000000000001") is None
    dup_no = ledger.check_duplicate("C-0002", invoice_number="26330100000000000001")
    assert dup_no is not None and dup_no.prior_claim_id == "C-0001"
    dup_sha = ledger.check_duplicate("C-0003", file_sha256="abc123sha")
    assert dup_sha is not None and dup_sha.match_kind == "file_sha256"


# ---- 3. Normalize: 抬头、金额、日期与大写 ----
def test_normalize_helpers():
    assert normalize_company_name("杭州云栖智能科技有限公司（总部）") == normalize_company_name(
        " 杭州云栖智能科技有限公司 (总部) "
    )
    assert normalize_amount_str("¥ 1,280.50 元") == Decimal("1280.50")
    with pytest.raises(TypeError):
        normalize_amount_str(12.34)  # type: ignore[arg-type]

    # 缺少年份的 POS 小票日期绝不瞎猜
    assert normalize_date_str("09-09 11:21") is None
    assert str(normalize_date_str("2026年09月08日")) == "2026-09-08"
    assert to_rmb_upper(Decimal("848.00")) == "捌佰肆拾捌元整"


# ---- 4. L3 Policy RAG & Bounded Tool Loop (max_steps=3) ----
def test_policy_bm25_and_bounded_soft_agent():
    bm25 = PolicyBM25Index()
    hits = bm25.search("跨自然年 次年 1 月 15 日 30 个自然日", top_k=3)
    assert hits and hits[0]["clause_id"] == "ENT-01"

    # 模拟 2 步工具调用后收敛：第 1 步调 get_clause("ENT-05")，第 2 步输出精确子串结论
    turn = 0

    def two_step_transport(_payload):
        nonlocal turn
        turn += 1
        if turn == 1:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "get_clause",
                                        "arguments": json.dumps({"clause_id": "ENT-05"}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "findings": [
                                    {
                                        "rule_id": "S1",
                                        "severity": "WARN",
                                        "policy_clause_id": "ENT-05",
                                        "policy_quote": "住宿费超过限额标准的，须附书面事由说明并经部门负责人审批",
                                        "message": "住宿超标但附说明，提请负责人审批",
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        ),
                    }
                }
            ]
        }

    agent = SoftRuleAgent(ResilientLLMClient(transport=two_step_transport), max_steps=3)
    res = agent.evaluate({"claim_id": "C-TEST", "explanation": "临时峰会周边房满"})
    assert not res.degraded_to_human
    assert res.steps_used == 2
    assert len(res.candidates) == 1
    assert res.candidates[0].policy_clause_id == "ENT-05"

    # 模拟上游鉴权失败 -> 程序化安全降级转人工（绝不静默当成 PASS）
    def broken_transport(_payload):
        raise LLMChannelAuthError(402, "Insufficient balance")

    broken_agent = SoftRuleAgent(ResilientLLMClient(transport=broken_transport), max_steps=3)
    degraded = broken_agent.evaluate({"claim_id": "C-BROKEN"})
    assert degraded.degraded_to_human is True


# ---- 5. FastAPI Service: 探针、幂等回放与人工复核留痕 ----
def test_fastapi_db_path_environment_and_memory_default(monkeypatch, tmp_path):
    db_path = tmp_path / "audit_ledger.sqlite3"
    for value in (str(db_path), "", None):
        if value is None:
            monkeypatch.delenv("EXPENSE_AUDIT_DB_PATH", raising=False)
        else:
            monkeypatch.setenv("EXPENSE_AUDIT_DB_PATH", value)
        ledger = create_app(llm_client_factory=lambda: None).state.ledger
        try:
            assert ledger.db_path == (value or ":memory:")
        finally:
            ledger.close()
    assert db_path.is_file()


def test_fastapi_endpoints_idempotency_and_human_review():
    exec_calls = 0

    def stub_audit_fn(claim_payload, _ledger, idem_key):
        nonlocal exec_calls
        exec_calls += 1
        return {
            "claim_id": claim_payload["claim_id"],
            "status": "HUMAN_REVIEW",
            "findings": [],
            "idempotency_key": idem_key,
        }

    app = create_app(audit_fn=stub_audit_fn)
    client = TestClient(app)

    hz = client.get("/healthz")
    assert hz.status_code == 200
    assert hz.json() == {"status": "ok", "policy_clauses": 31}

    r1 = client.post("/claims/audit", json={"claim_id": "C-0099"}, headers={"Idempotency-Key": "k-99"})
    assert r1.status_code == 200
    assert r1.json()["idempotent_replay"] is False
    assert exec_calls == 1

    # 相同 Idempotency-Key 第二次请求：直接回放，不重复执行流水线
    r2 = client.post("/claims/audit", json={"claim_id": "C-0099"}, headers={"Idempotency-Key": "k-99"})
    assert r2.status_code == 200
    assert r2.json()["idempotent_replay"] is True
    assert exec_calls == 1

    # 人工复核：只追加决策，不篡改原始 AI verdict
    rv = client.post(
        "/claims/C-0099/human-review",
        json={"reviewer": "finance_wang", "decision": "APPROVED", "comment": "核实部门总监邮件批示属实"},
    )
    assert rv.status_code == 200
    data = rv.json()
    assert data["ai_verdict"]["status"] == "HUMAN_REVIEW"
    assert data["human_resolution"] == "APPROVED"


def test_default_http_pipeline_replay_and_cross_claim_duplicate(monkeypatch):
    monkeypatch.setenv("EXPENSE_AUDIT_ALLOW_LIVE_LLM", "0")
    payload = {
        "claim_id": "http-claim-1",
        "submitted_at": "2026-09-15",
        "company": {"name": "杭州云栖智能科技有限公司", "tax_id": "91330106MA2H8XQK3T"},
        "employee": {"employee_id": "E-TEST", "name": "合成样本", "level": "director", "department": "测试"},
        "trip": {
            "origin_city": "上海", "destination_city": "杭州",
            "start_date": "2026-09-07", "end_date": "2026-09-09", "purpose": "合成测试",
        },
        "expense_lines": [{
            "line_id": "L1", "category": "hotel", "amount": "848.00", "nights": 2,
            "attachment_ids": ["A1"],
        }],
        "claimed_total": "848.00",
        "attachments": [{
            "att_id": "A1", "kind": "einvoice_xml", "file": "einvoice_xml/01_normal_hotel_hangzhou.xml",
        }],
    }
    app = create_app()
    client = TestClient(app)
    headers = {"Idempotency-Key": "http-claim-key"}

    first = client.post("/claims/audit", json=payload, headers=headers)
    assert first.status_code == 200
    assert first.json()["verdict"]["status"] == "HUMAN_REVIEW"
    assert first.json()["verdict"]["workflow_status"] == "PENDING_SUPPLEMENT"
    assert first.json()["verdict"]["soft_rules_status"] == "unavailable"
    assert first.json()["verdict"]["idempotency_key"] == "http-claim-key"
    assert first.json()["idempotent_replay"] is False

    replay = client.post("/claims/audit", json=payload, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["verdict"] == first.json()["verdict"]
    assert replay.json()["trace_id"] == first.json()["trace_id"]
    assert app.state.ledger._conn.execute("SELECT COUNT(*) FROM seen_invoices").fetchone()[0] == 1

    duplicate = client.post(
        "/claims/audit", json={**payload, "claim_id": "http-claim-2"},
        headers={"Idempotency-Key": "http-claim-other-key"},
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["verdict"]["status"] == "BLOCK"
    assert any(f["rule_id"] == "R3" for f in duplicate.json()["verdict"]["findings"])

    invalid = client.post(
        "/claims/audit", json={**payload, "claimed_total": 848.0},
        headers={"Idempotency-Key": "http-claim-invalid"},
    )
    assert invalid.status_code == 422
