# gaussdb-variant-hunt

> **纯粹、独立、零外部知识库依赖的 GaussDB / openGauss C++ 内核单 Bug “举一反三”引擎（`v2.3`）。**

与错误知识库/PR Review 仓库彻底物理拆分，专注于把**一个已知 Bug**（修后 commit、待提交补丁 diff，或尚未写补丁的修前根因定位）系统性地举一反三查透，并通过 **0-Token 确定性底座 + 4 轮薄主控（仅 2 个串行屏障）+ 独立 7 维反证** 同时实现高召回、低成本与零误报。

- 📖 **完整架构设计与公司内部 GaussDB 迁移手册**：[docs/ARCHITECTURE_AND_DESIGN.md](docs/ARCHITECTURE_AND_DESIGN.md)

## 核心特点

- **零外部依赖 & 跨 Agent 通用**：纯 Python 3 标准库实现，内置 17 个架构对称族（`data/symmetry-map.json`）与 18 条内核事实基线（`data/kernel-facts.md`），可直接安装到 Claude Code / Antigravity / Codex / Cursor 等任意 Agent。
- **改动原子拆分 + 缺失守卫/漏分支补集信号（v2.2–v2.3）**：Stage 1 强制将 diff 中每个独立改动拆为子不变量 `I1..Ik`；Stage 0 自动提取新增守卫与 `case` 分支的跨文件引用（`guard_and_switch_signals`），专抓“缺失同一守卫/漏分支”的补集。
- **0-Token 同源考古与严格互斥分片**：`extract_seed.py` 自动跑 `git blame` 追溯原始引入提交及兄弟文件（`origin_archaeology`），并按 `A ∩ B ∩ C = ∅` 切分 `hunter_partitions`，彻底消灭多猎手重复读文件。
- **单波并行互斥 + 治标/治本诊断**：Turn 2 前置判断 `root_cause` / `symptom_guard`，同批并行派发 2 或 3 路猎手，无串行二次扩散延迟。
- **0-Token 机械核验预打包**：`verify_suspects.py` 在质疑者开工前完成行号/文件验真、同文件相邻行合并、均衡封顶（默认 12 处）、`#ifdef` 宏栈与外部调用方提取。
- **新仓冷启动 & 团队共享知识（v2.3）**：内置 `bootstrap_domain.py` 一键体检旧知识、挖掘 Git 共变候选对称族、扫描构建宏候选；支持 `GAUSSDB_VH_DATA_DIR` 环境变量指向团队共享 `data/` 目录。

## 目录结构

```text
gaussdb-variant-hunt/
├── docs/
│   └── ARCHITECTURE_AND_DESIGN.md # 完整架构设计、演进复盘与内网迁移手册
├── skill/                         # 精简高密度中文 Skill（3 文件）
│   ├── SKILL.md                   # 4 轮薄主控流程、5 大铁律与双执行模式
│   └── references/
│       ├── hunt-and-skeptic.md    # 改动原子契约 + 单波并行猎杀 + 7 维反证
│       └── report-template.md     # 最终报告模板（含覆盖账本与防复发建议）
├── scripts/                       # 零依赖 Python 3 标准库引擎
│   ├── extract_seed.py            # Stage 0 提取（v2.3：考古/守卫信号/互斥分片）
│   ├── verify_suspects.py         # 0-Token 验真/合并/封顶/#ifdef 宏栈预打包
│   ├── bootstrap_domain.py        # 新仓冷启动：旧知识体检/共变聚类/构建宏抽取
│   ├── verify_facts.py            # data/kernel-facts.md 与对称族路径漂移体检
│   ├── report_to_sarif.py         # 中/英文报告 → SARIF 2.1.0 / CI JSON
│   ├── verify_sql_repro.py        # 可选 Stage 3b SQL/ASan 沙箱动态复现
│   └── install.py                 # 一键打包安装 + SHA-256 校验
├── data/                          # 内置内核领域知识（支持 GAUSSDB_VH_DATA_DIR）
│   ├── symmetry-map.json          # 17 个架构对称族 + 1-hop 关联边
│   └── kernel-facts.md            # 18 条已验证内核事实与误报基线（FACT-001..018）
└── tests/
    └── test_variant_hunt.py       # 14 项确定性 stdlib 单元测试
```

## 快速上手

```bash
# 1. 运行单元测试
python -m unittest discover -s tests -v

# 2. 一键安装到 Claude Code / Antigravity（或用 --target 指定任意 Agent）
python scripts/install.py
# python scripts/install.py --target /path/to/other-agent/skills

# 3. 提取 Stage 0 种子上下文（3 种模式任选其一）
python scripts/extract_seed.py --repo /path/to/openGauss-server --commit <sha>
python scripts/extract_seed.py --repo /path/to/openGauss-server --diff patch.diff
python scripts/extract_seed.py --repo /path/to/openGauss-server --location src/.../foo.cpp:120-150 --rca "根因说明"

# 4. 迁入公司内部 GaussDB / 新仓冷启动生成领域知识草案
python scripts/bootstrap_domain.py --repo /path/to/internal-gaussdb --commits 2000 --out-dir ./company-vh-data
export GAUSSDB_VH_DATA_DIR=./company-vh-data

# 5. 校验内置/共享内核事实是否随代码演进漂移
python scripts/verify_facts.py --repo /path/to/openGauss-server --strict --check-symmetry

# 6. 将报告导出为 SARIF 2.1.0
python scripts/report_to_sarif.py --input report.md --format sarif --out findings.sarif
```
