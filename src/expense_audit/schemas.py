"""Pydantic contracts with Decimal amounts and category-dependent validation."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, Field, model_validator


# =====================================================================
# 一、核心业务枚举（Enum）定义
# =====================================================================

class AuditStatus(str, Enum):
    """【中文逻辑】审核裁决状态枚举（Severity 严重级别 / Verdict 结论状态）。

    英文对应词解：
    - PASS: 通过（合规无风险）
    - WARN: 警告/提示（存在轻微瑕疵或超标但已附合规说明，提请部门主管审批）
    - BLOCK: 阻断/拦截（命中确定性硬规则违规，系统直接驳回）
    - HUMAN_REVIEW: 人工复核（模型置信度不足或引用异常，程序化降级交由人工审核）
    """
    PASS = "PASS"
    WARN = "WARN"
    BLOCK = "BLOCK"
    HUMAN_REVIEW = "HUMAN_REVIEW"


class EmployeeLevel(str, Enum):
    """【中文逻辑】员工职级枚举（用于城市住宿限额匹配）。

    英文对应词解：
    - minister: 部级（最高限额标准）
    - director: 司局级（中级限额标准）
    - staff: 其他人员 / 普通员工（基准限额标准）
    """
    minister = "minister"
    director = "director"
    staff = "staff"


class ExpenseCategory(str, Enum):
    """【中文逻辑】报销费用类别枚举。

    英文对应词解：
    - hotel: 住宿费（按城市×职级×淡旺季限额据实报销）
    - meal_allowance: 伙食补助费（按出差自然天数包干）
    - local_transport: 市内交通费（按出差自然天数包干，80元/天）
    - intercity_transport: 城市间交通费（机票、火车票等）
    - entertainment: 业务招待费（严格审批）
    - other: 其他杂费
    """
    hotel = "hotel"
    meal_allowance = "meal_allowance"
    local_transport = "local_transport"
    intercity_transport = "intercity_transport"
    entertainment = "entertainment"
    other = "other"


# =====================================================================
# 二、金额严苛约束（拒绝二进制 float）
# =====================================================================

def _parse_strict_decimal(v: Any) -> Decimal:
    """【中文逻辑】严格金额解析器：严禁传入二进制 float，只接受 str、int 或 Decimal。

    为什么必须拒收 float？
    因为二进制浮点数在计算机中存在精度丢失（如 0.1 + 0.2 = 0.30000000000000004），
    如果贴心地静默转字符串，会把上游系统的算术截断错误悄悄掩盖。财务系统必须抛出 ValidationError！
    """
    if isinstance(v, float):
        raise ValueError("金额字段严禁传入二进制 float，只接受整型 int、字符串 str 或精确 Decimal")
    # 【中文逻辑】如果已经是 Decimal，直接返回保证精度
    if isinstance(v, Decimal):
        return v
    # 【中文逻辑】如果是整型或字符串，安全转为精确 Decimal
    if isinstance(v, (int, str)):
        try:
            return Decimal(str(v))
        except InvalidOperation as exc:
            raise ValueError(f"无法将金额文本 {v!r} 解析为合法 Decimal") from exc
    raise ValueError(f"不支持的金额输入类型: {type(v)}")


# 【中文逻辑】StrictDecimal 类型别名：在 Pydantic 校验前先执行 _parse_strict_decimal
StrictDecimal = Annotated[Decimal, BeforeValidator(_parse_strict_decimal)]


# =====================================================================
# 三、报销单输入数据模型（Expense Claim Models）
# =====================================================================

class CompanyInfo(BaseModel):
    """【中文逻辑】报销所属企业信息（用于核对发票购买方抬头与统一社会信用代码）。

    英文字段名解：
    - name: 企业法定全称（公司名称）
    - tax_id: 纳税人识别号 / 统一社会信用代码（18位）
    """
    name: str
    tax_id: str


class EmployeeInfo(BaseModel):
    """【中文逻辑】出差报销申请人员信息。

    英文字段名解：
    - employee_id: 员工工号
    - name: 员工姓名
    - level: 员工职级（对应住宿限额标准）
    - department: 所属部门名称
    """
    employee_id: str
    name: str
    level: EmployeeLevel
    department: str


class TripInfo(BaseModel):
    """【中文逻辑】出差行程基本信息。

    英文字段名解：
    - origin_city: 出发城市
    - destination_city: 目的城市（决定住宿与伙食限额标准）
    - start_date: 出差开始日期
    - end_date: 出差结束日期
    - purpose: 出差公务事由说明
    """
    origin_city: str
    destination_city: str
    start_date: date
    end_date: date
    purpose: str

    @model_validator(mode="after")
    def validate_date_order(self) -> TripInfo:
        """【中文逻辑】模型校验器：验证行程结束日期不能早于开始日期（逆序校验）。"""
        if self.end_date < self.start_date:
            raise ValueError("出差结束日期 (end_date) 不能早于出差开始日期 (start_date)")
        return self


class ExpenseLine(BaseModel):
    """【中文逻辑】报销费用明细行（单笔申报记录）。

    英文字段名解：
    - line_id: 明细行编号（如 L1, L2）
    - category: 费用类别枚举（如 hotel, meal_allowance）
    - amount: 本行申报报销金额（精确 Decimal）
    - nights: 住宿晚数（仅在 hotel 住宿费类别时必填）
    - days: 出差自然天数（仅在伙食补助与市内交通包干时必填）
    - attachment_ids: 本明细行挂载的附件编号列表（如 ['A1']）
    - note: 员工填写的事由备注
    """
    line_id: str
    category: ExpenseCategory
    amount: StrictDecimal
    nights: int | None = None
    days: int | None = None
    attachment_ids: list[str] = Field(default_factory=list)
    note: str = ""

    @model_validator(mode="after")
    def validate_category_fields(self) -> ExpenseLine:
        """【中文逻辑】模型级校验器：根据费用类别严格校验晚数（nights）与天数（days）。"""
        # 【中文逻辑】若费用类别为住宿费（hotel），必须提供非负住宿晚数 nights
        if self.category == ExpenseCategory.hotel:
            if self.nights is None or self.nights < 0:
                raise ValueError("费用类别为 hotel（住宿费）时，必须指定住宿晚数 nights 且 >= 0")
        # 【中文逻辑】若费用类别为伙食补助或市内交通包干，必须提供大于等于1的天数 days
        elif self.category in (ExpenseCategory.meal_allowance, ExpenseCategory.local_transport):
            if self.days is None or self.days < 1:
                raise ValueError(f"费用类别为 {self.category.value} 时，必须指定天数 days 且 >= 1")
        return self


class AttachmentRef(BaseModel):
    """【中文逻辑】报销单中的附件引用声明。

    英文字段名解：
    - att_id: 附件在单据内的唯一引用标识（如 A1, A2）
    - kind: 附件源类型（einvoice_xml: 数电票XML; receipt_image: 票据照片）
    - file: 附件文件相对于数据根目录的相对路径
    """
    att_id: str
    kind: str
    file: str
    line_id: str | None = None


class ExpenseClaim(BaseModel):
    """【中文逻辑】整张差旅报销申请单完整结构。

    英文字段名解：
    - claim_id: 报销申请单号（全局唯一主键，如 C-0001）
    - submitted_at: 员工提交报销单日期
    - company: 报销所属公司主体
    - employee: 申请人员工信息
    - trip: 出差行程详情
    - expense_lines: 费用申报明细行列表
    - claimed_total: 申请报销总金额（必须等于或覆盖各明细行）
    - explanation: 超标或特殊情况书面事由说明
    - attachments: 随单挂载的附件引用列表
    """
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


# =====================================================================
# 四、L1 抽取产物数据模型（Attachment Document Models）
# =====================================================================

class InvoiceLineItem(BaseModel):
    """【中文逻辑】发票票面明细货物/服务行项目。

    英文字段名解：
    - name: 货物或应税劳务、服务名称（如 *住宿服务*住宿费）
    - spec: 规格型号
    - unit: 计量单位
    - quantity: 数量
    - unit_price: 单价
    - amount: 不含税金额（精确 Decimal）
    - tax_rate: 税率（如 0.06 表示 6%）
    - tax_amount: 税额（精确 Decimal）
    """
    name: str
    spec: str = ""
    unit: str = ""
    quantity: StrictDecimal | None = None
    unit_price: StrictDecimal | None = None
    amount: StrictDecimal
    tax_rate: StrictDecimal | None = None
    tax_amount: StrictDecimal | None = None


class FieldGrounding(BaseModel):
    """【中文逻辑】票据字段文本视觉定位信息（防幻觉回查依据）。

    英文字段名解：
    - field_name: 提取的字段名（如 total_amount）
    - matched_text: 在 OCR 文本框中命中的原始文本（如 "应付金额：¥128.50"）
    - bbox: 文本框坐标位置 [x_min, y_min, x_max, y_max]
    - ocr_confidence: 本地 OCR 引擎对该文本框识别的置信度
    """
    field_name: str
    matched_text: str
    bbox: list[float] | None = None
    ocr_confidence: float | None = None


class AttachmentDoc(BaseModel):
    """【中文逻辑】结构化附件统一文档模型（L1a XML解析 与 L1b OCR回查 的标准产物）。

    英文字段名解：
    - source_kind: 抽取源类型（einvoice_xml, receipt_ocr, vlm_end2end）
    - file_path: 附件文件的物理磁盘路径
    - file_sha256: 文件原始二进制 SHA-256 哈希值（用于 ENT-07 原件查重）
    - invoice_number: 发票号码（20位数电票号码或发票代码+号码）
    - invoice_type: 发票票种描述
    - issue_date: 开票日期
    - buyer_name: 购买方企业名称
    - buyer_tax_id: 购买方纳税人识别号
    - seller_name: 销售方（开票商户）名称
    - seller_tax_id: 销售方纳税人识别号
    - amount_without_tax: 不含税合计金额
    - tax_amount: 税额合计
    - total_amount: 价税合计总金额（核心字段）
    - total_in_words: 大写金额文本（如 "捌佰肆拾捌元整"）
    - items: 发票明细行列表
    - confidence: 整体置信度评分（0.0 ~ 1.0）
    - signature_valid: 数字签名校验结果（XML 为 True/False，图片票据为 None）
    - field_grounding: 关键字段在图片中的文字框映射字典
    """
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


# =====================================================================
# 五、L2/L3/L4 规则命中文档与审核裁决模型
# =====================================================================

class RuleFinding(BaseModel):
    """【中文逻辑】规则违规/提示检出详情（单条审计依据记录）。

    英文字段名解：
    - rule_id: 命中的规则标识（如硬规则 "R1".."R8"，软规则 "S1".."S4"，门禁拦截 "G3_QUOTE_REJECTED"）
    - layer: 产生该结论的流水线层级（L2_HARD: 硬规则层; L3_SOFT: 软规则层; L3_VERIFIER: 验真兜底层）
    - severity: 违规严重级别（AuditStatus 枚举，如 BLOCK 驳回, WARN 警告, HUMAN_REVIEW 转人工）
    - policy_clause_id: 依据的差旅制度条款编号（如 "ENT-09", "531-25"）
    - policy_quote: 制度条款正文的精确子串（必须逐字匹配，防大模型虚构制度）
    - message: 人类可读的详细审计审查说明
    """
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
    """【中文逻辑】报销单最终合规审计裁决结果（L4 综合输出）。

    英文字段名解：
    - claim_id: 被审核报销单号
    - status: 最终综合状态（BLOCK > HUMAN_REVIEW > WARN > PASS 四态合成优先级）
    - findings: 本次审核命中的全部规则检出项列表
    - idempotency_key: 客户端请求时携带的幂等唯一键
    """
    claim_id: str
    status: AuditStatus
    findings: list[RuleFinding] = Field(default_factory=list)
    idempotency_key: str | None = None
    material_version: int = 1
    pending_materials: list[MissingMaterial] = Field(default_factory=list)
    workflow_status: str = "REVIEWED"
    soft_rules_status: str = "disabled"
