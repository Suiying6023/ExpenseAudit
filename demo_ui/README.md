# 差旅报销智能预审演示台

[在线演示](https://audit.suiying.us/) · 公网实例使用合成样本；默认离线，不调用真实模型。

在项目根目录启动，浏览器打开 http://127.0.0.1:8790 ：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B demo_ui\app.py --port 8790
```

也可双击 `demo_ui/start_demo.cmd`。单页原生 HTML/CSS/JS，使用现有 FastAPI、Uvicorn、Pydantic 与 httpx；无需 Node 或 CDN。默认离线、仅监听本机。按 Ctrl+C 停止。

## 运行模式

页面初始为「离线演示」，启动、加载看板及所有离线审计均不访问模型。只有点击「探测本地服务」或「本地 Qwen4-35B 私有化实时推理」才读取 `/health`、`/status`。模型需在线、已加载、名称为 `qwen4-256k` 且空闲才进入实时模式；未启动时页面提示执行 `qwen`。

实时审核在 L2 未拦截时，调用一次本地 `/v1/chat/completions`。低思考档、思考预算 1024 token、总输出上限 3072 token；连接超时 2 秒、读取超时 120 秒，不自动重试。模型仅输出软规则候选，继续调用现有 `verify_soft_candidates`。服务不可用、超时、截断、非法 JSON 或裁决不一致均转人工。缺水单补件使用页面当前所选模式。同键回放不再次调用模型，页面区分原请求指标与本次零新增调用。

默认服务根地址为 `http://127.0.0.1:18088`；运维可通过 `DEMO_LOCAL_LLM_BASE_URL` 设置回环或内网 IP（也接受尾部 `/v1`）。拒绝公网地址、任意 URL 路径和 URL 内嵌凭据；HTTP 客户端禁用环境代理和重定向。若 Strata 启用了认证，将 `DEMO_LOCAL_LLM_API_KEY` 配置在服务端环境中，页面、状态接口和错误信息均不返回密钥，也不读取项目其他模型凭据。

实时指标采用响应 `usage` 的输入、输出和总 token；端到端估算吞吐为输出 token / 请求总耗时，包含预填充。若服务返回 `timings.predicted_per_second`，另列引擎解码速度。历史 33.3–36.8 token/s 是短任务解码基准，与现场端到端值分别展示。

建议演示顺序：300 元通过 → 301 元 R6 拦截 → 总额 R2 拦截 → 模糊公务事由 → 跨年补报 → 缺水单、补水单、人工复核 → 两个故障按钮 → ENT-08 消融复盘。页面支持主题切换、修改参数与历史任务回看。流水线高亮是计算完成后的讲解回放。

当前操作调用核心 XML 解析、硬规则、BM25、引用核验及账本。离线模式的软规则候选由覆盖六个案例的本地逻辑生成；实时模式改为本地 Qwen 输出。模拟酒店水单使用固定 OCR 框与固定字段映射，金额原文回查调用现有 OCR 模块。包干案例无需发票，展示申请 JSON 原文锚点。新酒店任务依据实验 XML 模板生成独立演示票号，续审复用同一原件。

发布副本从六例 `claim_summary` 补充固定合成身份来构造演示输入，酒店模板位于 `demo_ui/fixtures/hotel.xml`。历史实验摘要保持原有字段与统计口径。

四个面板分别呈现案例输入、四层审计、隔离账本与人工处理、历史消融实验。硬规则 R1–R8 全部执行；出现 BLOCK 后跳过 L3。引用验真检查出处与软规则权限；论据是否支持结论单独评估。

账本写入 `demo_ui/data/demo_ledger.sqlite3`。`demo_runs` 保存输入与展示轨迹，核心 `audit_runs`、`seen_invoices`、`human_reviews` 记录裁决、查重与追加复核。补件使用新执行键与新材料版本并关联原记录；原始裁决保持可回放。人工审批关联当时的材料版本，原版本审批不会自动批准新材料；历史版本可查看，复核操作针对最新版本。

实验看板只读 `experiments/architecture-20261117/` 中的 `results.json`、`retrieval-ablation.json`、`offline-checks.json`、`cases.json`。2026-11-17 的 6 个自造诊断案例中，直接模型审核匹配 5/6，分层审核匹配 6/6；这组数值衡量该次诊断样本的状态匹配，不代表产品准确率。ENT-08 复测独立展示，不并入两臂汇总。跨年案例中的 2027-02-15 是固定演示输入日期。

验收：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B demo_ui\verify_demo.py
```

验收使用 `demo_ui/data/` 内的临时 SQLite 库并自动清理，覆盖首页、全部演示 API、六类结论、Decimal 边界、R7 抬头核验、伪造引用、同键回放、真实 409、人工记录、补件与实验数据一致性。API 文档位于 `/api/docs`。

新增验收使用 `httpx.MockTransport` 检查本地状态、不可达、忙碌、真实请求格式、有效/伪造引用、越权 BLOCK、无效 JSON、Token 统计、幂等零新增请求、限流与路径白名单；不会启动模型或请求真实推理服务。

## 120 单评测与本地性能来源

看板优先读取仓库内的 `eval/reports/gates_main.json`、`eval/reports/offline_eval_summary.md`；缺少时读取 `demo_ui/reports/` 的随包副本。本地性能报告固定读取 `demo_ui/reports/qwen-benchmark.md`。随包报告于 2026-12-06 核对并移除机器路径，文件通过固定名称白名单提供，客户端无法指定磁盘路径。

120 单报告包含 61/64 硬违规召回、0/40 干净单误拦、192/192 引用回查、20/20 XML 与原工程 97 项 pytest 通过。当前发布副本的核心测试分母为 55，演示检查另外统计，见 [发布验证](../docs/VALIDATION.md)。看板同时保留 3 单 R5 漏拦、四态与旧金标一致率 50.83%、120 单缺水单和干净单自动通过 0/40。未重新运行核心评测或读取封存金标。

本地报告为 2026-12-04 的 6GB RTX 3060 Laptop / 40GiB DDR5 小样本实测：短任务 33.3–36.8 token/s、实际任务 26.7–27.6 token/s、llama.cpp 默认 9.0–10.4 token/s；249,878 token 三针检索通过，首次完整回答 509.02 秒，前缀复用追问 0.91 秒。

## OCI ARM64 部署

同步项目核心源码、`data/policy/`、`experiments/architecture-20261117/` 与 `demo_ui/` 的源码、静态文件和随包报告；排除 `demo_ui/data/`、数据库与日志，不需要模型权重或本机配置。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r demo_ui/requirements-demo.txt
.venv/bin/python -B demo_ui/app.py --host 0.0.0.0 --port 8790
```

默认仍为离线模式，模型地址指向 OCI 自身回环地址。使用公网演示时只提交演示样本；页面中的内网隐私说明适用于客户端与推理服务均部署在内网的方式。

单进程按实际连接 IP 限流，默认每分钟 180 次请求，超过返回 429 / `Retry-After: 60`；可用 `DEMO_RATE_LIMIT_PER_MINUTE` 调整。启动时关闭代理头信任，客户端伪造 `X-Forwarded-For` 无法绕过限流；位于反向代理后时，其连接共享同一限流配额。状态响应仅返回白名单字段，静态文件与报告使用固定文件名，修改操作拒绝跨站来源。

页面「重置演示账本」需点击确认，清空隔离库的运行、票据、版本与人工意见，保留案例、规则和报告。正在执行审核或复核时返回 409，避免重置与写入交叉。该单进程机制适用于现场演示；不要使用多 worker 启动。
