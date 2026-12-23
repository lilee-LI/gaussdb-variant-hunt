---
name: gaussdb-variant-hunt
description: >-
  纯粹、零外部知识库依赖的 GaussDB / openGauss C++ 内核单 Bug “举一反三”引擎（variant analysis /
  sibling bug hunting）。同时支持修后补丁审计（`--commit` / `--diff`）与修前根因设计面排查（`--location`）。
  v2.3 采用“改动原子拆分（I1..Ik）+ 缺失守卫/漏分支补集信号 + 0-Token 同源考古与互斥分片 + 单波并行 2/3 路互斥猎杀 + 0-Token 合并封顶机械核验 + 冷启动领域脚本”。
  触发词：“举一反三”、“同类问题排查”、“排查同类bug”、“变体分析”、“修完这个bug查一下其他地方”、
  “还没修”、“刚定位到根因”、“修之前帮我举一反三”、“充分排查”、“variant analysis”、“sibling bug”。
---

# GaussDB / openGauss 单 Bug 举一反三引擎 (`v2.3`)

面向 GaussDB / openGauss C++ 数据库内核的**独立、高召回、控成本、零误报**举一反三 Skill。内置 17 个架构对称族映射（`data/symmetry-map.json`）与 18 条内核事实基线（`data/kernel-facts.md`），不依赖任何外部错误知识库。

---

## 五大核心铁律

1. **语义不变量优先于补丁字面语法**：禁止只按补丁改过的字面函数名做机械搜索，必须抽离被违反的信任边界、资源生命周期、并发隔离或状态机不变量。
2. **Axis 0 + 治标/治本诊断优先**：
   - **修后（`--commit` / `--diff`）**：先判原补丁是**治本（`root_cause`）**还是**打地鼠式治标（`symptom_guard`）**，再查等价旁路通道、多阶段 Pass 顺序与过度限制回归。
   - **修前（`--location`）**：动手改代码前先划清修复设计面与根治边界，一次堵死所有等价通道。
3. **单波并行互斥分片（仅 2 个串行等待屏障，兼顾高召回与低延迟）**：
   - 严禁串行派发“第二波猎手”！（实测串行 Wave 2 会额外增加 3～5 分钟关键路径耗时）。
   - 在 Turn 2 根据 `fix_nature` 与 `scope_hint` **一次性前台并行**派发 **2 路**（`root_cause` 且单模块窄改动）或 **3 路**（`symptom_guard` 打地鼠补丁、或跨模块协议/安全边界）**严格互斥**的猎手（按 `hunter_partitions` 切分，严禁重复读同一文件）。
4. **0-Token 机械核验前置 + 只读反卡死**：
   - 严禁修改目标仓代码、严禁使用 `/tmp`、严禁编写临时 Python/正则/AST 扫描脚本；
   - 质疑者开工前**必须先跑 `scripts/verify_suspects.py`**，自动核验文件/行号/函数/`#ifdef` 宏栈并打包真实代码窗与外部调用方，省去质疑者重复读文件的步数并拦截幻觉行号。
5. **先证后疑、零误报红线**：每条 `SUSPECT` 必附半形式化证明证书并经独立质疑者 7 维反证；契约外真缺陷单列 Section 3（`INCIDENTAL`）；0 存活坦然报干净。

---

## 端到端 4 轮薄主控流水线（仅 2 个串行屏障，主控上限 ≤6 轮）

### Turn 1 — Stage 0：0-Token 种子提取、同源考古与互斥分片
并行读取 `references/hunt-and-skeptic.md`、`references/report-template.md`，并运行一次（stdout 直接输出，不要读脚本源码或重复 `git show`）：

```bash
# 1. 修后 commit 模式：
python "<skill-dir>/scripts/extract_seed.py" --repo "<repo-path>" --commit "<commit-sha>"

# 2. 待提交补丁 / MR diff 模式：
python "<skill-dir>/scripts/extract_seed.py" --repo "<repo-path>" --diff "<patch-file>"

# 3. 修前根因定位模式（可重复传多个 --location）：
python "<skill-dir>/scripts/extract_seed.py" --repo "<repo-path>" \
  --location "<rel-path>[:<line>|<start>-<end>]" [--func "<func-name>"] [--symbol "<sym>"] [--rca "<根因简述>"]
```

`extract_seed.py` v2.3 一次输出 `schema_version: "2.3"` JSON：含 `scope_hint`、`origin_archaeology`（`git blame` 同源提交与兄弟文件）、`guard_and_switch_signals`（新增守卫条件与 `case` 分支的跨文件外部引用）、**严格互斥的 `hunter_partitions`**（`wave1_hunter_a` / `wave1_hunter_b` / `wave2_escalation_pool`）、`matched_kernel_facts` 与 `pre_fix_calibration_snippets`。

### Turn 2 — Stage 1（改动原子拆分 + 治标/治本诊断）& 单波并行互斥猎杀
直接依据 Stage 0 JSON（`diff` + `pre_fix_calibration_snippets` + `origin_archaeology`）提炼三层缺陷契约并前置完成 **Stage 1.5 治标/治本诊断**（判定 `root_cause` 还是 `symptom_guard`）。
- **改动原子不遗漏铁律**：若种子 diff 同时包含多个独立实质改动（例如既改 `palloc → palloc0` **又**改 `memcpy_s` 长度 `len+1 → len`），**必须拆分为独立子不变量 `I1, I2, ...`**（严禁合并吞掉任一改动原子！）；猎手只有确认全部 `I1..Ik`（含 `len == 0` / 复用缓冲区残余）都成立时才可标 `CLEARED`。
- **严禁主控自己跑 `grep` / `Read` 扩散排查**，立刻在同一轮**前台并行派发**全部猎手（`run_in_background: false`，**严禁后续再开串行 Wave 2**；每个猎手硬预算 **≤10 轮 / ≤15 次工具调用**，第 7 轮起停止新搜索，第 9–10 轮必须收敛交卷）：
- **常规 2 路并行**（`root_cause` 且窄/单模块）：
  - **Hunter A（`Axis 0 + Axis A`）**：严格只查 `hunter_partitions.wave1_hunter_a`（补丁旁路/回归 + 治标治本复核 + 同文件兄弟函数 + 同对象生命周期）。
  - **Hunter B（`Axis B + Axis C`）**：严格只查 `hunter_partitions.wave1_hunter_b`（`origin_archaeology` 同源兄弟 + `matched_symmetry_families` + 共变文件 + 外部调用方，**严禁重读 Hunter A 的文件**）。
- **升级 3 路并行**（`symptom_guard` 打地鼠补丁 **或** 跨模块协议/安全边界且 `wave2_escalation_pool` 非空）：在 Turn 2 **同一批次**额外并行派发 **Hunter C（`Axis D` / 坏状态消费者）**，专责 `hunter_partitions.wave2_escalation_pool`（严禁与 A/B 重叠），**零额外串行等待延迟**！

### Turn 3 — 单次 0-Token 机械核验（聚合封顶）& Stage 3 独立质疑者
1. 合并去重所有 `SUSPECT` 后，**每条合并后的 `SUSPECT` 只传 1 个核心缺陷位置给 `--loc`（建议总数 ≤8 处；严禁把触发链上的 30～40 个辅助行号全塞进来）**，运行一次 `verify_suspects.py`（脚本会自动合并同文件相邻 15 行内区间并按文件均衡封顶 `--max-items 12`）：
   ```bash
   python "<skill-dir>/scripts/verify_suspects.py" --repo "<repo-path>" \
     --loc "<rel-path>:<start>-<end>" [--loc "<rel-path>:<line>" ...]
   ```
   - 直接剔除 `FILE_NOT_FOUND` / `LINE_OUT_OF_RANGE` 幻觉条目；
   - 若 0 个有效 `SUSPECT`，直接跳到 Turn 4。
2. 立刻派发 **1 个独立前台质疑者**（`run_in_background: false`，硬预算 **≤6 轮 / ≤10 次工具调用**，第 5 轮必须收尾输出最终裁决），传入 **证书 + `verify_suspects.py` 预打包 JSON + `matched_kernel_facts`**。质疑者**不要重读已打包行号、不要重读 `CLEARED`**；面对同类 `symptom_guard` 批量怀疑项，**共享公共 callee 结论、按缺陷族批量反证，严禁重复读取同一 callee**。
- **可选 Stage 3b（P1 → P0）**：仅在配置 `GAUSS_SANDBOX_HOST/PORT/DB/USER` 且 SQL 可触发时调用 `scripts/verify_sql_repro.py`。

### Turn 4 — Stage 4 最终中文报告 & 可选 SARIF 导出
严格按 `references/report-template.md` 输出完整中文报告（含治标/治本诊断与防复发架构建议）。如需接入 CI：
```bash
python "<skill-dir>/scripts/report_to_sarif.py" --input report.md --format sarif --out findings.sarif
```

---

## 执行模式与模型分层建议
- **多子 Agent 平台（优先）**：若平台支持为子 Agent 指定模型，推荐**快模型跑猎手（Wave 1/2）、强推理/异构模型跑 Stage 1（主控）与 Stage 3（质疑者）**——打破同源模型共享盲区，综合性价比最优。
- **单 Agent 降级模式**：无子 Agent 时严格分阶段执行，先冻结 Wave 1/2 的 `SUSPECT` 列表并跑完 `verify_suspects.py`，再切换独立“辩护律师”视角逐条反证。
- **可选增强**：有 `compile_commands.json` 时用 `clangd` 导航替代大范围文本 grep；定期跑 `scripts/verify_facts.py --repo "<repo>" --strict --check-symmetry` 预防内核事实漂移。
- **团队共享知识与新仓迁移**：通过环境变量 `GAUSSDB_VH_DATA_DIR` 指向团队共享 `data/` 目录（免重装 Skill 即生效）；迁入公司内部 GaussDB 等新仓时，先跑 `python "<skill-dir>/scripts/bootstrap_domain.py" --repo "<new-repo>" --out-dir "<draft-dir>"` 自动体检复用旧知识、挖掘 Git 共变候选对称族与默认构建宏。
