r"""Travel expense pre-audit workbench.

Run: .\.venv\Scripts\python.exe -X utf8 -B web_ui\app.py --port 8790
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
import httpx
from contextlib import contextmanager
from collections import deque
from copy import deepcopy
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Callable, Literal
from threading import Lock, Thread
from uuid import uuid4
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = HERE / "data"
EXPERIMENT = ROOT / "experiments" / "architecture-20261117"
sys.path.insert(0, str(ROOT / "src"))

from fastapi import FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from expense_audit.extractors.einvoice_xml import parse_einvoice_xml
from expense_audit.extractors.receipt_ocr import extract_receipt_image
from expense_audit.ledger import AuditConflictError, AuditInProgressError, AuditLedger
from expense_audit.policy import load_policy
from expense_audit.rag_soft.policy_rag import CandidateSoftFinding, PolicyBM25Index
from expense_audit.rag_soft.verifier import verify_soft_candidates
from expense_audit.rules.hard_rules import evaluate_hard_rules
from expense_audit.schemas import AttachmentRef, AuditStatus, AuditVerdict, ExpenseClaim, RuleFinding
import cloud_llm
import local_llm
from claims_catalog import CLAIMS
from reports import dashboard, report_path

MODE = "离线规则模式：核心规则、检索与引用核验实时执行；软规则候选由本地规则生成，模型调用 0 次。"
CASE_IDS = ["meal-pass", "total-block", "meal-block", "purpose-warn", "late-warn", "hotel-review"]
CASE_NAMES = {
    "meal-pass": "林远 · 南京接口联调伙食补助", "meal-block": "陈默 · 深圳接口压测伙食补助",
    "total-block": "周叙 · 苏州版本升级伙食补助", "purpose-warn": "陆嘉明 · 杭州差旅伙食补助",
    "late-warn": "许清 · 北京交付复盘伙食补助", "hotel-review": "沈知行 · 杭州差旅住宿费",
}
RULE_NAMES = ["票据完整性", "总额与明细勾稽", "重复票据检查", "开票日期窗口",
              "住宿城市限额", "伙食与交通包干", "公司抬头与税号", "禁报品类", "报销时限与跨年窗口"]
HISTORICAL_QUERIES = ["公务目的 出差审批", "报销时限 跨自然年 30 天", "伙食补助费 包干标准",
                      "住宿 水单 结账单", "金额合计 报销凭证"]
MoneyText = Annotated[str, StringConstraints(pattern=r"^(0|[1-9][0-9]{0,7})(\.[0-9]{1,2})?$")]
Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
RunKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,100}$")]


def read_json(name: str):
    return json.loads((EXPERIMENT / name).read_text(encoding="utf-8"))


class Overrides(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: MoneyText | None = None
    claimed_total: MoneyText | None = None
    days: int | None = Field(default=None, ge=1, le=31, strict=True)
    company_name: Nonempty | None = None
    tax_id: Nonempty | None = None
    purpose: str | None = Field(default=None, max_length=1000)
    submitted_at: date | None = None


class AuditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: Literal["meal-pass", "meal-block", "total-block", "purpose-warn", "late-warn", "hotel-review"]
    overrides: Overrides = Field(default_factory=Overrides)
    fault: Literal["fake-quote"] | None = None
    mode: Literal["offline", "local", "cloud"] = "offline"


class ResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: Literal["RESET_AUDIT_LEDGER"]


class SupplementRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["offline", "local", "cloud"] = "offline"


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reviewer: Nonempty = "财务初审-李敏"
    decision: Literal["APPROVED", "REJECTED"]
    comment: Nonempty


@contextmanager
def database(db_path: Path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


@contextmanager
def ledger_connection(db_path: Path):
    ledger = AuditLedger(db_path)
    try:
        yield ledger
    finally:
        ledger.close()


def make_claim(body: AuditRequest, claim_id: str) -> ExpenseClaim:
    raw = deepcopy(CLAIMS[body.case_id]["claim"])
    raw["claim_id"] = claim_id
    values = body.overrides.model_dump(exclude_none=True, mode="json")
    line = raw["expense_lines"][0]
    if "amount" in values:
        line["amount"] = values["amount"]
    if "claimed_total" in values:
        raw["claimed_total"] = values["claimed_total"]
    if "days" in values:
        days = values["days"]
        start = date.fromisoformat(raw["trip"]["start_date"])
        raw["trip"]["end_date"] = (start + timedelta(days=days - 1)).isoformat()
        if line["category"] == "hotel":
            line["nights"] = max(days - 1, 1)
        else:
            line["days"] = days
    for field, target in [("company_name", "name"), ("tax_id", "tax_id")]:
        if field in values:
            raw["company"][target] = values[field]
    if "purpose" in values:
        raw["trip"]["purpose"] = values["purpose"]
    if "submitted_at" in values:
        raw["submitted_at"] = values["submitted_at"]
    return ExpenseClaim.model_validate(raw)


def xml_document(raw_xml: str):
    # The existing parser accepts a file path. Its temporary input stays in web_ui.
    with tempfile.NamedTemporaryFile(dir=DATA, suffix=".xml", delete=False) as handle:
        path = Path(handle.name)
        handle.write(raw_xml.encode("utf-8"))
    try:
        return parse_einvoice_xml(path)
    finally:
        path.unlink()


class StatementReplay:
    """Injected offline field mapping, never a network LLM client."""

    def chat_completions(self, messages, **kwargs):
        result = {"merchant": "杭州西溪亚朵酒店管理有限公司", "issue_date": "2026-11-10",
                  "total_amount": "800.00", "invoice_number": None}
        return {"choices": [{"message": {"content": json.dumps(result, ensure_ascii=False)}}]}


def statement_document():
    boxes = [
        {"text": "杭州西溪亚朵酒店管理有限公司", "bbox": [30, 30, 660, 70], "confidence": 0.99},
        {"text": "结账日期：2026-11-10", "bbox": [30, 195, 420, 225], "confidence": 0.99},
        {"text": "实付金额：¥800.00", "bbox": [30, 290, 420, 330], "confidence": 0.99},
    ]
    doc = extract_receipt_image(HERE / "static" / "statement.svg",
                                llm_client=StatementReplay(), ocr_runner=lambda _: boxes)
    return doc, {
        "source_kind": "receipt_ocr", "source": "酒店结账水单 · 本地 OCR 字段核对",
        "raw_text": "\n".join(box["text"] for box in boxes),
        "fields": {"merchant": "杭州西溪亚朵酒店管理有限公司", "buyer_name": "杭州云栖智能科技有限公司",
                   "total_amount": str(doc.total_amount), "issue_date": str(doc.issue_date)},
        "confidence": doc.confidence, "simulation": True,
        "anchors": [{"field": field, "path": "OCR 文本框", "text": anchor.matched_text,
                     "matched": bool(anchor.matched_text), "bbox": anchor.bbox}
                    for field, anchor in doc.field_grounding.items()],
    }


def extract_documents(claim: ExpenseClaim, *, raw_xml: str | None, supplemented: bool):
    documents, views = {}, []
    if raw_xml is not None:
        doc = xml_document(raw_xml)
        documents["A1"] = doc
        anchors = []
        fields = {"invoice_number": doc.invoice_number, "invoice_type": doc.invoice_type,
                  "issue_date": str(doc.issue_date), "buyer_name": doc.buyer_name, "buyer_tax_id": doc.buyer_tax_id,
                  "seller_name": doc.seller_name, "seller_tax_id": doc.seller_tax_id,
                  "items": "、".join(item.name for item in doc.items), "amount_without_tax": str(doc.amount_without_tax),
                  "tax_amount": str(doc.tax_amount), "total_amount": str(doc.total_amount), "total_in_words": doc.total_in_words}
        for field, node in [("invoice_number", "Header/InvoiceNumber"), ("invoice_type", "Header/InvoiceType"),
                            ("issue_date", "Header/IssueDate"), ("buyer_name", "Buyer/Name"),
                            ("buyer_tax_id", "Buyer/TaxID"), ("seller_name", "Seller/Name"),
                            ("seller_tax_id", "Seller/TaxID"), ("items", "Items/Item/Name"),
                            ("amount_without_tax", "Totals/AmountWithoutTax"), ("tax_amount", "Totals/TaxAmount"),
                            ("total_amount", "Totals/TotalAmountWithTax"), ("total_in_words", "Totals/TotalAmountWithTaxInWords")]:
            tag = node.split("/")[-1]
            text = f"<{tag}>{fields[field]}</{tag}>"
            anchors.append({"field": field, "path": f"EInvoice/{node}", "text": text,
                            "matched": text in raw_xml})
        views.append({"source_kind": "einvoice_xml", "source": "住宿费电子发票",
                      "raw_text": raw_xml, "fields": fields, "anchors": anchors, "confidence": doc.confidence})
    else:
        values = claim.model_dump(mode="json")
        views.append({"source_kind": "claim_json", "source": "报销申请字段 · 伙食包干无需发票",
                      "raw_text": json.dumps(values, ensure_ascii=False, indent=2),
                      "fields": {"amount": str(claim.expense_lines[0].amount),
                                 "claimed_total": str(claim.claimed_total)},
                      "anchors": [{"field": "claimed_total", "path": "$.claimed_total",
                                   "text": str(claim.claimed_total), "matched": True},
                                  {"field": "purpose", "path": "$.trip.purpose",
                                   "text": claim.trip.purpose, "matched": True}], "confidence": 1.0})
    if supplemented:
        _, view = statement_document()
        views.append(view)
    return documents, {"documents": views, "note": "发票字段与 XML 原文核对；水单字段与本地 OCR 文本核对。"}


def local_candidates(claim: ExpenseClaim, supplemented: bool, fault: str | None, book, hard_findings=()):
    """Generate offline rule candidates for the six benchmark scenarios."""
    candidates = []
    if claim.trip.purpose.strip() in ("", "办事", "出差", "公事", "开会"):
        candidates.append(CandidateSoftFinding("S2", "WARN", "531-04",
                          "严禁无实质内容、无明确公务目的的差旅活动", "公务事由过于笼统，请补充具体事项与交付目标。"))
    end, submitted = claim.trip.end_date, claim.submitted_at
    exempt = end.month == 12 and submitted.year == end.year + 1 and submitted <= date(submitted.year, 1, 15)
    elapsed = (submitted - end).days
    if not any(f.rule_id == "R9" for f in hard_findings) and (elapsed > 30 or submitted.year > end.year) and not exempt:
        candidates.append(CandidateSoftFinding("S4", "WARN", "ENT-01", book.get("ENT-01").body,
                          f"行程结束 {end}，提交 {submitted}，间隔 {elapsed} 天；需审批逾期或跨年补报。"))
    if any(line.category.value == "hotel" for line in claim.expense_lines) and not supplemented:
        candidates.append(CandidateSoftFinding("S5", "HUMAN_REVIEW", "ENT-06", book.get("ENT-06").body,
                          "住宿发票已提供，酒店水单缺失，转人工补件。"))
    if fault == "fake-quote":
        candidates.append(CandidateSoftFinding("S2", "WARN", "ENT-01",
                          "所有出差报销都必须额外扣除百分之二十管理费。", "故障注入：伪造制度引文。"))
    return candidates


def hard_rule_view(claim, documents, findings, book):
    line = claim.expense_lines[0]
    days = (claim.trip.end_date - claim.trip.start_date).days + 1
    meal_cap = Decimal("120.00") if claim.trip.destination_city in ("拉萨", "西宁", "乌鲁木齐") else Decimal("100.00")
    total = sum((item.amount for item in claim.expense_lines), Decimal("0.00"))
    details = {
        "R1": "核对价税、明细、正数金额及票号年份；模板未提供税务签名。",
        "R2": f"申报总额 {claim.claimed_total}；明细合计 {total}。现有规则允许少报。",
        "R3": "按发票号码与原件核查重复报销；同一单据补件续审不计为重复报销。",
        "R4": f"允许开票窗口：{claim.trip.start_date - timedelta(days=1)} 至 {claim.trip.end_date + timedelta(days=1)}。",
        "R5": f"杭州普通员工住宿限额；本次 {line.nights or 0} 晚。",
        "R6": f"{claim.trip.destination_city}自然日历天数 {days} 天，伙食标准 {meal_cap} 元/天，上限 {meal_cap * days} 元。",
        "R7": f"申报主体：{claim.company.name} / {claim.company.tax_id}。",
        "R8": "核对票据品项是否属于禁止报销的费用。",
        "R9": f"行程结束 {claim.trip.end_date}，提交 {claim.submitted_at}；核对 30 天时限与跨年窗口，12 月行程次年 1 月 15 日前提交豁免。",
    }
    rules = []
    for number, name in enumerate(RULE_NAMES, 1):
        rid = f"R{number}"
        hits = [f.model_dump(mode="json") for f in findings if f.rule_id == rid]
        for hit in hits:
            hit["policy_body"] = book.get(hit["policy_clause_id"]).body
        applicable = bool(documents) if rid in ("R1", "R3", "R4", "R7", "R8") else True
        if rid == "R5":
            applicable = line.category.value == "hotel"
        if rid == "R6":
            applicable = line.category.value in ("meal_allowance", "local_transport")
        status = max((hit["severity"] for hit in hits), key=("PASS", "WARN", "HUMAN_REVIEW", "BLOCK").index) if hits else "PASS" if applicable else "NA"
        rules.append({"id": rid, "name": name, "status": status,
                      "detail": "；".join(hit["message"] for hit in hits) if hits else details[rid], "findings": hits})
    calculations = [{"label": "总额勾稽", "expression": f"{claim.claimed_total} - {total}",
                     "result": str(claim.claimed_total - total)}]
    if line.category.value == "meal_allowance":
        cap = meal_cap * days
        calculations += [{"label": "伙食包干上限", "expression": f"{meal_cap} × {days}", "result": str(cap)},
                         {"label": "申报超额", "expression": f"{line.amount} - {cap}", "result": str(line.amount - cap)}]
    if documents:
        doc = documents["A1"]
        calculations.append({"label": "价税合计", "expression": f"{doc.amount_without_tax} + {doc.tax_amount}",
                             "result": str(doc.amount_without_tax + doc.tax_amount)})
    return {"rules": rules, "calculations": calculations,
            "short_circuited": any(f.severity == AuditStatus.BLOCK for f in findings)}


def create_app(db_path: str | Path | None = None, *, llm_transport=None, rate_limit: int | None = None) -> FastAPI:
    active_db = Path(db_path or os.environ.get("EXPENSE_AUDIT_UI_DB_PATH") or DATA / "audit_ledger.sqlite3").resolve()
    active_db.parent.mkdir(parents=True, exist_ok=True)
    with ledger_connection(active_db):
        pass
    with database(active_db) as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS ui_runs (
            run_id TEXT PRIMARY KEY, claim_id TEXT NOT NULL, case_id TEXT NOT NULL,
            request_json TEXT NOT NULL, result_json TEXT NOT NULL,
            parent_run_id TEXT, created_at TEXT NOT NULL
        )""")
    app = FastAPI(title="差旅报销预审工作台", version="1.0", docs_url="/api/docs", redoc_url=None)
    app.state.db_path = active_db
    app.state.llm_transport = llm_transport
    limit = rate_limit if rate_limit is not None else int(os.environ.get("AUDIT_RATE_LIMIT_PER_MINUTE", "180"))
    if limit < 1:
        raise ValueError("AUDIT_RATE_LIMIT_PER_MINUTE 必须大于 0")
    requests_by_ip = {}
    access_lock = Lock()
    active_jobs: dict[str, dict] = {}
    jobs_lock = Lock()
    job_subscribers = {}
    active_writes = 0
    resetting = False

    @app.middleware("http")
    async def guard(request: Request, call_next):
        nonlocal active_writes, resetting
        mutating = request.method not in ("GET", "HEAD", "OPTIONS")
        reset_request = request.url.path.endswith("/api/ledger/reset") and mutating
        if mutating:
            origin = request.headers.get("origin")
            if (origin and (urlsplit(origin).scheme not in ("http", "https") or urlsplit(origin).netloc != request.url.netloc)) or request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse(status_code=403, content={"detail": "仅接受当前工作台页面的同源操作"})
        now = time.monotonic()
        ip = request.client.host if request.client else "unknown"
        with access_lock:
            expired = [key for key, times in requests_by_ip.items() if times[-1] <= now - 60]
            for key in expired:
                del requests_by_ip[key]
            if ip not in requests_by_ip and len(requests_by_ip) >= 4096:
                return JSONResponse(status_code=429, content={"detail": "当前请求过多，请稍后重试"}, headers={"Retry-After": "60"})
            times = requests_by_ip.setdefault(ip, deque())
            while times and times[0] <= now - 60:
                times.popleft()
            if len(times) >= limit:
                return JSONResponse(status_code=429, content={"detail": "请求频率过高，请稍后重试"}, headers={"Retry-After": "60"})
            times.append(now)
            if mutating:
                if resetting or (reset_request and active_writes):
                    return JSONResponse(status_code=409, content={"detail": "有操作正在执行，请完成后再重置"})
                active_writes += 1
                resetting = reset_request
        try:
            response = await call_next(request)
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Cache-Control"] = "no-store"
            return response
        finally:
            if mutating:
                with access_lock:
                    active_writes -= 1
                    if reset_request:
                        resetting = False
    book = load_policy()
    index = PolicyBM25Index(book)

    @app.exception_handler(AuditInProgressError)
    async def in_progress(_, exc):
        return JSONResponse(status_code=409, content={"detail": str(exc), "state": "RUNNING"})

    @app.exception_handler(AuditConflictError)
    async def conflicting_input(_, exc):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    def run_row(run_id):
        with database(active_db) as conn:
            row = conn.execute("SELECT * FROM ui_runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "未找到该预审记录")
        return row

    def ledger_view(result):
        with ledger_connection(active_db) as ledger:
            record = ledger.get_claim_record(result["claim_id"])
        # Core get_claim_record selects the latest version. Display this run's AI verdict explicitly.
        version = result["verdict"].get("material_version", 1)
        record["is_latest"] = record["idempotency_key"] == result["run_id"]
        record["latest_run_id"] = record["idempotency_key"]
        record["human_reviews"] = [review for review in record["human_reviews"] if review.get("material_version", 1) == version]
        record["human_resolution"] = record["human_reviews"][-1]["decision"] if record["human_reviews"] else None
        record.update(ai_verdict=result["verdict"], idempotency_key=result["run_id"],
                      state=result["stages"]["l4"]["state"], material_version=version)
        with database(active_db) as conn:
            rows = conn.execute("SELECT run_id, created_at, result_json FROM ui_runs WHERE parent_run_id = ? ORDER BY created_at", (result["run_id"],)).fetchall()
        record["supplements"] = [{"child_run_id": row["run_id"], "created_at": row["created_at"],
                                  "label": "补充酒店水单", "status": json.loads(row["result_json"])["verdict"]["status"]}
                                 for row in rows]
        return record

    def response_for(run_id, replayed=False):
        result = json.loads(run_row(run_id)["result_json"])
        result["replayed"] = replayed
        result["ledger"] = ledger_view(result)
        return result

    def execute(body: AuditRequest, key: str, *, parent=None, maintenance=False,
                on_stage: Callable[[str, str], None] | None = None, claim_number=None,
                auth_role: str | None = None, guest_token_id: str | None = None):
        def stage(event, note):
            if on_stage is not None:
                on_stage(event, note)

        started = time.perf_counter()
        claim_id = parent["claim_id"] if parent else f"CLAIM-{key}"
        request_json = body.model_dump_json()
        with database(active_db) as conn:
            existing = conn.execute("SELECT request_json, claim_id FROM ui_runs WHERE run_id = ?", (key,)).fetchone()
        if existing and AuditRequest.model_validate_json(existing["request_json"]) != body:
            raise HTTPException(409, "同一 Idempotency-Key 的输入已变化，请使用新的执行键")
        if existing:
            claim_id = existing["claim_id"]
        claim = make_claim(body, claim_id)
        version = parent["verdict"].get("material_version", 1) + 1 if parent else 1
        if parent:
            claim.attachments.append(AttachmentRef(att_id="FOLIO", kind="hotel_folio",
                                                   file="web_ui/static/statement.svg", line_id="L1"))
        with ledger_connection(active_db) as ledger:
            state = ledger.acquire_or_replay(key, claim_id, **(
                {} if existing else {"claim_payload": claim.model_dump(mode="json"), "material_version": version}))
            if state.state == "DONE":
                return response_for(state.idempotency_key, replayed=True)
            try:
                stage("l1:running", "正在解析票据与附件…")
                raw_xml = None
                if body.case_id == "hotel-review":
                    if parent:
                        raw_xml = parent["stages"]["l1"]["documents"][0]["raw_text"]
                    else:
                        raw_xml = (HERE / "hotel.xml").read_text(encoding="utf-8")
                        invoice = "26" + str(uuid4().int % 10**18).zfill(18)
                        raw_xml = raw_xml.replace("26111100000000000001", invoice)
                documents, l1 = extract_documents(claim, raw_xml=raw_xml, supplemented=parent is not None)
                stage("l1:done", "票据与附件解析完成")
                stage("l2:running", "正在执行 9 项规则校验…")
                hard = evaluate_hard_rules(claim, documents, ledger=ledger, policy_book=book)
                l2 = hard_rule_view(claim, documents, hard, book)
                stage("l2:done", "已发现硬规则违规" if l2["short_circuited"] else "9 项规则校验完成")
                candidates, queries, soft = [], [], []
                llm = {"model": local_llm.MODEL if body.mode == "local" else
                                cloud_llm.status()["model"] if body.mode == "cloud" else None,
                       "state": "skipped_hard_block" if l2["short_circuited"] else "offline",
                       "calls": 0, "seconds": 0, "usage": None, "estimated_tokens_per_second": None,
                       "decode_tokens_per_second": None, "message": ""}
                note = "硬规则 BLOCK，跳过软规则。"
                quota_fallback = False
                if l2["short_circuited"]:
                    stage("l3:skipped", "硬规则已拦截，条款复核已跳过")
                if not l2["short_circuited"]:
                    stage("l3:running", f"正在调用 {llm['model']} 核验制度条款…" if body.mode in ("local", "cloud")
                          else "规则模式：正在核验制度条款与引用原文…")
                    # Reproduce the recorded retrieval recipe; do not silently add missing ENT-08.
                    queries = [{"query": q, "hits": index.search(q, top_k=3)} for q in HISTORICAL_QUERIES]
                    if body.mode in ("local", "cloud"):
                        policies = {hit["clause_id"]: hit for query in queries for hit in query["hits"]}
                        # Fixed business requirements are explicit evidence, separate from BM25 hits.
                        for cid in ("531-04", "ENT-01", "ENT-06", "ENT-08"):
                            policies.setdefault(cid, {"clause_id": cid, "body": book.get(cid).body})
                        adapter = cloud_llm if body.mode == "cloud" else local_llm
                        cloud_configured = cloud_llm.status()["configured"] if body.mode == "cloud" else True
                        if body.mode == "cloud" and cloud_configured and os.environ.get("EXPENSE_AUDIT_AUTH_QUOTA_URL") and auth_role != "owner":
                            quota_url = os.environ["EXPENSE_AUDIT_AUTH_QUOTA_URL"]
                            try:
                                if not guest_token_id:
                                    raise ValueError("Missing guest token")
                                quota_response = httpx.post(
                                    quota_url, json={"token_id": guest_token_id, "source": "expense-audit"}, timeout=5)
                                if quota_response.status_code == 429:
                                    quota_fallback = True
                                    note = "访客云端模型额度已用完，本次按规则模式完成初审。"
                                elif quota_response.status_code != 200:
                                    quota_fallback = True
                                    note = "配额服务暂不可用，本次按规则模式完成初审。"
                                else:
                                    quota = quota_response.json()
                                    if not isinstance(quota, dict):
                                        raise ValueError("Invalid guest quota response")
                            except Exception:
                                quota_fallback = True
                                note = "配额服务暂不可用，本次按规则模式完成初审。"
                            if quota_fallback:
                                candidates = local_candidates(claim, parent is not None, body.fault, book, hard)
                                llm.update(state="offline_quota", calls=0, seconds=0, usage=None, message=note)
                            else:
                                candidates, llm = adapter.infer(claim, documents, list(policies.values()), parent is not None,
                                                               app.state.llm_transport)
                                quota_remaining = quota.get("remaining")
                                if type(quota_remaining) is int and quota_remaining >= 0:
                                    llm["quota_remaining"] = quota_remaining
                        else:
                            candidates, llm = adapter.infer(claim, documents, list(policies.values()), parent is not None,
                                                           app.state.llm_transport)
                        if not quota_fallback:
                            note = llm["message"]
                        if llm["state"] != "completed" and not quota_fallback:
                            soft.append(RuleFinding(rule_id="L3_CLOUD_UNAVAILABLE" if body.mode == "cloud" else "L3_LOCAL_UNAVAILABLE", layer="L3_VERIFIER",
                                                    severity=AuditStatus.HUMAN_REVIEW, policy_clause_id="531-25",
                                                    policy_quote="财务部门应当严格按规定审核差旅费开支", message=note))
                        if body.fault:
                            candidates.append(CandidateSoftFinding("S2", "WARN", "ENT-01",
                                "所有出差报销都必须额外扣除百分之二十管理费。", "故障注入：在模型输出后追加伪造引用。"))
                    else:
                        candidates = local_candidates(claim, parent is not None, body.fault, book, hard)
                        note = "已按公务事由、报销时限与附件要求复核，并逐字核对引用的制度原文。"
                    soft.extend(verify_soft_candidates(candidates, book))
                candidate_views = []
                for candidate in candidates:
                    cid = candidate.policy_clause_id.lstrip("§").strip()
                    quote_valid = book.quote_ok(cid, candidate.policy_quote)
                    severity_valid = candidate.severity in ("WARN", "HUMAN_REVIEW")
                    candidate_views.append({**asdict(candidate), "quote_valid": quote_valid,
                                            "severity_valid": severity_valid, "accepted": quote_valid and severity_valid,
                                            "policy_body": book.get(cid).body if book.has(cid) else ""})
                findings = hard + soft
                if not l2["short_circuited"]:
                    stage("l3:done", note)
                stage("l4:running", "正在生成预审结论并写入台账…")
                priority = {"PASS": 0, "WARN": 1, "HUMAN_REVIEW": 2, "BLOCK": 3}
                status = max(["PASS"] + [f.severity.value for f in findings], key=priority.get)
                missing_folio = body.case_id == "hotel-review" and parent is None
                verdict = AuditVerdict(
                    claim_id=claim_id, status=status, findings=findings, idempotency_key=key,
                    material_version=version,
                    pending_materials=[{"line_id": "L1", "kind": "hotel_folio", "description": "酒店水单（结账单）"}] if missing_folio else [],
                    workflow_status="PENDING_SUPPLEMENT" if missing_folio else "REVIEWED",
                    soft_rules_status="skipped_hard_block" if l2["short_circuited"] else
                                      "offline_rules" if body.mode == "offline" or quota_fallback else
                                      "completed" if llm["state"] == "completed" else "degraded",
                )
                for doc in documents.values():
                    # A supplement is a new run of the same claim, not a newly reimbursed invoice.
                    if not parent:
                        ledger.register_invoice(claim_id, invoice_number=doc.invoice_number, file_sha256=doc.file_sha256)
                result = {
                    "run_id": key, "claim_id": claim_id, "case_id": body.case_id,
                    "case_name": CASE_NAMES[body.case_id], "claim_number": claim_number or CLAIMS[body.case_id]["number"],
                    "maintenance": maintenance or body.fault is not None,
                    "parent_run_id": parent["run_id"] if parent else None, "claim": claim.model_dump(mode="json"),
                    "verdict": verdict.model_dump(mode="json"), "mode": MODE if body.mode == "offline" else
                              cloud_llm.LIVE_MODE if body.mode == "cloud" else local_llm.LIVE_MODE,
                    "execution_mode": body.mode, "llm": llm, "replayed": False,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                    "stages": {"l1": l1, "l2": l2,
                               "l3": {"skipped": l2["short_circuited"], "queries": queries, "candidates": candidate_views,
                                      "findings": [f.model_dump(mode="json") for f in soft],
                                      "note": note, "required_policy_ids": ["531-04", "ENT-01", "ENT-06", "ENT-08"] if body.mode in ("local", "cloud") else []},
                               "l4": {"state": "DONE", "transitions": ["INIT", "RUNNING", "DONE"], "idempotency_key": key}},
                }
                now = datetime.now(timezone.utc).isoformat()
                with database(active_db) as conn:
                    conn.execute("INSERT INTO ui_runs VALUES (?, ?, ?, ?, ?, ?, ?) "
                                 "ON CONFLICT(run_id) DO UPDATE SET result_json = excluded.result_json",
                                 (key, claim_id, body.case_id, request_json, json.dumps(result, ensure_ascii=False),
                                  result["parent_run_id"], now))
                ledger.mark_done(key, verdict.model_dump(mode="json"))
                stage("l4:done", "预审结论已生成并入账")
            except Exception as exc:
                ledger.mark_failed(key, str(exc))
                raise
        return response_for(key)

    @app.get("/")
    def home():
        return FileResponse(HERE / "static" / "index.html")

    @app.get("/static/{name}")
    def static_file(name: Literal["index.html", "statement.svg", "upgrade.js", "upgrade.css"]):
        return FileResponse(HERE / "static" / name)

    @app.get("/api/health")
    def health():
        return {"ok": True, "mode": MODE, "ledger": active_db.name, "model_calls": 0}

    @app.get("/api/local-llm/status")
    def local_status():
        return local_llm.status(app.state.llm_transport)

    @app.get("/api/cloud-llm/status")
    def cloud_status():
        return cloud_llm.status()

    @app.get("/api/auth/context")
    def auth_context(x_auth_role: Annotated[str | None, Header()] = None):
        configured = bool(os.environ.get("EXPENSE_AUDIT_AUTH_QUOTA_URL"))
        role = (x_auth_role or "guest").lower() if configured else "owner"
        return {"auth_role": "owner" if role == "owner" else "guest"}

    @app.get("/api/reports")
    def reports():
        return dashboard()

    @app.get("/api/reports/source/{name}")
    def report_source(name: Literal["gates_main.json", "offline_eval_summary.md", "qwen-benchmark.md"]):
        return FileResponse(report_path(name), media_type="application/json" if name.endswith(".json") else "text/plain; charset=utf-8")

    @app.post("/api/ledger/reset")
    def reset_ledger(body: ResetRequest, x_auth_role: Annotated[str | None, Header()] = None):
        if os.environ.get("EXPENSE_AUDIT_AUTH_QUOTA_URL") and (x_auth_role or "guest").lower() != "owner":
            raise HTTPException(403, "仅管理员可重置预审台账")
        with database(active_db) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for table in ("human_reviews", "seen_invoices", "ui_runs", "audit_runs"):
                conn.execute(f"DELETE FROM {table}")
        with jobs_lock:
            active_jobs.clear()
        return {"ok": True, "message": "预审台账已重置", "runs": 0}

    @app.get("/api/cases")
    def cases():
        items = []
        for case_id in CASE_IDS:
            fixture = CLAIMS[case_id]
            claim = ExpenseClaim.model_validate(fixture["claim"])
            items.append({"id": case_id, "name": CASE_NAMES[case_id], "description": claim.trip.purpose,
                          "number": fixture["number"], "employee": claim.employee.model_dump(mode="json"),
                          "trip": claim.trip.model_dump(mode="json"),
                          "expected_status": fixture["expected_status"], "category": claim.expense_lines[0].category.value,
                          "defaults": {"amount": str(claim.expense_lines[0].amount), "claimed_total": str(claim.claimed_total),
                                       "days": (claim.trip.end_date - claim.trip.start_date).days + 1,
                                       "company_name": claim.company.name, "tax_id": claim.company.tax_id,
                                       "purpose": claim.trip.purpose, "submitted_at": str(claim.submitted_at)}})
        return {"cases": items, "mode": MODE}

    @app.post("/api/audit")
    def audit(body: AuditRequest, idempotency_key: Annotated[RunKey | None, Header()] = None,
              x_auth_role: Annotated[str | None, Header()] = None,
              x_guest_token_id: Annotated[str | None, Header()] = None):
        return execute(body, idempotency_key or uuid4().hex,
                       auth_role=x_auth_role, guest_token_id=x_guest_token_id)

    def job_snapshot(job, *, include_result=True):
        snapshot = deepcopy({key: value for key, value in job.items()
                             if not key.startswith("_") and (include_result or key != "result")})
        if "result" in job:
            result = job["result"]
            snapshot.update(status=result["verdict"]["status"], claimed_total=result["claim"]["claimed_total"],
                            maintenance=result["maintenance"])
        snapshot["elapsed_seconds"] = round((job.get("_finished", time.perf_counter()) - job["_started"]), 1)
        return snapshot

    async def notify_job(socket, key):
        try:
            await socket.send_json({"run_id": key})
        except (WebSocketDisconnect, RuntimeError, OSError):
            with jobs_lock:
                job_subscribers.pop(socket, None)

    @app.websocket("/api/jobs/notifications")
    async def job_notifications(socket: WebSocket):
        origin = socket.headers.get("origin")
        if origin and urlsplit(origin).netloc != socket.url.netloc:
            await socket.close(code=1008)
            return
        await socket.accept()
        with jobs_lock:
            job_subscribers[socket] = asyncio.get_running_loop()
        try:
            await socket.send_json({"state": "connected"})
            while True:
                await socket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            with jobs_lock:
                job_subscribers.pop(socket, None)

    @app.post("/api/claims/ingest", status_code=202)
    def ingest(body: AuditRequest, idempotency_key: Annotated[RunKey | None, Header()] = None,
               x_auth_role: Annotated[str | None, Header()] = None,
               x_guest_token_id: Annotated[str | None, Header()] = None):
        nonlocal active_writes
        key = idempotency_key or uuid4().hex
        with access_lock:
            with jobs_lock:
                if key in active_jobs:
                    job = active_jobs[key]
                    if AuditRequest.model_validate_json(job["_request"]) != body:
                        raise HTTPException(409, "同一 Idempotency-Key 的输入已变化，请使用新的执行键")
                    if job["state"] != "FAILED":
                        return job_snapshot(job)
                    del active_jobs[key]
                with database(active_db) as conn:
                    existing = conn.execute("SELECT request_json FROM ui_runs WHERE run_id = ?", (key,)).fetchone()
                if existing and AuditRequest.model_validate_json(existing["request_json"]) != body:
                    raise HTTPException(409, "同一 Idempotency-Key 的输入已变化，请使用新的执行键")
                job = {"run_id": key, "case_id": body.case_id, "case_name": CASE_NAMES[body.case_id],
                       "claim_number": f"CL{date.today():%Y%m%d}-{key[:8].upper()}", "execution_mode": body.mode,
                       "state": "RUNNING", "_request": body.model_dump_json(), "_started": time.perf_counter(),
                       "stages": [{"id": sid, "name": name, "status": "pending", "note": "等待执行"}
                                  for sid, name in [("l1", "票据与附件解析"), ("l2", "9 项规则校验"),
                                                    ("l3", "条款复核"), ("l4", "生成结论与入账")]]}
                active_jobs[key] = job
                completed = [run_id for run_id, item in active_jobs.items() if item["state"] != "RUNNING"]
                for run_id in completed[:-40]:
                    del active_jobs[run_id]
                accepted = job_snapshot(job)
                subscribers = list(job_subscribers.items())
                active_writes += 1

        def track_stage(event, note):
            sid, status = event.split(":")
            with jobs_lock:
                stage = next(item for item in job["stages"] if item["id"] == sid)
                stage.update(status=status, note=note)

        def preaudit():
            nonlocal active_writes
            try:
                result = execute(body, key, on_stage=track_stage, claim_number=job["claim_number"],
                                 auth_role=x_auth_role, guest_token_id=x_guest_token_id)
                with jobs_lock:
                    if result["replayed"]:
                        for stage in job["stages"]:
                            skipped = stage["id"] == "l3" and result["stages"]["l3"]["skipped"]
                            stage.update(status="skipped" if skipped else "done", note="硬规则已拦截" if skipped else "复用已有预审结果")
                    job.update(state="DONE", result=result, claim_number=result["claim_number"])
            except Exception as exc:
                with jobs_lock:
                    job.update(state="FAILED", error=exc.detail if isinstance(exc, HTTPException) else "预审未完成，请重新预审")
                    for stage in job["stages"]:
                        if stage["status"] in ("pending", "running"):
                            stage.update(status="skipped", note="预审中断")
            finally:
                with jobs_lock:
                    job["_finished"] = time.perf_counter()
                with access_lock:
                    active_writes -= 1

        Thread(target=preaudit, name=f"preaudit-{key}", daemon=True).start()
        for socket, loop in subscribers:
            loop.call_soon_threadsafe(lambda socket=socket: asyncio.create_task(notify_job(socket, key)))
        return accepted

    @app.get("/api/jobs")
    def jobs():
        with jobs_lock:
            return {"jobs": [job_snapshot(job, include_result=False) for job in reversed(list(active_jobs.values()))]}

    @app.get("/api/jobs/{run_id}")
    def get_job(run_id: str):
        with jobs_lock:
            if run_id not in active_jobs:
                raise HTTPException(404, "未找到该预审任务")
            return job_snapshot(active_jobs[run_id])

    @app.get("/api/runs")
    def runs():
        with database(active_db) as conn:
            rows = conn.execute("SELECT * FROM ui_runs ORDER BY created_at DESC LIMIT 40").fetchall()
        return {"runs": [{"run_id": row["run_id"], "claim_id": row["claim_id"], "case_name": json.loads(row["result_json"])["case_name"],
                          "case_id": row["case_id"], "claim_number": json.loads(row["result_json"]).get("claim_number"),
                          "execution_mode": json.loads(row["result_json"]).get("execution_mode", "offline"),
                          "claimed_total": json.loads(row["result_json"])["claim"]["claimed_total"],
                          "maintenance": json.loads(row["result_json"]).get("maintenance", False),
                          "material_version": json.loads(row["result_json"])["verdict"].get("material_version", 1),
                          "status": json.loads(row["result_json"])["verdict"]["status"], "state": "DONE",
                          "created_at": row["created_at"]} for row in rows]}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        return response_for(run_id)

    @app.post("/api/runs/{run_id}/review")
    def review(run_id: str, body: ReviewRequest):
        result = response_for(run_id)
        if not result["ledger"]["is_latest"]:
            raise HTTPException(409, "该材料版本已有续审，请选择最新记录进行人工复核")
        with ledger_connection(active_db) as ledger:
            ledger.add_human_review(result["claim_id"], reviewer=body.reviewer, decision=body.decision, comment=body.comment,
                                    expected_material_version=result["ledger"]["material_version"])
        return {"ledger": ledger_view(result)}

    @app.post("/api/runs/{run_id}/supplement")
    def supplement(run_id: str, request: SupplementRequest,
                   x_auth_role: Annotated[str | None, Header()] = None,
                   x_guest_token_id: Annotated[str | None, Header()] = None):
        parent = response_for(run_id)
        if parent["case_id"] != "hotel-review":
            raise HTTPException(422, "只有住宿单据支持补充酒店水单")
        if not parent["ledger"]["is_latest"] or not parent["verdict"].get("pending_materials"):
            raise HTTPException(409, "该版本已补充水单，请查看最新续审记录")
        body = AuditRequest.model_validate_json(run_row(run_id)["request_json"])
        body.mode = request.mode
        return execute(body, uuid4().hex, parent=parent,
                       auth_role=x_auth_role, guest_token_id=x_guest_token_id)

    @app.post("/api/faults/idempotency")
    def idempotency():
        body = AuditRequest(case_id="hotel-review")
        key = uuid4().hex
        first = execute(body, key, maintenance=True)
        with database(active_db) as conn:
            before = conn.execute("SELECT COUNT(*) FROM seen_invoices WHERE claim_id = ?", (first["claim_id"],)).fetchone()[0]
        replay = execute(body, key, maintenance=True)
        with database(active_db) as conn:
            after = conn.execute("SELECT COUNT(*) FROM seen_invoices WHERE claim_id = ?", (first["claim_id"],)).fetchone()[0]
        lock_key = uuid4().hex
        conflict = False
        with ledger_connection(active_db) as ledger:
            ledger.acquire_or_replay(lock_key, "CLAIM-CONCURRENCY")
            try:
                # A separate connection observes the RUNNING state of the first request.
                with ledger_connection(active_db) as contender:
                    contender.acquire_or_replay(lock_key, "CLAIM-CONCURRENCY")
            except AuditInProgressError:
                conflict = True
            finally:
                ledger.mark_failed(lock_key, "并发锁检查结束，释放测试任务")
        return {"run": replay, "same_verdict": first["verdict"] == replay["verdict"],
                "invoice_count_before": before, "invoice_count_after": after,
                "checks": [{"label": "首次请求", "http_status": 200, "state": "DONE", "detail": "调用核心规则并登记 1 张票据。"},
                           {"label": "重复 Idempotency-Key", "http_status": 200, "state": "DONE", "detail": f"回放原裁决；票据记录 {before} → {after}。"},
                           {"label": "并发锁模拟", "http_status": 409 if conflict else 500, "state": "RUNNING",
                            "detail": "独立连接争抢 RUNNING 键，触发 AuditInProgressError；API 将该异常映射为 HTTP 409。"}]}

    @app.get("/api/retrieval")
    def retrieval(q: str = Query(default="伙食补助 每人每天100元", min_length=1, max_length=300)):
        return {"query": q, "hits": index.search(q, top_k=8)}

    @app.get("/api/experiments")
    def experiments():
        data = read_json("results.json")
        data["ablation"] = read_json("retrieval-ablation.json")
        data["offline"] = read_json("offline-checks.json")
        data["sources"] = [{"name": name, "url": f"api/sources/{name}"}
                           for name in ["results.json", "retrieval-ablation.json", "offline-checks.json", "cases.json"]]
        return data

    @app.get("/api/sources/{name}")
    def source(name: Literal["results.json", "retrieval-ablation.json", "offline-checks.json", "cases.json"]):
        return FileResponse(EXPERIMENT / name, media_type="application/json")

    return app


if __name__ == "__main__":
    import uvicorn

    parser = argparse.ArgumentParser(description="差旅报销预审工作台")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    print(f"差旅报销预审工作台：http://127.0.0.1:{args.port}  |  {MODE}")
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning", proxy_headers=False)
