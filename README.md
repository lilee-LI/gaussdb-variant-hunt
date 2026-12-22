# gaussdb-variant-hunt

> **纯粹、独立、零外部知识库依赖的 GaussDB / openGauss C++ 内核单 Bug “举一反三”引擎（`v2.2`）。**

与错误知识库/PR Review 仓库彻底物理拆分，专注于把**一个已知 Bug**（修后 commit、待提交补丁 diff，或尚未写补丁的修前根因定位）系统性地举一反三查透，同时通过 **0-Token 预处理 + 两波漏斗按需升级 + 机械核验预打包** 兼顾高召回与低成本。

## 核心特点

- **零外部依赖**：自带 17 个架构对称族映射（`data/symmetry-map.json`）与 18 条内核事实基线（`data/kernel-facts.md`），Python 3 标准库实现，装完即用。
- **0-Token 同源考古与互斥分片（v2.0）**：`extract_seed.py` 自动执行 `git blame` 追溯原始引入提交及其兄弟文件（`origin_archaeology`），并将目标切分为严格互斥的 `hunter_partitions`，彻底消灭多猎手重复读文件。
- **单波并行互斥分片 + 治标/治本诊断（v2.1）**：仅 2 个串行等待屏障（猎手批次 → 质疑者），Turn 2 按 Stage 1.5 诊断前置决定同批并行派发 2 路或 3 路严格互斥猎手，消除串行二次扩散延迟。
- **改动原子拆分 + 0-Token 机械核验合并封顶（v2.2）**：Stage 1 强制把 diff 中每个独立改动拆为子不变量 `I1..Ik`（防只查一半漏掉空串/清零等兄弟坑）；`verify_suspects.py` 自动合并同文件相邻行并按文件均衡封顶（默认 12 处），防质疑者过载超时。
- **修后 + 修前双模式 & CI 可交付**：原生支持 `--commit`、`--diff`、`--location`，内置 `report_to_sarif.py`（中英文报告导出 SARIF 2.1.0 / JSON）与可选沙箱动态验证 `verify_sql_repro.py`。

## 目录结构

```text
gaussdb-variant-hunt/
├── skill/                         # 精简高密度中文 Skill（3 文件）
│   ├── SKILL.md                   # 主流程、5 大铁律与双执行模式
│   └── references/
│       ├── hunt-and-skeptic.md    # 三层缺陷契约 + 5 轴猎杀 + 7 维反证协议
│       └── report-template.md     # 最终报告模板
├── scripts/                       # 零依赖 Python 3 标准库引擎
│   ├── extract_seed.py            # Stage 0 提取（v2.0：同源考古 + 互斥分片）
│   ├── verify_suspects.py         # 0-Token 机械核验 + #ifdef 宏栈/调用方打包
│   ├── verify_facts.py            # data/kernel-facts.md 与对称族路径漂移体检
│   ├── report_to_sarif.py         # 中/英文报告 → SARIF 2.1.0 / CI JSON
│   ├── verify_sql_repro.py        # 可选 Stage 3b SQL/ASan 沙箱动态复现
│   └── install.py                 # 一键打包安装 + SHA-256 校验
├── data/                          # 内置内核领域知识（零外部耦合）
│   ├── symmetry-map.json          # 17 个架构对称族 + 1-hop 关联边
│   └── kernel-facts.md            # 18 条已验证内核事实与误报基线（FACT-001..018）
└── tests/
    └── test_variant_hunt.py       # 12 项确定性 stdlib 单元测试
```

## 快速上手

```bash
# 1. 运行单元测试
python -m unittest discover -s tests -v

# 2. 一键安装到 ~/.claude/skills 与 ~/.gemini/config/skills
python scripts/install.py
# 如需同时移除旧版 gaussdb-bug-generalize 目录，可加 --replace-legacy
python scripts/install.py --replace-legacy

# 3. 提取 Stage 0 种子上下文（3 种模式任选其一）
python scripts/extract_seed.py --repo /path/to/openGauss-server --commit <sha>
python scripts/extract_seed.py --repo /path/to/openGauss-server --diff patch.diff
python scripts/extract_seed.py --repo /path/to/openGauss-server --location src/.../foo.cpp:120-150 --rca "根因说明"

# 4. 校验内置内核事实是否随代码演进漂移
python scripts/verify_facts.py --repo /path/to/openGauss-server --strict --check-symmetry

# 5. 将 Stage 4 报告导出为 SARIF 2.1.0
python scripts/report_to_sarif.py --input report.md --format sarif --out findings.sarif
```
