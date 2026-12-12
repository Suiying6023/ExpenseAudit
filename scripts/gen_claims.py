"""生成 120 张报销单评测集——输入、答案、数电票附件。

**为什么这么写**

1. **判定口径只来自制度原文。** 本脚本不 import `src/expense_audit/rules/` 下任何东西
   （那些代码由另一个人独立实现），也从不读 `data/synthetic/_einvoice_cases.json`。
   每一条结论都能在 `data/policy/travel_policy_v2026.md`、
   `data/policy/city_hotel_limits.json`、`data/policy/forbidden_items.json`
   和 `data/synthetic/CLAIM_FORMAT.md` 的规则编号定义里找到依据。
   因此答案不是"某个实现的行为"，而是"照制度算出来的结果"。

2. **确定性。** 场景表 `PLAN` 手工写死每张单的城市 / 职级 / 晚数 / 每晚房价 /
   缺陷类型；`random.Random(SEED)` 只用来生成姓名、商户名、开票人这类与判定无关的
   装饰字段。同一份代码重跑必然得到逐字节相同的三个产物（`build_dataset()` 是纯函数，
   测试里跑了两次比对）。

3. **票据 XML 复用** `scripts/gen_einvoice_xml.py` 的 `build_xml` / `to_rmb_upper`，
   与既有 20 份样本格式完全一致（同样的 Header/Buyer/Seller/Items/Totals/Signature 结构）。
   XML 里的金额是三个独立字段（不含税 / 税额 / 价税合计），所以 R1 的算术校验是
   确定性比较，不是猜测。

4. **判重的前提：票号全局唯一。** 20 位票号 = 开票年度后两位 + 行政区划 4 位 +
   开具渠道 1 位 + 顺序码 13 位，由 `self.seq` 单调递增生成；只有故意构造 R3 的样本
   会复制同一票号（跨单重复 / 同单重复各 1 类）。

5. **算金额的自洽技巧。** 一张票的价税合计 `total` 与税率 `r` 已知时，先算
   `unit_price = round(total/(1+r)/qty, 2)`，再令 `net = unit_price*qty`、
   `tax = total-net`，这样 `qty*unit_price=amount`、`Σamount=net`、`net+tax=total`
   三条等式同时成立，不给正常票据留下"顺带"的算术瑕疵。

用法（PowerShell，项目根目录）：
    .\\.venv\\Scripts\\python.exe scripts\\gen_claims.py
输出：
    data/synthetic/claims_eval_120.jsonl        输入（120 行，无答案）
    data/synthetic/_claims_gold_120.jsonl       答案（120 行）
    data/synthetic/claims_xml/<claim_id>/*.xml  每单的数电票附件
    data/synthetic/CLAIMS_120_SUMMARY.md        分布统计（不含逐单答案）
"""
from __future__ import annotations

import hashlib
import json
import random
import sys
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "src", ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from gen_einvoice_xml import build_xml, to_rmb_upper  # noqa: E402  复用票据渲染
from expense_audit.policy import load_policy  # noqa: E402  只用来校验条款号存在

SEED = 20261030
TWO = Decimal("0.01")

SYN = ROOT / "data" / "synthetic"
POLICY_DIR = ROOT / "data" / "policy"
CLAIMS_PATH = SYN / "claims_eval_120.jsonl"
GOLD_PATH = SYN / "_claims_gold_120.jsonl"
XML_ROOT = SYN / "claims_xml"
SUMMARY_PATH = SYN / "CLAIMS_120_SUMMARY.md"

# 全公司统一抬头（与 einvoice_xml/ 里的 20 份样本同一主体）
COMPANY = {"name": "杭州云栖智能科技有限公司", "tax_id": "91330106MA2H8XQK3T"}

# CLAIM_FORMAT 第 3 节的规则编号 → 主要条款（唯一依据）
RULE_CLAUSES = {
    "R1": ["ENT-09", "531-24"],
    "R2": ["531-23", "531-25"],
    "R3": ["ENT-07", "531-29"],
    "R4": ["531-03"],
    "R5": ["497-03", "531-12", "531-14"],
    "R6": ["531-16", "531-20", "ENT-08"],
    "R7": ["ENT-02", "531-24"],
    "R8": ["ENT-03", "531-25", "531-28"],
    "S1": ["ENT-05"],
    "S2": ["531-04"],
    "S3": ["ENT-04", "ENT-10"],
    "S4": ["ENT-01"],
}
RULE_STATUS = {"R1": "BLOCK", "R2": "BLOCK", "R3": "BLOCK", "R4": "BLOCK",
               "R5": "BLOCK", "R6": "BLOCK", "R7": "BLOCK", "R8": "BLOCK",
               "S1": "WARN", "S2": "WARN", "S3": "WARN", "S4": "WARN"}

# 20 位票号的行政区划段（省 2 位 + 市 2 位），与既有样本的编法一致
AREA = {
    "北京": "1101", "上海": "3101", "天津": "1201", "重庆": "5001",
    "石家庄": "1301", "太原": "1401", "呼和浩特": "1501", "沈阳": "2101",
    "大连": "2102", "长春": "2201", "哈尔滨": "2301", "南京": "3201",
    "杭州": "3301", "宁波": "3302", "合肥": "3401", "福州": "3501",
    "厦门": "3502", "南昌": "3601", "济南": "3701", "青岛": "3702",
    "郑州": "4101", "武汉": "4201", "长沙": "4301", "广州": "4401",
    "深圳": "4403", "南宁": "4501", "海口": "4601", "成都": "5101",
    "贵阳": "5201", "昆明": "5301", "拉萨": "5401", "西安": "6101",
    "兰州": "6201", "西宁": "6301", "银川": "6401", "乌鲁木齐": "6501",
}

# 伙食补助的公司标准按目的地省份（ENT-08：西藏、青海、新疆 120 元/天，其余 100 元/天）
MEAL_120_PROVINCES = {"西藏自治区", "青海省", "新疆维吾尔自治区"}
LOCAL_TRANSPORT_RATE = Decimal("80.00")

NAMES = [
    "张伟", "王芳", "李强", "陈立", "赵敏", "孙涛", "刘洋", "周静",
    "吴磊", "郑楠", "冯涛", "徐静", "何伟", "马超", "黄敏", "罗强",
    "高洁", "林峰", "谢宁", "曹阳", "唐磊", "韩雪", "沈括", "陆遥",
    "崔琳", "范斌", "秦岚", "董宇", "袁泉", "傅强", "郝敏", "尹航",
    "蒋薇", "阎磊", "苗青", "钟鸣", "龚涛", "汪洋", "石磊", "常青",
]
EVENTS = [
    "参加客户需求评审会", "参加行业技术交流会", "拜访重点客户",
    "参加分公司季度经营分析会", "推进项目交付验收", "参加供应商年度评审",
    "开展区域市场调研", "参加集团财务共享中心培训", "参加项目启动会",
    "复盘年度渠道合作",
]
HOTEL_SUFFIX = [
    "国际饭店有限公司", "商务酒店有限公司", "城南酒店管理有限公司",
    "新纪元宾馆有限公司", "花园酒店有限公司", "联投酒店管理有限公司",
]
ISSUERS = ["王芳", "陈立", "李强", "赵敏", "孙涛", "周静", "吴磊", "徐静"]

# 每月排期用的"起始日"池：保证 start + 晚数 ≤ 月末，且同一单不跨月
# （跨月会让"旺季按哪个月判"出现歧义，这里从数据上规避）
MONTH_POOL = [1, 3, 4, 6, 7, 9, 10, 12, 13, 15, 16, 18, 19, 21, 22, 24, 25, 27]
# 12 月单的起始日整体前移：提交日必须留在 12 月内，否则会顺带触发 ENT-01 的跨年口径
DEC_POOL = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18]


# --------------------------------------------------------------------------
# 场景表：每一行就是一张单。g 是"注入的问题"，None 字段由 R3 从被重复的那张单继承。
# --------------------------------------------------------------------------
def P(g, m, city=None, lv=None, n=None, rate=None, **kw):
    row = {"g": g, "m": m, "city": city, "lv": lv, "n": n, "rate": rate}
    row.update(kw)
    return row


PLAN = [
    # ---------------------------- 2026-06（17 单）----------------------------
    P("PASS", 6, "上海", "staff", 2, "480.00", ic=("train", "73.00")),
    P("R1_TAX", 6, "北京", "director", 2, "600.00"),
    P("PASS", 6, "拉萨", "staff", 2, "500.00"),                     # 旺季内 PASS
    P("R6_MEAL", 6, "南京", "staff", 2, "350.00"),
    P("R3_CROSS", 6, pair=0),
    P("PASS", 6, "成都", "director", 3, "450.00", ic=("flight", "1180.00")),
    P("R5", 6, "北京", "staff", 2, "560.00"),
    P("S2", 6, "武汉", "staff", 2, "320.00", purp="出差"),
    P("PASS", 6, "西安", "staff", 2, "340.00"),
    P("R7_NAME", 6, "广州", "director", 2, "500.00"),
    P("PASS", 6, "西宁", "director", 3, "700.00", ic=("train", "620.00")),
    P("R2_LINE", 6, "重庆", "staff", 2, "350.00", line_over="730.00"),
    P("PASS", 6, "天津", "minister", 2, "750.00"),
    P("R8", 6, "合肥", "staff", 2, "340.00"),
    P("S3", 6, "济南", "director", 2, "470.00"),
    P("PASS", 6, "长沙", "staff", 1, "330.00"),
    P("COMBO", 6, "北京", "director", 2, "700.00", combo=["R1_TAX", "R5"]),
    # ---------------------------- 2026-07（17 单）----------------------------
    P("PASS", 7, "大连", "staff", 2, "400.00"),                     # 旺季内 PASS
    P("R1_ITEMS", 7, "青岛", "director", 3, "550.00"),
    P("R4", 7, "郑州", "staff", 2, "340.00"),
    P("PASS", 7, "海口", "staff", 2, "340.00"),                     # 旺季外 PASS
    P("R5", 7, "海口", "staff", 2, "400.00"),                       # 旺季外超基准价 → 拦
    P("PASS", 7, "上海", "director", 2, "520.00", ic=("train", "73.00"),
      tag="allowance_eq"),
    P("R2_TOTAL", 7, "长沙", "staff", 2, "320.00", total_extra="200.00"),
    P("PASS", 7, "哈尔滨", "staff", 2, "400.00"),                   # 旺季内 PASS
    P("R6_TRANSPORT", 7, "石家庄", "staff", 2, "320.00"),
    P("S1", 7, "北京", "staff", 2, "590.00",
      expl="客户临时提前评审时间，酒店同价位房型已满，实际房价超出标准，已报部门负责人审批"),
    P("PASS", 7, "拉萨", "minister", 2, "1150.00", ic=("flight", "2100.00")),
    P("R7_TAXID", 7, "深圳", "staff", 2, "430.00"),
    P("S4_LATE", 7, "昆明", "staff", 2, "360.00"),
    P("R3_CROSS", 7, pair=22),
    P("PASS", 7, "乌鲁木齐", "director", 3, "440.00", tag="allowance_eq"),
    P("COMBO", 7, "成都", "staff", 2, "350.00", combo=["R1_ITEMS", "R2_LINE"],
      line_over="720.00"),
    P("PASS", 7, "沈阳", "director", 2, "450.00"),
    # ---------------------------- 2026-08（17 单）----------------------------
    P("R5", 8, "拉萨", "staff", 2, "560.00"),
    P("PASS", 8, "青岛", "staff", 2, "420.00"),                     # 旺季内、高于基准价仍 PASS
    P("R1_WORDS", 8, "南宁", "staff", 2, "330.00"),
    P("PASS", 8, "杭州", "staff", 2, "380.00"),
    P("R2_TICKET", 8, "沈阳", "staff", 2, "320.00", ic=("train", "620.00"),
      ticket_over="700.00"),
    P("S3", 8, "福州", "director", 2, "460.00"),
    P("PASS", 8, "西宁", "staff", 2, "500.00"),                     # 旺季内 PASS
    P("R8", 8, "南昌", "staff", 2, "330.00"),
    P("R5", 8, "哈尔滨", "director", 2, "580.00"),
    P("PASS", 8, "成都", "staff", 2, "370.00"),                     # 恰好等于上限
    P("R4", 8, "银川", "staff", 2, "330.00", ic=("flight", "1180.00")),
    P("PASS", 8, "大连", "director", 2, "590.00"),                  # 旺季恰好等于上限
    P("R6_MEAL", 8, "贵阳", "staff", 2, "330.00",
      expl="本次伙食补助按实际餐费填报，超出包干标准部分请公司一并报销"),
    P("R3_SELF", 8, "武汉", "staff", 2, "340.00"),
    P("PASS", 8, "厦门", "minister", 2, "780.00", ic=("flight", "1600.00")),
    P("COMBO", 8, "天津", "staff", 2, "350.00", combo=["R2_TOTAL", "R4"],
      total_extra="250.00"),
    P("PASS", 8, "宁波", "director", 2, "430.00"),
    # ---------------------------- 2026-09（17 单）----------------------------
    P("R4", 9, "广州", "staff", 2, "420.00"),
    P("R8", 9, "沈阳", "director", 2, "450.00"),
    P("R5", 9, "青岛", "staff", 1, "450.01"),                       # 超上限 0.01 元
    P("PASS", 9, "拉萨", "staff", 2, "530.00"),                     # 旺季恰好等于上限
    P("R1_YEAR", 9, "太原", "staff", 2, "330.00"),
    P("PASS", 9, "广州", "staff", 2, "420.00"),
    P("S2", 9, "济南", "staff", 2, "360.00", purp="公务出行"),
    P("R7_BOTH", 9, "郑州", "director", 2, "460.00"),
    P("PASS", 9, "哈尔滨", "director", 2, "500.00"),                # 旺季内 PASS
    P("R6_BOTH", 9, "呼和浩特", "staff", 2, "330.00"),
    P("R6_MEAL", 9, "大连", "staff", 3, "420.00"),
    P("PASS", 9, "北京", "minister", 2, "1050.00", ic=("flight", "2400.00")),
    P("R2_LINE", 9, "上海", "staff", 2, "480.00", line_over="990.00"),
    P("S1", 9, "天津", "staff", 2, "420.00",
      expl="同期在天津举办行业展会，周边酒店房价普遍上浮，超标准部分已附情况说明并报部门负责人审批"),
    P("R3_CROSS", 9, pair=56),
    P("S4_LATE", 9, "武汉", "staff", 2, "330.00"),
    P("COMBO", 9, "深圳", "staff", 2, "430.00", combo=["R2_TICKET", "R7_TAXID"],
      ic=("flight", "1500.00"), ticket_over="1600.00"),
    # ---------------------------- 2026-10（17 单）----------------------------
    P("S2", 10, "合肥", "staff", 2, "340.00", purp="处理相关事务"),
    P("PASS", 10, "北京", "staff", 2, "500.00"),                    # 恰好等于上限
    P("R1_ITEMS", 10, "深圳", "director", 2, "520.00"),
    P("PASS", 10, "海口", "staff", 2, "340.00"),                    # 旺季外 PASS
    P("R7_NAME", 10, "昆明", "staff", 2, "360.00"),
    P("PASS", 10, "南京", "director", 2, "470.00", tag="allowance_eq"),  # 伙食/交通恰好等于包干
    P("R5", 10, "北京", "director", 2, "680.00"),
    P("R8", 10, "南宁", "staff", 2, "330.00"),
    P("S3", 10, "长沙", "staff", 2, "330.00"),
    P("PASS", 10, "青岛", "staff", 2, "350.00"),                    # 旺季外 PASS
    P("R4", 10, "西安", "director", 2, "440.00"),
    P("R4", 10, "重庆", "staff", 2, "350.00"),
    P("R2_TOTAL", 10, "合肥", "director", 2, "450.00", total_extra="300.00"),
    P("PASS", 10, "大连", "staff", 2, "340.00"),                    # 旺季外 PASS
    P("R1_TAX", 10, "成都", "staff", 2, "350.00"),
    P("PASS", 10, "北京", "staff", 1, "480.00", ic=("flight", "1180.00")),  # 禁报词豁免
    P("COMBO", 10, "青岛", "staff", 2, "470.00", combo=["R5", "R6_MEAL"]),
    # ---------------------------- 2026-11（17 单）----------------------------
    P("PASS", 11, "昆明", "staff", 2, "370.00"),
    P("PASS", 11, "海口", "director", 2, "600.00"),                 # 旺季内 PASS
    P("R5", 11, "西宁", "staff", 2, "400.00"),                      # 旺季外超基准价 → 拦
    P("PASS", 11, "上海", "staff", 2, "470.00"),
    P("R7_TAXID", 11, "武汉", "director", 2, "460.00"),
    P("S1", 11, "上海", "director", 2, "640.00",
      expl="客户要求入住会场酒店便于现场支持，房价高于标准，已附书面说明并报部门负责人审批"),
    P("PASS", 11, "深圳", "staff", 2, "430.00"),
    P("R6_MEAL", 11, "拉萨", "staff", 2, "330.00"),
    P("R3_CROSS", 11, pair=88),
    P("PASS", 11, "拉萨", "staff", 2, "340.00"),                    # 旺季外 PASS
    P("R4", 11, "长沙", "staff", 2, "330.00"),
    P("PASS", 11, "哈尔滨", "staff", 2, "340.00"),                  # 旺季外 PASS
    P("R2_LINE", 11, "沈阳", "director", 2, "450.00", line_over="950.00"),
    P("S2", 11, "南京", "staff", 2, "360.00",
      purp="赴南京参加仅一天的签约仪式（当日往返）"),
    P("R7_TAXID", 11, "厦门", "staff", 2, "380.00"),
    P("R8", 11, "青岛", "staff", 2, "360.00"),
    P("COMBO", 11, "石家庄", "staff", 2, "330.00", combo=["R4", "R6_TRANSPORT"]),
    # ---------------------------- 2026-12（18 单）----------------------------
    P("S1", 12, "天津", "director", 2, "520.00",
      expl="参加集团年度审计现场配合，指定酒店房价高于标准，已附情况说明并报部门负责人审批"),
    P("PASS", 12, "海口", "staff", 2, "430.00"),                    # 旺季内 PASS
    P("R8", 12, "海口", "director", 2, "600.00"),
    P("S4_CROSS", 12, "海口", "staff", 2, "430.00",                 # 跨年旺季单
      d0="2026-12-28", sub="2027-01-18"),
    P("PASS", 12, "北京", "staff", 2, "470.00"),
    P("R1_WORDS", 12, "杭州", "director", 2, "480.00"),
    P("R7_NAME", 12, "南京", "staff", 2, "360.00"),
    P("PASS", 12, "成都", "minister", 2, "850.00", ic=("flight", "2200.00")),
    P("S3", 12, "天津", "director", 2, "460.00"),
    P("R4", 12, "福州", "staff", 2, "360.00"),
    P("R3_CROSS", 12, pair=109),
    P("R6_TRANSPORT", 12, "乌鲁木齐", "staff", 2, "330.00"),
    P("R8", 12, "广州", "director", 2, "520.00"),
    P("R3_CROSS", 12, pair=106),
    P("S4_LATE", 12, "石家庄", "staff", 2, "330.00", sub="2027-02-10"),
    P("R2_LINE", 12, "西安", "staff", 2, "340.00", line_over="700.00"),
    P("COMBO", 12, "重庆", "staff", 2, "350.00", combo=["R1_TAX", "R2_LINE"],
      line_over="730.00"),
    P("COMBO", 12, "郑州", "staff", 2, "400.00", combo=["R5", "R8"]),
]

# R8 禁报品类样本：发票项目名称或商户名称命中 forbidden_items.json 的词
R8_CASES = {
    13: {"item": "*餐饮服务*白酒(500ml)", "merchant": "合肥蜀山餐饮管理有限公司",
         "amount": "300.00", "category": "entertainment", "note": "宴请用酒",
         "word": "白酒", "hit": "item"},
    41: {"item": "*娱乐服务*KTV包间费", "merchant": "南昌红谷滩文化娱乐有限公司",
         "amount": "880.00", "category": "entertainment", "note": "",
         "word": "KTV", "hit": "item"},
    52: {"item": "*商品*茶叶礼盒", "merchant": "沈阳中街商贸有限公司",
         "amount": "600.00", "category": "other", "note": "客户走访用品",
         "word": "茶叶", "hit": "item"},
    75: {"item": "*旅游服务*景区门票", "merchant": "南宁青秀山旅游发展有限公司",
         "amount": "260.00", "category": "entertainment", "note": "",
         "word": "景区门票", "hit": "item"},
    100: {"item": "*餐饮服务*啤酒", "merchant": "青岛崂山餐饮管理有限公司",
          "amount": "180.00", "category": "entertainment", "note": "",
          "word": "啤酒", "hit": "item"},
    104: {"item": "*商品*饮料", "merchant": "海口龙华茅台酒经营部",
          "amount": "1500.00", "category": "other", "note": "客户答谢",
          "word": "茅台", "hit": "merchant"},
    114: {"item": "*休闲服务*足浴套餐", "merchant": "广州天河康体休闲有限公司",
          "amount": "398.00", "category": "entertainment", "note": "",
          "word": "足浴", "hit": "item"},
    119: {"item": "*娱乐服务*KTV包间费", "merchant": "郑州金水文化娱乐有限公司",
          "amount": "660.00", "category": "entertainment", "note": "",
          "word": "KTV", "hit": "item"},
}

# S3 业务招待 / 团建用餐样本
ENT_CASES = {
    14: {"item": "*餐饮服务*餐费", "merchant": "济南历下鲁味餐饮管理有限公司",
         "amount": "2400.00",
         "note": "招待客户用餐，被招待单位：山东恒昌集团，人数 8 人，人均 300 元"},
    39: {"item": "*餐饮服务*餐费", "merchant": "福州鼓楼闽江餐饮有限公司",
         "amount": "1500.00",
         "note": "业务招待，被招待单位：福建远洋物流，人数 6 人，人均 250 元"},
    76: {"item": "*餐饮服务*餐费", "merchant": "长沙岳麓湘江餐饮有限公司",
         "amount": "1800.00",
         "note": "部门团建聚餐，参与人数 10 人，人均 180 元，名单见附件"},
    110: {"item": "*餐饮服务*餐费", "merchant": "天津和平海河餐饮有限公司",
          "amount": "1200.00", "note": "招待客户用餐"},
}

# R4：把哪张票的日期挪出行程区间，挪几天（区间外 ≥3 天才不会被 ±1 天容差救回来）
R4_SHIFT = {
    19: ("hotel", -6), 44: ("ticket", 4), 51: ("hotel", 4), 78: ("hotel", -7),
    79: ("hotel", 4), 95: ("hotel", 5), 111: ("hotel", -8),
    49: ("hotel", -5), 101: ("hotel", 6),
}


def Q2(x: Decimal) -> Decimal:
    return x.quantize(TWO, rounding=ROUND_HALF_UP)


def S(x: Decimal) -> str:
    """金额一律两位小数的字符串（CLAIM_FORMAT 要求字符串，读入后转 Decimal）。"""
    return f"{Q2(x):.2f}"


class Builder:
    """把一张场景表变成 120 张单。纯计算，不碰磁盘（写盘在 write_outputs）。"""

    def __init__(self) -> None:
        self.rng = random.Random(SEED)
        self.seq = 0
        self.cities = json.loads(
            (POLICY_DIR / "city_hotel_limits.json").read_text(encoding="utf-8")
        )
        self.city_table = self.cities["cities"]
        self.level_zh = self.cities["meta"]["level_zh"]
        self.drafts: list[dict] = []

    # ------------------------------------------------------------------ 工具
    def _taxid(self, city: str, name: str) -> str:
        h = hashlib.sha256(name.encode("utf-8")).hexdigest().upper()
        return "91" + AREA[city] + "MA" + h[:10]

    def _seller(self, city: str, name: str) -> dict:
        return {"name": name, "tax_id": self._taxid(city, name)}

    def _hotel_seller(self, city: str) -> dict:
        return self._seller(city, f"{city}{self.rng.choice(HOTEL_SUFFIX)}")

    def _employee(self, idx: int, lv: str) -> dict:
        if lv == "minister":
            dept = "总经理办公室"
        elif lv == "director":
            dept = ["研发中心", "市场部", "交付中心"][idx % 3]
        else:
            dept = ["研发中心", "市场部", "销售部", "财务部", "交付中心"][idx % 5]
        return {"employee_id": f"E{1001 + idx}", "name": NAMES[idx % len(NAMES)],
                "level": lv, "department": dept}

    def _purpose(self, city: str, idx: int) -> str:
        return f"赴{city}{EVENTS[idx % len(EVENTS)]}"

    def _cap(self, city: str, lv: str, d0: date, d1: date) -> tuple[Decimal, bool]:
        """住宿上限：城市 × 职级 × 淡旺季（旺季金额取表内绝对值，绝不现算）。"""
        c = self.city_table[city]
        peak = c.get("peak")
        if peak is None:
            return Decimal(c["base"][lv]), False
        if d0.month != d1.month:
            raise SystemExit(f"[plan] {city} 行程跨月，旺季判定有歧义：{d0} ~ {d1}")
        if d0.month in peak["months"]:
            return Decimal(peak["uplifted"][lv]), True
        return Decimal(c["base"][lv]), False

    def _meal_rate(self, city: str) -> Decimal:
        prov = self.city_table[city]["province"]
        return Decimal("120") if prov in MEAL_120_PROVINCES else Decimal("100")

    def _season_word(self, city: str, is_peak: bool) -> str:
        """只有 497 号第二条的 6 个城市才谈淡旺季；其余城市没有旺季表，不写"非旺季"。"""
        if self.city_table[city].get("peak") is None:
            return ""
        return "旺季" if is_peak else "非旺季"

    # -------------------------------------------------------------- 票据构造
    def _case(self, *, city, issue_date, seller, item_name, total, tax_rate,
              spec="", unit="天", qty=1, remark="", buyer=None, year_shift=0,
              tax_delta=None, item_delta=None, words_override=None,
              number=None) -> dict:
        rt = Decimal(tax_rate)
        price = Q2(Decimal(total) / (1 + rt) / qty)
        net = price * qty
        tax = Decimal(total) - net
        if tax_delta is not None:
            tax = tax + Decimal(tax_delta)
        amount = net + (Decimal(item_delta) if item_delta is not None else Decimal("0"))
        if number is None:
            yy = (issue_date.year + year_shift) % 100
            number = f"{yy:02d}{AREA[city]}{self.seq % 2}{self.seq:013d}"
            self.seq += 1
        case = {
            "invoice_number": number,
            "invoice_type": "电子发票（普通发票）",
            "issue_date": issue_date.isoformat(),
            "issuer": self.rng.choice(ISSUERS),
            "seller": seller,
            "items": [{
                "name": item_name, "spec": spec, "unit": unit,
                "quantity": str(qty), "unit_price": S(price), "amount": S(amount),
                "tax_rate": str(rt), "tax_amount": S(tax),
            }],
            "totals": {
                "amount_without_tax": S(net),
                "tax_amount": S(tax),
                "total": S(Decimal(total)),
            },
            "remark": remark,
        }
        if words_override is not None:
            case["totals"]["total_in_words_override"] = words_override
        if buyer is not None:
            case["buyer"] = buyer
        return case

    # ------------------------------------------------------------ 单张单建模
    def _build_row(self, idx: int, row: dict, slot: int) -> None:
        g = row["g"]
        if g == "R3_CROSS":
            self._build_dup(idx, row)
            return

        city, lv, n = row["city"], row["lv"], row["n"]
        d0 = date.fromisoformat(row["d0"]) if row.get("d0") else date(
            2026, row["m"], (DEC_POOL if row["m"] == 12 else MONTH_POOL)[slot])
        d1 = d0 + timedelta(days=n)
        days = n + 1
        rate = Decimal(row["rate"])
        hotel_total = rate * n
        cap, is_peak = self._cap(city, lv, d0, d1)
        cap_total = cap * n
        meal_rate = self._meal_rate(city)
        meal_std = meal_rate * days
        trans_std = LOCAL_TRANSPORT_RATE * days

        purpose = row.get("purp") or self._purpose(city, idx)
        expl = row.get("expl", "")
        employee = self._employee(idx, lv)
        area_origin = "上海" if city == "杭州" else "杭州"

        meal = meal_std
        transport = trans_std
        hotel_date = d1
        hotel_case_kw: dict = {}
        ticket_date = d0
        ticket_total = Decimal(row["ic"][1]) if row.get("ic") else None
        ticket_item = None
        ticket_seller = None

        if row.get("ic"):
            mode = row["ic"][0]
            if mode == "train":
                ticket_item, ticket_seller, spec = (
                    "*运输服务*铁路旅客运输服务",
                    self._seller(city, f"中国铁路{city}局集团有限公司"), "二等座")
            else:
                ticket_item, ticket_seller, spec = (
                    "*运输服务*航空旅客运输电子客票", self._seller(
                        city, "中国国际航空股份有限公司"), "经济舱")

        # 规则编号 → 结论（先给默认，后面按分支覆盖）
        rules: list[str] = []
        clauses: list[str] = []
        status = "PASS"

        parts = [g] if g != "COMBO" else list(row["combo"])

        # ----- R4：把某张票的日期挪出行程区间 -----
        shift_target, shift_days = R4_SHIFT.get(idx, (None, 0))
        if shift_target == "hotel":
            hotel_date = d1 + timedelta(days=shift_days)
        elif shift_target == "ticket":
            ticket_date = d0 + timedelta(days=shift_days)

        # ----- R5 / S1：房价本身超出上限（金额由场景表的 rate 决定，这里只做自检）-----
        if any(p in ("R5", "S1") for p in parts):
            assert hotel_total > cap_total, (idx, city, lv, hotel_total, cap_total)

        # ----- R6：包干类超标准 -----
        if any(p in ("R6_MEAL", "R6_BOTH") for p in parts):
            meal = meal_std + Decimal("150.00")
        if any(p in ("R6_TRANSPORT", "R6_BOTH") for p in parts):
            transport = trans_std + Decimal("80.00")

        # ----- R1：票据自身算术 -----
        if "R1_TAX" in parts:
            hotel_case_kw["tax_delta"] = "1.00"
        if "R1_ITEMS" in parts:
            hotel_case_kw["item_delta"] = "100.00"
        if "R1_WORDS" in parts:
            hotel_case_kw["words_override"] = to_rmb_upper(hotel_total + Decimal("1000.00"))
        if "R1_YEAR" in parts:
            hotel_case_kw["year_shift"] = -1

        # ----- R7：抬头 / 税号 -----
        wrong_name = {"name": "杭州云栖智能科技有限责任公司", "tax_id": COMPANY["tax_id"]}
        wrong_taxid = {"name": COMPANY["name"], "tax_id": "91330106MA2H8XQK4T"}
        if "R7_NAME" in parts:
            hotel_case_kw["buyer"] = wrong_name
        elif "R7_TAXID" in parts:
            hotel_case_kw["buyer"] = wrong_taxid
        elif "R7_BOTH" in parts:
            hotel_case_kw["buyer"] = {"name": "杭州云栖智能科技有限责任公司",
                                      "tax_id": "91330106MA2H8XQK4T"}

        # ----- 生成住宿发票 + 行 -----
        lines: list[dict] = []
        attachments: list[tuple[str, dict]] = []

        hotel_line_amount = hotel_total
        if "R2_LINE" in parts:
            hotel_line_amount = Decimal(row["line_over"])

        hotel_case = self._case(
            city=city, issue_date=hotel_date, seller=self._hotel_seller(city),
            item_name="*住宿服务*住宿费", spec=("普通套间" if lv == "minister" else "标准间"),
            unit="天", qty=n, total=hotel_total, tax_rate="0.06", **hotel_case_kw)
        attachments.append(("A1", hotel_case))
        lines.append({"line_id": "L1", "category": "hotel",
                      "amount": S(hotel_line_amount), "nights": n,
                      "attachment_ids": ["A1"], "note": ""})
        lines.append({"line_id": "L2", "category": "meal_allowance",
                      "amount": S(meal), "days": days, "attachment_ids": [],
                      "note": "按天包干"})
        lines.append({"line_id": "L3", "category": "local_transport",
                      "amount": S(transport), "days": days, "attachment_ids": [],
                      "note": "按天包干"})

        # ----- 城市间交通 -----
        if row.get("ic"):
            claimed_ticket = (Decimal(row["ticket_over"]) if row.get("ticket_over")
                              else ticket_total)
            item_name = ticket_item
            if idx == 83:
                # 禁报词豁免样本：交通票里"门票"指代收的机场建设费，不是景区门票
                item_name = "*运输服务*国内客运机票及机场建设费门票"
            tcase = self._case(city=city, issue_date=ticket_date,
                               seller=ticket_seller, item_name=item_name,
                               spec=spec, unit="张", qty=1, total=ticket_total,
                               tax_rate="0.09")
            attachments.append(("A2", tcase))
            lines.append({"line_id": "L4", "category": "intercity_transport",
                          "amount": S(claimed_ticket), "attachment_ids": ["A2"],
                          "note": ""})

        # ----- R8 禁报品类 / S3 招待 -----
        if "R8" in parts:
            spec8 = R8_CASES[idx]
            att_id = f"A{len(attachments) + 1}"
            seller = self._seller(city, spec8["merchant"])
            case8 = self._case(city=city, issue_date=d1, seller=seller,
                               item_name=spec8["item"], spec="", unit="项", qty=1,
                               total=Decimal(spec8["amount"]), tax_rate="0.06")
            attachments.append((att_id, case8))
            lines.append({"line_id": f"L{len(lines) + 1}",
                          "category": spec8["category"],
                          "amount": S(Decimal(spec8["amount"])),
                          "attachment_ids": [att_id], "note": spec8["note"]})
        if "S3" in parts:
            spec3 = ENT_CASES[idx]
            att_id = f"A{len(attachments) + 1}"
            seller = self._seller(city, spec3["merchant"])
            case3 = self._case(city=city, issue_date=d1, seller=seller,
                               item_name=spec3["item"], spec="", unit="项", qty=1,
                               total=Decimal(spec3["amount"]), tax_rate="0.06")
            attachments.append((att_id, case3))
            lines.append({"line_id": f"L{len(lines) + 1}", "category": "entertainment",
                          "amount": S(Decimal(spec3["amount"])),
                          "attachment_ids": [att_id], "note": spec3["note"]})

        # ----- R3 同单内重复：同一张发票挂两行 -----
        if "R3_SELF" in parts:
            dup_id = f"A{len(attachments) + 1}"
            dup_case = json.loads(json.dumps(hotel_case))
            attachments.append((dup_id, dup_case))
            lines.append({"line_id": f"L{len(lines) + 1}", "category": "other",
                          "amount": S(hotel_total), "attachment_ids": [dup_id],
                          "note": ""})

        total_claimed = sum(Decimal(x["amount"]) for x in lines)
        if "R2_TOTAL" in parts:
            total_claimed = total_claimed + Decimal(row["total_extra"])

        # ---------------------------------------------------- 结论与 rationale
        submitted = self._submitted(idx, row, d0, d1)
        late_days = (submitted - d1).days
        extra: list[str] = []   # 每个问题一段说明，最后按顺序拼成 rationale
        for part in parts:
            if part not in PART_RULE:      # 干净的 PASS 单没有对应规则
                continue
            rule = PART_RULE[part]
            rules.append(rule)
            clauses += RULE_CLAUSES[rule]
            if part == "R1_TAX":
                net = Decimal(hotel_case["totals"]["amount_without_tax"])
                tax = Decimal(hotel_case["totals"]["tax_amount"])
                extra.append(
                    f"住宿发票号 {hotel_case['invoice_number']}：不含税 {S(net)} + 税额 {S(tax)} "
                    f"= {S(net + tax)}，与价税合计 {S(hotel_total)} 不符（ENT-09）")
            elif part == "R1_ITEMS":
                net = Decimal(hotel_case["totals"]["amount_without_tax"])
                it = Decimal(hotel_case["items"][0]["amount"])
                extra.append(
                    f"住宿发票号 {hotel_case['invoice_number']}：明细行金额 {S(it)} 与不含税金额 "
                    f"{S(net)} 不符（差 {S(it - net)}）（ENT-09）")
            elif part == "R1_WORDS":
                extra.append(
                    f"住宿发票号 {hotel_case['invoice_number']}：价税合计大写"
                    f"「{hotel_case['totals']['total_in_words_override']}」与小写 {S(hotel_total)} 不一致（ENT-09）")
            elif part == "R1_YEAR":
                extra.append(
                    f"住宿发票号 {hotel_case['invoice_number']} 的年度段为"
                    f"「{hotel_case['invoice_number'][:2]}」，与开票日期 {hotel_date.isoformat()} 的年度不符"
                    f"（531-24 要求凭证内容真实完整，票据无效不予报销）")
            elif part == "R2_LINE":
                extra.append(
                    f"住宿申报 {S(hotel_line_amount)} 元，附件发票价税合计 "
                    f"{S(hotel_total)} 元，多报 {S(hotel_line_amount - hotel_total)} 元（531-23 据实报销）")
            elif part == "R2_TICKET":
                extra.append(
                    f"城市间交通申报 {S(Decimal(row['ticket_over']))} 元，车票/行程单价税合计 "
                    f"{S(ticket_total)} 元，多报 {S(Decimal(row['ticket_over']) - ticket_total)} 元（531-23）")
            elif part == "R2_TOTAL":
                lines_sum = sum(Decimal(x["amount"]) for x in lines)
                extra.append(
                    f"申报合计 {S(total_claimed)} 元，明细行合计 {S(lines_sum)} 元，"
                    f"多报 {S(total_claimed - lines_sum)} 元（531-23）")
            elif part == "R3_SELF":
                extra.append(
                    f"发票号 {hotel_case['invoice_number']} 在本单内出现两次（L1/A1 与 L4/A2 为同一张发票，"
                    f"价税合计 {S(hotel_total)} 元），两行申报合计 {S(hotel_total * 2)} 元与两张附件合计一致，"
                    f"但同一票据报销两次命中 ENT-07 与 531-29 第（二）项虚报冒领")
            elif part == "R4":
                bad = hotel_date if shift_target == "hotel" else ticket_date
                what = "住宿发票" if shift_target == "hotel" else "城市间交通票据"
                extra.append(
                    f"{what}开票日 {bad.isoformat()} 不在行程 {d0.isoformat()}~{d1.isoformat()} 之内"
                    f"（偏离 {abs(shift_days)} 天，超出 ±1 天容差），不属于本次差旅费（531-03）")
            elif part == "R5":
                extra.append(
                    f"{city}{self.level_zh[lv]}住宿{self._season_word(city, is_peak)}上限 {S(cap)} 元/天，"
                    f"{n} 晚上限 {S(cap_total)} 元，发票价税合计 {S(hotel_total)} 元，"
                    f"超出 {S(hotel_total - cap_total)} 元且未附书面说明（497-03、531-12、531-14）")
            elif part in ("R6_MEAL", "R6_BOTH"):
                extra.append(
                    f"伙食补助应按 {days} 天 × {S(meal_rate)} 元/天 = {S(meal_std)} 元包干（531-16、ENT-08），"
                    f"申报 {S(meal)} 元，超出 {S(meal - meal_std)} 元")
                if part == "R6_BOTH":
                    extra.append(
                        f"市内交通费应按 {days} 天 × 80.00 元/天 = {S(trans_std)} 元包干（531-20），"
                        f"申报 {S(transport)} 元，超出 {S(transport - trans_std)} 元")
            elif part == "R6_TRANSPORT":
                extra.append(
                    f"市内交通费应按 {days} 天 × 80.00 元/天 = {S(trans_std)} 元包干（531-20），"
                    f"申报 {S(transport)} 元，超出 {S(transport - trans_std)} 元")
            elif part.startswith("R7"):
                b = hotel_case.get("buyer", COMPANY)
                extra.append(
                    f"住宿发票号 {hotel_case['invoice_number']} 购买方为「{b['name']}」/「{b['tax_id']}」，"
                    f"与公司「{COMPANY['name']}」/「{COMPANY['tax_id']}」不一致"
                    f"（ENT-02：名称或税号任一不符的不予报销；531-24 凭证要求）")
            elif part == "R8":
                spec8 = R8_CASES[idx]
                if spec8["hit"] == "merchant":
                    extra.append(
                        f"发票项目名称「{spec8['item']}」本身无禁报词，但商户名称「{spec8['merchant']}」"
                        f"含禁报词「{spec8['word']}」，按 ENT-03 对项目名称+商户名称做包含匹配即命中，"
                        f"属不予报销品类（国标依据 531-28，可执行清单为 ENT-03；531-25）")
                else:
                    extra.append(
                        f"发票项目名称「{spec8['item']}」含禁报词「{spec8['word']}」，"
                        f"属 ENT-03 不予报销品类（国标依据 531-28，可执行清单为 ENT-03；531-25）")
            elif part == "S1":
                extra.append(
                    f"{city}{self.level_zh[lv]}住宿{self._season_word(city, is_peak)}上限 {S(cap)} 元/天，"
                    f"{n} 晚上限 {S(cap_total)} 元，发票价税合计 {S(hotel_total)} 元，"
                    f"超出 {S(hotel_total - cap_total)} 元；但 explanation 已附书面事由说明，"
                    f"按 ENT-05 不由系统直接拦截，转人工判断说明与部门负责人审批是否成立")
            elif part == "S2":
                if "当日往返" in purpose:
                    extra.append(
                        f"事由写明「{purpose}」，但单据含 {n} 晚住宿费 {S(hotel_total)} 元，"
                        f"事由与费用不匹配（531-04），需核实实际行程")
                else:
                    extra.append(
                        f"事由「{purpose}」无法说明具体公务内容，属 531-04 所指"
                        f"「无实质内容、无明确公务目的」的存疑情形，需补充说明")
            elif part == "S3":
                spec3 = ENT_CASES[idx]
                extra.append(S3_TEXT[idx].format(
                    amount=S(Decimal(spec3["amount"])), note=spec3["note"]))
            elif part == "S4_LATE":
                extra.append(
                    f"行程 {d1.isoformat()} 结束，{submitted.isoformat()} 提交，间隔 {late_days} 天，"
                    f"超过 ENT-01「出差结束后 30 个自然日内提交」的时限，需部门负责人确认")
            elif part == "S4_CROSS":
                extra.append(
                    f"票据开出日 {d1.isoformat()}（12 月），提交日 {submitted.isoformat()}，属跨自然年补报；"
                    f"ENT-01 只对「12 月出差、次年 1 月 15 日前提交」视为当年度费用，本单已超出该豁免窗口"
                    f"（间隔 {late_days} 天），制度写的是「原则上不予报销」而非绝对禁止，故提示待确认")

        if rules:
            status = "BLOCK" if any(r.startswith("R") for r in rules) else "WARN"
        # 包干类不适用说明豁免（ENT-05 明文：超支部分由个人自理，无需说明）
        if expl and any(p in ("R6_MEAL", "R6_BOTH", "R6_TRANSPORT") for p in parts):
            extra.append("书面说明不改变结论：ENT-05 明确伙食与市内交通为包干标准，超支部分由个人自理")
        if idx == 83:
            # 禁报词豁免样本（防误拦）：交通票里的「门票」是代收的机场建设费
            extra = [
                "城市间交通发票项目名称「*运输服务*国内客运机票及机场建设费门票」同时含「门票」与"
                "「机票/运输」，按 forbidden_items.json exemptions.context_rules 的 allow_if_item_contains "
                "判定为交通票代收的机场建设费，不含景区门票语义，故不命中 R8（ENT-03）；"
                "其余各项（票据算术、申报金额、行程日期、住宿限额、包干标准、抬头税号）均符合制度"
            ]
        rationale = "；".join(extra) if extra else (
            f"住宿{city}{self.level_zh[lv]}上限 {S(cap)} 元/天 × {n} 晚 = {S(cap_total)} 元，"
            f"发票价税合计 {S(hotel_total)} 元未超；"
            f"伙食 {days} 天 × {S(meal_rate)} 元/天 = {S(meal_std)} 元、"
            f"市内交通 {days} 天 × 80.00 元/天 = {S(trans_std)} 元，均按包干标准申报未超；"
            f"票据算术、发票抬头与税号、行程期间、禁报品类均符合制度，无需提示")
        claim = {
            "claim_id": None,
            "submitted_at": submitted.isoformat(),
            "company": dict(COMPANY),
            "employee": employee,
            "trip": {
                "origin_city": area_origin,
                "destination_city": city,
                "start_date": d0.isoformat(),
                "end_date": d1.isoformat(),
                "purpose": purpose,
            },
            "expense_lines": lines,
            "claimed_total": S(total_claimed),
            "explanation": expl,
            "attachments": [{"att_id": aid, "kind": "einvoice_xml", "file": None}
                            for aid, _ in attachments],
        }
        self.drafts.append({
            "claim": claim,
            "cases": dict(attachments),
            "rules": dedup(rules),
            "clauses": dedup(clauses),
            "status": status,
            "injected": ("FORBIDDEN_ITEM_EXEMPTION" if idx == 83 else
                         "+".join(x for x in (defect_code(p) for p in parts) if x) or "NONE"),
            "rationale": rationale,
            "submitted": submitted,
            "idx": idx,
            "hotel_case": hotel_case,
            "hotel_total": hotel_total,
            "cap": cap,
            "is_peak": is_peak,
            "days": days,
            "meal_std": meal_std,
            "trans_std": trans_std,
            "party": row.get("pair"),
        })

    # ------------------------------------------------------------------ 细节
    def _submitted(self, idx: int, row: dict, d0: date, d1: date) -> date:
        if row.get("sub"):
            return date.fromisoformat(row["sub"])
        g = row["g"]
        if g == "S4_LATE":
            delay = 46 + idx % 6
        elif g == "R3_CROSS":
            delay = 18 + idx % 5
        else:
            delay = 4 + idx % 5
        return d1 + timedelta(days=delay)

    def _build_dup(self, idx: int, row: dict) -> None:
        """R3 跨单重复：整单复制被重复的那张单，只改提交时间与单号。"""
        partner = self.drafts[row["pair"]]
        src = partner["claim"]
        if src["trip"]["start_date"][:7] != f"2026-{row['m']:02d}":
            raise SystemExit(f"[plan] 第 {idx} 行的重复单与第 {row['pair']} 行不同月")
        d1 = date.fromisoformat(src["trip"]["end_date"])
        submitted = d1 + timedelta(days=18 + idx % 5)
        claim = json.loads(json.dumps(src))
        claim["submitted_at"] = submitted.isoformat()
        cases = {aid: json.loads(json.dumps(c)) for aid, c in partner["cases"].items()}
        nums = [c["invoice_number"] for c in cases.values()]
        self.drafts.append({
            "claim": claim,
            "cases": cases,
            "rules": ["R3"],
            "clauses": list(RULE_CLAUSES["R3"]),
            "status": "BLOCK",
            "injected": "DUPLICATE_INVOICE_CROSS_CLAIM",
            "rationale": (
                "发票号 " + "、".join(nums) + " 与更早提交的 {partner}（提交日 "
                + src["submitted_at"] + "）完全相同，属跨报销单重复提交，"
                "按 ENT-07「只允许报销一次、跨单重复一律拦截」与 531-29 第（二）项虚报冒领拦截"
                "（{partner} 本身按其自身情况判定，不受本单影响）"),
            "submitted": submitted,
            "idx": idx,
            "hotel_case": partner["hotel_case"],
            "hotel_total": partner["hotel_total"],
            "cap": partner["cap"],
            "is_peak": partner["is_peak"],
            "days": partner["days"],
            "meal_std": partner["meal_std"],
            "trans_std": partner["trans_std"],
            "party": row["pair"],
            "is_dup": True,
        })


S3_TEXT = {
    14: ("业务招待费 {amount} 元：超过 ENT-04 单次 2000 元上限；按 note 载明 8 人计算人均 300.00 元，"
         "亦超过人均 200 元上限，合理性需人工判断"),
    39: ("业务招待费 {amount} 元未超单次 2000 元上限，但按 note 载明 6 人计算人均 250.00 元，"
         "超过 ENT-04 人均 200 元上限，需说明与被招待单位、事由是否匹配"),
    76: ("团建聚餐 {amount} 元，按 note 载明 10 人计算人均 180.00 元，超过 ENT-10 团建/部门聚餐"
         "人均 150 元上限，名单与事由的合理性需人工判断"),
    110: ("业务招待费 {amount} 元未超人均与单次上限，但 note 未载明被招待单位与人数，"
          "无法核算人均，ENT-04 要求附被招待单位、人数与事由，转人工补证"),
}

DEFECT_CODE = {
    "R1_TAX": "INVOICE_TAX_SUM_MISMATCH",
    "R1_ITEMS": "INVOICE_ITEMS_SUM_MISMATCH",
    "R1_WORDS": "INVOICE_AMOUNT_IN_WORDS_MISMATCH",
    "R1_YEAR": "INVOICE_NUMBER_YEAR_MISMATCH",
    "R2_LINE": "CLAIM_AMOUNT_OVER_ATTACHMENT",
    "R2_TOTAL": "CLAIMED_TOTAL_MISMATCH",
    "R2_TICKET": "TICKET_AMOUNT_OVER_ATTACHMENT",
    "R3_SELF": "DUPLICATE_INVOICE_IN_CLAIM",
    "R4": "INVOICE_DATE_OUTSIDE_TRIP",
    "R5": "HOTEL_OVER_LIMIT",
    "R6_MEAL": "ALLOWANCE_OVER_STANDARD",
    "R6_TRANSPORT": "ALLOWANCE_OVER_STANDARD",
    "R6_BOTH": "ALLOWANCE_OVER_STANDARD",
    "R7_NAME": "BUYER_NAME_MISMATCH",
    "R7_TAXID": "BUYER_TAXID_MISMATCH",
    "R7_BOTH": "BUYER_NAME_AND_TAXID_MISMATCH",
    "R8": "FORBIDDEN_ITEM",
    "S1": "HOTEL_OVER_LIMIT_WITH_EXPLANATION",
    "S2": "PURPOSE_NOT_SPECIFIC",
    "S3": "ENTERTAINMENT_REASONABLENESS",
    "S4_LATE": "LATE_SUBMISSION",
    "S4_CROSS": "CROSS_YEAR_INVOICE",
}

# 场景表里的"注入项" → CLAIM_FORMAT 第 3 节的规则编号
PART_RULE = {
    "R1_TAX": "R1", "R1_ITEMS": "R1", "R1_WORDS": "R1", "R1_YEAR": "R1",
    "R2_LINE": "R2", "R2_TICKET": "R2", "R2_TOTAL": "R2",
    "R3_SELF": "R3", "R4": "R4", "R5": "R5",
    "R6_MEAL": "R6", "R6_TRANSPORT": "R6", "R6_BOTH": "R6",
    "R7_NAME": "R7", "R7_TAXID": "R7", "R7_BOTH": "R7", "R8": "R8",
    "S1": "S1", "S2": "S2", "S3": "S3",
    "S4_LATE": "S4", "S4_CROSS": "S4",
}


def defect_code(part: str) -> str:
    return DEFECT_CODE.get(part, "")


def dedup(items: list[str]) -> list[str]:
    out: list[str] = []
    for it in items:
        if it not in out:
            out.append(it)
    return out


# ---------------------------------------------------------------- 组装数据集
def build_dataset() -> tuple[list[dict], list[dict], dict[str, str], dict[str, str]]:
    """纯函数：返回 (输入行, 答案行, {相对路径: XML 文本}, {claim_id: 边界标签})。"""
    b = Builder()

    # 每月内的排期序号（决定开始日），R3 重复单不占排期位
    slots: dict[int, int] = {}
    counters: dict[int, int] = {}
    for idx, row in enumerate(PLAN):
        if row["g"] == "R3_CROSS":
            continue
        m = row["m"]
        counters[m] = counters.get(m, 0) + 1
        slots[idx] = counters[m] - 1

    for idx, row in enumerate(PLAN):
        b._build_row(idx, row, slots.get(idx, 0))

    drafts = b.drafts
    if len(drafts) != 120:
        raise SystemExit(f"[plan] 期望 120 单，实际 {len(drafts)} 单")

    # 提交时间排序（同一天按计划表顺序），再编号——这样"更早提交"与单号大小一致
    order = sorted(range(len(drafts)),
                   key=lambda i: (drafts[i]["submitted"], drafts[i]["idx"]))
    for n, i in enumerate(order, start=1):
        drafts[i]["claim"]["claim_id"] = f"C-{n:04d}"
    id_of_idx = {drafts[i]["idx"]: drafts[i]["claim"]["claim_id"] for i in order}

    claims: list[dict] = []
    golds: list[dict] = []
    xml_map: dict[str, str] = {}
    tags: dict[str, str] = {}

    for i in order:
        d = drafts[i]
        claim = d["claim"]
        cid = claim["claim_id"]
        for att in claim["attachments"]:
            att["file"] = f"claims_xml/{cid}/{att['att_id']}.xml"
            xml_map[att["file"]] = build_xml(d["cases"][att["att_id"]], COMPANY)
        rationale = d["rationale"].replace("{partner}", id_of_idx[d["party"]]) \
            if d.get("party") is not None else d["rationale"]
        claims.append(claim)
        tags[cid] = PLAN[d["idx"]].get("tag", "")
        golds.append({
            "claim_id": cid,
            "expected_status": d["status"],
            "expected_rule_ids": d["rules"],
            "expected_clause_ids": d["clauses"],
            "injected_defect": d["injected"] or "NONE",
            "rationale": rationale,
        })

    validate_gold(golds)
    return claims, golds, xml_map, tags


def validate_gold(golds: list[dict]) -> None:
    """生成期自检：条款号必须存在于制度库，规则编号/状态必须合法。"""
    book = load_policy()
    for g in golds:
        for cid in g["expected_clause_ids"]:
            if not book.has(cid):
                raise SystemExit(f"[gold] {g['claim_id']} 引用了不存在的条款 {cid}")
        for r in g["expected_rule_ids"]:
            if r not in RULE_CLAUSES:
                raise SystemExit(f"[gold] {g['claim_id']} 规则编号非法：{r}")
        if g["expected_status"] not in {"PASS", "WARN", "BLOCK", "HUMAN_REVIEW"}:
            raise SystemExit(f"[gold] {g['claim_id']} 状态非法：{g['expected_status']}")
        if g["expected_status"] == "PASS":
            if g["expected_rule_ids"]:
                raise SystemExit(f"[gold] {g['claim_id']} PASS 却带规则编号")


# -------------------------------------------------------------------- 写文件
def write_outputs(claims: list[dict], golds: list[dict], xml_map: dict[str, str],
                  tags: dict[str, str]) -> None:
    CLAIMS_PATH.write_text(
        "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in claims), encoding="utf-8")
    GOLD_PATH.write_text(
        "".join(json.dumps(g, ensure_ascii=False) + "\n" for g in golds), encoding="utf-8")
    for rel, xml in xml_map.items():
        p = SYN / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(xml, encoding="utf-8")
    SUMMARY_PATH.write_text(summary_markdown(claims, golds, tags), encoding="utf-8")


def summary_markdown(claims: list[dict], golds: list[dict],
                     tags: dict[str, str]) -> str:
    """只写分布统计，不列逐单答案。"""
    from collections import Counter

    limits = json.loads((POLICY_DIR / "city_hotel_limits.json").read_text(encoding="utf-8"))
    city_table = limits["cities"]
    level_zh = limits["meta"]["level_zh"]

    status = Counter(g["expected_status"] for g in golds)
    single = Counter(g["expected_rule_ids"][0] for g in golds
                     if len(g["expected_rule_ids"]) == 1)
    combos = Counter("+".join(g["expected_rule_ids"]) for g in golds
                     if len(g["expected_rule_ids"]) == 2)
    cities = Counter(c["trip"]["destination_city"] for c in claims)
    levels = Counter(c["employee"]["level"] for c in claims)

    # 淡旺季覆盖：按行程日期所在月份与 497 号第二条的月份集合比对
    season: dict[str, list[int]] = {c: [0, 0] for c, v in city_table.items() if v.get("peak")}
    for c in claims:
        city = c["trip"]["destination_city"]
        if city not in season:
            continue
        month = int(c["trip"]["start_date"][5:7])
        peak = city_table[city]["peak"]["months"]
        season[city][0 if month in peak else 1] += 1

    # 边界单
    def hotel_amount(c: dict) -> Decimal:
        return Decimal(next(x["amount"] for x in c["expense_lines"]
                            if x["category"] == "hotel"))

    eq_cap = over_cap_001 = 0
    for c, g in zip(claims, golds):
        city = c["trip"]["destination_city"]
        lv = c["employee"]["level"]
        d0 = date.fromisoformat(c["trip"]["start_date"])
        n = next(x["nights"] for x in c["expense_lines"] if x["category"] == "hotel")
        ctab = city_table[city]
        pk = ctab.get("peak")
        cap = (Decimal(pk["uplifted"][lv]) if pk and d0.month in pk["months"]
               else Decimal(ctab["base"][lv]))
        amt = hotel_amount(c)
        if g["expected_status"] == "PASS" and amt == cap * n:
            eq_cap += 1
        if amt == cap * n + Decimal("0.01"):
            over_cap_001 += 1
    allowance_eq = sum(1 for t in tags.values() if t == "allowance_eq")
    exempt = sum(1 for g in golds if g["injected_defect"] == "FORBIDDEN_ITEM_EXEMPTION")

    lines = [
        "# 120 单评测集分布统计",
        "",
        "> 由 `scripts/gen_claims.py` 自动生成，只含分布，不含逐单答案（逐单答案在",
        "> `_claims_gold_120.jsonl`，写规则的人不要提前读）。",
        "",
        "## 1. 状态",
        "",
        "| 状态 | 单数 |",
        "|---|---:|",
    ]
    for k in ("PASS", "WARN", "BLOCK", "HUMAN_REVIEW"):
        lines.append(f"| {k} | {status.get(k, 0)} |")
    lines += [f"| **合计** | **{sum(status.values())}** |", "", "## 2. 规则", "",
              "| 规则 | 含义 | 单数 |", "|---|---|---:|"]
    meaning = {
        "R1": "票据自身算术不平", "R2": "申报金额与附件/合计不符", "R3": "同一票据重复报销",
        "R4": "票据日期不在出差期间", "R5": "住宿超城市×职级×淡旺季限额",
        "R6": "伙食/市内交通超包干", "R7": "抬头或税号不符", "R8": "含禁报品类",
        "S1": "超标但附书面说明", "S2": "事由不匹配或过于笼统",
        "S3": "业务招待/团建合理性", "S4": "跨年票据或超时限补报",
    }
    for r in [f"R{i}" for i in range(1, 9)] + [f"S{i}" for i in range(1, 5)]:
        lines.append(f"| {r} | {meaning[r]} | {single.get(r, 0)} |")
    lines += [f"| 组合单（各含 2 个问题） | — | {sum(combos.values())} |",
              "", "组合明细：" + "、".join(f"{k}×{v}" for k, v in sorted(combos.items())),
              "", "## 3. 城市", "",
              f"覆盖 **{len(cities)}** 个城市。", "",
              "| 城市 | 单数 |", "|---|---:|"]
    for city, cnt in sorted(cities.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append(f"| {city} | {cnt} |")
    lines += ["", "## 4. 职级", "", "| 职级 | 单数 |", "|---|---:|"]
    for lv in ("minister", "director", "staff"):
        lines.append(f"| {lv}（{level_zh[lv]}） | {levels.get(lv, 0)} |")
    lines += ["", "## 5. 淡旺季覆盖（497 号第二条的 6 个城市）", "",
              "| 城市 | 旺季月份 | 旺季内 | 旺季外 |", "|---|---|---:|---:|"]
    for city, (inp, outp) in season.items():
        months = "、".join(str(m) for m in city_table[city]["peak"]["months"])
        lines.append(f"| {city} | {months} | {inp} | {outp} |")
    lines += ["", "海口含 12 月跨年旺季单（12 月出差、次年 1 月提交）。",
              "", "## 6. 边界单", "", "| 类型 | 单数 |", "|---|---:|",
              f"| 住宿恰好等于上限（PASS） | {eq_cap} |",
              f"| 住宿超上限 0.01 元（BLOCK，R5） | {over_cap_001} |",
              f"| 伙食/市内交通恰好等于包干标准、住宿仍有余额（PASS） | {allowance_eq} |",
              f"| 命中禁报词但适用豁免、判 PASS | {exempt} |",
              "", "## 7. 生成口径", "",
              "- 固定随机种子 `SEED = 20261030`；场景表手工写死，重跑逐字节一致。",
              "- 住宿限额一律取 `city_hotel_limits.json` 表内绝对值（旺季不现算）。",
              "- 票号 20 位全局唯一；只有 R3 样本故意复制（跨单重复 6 张、单内重复 1 张）。",
              "- 行程不跨月，避免\"旺季按哪个月判\"的歧义；除跨年/超时样本外，提交日都在出差结束后 30 天内。",
              "- 干净单的伙食与市内交通一律按标准顶格申报（等于包干标准，不超一分）。",
              ""]
    return "\n".join(lines)


def main() -> None:
    claims, golds, xml_map, tags = build_dataset()
    write_outputs(claims, golds, xml_map, tags)
    from collections import Counter

    st = Counter(g["expected_status"] for g in golds)
    single = Counter(g["expected_rule_ids"][0] for g in golds
                     if len(g["expected_rule_ids"]) == 1)
    combos = sum(1 for g in golds if len(g["expected_rule_ids"]) == 2)
    print(f"输入   {len(claims)} 行 -> {CLAIMS_PATH.relative_to(ROOT)}")
    print(f"答案   {len(golds)} 行 -> {GOLD_PATH.relative_to(ROOT)}")
    print(f"附件   {len(xml_map)} 份 -> {XML_ROOT.relative_to(ROOT)}/<claim_id>/*.xml")
    print(f"摘要   -> {SUMMARY_PATH.relative_to(ROOT)}")
    print("状态：" + "，".join(f"{k}={st.get(k, 0)}" for k in ("PASS", "WARN", "BLOCK", "HUMAN_REVIEW")))
    print("规则：" + "，".join(f"{k}={v}" for k, v in sorted(single.items())) + f"，组合单={combos}")


if __name__ == "__main__":
    main()
