# gaussdb-variant-hunt

面向 **GaussDB / openGauss C++ 内核**的独立“举一反三”排查工具（`v2.3`）。给它一个已知 Bug（已修复 commit、待合入 patch，或刚定位到的代码位置），它会帮你查清：补丁本身有没有漏、其他地方还有没有同样的错误，并给出带证据的中文报告。

- 详细流程图、设计思路、真实实测对比与公司内部 GaussDB 迁移步骤见：[docs/ARCHITECTURE_AND_DESIGN.md](docs/ARCHITECTURE_AND_DESIGN.md)

## 怎么工作的（一句话版）

```text
输入（commit / patch / 代码位置）
  → 1. Python 脚本先整理线索（diff、Git 历史相关文件、新增判断条件、切分不重叠的文件工单）
  → 2. 拆清补丁里的每一处修改，同时派 2～3 个任务分头排查
  → 3. 脚本先核对行号并截好代码与 #ifdef 宏，再由独立复核任务专门挑刺打假
  → 4. 输出中文报告（含已排查清单和防复发建议），可选导出 SARIF 2.1.0
```

## 主要特点

- **不依赖外部知识库，不依赖第三方包**：纯 Python 3 标准库 + `git`，自带 17 组常见模块清单和 18 条内核事实，可装到 Claude Code / Antigravity / Codex / Cursor 等任意 AI 工具。
- **修后、修前都能用**：支持 `--commit`、`--diff` 和还没写补丁前的 `--location`。
- **查得全、少误报**：把补丁里的每一处修改单独列成检查项；自动追踪新增的 `if` 判断和 `case` 分支去其他文件找遗漏；交报告前先用脚本核对行号，再由独立角色从 7 个角度挑刺。
- **方便迁到公司内部仓库**：内置 `scripts/bootstrap_domain.py`，扫描目标仓库 Git 历史和 CMake 文件自动生成初始模块清单和宏候选；通过 `GAUSSDB_VH_DATA_DIR` 环境变量即可指向团队共享目录，不用重装 Skill。

## 目录结构

```text
gaussdb-variant-hunt/
├── docs/
│   └── ARCHITECTURE_AND_DESIGN.md   # 详细流程图、设计思路、实测对比与迁移指南
├── skill/                           # 给 AI 读取的流程和规则（3 个精简中文文件）
│   ├── SKILL.md                     # 4 阶段主流程与使用说明
│   └── references/
│       ├── hunt-and-skeptic.md      # 排查清单与 7 维复核规则
│       └── report-template.md       # 中文报告模板
├── scripts/                         # 纯 Python 标准库脚本（不消耗 AI 费用）
│   ├── extract_seed.py              # 阶段 1：提取线索、查 Git 历史、拆分任务
│   ├── verify_suspects.py           # 阶段 3：核对行号、合并相邻项、截代码和宏开关
│   ├── bootstrap_domain.py          # 新仓冷启动：体检旧数据、找关联目录和构建宏
│   ├── verify_facts.py              # 体检 data/ 里的路径、行号和函数名是否过期
│   ├── report_to_sarif.py           # 报告导出 SARIF 2.1.0 / JSON
│   ├── verify_sql_repro.py          # 可选：连测试库用 SQL 实测复现
│   └── install.py                   # 一键打包并校验安装到 AI 工具的 skills 目录
├── data/                            # 内置领域数据（可用 GAUSSDB_VH_DATA_DIR 覆盖）
│   ├── symmetry-map.json            # 17 组常见同类模块清单
│   └── kernel-facts.md              # 18 条已知内核事实与常见误报说明
└── tests/
    └── test_variant_hunt.py         # 14 项单元测试
```

## 快速上手

```bash
# 1. 运行单元测试
python -m unittest discover -s tests -v

# 2. 安装到 Claude Code 与 Antigravity（迁到其他工具加 --target <skills目录>）
python scripts/install.py

# 3. 单独测试线索提取（3 种模式任选其一）
python scripts/extract_seed.py --repo /path/to/openGauss-server --commit <sha>
python scripts/extract_seed.py --repo /path/to/openGauss-server --diff patch.diff
python scripts/extract_seed.py --repo /path/to/openGauss-server --location src/.../foo.cpp:120-150 --rca "根因说明"

# 4. 迁入公司内部 GaussDB / 新仓时生成领域数据初稿
python scripts/bootstrap_domain.py --repo /path/to/internal-gaussdb --commits 2000 --out-dir ./company-vh-data
export GAUSSDB_VH_DATA_DIR=./company-vh-data

# 5. 检查 data/ 里的文件和行号有没有过期
python scripts/verify_facts.py --repo /path/to/openGauss-server --strict --check-symmetry

# 6. 把报告转成 SARIF 2.1.0
python scripts/report_to_sarif.py --input report.md --format sarif --out findings.sarif
```
