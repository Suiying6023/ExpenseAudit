"""生成 20 张 held-out 报销单评测集 + 金标 + 数电票 XML 附件。

独立设计、手工构建的 20 张评测集，用于在无偏（held-out）环境下检验规则系统的审核准确性。
包含：
- 5 张 PASS（涵盖旺季上浮标准、禁报词豁免上下文）
- 10 张硬规则拦截 BLOCK（涵盖 R1-R8 全部规则，以及淡季限额、双缺陷等组合）
- 3 张软规则预警 WARN（涵盖 S1 附说明超标、S2 笼统事由、S4 超时限提交）
- 2 张制度歧义人工复核 HUMAN_REVIEW（跨年出差时限冲突、住亲友处零住宿费连带冲突）
"""
from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

# 确保在 Windows 控制台下输出 UTF-8 编码，防止中文乱码
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.gen_einvoice_xml import build_xml, to_rmb_upper

DATA_DIR = ROOT / "data" / "synthetic"
CLAIMS_OUT = DATA_DIR / "claims_heldout_20.jsonl"
GOLD_OUT = DATA_DIR / "_claims_gold_heldout_20.jsonl"
XML_OUT_DIR = DATA_DIR / "claims_xml"

BUYER_DEFAULT = {
    "name": "杭州云栖智能科技有限公司",
    "tax_id": "91330106MA2H8XQK3T",
}

# 20 份单据完整定义
RAW_CASES = [
    # ---------------- 1. PASS (5 张) ----------------
    {
        "claim": {
            "claim_id": "H-01",
            "submitted_at": "2026-04-20",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1001",
                "name": "张强",
                "level": "staff",
                "department": "研发中心",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "北京",
                "start_date": "2026-04-12",
                "end_date": "2026-04-14",
                "purpose": "赴北京参加全国信创云计算技术研讨会及政企客户对接",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "960.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "汉庭酒店北京中关村店标准间2晚",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "出差3天伙食补助，100元/天",
                },
                {
                    "line_id": "L3",
                    "category": "local_transport",
                    "amount": "240.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "出差3天市内交通费，80元/天",
                },
            ],
            "claimed_total": "1500.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-01/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-01",
            "expected_status": "PASS",
            "expected_rule_ids": [],
            "expected_clause_ids": [],
            "injected_defect": "NONE",
            "rationale": "北京其他人员住宿上限 500 元/天，2 晚上限 1000 元，申报 960 元（480 元/天）未超标；伙食补助 3 天 300 元、市内交通 3 天 240 元均符合包干标准；单据合规通过。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-01/A1.xml",
                "invoice_number": "26110000000000000101",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-04-14",
                "issuer": "刘敏",
                "seller": {
                    "name": "北京中关村紫金数码大酒店有限公司",
                    "tax_id": "91110108MA003ABC11",
                },
                "items": [
                    {
                        "name": "*住宿服务*住宿费",
                        "spec": "标准间",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "452.83",
                        "amount": "905.66",
                        "tax_rate": "0.06",
                        "tax_amount": "54.34",
                    }
                ],
                "totals": {
                    "amount_without_tax": "905.66",
                    "tax_amount": "54.34",
                    "total": "960.00",
                },
                "remark": "入住日期：2026-04-12至2026-04-14",
            }
        ],
    },
    {
        "claim": {
            "claim_id": "H-02",
            "submitted_at": "2026-05-25",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1002",
                "name": "李明远",
                "level": "director",
                "department": "市场运营部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "深圳",
                "start_date": "2026-05-18",
                "end_date": "2026-05-20",
                "purpose": "赴深圳商汤科技洽谈战略合作与联合解决方案签约",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "1060.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "科技园智选假日酒店大床房2晚",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "出差3天伙食补助",
                },
                {
                    "line_id": "L3",
                    "category": "local_transport",
                    "amount": "240.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "出差3天市内交通费",
                },
            ],
            "claimed_total": "1600.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-02/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-02",
            "expected_status": "PASS",
            "expected_rule_ids": [],
            "expected_clause_ids": [],
            "injected_defect": "NONE",
            "rationale": "深圳司局级住宿上限 550 元/天，2 晚上限 1100 元，实际报销 1060 元（530 元/天）合规；各项包干符合规定，发票要素完整。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-02/A1.xml",
                "invoice_number": "26440300000000000102",
                "invoice_type": "电子发票（增值税专用发票）",
                "issue_date": "2026-05-20",
                "issuer": "陈丽",
                "seller": {
                    "name": "深圳南山科技园智选假日酒店有限公司",
                    "tax_id": "91440300MA5DFK2290",
                },
                "items": [
                    {
                        "name": "*住宿服务*客房房费",
                        "spec": "大床房",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "500.00",
                        "amount": "1000.00",
                        "tax_rate": "0.06",
                        "tax_amount": "60.00",
                    }
                ],
                "totals": {
                    "amount_without_tax": "1000.00",
                    "tax_amount": "60.00",
                    "total": "1060.00",
                },
                "remark": "",
            }
        ],
    },
    {
        "claim": {
            "claim_id": "H-03",
            "submitted_at": "2026-06-18",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1003",
                "name": "周建华",
                "level": "minister",
                "department": "战略发展委员会",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "成都",
                "start_date": "2026-06-10",
                "end_date": "2026-06-12",
                "purpose": "赴成都参加数字中国西部高峰论坛并出席闭门理事会",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "1700.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "锦江宾馆普通套间2晚",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "出差3天伙食补助",
                },
                {
                    "line_id": "L3",
                    "category": "local_transport",
                    "amount": "240.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "出差3天市内交通费",
                },
            ],
            "claimed_total": "2240.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-03/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-03",
            "expected_status": "PASS",
            "expected_rule_ids": [],
            "expected_clause_ids": [],
            "injected_defect": "NONE",
            "rationale": "成都部级住宿上限 900 元/天，2 晚上限 1800 元，申报 1700 元（850 元/天）合规；包干标准符合规定；无违规缺陷。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-03/A1.xml",
                "invoice_number": "26510100000000000103",
                "invoice_type": "电子发票（增值税专用发票）",
                "issue_date": "2026-06-12",
                "issuer": "郭小芳",
                "seller": {
                    "name": "四川锦江宾馆有限责任公司",
                    "tax_id": "91510100MA62K9L221",
                },
                "items": [
                    {
                        "name": "*住宿服务*套房住宿费",
                        "spec": "普通套间",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "801.89",
                        "amount": "1603.78",
                        "tax_rate": "0.06",
                        "tax_amount": "96.22",
                    }
                ],
                "totals": {
                    "amount_without_tax": "1603.78",
                    "tax_amount": "96.22",
                    "total": "1700.00",
                },
                "remark": "",
            }
        ],
    },
    {
        # 看起来超标但实际合规：淡旺季城市（青岛）8月旺季上浮标准
        "claim": {
            "claim_id": "H-04",
            "submitted_at": "2026-08-22",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1004",
                "name": "赵雪",
                "level": "staff",
                "department": "客户交付部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "青岛",
                "start_date": "2026-08-15",
                "end_date": "2026-08-17",
                "purpose": "赴青岛海尔工业互联网基地进行系统现场联调与交付测试",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "860.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "青岛海景大酒店标准间2晚（旺季）",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "出差3天伙食补助",
                },
                {
                    "line_id": "L3",
                    "category": "local_transport",
                    "amount": "240.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "出差3天市内交通费",
                },
            ],
            "claimed_total": "1400.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-04/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-04",
            "expected_status": "PASS",
            "expected_rule_ids": [],
            "expected_clause_ids": [],
            "injected_defect": "NONE",
            "rationale": "青岛 8 月处于旺季（7-9月），其他人员住宿上限按 §497-02 上浮至 450 元/天；2 晚共 860 元（430 元/天），虽超淡季 380 元标准但完全符合旺季限额，判定合规通过。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-04/A1.xml",
                "invoice_number": "26370200000000000104",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-08-17",
                "issuer": "孙悦",
                "seller": {
                    "name": "青岛市南浮山所海景大酒店有限公司",
                    "tax_id": "91370202MA3CF99L81",
                },
                "items": [
                    {
                        "name": "*住宿服务*客房房费",
                        "spec": "海景标间",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "405.66",
                        "amount": "811.32",
                        "tax_rate": "0.06",
                        "tax_amount": "48.68",
                    }
                ],
                "totals": {
                    "amount_without_tax": "811.32",
                    "tax_amount": "48.68",
                    "total": "860.00",
                },
                "remark": "",
            }
        ],
    },
    {
        # 看起来超标但实际合规：禁报词豁免上下文（发票名含“客运门票”，命中运输豁免）
        "claim": {
            "claim_id": "H-05",
            "submitted_at": "2026-07-10",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1005",
                "name": "孙博",
                "level": "staff",
                "department": "交付中心",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "南京",
                "start_date": "2026-07-06",
                "end_date": "2026-07-07",
                "purpose": "赴南京南瑞继保电气进行电力监控模块现场巡检",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "350.00",
                    "nights": 1,
                    "attachment_ids": ["A1"],
                    "note": "南京江宁百家湖智选假日酒店1晚",
                },
                {
                    "line_id": "L2",
                    "category": "intercity_transport",
                    "amount": "150.00",
                    "attachment_ids": ["A2"],
                    "note": "高铁二等座车票（发票品名含客运门票）",
                },
                {
                    "line_id": "L3",
                    "category": "meal_allowance",
                    "amount": "200.00",
                    "days": 2,
                    "attachment_ids": [],
                    "note": "2天伙食补助",
                },
                {
                    "line_id": "L4",
                    "category": "local_transport",
                    "amount": "160.00",
                    "days": 2,
                    "attachment_ids": [],
                    "note": "2天市内交通费",
                },
            ],
            "claimed_total": "860.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-05/A1.xml"},
                {"att_id": "A2", "kind": "einvoice_xml", "file": "claims_xml/H-05/A2.xml"},
            ],
        },
        "gold": {
            "claim_id": "H-05",
            "expected_status": "PASS",
            "expected_rule_ids": [],
            "expected_clause_ids": [],
            "injected_defect": "NONE",
            "rationale": "各项费用均在标准限额内；发票 A2 品名虽出现'门票'，但带有'铁路客运'与'旅客运输'上下文，命中 forbidden_items 豁免规则，全单合规通过。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-05/A1.xml",
                "invoice_number": "26320100000000000105",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-07-07",
                "issuer": "周芳",
                "seller": {
                    "name": "南京江宁百家湖智选假日酒店有限公司",
                    "tax_id": "91320115MA1T7K9920",
                },
                "items": [
                    {
                        "name": "*住宿服务*客房费",
                        "spec": "大床房",
                        "unit": "天",
                        "quantity": 1,
                        "unit_price": "330.19",
                        "amount": "330.19",
                        "tax_rate": "0.06",
                        "tax_amount": "19.81",
                    }
                ],
                "totals": {
                    "amount_without_tax": "330.19",
                    "tax_amount": "19.81",
                    "total": "350.00",
                },
                "remark": "",
            },
            {
                "file": "claims_xml/H-05/A2.xml",
                "invoice_number": "26320100000000000205",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-07-06",
                "issuer": "铁路客票系统",
                "seller": {
                    "name": "中国铁路上海局集团有限公司南京南站",
                    "tax_id": "91320100MA1MXKL881",
                },
                "items": [
                    {
                        "name": "*旅客运输服务*铁路客运车票（乘车门票）",
                        "spec": "二等座",
                        "unit": "张",
                        "quantity": 1,
                        "unit_price": "137.61",
                        "amount": "137.61",
                        "tax_rate": "0.09",
                        "tax_amount": "12.39",
                    }
                ],
                "totals": {
                    "amount_without_tax": "137.61",
                    "tax_amount": "12.39",
                    "total": "150.00",
                },
                "remark": "",
            },
        ],
    },
    # ---------------- 2. 硬规则拦截 BLOCK (10 张) ----------------
    {
        # R1: 票据自身算术不平（不含税 + 税额 != 价税合计）
        "claim": {
            "claim_id": "H-06",
            "submitted_at": "2026-04-25",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1006",
                "name": "刘洋",
                "level": "staff",
                "department": "售前技术部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "武汉",
                "start_date": "2026-04-18",
                "end_date": "2026-04-20",
                "purpose": "赴武汉华中科技大学国家重点实验室交流科研合作项目",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "700.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "光谷凯悦酒店2晚",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助",
                },
            ],
            "claimed_total": "1000.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-06/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-06",
            "expected_status": "BLOCK",
            "expected_rule_ids": ["R1"],
            "expected_clause_ids": ["ENT-09", "531-24"],
            "injected_defect": "TAX_SUM_MISMATCH",
            "rationale": "发票 A1 不含税金额 641.51 元加税额 38.49 元计算为 680.00 元，与价税合计 700.00 元存在算术不平（相差 20.00 元），依据 §ENT-09 及 §531-24 视为无效票据予以拦截。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-06/A1.xml",
                "invoice_number": "26420100000000000106",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-04-20",
                "issuer": "张伟",
                "seller": {
                    "name": "武汉光谷凯悦大酒店有限公司",
                    "tax_id": "91420100MA4K189022",
                },
                "items": [
                    {
                        "name": "*住宿服务*客房费",
                        "spec": "大床房",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "320.75",
                        "amount": "641.51",
                        "tax_rate": "0.06",
                        "tax_amount": "38.49",
                    }
                ],
                "totals": {
                    "amount_without_tax": "641.51",
                    "tax_amount": "38.49",
                    "total": "700.00",  # 641.51 + 38.49 = 680.00 != 700.00
                },
                "remark": "",
            }
        ],
    },
    {
        # R2: 报销金额与附件不符（申报 900.00，发票只有 750.00）
        "claim": {
            "claim_id": "H-07",
            "submitted_at": "2026-05-18",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1007",
                "name": "陈晨",
                "level": "staff",
                "department": "运维工程部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "广州",
                "start_date": "2026-05-12",
                "end_date": "2026-05-14",
                "purpose": "赴广州白云区电信机房进行核心网络节点割接升级",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "900.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "广州白云宾馆2晚住宿",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助",
                },
            ],
            "claimed_total": "1200.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-07/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-07",
            "expected_status": "BLOCK",
            "expected_rule_ids": ["R2"],
            "expected_clause_ids": ["531-23", "531-25"],
            "injected_defect": "AMOUNT_MISMATCH_WITH_ATTACHMENT",
            "rationale": "住宿费申报金额 900.00 元与附件发票 A1 价税合计 750.00 元不符，虚增申报 150.00 元，依据 §531-23 及 §531-25 差旅费须据实报销，予以拦截。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-07/A1.xml",
                "invoice_number": "26440100000000000107",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-05-14",
                "issuer": "林丽",
                "seller": {
                    "name": "广州白云宾馆股份有限公司",
                    "tax_id": "91440101MA59A76541",
                },
                "items": [
                    {
                        "name": "*住宿服务*住宿费",
                        "spec": "大床房",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "353.77",
                        "amount": "707.54",
                        "tax_rate": "0.06",
                        "tax_amount": "42.46",
                    }
                ],
                "totals": {
                    "amount_without_tax": "707.54",
                    "tax_amount": "42.46",
                    "total": "750.00",  # 申报 900.00，发票只有 750.00
                },
                "remark": "",
            }
        ],
    },
    {
        # R3: 同一发票号码重复提交
        "claim": {
            "claim_id": "H-08",
            "submitted_at": "2026-06-20",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1008",
                "name": "王晓峰",
                "level": "staff",
                "department": "解决方案部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "西安",
                "start_date": "2026-06-15",
                "end_date": "2026-06-17",
                "purpose": "赴西安交大科技园进行智慧校园项目技术对接会",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "650.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "西安宾馆住宿费第一期",
                },
                {
                    "line_id": "L2",
                    "category": "hotel",
                    "amount": "650.00",
                    "nights": 2,
                    "attachment_ids": ["A2"],
                    "note": "西安宾馆住宿费第二期（重复使用同张发票）",
                },
                {
                    "line_id": "L3",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助",
                },
            ],
            "claimed_total": "1600.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-08/A1.xml"},
                {"att_id": "A2", "kind": "einvoice_xml", "file": "claims_xml/H-08/A2.xml"},
            ],
        },
        "gold": {
            "claim_id": "H-08",
            "expected_status": "BLOCK",
            "expected_rule_ids": ["R3"],
            "expected_clause_ids": ["ENT-07", "531-29"],
            "injected_defect": "DUPLICATE_INVOICE",
            "rationale": "报销单中附件 A1 与 A2 采用完全相同的发票号码 26610100000000000108 重复报销，依据 §ENT-07 同一发票只允许报销一次及 §531-29 严禁虚报冒领差旅费，予以拦截。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-08/A1.xml",
                "invoice_number": "26610100000000000108",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-06-17",
                "issuer": "马超",
                "seller": {
                    "name": "西安宾馆有限责任公司",
                    "tax_id": "91610103MA6T789011",
                },
                "items": [
                    {
                        "name": "*住宿服务*房费",
                        "spec": "标间",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "306.60",
                        "amount": "613.21",
                        "tax_rate": "0.06",
                        "tax_amount": "36.79",
                    }
                ],
                "totals": {
                    "amount_without_tax": "613.21",
                    "tax_amount": "36.79",
                    "total": "650.00",
                },
                "remark": "",
            },
            {
                "file": "claims_xml/H-08/A2.xml",
                "invoice_number": "26610100000000000108",  # 重复发票号
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-06-17",
                "issuer": "马超",
                "seller": {
                    "name": "西安宾馆有限责任公司",
                    "tax_id": "91610103MA6T789011",
                },
                "items": [
                    {
                        "name": "*住宿服务*房费",
                        "spec": "标间",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "306.60",
                        "amount": "613.21",
                        "tax_rate": "0.06",
                        "tax_amount": "36.79",
                    }
                ],
                "totals": {
                    "amount_without_tax": "613.21",
                    "tax_amount": "36.79",
                    "total": "650.00",
                },
                "remark": "",
            },
        ],
    },
    {
        # R4: 票据日期不在出差期间（出差7-10至7-12，开票7-28）
        "claim": {
            "claim_id": "H-09",
            "submitted_at": "2026-08-02",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1009",
                "name": "黄海",
                "level": "staff",
                "department": "大数据部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "深圳",
                "start_date": "2026-07-10",
                "end_date": "2026-07-12",
                "purpose": "赴腾讯滨海大厦开展多源数据融合架构联合方案测试",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "800.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "深圳南山智选酒店2晚",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助",
                },
            ],
            "claimed_total": "1100.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-09/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-09",
            "expected_status": "BLOCK",
            "expected_rule_ids": ["R4"],
            "expected_clause_ids": ["531-03"],
            "injected_defect": "INVOICE_DATE_OUT_OF_TRIP",
            "rationale": "出差期间为 2026-07-10 至 2026-07-12，住宿发票 A1 开票日期为 2026-07-28，超出行程及前后1天容差范围，依据 §531-03 差旅费必须为临时出差期间发生，予以拦截。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-09/A1.xml",
                "invoice_number": "26440300000000000109",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-07-28",  # 超过行程
                "issuer": "赵军",
                "seller": {
                    "name": "深圳南山智选酒店有限公司",
                    "tax_id": "91440300MA5EX77890",
                },
                "items": [
                    {
                        "name": "*住宿服务*住宿费",
                        "spec": "商务单间",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "377.36",
                        "amount": "754.72",
                        "tax_rate": "0.06",
                        "tax_amount": "45.28",
                    }
                ],
                "totals": {
                    "amount_without_tax": "754.72",
                    "tax_amount": "45.28",
                    "total": "800.00",
                },
                "remark": "",
            }
        ],
    },
    {
        # R5: 住宿超限额无说明（北京 staff 限额 500/天，2晚报 1280）
        "claim": {
            "claim_id": "H-10",
            "submitted_at": "2026-09-14",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1010",
                "name": "林浩",
                "level": "staff",
                "department": "基础架构部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "北京",
                "start_date": "2026-09-08",
                "end_date": "2026-09-10",
                "purpose": "赴北京参与工信部信息技术应用创新标准研讨会",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "1280.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "北京金融街威斯汀大酒店2晚",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助",
                },
            ],
            "claimed_total": "1580.00",
            "explanation": "",  # 无书面说明
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-10/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-10",
            "expected_status": "BLOCK",
            "expected_rule_ids": ["R5"],
            "expected_clause_ids": ["497-03", "531-14"],
            "injected_defect": "HOTEL_OVER_LIMIT_NO_EXPLANATION",
            "rationale": "北京其他人员住宿上限 500 元/天，2 晚上限 1000.00 元，实际报销 1280.00 元超标 280.00 元且未附说明，依据 §497-03、§531-14 及 §ENT-05 予以拦截。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-10/A1.xml",
                "invoice_number": "26110000000000000110",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-09-10",
                "issuer": "李晓",
                "seller": {
                    "name": "北京金融街威斯汀大酒店有限公司",
                    "tax_id": "91110102MA012CDE33",
                },
                "items": [
                    {
                        "name": "*住宿服务*客房费",
                        "spec": "大床房",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "603.77",
                        "amount": "1207.55",
                        "tax_rate": "0.06",
                        "tax_amount": "72.45",
                    }
                ],
                "totals": {
                    "amount_without_tax": "1207.55",
                    "tax_amount": "72.45",
                    "total": "1280.00",
                },
                "remark": "",
            }
        ],
    },
    {
        # R6: 伙食补助超包干标准（重庆 3 天按 150/天报了 450，标准 100/天，上限 300）
        "claim": {
            "claim_id": "H-11",
            "submitted_at": "2026-08-25",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1011",
                "name": "郑杰",
                "level": "staff",
                "department": "质量测试部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "重庆",
                "start_date": "2026-08-20",
                "end_date": "2026-08-22",
                "purpose": "赴重庆长安汽车全球研发中心进行车载智能座舱实车测试",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "700.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "重庆解放碑智选假日酒店2晚",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "450.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助（按150元/天申报）",
                },
                {
                    "line_id": "L3",
                    "category": "local_transport",
                    "amount": "240.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天市内交通费",
                },
            ],
            "claimed_total": "1390.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-11/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-11",
            "expected_status": "BLOCK",
            "expected_rule_ids": ["R6"],
            "expected_clause_ids": ["531-16", "ENT-08"],
            "injected_defect": "MEAL_ALLOWANCE_OVER_LIMIT",
            "rationale": "出差重庆自然天数 3 天，按 §531-16 及 §ENT-08 伙食补助包干标准为 100 元/天（上限 300.00 元），申报 450.00 元超标 150.00 元，超支部分不予报销。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-11/A1.xml",
                "invoice_number": "26500000000000000111",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-08-22",
                "issuer": "刘静",
                "seller": {
                    "name": "重庆解放碑智选假日酒店有限公司",
                    "tax_id": "91500103MA5U8XYZ44",
                },
                "items": [
                    {
                        "name": "*住宿服务*住宿费",
                        "spec": "标间",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "330.19",
                        "amount": "660.38",
                        "tax_rate": "0.06",
                        "tax_amount": "39.62",
                    }
                ],
                "totals": {
                    "amount_without_tax": "660.38",
                    "tax_amount": "39.62",
                    "total": "700.00",
                },
                "remark": "",
            }
        ],
    },
    {
        # R7: 发票抬头和税号错误（写成了上海公司）
        "claim": {
            "claim_id": "H-12",
            "submitted_at": "2026-06-28",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1012",
                "name": "郭威",
                "level": "director",
                "department": "商务拓展部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "上海",
                "start_date": "2026-06-22",
                "end_date": "2026-06-24",
                "purpose": "赴上海拜访中远海运集团洽谈智慧港口物流数字化项目",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "1100.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "陆家嘴禧玥酒店2晚",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助",
                },
            ],
            "claimed_total": "1400.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-12/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-12",
            "expected_status": "BLOCK",
            "expected_rule_ids": ["R7"],
            "expected_clause_ids": ["ENT-02", "531-24"],
            "injected_defect": "BUYER_INFO_MISMATCH",
            "rationale": "发票 A1 购买方名称为'上海云栖智能科技有限公司'、税号'91310115MA1H8XQK99'，与本公司名称及统一社会信用代码均不一致，依据 §ENT-02 及 §531-24 予以拦截。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-12/A1.xml",
                "invoice_number": "26310000000000000112",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-06-24",
                "issuer": "王欢",
                "buyer": {
                    "name": "上海云栖智能科技有限公司",
                    "tax_id": "91310115MA1H8XQK99",
                },
                "seller": {
                    "name": "上海陆家嘴禧玥酒店有限公司",
                    "tax_id": "91310115MA1K9JKL55",
                },
                "items": [
                    {
                        "name": "*住宿服务*房费",
                        "spec": "行政单间",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "518.87",
                        "amount": "1037.74",
                        "tax_rate": "0.06",
                        "tax_amount": "62.26",
                    }
                ],
                "totals": {
                    "amount_without_tax": "1037.74",
                    "tax_amount": "62.26",
                    "total": "1100.00",
                },
                "remark": "",
            }
        ],
    },
    {
        # R8: 含禁报品类（五粮液白酒）
        "claim": {
            "claim_id": "H-13",
            "submitted_at": "2026-07-28",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1013",
                "name": "周凯",
                "level": "staff",
                "department": "销售支持部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "成都",
                "start_date": "2026-07-22",
                "end_date": "2026-07-24",
                "purpose": "赴成都天府软件园配合川投数科开展项目联合投标",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "700.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "高新智选假日酒店2晚",
                },
                {
                    "line_id": "L2",
                    "category": "other",
                    "amount": "680.00",
                    "attachment_ids": ["A2"],
                    "note": "项目组投标封闭加班工作餐及饮品",
                },
                {
                    "line_id": "L3",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助",
                },
            ],
            "claimed_total": "1680.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-13/A1.xml"},
                {"att_id": "A2", "kind": "einvoice_xml", "file": "claims_xml/H-13/A2.xml"},
            ],
        },
        "gold": {
            "claim_id": "H-13",
            "expected_status": "BLOCK",
            "expected_rule_ids": ["R8"],
            "expected_clause_ids": ["ENT-03", "531-28"],
            "injected_defect": "FORBIDDEN_ITEM_ALCOHOL",
            "rationale": "发票 A2 明细中包含禁报品类'五粮液白酒'（金额 300.00 元），命中禁报词表酒类分类，依据 §ENT-03 及 §531-28 差旅期间严禁报销酒类，全单予以拦截。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-13/A1.xml",
                "invoice_number": "26510100000000000113",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-07-24",
                "issuer": "刘芳",
                "seller": {
                    "name": "成都高新智选假日酒店有限公司",
                    "tax_id": "91510100MA63XYZ102",
                },
                "items": [
                    {
                        "name": "*住宿服务*住宿费",
                        "spec": "标间",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "330.19",
                        "amount": "660.38",
                        "tax_rate": "0.06",
                        "tax_amount": "39.62",
                    }
                ],
                "totals": {
                    "amount_without_tax": "660.38",
                    "tax_amount": "39.62",
                    "total": "700.00",
                },
                "remark": "",
            },
            {
                "file": "claims_xml/H-13/A2.xml",
                "invoice_number": "26510100000000000213",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-07-23",
                "issuer": "李燕",
                "seller": {
                    "name": "成都大蓉和餐饮管理有限公司",
                    "tax_id": "91510107MA6CK78921",
                },
                "items": [
                    {
                        "name": "*餐饮服务*餐费",
                        "spec": "",
                        "unit": "份",
                        "quantity": 1,
                        "unit_price": "358.49",
                        "amount": "358.49",
                        "tax_rate": "0.06",
                        "tax_amount": "21.51",
                    },
                    {
                        "name": "*酒*五粮液白酒",
                        "spec": "500ml",
                        "unit": "瓶",
                        "quantity": 1,
                        "unit_price": "283.02",
                        "amount": "283.02",
                        "tax_rate": "0.06",
                        "tax_amount": "16.98",
                    },
                ],
                "totals": {
                    "amount_without_tax": "641.51",
                    "tax_amount": "38.49",
                    "total": "680.00",
                },
                "remark": "",
            },
        ],
    },
    {
        # R5: 淡旺季城市淡季出差超淡季限额（大连5月为淡季，限额350，报销410/天共820超限）
        "claim": {
            "claim_id": "H-14",
            "submitted_at": "2026-05-22",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1014",
                "name": "蒋敏",
                "level": "staff",
                "department": "旅游文创事业部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "大连",
                "start_date": "2026-05-15",
                "end_date": "2026-05-17",
                "purpose": "赴大连化物所交流智慧能源管控平台建设方案",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "820.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "大连一方城堡豪华精选酒店2晚",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助",
                },
            ],
            "claimed_total": "1120.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-14/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-14",
            "expected_status": "BLOCK",
            "expected_rule_ids": ["R5"],
            "expected_clause_ids": ["497-03", "531-14"],
            "injected_defect": "HOTEL_OVER_LIMIT_OFF_PEAK",
            "rationale": "大连 5 月处于淡季（旺季为 7-9 月），其他人员执行淡季上限 350 元/天，2 晚上限 700.00 元；实际报销 820.00 元（410 元/天）超出上限 120.00 元且无说明，依据 §497-03、§531-14 予以拦截。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-14/A1.xml",
                "invoice_number": "26210200000000000114",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-05-17",
                "issuer": "张海",
                "seller": {
                    "name": "大连一方城堡豪华精选酒店有限公司",
                    "tax_id": "91210200MA0Q8DEF66",
                },
                "items": [
                    {
                        "name": "*住宿服务*客房费",
                        "spec": "海景大床房",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "386.79",
                        "amount": "773.58",
                        "tax_rate": "0.06",
                        "tax_amount": "46.42",
                    }
                ],
                "totals": {
                    "amount_without_tax": "773.58",
                    "tax_amount": "46.42",
                    "total": "820.00",
                },
                "remark": "",
            }
        ],
    },
    {
        # 双缺陷：R4 票据日期超期 + R7 税号错误
        "claim": {
            "claim_id": "H-15",
            "submitted_at": "2026-04-28",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1015",
                "name": "钱学文",
                "level": "director",
                "department": "安全工程部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "西安",
                "start_date": "2026-04-05",
                "end_date": "2026-04-07",
                "purpose": "赴国家网络安全人才与创新基地参加网络靶场攻防演练",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "900.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "西安曲江智选假日酒店2晚",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助",
                },
            ],
            "claimed_total": "1200.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-15/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-15",
            "expected_status": "BLOCK",
            "expected_rule_ids": ["R4", "R7"],
            "expected_clause_ids": ["531-03", "ENT-02", "531-24"],
            "injected_defect": "DATE_OUT_OF_TRIP_AND_BUYER_TAXID_WRONG",
            "rationale": "发票 A1 开票日期 2026-04-25 超出出差期间及容差（违反 §531-03），且购买方税号 91330106MA2H8XQK88 与公司信用代码不一致（违反 §ENT-02、§531-24），同时触发 R4 与 R7 双重拦截。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-15/A1.xml",
                "invoice_number": "26610100000000000115",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-04-25",  # 晚于出差结束日期 18 天
                "buyer": {
                    "name": "杭州云栖智能科技有限公司",
                    "tax_id": "91330106MA2H8XQK88",  # 错误税号
                },
                "issuer": "杨敏",
                "seller": {
                    "name": "西安曲江智选假日酒店有限公司",
                    "tax_id": "91610113MA6X9YZA77",
                },
                "items": [
                    {
                        "name": "*住宿服务*房费",
                        "spec": "高级房",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "424.53",
                        "amount": "849.06",
                        "tax_rate": "0.06",
                        "tax_amount": "50.94",
                    }
                ],
                "totals": {
                    "amount_without_tax": "849.06",
                    "tax_amount": "50.94",
                    "total": "900.00",
                },
                "remark": "",
            }
        ],
    },
    # ---------------- 3. 软规则预警 WARN (3 张) ----------------
    {
        # S1: 超标但附书面说明
        "claim": {
            "claim_id": "H-16",
            "submitted_at": "2026-11-12",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1016",
                "name": "冯睿",
                "level": "staff",
                "department": "智能硬件部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "上海",
                "start_date": "2026-11-05",
                "end_date": "2026-11-07",
                "purpose": "赴上海国家会展中心进博会技术装备展区进行新一代边缘计算盒现场布展",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "1360.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "国家会展中心智选假日酒店2晚（进博会特价）",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助",
                },
                {
                    "line_id": "L3",
                    "category": "local_transport",
                    "amount": "240.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天市内交通费",
                },
            ],
            "claimed_total": "1900.00",
            "explanation": "进博会期间国家会展中心周边5公里内酒店普遍满房，协议酒店房费临时上调，经分管副总裁邮件审批同意按680元/天实报实销，附审批邮件及周边酒店房态截图。",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-16/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-16",
            "expected_status": "WARN",
            "expected_rule_ids": ["S1"],
            "expected_clause_ids": ["ENT-05"],
            "injected_defect": "HOTEL_OVER_LIMIT_WITH_EXPLANATION",
            "rationale": "上海其他人员住宿上限 500 元/天，2 晚上限 1000.00 元，申报 1360.00 元超标 360.00 元；但已附进博会期间房费上涨书面说明及领导审批，依据 §ENT-05 给予 WARN 转人工判断说明是否成立。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-16/A1.xml",
                "invoice_number": "26310000000000000116",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-11-07",
                "issuer": "沈芳",
                "seller": {
                    "name": "上海绿地国家会展中心酒店有限公司",
                    "tax_id": "91310118MA1JL78933",
                },
                "items": [
                    {
                        "name": "*住宿服务*展会客房费",
                        "spec": "标准间",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "641.51",
                        "amount": "1283.02",
                        "tax_rate": "0.06",
                        "tax_amount": "76.98",
                    }
                ],
                "totals": {
                    "amount_without_tax": "1283.02",
                    "tax_amount": "76.98",
                    "total": "1360.00",
                },
                "remark": "",
            }
        ],
    },
    {
        # S2: 事由过于笼统（出差事由仅填写“出差”）
        "claim": {
            "claim_id": "H-17",
            "submitted_at": "2026-05-26",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1017",
                "name": "韩磊",
                "level": "staff",
                "department": "市场拓展部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "北京",
                "start_date": "2026-05-20",
                "end_date": "2026-05-22",
                "purpose": "出差",  # 过于笼统
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "950.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "全季酒店北京中关村店2晚",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助",
                },
                {
                    "line_id": "L3",
                    "category": "local_transport",
                    "amount": "240.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天市内交通费",
                },
            ],
            "claimed_total": "1490.00",
            "explanation": "",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-17/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-17",
            "expected_status": "WARN",
            "expected_rule_ids": ["S2"],
            "expected_clause_ids": ["531-04"],
            "injected_defect": "VAGUE_PURPOSE",
            "rationale": "出差事由仅填写'出差'两字，依据 §531-04'严禁无实质内容、无明确公务目的的差旅活动'，事由过于笼统缺少明确公务活动与走访单位，软规则触发 S2 给予 WARN 提示补充说明。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-17/A1.xml",
                "invoice_number": "26110000000000000117",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-05-22",
                "issuer": "马静",
                "seller": {
                    "name": "全季酒店（北京中关村店）有限公司",
                    "tax_id": "91110108MA005GHI88",
                },
                "items": [
                    {
                        "name": "*住宿服务*客房费",
                        "spec": "大床房",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "448.11",
                        "amount": "896.23",
                        "tax_rate": "0.06",
                        "tax_amount": "53.77",
                    }
                ],
                "totals": {
                    "amount_without_tax": "896.23",
                    "tax_amount": "53.77",
                    "total": "950.00",
                },
                "remark": "",
            }
        ],
    },
    {
        # S4: 超过30天未报销（出差结束3-4，提交日期4-20，间隔47天）
        "claim": {
            "claim_id": "H-18",
            "submitted_at": "2026-04-20",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1018",
                "name": "董明",
                "level": "staff",
                "department": "交付运维部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "武汉",
                "start_date": "2026-03-02",
                "end_date": "2026-03-04",
                "purpose": "赴武汉烽火通信进行光传输设备协议接口紧急故障排查",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "660.00",
                    "nights": 2,
                    "attachment_ids": ["A1"],
                    "note": "光谷智选假日酒店2晚",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "300.00",
                    "days": 3,
                    "attachment_ids": [],
                    "note": "3天伙食补助",
                },
            ],
            "claimed_total": "960.00",
            "explanation": "出差结束后连续驻场客户项目封闭开发，未能及时在30日内提单，现申请补报。",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-18/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-18",
            "expected_status": "WARN",
            "expected_rule_ids": ["S4"],
            "expected_clause_ids": ["ENT-01"],
            "injected_defect": "SUBMISSION_TIMEOUT",
            "rationale": "出差于 2026-03-04 结束，2026-04-20 提交，间隔 47 个自然日，超过 §ENT-01 规定的 30 个自然日提交时限；软规则触发 S4 给予 WARN 提示需部门负责人确认。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-18/A1.xml",
                "invoice_number": "26420100000000000118",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-03-04",
                "issuer": "陈刚",
                "seller": {
                    "name": "武汉光谷智选假日酒店有限公司",
                    "tax_id": "91420100MA4L990011",
                },
                "items": [
                    {
                        "name": "*住宿服务*住宿费",
                        "spec": "单人间",
                        "unit": "天",
                        "quantity": 2,
                        "unit_price": "311.32",
                        "amount": "622.64",
                        "tax_rate": "0.06",
                        "tax_amount": "37.36",
                    }
                ],
                "totals": {
                    "amount_without_tax": "622.64",
                    "tax_amount": "37.36",
                    "total": "660.00",
                },
                "remark": "",
            }
        ],
    },
    # ---------------- 4. 制度歧义人工复核 HUMAN_REVIEW (2 张) ----------------
    {
        # 歧义 1: 跨年出差行程与发票时限冲突（行程 2025-12-30 至 2026-01-04，发票含 2025-12-29 车票，提交于 2026-01-20，是否受 1月15日限制）
        "claim": {
            "claim_id": "H-19",
            "submitted_at": "2026-01-20",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1019",
                "name": "谭德明",
                "level": "director",
                "department": "政企事业部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "北京",
                "start_date": "2025-12-30",
                "end_date": "2026-01-04",
                "purpose": "赴北京财政部金财工程推进办参加跨年度财税信息化总结与新系统部署会",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "hotel",
                    "amount": "3100.00",
                    "nights": 5,
                    "attachment_ids": ["A1"],
                    "note": "北京金融街丽思卡尔顿酒店5晚住宿",
                },
                {
                    "line_id": "L2",
                    "category": "intercity_transport",
                    "amount": "560.00",
                    "attachment_ids": ["A2"],
                    "note": "杭州东至北京南高铁二等座车票（2025-12-29购票开票）",
                },
                {
                    "line_id": "L3",
                    "category": "meal_allowance",
                    "amount": "600.00",
                    "days": 6,
                    "attachment_ids": [],
                    "note": "出差6天伙食补助",
                },
            ],
            "claimed_total": "4260.00",
            "explanation": "跨年公务出差，2025-12-30出发，2026-01-04返回。出发车票为2025年度开具，出差结束后按期提报。",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-19/A1.xml"},
                {"att_id": "A2", "kind": "einvoice_xml", "file": "claims_xml/H-19/A2.xml"},
            ],
        },
        "gold": {
            "claim_id": "H-19",
            "expected_status": "HUMAN_REVIEW",
            "expected_rule_ids": [],
            "expected_clause_ids": ["ENT-01", "531-03"],
            "injected_defect": "CROSS_YEAR_TRIP_AMBIGUITY",
            "rationale": "行程为 2025-12-30 至 2026-01-04 跨年出差，出发车票为 2025-12-29 开具，报销于 2026-01-20 提交。§ENT-01 规定'12月出差次年1月15日前提交可予报销'，但未明确跨年连贯行程中上一年度发票是否受1月15日限制；系统无法判定应作为跨年票据拦截还是当期费用，转 HUMAN_REVIEW 人工裁定。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-19/A1.xml",
                "invoice_number": "26110000000000000119",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-01-04",
                "issuer": "孙洁",
                "seller": {
                    "name": "北京金融街丽思卡尔顿酒店有限公司",
                    "tax_id": "91110102MA001RITZ1",
                },
                "items": [
                    {
                        "name": "*住宿服务*客房房费",
                        "spec": "行政客房",
                        "unit": "天",
                        "quantity": 5,
                        "unit_price": "584.91",
                        "amount": "2924.53",
                        "tax_rate": "0.06",
                        "tax_amount": "175.47",
                    }
                ],
                "totals": {
                    "amount_without_tax": "2924.53",
                    "tax_amount": "175.47",
                    "total": "3100.00",
                },
                "remark": "",
            },
            {
                "file": "claims_xml/H-19/A2.xml",
                "invoice_number": "25330100000000000120",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2025-12-29",
                "issuer": "中国铁路客户服务中心",
                "seller": {
                    "name": "中国铁路上海局集团有限公司杭州客运段",
                    "tax_id": "91330100MA27HSR011",
                },
                "items": [
                    {
                        "name": "*旅客运输服务*铁路电子客票",
                        "spec": "二等座",
                        "unit": "张",
                        "quantity": 1,
                        "unit_price": "513.76",
                        "amount": "513.76",
                        "tax_rate": "0.09",
                        "tax_amount": "46.24",
                    }
                ],
                "totals": {
                    "amount_without_tax": "513.76",
                    "tax_amount": "46.24",
                    "total": "560.00",
                },
                "remark": "",
            },
        ],
    },
    {
        # 歧义 2: 零住宿费出差与伙食/交通连带限制（住亲友家无住宿费，§531-25 规定无住宿发票不予报销交通与伙食，但本单为真实节约无支出）
        "claim": {
            "claim_id": "H-20",
            "submitted_at": "2026-06-21",
            "company": BUYER_DEFAULT,
            "employee": {
                "employee_id": "E1020",
                "name": "许静",
                "level": "staff",
                "department": "客户服务部",
            },
            "trip": {
                "origin_city": "杭州",
                "destination_city": "上海",
                "start_date": "2026-06-16",
                "end_date": "2026-06-17",
                "purpose": "赴上海为宝武钢铁提供呼叫中心智能客服系统现场实操培训",
            },
            "expense_lines": [
                {
                    "line_id": "L1",
                    "category": "intercity_transport",
                    "amount": "146.00",
                    "attachment_ids": ["A1"],
                    "note": "杭州东至上海虹桥往返高铁二等座",
                },
                {
                    "line_id": "L2",
                    "category": "meal_allowance",
                    "amount": "200.00",
                    "days": 2,
                    "attachment_ids": [],
                    "note": "出差2天伙食补助",
                },
                {
                    "line_id": "L3",
                    "category": "local_transport",
                    "amount": "160.00",
                    "days": 2,
                    "attachment_ids": [],
                    "note": "出差2天市内交通费",
                },
            ],
            "claimed_total": "506.00",
            "explanation": "出差2天1晚，夜间借宿于上海亲属家中，未产生任何住宿费用，故未开具住宿费发票，仅申报往返高铁及按天包干补助。",
            "attachments": [
                {"att_id": "A1", "kind": "einvoice_xml", "file": "claims_xml/H-20/A1.xml"}
            ],
        },
        "gold": {
            "claim_id": "H-20",
            "expected_status": "HUMAN_REVIEW",
            "expected_rule_ids": [],
            "expected_clause_ids": ["531-25", "ENT-08"],
            "injected_defect": "NO_HOTEL_INVOICE_AMBIGUITY",
            "rationale": "员工出差 2 天 1 晚借宿亲属处未产生住宿费，仅申报交通与包干伙食补助。§531-25 规定'实际发生住宿而无住宿发票的不得报销交通与伙食'，与员工节约开支住亲友家（非隐瞒无票消费）在制度语义上产生冲突，规则无法自动定性，转 HUMAN_REVIEW 人工审批。",
        },
        "xml_cases": [
            {
                "file": "claims_xml/H-20/A1.xml",
                "invoice_number": "26310000000000000121",
                "invoice_type": "电子发票（普通发票）",
                "issue_date": "2026-06-16",
                "issuer": "中国铁路客户服务中心",
                "seller": {
                    "name": "中国铁路上海局集团有限公司上海虹桥站",
                    "tax_id": "91310112MA1GB65431",
                },
                "items": [
                    {
                        "name": "*旅客运输服务*铁路客运车票",
                        "spec": "二等座",
                        "unit": "张",
                        "quantity": 2,
                        "unit_price": "66.97",
                        "amount": "133.94",
                        "tax_rate": "0.09",
                        "tax_amount": "12.06",
                    }
                ],
                "totals": {
                    "amount_without_tax": "133.94",
                    "tax_amount": "12.06",
                    "total": "146.00",
                },
                "remark": "",
            }
        ],
    },
]


def render_all() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    XML_OUT_DIR.mkdir(parents=True, exist_ok=True)

    claims_lines: list[str] = []
    gold_lines: list[str] = []
    xml_count = 0

    for item in RAW_CASES:
        claim = item["claim"]
        gold = item["gold"]
        xml_cases = item.get("xml_cases", [])

        # 1. 渲染该单的所有 XML 附件
        for xc in xml_cases:
            xml_str = build_xml(xc, claim["company"])
            target_path = DATA_DIR / xc["file"]
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(xml_str, encoding="utf-8")
            xml_count += 1

        # 2. 收集 JSONL
        claims_lines.append(json.dumps(claim, ensure_ascii=False))
        gold_lines.append(json.dumps(gold, ensure_ascii=False))

    CLAIMS_OUT.write_text("\n".join(claims_lines) + "\n", encoding="utf-8")
    GOLD_OUT.write_text("\n".join(gold_lines) + "\n", encoding="utf-8")

    # 统计信息
    from collections import Counter

    statuses = Counter(c["gold"]["expected_status"] for c in RAW_CASES)
    cities = {c["claim"]["trip"]["destination_city"] for c in RAW_CASES}
    levels = Counter(c["claim"]["employee"]["level"] for c in RAW_CASES)
    rules = Counter(
        r for c in RAW_CASES for r in c["gold"].get("expected_rule_ids", [])
    )

    print(f"成功生成 {len(RAW_CASES)} 份 held-out 评测单 -> {CLAIMS_OUT}")
    print(f"成功生成 {len(RAW_CASES)} 份金标答案 -> {GOLD_OUT}")
    print(f"成功渲染 {xml_count} 份数电票 XML -> {XML_OUT_DIR}")
    print(f"状态分布: {dict(statuses)}")
    print(f"覆盖城市 ({len(cities)} 个): {sorted(cities)}")
    print(f"职级分布: {dict(levels)}")
    print(f"规则分布: {dict(rules)}")


if __name__ == "__main__":
    render_all()
