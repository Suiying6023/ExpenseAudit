"""Verify asynchronous intake, stage tracking and task notifications."""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from threading import Event
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

import app as workbench
from app import DATA, create_app


def wait_for_job(client, run_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{run_id}").json()
        if job["state"] != "RUNNING":
            assert job["state"] == "DONE", job
            return job
        time.sleep(.02)
    raise AssertionError("Background task did not finish")


def verify_cloud_quota():
    quota_calls = []
    model_calls = []

    def consume(url, *, json, timeout):
        quota_calls.append((url, json, timeout))
        status = {"exhausted": 429, "service-down": 503}.get(json["token_id"], 200)
        return httpx.Response(status, json={"used": 1, "limit": 4, "remaining": 3},
                              request=httpx.Request("POST", url))

    def model(request):
        model_calls.append(request.url.path)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps({"status": "PASS", "findings": []})}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}})

    env = {
        "EXPENSE_AUDIT_AUTH_QUOTA_URL": "http://127.0.0.1:18782/api/auth/consume-guest-quota",
        "EXPENSE_AUDIT_BASE_URL": "https://llm.example/v1",
        "EXPENSE_AUDIT_API_KEY": "cloud-test-key",
        "EXPENSE_AUDIT_MODEL": "cloud-test-model",
    }
    with patch.dict(os.environ, env), patch("app.httpx.post", side_effect=consume):
        with tempfile.TemporaryDirectory(dir=DATA) as directory:
            with TestClient(create_app(Path(directory) / "guest.sqlite3", llm_transport=httpx.MockTransport(model))) as client:
                response = client.post("/api/claims/ingest", json={"case_id": "meal-pass", "mode": "cloud"},
                                       headers={"Idempotency-Key": "quota-guest", "X-Auth-Role": "guest",
                                                "X-Guest-Token-Id": "guest-1"})
                assert response.status_code == 202
                job = wait_for_job(client, "quota-guest")
                assert job["result"]["llm"]["quota_remaining"] == 3
                assert len(quota_calls) == 1 and quota_calls[0][1] == {"token_id": "guest-1", "source": "expense-audit"}
                assert quota_calls[0][2] == 5 and len(model_calls) == 1
                replay = client.post("/api/claims/ingest", json={"case_id": "meal-pass", "mode": "cloud"},
                                     headers={"Idempotency-Key": "quota-guest", "X-Auth-Role": "guest",
                                              "X-Guest-Token-Id": "guest-1"})
                assert replay.status_code == 202 and replay.json()["run_id"] == "quota-guest"
                wait_for_job(client, "quota-guest")
                assert len(quota_calls) == 1 and len(model_calls) == 1

        with tempfile.TemporaryDirectory(dir=DATA) as directory:
            with TestClient(create_app(Path(directory) / "exhausted.sqlite3", llm_transport=httpx.MockTransport(model))) as client:
                response = client.post("/api/claims/ingest", json={"case_id": "meal-pass", "mode": "cloud"},
                                       headers={"Idempotency-Key": "quota-exhausted", "X-Auth-Role": "guest",
                                                "X-Guest-Token-Id": "exhausted"})
                job = wait_for_job(client, response.json()["run_id"])
                assert job["result"]["llm"]["calls"] == 0
                assert job["result"]["llm"]["state"] == "offline_quota"
                assert job["result"]["stages"]["l3"]["note"] == "访客云端模型额度已用完，本次按规则模式完成初审。"
                assert len(quota_calls) == 2 and len(model_calls) == 1

        with tempfile.TemporaryDirectory(dir=DATA) as directory:
            with TestClient(create_app(Path(directory) / "quota-down.sqlite3", llm_transport=httpx.MockTransport(model))) as client:
                response = client.post("/api/claims/ingest", json={"case_id": "meal-pass", "mode": "cloud"},
                                       headers={"Idempotency-Key": "quota-down", "X-Auth-Role": "guest",
                                                "X-Guest-Token-Id": "service-down"})
                job = wait_for_job(client, response.json()["run_id"])
                assert job["result"]["stages"]["l3"]["note"] == "配额服务暂不可用，本次按规则模式完成初审。"
                assert len(quota_calls) == 3 and len(model_calls) == 1

        with tempfile.TemporaryDirectory(dir=DATA) as directory:
            with TestClient(create_app(Path(directory) / "blocked.sqlite3", llm_transport=httpx.MockTransport(model))) as client:
                response = client.post("/api/claims/ingest", json={"case_id": "meal-block", "mode": "cloud"},
                                       headers={"Idempotency-Key": "quota-block", "X-Auth-Role": "guest",
                                                "X-Guest-Token-Id": "guest-2"})
                job = wait_for_job(client, response.json()["run_id"])
                assert job["result"]["verdict"]["status"] == "BLOCK"
                assert job["result"]["stages"]["l3"]["skipped"]
                assert len(quota_calls) == 3 and len(model_calls) == 1

        with tempfile.TemporaryDirectory(dir=DATA) as directory:
            with TestClient(create_app(Path(directory) / "owner.sqlite3", llm_transport=httpx.MockTransport(model))) as client:
                response = client.post("/api/claims/ingest", json={"case_id": "meal-pass", "mode": "cloud"},
                                       headers={"Idempotency-Key": "quota-owner", "X-Auth-Role": "owner"})
                job = wait_for_job(client, response.json()["run_id"])
                assert job["result"]["llm"]["calls"] == 1
                assert len(quota_calls) == 3 and len(model_calls) == 2
    print("PASS  Guest quota, exhausted-quota fallback, L2 short-circuit, owner bypass and replay")

    env_without_cloud = {"EXPENSE_AUDIT_AUTH_QUOTA_URL": env["EXPENSE_AUDIT_AUTH_QUOTA_URL"]}
    unavailable_metrics = {"model": None, "state": "unavailable", "calls": 0, "seconds": 0,
                          "usage": None, "estimated_tokens_per_second": None,
                          "decode_tokens_per_second": None, "message": "未配置"}
    with patch.dict(os.environ, env_without_cloud, clear=True), patch("app.httpx.post", side_effect=consume), \
            patch.object(workbench.cloud_llm, "status", return_value={"configured": False, "model": None}), \
            patch.object(workbench.cloud_llm, "infer", return_value=([], unavailable_metrics)):
        with tempfile.TemporaryDirectory(dir=DATA) as directory:
            with TestClient(create_app(Path(directory) / "unconfigured.sqlite3", llm_transport=httpx.MockTransport(model))) as client:
                response = client.post("/api/claims/ingest", json={"case_id": "meal-pass", "mode": "cloud"},
                                       headers={"Idempotency-Key": "cloud-unconfigured", "X-Auth-Role": "guest",
                                                "X-Guest-Token-Id": "guest-3"})
                job = wait_for_job(client, response.json()["run_id"])
                assert job["result"]["llm"]["calls"] == 0 and job["result"]["llm"]["state"] == "unavailable"
                assert len(quota_calls) == 3


def main():
    entered, release = Event(), Event()
    calls = []

    def model(request):
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "loaded": True, "model": "qwen4-256k"})
        if request.url.path == "/status":
            return httpx.Response(200, json={"busy": False, "queued": 0})
        calls.append(request.url.path)
        entered.set()
        assert release.wait(5), "Model release timed out"
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps({"status": "PASS", "findings": []})}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}})

    def completed(client, key):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = client.get(f"/api/jobs/{key}").json()
            if job["state"] != "RUNNING":
                assert job["state"] == "DONE", job
                return job
            time.sleep(.02)
        raise AssertionError("Background task did not finish")

    env = {"AUDIT_LOCAL_LLM_BASE_URL": "http://127.0.0.1:18088", "AUDIT_LOCAL_LLM_API_KEY": "audit-secret"}
    DATA.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DATA) as directory, patch.dict(os.environ, env):
        with TestClient(create_app(Path(directory) / "jobs.sqlite3", llm_transport=httpx.MockTransport(model))) as client:
            with client.websocket_connect("/api/jobs/notifications") as socket:
                assert socket.receive_json() == {"state": "connected"}
                body = {"case_id": "meal-pass", "mode": "local"}
                try:
                    started = time.monotonic()
                    response = client.post("/api/claims/ingest", json=body, headers={"Idempotency-Key": "async-claim"})
                    assert response.status_code == 202 and time.monotonic() - started < 1
                    accepted = response.json()
                    assert accepted["state"] == "RUNNING" and len(accepted["stages"]) == 4
                    assert socket.receive_json() == {"run_id": "async-claim"}
                    assert entered.wait(2)
                    running = client.get("/api/jobs/async-claim").json()
                    assert [stage["status"] for stage in running["stages"]] == ["done", "done", "running", "pending"]
                    assert "qwen4-256k" in running["stages"][2]["note"]
                    assert running["elapsed_seconds"] >= 0
                    assert client.get("/api/jobs").json()["jobs"][0]["run_id"] == "async-claim"
                    duplicate = client.post("/api/claims/ingest", json=body, headers={"Idempotency-Key": "async-claim"})
                    assert duplicate.status_code == 202 and duplicate.json()["run_id"] == "async-claim"
                    assert client.post("/api/claims/ingest", json={"case_id": "meal-block"}, headers={"Idempotency-Key": "async-claim"}).status_code == 409
                    assert client.post("/api/ledger/reset", json={"confirm": "RESET_AUDIT_LEDGER"}).status_code == 409
                    blocked = client.post("/api/claims/ingest", json={"case_id": "meal-block", "mode": "local"}).json()
                    assert socket.receive_json()["run_id"] == blocked["run_id"]
                    block_job = completed(client, blocked["run_id"])
                    assert block_job["result"]["verdict"]["status"] == "BLOCK"
                    assert block_job["stages"][2]["status"] == "skipped"
                    assert len(calls) == 1
                finally:
                    release.set()
                done = completed(client, "async-claim")
                assert all(stage["status"] == "done" for stage in done["stages"])
                assert done["result"]["verdict"]["status"] == "PASS"
                assert done["claim_number"] == done["result"]["claim_number"]
                summaries = client.get("/api/jobs").json()["jobs"]
                assert all("result" not in summary for summary in summaries)
                assert next(summary for summary in summaries if summary["run_id"] == "async-claim")["status"] == "PASS"
                assert client.get("/api/runs/async-claim").json()["verdict"] == done["result"]["verdict"]
                replay = client.post("/api/claims/ingest", json=body, headers={"Idempotency-Key": "async-claim"})
                assert replay.status_code == 202 and replay.json()["state"] == "DONE" and len(calls) == 1
                assert client.get("/api/jobs/unknown").status_code == 404
                assert client.post("/api/claims/ingest", json={"case_id": "unknown"}).status_code == 422
                original_infer = workbench.local_llm.infer
                inference_attempts = 0
                def fail_once(*args, **kwargs):
                    nonlocal inference_attempts
                    inference_attempts += 1
                    if inference_attempts == 1:
                        raise RuntimeError("temporary failure")
                    return original_infer(*args, **kwargs)
                with patch("app.local_llm.infer", side_effect=fail_once):
                    failed = client.post("/api/claims/ingest", json=body, headers={"Idempotency-Key": "retry-same-key"})
                    assert failed.status_code == 202
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline and client.get("/api/jobs/retry-same-key").json()["state"] == "RUNNING":
                        time.sleep(.02)
                    assert client.get("/api/jobs/retry-same-key").json()["state"] == "FAILED"
                    retried = client.post("/api/claims/ingest", json=body, headers={"Idempotency-Key": "retry-same-key"})
                    assert retried.status_code == 202 and retried.json()["state"] == "RUNNING"
                    assert completed(client, "retry-same-key")["state"] == "DONE"
                assert client.post("/api/ledger/reset", json={"confirm": "RESET_AUDIT_LEDGER"}).status_code == 200
                assert client.get("/api/jobs").json() == {"jobs": []}
    print("PASS  Immediate 202, live L3 stages, notifications, concurrent navigation, idempotency, L2 skip and reset")
    verify_cloud_quota()


if __name__ == "__main__":
    main()
