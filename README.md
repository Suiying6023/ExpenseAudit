# ExpenseAudit

面向企业财务初审的差旅报销预审系统：可确定计算的规则全部下沉到纯代码拦截或预警，模糊语义条款由模型结合制度原文判断，所有输出引用经代码逐字回查。

在线访问：[https://interv.suiying.us/audit/](https://interv.suiying.us/audit/)（经同域统一鉴权挂载于 `/audit/` 子路径，支持通过职航 `#/portal` 或访客二维码直达）

## 审核链路

```text
报销单 + 附件（数电票 XML / 票据照片 / 酒店水单）
  │
  ▼  L1 附件抽取
XML 解析 / 本地 OCR + 数字边界回查 ──(置信度 < 0.8)──▶ HUMAN_REVIEW
  │
  ▼  L2 纯代码硬规则（R1–R9 · Decimal）
算术自洽 / 跨单查重 / 行程窗口 / 36 城职级住宿标准 / 餐补与交通包干 / 抬头税号 / 禁报品类 / 30 天与跨年时限
  ├─ 命中硬违规（BLOCK）──▶ 短路终止，直接驳回（跳过大模型）
  ├─ 命中确定性预警（R5 附说明超标 / R9 逾期跨年）──▶ 产出 WARN，继续 L3
  │
  ▼  L3 制度检索 + 模型软核验 + 代码回查
按费用类型绑定必要条款 + BM25 补充检索 ──▶ SoftRuleAgent（最多 3 步）──▶ PolicyBook.quote_ok() 逐字比对
  ├─ 原文命中且未越权 ──▶ WARN / HUMAN_REVIEW
  └─ 编造条款 / 改写原句 / 越权 BLOCK / 接口异常 ──▶ 转人工复核（锚定 §531-25）
  │
  ▼  L4 结论合成与版本台账
BLOCK > HUMAN_REVIEW > WARN > PASS ──▶ SQLite AuditLedger（幂等回放 / 缺水单补件续审 / 版本锁 409）
```

- **确定性规则下沉与短路**：算术平衡、跨单发票与图片哈希查重、36 城淡旺季住宿限额（按发票价税合计核对）、伙食与市内交通多行汇总包干、抬头税号、禁报品类以及 30 天/跨年报销窗口均在 `L2` 用纯 Python + `Decimal` 计算。金额入口拒收二进制 `float`；命中硬违规直接 `BLOCK` 并跳过大模型，超标附说明（R5）与逾期跨年（R9）由 L2 确定性产出 `WARN`。
- **大模型只审模糊条款，输出由代码复核**：`L3` 负责公务事由是否敷衍、特殊说明合理性等语义判断。模型给出的条款号与引用句必须通过 `PolicyBook.quote_ok()` 的逐字子串比对，且代码禁止软规则直接输出 `BLOCK`；编造、改写、格式错误或上游故障统一转人工复核。
- **版本化台账与补件续审**：`AuditLedger` 基于 SQLite WAL 实现 `Idempotency-Key` 并发互斥与结果回放。缺少酒店水单的单据进入待补件状态，补齐后以递增 `material_version` 续审并完整保留历史裁决；针对旧版本提交人工复核返回 `409`，不覆盖已有记录。
- **子路径部署、云端默认模式与共享访客配额**：`web_ui/` 适配 `/audit/` 子路径反代，默认接入云端 `muse-ember-1.1` 模型；线上经 Nginx `auth_request` 复用职航同域 `HttpOnly` Cookie 鉴权（未登录自动跳转 `/?next=/audit/`），访客模式通过 `EXPENSE_AUDIT_AUTH_QUOTA_URL` 向本机回环 `http://127.0.0.1:18782/api/auth/consume-guest-quota` 原子扣减共享的 20 次真实模型调用额度，配额耗尽后优雅降级至离线规则模式。

## 评测与实测记录

- **120 单合成开发集离线门禁**（0 次模型调用，20 单独立盲测保持封存，详见 [offline_eval_summary.md](eval/reports/offline_eval_summary.md)）：
  - 硬违规拦截：`64/64`（100%），预期硬规则 ID 检出：`72/72`（100%）
  - 干净单误拦：`0/40`（0%；因开发集全部缺酒店水单，这 40 单均转人工待补件；材料齐备的干净单自动 `PASS` 已由独立回归测试验证）
  - 输出条款引用逐字回查：`204/204`（100%，含确定性硬规则与缺水单引用）
  - 20 份合成数电票 XML 号码与日期精确匹配：`20/20`
- **6 例边界对照实验**（详见 [architecture-20261117](experiments/architecture-20261117/README.md)）：
  - 对比“小模型一次直审”与“硬规则先审 + 一次软规则判断”：状态匹配 `5/6 → 6/6`，模型请求 `6 → 4` 次，总 Token 消耗从 `19,866` 降至 `10,119`（降低 49%）。
  - 检索消融确认：初始直审漏掉“3 天 301 元伙食”是因为 BM25 未召回包含“每天 100 元”的 `ENT-08`；单变量补入该条原文后模型立即拦截，由此确定按费用类型硬绑定必要条款的设计。
- **在线软规则冒烟**（`eval/run_live_smoke.py --live`，模型 `muse-ember-1.1`）：
  - 6 例边界单状态匹配 `5/6`（2 例硬规则短路、3 例模型完成、1 例上游临时 429 限流按预期降级转人工），输出条款引用逐字回查 `7/7`。

## 快速启动与验证

**安装依赖与环境准备**（依赖声明见 [pyproject.toml](pyproject.toml)，环境变量模板见 [.env.example](.env.example)）：

```powershell
uv venv .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
```

**启动 Web 预审工作台**（监听 `http://127.0.0.1:8790`，接口文档 `/api/docs`，支持规则模式、本地模型与云端模型切换及异步收单自动预审）：

```powershell
uv pip install --python .venv\Scripts\python.exe -r web_ui\requirements-ui.txt
.\.venv\Scripts\python.exe -X utf8 -B web_ui\app.py --port 8790
```

工作台配置、异步收单接口与部署说明见 [web_ui/README.md](web_ui/README.md)。核心 REST API（支持通过 `EXPENSE_AUDIT_DB_PATH` 配置持久化 SQLite）可通过 `uvicorn expense_audit.api:app --port 8080` 或 `docker compose up --build` 启动。

**运行全套验收**：

```powershell
# 1. 制度原文引用核对
.\.venv\Scripts\python.exe -X utf8 -B scripts\verify_policy_quotes.py

# 2. 自动化测试（128 passed, 7 项独立盲测默认跳过）
.\.venv\Scripts\python.exe -X utf8 -B -m pytest tests -q -p no:cacheprovider

# 3. 120 单开发集离线门禁
.\.venv\Scripts\python.exe -X utf8 -B eval\run_gates.py --dataset main

# 4. Web 工作台与异步收单链路验收
.\.venv\Scripts\python.exe -X utf8 -B web_ui\verify_ui.py
.\.venv\Scripts\python.exe -X utf8 -B web_ui\verify_jobs.py

# 5. 在线软规则冒烟（默认 --mock 零请求；传 --live 读取本地 .env 调用真实模型）
.\.venv\Scripts\python.exe -X utf8 -B eval\run_live_smoke.py --mock
```

## 核心代码入口

| 模块 | 文件 |
| --- | --- |
| 数据模型与票据抽取（XML / OCR） | [schemas.py](src/expense_audit/schemas.py) · [einvoice_xml.py](src/expense_audit/extractors/einvoice_xml.py) · [receipt_ocr.py](src/expense_audit/extractors/receipt_ocr.py) · [normalize.py](src/expense_audit/extractors/normalize.py) |
| L2 硬规则引擎（R1–R9）与制度库 | [hard_rules.py](src/expense_audit/rules/hard_rules.py) · [policy.py](src/expense_audit/policy.py) |
| L3 制度检索、软核验与引用复核 | [policy_rag.py](src/expense_audit/rag_soft/policy_rag.py) · [verifier.py](src/expense_audit/rag_soft/verifier.py) · [llm_client.py](src/expense_audit/llm_client.py) |
| L4 流水线、SQLite 台账与 API | [pipeline.py](src/expense_audit/pipeline.py) · [ledger.py](src/expense_audit/ledger.py) · [api.py](src/expense_audit/api.py) |
| Web 预审工作台 | [web_ui/app.py](web_ui/app.py) · [web_ui/cloud_llm.py](web_ui/cloud_llm.py) · [web_ui/local_llm.py](web_ui/local_llm.py) · [web_ui/verify_ui.py](web_ui/verify_ui.py) |
