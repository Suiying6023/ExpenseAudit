# ExpenseAudit

> **面向企业财务初审的分层 AI 预审引擎（确定性护栏 × 私有化推理）**

**[🚀 在线体验交互审计台 →](https://audit.suiying.us/)**

[![Core Tests: 57/57](https://img.shields.io/badge/core_tests-57%2F57_passed-2f6f4e)](docs/VALIDATION.md)
[![Eval Recall: 100%](https://img.shields.io/badge/hard_rule_recall-100%25-2f6f4e)](eval/reports/offline_eval_summary.md)
[![Policy Quotes: 21/21](https://img.shields.io/badge/policy_quotes-21%2F21_verified-2f6f4e)](docs/VALIDATION.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-4b5563)](LICENSE)

`Python 3.12` · `FastAPI` · `Pydantic` · `StrictDecimal` · `BM25` · `SQLite WAL` · `Qwen4-35B-A3B`

---

## 解决什么问题

企业差旅报销单包含数电票 XML、票据图像、住宿水单与事由说明，单一的规则引擎或纯大模型直审均存在明显短板：
- **纯模型直审不可靠**：浮点运算与金额勾稽易出错、高并发下条款漏召回（如漏掉包干限额导致超支放行）、缺乏可核验的原文出处。
- **纯规则引擎覆盖有限**：无法理解公务事由合理性与制度例外说明，也缺乏跨版本补件（如后补酒店水单）的幂等状态流转。

ExpenseAudit 将**确定性财务护栏**与**有界私有化推理**解耦组合，输出带制度条款与原文锚点的 **PASS / WARN / BLOCK / HUMAN_REVIEW** 四态预审结论。

---

## 四层流水线架构

```mermaid
flowchart TB
    IN["报销单 + 附件引用 (XML / OCR / 水单)"] --> GATE{"执行键 & 材料版本检查<br/>(SQLite WAL BEGIN IMMEDIATE)"}
    GATE -->|"同版本同内容"| REPLAY["幂等回放历史结果"]
    GATE -->|"取得执行权"| L1

    subgraph L1["L1 · 异构票据解析"]
        PARSE["数电票 XML 精确解析 / OCR 字段映射"]
        PARSE --> DOC["AttachmentDoc：Decimal 金额 + 文本框坐标回查"]
    end

    subgraph L2["L2 · StrictDecimal 硬规则短路"]
        HARD["R1–R8：勾稽、查重、行程窗口、限额、抬头、禁报品类"]
        HARD --> CHK{"触发 BLOCK？"}
    end

    subgraph L3["L3 · 必选条款绑定 + BM25 + 原文回查闸"]
        BIND["费用类型必选条款绑定 + 中文单/双字 BM25 检索"]
        BIND --> LLM["私有/兼容模型输出软规则候选 (仅限 WARN / HUMAN_REVIEW)"]
        LLM --> VERIFY["三道回查闸：条款号存在 + 逐字原文子串匹配 + 权限隔离"]
    end

    subgraph L4["L4 · WAL 幂等状态机与补件续审"]
        SYNTH["四态合成：BLOCK > HUMAN_REVIEW > WARN > PASS"]
        SYNTH --> LEDGER[("SQLite WAL：版本台账 · 查重 · 人工复核")]
        LEDGER --> SUPP["缺酒店水单：PENDING_SUPPLEMENT"]
        SUPP --> NEXT["POST /supplement 补件 → 下一材料版本续审"]
    end

    DOC --> HARD
    DOC -->|"OCR 低置信度"| SYNTH
    CHK -->|"是：短路跳过 L3"| SYNTH
    CHK -->|"否：进入语义软审"| BIND
    VERIFY --> SYNTH
    NEXT --> GATE
```

---

## 核心工程设计

### 1. StrictDecimal 金融精度与 L2 硬规则短路
- **零浮点契约**：金额字段通过 `StrictDecimal` 契约层严格拒收二进制 `float`，统一使用 `Decimal` 运算（例如 3 天伙食包干标准 `Decimal("100.00") × 3 = 300.00`，申报 301 元即被 R6 精准拦截）。
- **八类硬规则短路**：R1–R8 覆盖票面勾稽、跨单据查重、行程日期窗口、城市分档住宿限额、伙食/市内交通包干、购买方抬头与禁报品类；任一规则命中 `BLOCK` 立即短路跳过 L3 模型调用，显著降低延迟与 Token 成本。

### 2. 必选条款绑定、中文 BM25 与三道原文回查闸
- **确定性条款绑定 + `ENT-08` 消融验证**：针对纯语义检索漏掉核心限额条款的问题（单变量消融中仅补入 `ENT-08` 原文即让漏判超标单准确转为 `BLOCK`），系统按费用类型强制绑定必选制度条款（如伙食/市内交通绑定 `ENT-08`，住宿绑定限额与水单要求），再由中文单字/双字切片 BM25 补充检索上下文。
- **零幻觉引用回查闸**：软规则模型仅允许输出 `WARN` 或 `HUMAN_REVIEW` 候选；任何条款号不存在、引用无法逐字回查制度原文或越权输出 `BLOCK` 的候选，一律被回查闸拦截并自动降级转人工复核。

### 3. SQLite WAL 幂等状态机与缺水单补件续审
- 基于执行键主键、材料版本（`material_version`）唯一索引与 `BEGIN IMMEDIATE` 事务实现并发互斥：同版本同内容重复提交直接幂等回放，同版本异内容返回 `409 Conflict`。
- 针对差旅常见的“先交发票、后补酒店水单”场景，系统标记 `PENDING_SUPPLEMENT`；通过 `POST /claims/{claim_id}/supplement` 关联水单后在下一材料版本续审，保留全版本裁决历史、不重复登记原发票台账，人工复核意见追加留痕。

### 4. 消费级硬件私有化推理（Strata + Qwen4-35B-A3B）
支持通过 OpenAI 兼容接口接入本地大模型，保障企业财务单据不出内网。在 **6GB 显存 + 40GiB 内存** 消费级笔记本上通过 Strata 部署 `Qwen4-35B-A3B`（256K 上下文窗口）实测：
- **推理吞吐**：短测 **33.3–36.8 tps**，真实业务任务 **26.7–27.6 tps**（约为 llama.cpp 默认配置的 **3×**）；
- **超长窗口与前缀复用**：约 250K 输入下首/中/尾三段关键信息检索 **3/3 全通**，连续追问依托前缀缓存仅需 **0.91s**。

---

## 评测与对照结果

### 离线确定性评测与回归（120 单开发集 + 20 份 XML）

| 评测指标 | 分子 / 分母 | 结果 | 说明 |
|---|---:|---:|---|
| 硬违规拦截召回率 | 64 / 64 单 | **100%** | 120 单开发集，覆盖金额、查重、限额与品类规则 |
| 干净单误拦率 | 0 / 40 单 | **0.00%** | 零错误 `BLOCK` 拦截 |
| 输出引用原文回查率 | 196 / 196 条 | **100%** | 条款 ID 与原文子串逐字核验全通过 |
| 数电票 XML 精确匹配 | 20 / 20 份 | **100%** | 发票号码与开票日期双字段精确匹配 |
| 必要条款绑定覆盖 | 515 / 515 对 | **100%** | 按单据 × 费用类型必选条款首轮注入覆盖 |
| 自动化测试套件 | 99 / 106 项 | **7 项盲测跳过** | 另封存 20 单独立盲测集；公开发布副本核心 **57/57** + 交互演示 **12/12** 全通 |

### 6 组边界架构对照（`ernie-5.5-flash-preview`）

| 对比指标 | 一次模型直审 | L2 硬规则先审 + L3 有界软审 | 变化幅度 |
|---|---:|---:|---|
| 最终状态匹配 | 5/6 (83.33%) | **6/6 (100%)** | **+16.67 pct** |
| 模型调用次数 | 6 次 | **4 次** | **-33.3%** |
| 返回总 Token 消耗 | 19,866 | **10,119** | **约降 49.1%** |
| 记录累计耗时 | 66.58s | **30.57s** | **约降 54.1%** |

> 完整消融数据与可复算验证脚本见 [实验档案](experiments/architecture-20261117/README.md) 与 [评测汇总](eval/reports/offline_eval_summary.md)。

---

## 本地快速启动

### 1. 启动交互审计工作台 (`demo_ui`)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -X utf8 -B demo_ui/app.py --port 8790
```

浏览器访问 `http://127.0.0.1:8790/`，可现场体验 6 组边界案例、缺水单补件续审、并发互斥与 `ENT-08` 消融复盘，并支持一键接入本地 `Qwen4-35B-A3B` OpenAI 兼容服务（详细模式说明见 [demo_ui/README.md](demo_ui/README.md)）。

### 2. 启动核心 FastAPI 服务

```powershell
$env:PYTHONPATH = 'src'
python -B -m uvicorn expense_audit.api:app --app-dir src --host 127.0.0.1 --port 8080
```

核心接口：`GET /healthz` · `POST /claims/audit`（需 `Idempotency-Key`）· `POST /claims/{claim_id}/supplement` · `POST /claims/{claim_id}/human-review` · `GET /claims/{claim_id}`

### 3. 运行离线验证套件

```powershell
$env:PYTHONPATH = 'src'
python -B scripts/verify_policy_quotes.py
python -B -m pytest tests -q -p no:cacheprovider --basetemp runtime/pytest
python -B demo_ui/verify_demo.py
python -B experiments/architecture-20261117/verify.py
```

---

## 源码导航与许可

- 核心代码：`src/expense_audit/`（[`schemas.py`](src/expense_audit/schemas.py) · [`rules/hard_rules.py`](src/expense_audit/rules/hard_rules.py) · [`rag_soft/policy_rag.py`](src/expense_audit/rag_soft/policy_rag.py) · [`rag_soft/verifier.py`](src/expense_audit/rag_soft/verifier.py) · [`ledger.py`](src/expense_audit/ledger.py) · [`api.py`](src/expense_audit/api.py)）
- 验证与档案：[验证记录](docs/VALIDATION.md) · [评测汇总](eval/reports/offline_eval_summary.md) · [制度说明](data/policy/README.md) · [演进来源](docs/PROVENANCE.md)

项目代码与文档采用 [MIT 许可证](LICENSE)。
