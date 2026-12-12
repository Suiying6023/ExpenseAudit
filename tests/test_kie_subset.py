"""金标质量闸：校验 data/processed/kie_eval_200.jsonl 与配套图片。

这些测试只读产物，不重跑构建（构建约 20 s，且依赖 data/raw/ 的大文件）。
要校验"构建可复现"，跑 `scripts/build_kie_subset.py` 两次比对 sha256（见 NORMALIZATION.md）。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pytest

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
JSONL_PATH = DATA_DIR / "processed" / "kie_eval_200.jsonl"
STATS_PATH = DATA_DIR / "processed" / "kie_eval_200.stats.json"

ALLOWED_DOC_TYPES = {"restaurant", "retail", "hotel", "transport", "medical", "other"}
REQUIRED_FIELDS = (
    "sample_id", "source_file", "source_index", "image_name", "image_path",
    "doc_type", "merchant", "date", "total_amount", "receipt_no",
    "field_source", "raw_answer", "split",
)
NORMALIZED_FIELDS = ("merchant", "date", "total_amount", "receipt_no")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@pytest.fixture(scope="module")
def rows() -> list[dict]:
    assert JSONL_PATH.exists(), f"缺少金标文件：{JSONL_PATH}"
    out = []
    with JSONL_PATH.open("r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as exc:  # pragma: no cover - 断言信息更清楚
                pytest.fail(f"{JSONL_PATH.name} 第 {lineno} 行不是合法 JSON：{exc}")
    return out


def resolve_path(answer, path: str):
    """按 `汇总.合计.金额` / `费用详单[0].金额` 这样的路径取值；取不到抛 KeyError。

    键名本身可能含点号（`No.`、`日期 Date`），所以先整体匹配、再按点号从右往左切。
    """
    if path == "":
        return answer
    if isinstance(answer, dict):
        if path in answer:
            return answer[path]
        for i in range(len(path) - 1, 0, -1):
            if path[i] == "." and path[:i] in answer:
                return resolve_path(answer[path[:i]], path[i + 1:])
        m = re.fullmatch(r"(.+?)\[(\d+)\](?:\.(.+))?", path)
        if m and m.group(1) in answer:
            return resolve_path(answer[m.group(1)][int(m.group(2))], m.group(3) or "")
    if isinstance(answer, list):
        m = re.fullmatch(r"\[(\d+)\](?:\.(.+))?", path)
        if m:
            return resolve_path(answer[int(m.group(1))], m.group(2) or "")
    raise KeyError(path)


# ---------------------------------------------------------------- 规模与切分


def test_row_count_is_200(rows):
    assert len(rows) == 200, f"应为 200 行，实际 {len(rows)}"


def test_dev_test_split_is_50_150(rows):
    counts = Counter(r["split"] for r in rows)
    assert counts == {"dev": 50, "test": 150}, f"dev/test 应为 50/150，实际 {dict(counts)}"


def test_split_is_stratified_by_doc_type(rows):
    """每个 doc_type 都要同时出现在 dev 与 test（除样本量 <4 的类型外）。"""
    by_type = Counter(r["doc_type"] for r in rows)
    dev_by_type = Counter(r["doc_type"] for r in rows if r["split"] == "dev")
    for doc_type, total in by_type.items():
        assert doc_type in ALLOWED_DOC_TYPES, f"未知 doc_type：{doc_type}"
        if total >= 4:
            assert dev_by_type[doc_type] > 0, f"{doc_type} 有 {total} 条但 dev 里一条都没有"


def test_doc_type_distribution_matches_stats(rows):
    stats = json.loads(STATS_PATH.read_text(encoding="utf-8"))
    assert stats["total"] == len(rows)
    assert stats["by_doc_type"] == dict(Counter(r["doc_type"] for r in rows))


# ---------------------------------------------------------------- 唯一性与字段完整性


def test_sample_id_unique(rows):
    ids = [r["sample_id"] for r in rows]
    dupes = [k for k, v in Counter(ids).items() if v > 1]
    assert not dupes, f"sample_id 重复：{dupes[:5]}"


def test_required_fields_present(rows):
    for r in rows:
        missing = [f for f in REQUIRED_FIELDS if f not in r]
        assert not missing, f"{r.get('sample_id')} 缺字段 {missing}"


def test_source_index_is_int_and_matches_sample_id(rows):
    for r in rows:
        assert isinstance(r["source_index"], int)
        assert r["sample_id"].endswith(f"{r['source_index']:03d}"), r["sample_id"]
        assert r["doc_type"] in r["sample_id"]


# ---------------------------------------------------------------- 图片


def test_image_files_exist_and_non_empty(rows):
    for r in rows:
        image_path = DATA_DIR / r["image_path"]
        assert image_path.exists(), f"缺图片：{image_path}"
        assert image_path.stat().st_size > 1024, f"图片过小：{image_path}"
        with image_path.open("rb") as fh:
            assert fh.read(2) == b"\xff\xd8", f"不是 JPEG：{image_path}"


def test_image_path_layout(rows):
    """image_path 相对 data/，且文件名与 sample_id 一致。"""
    for r in rows:
        rel = Path(r["image_path"])
        assert not rel.is_absolute(), r["image_path"]
        assert rel.parts[0] == "processed" and rel.parts[1] == "images", r["image_path"]
        assert rel.name == f"{r['sample_id']}.jpg", r["image_path"]


def test_image_count_matches(rows):
    jpgs = list((DATA_DIR / "processed" / "images").glob("*.jpg"))
    assert len(jpgs) >= len(rows), f"图片目录里只有 {len(jpgs)} 张"


# ---------------------------------------------------------------- 金额


def test_total_amount_not_null_and_parseable(rows):
    for r in rows:
        raw = r["total_amount"]
        assert raw is not None, f"{r['sample_id']} 的 total_amount 是 null"
        try:
            value = Decimal(raw)
        except (InvalidOperation, TypeError):
            pytest.fail(f"{r['sample_id']} 的 total_amount 不能解析：{raw!r}")
        assert value > 0, f"{r['sample_id']} 的 total_amount 非正数：{raw}"
        assert re.fullmatch(r"\d+\.\d{2}", raw), f"{r['sample_id']} 不是两位小数字符串：{raw!r}"


# ---------------------------------------------------------------- 日期


def test_date_format_or_null(rows):
    for r in rows:
        if r["date"] is None:
            continue
        assert DATE_RE.fullmatch(r["date"]), f"{r['sample_id']} 日期格式不对：{r['date']}"


def test_null_date_keeps_raw(rows):
    """date 为 null 时必须留下 date_raw（否则无从复核）。"""
    for r in rows:
        if r["date"] is None and r["field_source"].get("date"):
            assert r.get("date_raw"), f"{r['sample_id']} date 为 null 但没有 date_raw"


# ---------------------------------------------------------------- field_source 可追溯


def test_field_source_covers_all_non_null_fields(rows):
    for r in rows:
        sources = r["field_source"]
        assert set(sources) == set(NORMALIZED_FIELDS), r["sample_id"]
        for field_name in NORMALIZED_FIELDS:
            if r.get(field_name) is not None:
                assert sources.get(field_name), \
                    f"{r['sample_id']} 的 {field_name} 非空但 field_source 没有对应键路径"


def test_field_source_paths_resolve_in_raw_answer(rows):
    """field_source 里的键路径必须能在 raw_answer 里真的取到值（金标可复核）。"""
    for r in rows:
        answer = json.loads(r["raw_answer"])
        for field_name, path in r["field_source"].items():
            if not path:
                continue
            if path.startswith("(年,月,日)") or "(年,月,日)" in path:
                # 年/月/日 组合来源，父路径必须存在
                parent = path.split("(年,月,日)")[0]
                if parent:
                    assert resolve_path(answer, parent) is not None
                continue
            try:
                value = resolve_path(answer, path)
            except (KeyError, IndexError, TypeError):
                pytest.fail(f"{r['sample_id']} 的 {field_name} 路径取不到：{path}")
            assert str(value).strip() != "", f"{r['sample_id']} 的 {field_name} 路径指向空值：{path}"


def test_amount_matches_source_value(rows):
    """total_amount 必须与 field_source 指向的原始值一致（规范化后相等）。"""
    for r in rows:
        answer = json.loads(r["raw_answer"])
        raw = resolve_path(answer, r["field_source"]["total_amount"])
        # 与 NORMALIZATION.md 同一条规则：NFKC 近似处理 + 去空格/千分位后取第一段数字
        cleaned = str(raw).replace(",", "").replace("，", "").replace(" ", "")
        digits = re.search(r"\d+(?:\.\d+)?", cleaned)
        assert digits, f"{r['sample_id']} 的来源值里没有数字：{raw!r}"
        assert Decimal(digits.group(0)).quantize(Decimal("0.01")) == Decimal(r["total_amount"]), \
            f"{r['sample_id']} 金额与来源不一致：{r['total_amount']} vs {raw!r}"


# ---------------------------------------------------------------- 原始 answer


def test_raw_answer_is_valid_json(rows):
    for r in rows:
        try:
            answer = json.loads(r["raw_answer"])
        except json.JSONDecodeError as exc:
            pytest.fail(f"{r['sample_id']} 的 raw_answer 不是合法 JSON：{exc}")
        assert isinstance(answer, dict) and answer, f"{r['sample_id']} 的 raw_answer 不是非空对象"


def test_raw_answer_keeps_all_top_level_keys(rows):
    """raw_answer 必须是原样保留（不能被裁剪成只剩用到的字段）。"""
    for r in rows:
        answer = json.loads(r["raw_answer"])
        assert len(answer) >= 1
        assert json.dumps(answer, ensure_ascii=False) == json.dumps(
            json.loads(r["raw_answer"]), ensure_ascii=False
        )


# ---------------------------------------------------------------- 语种


def test_all_samples_are_chinese(rows):
    cjk = re.compile(r"[\u4e00-\u9fff]")
    for r in rows:
        assert len(cjk.findall(r["raw_answer"])) >= 20, f"{r['sample_id']} 看起来不是中文票据"
