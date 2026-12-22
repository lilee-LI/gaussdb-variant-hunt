#!/usr/bin/env python3
"""
0-Token Mechanical Suspect Verifier & Grounding Packer for gaussdb-variant-hunt (v2.2).
Validates file existence, line bounds, enclosing C/C++ function, active preprocessor
(#ifdef/#ifndef/#if/#else/#elif) guard stack, coalesces nearby same-file ranges,
caps packed windows round-robin across distinct files, extracts compact line-numbered
code windows, and gathers external call sites via `git grep -F`.
Zero third-party dependencies (Python 3 stdlib only).
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extract_seed import (  # noqa: E402
    CPP_STOPWORDS,
    SRC_EXTS,
    _find_enclosing_function,
    is_macro_noise,
    parse_location_spec,
    run_git,
    strip_comments_and_strings,
)

PREPROC_OPEN_RE = re.compile(r"^\s*#\s*(ifdef|ifndef|if)\b(.*)$")
PREPROC_ELIF_RE = re.compile(r"^\s*#\s*elif\b(.*)$")
PREPROC_ELSE_RE = re.compile(r"^\s*#\s*else\b")
PREPROC_ENDIF_RE = re.compile(r"^\s*#\s*endif\b")


def compute_active_ifdef_stack(lines: list[str], target_line: int) -> list[str]:
    """Compute the active preprocessor guard stack enclosing `target_line` (1-based)."""
    stack: list[str] = []
    in_block = False
    limit = min(len(lines), max(1, target_line))
    for idx in range(limit):
        raw = lines[idx]
        if in_block:
            _, in_block = strip_comments_and_strings(raw, in_block)
            continue
        stripped = raw.lstrip()
        if stripped.startswith("#"):
            cond_clean, _ = strip_comments_and_strings(raw, False)
            m_open = PREPROC_OPEN_RE.match(cond_clean)
            if m_open:
                kw, expr = m_open.group(1), m_open.group(2).strip()
                stack.append(f"#{kw} {expr}".strip())
                continue
            m_elif = PREPROC_ELIF_RE.match(cond_clean)
            if m_elif and stack:
                expr = m_elif.group(1).strip()
                stack[-1] = f"#elif {expr} (prev: {stack[-1]})".strip()
                continue
            if PREPROC_ELSE_RE.match(cond_clean) and stack:
                stack[-1] = f"else({stack[-1]})"
                continue
            if PREPROC_ENDIF_RE.match(cond_clean) and stack:
                stack.pop()
                continue
        _, in_block = strip_comments_and_strings(raw, in_block)
    return stack


def find_external_callers(repo: str, rel_path: str, symbol: str, limit: int = 4) -> list[dict]:
    if not symbol or len(symbol) < 4 or symbol in CPP_STOPWORDS or is_macro_noise(symbol):
        return []
    try:
        out = run_git(repo, ["grep", "-n", "-F", symbol, "--", "src/"], timeout=15)
    except Exception:
        return []

    norm_self = rel_path.replace("\\", "/").lstrip("./")
    hits: list[dict] = []
    for line in out.splitlines():
        parts = line.split(":", 2)
        if len(parts) < 3:
            continue
        fpath, lno, text = parts[0].replace("\\", "/").lstrip("./"), parts[1], parts[2].strip()
        if fpath == norm_self or not fpath.endswith(SRC_EXTS):
            continue
        hits.append({
            "file": fpath,
            "line": int(lno) if lno.isdigit() else 0,
            "snippet": text[:120],
        })
        if len(hits) >= limit:
            break
    return hits


def coalesce_locations(
    items: list[tuple[str, str, str]],
    merge_gap: int = 15,
) -> list[dict]:
    """Merge overlapping or nearby suspect locations within the same file."""
    if merge_gap < 0:
        merge_gap = 0

    by_file: dict[str, list[tuple[str, int, int, str, str]]] = collections.defaultdict(list)
    unmerged: list[dict] = []
    file_order: list[str] = []

    for sid, loc_spec, sym in items:
        rel, lo, hi = parse_location_spec(loc_spec)
        if lo is None:
            unmerged.append({
                "id": sid,
                "file": rel,
                "location": loc_spec,
                "symbol": sym,
                "merged_from": [loc_spec],
            })
            continue
        hi_val = hi if hi is not None else lo
        if rel not in by_file:
            file_order.append(rel)
        by_file[rel].append((sid, lo, hi_val, sym, loc_spec))

    merged: list[dict] = []
    for rel in file_order:
        spans = sorted(by_file[rel], key=lambda x: (x[1], x[2]))
        cur_sid, cur_lo, cur_hi, cur_sym, cur_loc = spans[0]
        cur_from = [cur_loc]
        for sid, lo, hi_val, sym, loc_spec in spans[1:]:
            if merge_gap > 0 and lo <= cur_hi + merge_gap:
                cur_hi = max(cur_hi, hi_val)
                if not cur_sym and sym:
                    cur_sym = sym
                cur_from.append(loc_spec)
            else:
                out_loc = f"{rel}:{cur_lo}-{cur_hi}" if cur_hi > cur_lo else f"{rel}:{cur_lo}"
                merged.append({
                    "id": cur_sid,
                    "file": rel,
                    "location": out_loc,
                    "symbol": cur_sym,
                    "merged_from": cur_from,
                })
                cur_sid, cur_lo, cur_hi, cur_sym, cur_from = sid, lo, hi_val, sym, [loc_spec]
        out_loc = f"{rel}:{cur_lo}-{cur_hi}" if cur_hi > cur_lo else f"{rel}:{cur_lo}"
        merged.append({
            "id": cur_sid,
            "file": rel,
            "location": out_loc,
            "symbol": cur_sym,
            "merged_from": cur_from,
        })

    return merged + unmerged


def select_round_robin(entries: list[dict], max_items: int) -> tuple[list[dict], list[dict]]:
    """Select up to `max_items` balanced round-robin across distinct files."""
    if max_items <= 0 or len(entries) <= max_items:
        return entries, []

    buckets: dict[str, list[dict]] = collections.defaultdict(list)
    file_order: list[str] = []
    for entry in entries:
        key = entry["file"]
        if key not in buckets:
            file_order.append(key)
        buckets[key].append(entry)

    selected: list[dict] = []
    while len(selected) < max_items and any(buckets[f] for f in file_order):
        for f in file_order:
            if buckets[f] and len(selected) < max_items:
                selected.append(buckets[f].pop(0))

    overflow: list[dict] = []
    for f in file_order:
        overflow.extend(buckets[f])
    return selected, overflow


def verify_one_suspect(
    repo: str,
    suspect_id: str,
    loc_spec: str,
    explicit_symbol: str = "",
    context: int = 12,
    max_window_lines: int = 60,
    merged_from: list[str] | None = None,
) -> dict:
    rel, lo, hi = parse_location_spec(loc_spec)
    fpath = Path(repo) / rel
    if not fpath.is_file():
        return {
            "id": suspect_id,
            "location": loc_spec,
            "file": rel,
            "grounding_status": "FILE_NOT_FOUND",
            "merged_from": merged_from or [loc_spec],
            "error": f"File does not exist in repo: {rel}",
        }

    lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(lines)
    if total == 0:
        return {
            "id": suspect_id,
            "location": loc_spec,
            "file": rel,
            "grounding_status": "LINE_OUT_OF_RANGE",
            "merged_from": merged_from or [loc_spec],
            "error": f"File is empty: {rel}",
        }

    if lo is None:
        lo, hi = 1, min(total, max_window_lines)
    elif lo < 1 or lo > total or (hi is not None and hi > total):
        return {
            "id": suspect_id,
            "location": loc_spec,
            "file": rel,
            "grounding_status": "LINE_OUT_OF_RANGE",
            "file_total_lines": total,
            "merged_from": merged_from or [loc_spec],
            "error": f"Requested range {lo}-{hi} exceeds file length {total}",
        }
    else:
        hi = hi if hi is not None else lo

    enc_header, enc_name, _ = _find_enclosing_function(lines, lo)
    ifdef_stack = compute_active_ifdef_stack(lines, lo)

    win_lo = max(1, lo - context)
    win_hi = min(total, hi + context)
    if win_hi - win_lo + 1 > max_window_lines:
        win_hi = min(total, win_lo + max_window_lines - 1)
    code_window = "\n".join(f"{ln}: {lines[ln - 1]}" for ln in range(win_lo, win_hi + 1))

    caller_sym = explicit_symbol.strip() or (enc_name or "")
    external_callers = find_external_callers(repo, rel, caller_sym, limit=4)

    return {
        "id": suspect_id,
        "location": loc_spec,
        "file": rel,
        "start_line": lo,
        "end_line": hi,
        "file_total_lines": total,
        "grounding_status": "OK",
        "merged_from": merged_from or [loc_spec],
        "enclosing_header": enc_header,
        "enclosing_function": enc_name or "",
        "active_ifdef_stack": ifdef_stack,
        "window_range": f"{win_lo}-{win_hi}",
        "code_window": code_window,
        "caller_symbol": caller_sym,
        "external_callers": external_callers,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Mechanically verify suspect locations (with coalescing & cap) for Stage 3 Skeptic."
    )
    parser.add_argument("--repo", required=True, help="Path to target git repository")
    parser.add_argument(
        "--loc",
        action="append",
        default=[],
        help="Suspect location `<rel_path>[:<line>|<start>-<end>]` (repeatable)",
    )
    parser.add_argument(
        "--suspects",
        default="",
        help="Optional JSON file containing [{'id': 'S1', 'location': 'path:start-end', 'symbol': '...'}]",
    )
    parser.add_argument("--context", type=int, default=12, help="Context lines around each suspect range (default: 12)")
    parser.add_argument("--max-window-lines", type=int, default=60, help="Max code window lines per item (default: 60)")
    parser.add_argument("--merge-gap", type=int, default=15, help="Merge same-file ranges within N lines (0 disables; default: 15)")
    parser.add_argument("--max-items", type=int, default=12, help="Max packed items balanced round-robin (default: 12)")
    parser.add_argument("--out", default="", help="Optional JSON output path (defaults to stdout)")
    args = parser.parse_args()

    items: list[tuple[str, str, str]] = []
    if args.suspects:
        raw = json.loads(Path(args.suspects).read_text(encoding="utf-8"))
        entries = raw.get("suspects", raw) if isinstance(raw, dict) else raw
        for idx, entry in enumerate(entries, start=1):
            sid = str(entry.get("id") or f"S{idx}")
            loc = str(entry.get("location") or "").strip()
            sym = str(entry.get("symbol") or "").strip()
            if loc:
                items.append((sid, loc, sym))
    for idx, loc in enumerate(args.loc, start=len(items) + 1):
        if loc.strip():
            items.append((f"S{idx}", loc.strip(), ""))

    if not items:
        print("Error: specify at least one --loc or --suspects JSON file", file=sys.stderr)
        return 2

    coalesced = coalesce_locations(items, merge_gap=args.merge_gap)
    selected, overflow = select_round_robin(coalesced, max_items=args.max_items)

    verified = [
        verify_one_suspect(
            args.repo,
            e["id"],
            e["location"],
            explicit_symbol=e["symbol"],
            context=max(0, args.context),
            max_window_lines=max(10, args.max_window_lines),
            merged_from=e["merged_from"],
        )
        for e in selected
    ]
    ok_count = sum(1 for v in verified if v["grounding_status"] == "OK")
    failed_count = len(verified) - ok_count

    payload = json.dumps(
        {
            "schema_version": "2.0",
            "repo": args.repo,
            "coalesced_from_total": len(items),
            "total": len(verified),
            "ok_count": ok_count,
            "failed_count": failed_count,
            "overflow_locations": [
                {"id": o["id"], "location": o["location"], "merged_from": o["merged_from"]}
                for o in overflow
            ],
            "suspects": verified,
        },
        ensure_ascii=False,
        indent=2,
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(payload, encoding="utf-8")
        print(json.dumps({
            "status": "ok",
            "out": str(out_path),
            "coalesced_from_total": len(items),
            "total": len(verified),
            "ok_count": ok_count,
            "failed_count": failed_count,
            "overflow_count": len(overflow),
        }))
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
