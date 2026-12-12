# 差旅报销预审工作台

在项目根目录执行，浏览器打开 `http://127.0.0.1:8790`：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B web_ui\app.py --port 8790
```

也可双击 `web_ui\start_ui.cmd`，`Ctrl+C` 停止。纯 FastAPI + 原生静态页面，无需 Node 或 CDN；接口文档在 `/api/docs`。

## 推理模式与环境变量

工作台支持三种模式（API 请求默认 `offline`，前端初始化时若检测到云端模型已配置则自动选中 `cloud`，可随时切换）：

| 模式 | 说明 | 环境变量 / 配置来源 |
| --- | --- | --- |
| `offline`（规则模式） | 实时执行 L1/L2 核心规则与原文核验，软规则使用本地规则候选，0 模型调用 | 无需配置 |
| `cloud`（云端模型） | 调用 OpenAI 兼容云端接口执行 L3 条款复核，输出经 `verify_soft_candidates` 逐字回查；异常自动转人工 | `EXPENSE_AUDIT_BASE_URL`、`EXPENSE_AUDIT_API_KEY`、`EXPENSE_AUDIT_MODEL`（未设时只读解析项目根目录 `.env`，密钥不暴露给前端或台账） |
| `local`（本地模型） | 调用回环或内网推理服务（默认 `http://127.0.0.1:18088`，`qwen4-256k`），拒绝公网与带凭据地址 | `AUDIT_LOCAL_LLM_BASE_URL`、`AUDIT_LOCAL_LLM_API_KEY` |

其他可选环境变量：
- `AUDIT_RATE_LIMIT_PER_MINUTE`：单进程按连接 IP 限流，默认 `180`。
- `AUDIT_QWEN_BENCHMARK_PATH`：本机基准报告路径，未设置时读取随包副本 `web_ui/reports/qwen-benchmark.md`。

## 主要接口与目录

- **核心接口**：`POST /api/audit`（同步预审）、`POST /api/claims/ingest`（异步收单立即返回 `202`，后台线程自动唤醒当前模式预审）、`GET /api/jobs` / `GET /api/jobs/{run_id}`（实时 4 阶段进度）、`POST /api/runs/{run_id}/review`（追加人工复核，旧版本返回 `409`）、`POST /api/runs/{run_id}/supplement`（补酒店水单升版续审）、`GET /api/cloud-llm/status`、`GET /api/local-llm/status`。
- **内部文件**：
  - `claims_catalog.py` 与 `hotel.xml`：工作台独立维护的 6 张企业差旅单与数电票模板；
  - `cloud_llm.py` / `local_llm.py`：云端与本地模型适配器；
  - `reports.py`：白名单读取评测与基准报告（原始文件存在时优先读取，否则使用 `web_ui/reports/` 随包副本）；
  - `data/audit_ledger.sqlite3`：隔离台账，支持传口令 `RESET_AUDIT_LEDGER` 重置（写入进行中返回 `409`）。

## 服务器部署

部署需同步 `src/`、`data/policy/`、`experiments/architecture-20261117/` 与整个 `web_ui/`：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r web_ui/requirements-ui.txt
.venv/bin/python -B web_ui/app.py --host 0.0.0.0 --port 8790
```

使用单进程运行，不加多 worker。

## 验收

```powershell
.\.venv\Scripts\python.exe -X utf8 -B web_ui\verify_ui.py
.\.venv\Scripts\python.exe -X utf8 -B web_ui\verify_jobs.py
```

两套脚本均使用临时 SQLite 与模拟传输，不发起真实模型调用。
