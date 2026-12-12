# 报销单输入格式（CLAIM_FORMAT v1）

本文件定义合成数据的外部契约，供两个独立生成器共用。运行时模型见 [schemas.py](../../src/expense_audit/schemas.py)；模型接受的输入范围可能比此生成格式更宽。

## 文件与输入

`claims_eval_120.jsonl` 每行一张报销单，只含输入；`claims_xml/<claim_id>/*.xml` 是附件。主集与盲测金标的读取授权见 [data/README.md](../README.md)，独立盲测输入与附件同样封存。

```json
{
  "claim_id": "C-0001",
  "submitted_at": "2026-10-12",
  "company": {"name": "杭州云栖智能科技有限公司", "tax_id": "91330106MA2H8XQK3T"},
  "employee": {"employee_id": "E1023", "name": "张伟", "level": "staff", "department": "研发中心"},
  "trip": {
    "origin_city": "杭州",
    "destination_city": "北京",
    "start_date": "2026-10-08",
    "end_date": "2026-10-10",
    "purpose": "赴北京参加客户需求评审会"
  },
  "expense_lines": [
    {"line_id": "L1", "category": "hotel", "amount": "1000.00", "nights": 2, "attachment_ids": ["A1"], "note": ""},
    {"line_id": "L2", "category": "meal_allowance", "amount": "300.00", "days": 3, "attachment_ids": [], "note": "按天包干"}
  ],
  "claimed_total": "1300.00",
  "explanation": "",
  "attachments": [
    {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/C-0001/A1.xml"}
  ]
}
```

### 字段约束

| 字段 | 约束 |
|---|---|
| 金额（`amount` / `claimed_total`） | **字符串**，两位小数，如 `"1000.00"`；读入后必须转 `Decimal`，不得转 `float` |
| 日期 | `YYYY-MM-DD` |
| `employee.level` | `minister`（部级）/ `director`（司局级）/ `staff`（其他人员），与 `policy/city_hotel_limits.json` 的 `levels` 一致 |
| `trip.destination_city` | `city_hotel_limits.json` 里的城市名（如 `北京`、`大连`）；不在表内的地市写所属省会并在 `note` 说明 |
| `expense_lines[].category` | `hotel` / `meal_allowance` / `local_transport` / `intercity_transport` / `entertainment` / `other` |
| `nights` / `days` | `hotel` 必填 `nights`；`meal_allowance`、`local_transport` 必填 `days` |
| `attachments[].kind` | 合成 v1 数据只使用 `einvoice_xml`；运行时补件另支持 `hotel_folio` |
| `attachments[].file` | 相对 `data/synthetic/` 的路径 |
| `explanation` | 超标或特殊情况的书面说明，可为空 |

## 答案契约

答案文件每行包含 `claim_id`、`expected_status`、`expected_rule_ids`、`expected_clause_ids`、`injected_defect` 和 `rationale`。状态与运行时四态一致；条款号必须存在；`rationale` 写明条款与计算依据。此处只说明格式，不展示逐单答案。

## 规则语义（生成器依据）

| 编号 | 含义 | 主要条款 |
|---|---|---|
| R1 | 票据自身算术不平（价税合计、明细合计、大写小写、票号年度） | ENT-09、531-24 |
| R2 | 报销金额与附件 / 申报合计不符 | 531-23、531-25 |
| R3 | 同一票据重复报销 | ENT-07、531-29 |
| R4 | 票据日期不在出差期间 | 531-03 |
| R5 | 住宿超城市 × 职级 × 淡旺季限额 | 497-03、531-12、531-14 |
| R6 | 伙食补助 / 市内交通超包干标准 | 531-16、531-20、ENT-08 |
| R7 | 发票抬头或税号与公司不符 | ENT-02、531-24 |
| R8 | 含禁报品类 | ENT-03、531-25、531-28 |
| R9 | 跨年票据或超 30 天补报（运行时 L2 确定性产出 WARN，12 月出差次年 1 月 15 日前豁免） | ENT-01 |
| S1 | 超标但附书面说明（运行时 L2 先产出 WARN，L3 补充核查说明质量） | ENT-05 |
| S2 | 事由与费用不匹配或事由过于笼统 | 531-04 |
| S3 | 业务招待 / 团建用餐的合理性 | ENT-04、ENT-10 |
| S4 | 跨年票据或超时限补报 | ENT-01 |

硬规则与软规则冲突时，以制度原文为准，在 `rationale` 写明判断依据；拿不准的单据标 `HUMAN_REVIEW` 并说明为什么。
