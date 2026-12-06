# ExpenseAudit：可追溯的差旅报销预审

**[打开在线交互 Demo →](https://audit.suiying.us/)** · 合成样本、默认离线，可演示规则拦截、引用回查、幂等回放与补件续审。

[![Offline tests: 55/55, 2026-12-06](https://img.shields.io/badge/offline_tests-55%2F55_%7C_2026--12--06-2f6f4e)](docs/VALIDATION.md)
[![Policy quotes: 21/21, 2026-12-06](https://img.shields.io/badge/policy_quotes-21%2F21_%7C_2026--12--06-2f6f4e)](docs/VALIDATION.md)

将报销单、数电票 XML 和票据图片转为结构化事实，通过金额规则、制度检索与引用回查，输出 **通过、提示、拦截、转人工** 四态意见。系统提供预审依据，审批决定由业务人员处理。

金额和限额由代码核对，公务目的与例外情况由模型辅助理解，每条意见保留规则、条款号和引用原文。重复请求回放历史结果，补充材料使用新的材料版本。

**2026-12-06 发布副本离线验证：55/55 项测试通过，0 跳过、0 失败；21/21 条国标引用回查通过，真实模型调用 0 次。** 环境、范围和验证记录见 [VALIDATION](docs/VALIDATION.md)。

## 业务问题

- 附件格式不同：XML 有结构化字段，图片需要 OCR，抽取结果需要追溯到原文。
- 同一笔费用涉及不同判断：总额是否多报可以精确计算，事由是否充分需要结合制度解释。
- 结论需要证据：引用存在、引用与结论相关，是两个独立问题。
- 审核需要续办：员工会重复提交、补酒店水单；系统需要保留每次材料与预审结果。

技术栈：Python、Pydantic、Decimal、BM25、SQLite、FastAPI；图片抽取可选 RapidOCR。

## 四层流水线

```mermaid
flowchart TB
    I["报销单与附件引用"] --> G{"执行键 / 材料版本检查"}
    G -->|"已有完成记录"| REPLAY["回放已保存结果"]
    G -->|"取得执行权"| X

    subgraph L1["L1 异构解析"]
        X["XML 直接解析 / 可选 OCR 与模型字段映射"]
        X --> A["AttachmentDoc：Decimal 金额与金额原文定位"]
    end

    subgraph L2["L2 Decimal 硬规则"]
        H["R1–R8：金额、查重、日期、限额、抬头与品类"]
        H --> B{"存在 BLOCK？"}
    end

    subgraph L3["L3 BM25 软规则与原文回查闸"]
        K["费用类型绑定必要条款 + BM25 补充检索"]
        K --> M["模型提出软规则候选 / 按需查询条款与标准"]
        M --> V["条款号存在 + 引用子串回查 + 严重级别检查"]
        V --> S["保留 WARN / HUMAN_REVIEW；无效候选转人工"]
    end

    subgraph L4["L4 WAL 幂等状态机与补件续审"]
        O["四态合成：BLOCK 优先于 HUMAN_REVIEW、WARN、PASS"]
        O --> DB["SQLite 保存版本、结果与票据台账；文件库启用 WAL"]
        DB --> R["人工意见追加留痕"]
        DB --> P["有缺件：PENDING_SUPPLEMENT"]
        P --> U["补酒店水单 → 下一材料版本续审"]
    end

    A --> H
    A -->|"低置信度意见"| O
    B -->|"是：短路软审"| O
    B -->|"否，且客户端可用"| K
    B -->|"否，软审启用但客户端不可用：转人工"| O
    S --> O
    U --> G
```

图示为当前代码流程。补件、并发互斥、客户端注入与重启回放已通过离线测试；当前完整 HTTP 链路的真实模型效果与端到端性能尚未测量。历史六例实验采用预检索后一次模型判断。

### L1：先抽取事实，再检查可追溯性

XML 解析直接构造 `Decimal` 金额。图片路径先运行 OCR，再由模型映射字段，将总金额回查到 OCR 文本框，保留文本、坐标和置信度；低置信度附件转人工。当前图片定位重点覆盖总金额，离线测试使用模拟 OCR 输入。图片 OCR 精度、税务机关签名与发票真伪未验证，端到端 VLM 仅保留接口。

### L2：可计算的约束交给 Decimal

金额契约拒绝二进制 `float`，接受字符串、整数或 `Decimal`。八类硬规则覆盖票据金额勾稽、申报总额与明细、重复票据、行程日期窗口、住宿限额、伙食与市内交通包干、购买方信息、禁报品类。

在制度样本中，三天伙食标准为每天 100 元，`Decimal("100.00") × 3 = 300.00`；申报 301 元由 R6 直接拦截，并停止软规则调用。制度来源与企业自定细则见 [制度样例说明](data/policy/README.md)。

### L3：必要条款绑定、补充检索与引用核验

费用类型决定必须出现的条款：伙食与市内交通绑定 `ENT-08`，住宿绑定限额与水单要求。BM25 补充其他上下文，词项采用中文单字、相邻双字与英文数字。软规则组件支持检索、按条款号取全文和住宿标准查询，默认三轮工具交互，上限后可追加一次无工具收敛调用。

引用闸只接受 `WARN` 或 `HUMAN_REVIEW` 候选。条款号不存在、原文无法逐字回查或候选越权给出 `BLOCK`，都会产生转人工意见。原文回查验证出处；历史反例中，真实伙食条款被用于解释公务目的仍通过检查，论据与结论的相关性尚无独立验证器。

### L4：执行状态、业务结论与材料版本分开保存

执行键主键、材料版本唯一索引、状态 `CHECK` 与 `BEGIN IMMEDIATE` 管理执行权和回放。文件数据库启用 WAL；默认应用使用内存数据库。同版本同内容回放，同版本不同内容返回冲突；新版本保存新结果及历史，不重复登记原发票。

`POST /claims/{claim_id}/supplement` 接收水单路径和费用行关联。当前水单检查确认关联文件存在且非空，未核对内容、金额或真伪。`DONE` 表示本次执行完成，业务仍可处于 `PENDING_SUPPLEMENT`；补齐材料后继续预审，缺少模型客户端时软规则交人工。`GET /claims/{claim_id}` 返回当前结果及审核历史。

```mermaid
flowchart LR
    C1["首次提交：材料版本1"] --> RUN["解析与预审"]
    RUN --> V1["保存版本1结果"]
    V1 --> NEED["缺件：PENDING_SUPPLEMENT"]
    AGAIN["同版本、同内容再次请求"] --> REPLAY["回放已保存结果"]
    NEED --> ADD["补水单路径与费用行关联"]
    ADD --> C2["版本2：检查连续性与前版完成状态"]
    C2 --> NEXT["再次预审并保存结果"]
    V1 --> HISTORY["保留各版本结果与人工意见"]
    NEXT --> HISTORY
```

## 已验证指标

### 2026-11-17：六例架构对照

模型为 `ernie-5.5-flash-preview`，分母为 6 个预先写定期望的合成诊断案例。两臂使用相同报销单、解析结果和 12 条检索原文；分层增加硬规则与固定标准，并收窄模型职责。该对照同时改变了架构和提示职责。

| 指标 | 一次模型直审 | 硬规则先审＋一次软审 |
|---|---:|---:|
| 最终状态匹配 | 5/6＝83.33% | 6/6＝100% |
| 处理 6 例的模型请求数 | 6 | 4 |
| 各臂返回的总 tokens | 19,866 | 10,119 |
| 各臂 6 条记录耗时之和 | 66.580 秒 | 30.573 秒 |

以直审为分母，tokens 减少 49.06%，记录耗时减少 54.08%。计时未统一覆盖 XML 解析、检索和全部本地处理，不能用作端到端延迟。样本用于诊断，未独立留出；状态匹配不评价依据是否适用。

去敏逐例结果、计时口径和可复算脚本见 [实验档案](experiments/architecture-20261117/README.md)。

### ENT-08：只补一条制度的检索消融

“三天伙食 301 元”最初被直审判为 `PASS`：五组短查询各取 Top3，合并为 12 条制度，仍漏掉每天 100 元的具体标准。硬规则 R6 按固定标准拦截。

随后保持同一模型、系统提示、报销单、附件解析与原有 12 条制度，仅追加 `ENT-08` 原文。新增一次请求得到 `BLOCK`，指出超额 1 元；使用 3,637 tokens，记录耗时 10.669 秒。这一例单独统计，未并入六例分数。当前实现按费用类型绑定必要条款，再由 BM25 补充上下文。

### 2026-12-06：120 单合成开发集离线评测

源工程记录时间为 `2026-12-06T06:57:45.948402+00:00`，即 UTC+8 当日 14:57:45。真实模型调用为 0，另使用 20 份合成 XML 检查号码与日期。

| 指标 | 分子 / 分母 | 结果 |
|---|---:|---:|
| XML 号码与日期同时匹配 | 20/20 份 | 100% |
| 硬违规单拦截召回率 | 61/64 单 | 95.31% |
| 干净单误拦为 BLOCK | 0/40 单 | 0% |
| 预期硬规则 ID 检出 | 68/72 对 | 94.44% |
| 输出引用原文回查 | 192/192 条 | 100% |
| 必要条款绑定覆盖 | 515/515 单据×条款对 | 100% |
| 住宿标准可查询 | 120/120 单 | 100% |
| 离线四态与旧参考一致 | 61/120 单 | 50.83% |
| 最终转人工 | 59/120 单 | 49.17% |
| 缺水单待补件标记 | 120/120 单 | 100% |

3 张参考硬违规单漏拦：住宿规则使用不含税金额，参考按价税合计判断；另 1 张同样漏掉住宿规则，但被其他规则拦截，所以规则 ID 漏检为 4/72。全部 120 单都只有发票、缺水单，原 40 张 PASS 单转人工，干净单自动通过为 0/40。必要条款绑定覆盖率只衡量输入覆盖；引用回查只衡量出处。

本仓仅发布 [120 单聚合摘要](eval/reports/offline_eval_summary.md) 和 [门禁统计](eval/reports/gates_main.json)，不提供该次评测的输入与参考答案。脚本可复算公开聚合数字，无法在本仓独立重跑这次 120 单评测。当前真实模型软规则一致率、伪造引用率、语义相关性、在线耗时与 token 消耗均未测量。

## 离线运行与演示

交互演示已随仓提供：[启动与验收说明](demo_ui/README.md)。安装下列基线依赖后，在仓库根执行 `python -X utf8 -B demo_ui/app.py --port 8790`，打开 `http://127.0.0.1:8790/`；运行数据库留在忽略的 `demo_ui/data/`。本地模型为显式选用，公网 Demo 默认离线。

使用 Python 3.12，在仓库根目录执行以下 PowerShell 命令。依赖安装需要网络，检查过程不调用模型。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:PYTHONPATH = 'src'
$env:EXPENSE_AUDIT_ALLOW_LIVE_LLM = '0'
New-Item -ItemType Directory -Path runtime -Force | Out-Null
python -B scripts/verify_policy_quotes.py
python -B -m pytest tests -q -p no:cacheprovider --basetemp runtime/pytest
python -B eval/run_gates.py --check-readiness
python -B experiments/architecture-20261117/verify.py
```

基线依赖不含 OCR 运行库；需要本地图片 OCR 时另装 `requirements-ocr.txt`，图片路径的模型字段映射还需独立配置服务。在线调用要求显式启用 `EXPENSE_AUDIT_ALLOW_LIVE_LLM=1`，并配置 `EXPENSE_AUDIT_BASE_URL`、`EXPENSE_AUDIT_MODEL`、`EXPENSE_AUDIT_API_KEY`。

完成安装并保持上述离线环境变量后，可启动 API：

```powershell
python -B -m uvicorn expense_audit.api:app --app-dir src --host 127.0.0.1 --port 8080
```

2026-12-06 已在发布副本独立环境实测 HTTP 启动，`GET /healthz` 返回 `status="ok"`、`policy_clauses=31`，OpenAPI 包含补件接口。默认使用内存数据库，重启后不保留记录；持久化需通过 `create_app(db_path=...)` 指定文件库。

直接用浏览器打开 [静态结果页](experiments/architecture-20261117/report.html)，展开“包干超额”和“ENT-08 消融”查看历史结果；页面不加载外部资源、不调用模型。建议按“漏判案例 → 必要条款 → 引用反例 → 补件版本”顺序讲解。

源码阅读入口：`src/expense_audit/schemas.py`、`rules/hard_rules.py`、`rag_soft/policy_rag.py`、`rag_soft/verifier.py`、`ledger.py`、`api.py`；除首项外，其余路径均相对 `src/expense_audit/`。

历史演进和公开副本整理方式见 [PROVENANCE](docs/PROVENANCE.md)。项目代码与自行编写的文档使用 [MIT 许可证](LICENSE)，制度摘录保留各自来源说明。
