# 数据入口

| 目录 | 用途与入口 |
| --- | --- |
| `raw/cc-ocr/` | 上游 TSV 与[原始说明](raw/cc-ocr/README.md)，只读 |
| `processed/` | 200 张归一化票据；[归一化说明](processed/NORMALIZATION.md)记录筛选、字段选择与口径依据 |
| `policy/` | [制度正文](policy/travel_policy_v2026.md)、住宿限额、禁报词表；`raw/` 保存原文，只读 |
| `synthetic/` | 20 份 XML、120 单开发集、20 单独立盲测；[外部格式](synthetic/CLAIM_FORMAT.md)与[原始分布](synthetic/CLAIMS_120_SUMMARY.md) |

现有生成器和数据文件已就绪；生成命令会覆盖产物，按需执行。主集生成器只依赖制度与数据格式，不导入硬规则实现，避免用实现行为反推答案。

## 使用边界

- 金标与审核实现隔离。日常开发不读取报销单金标；独立盲测输入、金标及附件一起封存。
- XML 是合成简化样本，`Signature` 只有自定义 SHA-256 摘要，不含税务机关签名、动态二维码与完整业务扩展。
- KIE 字段仅来自原始 `answer`，缺失值保留为空；语言、单据类型、非空字段分别确定指标分母。

## 制度维护

制度共 31 条：18 条 `531-xx`、3 条 `497-xx` 和 10 条企业细则 `ENT-xx`。解析格式见 [policy.py](../src/expense_audit/policy.py)，原文回查执行：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B scripts\verify_policy_quotes.py
```

住宿标准来自 `scripts/build_city_hotel_limits.py`；旺季取表内绝对值，海口与拉萨的取整结果不按比例重算。禁报词及语境豁免见 `policy/forbidden_items.json`。

财政部正文为 `531_mof_notice`、`497_mof_notice`；住宿表保存在 `497_table_ustc.txt`、`497_table_cas.pdf/.txt`、`detail_table_cpu.htm/.txt`，抽表中间结果为 `_table_dump.json`，仅用于来源核对。

## CC-OCR 采集记录（2026-10-23）

来源：HuggingFace `wulipc/CC-OCR`（MIT）。
TSV 列：`index` / `image`(base64 JPEG) / `image_name` / `question` / `answer`(JSON 真值) / `category` / `l2-category` / `split`。

| 本地文件 | 体积 | 总行数 | 中文行数 | 含金额/票据字段的中文样本 |
| --- | ---: | ---: | ---: | ---: |
| `kie__open_category__COLD_SIBR_400.tsv` | 184.6 MB | 400 | 331 | **291**（医疗门诊发票、收费票据、收据） |
| `kie__open_category__COLD_CELL_600.tsv` | 155.7 MB | 600 | 600 | **437**（餐饮结账单、出入库单、预算表） |
| `kie__constrained_category__EPHOIE_SCUT_311.tsv` | 56.1 MB | 311 | 311 | 0（学籍表，不进报销评测） |

合计 **728 张中文票据 + 字段级 JSON 真值**。

### 实测要点

1. **各票种 JSON Schema 不统一**（`open_category`）：餐饮单为 `应付金额/菜品详单/菜目小计`，医院收据为 `合计/费用祥单/收据号`，需先归一化到 `(merchant, date, total_amount)` 再评测。
2. **图像为真实拍摄**：热敏纸存在约 15° 倾斜、折痕与打码块，工程落地上需要考虑倾斜校正。
3. **RapidOCR 表现**：中文热敏票据逐字识别准确，CPU 单张约 1.6–2.4 s；英文密排单约 6.5 s 且存在错字，评测分母按语言分层统计。
