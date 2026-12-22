#!/usr/bin/env python3
"""
Standalone drift verifier for `data/kernel-facts.md` and `data/symmetry-map.json` (v1.0).
Zero third-party dependencies (Python 3 stdlib only).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = BASE_DIR / "data"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extract_seed import load_kernel_facts, load_symmetry_map  # noqa: E402

_GENERIC_TOKENS = {
    "gaussdb", "opengauss", "postgresql", "thread_local", "read_only",
    "in_contract", "pre_fix", "post_fix", "multi_node", "single_node",
}


def parse_evidence_items(evidence: str) -> list[tuple[str, list[tuple[int, int]]]]:
    """Parse semicolon-separated `path[:line|start-end,...]` evidence entries."""
    items: list[tuple[str, list[tuple[int, int]]]] = []
    for raw in evidence.split(";"):
        part = raw.strip()
        if not part:
            continue
        m = re.match(r"^(.+?):([\d,\-\s]+)$", part)
        if not m:
            items.append((part.replace("\\", "/"), []))
            continue
        rel_path = m.group(1).strip().replace("\\", "/")
        spans: list[tuple[int, int]] = []
        for tok in m.group(2).split(","):
            tok = tok.strip()
            if not tok:
                continue
            if "-" in tok:
                a_str, b_str = tok.split("-", 1)
                if a_str.isdigit() and b_str.isdigit():
                    spans.append((int(a_str), int(b_str)))
            elif tok.isdigit():
                n = int(tok)
                spans.append((n, n))
        items.append((rel_path, spans))
    return items


def extract_fact_symbols(text: str) -> list[str]:
    """Extract distinctive C/C++ identifiers (>=5 chars with _ or CamelCase) from fact text."""
    syms: list[str] = []
    for tok in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{4,}\b", text):
        if tok.lower() in _GENERIC_TOKENS or tok in syms:
            continue
        if "_" in tok or any(c.isupper() for c in tok[1:]):
            syms.append(tok)
    return syms


def verify_facts_against_repo(facts: list[dict], repo_path: Path) -> dict:
    """Validate `FACT-xxx` entries against `repo_path` for missing files, bad lines, or drifted symbols."""
    seen_ids: set[str] = set()
    failures: list[dict] = []
    warnings: list[dict] = []
    passed = 0
    file_cache: dict[str, list[str] | None] = {}

    for fact in facts:
        fid = fact.get("id", "<missing-id>")
        f_fail = False
        f_warn = False

        if not fid or fid in seen_ids:
            failures.append({"id": fid, "reason": f"duplicate_or_missing_id:{fid}"})
            f_fail = True
        seen_ids.add(fid)

        evidence_items = parse_evidence_items(fact.get("evidence", ""))
        if not evidence_items:
            failures.append({"id": fid, "reason": "missing_evidence"})
            f_fail = True

        loaded_windows: list[str] = []
        for rel_path, spans in evidence_items:
            if rel_path not in file_cache:
                fpath = repo_path / rel_path
                if fpath.is_file():
                    file_cache[rel_path] = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
                else:
                    file_cache[rel_path] = None
            lines = file_cache[rel_path]
            if lines is None:
                failures.append({"id": fid, "reason": f"missing_file:{rel_path}"})
                f_fail = True
                continue

            total_lines = len(lines)
            if not spans:
                loaded_windows.append("\n".join(lines))
                continue

            for lo, hi in spans:
                if lo < 1 or hi < lo or hi > total_lines:
                    failures.append({
                        "id": fid,
                        "reason": f"line_out_of_range:{rel_path}:{lo}-{hi} (max={total_lines})",
                    })
                    f_fail = True
                else:
                    win_lo = max(1, lo - 60)
                    win_hi = min(total_lines, hi + 60)
                    loaded_windows.append("\n".join(lines[win_lo - 1 : win_hi]))

        if not f_fail and loaded_windows:
            syms = extract_fact_symbols(f"{fact.get('title', '')} {fact.get('fact', '')}")
            if syms:
                haystack = "\n".join(loaded_windows)
                if not any(sym in haystack for sym in syms):
                    warnings.append({
                        "id": fid,
                        "reason": f"no_fact_symbol_matched_near_evidence:{syms[:5]}",
                    })
                    f_warn = True

        if not f_fail and not f_warn:
            passed += 1

    status = "FAIL" if failures else ("WARN" if warnings else "PASS")
    return {
        "status": status,
        "total": len(facts),
        "passed": passed,
        "warnings": warnings,
        "failures": failures,
    }


def check_symmetry_paths(sym_map: dict, repo_path: Path) -> dict:
    total = 0
    existing = 0
    missing: list[dict] = []
    for fam in sym_map.get("families", []):
        fid = fam.get("id", "<unknown>")
        for rel in fam.get("paths", []) + fam.get("sibling_files", []):
            total += 1
            norm = rel.replace("\\", "/")
            if (repo_path / norm).exists():
                existing += 1
            else:
                missing.append({"family": fid, "path": norm})
    return {
        "total_paths": total,
        "existing_paths": existing,
        "missing_count": len(missing),
        "missing": missing,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify bundled kernel-facts.md (and optional symmetry-map.json) against a target repo."
    )
    parser.add_argument("--repo", required=True, help="Path to openGauss / GaussDB repository")
    parser.add_argument("--data-dir", default="", help="Optional override for data/ directory")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero on symbol warnings as well as failures")
    parser.add_argument("--check-symmetry", action="store_true", help="Audit symmetry-map.json path existence")
    parser.add_argument(
        "--strict-symmetry",
        action="store_true",
        help="Exit non-zero if any symmetry-map.json path is missing (implies --check-symmetry)",
    )
    args = parser.parse_args()

    repo_path = Path(args.repo).resolve()
    if not repo_path.is_dir():
        print(json.dumps({"status": "FAIL", "error": f"Repo directory not found: {repo_path}"}), file=sys.stderr)
        return 2

    data_dir = Path(args.data_dir).resolve() if args.data_dir else DEFAULT_DATA_DIR
    facts = load_kernel_facts(data_dir)
    report = verify_facts_against_repo(facts, repo_path)

    sym_failed = False
    if args.check_symmetry or args.strict_symmetry:
        sym_map = load_symmetry_map(data_dir)
        sym_report = check_symmetry_paths(sym_map, repo_path)
        report["symmetry"] = sym_report
        if args.strict_symmetry and sym_report["missing_count"] > 0:
            sym_failed = True
            report["status"] = "FAIL"

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["failures"] or (args.strict and report["warnings"]) or sym_failed:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
