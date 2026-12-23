# gaussdb-variant-hunt 架构设计与工程手册（v2.3）

> 本文档面向数据库内核工程师、代码审查与 AI 工程团队，系统说明 `gaussdb-variant-hunt` 的**设计哲学、架构与数据流、六大核心机制、真实 `openGauss-server` 演进复盘、跨 Agent 使用方式，以及迁入公司内部 GaussDB 的 3 步冷启动方案**。

---

## 1. 问题本质与设计哲学

在 GaussDB / openGauss 这类数千个 C++ 源码文件、强宏条件编译、多存储引擎/多执行引擎并存的大型数据库内核中，修复一个 Bug 后做**“举一反三”（Variant Analysis / Sibling Bug Hunting）**通常面临两难：

| 方案 | 核心痛点 |
| :--- | :--- |
| **传统 AST / 正则静态规则** | 很难表达跨函数/跨模块的语义不变量，误报率高；维护成本极高，且很难覆盖一次性复杂状态机问题。 |
| **直接给 AI 一句简单 Prompt** | 无约束的大范围检索容易发散卡死（实测在 `22dca00f57` 上连试 3 次均跑满轮数、**0 输出**）；同一份万行 C++ 文件反复读取；缺少独立反证视角，易把有意设计或受宏保护的路径误报为 Bug；没有可审计覆盖账本。 |

**`gaussdb-variant-hunt` 的第一性原理**：

> **把“能确定性计算的情报与核验”全部下沉到 0-Token Python 标准库层；让 LLM 只专注做三件最擅长的事——语义契约抽象、分片深查取证、独立反证打假。**

通俗地讲，它把单打独斗的 AI 改造成了一支分工明确的专案组：
1. **情报整理员（Python 脚本，0 Token）**：先整理 diff、查 Git 老底、抽守卫/分支补集线索、切分互不重叠的文件工单；
2. **总指挥（薄主控 AI）**：不亲自满仓瞎搜，负责拆解补丁改动原子、判断治标还是治本、一次性并行派发 2～3 路侦探；
3. **侦探（并行互斥猎手）**：各看各的文件，带逐行证据提交怀疑证书和覆盖账本；
4. **机器核验员 + 辩护律师（`verify_suspects.py` + 独立质疑者）**：先由脚本核验行号、合并封顶、预打包宏栈和调用方，再由独立质疑者从 7 个维度拼命推翻怀疑项，把误报拦在人眼之前。

---

## 2. 总体架构与执行流水线

### 2.1 三层解耦架构

```text
┌────────────────────────────────────────────────────────────────────────────┐
│  Layer 3：LLM 推理与角色隔离编排层（skill/）                                │
│  SKILL.md（4 轮薄主控）                                                     │
│  references/hunt-and-skeptic.md（契约 / 猎杀 / 7 维反证）                   │
│  references/report-template.md（中文报告 + 覆盖账本 + 防复发建议）           │
├────────────────────────────────────────────────────────────────────────────┤
│  Layer 2：0-Token 确定性引擎与机械核验层（scripts/，纯 Python 3 标准库）     │
│  extract_seed.py      Stage 0 提取 / 同源考古 / 守卫信号 / 互斥分片          │
│  verify_suspects.py   行号验真 / 相邻合并 / 均衡封顶 / #ifdef 宏栈预打包      │
│  bootstrap_domain.py  新仓冷启动：旧知识体检 / Git 共变聚类 / 构建宏抽取      │
│  verify_facts.py      内核事实与对称族路径漂移体检                           │
│  verify_sql_repro.py  可选 Stage 3b SQL/ASan 沙箱动态复现（P1 → P0）        │
│  report_to_sarif.py   中英文报告 → SARIF 2.1.0 / CI JSON                    │
│  install.py           一键打包并 SHA-256 校验安装到任意 Agent                │
├────────────────────────────────────────────────────────────────────────────┤
│  Layer 1：自包含内核领域知识底座（data/，支持 GAUSSDB_VH_DATA_DIR 外挂）      │
│  symmetry-map.json    17 个架构对称族 + 1-hop 跨模块关联边                   │
│  kernel-facts.md      18 条源码证据锚定的内核事实与误报基线（FACT-001..018）  │
└────────────────────────────────────────────────────────────────────────────┘
```

**完全独立设计**：不依赖任何外部错误知识库，不依赖第三方 Python 包（仅需 Python 3.9+ 与 `git`）。既可打包进任意 Agent 的 skills 目录独立运行，也可通过环境变量 `GAUSSDB_VH_DATA_DIR` 指向公司共享知识仓免重装动态更新。

### 2.2 运行时 4 轮、2 串行等待屏障流水线

```mermaid
flowchart TD
    IN["用户输入（3 选 1）：--commit / --diff / --location"] --> T1["Turn 1 · Stage 0：extract_seed.py（0 Token）"]
    T1 --> S0["统一 JSON：diff 裁剪 / 修复前片段 / git blame 考古 / 守卫与 case 信号 / 互斥分片 / FACT 基线"]
    S0 --> T2["Turn 2 · Stage 1 + 1.5：拆分改动原子 I1..Ik & 治标/治本诊断"]
    T2 --> HA["Hunter A（Axis 0 + A）：补丁旁路/回归 + 同文件兄弟"]
    T2 --> HB["Hunter B（Axis B + C）：同源考古 + 守卫补集 + 直接对称族"]
    T2 --> HC["Hunter C（条件同批并发，Axis D）：symptom_guard 坏状态 / 跨模块"]
    HA --> T3["Turn 3 · verify_suspects.py（0 Token，<1s）：验真 / 合并 / 封顶 / #ifdef 宏栈"]
    HB --> T3
    HC --> T3
    T3 --> SK["Stage 3a 独立质疑者：7 维反证 + 同族批量裁决"]
    SK --> DYN["可选 Stage 3b：verify_sql_repro.py（P1 → P0）"]
    DYN --> T4["Turn 4 · Stage 4：中文报告 + 覆盖账本 + SARIF 2.1.0"]
```

---

## 3. 六大核心机制深解

### 3.1 Stage 0 确定性情报引擎（`scripts/extract_seed.py` v2.3）
- **三模式同构输入**：`--commit <sha>`（修后提交）、`--diff <patch>`（待合入 MR diff）、`--location <rel:start-end>`（尚未写补丁的修前根因定位，支持 `--func` 自动定位函数体、`--symbol`、`--rca`），输出完全同构的 `schema_version: "2.3"` JSON。
- **抗噪与平衡裁剪**：剥离 C/C++ 注释与字符串字面量，过滤 `ENABLE_*` / `USE_*` / `ERRCODE_*` 等构建宏噪音；多文件 commit 按 C/C++ 权重做平衡行预算裁剪（默认 360 行），确保没有小文件被吞掉；极小 1 行 diff 自动回退提取函数体上下文符号（`fallback_body_identifiers`）。
- **0-Token Git Blame 同源考古（`origin_archaeology`）**：对种子代码行（±5 行窗口）运行 `git blame` 找到最初引入该逻辑的历史提交（过滤 >40 文件的初始化巨型提交，支持 `--root`），把当年**同一个 PR 顺手改过的兄弟文件**直接喂给 Hunter B，精准命中 copy-paste 兄弟 Bug。实测在 `6c62a1b7db` 中 0 Token 直接挖出 `2b390af1f9`（`"do not create undo meta file in shared storage"` → `initdb.cpp`、`ss_initdb.cpp`）。
- **0-Token 守卫与分支信号（`guard_and_switch_signals`）**：自动从新增代码抽取守卫变量（如 `if (!enable_ustore)`）与枚举 `case`（如 `case UUIDOID:`），并反查仓外引用文件，直接驱动“缺失守卫/漏分支补集检索”。
- **严格互斥任务分片（`hunter_partitions`）**：保证 `wave1_hunter_a`、`wave1_hunter_b` 与 `wave2_escalation_pool` 两两交集为空（`A ∩ B ∩ C = ∅`），从机制上消灭多猎手重复阅读同一万行 `.cpp` 文件。

### 3.2 Stage 1 改动原子拆分（`I1..Ik`）与 Stage 1.5 治标/治本诊断
- **防止抽象“过窄”或“过宽”**：先写出具体触发条件 `C1..Cn`、排除边界 `E1..En`、旁路假设 `B1..Bn`，并用 `pre_fix_calibration_snippets` 反向校准确认能精准命中修复前缺陷行。
- **改动原子拆分（`I1..Ik`）**：实测发现，当一个补丁同时改了两件事（如 `22dca00f57` 既改 `memcpy_s` 长度 `len+1 → len`，又改 `palloc → palloc0`）时，如果合并成单一不变量很容易漏掉一半语义。`v2.2+` 强制将每个实质改动拆成独立子不变量 `I1..Ik`，猎手必须逐条验证（含 `len == 0` 跳过拷贝及 `VarBuf::Reset` 复用脏内存路径）才能标 `CLEARED`。
- **治标 vs 治本诊断（`fix_nature`）**：强制在扩散前判断原补丁属于：
  - `root_cause`（治本）：直接消除了坏状态源头，常规 2 路并行猎手即可；
  - `symptom_guard`（治标 / 打地鼠）：只是在若干入口加了 `if (!enabled) return;`，真正根因状态（如 `zids[]=0`、`uZones==NULL`）仍在内存中流转——自动在 Turn 2 **同批并行**拉起第 3 路 `Hunter C` 定向穷举坏状态消费者，并在报告中给出根治重构建议。

### 3.3 Stage 2 单波并行互斥猎杀（2 串行屏障）
- **为什么不是串行两波？**：`v2.0` 曾设计“Wave 1 → 信号触发 Wave 2 → 质疑者”共 3 道串行等待屏障；实测发现多出的一道串行等待会在慢速模型接口上额外增加 3～5 分钟耗时。`v2.1+` 改为在 Turn 2 根据 `fix_nature` 与跨模块边界前置决定同批并行 2 路或 3 路，**仅保留 2 道串行等待屏障**，零额外关键路径延迟。
- **5 轴全面覆盖**：
  - **Axis 0**（补丁旁路、多阶段 Pass 顺序、检查面 vs 执行面错位、异常/清理/`upgrade_sql` vs `initdb` ACL、过度限制回归）；
  - **Axis A**（同文件兄弟函数与同对象全生命周期）；
  - **Axis B**（同源考古、对称族与历史共变）；
  - **Axis C**（核心符号调用图与**缺失守卫/漏分支补集**）；
  - **Axis D**（1-hop 关联对称族与跨模块坏状态消费者）。
- **半形式化证明证书**：每条 `SUSPECT` 必须带逐行执行链、`C1..Cn` 映射、`E1..En` 核对、具体触发场景和编译宏/运行门限；所有检查目标（包括 `CLEARED` / `ABSTAIN`）全量记入覆盖账本。

### 3.4 Turn 3 0-Token 机械核验打包（`scripts/verify_suspects.py` v2.2）
在质疑者启动前执行一次，`<1s` 完成 5 件事：
1. 核验文件存在性与行号界限，当场剔除幻觉（实测在 `6c62a1b7db` 中抓出大模型编造的 `knl_undolauncher.cpp:200-340`，实际文件仅 336 行）；
2. 自动合并同文件相邻 15 行内的重复区间（`--merge-gap 15`）；
3. 按文件轮询均衡封顶（`--max-items 12`），防止 30～40 处辅助行号撑爆质疑者上下文；
4. 自动向上解析所属 C/C++ 函数签名与生效中的 `#ifdef / #ifndef / #if / #else / #elif` 预处理器宏栈；
5. 自动附带最多 4 处外部调用点与紧凑行号代码窗。

### 3.5 Stage 3 独立质疑者 7 维反证 & 可选动态沙箱实证
- **只审 `SUSPECT`，绝不重读 `CLEARED`**；直接消费 `verify_suspects.py` 预打包代码窗，共享公共 callee 结论，**同族批量反证**。
- **7 维攻破清单**：行号/宏栈准确性、调用链与上游可达门限、锁与并发阶段、内存/资源归属、类型宽度与值域边界、编译宏与部署形态（对照 `data/kernel-facts.md`）、有意设计权衡。
- **严格契约分流**：
  - `P0`（沙箱实证）/ `P1`（高置信 Release）/ `P2`（窄条件或 Debug）且在契约内 → **Section 2**；
  - 顺带发现但违反其他不变量的真实缺陷（`INCIDENTAL`） → 严格隔离至 **Section 3**，保证 Section 2 零污染；
  - 误报拦截（`REFUTED`）记入覆盖账本，并在 Section 5 提议新的 `FACT` 候选。
- **可选 Stage 3b**：配置 `GAUSS_SANDBOX_HOST/PORT/DB/USER` 时调用 `verify_sql_repro.py` 执行最小 SQL 复现，将静态 `P1` 升级为 `0%` 误报的 `P0`。

### 3.6 Stage 4 报告与 CI 交付
- 按 `skill/references/report-template.md` 输出中文报告（含治标/治本诊断、覆盖账本、建议沉淀的新内核事实、**防复发架构建议**）；
- `scripts/report_to_sarif.py` 支持中英文报告自动解析为标准 **SARIF 2.1.0** 或 CI JSON。

---

## 4. 演进历程与真实 `openGauss-server` 实测复盘

我们在 `openGauss-server` 的两个全新未见 bugfix commit（`22dca00f57` 与 `6c62a1b7db`）上使用 Claude Code（后端 `deepseek-v4.1-flash[1m]`）做了多轮严格对照实测，并逐条亲读源码验证真伪：

| 版本 | 核心演进动机与改动 | 实测关键变化 |
| :--- | :--- | :--- |
| **简单 Prompt（对照基线）** | 无 Skill 指导的自然语言排查 | `22dca00f57` **0/3 全发散失败**（跑满 31–51 轮、\$2.50–\$4.75、0 输出）；`6c62a1b7db` 无约束 0/2 失败，加“20 轮收敛”约束后 436s / \$2.54 完赛。 |
| **v1.0** | 独立拆分仓库，剥离外部知识库，中文化高密度协议 | 暴露缺少薄主控硬节奏：主控自查 60 次或猎手跑到 85–118 次工具调用超时。 |
| **v1.1** | 收紧 4 轮薄主控硬节奏与猎手/质疑者软预算 | `22dca00f57` 稳定完赛（**812.5s / \$6.84 / 15 轮 / 98 子调用**），稳抓 `AddCStringVar` (P1) 与 `UUIDOID` (`INCIDENTAL`)，0 误报；`6c62a1b7db` 猎手共 177 次调用。 |
| **v2.0** | 新增 `git blame` 同源考古、严格互斥分片、Stage 1.5 治标/治本、`verify_suspects.py` 与两波漏斗 | 子 Agent 调用骤降 **37%–67%**（`6c62a1b7db`: `177 → 59`），新抓 `2b390af1f9` 考古、`gs_undo_dump_xid`；但串行 Wave 2 增加 3–5 min 关键路径延迟。 |
| **v2.1** | 取消串行 Wave 2，改为 Turn 2 同批并行 2/3 路互斥猎杀（2 串行屏障） | `22dca00f57` 耗时降至 **566.8s (-30%)**、费用降至 **\$3.19 (-53%)**；`6c62a1b7db` 猎手仅 **46 次调用 (-74%)**，机械核验 `39/40 OK` 实锤抓出 1 处越界行号幻觉；但暴露“合并契约漏 `AddCStringVar`”和“40 处位点拖慢质疑者”。 |
| **v2.2** | 强制拆分 diff 改动原子 `I1..Ik` + `verify_suspects.py` 同文件合并与 `--max-items 12` 封顶 + 同族批量反证 | `22dca00f57` 仅 **478.6s (-41%) / 9 轮 (-40%) / \$3.60 (-47%)** 完赛，重新稳抓 `AddCStringVar`（0 误报，SARIF 1 finding / 18 账本行）；`6c62a1b7db` 质疑者调用从 **33 → 12 (-64%)**，新抓 `ReadUndoMetaInfoFromMemory:1720`。 |
| **v2.3（当前）** | 新增 `bootstrap_domain.py` 冷启动脚本、`guard_and_switch_signals` 补集信号、`GAUSSDB_VH_DATA_DIR` 共享知识目录、单测解除硬编码总数限制、完整架构文档 | 解决公司内部 GaussDB 迁移冷启动与多人共享知识维护痛点，补强缺失守卫/漏分支补集检索能力。 |

---

## 5. 快速使用与跨 Agent 迁移

### 5.1 安装到任意 Agent
本 Skill 采用通用 `SKILL.md` + `references/` + `scripts/` + `data/` 自包含形态：
```bash
# 默认安装到 ~/.claude/skills 与 ~/.gemini/config/skills
python scripts/install.py

# 迁移到任意其他 Agent（Codex / Cursor / Cline / 自定义 Agent）
python scripts/install.py --target /path/to/agent/skills
```
- **支持子 Agent 的平台**：自动跑满“并行互斥猎手 → 独立质疑者”双屏障流程；若平台支持分模型，推荐**快模型当猎手、强推理/异构模型当 Stage 1 主控与 Stage 3 质疑者**。
- **不支持子 Agent 的单会话工具**：自动降级为单 Agent 分阶段（先冻结 `SUSPECT` 列表并跑完 `verify_suspects.py`，再切换独立辩护律师视角逐条反证）。

### 5.2 三种排查入口
```bash
# 1. 修后 commit
python scripts/extract_seed.py --repo /path/to/repo --commit <sha>

# 2. 待合入 MR diff
python scripts/extract_seed.py --repo /path/to/repo --diff patch.diff

# 3. 修前未修复根因定位（可重复传多个 --location）
python scripts/extract_seed.py --repo /path/to/repo \
  --location src/.../foo.cpp:120-150 --func MyFunc --rca "根因说明"
```

### 5.3 机械核验、动态复现与 CI 导出
```bash
# 0-Token 机械核验与宏栈预打包
python scripts/verify_suspects.py --repo /path/to/repo --loc path/a.cpp:100-120 --loc path/b.cpp:45

# 可选 Stage 3b 沙箱验证（需设置 GAUSS_SANDBOX_HOST/PORT/DB/USER）
python scripts/verify_sql_repro.py --sql repro.sql --expect-mode crash

# 中英文报告导出 SARIF 2.1.0 或 JSON
python scripts/report_to_sarif.py --input report.md --format sarif --out findings.sarif
```

---

## 6. 迁入公司内部 GaussDB / 新代码仓的 3 步冷启动方案

无需预先手工整理半个月知识库——即使不改任何 `data/` 文件，Git 考古、共变、调用图、宏栈核验等 >60% 核心能力也能开箱即用。推荐按以下节奏冷启动：

### Day 1（几分钟自动出初稿 + 半小时审阅）
运行新增的冷启动脚本：
```bash
python scripts/bootstrap_domain.py \
  --repo /path/to/internal-gaussdb \
  --commits 2000 --min-cochange 3 \
  --out-dir /path/to/company-vh-data
```
它会一次性产出：
- `bootstrap-summary.json`：现有 `FACT` 可直接复用清单 vs 漂移清单、未覆盖活跃目录、共变聚类、构建宏候选；
- `symmetry-map.draft.json`：保留现存旧族 + 合并自动挖掘出的公司独有共变候选族（交模块 SE 花 10 分钟过一眼即可转正为 `symmetry-map.json`）；
- `bootstrap-report.md`：中文待办清单（包含带精确 `file:line` 的 `ENABLE_*` / `USE_*` / `PGXC` / `EXEC_BACKEND` 构建宏候选，挑最易误判的 5～10 条写入 `kernel-facts.md`）。

### Week 1（以错养库，保持精简 20～40 条）
- 挑近半年最有代表性的 **10～15 个高危/跨模块 DTS** 试跑举一反三；
- **不要把 `kernel-facts.md` 写成百科全书**：只沉淀那些“AI 真正误报过的内部潜规则/编译宏/上游门限/闭源库边界”，每条必须带真实 `file:line` 源码证据并通过 `verify_facts.py --strict`。

### 日常运营（团队共享 + 零负担滚雪球）
1. **外挂共享目录**：将公司版 `symmetry-map.json` 与 `kernel-facts.md` 托管在内网独立 Git 仓，所有人设置环境变量即可自动加载（免重装 Skill）：
   ```bash
   export GAUSSDB_VH_DATA_DIR=/path/to/company-vh-data
   ```
2. **报告自动回流**：每次报告的 **Section 5「建议沉淀的新内核事实」** 会按格式吐出候选 `FACT`，人工认可后粘贴进共享 `kernel-facts.md` 即可；
3. **CI 定期体检防漂移**：大版本合入或每月定期跑：
   ```bash
   python scripts/verify_facts.py --repo /path/to/internal-gaussdb --strict --check-symmetry
   ```
   源码重构导致行号/符号/路径失效时立即告警修复，保证领域知识长期新鲜可靠。
