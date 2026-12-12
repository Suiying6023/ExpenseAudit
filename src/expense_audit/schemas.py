"""Pydantic v2 核心数据模型与金额类型约束。

定义 L1 抽取、L2 硬规则、L3 软核验与 L4 裁决之间的统一数据结构：
- 金额字段通过 `StrictDecimal` 在入口拒绝二进制 `float`，仅接受 `int`、`str` 或 `Decimal`；
- 审核状态、职级与费用类别使用枚举约束；
- 模型校验器负责行程日期顺序、住宿晚数/包干天数以及水单行关联校验。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, Field, model_validator


class AuditStatus(str, Enum):
    """审核结论状态，合成优先级：BLOCK > HUMAN_REVIEW > WARN > PASS。"""

    PASS = "PASS"
    WARN = "WARN"
    BLOCK = "BLOCK"
    HUMAN_REVIEW = "HUMAN_REVIEW"


class EmployeeLevel(str, Enum):
    """员工职级（对应城市住宿限额表）。"""

    minister = "minister"
    director = "director"
    staff = "staff"


class ExpenseCategory(str, Enum):
    """报销费用类别。"""

    hotel = "hotel"
    meal_allowance = "meal_allowance"
    local_transport = "local_transport"
    intercity_transport = "intercity_transport"
    entertainment = "entertainment"
    other = "other"


def _parse_strict_decimal(v: Any) -> Decimal:
    """拒绝二进制 float，防止上游浮点误差被静默转字符串掩盖。"""
    if isinstance(v, float):
        raise ValueError("金额字段严禁传入二进制 float，只接受整型 int、字符串 str 或精确 Decimal")
    if isinstance(v, Decimal):
        return v
    if isinstance(v, (int, str)):
        try:
            return Decimal(str(v))
        except InvalidOperation as exc:
            raise ValueError(f"无法将金额文本 {v!r} 解析为合法 Decimal") from exc
    raise ValueError(f"不支持的金额输入类型: {type(v)}")


StrictDecimal = Annotated[Decimal, BeforeValidator(_parse_strict_decimal)]


class CompanyInfo(BaseModel):
    name: str
    tax_id: str


class EmployeeInfo(BaseModel):
    employee_id: str
    name: str
    level: EmployeeLevel
    department: str


class TripInfo(BaseModel):
    origin_city: str
    destination_city: str
    start_date: date
    end_date: date
    purpose: str

    @model_validator(mode="after")
    def validate_date_order(self) -> TripInfo:
        if self.end_date < self.start_date:
            raise ValueError("出差结束日期 (end_date) 不能早于出差开始日期 (start_date)")
        return self


class ExpenseLine(BaseModel):
    line_id: str
    category: ExpenseCategory
    amount: StrictDecimal
    nights: int | None = None
    days: int | None = None
    attachment_ids: list[str] = Field(default_factory=list)
    note: str = ""

    @model_validator(mode="after")
    def validate_category_fields(self) -> ExpenseLine:
        if self.category == ExpenseCategory.hotel:
            if self.nights is None or self.nights < 0:
                raise ValueError("费用类别为 hotel（住宿费）时，必须指定住宿晚数 nights 且 >= 0")
        elif self.category in (ExpenseCategory.meal_allowance, ExpenseCategory.local_transport):
            if self.days is None or self.days < 1:
                raise ValueError(f"费用类别为 {self.category.value} 时，必须指定天数 days 且 >= 1")
        return self


class AttachmentRef(BaseModel):
    att_id: str
    kind: str
    file: str
    line_id: str | None = None


class ExpenseClaim(BaseModel):
    claim_id: str
    submitted_at: date
    company: CompanyInfo
    employee: EmployeeInfo
    trip: TripInfo
    expense_lines: list[ExpenseLine]
    claimed_total: StrictDecimal
    explanation: str = ""
    attachments: list[AttachmentRef] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_material_links(self) -> ExpenseClaim:
        if len({att.att_id for att in self.attachments}) != len(self.attachments):
            raise ValueError("附件 att_id 不得重复")
        hotel_lines = {line.line_id for line in self.expense_lines if line.category == ExpenseCategory.hotel}
        for att in self.attachments:
            if att.kind == "hotel_folio" and att.line_id not in hotel_lines:
                raise ValueError("酒店水单必须通过 line_id 关联已有住宿费用行")
        return self


class InvoiceLineItem(BaseModel):
    name: str
    spec: str = ""
    unit: str = ""
    quantity: StrictDecimal | None = None
    unit_price: StrictDecimal | None = None
    amount: StrictDecimal
    tax_rate: StrictDecimal | None = None
    tax_amount: StrictDecimal | None = None


class FieldGrounding(BaseModel):
    """OCR 字段回查定位信息（命中文本、像素框与识别置信度）。"""

    field_name: str
    matched_text: str
    bbox: list[float] | None = None
    ocr_confidence: float | None = None


class AttachmentDoc(BaseModel):
    """L1 附件抽取的统一结构化输出（XML 解析与 OCR 抽取共用）。"""

    source_kind: str
    file_path: str = ""
    file_sha256: str = ""
    invoice_number: str | None = None
    invoice_type: str | None = None
    issue_date: date | None = None
    buyer_name: str | None = None
    buyer_tax_id: str | None = None
    seller_name: str | None = None
    seller_tax_id: str | None = None
    amount_without_tax: StrictDecimal | None = None
    tax_amount: StrictDecimal | None = None
    total_amount: StrictDecimal
    total_in_words: str | None = None
    items: list[InvoiceLineItem] = Field(default_factory=list)
    confidence: float = 1.0
    signature_valid: bool | None = None
    field_grounding: dict[str, FieldGrounding] = Field(default_factory=dict)


class RuleFinding(BaseModel):
    """单条审核命中记录，须绑定制度条款 ID 与原文子串。"""

    rule_id: str
    layer: str
    severity: AuditStatus
    policy_clause_id: str
    policy_quote: str
    message: str


class MissingMaterial(BaseModel):
    line_id: str
    kind: str
    description: str


class AuditVerdict(BaseModel):
    """报销单最终预审结论。"""

    claim_id: str
    status: AuditStatus
    findings: list[RuleFinding] = Field(default_factory=list)
    idempotency_key: str | None = None
    material_version: int = 1
    pending_materials: list[MissingMaterial] = Field(default_factory=list)
    workflow_status: str = "REVIEWED"
    soft_rules_status: str = "disabled"
