"""校验制度库：每条 `531-xx` / `497-xx` 条款的正文必须能在财政部原文里逐字找到。

这是 WP1a 的验收脚本之一。目的不是"看起来像原文"，而是证明：
**我们引用的每一句，都能回到财政部官网原文的对应位置。**

`ENT-xx` 是公司自定条款，不参与原文核对，只检查格式与必填要素。

用法：
    python scripts/verify_policy_quotes.py
退出码非 0 表示有条款对不上原文。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from expense_audit.policy import load_policy, normalize  # noqa: E402

RAW = ROOT / "data" / "policy" / "raw"
# 条款来源 -> 原文文件（pdfplumber / html 抽出的纯文本）
SOURCE_FILES = {
    "531": RAW / "531_mof_notice.txt",
    "497": RAW / "497_mof_notice.txt",
}

# 497 号正文在网页里只有通知部分，三条要点用短句核对；完整表格另由 JSON 承载。
ENT_REQUIRED_HINTS = {
    "ENT-02": ["购买方名称", "纳税人识别号"],
    "ENT-03": ["不予报销"],
    "ENT-07": ["发票号码", "SHA-256"],
    "ENT-08": ["100", "80"],
    "ENT-09": ["价税合计"],
}


def main() -> int:
    book = load_policy()
    sources = {
        k: normalize(p.read_text(encoding="utf-8"))
        for k, p in SOURCE_FILES.items()
        if p.exists()
    }
    if len(sources) != len(SOURCE_FILES):
        missing = [str(p) for p in SOURCE_FILES.values() if not p.exists()]
        print(f"缺少原文文件：{missing}", file=sys.stderr)
        return 2

    failures: list[str] = []
    checked = 0
    for cid in sorted(book.clauses):
        clause = book.clauses[cid]
        src = clause.source
        body = normalize(clause.body)

        if src in sources:
            checked += 1
            if body not in sources[src]:
                # 定位第一处不一致，方便人工修
                lo, hi = 0, len(body)
                while lo < hi:  # 找最长公共前缀
                    mid = (lo + hi + 1) // 2
                    if body[:mid] in sources[src]:
                        lo = mid
                    else:
                        hi = mid - 1
                failures.append(
                    f"§{cid} 与原文不符：前 {lo}/{len(body)} 字能对上。\n"
                    f"    能对上: …{body[max(0, lo-30):lo]}\n"
                    f"    对不上: {body[lo:lo+40]!r}"
                )
        elif src == "ENT":
            for hint in ENT_REQUIRED_HINTS.get(cid, []):
                if hint not in clause.body:
                    failures.append(f"§{cid} 缺少必要要素 {hint!r}")
        else:
            failures.append(f"§{cid} 来源未知：{src!r}")

    print(f"条款总数 {len(book)}；其中与财政部原文逐字核对 {checked} 条")
    by_src: dict[str, int] = {}
    for c in book.clauses.values():
        by_src[c.source] = by_src.get(c.source, 0) + 1
    print("按来源统计：" + "，".join(f"{k}={v}" for k, v in sorted(by_src.items())))

    if failures:
        print(f"\n失败 {len(failures)} 条：")
        for f in failures:
            print("  - " + f)
        return 1

    print("全部通过：国标条款逐字可回溯到财政部原文，企业条款要素齐全。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
