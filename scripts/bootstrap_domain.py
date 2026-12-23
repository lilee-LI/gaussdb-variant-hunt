#!/usr/bin/env python3
"""
Cold-start domain knowledge bootstrapper for `gaussdb-variant-hunt` (v2.3).
Helps teams migrate rapidly to internal GaussDB or any large C++ database repository
with zero manual guesswork and zero LLM token cost:
  1. Audits existing `data/kernel-facts.md` and `data/symmetry-map.json` against `--repo`.
  2. Mines recent `git log` co-change history to discover internal module clusters and
     uncovered active directories missing from `symmetry-map.json`.
  3. Scans build/CMake/header config files for unconditional/default compile macros as
     candidate `build-fact` entries with exact `file:line` evidence.

Strictly read-only on `--repo`. Zero third-party dependencies (Python 3 stdlib only).
"""

from __future__ import annotations

import argparse
import collections
import itertools
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extract_seed import (  # noqa: E402
    SRC_EXTS,
    load_kernel_facts,
    load_symmetry_map,
    resolve_data_dir,
    run_git,
)
from verify_facts import (  # noqa: E402
    check_symmetry_paths,
    verify_facts_against_repo,
)

BUILD_MACRO_RE = re.compile(
    r"(?:-\s*D\s*([A-Z][A-Z0-9_]{2,})|^\s*#\s*define\s+((?:ENABLE_|USE_|HAVE_)[A-Z0-9_]+|PGXC|EXEC_BACKEND)\b)"
)
IGNORE_BUILD_MACROS = {
    "DEBUG", "NDEBUG", "WIN32", "UNIX", "LINUX", "POSIX", "GNU_SOURCE",
    "DEFAULT", "DEFINED", "DDEBUG", "DENABLE", "DUSE", "DHAVE",
}


def subsystem_dir(rel_path: str, depth: int = 4) -> str:
    """Collapse a source file path to a subsystem directory key of up to `depth` segments."""
    norm = rel_path.replace("\\", "/").lstrip("./")
    parent = Path(norm).parent
    if str(parent) in {".", ""}:
        return "."
    parts = [p for p in parent.parts if p not in {".", ""}]
    if len(parts) > depth:
        parts = parts[:depth]
    return "/".join(parts)


def collect_covered_prefixes(sym_map: dict) -> list[tuple[str, str]]:
    """Return `(normalized_prefix, family_id)` pairs from existing symmetry-map."""
    out: list[tuple[str, str]] = []
    for fam in sym_map.get("families", []):
        fid = fam.get("id", "unknown")
        for p in fam.get("paths", []) + fam.get("sibling_files", []):
            norm = p.replace("\\", "/").lstrip("./").rstrip("/")
            if norm:
                out.append((norm, fid))
    return out


def covering_families_for_path(path: str, prefixes: list[tuple[str, str]]) -> list[str]:
    norm = path.replace("\\", "/").lstrip("./").rstrip("/")
    hits: list[str] = []
    for pref, fid in prefixes:
        if norm == pref or norm.startswith(pref + "/") or pref.startswith(norm + "/"):
            if fid not in hits:
                hits.append(fid)
    return hits


def mine_cochange_clusters(
    repo: Path,
    sym_map: dict,
    max_commits: int = 1500,
    min_cochange: int = 3,
    max_files_per_commit: int = 25,
) -> tuple[list[dict], list[dict], int]:
    """Mine directory co-change clusters and uncovered active directories from git history."""
    target_scope = ["--", "src/"] if (repo / "src").is_dir() else []
    try:
        log_out = run_git(
            str(repo),
            ["log", f"-n{max_commits}", "--no-merges", "--name-only", "--pretty=format:__COMMIT__"]
            + target_scope,
            timeout=60,
        )
    except Exception:
        log_out = ""

    dir_touches: collections.Counter[str] = collections.Counter()
    dir_pair_counts: collections.Counter[tuple[str, str]] = collections.Counter()
    file_pair_counts: collections.Counter[tuple[str, str]] = collections.Counter()
    commits_used = 0

    current_files: list[str] = []
    for raw_line in log_out.splitlines() + ["__COMMIT__"]:
        line = raw_line.strip().replace("\\", "/").lstrip("./")
        if line == "__COMMIT__":
            if current_files:
                src_files = sorted({f for f in current_files if f.endswith(SRC_EXTS)})
                if 1 <= len(src_files) <= max_files_per_commit:
                    commits_used += 1
                    dirs = sorted({subsystem_dir(f) for f in src_files if subsystem_dir(f) != "."})
                    for d in dirs:
                        dir_touches[d] += 1
                    if len(dirs) > 1:
                        for d1, d2 in itertools.combinations(dirs, 2):
                            dir_pair_counts[(d1, d2)] += 1
                    if 1 < len(src_files) <= 12:
                        for f1, f2 in itertools.combinations(src_files, 2):
                            if subsystem_dir(f1) != subsystem_dir(f2):
                                file_pair_counts[(f1, f2)] += 1
            current_files = []
        elif line:
            current_files.append(line)

    prefixes = collect_covered_prefixes(sym_map)

    # Uncovered hot directories sorted by touch frequency
    uncovered_hot: list[dict] = []
    for d, cnt in dir_touches.most_common(60):
        cov = covering_families_for_path(d, prefixes)
        if not cov and (repo / d).exists():
            uncovered_hot.append({"path": d, "commit_touches": cnt})
        if len(uncovered_hot) >= 20:
            break

    # Connected-component clustering over strong directory co-change edges
    adj: dict[str, list[tuple[str, int]]] = collections.defaultdict(list)
    for (d1, d2), w in dir_pair_counts.items():
        if w >= min_cochange and (repo / d1).exists() and (repo / d2).exists():
            adj[d1].append((d2, w))
            adj[d2].append((d1, w))

    visited: set[str] = set()
    clusters: list[dict] = []
    for node in sorted(adj.keys(), key=lambda k: -sum(w for _, w in adj[k])):
        if node in visited:
            continue
        comp: list[str] = []
        queue = [node]
        visited.add(node)
        while queue and len(comp) < 8:
            cur = queue.pop(0)
            comp.append(cur)
            for nxt, _w in sorted(adj[cur], key=lambda item: -item[1]):
                if nxt not in visited and len(comp) + len(queue) < 8:
                    visited.add(nxt)
                    queue.append(nxt)
        if len(comp) < 2:
            continue

        comp_set = set(comp)
        weight = sum(
            w for (d1, d2), w in dir_pair_counts.items()
            if d1 in comp_set and d2 in comp_set and w >= min_cochange
        )
        covered_fams: list[str] = []
        uncovered_paths: list[str] = []
        for d in comp:
            cov = covering_families_for_path(d, prefixes)
            if cov:
                for fid in cov:
                    if fid not in covered_fams:
                        covered_fams.append(fid)
            else:
                uncovered_paths.append(d)

        top_pairs = []
        for (f1, f2), pw in file_pair_counts.most_common(200):
            if subsystem_dir(f1) in comp_set and subsystem_dir(f2) in comp_set:
                top_pairs.append({"a": f1, "b": f2, "count": pw})
                if len(top_pairs) >= 5:
                    break

        slug_hint = Path(comp[0]).name.lower()
        slug = re.sub(r"[^a-z0-9_]+", "_", slug_hint).strip("_") or "cluster"
        clusters.append({
            "candidate_id": f"cand_{slug}_{len(clusters) + 1:02d}",
            "paths": sorted(comp),
            "total_cochange_weight": weight,
            "already_covered_by_families": covered_fams,
            "uncovered_paths": sorted(uncovered_paths),
            "top_file_pairs": top_pairs,
        })

    clusters.sort(key=lambda c: (-len(c["uncovered_paths"]), -c["total_cochange_weight"]))
    return clusters[:15], uncovered_hot, commits_used


def scan_candidate_build_facts(repo: Path, max_files: int = 40, max_macros: int = 25) -> list[dict]:
    """Scan CMake/configure/global headers for default compile macros as build-fact candidates."""
    candidates: list[Path] = []
    for name in ("CMakeLists.txt", "configure.ac", "src/include/c.h"):
        p = repo / name
        if p.is_file():
            candidates.append(p)
    cmake_dir = repo / "cmake"
    if cmake_dir.is_dir():
        for p in sorted(cmake_dir.rglob("*.cmake")):
            candidates.append(p)
            if len(candidates) >= max_files:
                break
    inc_dir = repo / "src" / "include"
    if inc_dir.is_dir() and len(candidates) < max_files:
        for p in sorted(inc_dir.glob("pg_config*.h")):
            candidates.append(p)
            if len(candidates) >= max_files:
                break

    seen_macros: set[str] = set()
    results: list[dict] = []
    for fpath in candidates[:max_files]:
        rel = fpath.relative_to(repo).as_posix()
        try:
            lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            continue
        for lineno, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith(("//", "/*")):
                continue
            if rel.endswith((".cmake", "CMakeLists.txt")) and stripped.startswith("#"):
                continue
            for m in BUILD_MACRO_RE.finditer(line):
                macro = m.group(1) or m.group(2)
                if not macro or macro in IGNORE_BUILD_MACROS or macro in seen_macros:
                    continue
                if not (
                    macro.startswith(("ENABLE_", "USE_", "HAVE_"))
                    or macro in {"PGXC", "EXEC_BACKEND"}
                ):
                    continue
                seen_macros.add(macro)
                results.append({
                    "macro": macro,
                    "evidence": f"{rel}:{lineno}",
                    "snippet": stripped[:140],
                    "suggested_type": "build-fact",
                })
                if len(results) >= max_macros:
                    return results
    return results


def build_draft_symmetry_map(sym_map: dict, clusters: list[dict]) -> dict:
    """Merge surviving existing families with uncovered candidate co-change clusters into a draft map."""
    families = list(sym_map.get("families", []))
    existing_ids = {f.get("id") for f in families}
    for c in clusters:
        if not c["uncovered_paths"]:
            continue
        cid = c["candidate_id"]
        if cid in existing_ids:
            continue
        existing_ids.add(cid)
        families.append({
            "id": cid,
            "name": f"[DRAFT] Git 共变聚类：{', '.join(Path(p).name for p in c['paths'][:3])}",
            "related_families": c["already_covered_by_families"][:3],
            "paths": c["paths"],
            "hint": "由 bootstrap_domain.py 基于历史共变自动生成，请模块 SE 审阅命名、拆分或合并后转正。",
        })
    return {
        "schema_version": "1.0-draft",
        "description": "由 bootstrap_domain.py 生成的领域对称图草案（保留已有族 + 新增未覆盖共变候选族）。",
        "families": families,
        "lifecycle_checklists": sym_map.get("lifecycle_checklists", []),
    }


def render_bootstrap_report_md(summary: dict) -> str:
    audit = summary["existing_audit"]
    lines = [
        f"# 领域知识冷启动报告 — `{summary['repo']}`",
        "",
        f"- **扫描提交数**：`{summary['commits_analyzed']}` 个非合并源码提交",
        f"- **已有事实复用**：`{len(audit['reusable_fact_ids'])}/{audit['facts_total']}` 可直接复用，"
        f"`{len(audit['drifted_facts'])}` 条需清理或改行号",
        f"- **已有对称族路径命中**：`{audit['symmetry']['existing_paths']}/{audit['symmetry']['total_paths']}`"
        f"（缺失 `{audit['symmetry']['missing_count']}` 条）",
        "",
        "## 1. 需修订或移除的已有事实",
    ]
    if not audit["drifted_facts"]:
        lines.append("- 无（全部已有事实均可直接复用）。")
    else:
        for d in audit["drifted_facts"]:
            lines.append(f"- `{d['id']}` — {d['reason']}")

    lines += ["", "## 2. 尚未被对称图覆盖的高活跃内部目录（Top 20）"]
    if not summary["uncovered_hot_directories"]:
        lines.append("- 无。")
    else:
        for item in summary["uncovered_hot_directories"]:
            lines.append(f"- `{item['path']}`（提交触达 `{item['commit_touches']}` 次）")

    lines += ["", "## 3. Git 共变聚类候选对称族"]
    if not summary["cochange_clusters"]:
        lines.append("- 当前参数下未挖掘到强共变聚类（可尝试降低 `--min-cochange` 或增大 `--commits`）。")
    else:
        for c in summary["cochange_clusters"]:
            tag = "含未覆盖目录" if c["uncovered_paths"] else "已被现有族覆盖"
            lines.append(
                f"- **`{c['candidate_id']}`**（{tag}，权重 `{c['total_cochange_weight']}`）："
                + ", ".join(f"`{p}`" for p in c["paths"])
            )

    lines += ["", "## 4. 自动发现的构建宏候选（`build-fact` 草案）"]
    if not summary["candidate_build_facts"]:
        lines.append("- 未扫描到 `ENABLE_*` / `USE_*` / `PGXC` / `EXEC_BACKEND` 默认宏。")
    else:
        for m in summary["candidate_build_facts"]:
            lines.append(f"- **`{m['macro']}`**（`{m['evidence']}`）：`{m['snippet']}`")

    lines += [
        "",
        "## 5. 下一步建议（3 步落地）",
        "1. 审阅并合并同目录下的 `symmetry-map.draft.json`，移入团队共享目录（如 `/path/to/company-vh-data/`）；",
        "2. 从上面构建宏中挑选最容易误判的 5–10 条写入 `kernel-facts.md`；",
        "3. 设置环境变量 `GAUSSDB_VH_DATA_DIR=/path/to/company-vh-data`，用 10–15 个历史高危 DTS 试跑并按“误报驱动”补齐 `FACT`。",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Bootstrap domain knowledge (`symmetry-map` draft & build-fact candidates) from a target repo."
    )
    parser.add_argument("--repo", required=True, help="Path to target GaussDB / openGauss / C++ git repository")
    parser.add_argument("--commits", type=int, default=1500, help="Recent non-merge commits to analyze (default: 1500)")
    parser.add_argument("--min-cochange", type=int, default=3, help="Min directory co-change count for clustering (default: 3)")
    parser.add_argument("--max-files-per-commit", type=int, default=25, help="Skip mega-commits exceeding N files (default: 25)")
    parser.add_argument("--data-dir", default="", help="Optional baseline data/ directory override")
    parser.add_argument("--out-dir", default="", help="Optional directory to write draft JSON & Markdown report")
    args = parser.parse_args()

    repo_path = Path(args.repo).resolve()
    if not repo_path.is_dir():
        print(json.dumps({"status": "FAIL", "error": f"Repo directory not found: {repo_path}"}), file=sys.stderr)
        return 2

    data_dir = resolve_data_dir(args.data_dir)
    sym_map = load_symmetry_map(data_dir)
    facts = load_kernel_facts(data_dir)

    fact_report = verify_facts_against_repo(facts, repo_path)
    sym_report = check_symmetry_paths(sym_map, repo_path)
    bad_ids = {item["id"] for item in fact_report["failures"] + fact_report["warnings"]}
    reusable_fact_ids = [f["id"] for f in facts if f["id"] not in bad_ids]

    clusters, uncovered_hot, commits_used = mine_cochange_clusters(
        repo_path,
        sym_map,
        max_commits=max(10, args.commits),
        min_cochange=max(1, args.min_cochange),
        max_files_per_commit=max(2, args.max_files_per_commit),
    )
    build_facts = scan_candidate_build_facts(repo_path)

    summary = {
        "schema_version": "1.0",
        "repo": str(repo_path),
        "baseline_data_dir": str(data_dir),
        "commits_analyzed": commits_used,
        "existing_audit": {
            "facts_total": fact_report["total"],
            "reusable_fact_ids": reusable_fact_ids,
            "drifted_facts": fact_report["failures"] + fact_report["warnings"],
            "symmetry": sym_report,
        },
        "uncovered_hot_directories": uncovered_hot,
        "cochange_clusters": clusters,
        "candidate_build_facts": build_facts,
    }

    if args.out_dir:
        out_dir = Path(args.out_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        draft_map = build_draft_symmetry_map(sym_map, clusters)
        (out_dir / "bootstrap-summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (out_dir / "symmetry-map.draft.json").write_text(
            json.dumps(draft_map, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (out_dir / "bootstrap-report.md").write_text(
            render_bootstrap_report_md(summary), encoding="utf-8"
        )
        print(json.dumps({
            "status": "ok",
            "out_dir": str(out_dir),
            "commits_analyzed": commits_used,
            "reusable_facts": len(reusable_fact_ids),
            "drifted_facts": len(summary["existing_audit"]["drifted_facts"]),
            "uncovered_hot_dirs": len(uncovered_hot),
            "cochange_clusters": len(clusters),
            "candidate_build_facts": len(build_facts),
        }, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
