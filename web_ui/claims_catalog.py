"""Business claims used by the travel pre-audit workbench."""

COMPANY = {"name": "杭州云栖智能科技有限公司", "tax_id": "91330106MA2H8XQK3T"}

# ID, employee, department, route, dates, purpose, amounts, submission, verdict.
_ROWS = [
    ("meal-pass", "E1042", "林远", "解决方案部", "上海", "南京", "2026-11-09", "2026-11-11",
     "赴南京华东银行现场完成核心订单接口联调与验收", "300.00", "300.00", "2026-11-12", "PASS"),
    ("total-block", "E1087", "周叙", "实施交付部", "杭州", "苏州", "2026-11-04", "2026-11-06",
     "赴苏州工业园区完成客户生产环境版本升级", "300.00", "301.00", "2026-11-08", "BLOCK"),
    ("meal-block", "E1125", "陈默", "后端研发部", "杭州", "深圳", "2026-11-16", "2026-11-18",
     "赴深圳南山完成渠道支付接口压测与问题排查", "301.00", "301.00", "2026-11-19", "BLOCK"),
    ("purpose-warn", "E1063", "陆嘉明", "华南销售部", "广州", "杭州", "2026-11-12", "2026-11-14",
     "办事", "300.00", "300.00", "2026-11-15", "WARN"),
    ("late-warn", "E1019", "许清", "数据产品部", "杭州", "北京", "2026-11-09", "2026-11-11",
     "赴北京参加政企客户年度交付方案复盘会", "300.00", "300.00", "2027-02-15", "WARN"),
    ("hotel-review", "E1008", "沈知行", "架构师团队", "深圳", "杭州", "2026-11-09", "2026-11-11",
     "赴杭州总部参与差旅风控引擎架构评审", "800.00", "800.00", "2026-11-12", "HUMAN_REVIEW"),
]

CLAIMS = {
    row[0]: {
        "number": f"CL202611-{index:04d}",
        "expected_status": row[12],
        "claim": {
            "claim_id": f"CL202611-{index:04d}", "submitted_at": row[11], "company": COMPANY,
            "employee": {"employee_id": row[1], "name": row[2], "department": row[3], "level": "staff"},
            "trip": {"origin_city": row[4], "destination_city": row[5], "start_date": row[6],
                     "end_date": row[7], "purpose": row[8]},
            "expense_lines": [{"line_id": "L1", "category": "hotel" if row[0] == "hotel-review" else "meal_allowance",
                               "amount": row[9], **({"nights": 2} if row[0] == "hotel-review" else {"days": 3}),
                               "attachment_ids": ["A1"] if row[0] == "hotel-review" else []}],
            "claimed_total": row[10], "explanation": "",
            "attachments": [{"att_id": "A1", "kind": "einvoice_xml", "file": "web_ui/hotel.xml"}]
                           if row[0] == "hotel-review" else [],
        },
    } for index, row in enumerate(_ROWS, 1)
}
