"""FastAPI 预审、补件续审与人工复核服务。

主要接口：
- `GET /healthz`：服务健康检查与已加载制度条款数。
- `POST /claims/audit`：报销单初审，要求 `Idempotency-Key` 请求头。
- `POST /claims/{claim_id}/supplement`：补充酒店水单并按递增 `material_version` 续审。
- `GET /claims/{claim_id}`：查询当前版本裁决、历史版本记录与人工复核意见。
- `POST /claims/{claim_id}/human-review`：追加人工复核意见（`APPROVED` / `REJECTED`），不覆盖原裁决。
"""
from __future__ import annotations

import uuid
import json
import os
from functools import partial
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field, ValidationError

from .ledger import AuditConflictError, AuditInProgressError, AuditLedger
from .llm_client import ResilientLLMClient, create_optional_llm_client
from .policy import load_policy
from .schemas import AttachmentRef, ExpenseClaim

AuditFn = Callable[[dict[str, Any], AuditLedger, str], dict[str, Any]]

class HumanReviewRequest(BaseModel):
    reviewer: str = Field(..., min_length=1, description="复核人标识，如 finance_li")
    decision: str = Field(..., pattern="^(APPROVED|REJECTED)$")
    comment: str = Field(..., min_length=2, description="必填书面复核意见")
    material_version: int | None = Field(default=None, ge=1, strict=True)


class SupplementAttachment(AttachmentRef):
    kind: Literal["hotel_folio"] = "hotel_folio"
    line_id: str = Field(min_length=1)
    att_id: str = Field(min_length=1)
    file: str = Field(min_length=1)


class SupplementRequest(BaseModel):
    material_version: int = Field(ge=2, strict=True)
    attachments: list[SupplementAttachment] = Field(min_length=1)


def _default_pipeline_bridge(
    claim_payload: ExpenseClaim | dict[str, Any],
    ledger: AuditLedger,
    idempotency_key: str,
    *,
    llm_client: ResilientLLMClient | None = None,
    data_root: str | Path | None = None,
) -> dict[str, Any]:
    """调用业务流水线；HTTP 幂等状态由端点管理。"""
    from .pipeline import audit_claim
    from .schemas import ExpenseClaim

    try:
        claim_obj = claim_payload if isinstance(claim_payload, ExpenseClaim) else ExpenseClaim.model_validate(claim_payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors(include_context=False)) from None
    verdict = audit_claim(claim_obj, ledger=ledger, llm_client=llm_client, data_root=data_root)
    verdict.idempotency_key = idempotency_key
    return verdict.model_dump(mode="json")


def create_app(
    *,
    db_path: str | Path | None = None,
    ledger: AuditLedger | None = None,
    audit_fn: AuditFn | None = None,
    llm_client_factory: Callable[[], ResilientLLMClient | None] | None = None,
    data_root: str | Path | None = None,
) -> FastAPI:
    app = FastAPI(
        title="Expense Audit",
        version="0.9.0",
        description="企业差旅报销预审服务：硬规则拦截、软规则原文回查、补件续审与人工复核留痕",
    )
    if ledger is None and db_path is None:
        db_path = os.environ.get("EXPENSE_AUDIT_DB_PATH") or ":memory:"
    active_ledger = ledger or AuditLedger(db_path)
    active_audit_fn = audit_fn or partial(
        _default_pipeline_bridge,
        llm_client=(llm_client_factory or create_optional_llm_client)(),
        data_root=data_root,
    )
    app.state.ledger = active_ledger

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        book = load_policy()
        return {
            "status": "ok",
            "policy_clauses": len(book),
        }

    @app.post("/claims/audit")
    def audit_claim_endpoint(
        claim_payload: dict[str, Any],
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        x_trace_id: str | None = Header(default=None, alias="X-Trace-Id"),
    ) -> dict[str, Any]:
        if not idempotency_key or not idempotency_key.strip():
            raise HTTPException(status_code=400, detail="缺少必填请求头 Idempotency-Key")
        claim_id = str(claim_payload.get("claim_id") or "").strip()
        if not claim_id:
            raise HTTPException(status_code=422, detail="请求体缺少 claim_id")

        trace_id = (x_trace_id or f"tr-{uuid.uuid4().hex[:12]}").strip()
        response.headers["X-Trace-Id"] = trace_id

        return run_audit(claim_payload, response, idempotency_key.strip(), trace_id, 1)

    def run_audit(
        claim_payload: dict[str, Any], response: Response,
        idempotency_key: str, trace_id: str, material_version: int,
    ) -> dict[str, Any]:
        audit_input: ExpenseClaim | dict[str, Any] = claim_payload
        if audit_fn is None:
            try:
                audit_input = ExpenseClaim.model_validate(claim_payload)
                claim_payload = audit_input.model_dump(mode="json")
            except ValidationError as exc:
                raise HTTPException(status_code=422, detail=exc.errors(include_context=False)) from None
        claim_id = str(claim_payload["claim_id"])
        response.headers["X-Trace-Id"] = trace_id

        try:
            state = active_ledger.acquire_or_replay(
                idempotency_key.strip(),
                claim_id,
                trace_id=trace_id,
                claim_payload=claim_payload,
                material_version=material_version,
            )
        except (AuditInProgressError, AuditConflictError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

        idempotency_key = state.idempotency_key

        if state.state == "DONE" and state.verdict is not None:
            response.headers["X-Idempotent-Replay"] = "true"
            response.headers["X-Trace-Id"] = state.trace_id
            return {
                "trace_id": state.trace_id,
                "idempotent_replay": True,
                "verdict": state.verdict,
            }

        response.headers["X-Idempotent-Replay"] = "false"
        try:
            verdict_dict = active_audit_fn(audit_input, active_ledger, idempotency_key.strip())
            verdict_dict["material_version"] = material_version
            active_ledger.mark_done(idempotency_key.strip(), verdict_dict)
            return {
                "trace_id": trace_id,
                "idempotent_replay": False,
                "verdict": verdict_dict,
            }
        except HTTPException as http_exc:
            active_ledger.mark_failed(idempotency_key.strip(), f"HTTP {http_exc.status_code}: {http_exc.detail}")
            raise
        except Exception as exc:
            active_ledger.mark_failed(idempotency_key.strip(), str(exc))
            raise HTTPException(status_code=500, detail=f"预审流水线异常: {exc}") from None

    @app.post("/claims/{claim_id}/supplement")
    def supplement_claim(
        claim_id: str, body: SupplementRequest, response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        x_trace_id: str | None = Header(default=None, alias="X-Trace-Id"),
    ) -> dict[str, Any]:
        if active_ledger.get_claim_record(claim_id) is None:
            raise HTTPException(status_code=404, detail="报销单不存在")
        try:
            payload = active_ledger.get_material_payload(claim_id, body.material_version - 1)
        except KeyError:
            raise HTTPException(status_code=409, detail="补件必须紧接已有材料版本") from None
        hotel_lines = {line["line_id"] for line in payload.get("expense_lines", []) if line["category"] == "hotel"}
        attachments = {att["att_id"]: att for att in payload.get("attachments", [])}
        if len({att.att_id for att in body.attachments}) != len(body.attachments):
            raise HTTPException(status_code=422, detail="补件附件编号重复")
        for att in body.attachments:
            if att.line_id not in hotel_lines:
                raise HTTPException(status_code=422, detail="酒店水单必须关联已有住宿费用行")
            if att.att_id in attachments and attachments[att.att_id]["kind"] != "hotel_folio":
                raise HTTPException(status_code=422, detail="补件不得覆盖原始发票")
            attachments[att.att_id] = att.model_dump(mode="json")
        payload["attachments"] = list(attachments.values())
        key = (idempotency_key or "").strip() or json.dumps(["supplement", claim_id, body.material_version])
        trace_id = (x_trace_id or f"tr-{uuid.uuid4().hex[:12]}").strip()
        return run_audit(payload, response, key, trace_id, body.material_version)

    @app.get("/claims/{claim_id}")
    def get_claim_endpoint(claim_id: str) -> dict[str, Any]:
        record = active_ledger.get_claim_record(claim_id)
        if record is None:
            raise HTTPException(status_code=404, detail=f"未找到报销单 {claim_id!r}")
        return record

    @app.post("/claims/{claim_id}/human-review")
    def submit_human_review(claim_id: str, body: HumanReviewRequest) -> dict[str, Any]:
        try:
            return active_ledger.add_human_review(
                claim_id,
                reviewer=body.reviewer,
                decision=body.decision,
                comment=body.comment,
                expected_material_version=body.material_version,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except AuditConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    return app


app = create_app()
