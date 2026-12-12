"""从 497 号附表 PDF 构建 city_hotel_limits.json。

数据源：财行〔2015〕497 号 附件《中央和国家机关国内差旅住宿费标准调整表》
        （本地副本 data/policy/raw/497_table_ustc.pdf，由 pdfplumber 抽出为 _table_dump.json）

设计要点（写规则时会被问到）：
1. **旺季一律取表里的绝对值，不用 base × (1+比例) 现算。**
   表里的数字是四舍五入过的：海口其他人员 350×1.3=455，但表里写 450；
   拉萨其他人员 350×1.5=525，表里写 530。现算会和制度对不上。
2. **海口的旺季是 11-2 月，跨自然年**，判月份时必须按"月份集合"而不是区间比较。
3. 非省会城市按 497 号第三条处理：未公布当地标准的，暂按其省会城市标准执行。
   所以只建 36 个城市，查不到就 fallback 到省会。

用法：
    python scripts/build_city_hotel_limits.py
输出：
    data/policy/city_hotel_limits.json
"""
from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "policy" / "raw"
OUT = ROOT / "data" / "policy" / "city_hotel_limits.json"

SOURCE_DOC = "财行〔2015〕497号"
SOURCE_TITLE = "中央和国家机关国内差旅住宿费标准调整表"
SOURCE_URL = (
    "https://www.mof.gov.cn/gkml/caizhengwengao/wg2015/wg201512/"
    "201604/t20160421_1959846.htm"
)
EFFECTIVE_FROM = "2016-01-01"

# 表格里没有明说，但由 497 号正文第三条可推：标准是"上限"，限额内据实报销，不分房型。
LEVELS = ("minister", "director", "staff")

PROVINCE_OF = {
    "北京": "北京市", "天津": "天津市", "上海": "上海市", "重庆": "重庆市",
    "石家庄": "河北省", "太原": "山西省", "呼和浩特": "内蒙古自治区",
    "沈阳": "辽宁省", "大连": "辽宁省", "长春": "吉林省", "哈尔滨": "黑龙江省",
    "南京": "江苏省", "杭州": "浙江省", "宁波": "浙江省", "合肥": "安徽省",
    "福州": "福建省", "厦门": "福建省", "南昌": "江西省", "济南": "山东省",
    "青岛": "山东省", "郑州": "河南省", "武汉": "湖北省", "长沙": "湖南省",
    "广州": "广东省", "深圳": "广东省", "南宁": "广西壮族自治区",
    "海口": "海南省", "成都": "四川省", "贵阳": "贵州省", "昆明": "云南省",
    "拉萨": "西藏自治区", "西安": "陕西省", "兰州": "甘肃省", "西宁": "青海省",
    "银川": "宁夏回族自治区", "乌鲁木齐": "新疆维吾尔自治区",
}


def normalize_city(raw: str) -> str:
    """'河北省（石家庄）' -> '石家庄'；'广 西（南宁）' -> '南宁'；'北京市' -> '北京'。"""
    s = raw.replace(" ", "").replace("\u3000", "")
    s = s.replace("(", "（").replace(")", "）")
    m = re.search(r"（(.+?)）", s)
    if m:
        return m.group(1).strip()
    s = re.sub(r"(省|市|自治区|壮族自治区|回族自治区|维吾尔自治区)$", "", s)
    return s.strip()


def parse_months(raw: str) -> list[int]:
    """'7-9月' -> [7,8,9]；'11-2月' -> [11,12,1,2]；'' -> []。"""
    s = raw.replace(" ", "").replace("月", "")
    if not s:
        return []
    m = re.match(r"^(\d{1,2})-(\d{1,2})$", s)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if a <= b:
            return list(range(a, b + 1))
        return list(range(a, 13)) + list(range(1, b + 1))  # 跨年，如 11-2 月
    if re.match(r"^\d{1,2}$", s):
        return [int(s)]
    raise ValueError(f"无法解析旺季月份: {raw!r}")


def money(raw: str) -> Decimal | None:
    s = (raw or "").replace(" ", "").replace(",", "")
    if not s:
        return None
    return Decimal(s)


def main() -> None:
    dump = json.loads((RAW / "_table_dump.json").read_text(encoding="utf-8"))
    rows = dump["ustc"]

    cities: dict[str, dict] = {}
    for r in rows:
        cells = [c.strip() for c in r]
        # 数据行形如: 序号 | 地区 | 部级 | 司局级 | 其他人员 | 旺季期间 | 旺季部级 | 旺季司局级 | 旺季其他 | 上浮比例
        if len(cells) < 10 or not re.fullmatch(r"\d{1,2}", cells[0]):
            continue
        seq, area = int(cells[0]), cells[1]
        base = {
            "minister": money(cells[2]),
            "director": money(cells[3]),
            "staff": money(cells[4]),
        }
        if any(v is None for v in base.values()):
            raise ValueError(f"第 {seq} 行基础限额缺失: {cells}")

        city = normalize_city(area)
        peak = None
        months = parse_months(cells[5])
        if months:
            uplifted = {
                "minister": money(cells[6]),
                "director": money(cells[7]),
                "staff": money(cells[8]),
            }
            if any(v is None for v in uplifted.values()):
                raise ValueError(f"第 {seq} 行旺季限额缺失: {cells}")
            ratio = Decimal(cells[9].rstrip("%")) / Decimal(100)
            # 自检：表里的绝对值与 base×(1+比例) 应当接近但不必相等（四舍五入）
            for lv in LEVELS:
                computed = (base[lv] * (1 + ratio)).quantize(Decimal("1"))
                if abs(computed - uplifted[lv]) > Decimal(10):
                    raise ValueError(
                        f"{city} {lv} 旺季上浮价 {uplifted[lv]} 与计算值 {computed} 差超过 10 元"
                    )
            peak = {
                "months": months,
                "ratio": str(ratio),
                "uplifted": {lv: str(uplifted[lv]) for lv in LEVELS},
            }

        cities[city] = {
            "seq": seq,
            "raw_area": area,
            "province": PROVINCE_OF.get(city, ""),
            "base": {lv: str(base[lv]) for lv in LEVELS},
            "peak": peak,
        }

    missing = sorted(set(PROVINCE_OF) - set(cities))
    if missing:
        raise ValueError(f"以下城市未从表中解析到: {missing}")

    payload = {
        "meta": {
            "source_doc": SOURCE_DOC,
            "source_title": SOURCE_TITLE,
            "source_url": SOURCE_URL,
            "effective_from": EFFECTIVE_FROM,
            "unit": "CNY/人·天",
            "levels": list(LEVELS),
            "level_zh": {"minister": "部级", "director": "司局级", "staff": "其他人员"},
            "is_cap": True,
            "notes": [
                "标准为上限，限额内据实报销，不分房型（497号 第三条）",
                "旺季金额取表内绝对值，不得用 base×(1+ratio) 现算（四舍五入口径不同）",
                "非省会城市：当地标准未公布前，暂按所属省会城市标准执行（497号 第三条）",
            ],
        },
        "cities": cities,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    peak_cities = [c for c, v in cities.items() if v["peak"]]
    print(f"写出 {OUT}")
    print(f"城市 {len(cities)} 个；有淡旺季 {len(peak_cities)} 个：{peak_cities}")
    for c in ("北京", "上海", "杭州", "深圳", "大连", "海口"):
        v = cities[c]
        line = f"  {c:6s} 部级{v['base']['minister']:>6} 司局{v['base']['director']:>5} 其他{v['base']['staff']:>5}"
        if v["peak"]:
            line += f"  旺季{v['peak']['months']} x{v['peak']['ratio']} -> {v['peak']['uplifted']}"
        print(line)


if __name__ == "__main__":
    main()
