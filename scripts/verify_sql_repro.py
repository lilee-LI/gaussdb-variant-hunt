#!/usr/bin/env python3
"""
Optional Stage 3b Dynamic Sandbox SQL Reproducer Harness for gaussdb-variant-hunt (v1.0).
Runs a minimal SQL reproducer against a configured non-production openGauss/GaussDB
Debug/ASan sandbox instance via `gsql` or `psql` to upgrade P1 findings to 0-FP P0 Verified.

Configuration (CLI flags override environment variables):
  GAUSS_SANDBOX_CLIENT  (default: auto-detect gsql then psql)
  GAUSS_SANDBOX_HOST
  GAUSS_SANDBOX_PORT
  GAUSS_SANDBOX_DB
  GAUSS_SANDBOX_USER
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

CRASH_SIGNATURES = [
    r"server closed the connection unexpectedly",
    r"terminating connection",
    r"PANIC:",
    r"AddressSanitizer",
    r"ThreadSanitizer",
    r"UndefinedBehaviorSanitizer",
    r"TRAP:\s+FailedAssertion",
]


def detect_client(explicit: str) -> str | None:
    if explicit:
        return shutil.which(explicit) or (explicit if Path(explicit).exists() else None)
    for cand in ("gsql", "psql"):
        found = shutil.which(cand)
        if found:
            return found
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Run dynamic SQL repro against a sandbox DB.")
    parser.add_argument("--sql", required=True, help="Path to minimal self-contained .sql repro file")
    parser.add_argument("--expect-mode", choices=["crash", "error", "wrong-result"], default="crash")
    parser.add_argument("--pattern", default="", help="Regex expected in stdout/stderr to confirm repro")
    parser.add_argument("--client", default=os.environ.get("GAUSS_SANDBOX_CLIENT", ""))
    parser.add_argument("--host", default=os.environ.get("GAUSS_SANDBOX_HOST", ""))
    parser.add_argument("--port", default=os.environ.get("GAUSS_SANDBOX_PORT", ""))
    parser.add_argument("--db", default=os.environ.get("GAUSS_SANDBOX_DB", ""))
    parser.add_argument("--user", default=os.environ.get("GAUSS_SANDBOX_USER", ""))
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--dry-run", action="store_true", help="Validate config & SQL file without executing")
    args = parser.parse_args()

    sql_path = Path(args.sql)
    if not sql_path.exists():
        print(json.dumps({"status": "ERROR", "reason": f"SQL file not found: {args.sql}"}))
        return 2

    if not args.host or not args.port or not args.db:
        print(json.dumps({
            "status": "NO_SANDBOX_CONFIGURED",
            "reason": "Set GAUSS_SANDBOX_HOST, GAUSS_SANDBOX_PORT, GAUSS_SANDBOX_DB (or pass flags) to enable Stage 3b.",
            "sql_file": str(sql_path),
        }, ensure_ascii=False, indent=2))
        return 0

    client = detect_client(args.client)
    if not client:
        print(json.dumps({
            "status": "NO_SANDBOX_CONFIGURED",
            "reason": "Neither gsql nor psql was found on PATH.",
            "sql_file": str(sql_path),
        }, ensure_ascii=False, indent=2))
        return 0

    cmd = [client, "-h", args.host, "-p", str(args.port), "-d", args.db]
    if args.user:
        cmd += ["-U", args.user]
    cmd += ["-v", "ON_ERROR_STOP=0", "-f", str(sql_path)]

    if args.dry_run:
        print(json.dumps({"status": "DRY_RUN_OK", "command": cmd}, ensure_ascii=False, indent=2))
        return 0

    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=args.timeout,
        )
    except subprocess.TimeoutExpired:
        print(json.dumps({"status": "TIMEOUT", "timeout_sec": args.timeout}, indent=2))
        return 0

    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    crash_hit = any(re.search(sig, combined, re.IGNORECASE) for sig in CRASH_SIGNATURES)
    pattern_hit = bool(args.pattern and re.search(args.pattern, combined, re.MULTILINE))

    verified = False
    if args.expect_mode == "crash":
        verified = crash_hit or pattern_hit
    elif args.expect_mode in ("error", "wrong-result"):
        verified = pattern_hit or (args.expect_mode == "error" and "ERROR:" in combined)

    print(json.dumps({
        "status": "VERIFIED_P0" if verified else "NOT_REPRODUCED",
        "exit_code": proc.returncode,
        "crash_detected": crash_hit,
        "pattern_matched": pattern_hit,
        "stdout_tail": (proc.stdout or "")[-1500:],
        "stderr_tail": (proc.stderr or "")[-1500:],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
