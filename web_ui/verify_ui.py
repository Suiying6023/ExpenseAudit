"""Exercise the workbench API offline, with a temporary ledger inside web_ui/data/."""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import DATA, EXPERIMENT, AuditLedger, AuditRequest, create_app, make_claim
from fastapi.testclient import TestClient


def forbidden_network(request):
    raise AssertionError(f"离线规则模式不得访问模型：{request.url.path}")


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    checks = []
    with tempfile.TemporaryDirectory(prefix="verify-", dir=DATA) as directory:
        db_path = Path(directory) / "ledger.sqlite3"
        app = create_app(db_path, llm_transport=httpx.MockTransport(forbidden_network))
        with TestClient(app) as client:
            def ok(method, path, **kwargs):
                response = client.request(method, path, **kwargs)
                assert response.status_code == 200, (path, response.status_code, response.text)
                return response

            home = ok("GET", "/")
            assert "text/html" in home.headers["content-type"] and "<html" in home.text
            assert home.text.count("<main") == 1 and '<section id="monitor"' in home.text
            assert './static/upgrade.css' in home.text and './static/upgrade.js' in home.text
            ok("GET", "/static/statement.svg")
            ok("GET", "/api/docs")
            assert ok("GET", "/api/health").json()["model_calls"] == 0
            checks.append("首页、静态素材、接口文档与健康检查")
            cases = ok("GET", "/api/cases").json()["cases"]
            assert len(cases) == 6
            results = {}
            for case in cases:
                result = ok("POST", "/api/audit", json={"case_id": case["id"]},
                            headers={"Idempotency-Key": case["id"]}).json()
                assert result["verdict"]["status"] == case["expected_status"], case["id"]
                assert [rule["id"] for rule in result["stages"]["l2"]["rules"]] == [f"R{number}" for number in range(1, 10)]
                assert result["stages"]["l2"]["short_circuited"] == (case["expected_status"] == "BLOCK")
                assert result["stages"]["l3"]["skipped"] == (case["expected_status"] == "BLOCK")
                assert result["ledger"]["state"] == "DONE"
                assert ok("GET", f"/api/runs/{result['run_id']}").json()["verdict"] == result["verdict"]
                results[case["id"]] = result
            assert results["meal-block"]["verdict"]["findings"][0]["rule_id"] == "R6"
            assert results["total-block"]["verdict"]["findings"][0]["rule_id"] == "R2"
            late = results["late-warn"]
            assert [finding["rule_id"] for finding in late["verdict"]["findings"]] == ["R9"]
            assert late["stages"]["l2"]["rules"][-1]["status"] == "WARN"
            assert not any(candidate["rule_id"] == "S4" for candidate in late["stages"]["l3"]["candidates"])
            checks.append("六个预置案例全部命中预期；R2/R6 短路 L3，R9 预警不重复生成 S4")

            for case_id, overrides, expected in [
                ("meal-pass", {"amount": "300.01", "claimed_total": "300.01"}, "BLOCK"),
                ("meal-pass", {"amount": "400.00", "claimed_total": "400.00", "days": 4}, "PASS"),
                ("meal-pass", {"days": 2}, "BLOCK"),
                ("hotel-review", {"company_name": "错误公司"}, "BLOCK"),
                ("hotel-review", {"tax_id": "WRONG-TAX-ID"}, "BLOCK"),
                ("purpose-warn", {"purpose": "已批准：客户接口验收"}, "PASS"),
                ("late-warn", {"submitted_at": "2026-11-12"}, "PASS"),
            ]:
                result = ok("POST", "/api/audit", json={"case_id": case_id, "overrides": overrides}).json()
                assert result["verdict"]["status"] == expected, overrides
            checks.append("自定义金额精确到分、天数、抬头、税号、事由与日期")

            fake = ok("POST", "/api/audit", json={"case_id": "meal-pass", "fault": "fake-quote"}).json()
            assert fake["verdict"]["status"] == "HUMAN_REVIEW"
            assert fake["verdict"]["findings"][0]["rule_id"] == "G3_QUOTE_REJECTED"
            assert fake["stages"]["l3"]["candidates"][0]["quote_valid"] is False
            assert fake["stages"]["l3"]["candidates"][0]["accepted"] is False
            checks.append("伪造条款被原文核验闸拒绝并转人工")

            replay = ok("POST", "/api/audit", json={"case_id": "hotel-review"},
                        headers={"Idempotency-Key": "hotel-review"}).json()
            assert replay["replayed"] and replay["verdict"] == results["hotel-review"]["verdict"]
            assert client.post("/api/audit", json={"case_id": "meal-block"},
                               headers={"Idempotency-Key": "hotel-review"}).status_code == 409
            fault = ok("POST", "/api/faults/idempotency", json={}).json()
            assert fault["same_verdict"] and fault["invoice_count_before"] == fault["invoice_count_after"] == 1
            assert [item["http_status"] for item in fault["checks"]] == [200, 200, 409]
            ledger = AuditLedger(db_path)
            try:
                locked_claim = make_claim(AuditRequest(case_id="meal-pass"), "CLAIM-locked-key")
                ledger.acquire_or_replay("locked-key", "CLAIM-locked-key", claim_payload=locked_claim.model_dump(mode="json"))
                locked = client.post("/api/audit", json={"case_id": "meal-pass"},
                                     headers={"Idempotency-Key": "locked-key"})
                assert locked.status_code == 409 and locked.json()["state"] == "RUNNING"
                ledger.mark_failed("locked-key", "验收释放占用")
            finally:
                ledger.close()
            # Actual parallel HTTP calls share a key; exactly one audit and invoice are persisted.
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(client.post, "/api/audit", json={"case_id": "hotel-review"},
                                       headers={"Idempotency-Key": "parallel-key"}) for _ in range(2)]
                concurrent = [future.result() for future in futures]
            assert all(response.status_code in (200, 409) for response in concurrent)
            assert any(response.status_code == 200 for response in concurrent)
            with closing(sqlite3.connect(db_path)) as conn:
                assert conn.execute("SELECT COUNT(*) FROM seen_invoices WHERE claim_id = 'CLAIM-parallel-key'").fetchone()[0] == 1
            checks.append("同键回放、变更输入 409、真实并发请求及 RUNNING 锁 409")

            original = results["hotel-review"]
            for decision in ("APPROVED", "REJECTED"):
                review = ok("POST", "/api/runs/hotel-review/review", json={"decision": decision,
                            "reviewer": "验收复核员", "comment": f"现场复核 {decision}"}).json()
                assert review["ledger"]["ai_verdict"] == original["verdict"]
            assert len(review["ledger"]["human_reviews"]) == 2
            assert review["ledger"]["human_resolution"] == "REJECTED"
            child = ok("POST", "/api/runs/hotel-review/supplement", json={}).json()
            assert child["parent_run_id"] == "hotel-review" and child["run_id"] != "hotel-review"
            assert child["claim_id"] == original["claim_id"] and child["verdict"]["status"] == "PASS"
            assert child["verdict"]["material_version"] == 2
            assert child["ledger"]["human_resolution"] is None
            assert child["stages"]["l1"]["documents"][1]["anchors"][0]["matched"]
            after = ok("GET", "/api/runs/hotel-review").json()
            assert after["verdict"] == original["verdict"] and len(after["ledger"]["supplements"]) == 1
            assert after["ledger"]["human_resolution"] == "REJECTED"
            assert not after["ledger"]["is_latest"] and child["ledger"]["is_latest"]
            assert client.post("/api/runs/hotel-review/review", json={"decision": "APPROVED", "comment": "旧版"}).status_code == 409
            assert client.post("/api/runs/hotel-review/supplement", json={}).status_code == 409
            original_replay = ok("POST", "/api/audit", json={"case_id": "hotel-review"},
                                 headers={"Idempotency-Key": "hotel-review"}).json()
            assert original_replay["verdict"] == original["verdict"] and original_replay["replayed"]
            with closing(sqlite3.connect(db_path)) as conn:
                stored = json.loads(conn.execute("SELECT verdict_json FROM audit_runs WHERE idempotency_key = 'hotel-review'").fetchone()[0])
                assert stored == original["verdict"]
            checks.append("追加人工复核、补水单续审 PASS、OCR 锚点与原始裁决保留")

            race_run = ok("POST", "/api/audit", json={"case_id": "hotel-review"},
                          headers={"Idempotency-Key": "version-race"}).json()
            original_review = AuditLedger.add_human_review
            def supplement_before_review(ledger, *args, **kwargs):
                assert kwargs["expected_material_version"] == race_run["ledger"]["material_version"]
                assert client.post("/api/runs/version-race/supplement", json={}).status_code == 200
                return original_review(ledger, *args, **kwargs)
            with patch.object(AuditLedger, "add_human_review", autospec=True, side_effect=supplement_before_review):
                raced = client.post("/api/runs/version-race/review", json={"decision": "APPROVED", "comment": "并发版本校验"})
            assert raced.status_code == 409
            checks.append("人工复核携带材料版本并发锁，补件续审后旧版本返回 409")

            retrieval = ok("GET", "/api/retrieval", params={"q": "伙食补助 每人每天100元"}).json()
            assert any(hit["clause_id"] == "ENT-08" for hit in retrieval["hits"])
            experiments = ok("GET", "/api/experiments").json()
            saved = json.loads((EXPERIMENT / "results.json").read_text(encoding="utf-8"))
            assert experiments["direct"] == saved["direct"] and experiments["layered"] == saved["layered"]
            assert experiments["direct"]["matched"] == 5 and experiments["layered"]["matched"] == 6
            assert experiments["direct"]["total_tokens"] == 19866 and experiments["layered"]["total_tokens"] == 10119
            assert experiments["ablation"]["before"] == "PASS" and experiments["ablation"]["after"]["status"] == "BLOCK"
            assert experiments["offline"]["irrelevant_real_quote_passes"] is True
            for source in experiments["sources"]:
                assert not source["url"].startswith("/")
                assert ok("GET", "/" + source["url"]).json() == json.loads((EXPERIMENT / source["name"]).read_text(encoding="utf-8"))
            assert len(ok("GET", "/api/runs").json()["runs"]) >= 6
            checks.append("BM25 检索、真实实验指标、ENT-08 消融与原始 JSON 来源")

            for overrides in ({"amount": 300.01}, {"amount": "NaN"}, {"amount": "-1"},
                              {"amount": "0.001"}, {"days": 0}, {"days": 1.5},
                              {"company_name": "   "}, {"unknown": "x"}):
                assert client.post("/api/audit", json={"case_id": "meal-pass", "overrides": overrides}).status_code == 422
            assert client.post("/api/runs/hotel-review/review", json={"decision": "APPROVED", "comment": "   "}).status_code == 422
            assert client.post("/api/runs/meal-pass/supplement", json={}).status_code == 422
            assert client.get("/api/runs/unknown").status_code == 404
            assert client.get("/api/sources/secret.json").status_code == 422
            checks.append("非法输入 422、未知记录 404 与来源白名单")
        verify_upgrade(Path(directory), checks)
    for check in checks:
        print(f"PASS  {check}")
    print(f"验收通过：{len(checks)} 组检查；6/6 离线案例；实时 L3 使用 MockTransport；预期冲突 409、输入错误 422、限流 429。")


def verify_upgrade(directory, checks):
    def unreachable(request):
        raise httpx.ConnectError("upstream-private-secret", request=request)

    with patch.dict(os.environ, {"AUDIT_LOCAL_LLM_BASE_URL": "http://127.0.0.1:18088", "AUDIT_LOCAL_LLM_API_KEY": "audit-secret"}):
        offline = create_app(directory / "offline.sqlite3", llm_transport=httpx.MockTransport(unreachable))
        with TestClient(offline) as client:
            status = client.get("/api/local-llm/status")
            assert status.status_code == 200 and not status.json()["online"]
            assert "qwen" in status.json()["message"] and "secret" not in status.text
            result = client.post("/api/audit", json={"case_id": "meal-pass", "mode": "local"}).json()
            assert result["verdict"]["status"] == "HUMAN_REVIEW" and result["llm"]["calls"] == 0
            assert result["llm"]["state"] == "unavailable" and "secret" not in json.dumps(result)
            blocked = client.post("/api/audit", json={"case_id": "meal-block", "mode": "local"}).json()
            assert blocked["verdict"]["status"] == "BLOCK" and blocked["llm"]["calls"] == 0
            recovered = client.post("/api/audit", json={"case_id": "meal-pass", "mode": "offline"}).json()
            assert recovered["verdict"]["status"] == "PASS"
            checks.append("本地不可达返回安全状态、实时降级转人工、离线恢复与 L2 短路")

        sent = []
        scenario = {"quote": "严禁无实质内容、无明确公务目的的差旅活动", "busy": False, "invalid": False, "severity": "WARN"}

        def model(request):
            sent.append(request.url.path)
            assert request.headers["authorization"] == "Bearer audit-secret"
            if request.url.path == "/health":
                return httpx.Response(200, json={"status": "ok", "loaded": True, "model": "qwen4-256k", "api_key": "audit-secret"})
            if request.url.path == "/status":
                return httpx.Response(200, json={"busy": scenario["busy"], "queued": 0, "last_answer": "audit-secret"})
            assert request.url.path == "/v1/chat/completions" and request.method == "POST"
            body = json.loads(request.content)
            assert body["model"] == "qwen4-256k" and body["stream"] is False
            evidence = json.loads(body["messages"][1]["content"])
            assert "ENT-08" in [item["clause_id"] for item in evidence["policies"]]
            content = "invalid-json" if scenario["invalid"] else json.dumps({"status": scenario["severity"], "findings": [{
                "rule_id": "S2", "severity": scenario["severity"], "policy_clause_id": "531-04",
                "policy_quote": scenario["quote"], "message": "公务目的不明确，请补充具体事项。"}]}, ensure_ascii=False)
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}],
                                           "usage": {"prompt_tokens": 250, "completion_tokens": 70, "total_tokens": 320},
                                           "timings": {"predicted_per_second": 34.2}})

        live = create_app(directory / "live.sqlite3", llm_transport=httpx.MockTransport(model))
        with TestClient(live) as client:
            status = client.get("/api/local-llm/status")
            assert status.json()["ready"] and status.json()["idle"] and "audit-secret" not in status.text
            body = {"case_id": "purpose-warn", "mode": "local"}
            first = client.post("/api/audit", json=body, headers={"Idempotency-Key": "real-l3"}).json()
            assert first["verdict"]["status"] == "WARN" and first["llm"]["state"] == "completed"
            assert first["llm"]["usage"]["total_tokens"] == 320
            assert first["llm"]["decode_tokens_per_second"] == 34.2
            assert first["stages"]["l3"]["candidates"][0]["accepted"]
            count = len(sent)
            replay = client.post("/api/audit", json=body, headers={"Idempotency-Key": "real-l3"}).json()
            assert replay["replayed"] and len(sent) == count
            assert client.post("/api/audit", json={**body, "mode": "offline"}, headers={"Idempotency-Key": "real-l3"}).status_code == 409
            scenario["quote"] = "所有报销必须扣除20%管理费"
            fake = client.post("/api/audit", json=body).json()
            assert fake["verdict"]["status"] == "HUMAN_REVIEW" and not fake["stages"]["l3"]["candidates"][0]["accepted"]
            scenario.update(quote="严禁无实质内容、无明确公务目的的差旅活动", severity="BLOCK")
            escalation = client.post("/api/audit", json=body).json()
            assert escalation["verdict"]["status"] == "HUMAN_REVIEW"
            scenario.update(severity="WARN", invalid=True)
            malformed = client.post("/api/audit", json=body).json()
            assert malformed["llm"]["state"] == "degraded" and malformed["verdict"]["status"] == "HUMAN_REVIEW"
            scenario.update(invalid=False, busy=True)
            count = sent.count("/v1/chat/completions")
            busy = client.post("/api/audit", json=body).json()
            assert busy["llm"]["calls"] == 0 and sent.count("/v1/chat/completions") == count
            live.state.llm_transport = httpx.MockTransport(forbidden_network)
            assert client.post("/api/audit", json={"case_id": "meal-block", "mode": "local"}).json()["verdict"]["status"] == "BLOCK"
            checks.append("Mock 本地 L3、真/假引用核验、权限越界、无效回答、忙碌与无模型幂等回放")

            report = client.get("/api/reports")
            assert report.status_code == 200
            report = report.json()
            assert report["evaluation"]["n_claims"] == 120
            assert report["pytest"]["passed"] >= 100 and report["pytest"]["failed"] == 0
            assert report["missed_claims"] == []
            assert report["benchmark"]["short_tokens_per_second"] == [33.3, 36.8]
            assert report["benchmark"]["context_tokens"] == 249878 and report["benchmark"]["followup_seconds"] == 0.91
            for source in report["sources"]:
                assert client.get(source["url"]).status_code == 200
            for static in ("upgrade.js", "upgrade.css"):
                assert client.get(f"/static/{static}").status_code == 200
            for path in ("/static/%2e%2e%2fapp.py", "/api/reports/source/%2e%2e%2fapp.py", "/static/app.py", "/api/sources/..%5Capp.py"):
                assert client.get(path).status_code in (404, 422)
            assert client.post("/api/audit", json={"case_id": "meal-pass", "file": "D:/private.txt"}).status_code == 422
            assert client.post("/api/ledger/reset", json={"confirm": "wrong"}).status_code == 422
            assert client.post("/api/ledger/reset", json={"confirm": "RESET_AUDIT_LEDGER"}, headers={"Origin": "https://attacker.example"}).status_code == 403
            assert client.post("/api/ledger/reset", json={"confirm": "RESET_AUDIT_LEDGER"},
                               headers={"Host": "interv.suiying.us", "Origin": "https://interv.suiying.us"}).status_code == 200
            assert client.get("/api/runs").json()["runs"] == []
            assert client.get("/api/runs/real-l3").status_code == 404
            assert client.post("/api/audit", json={"case_id": "meal-pass"}).json()["verdict"]["status"] == "PASS"
            checks.append("真实报告与便携基准、静态白名单、路径遍历拒绝、同源重置与重置后可运行")

        with TestClient(create_app(directory / "limited.sqlite3", rate_limit=2)) as client:
            assert client.get("/api/health").status_code == 200
            assert client.get("/api/health").status_code == 200
            response = client.get("/api/health", headers={"X-Forwarded-For": "9.9.9.9"})
            assert response.status_code == 429 and response.headers["Retry-After"] == "60"
        configured_db = directory / "configured" / "ui_ledger.sqlite3"
        with patch.dict(os.environ, {"EXPENSE_AUDIT_UI_DB_PATH": str(configured_db)}):
            configured = create_app(llm_transport=httpx.MockTransport(forbidden_network))
        assert configured.state.db_path == configured_db.resolve() and configured_db.exists()
        with patch.dict(os.environ, {"EXPENSE_AUDIT_AUTH_QUOTA_URL": "http://127.0.0.1:18782/quota"}):
            with TestClient(create_app(directory / "auth-role.sqlite3", llm_transport=httpx.MockTransport(forbidden_network))) as client:
                assert client.get("/api/auth/context").json()["auth_role"] == "guest"
                assert client.post("/api/ledger/reset", json={"confirm": "RESET_AUDIT_LEDGER"}).status_code == 403
                assert client.post("/api/ledger/reset", json={"confirm": "RESET_AUDIT_LEDGER"},
                                   headers={"X-Auth-Role": "owner"}).status_code == 200
        checks.append("访客台账重置 403、管理员重置 200")
        from local_llm import local_base_url
        for bad in ("https://example.com", "http://169.254.169.254", "http://127.0.0.1:18088/private", "http://user:secret@127.0.0.1:18088"):
            with patch.dict(os.environ, {"AUDIT_LOCAL_LLM_BASE_URL": bad}):
                try:
                    local_base_url()
                except ValueError:
                    pass
                else:
                    raise AssertionError("公网上游、路径或嵌入凭据未被拒绝")
        checks.append("IP 限流 429、伪造代理头无效、本地模型地址仅允许内网与回环")


if __name__ == "__main__":
    main()
