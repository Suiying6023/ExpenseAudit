"""SQLite 幂等审计状态机、跨单票据查重台账与人工复核留痕（只审不改）。

本模块支撑三项生产级后端与风控诉求：
1. **幂等状态机（`audit_runs`）**：支持 `Idempotency-Key`。状态转换严格遵循
   `INIT -> RUNNING -> DONE / FAILED`（使用 `BEGIN IMMEDIATE` 写锁保证并发原子性）：
   - 已 `DONE` 的 key 直接回放缓存结论，不重复扣费或重复写台账；
   - 正在 `RUNNING` 的并发请求抛 `AuditInProgressError`（HTTP 409）；
   - `FAILED` 允许同一 key 安全重入修复。
2. **跨单票据查重台账（`seen_invoices`，服务于 `§ENT-07` / 硬规则 `R3`）**：
   同时索引 20 位发票号码（`invoice_number`）与原始附件 `file_sha256`，
   防止同一张数电票或同一张手机照片改文件名后跨报销单重复提交。
3. **人工复核审计轨（`human_reviews`，服务于 `L4` 闭环）**：
   人工复核结论（`APPROVED` / `REJECTED`）以追加日志形式独立存储，
   **永不覆写** AI 原始 `verdict_json`，满足财务内控“只审不改、全程可追溯”。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class AuditInProgressError(RuntimeError):
    """同一 Idempotency-Key 正在执行中（并发冲突，对应 HTTP 409）。"""


class AuditConflictError(ValueError):
    """幂等键、材料版本或报销单内容冲突。"""


@dataclass(frozen=True)
class LedgerClaimState:
    idempotency_key: str
    claim_id: str
    state: str  # RUNNING | DONE | FAILED
    trace_id: str
    verdict: dict[str, Any] | None


@dataclass(frozen=True)
class DuplicateHit:
    match_kind: str  # "invoice_number" | "file_sha256"
    matched_value: str
    prior_claim_id: str
    recorded_at: str


class AuditLedger:
    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS audit_runs (
                idempotency_key TEXT PRIMARY KEY,
                claim_id        TEXT NOT NULL,
                state           TEXT NOT NULL CHECK (state IN ('INIT', 'RUNNING', 'DONE', 'FAILED')),
                trace_id        TEXT NOT NULL,
                verdict_json    TEXT,
                error_message   TEXT,
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_audit_runs_claim_id ON audit_runs(claim_id);

            CREATE TABLE IF NOT EXISTS seen_invoices (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                claim_id       TEXT NOT NULL,
                invoice_number TEXT,
                file_sha256    TEXT,
                recorded_at    TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_seen_inv_no ON seen_invoices(invoice_number) WHERE invoice_number IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_seen_sha256 ON seen_invoices(file_sha256) WHERE file_sha256 IS NOT NULL;

            CREATE TABLE IF NOT EXISTS human_reviews (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                claim_id    TEXT NOT NULL,
                reviewer    TEXT NOT NULL,
                decision    TEXT NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED')),
                comment     TEXT NOT NULL,
                reviewed_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_human_reviews_claim ON human_reviews(claim_id);
            """
        )
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(audit_runs)")}
        for name, sql_type in (("material_version", "INTEGER"), ("claim_json", "TEXT")):
            if name not in columns:
                self._conn.execute(f"ALTER TABLE audit_runs ADD COLUMN {name} {sql_type}")
        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_claim_material_version "
            "ON audit_runs(claim_id, material_version) WHERE material_version IS NOT NULL"
        )
        review_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(human_reviews)")}
        if "material_version" not in review_columns:
            self._conn.execute("ALTER TABLE human_reviews ADD COLUMN material_version INTEGER NOT NULL DEFAULT 1")

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    # ---- 1. 幂等状态机 ----
    def acquire_or_replay(
        self,
        idempotency_key: str,
        claim_id: str,
        *,
        trace_id: str = "trace-local",
        claim_payload: dict[str, Any] | None = None,
        material_version: int = 1,
    ) -> LedgerClaimState:
        """原子获取执行权或返回已完成结果。

        Returns:
            - `state == "DONE"`：命中幂等缓存，`verdict` 已填充，调用方直接返回即可；
            - `state == "RUNNING"`：当前调用方成功抢占执行锁，须在完成后调用 `mark_done` 或 `mark_failed`。
        Raises:
            AuditInProgressError: 另一并发请求正在处理同一 `idempotency_key`。
        """
        now = self._now_iso()
        claim_json = json.dumps(claim_payload, ensure_ascii=False, sort_keys=True) if claim_payload is not None else None
        self._lock.acquire()
        try:
            self._conn.execute("BEGIN IMMEDIATE;")
            row = self._conn.execute(
                "SELECT * FROM audit_runs WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()

            if row is not None and row["claim_id"] != claim_id:
                raise AuditConflictError("Idempotency-Key 已绑定其他报销单")
            if claim_json is not None:
                if row is not None and row["material_version"] != material_version:
                    raise AuditConflictError("Idempotency-Key 已绑定其他材料版本")
                version_row = self._conn.execute(
                    "SELECT * FROM audit_runs WHERE claim_id = ? AND material_version = ?",
                    (claim_id, material_version),
                ).fetchone()
                if version_row is not None:
                    row = version_row
                    idempotency_key = row["idempotency_key"]
                if row is not None and row["claim_json"] != claim_json:
                    raise AuditConflictError("同一材料版本内容不一致，请提交下一版本")
                if row is None:
                    previous = self._conn.execute(
                        "SELECT state, material_version FROM audit_runs WHERE claim_id = ? "
                        "AND material_version IS NOT NULL ORDER BY material_version DESC LIMIT 1",
                        (claim_id,),
                    ).fetchone()
                    expected = previous["material_version"] + 1 if previous else 1
                    if material_version != expected:
                        raise AuditConflictError(f"材料版本应为 {expected}")
                    if previous and previous["state"] != "DONE":
                        raise AuditInProgressError("上一材料版本尚未完成审核，请先重试该版本")

            if row is not None:
                if row["state"] == "DONE" and row["verdict_json"]:
                    self._conn.execute("COMMIT;")
                    return LedgerClaimState(
                        idempotency_key=row["idempotency_key"],
                        claim_id=row["claim_id"],
                        state="DONE",
                        trace_id=row["trace_id"],
                        verdict=json.loads(row["verdict_json"]),
                    )
                if row["state"] == "RUNNING":
                    self._conn.execute("ROLLBACK;")
                    raise AuditInProgressError(
                        f"Idempotency-Key {idempotency_key!r} 正在执行中，拒绝并发重入"
                    )
                # INIT 或 FAILED -> 允许重入转为 RUNNING
                self._conn.execute(
                    "UPDATE audit_runs SET state = 'RUNNING', claim_id = ?, trace_id = ?, error_message = NULL, updated_at = ? WHERE idempotency_key = ?",
                    (claim_id, trace_id, now, idempotency_key),
                )
            else:
                self._conn.execute(
                    "INSERT INTO audit_runs (idempotency_key, claim_id, state, trace_id, created_at, updated_at, material_version, claim_json) "
                    "VALUES (?, ?, 'RUNNING', ?, ?, ?, ?, ?)",
                    (idempotency_key, claim_id, trace_id, now, now,
                     material_version if claim_json is not None else None, claim_json),
                )
            self._conn.execute("COMMIT;")
            return LedgerClaimState(
                idempotency_key=idempotency_key,
                claim_id=claim_id,
                state="RUNNING",
                trace_id=trace_id,
                verdict=None,
            )
        except Exception:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise
        finally:
            self._lock.release()

    def mark_done(self, idempotency_key: str, verdict: dict[str, Any]) -> None:
        now = self._now_iso()
        verdict_json = json.dumps(verdict, ensure_ascii=False)
        self._lock.acquire()
        try:
            self._conn.execute("BEGIN IMMEDIATE;")
            self._conn.execute(
                "UPDATE audit_runs SET state = 'DONE', verdict_json = ?, updated_at = ? WHERE idempotency_key = ?",
                (verdict_json, now, idempotency_key),
            )
            self._conn.execute("COMMIT;")
        except Exception:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise
        finally:
            self._lock.release()

    def mark_failed(self, idempotency_key: str, error_message: str) -> None:
        now = self._now_iso()
        self._lock.acquire()
        try:
            self._conn.execute("BEGIN IMMEDIATE;")
            self._conn.execute(
                "UPDATE audit_runs SET state = 'FAILED', error_message = ?, updated_at = ? WHERE idempotency_key = ?",
                (error_message[:1000], now, idempotency_key),
            )
            self._conn.execute("COMMIT;")
        except Exception:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK;")
            raise
        finally:
            self._lock.release()

    # ---- 2. 跨单票据查重（§ENT-07 / R3） ----
    def check_duplicate(
        self,
        claim_id: str,
        *,
        invoice_number: str | None = None,
        file_sha256: str | None = None,
    ) -> DuplicateHit | None:
        """查询该票号或文件哈希是否已在**其他报销单**中登记过。"""
        if invoice_number:
            row = self._conn.execute(
                "SELECT claim_id, recorded_at FROM seen_invoices WHERE invoice_number = ? AND claim_id != ? LIMIT 1",
                (invoice_number, claim_id),
            ).fetchone()
            if row is not None:
                return DuplicateHit(
                    match_kind="invoice_number",
                    matched_value=invoice_number,
                    prior_claim_id=row["claim_id"],
                    recorded_at=row["recorded_at"],
                )
        if file_sha256:
            row = self._conn.execute(
                "SELECT claim_id, recorded_at FROM seen_invoices WHERE file_sha256 = ? AND claim_id != ? LIMIT 1",
                (file_sha256, claim_id),
            ).fetchone()
            if row is not None:
                return DuplicateHit(
                    match_kind="file_sha256",
                    matched_value=file_sha256,
                    prior_claim_id=row["claim_id"],
                    recorded_at=row["recorded_at"],
                )
        return None

    def register_invoice(
        self,
        claim_id: str,
        *,
        invoice_number: str | None = None,
        file_sha256: str | None = None,
    ) -> None:
        if not invoice_number and not file_sha256:
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO seen_invoices (claim_id, invoice_number, file_sha256, recorded_at) "
                "SELECT ?, ?, ?, ? WHERE NOT EXISTS ("
                "SELECT 1 FROM seen_invoices WHERE claim_id = ? AND invoice_number IS ? AND file_sha256 IS ?)",
                (claim_id, invoice_number, file_sha256, self._now_iso(), claim_id, invoice_number, file_sha256),
            )

    # ---- 3. 单据查询与人工复核留痕 ----
    def get_claim_record(self, claim_id: str) -> dict[str, Any] | None:
        run_row = self._conn.execute(
            "SELECT * FROM audit_runs WHERE claim_id = ? "
            "ORDER BY material_version DESC, updated_at DESC LIMIT 1",
            (claim_id,),
        ).fetchone()
        if run_row is None:
            return None
        reviews = self._conn.execute(
            "SELECT reviewer, decision, comment, reviewed_at, material_version "
            "FROM human_reviews WHERE claim_id = ? ORDER BY id ASC",
            (claim_id,),
        ).fetchall()
        verdict = json.loads(run_row["verdict_json"]) if run_row["verdict_json"] else None
        review_list = [dict(r) for r in reviews]
        current_reviews = [r for r in review_list if r["material_version"] == (run_row["material_version"] or 1)]
        history = self._conn.execute(
            "SELECT * FROM audit_runs WHERE claim_id = ? ORDER BY material_version, created_at",
            (claim_id,),
        ).fetchall()
        return {
            "claim_id": claim_id,
            "idempotency_key": run_row["idempotency_key"],
            "state": run_row["state"],
            "trace_id": run_row["trace_id"],
            "ai_verdict": verdict,
            "human_resolution": current_reviews[-1]["decision"] if current_reviews else None,
            "human_reviews": review_list,
            "updated_at": run_row["updated_at"],
            "material_version": run_row["material_version"] or 1,
            "audit_history": [
                {
                    "material_version": row["material_version"] or 1,
                    "state": row["state"],
                    "trace_id": row["trace_id"],
                    "idempotency_key": row["idempotency_key"],
                    "claim": json.loads(row["claim_json"]) if row["claim_json"] else None,
                    "verdict": json.loads(row["verdict_json"]) if row["verdict_json"] else None,
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }
                for row in history
            ],
        }

    def get_material_payload(self, claim_id: str, material_version: int) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT claim_json FROM audit_runs WHERE claim_id = ? AND material_version = ?",
            (claim_id, material_version),
        ).fetchone()
        if row is None or not row["claim_json"]:
            raise KeyError(f"未找到报销单 {claim_id!r} 的材料版本 {material_version}")
        return json.loads(row["claim_json"])

    def add_human_review(
        self,
        claim_id: str,
        *,
        reviewer: str,
        decision: str,
        comment: str,
    ) -> dict[str, Any]:
        if decision not in ("APPROVED", "REJECTED"):
            raise ValueError(f"decision 必须为 APPROVED 或 REJECTED，收到: {decision!r}")
        if not comment or not comment.strip():
            raise ValueError("人工复核必须填写书面复核意见 comment")
        record = self.get_claim_record(claim_id)
        if record is None:
            raise KeyError(f"未找到报销单 {claim_id!r} 的预审记录")
        now = self._now_iso()
        self._conn.execute(
            "INSERT INTO human_reviews (claim_id, reviewer, decision, comment, reviewed_at, material_version) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (claim_id, reviewer.strip(), decision, comment.strip(), now, record["material_version"]),
        )
        updated = self.get_claim_record(claim_id)
        assert updated is not None
        return updated

    def close(self) -> None:
        self._conn.close()
