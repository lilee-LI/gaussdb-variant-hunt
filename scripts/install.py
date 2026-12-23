#!/usr/bin/env python3
"""
Standalone installer & SHA-256 sync verifier for `gaussdb-variant-hunt` (v1.0).
Packages `skill/`, `scripts/` (excluding `install.py`), and `data/` into each target skills root
so the installed skill runs completely standalone from any working directory.
Zero third-party dependencies (Python 3 stdlib only).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_SRC = REPO_ROOT / "skill"
SCRIPTS_SRC = REPO_ROOT / "scripts"
DATA_SRC = REPO_ROOT / "data"

SKILL_NAME = "gaussdb-variant-hunt"
LEGACY_SKILL_NAME = "gaussdb-bug-generalize"

IGNORE_SCRIPTS = shutil.ignore_patterns("__pycache__", "*.pyc", "install.py")
IGNORE_COMMON = shutil.ignore_patterns("__pycache__", "*.pyc", ".git")


def sha256_short(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def install_to(target_parent: Path, replace_legacy: bool = False) -> dict:
    dst = target_parent / SKILL_NAME
    target_parent.mkdir(parents=True, exist_ok=True)
    removed_legacy: list[str] = []

    if replace_legacy:
        legacy_dir = target_parent / LEGACY_SKILL_NAME
        if legacy_dir.exists():
            shutil.rmtree(legacy_dir)
            removed_legacy.append(str(legacy_dir))

    if dst.exists():
        shutil.rmtree(dst)

    shutil.copytree(SKILL_SRC, dst, ignore=IGNORE_COMMON)
    shutil.copytree(SCRIPTS_SRC, dst / "scripts", ignore=IGNORE_SCRIPTS)
    shutil.copytree(DATA_SRC, dst / "data", ignore=IGNORE_COMMON)

    checks = {
        "SKILL.md": (SKILL_SRC / "SKILL.md", dst / "SKILL.md"),
        "references/hunt-and-skeptic.md": (
            SKILL_SRC / "references" / "hunt-and-skeptic.md",
            dst / "references" / "hunt-and-skeptic.md",
        ),
        "references/report-template.md": (
            SKILL_SRC / "references" / "report-template.md",
            dst / "references" / "report-template.md",
        ),
        "scripts/extract_seed.py": (SCRIPTS_SRC / "extract_seed.py", dst / "scripts" / "extract_seed.py"),
        "scripts/verify_suspects.py": (SCRIPTS_SRC / "verify_suspects.py", dst / "scripts" / "verify_suspects.py"),
        "scripts/bootstrap_domain.py": (SCRIPTS_SRC / "bootstrap_domain.py", dst / "scripts" / "bootstrap_domain.py"),
        "data/symmetry-map.json": (DATA_SRC / "symmetry-map.json", dst / "data" / "symmetry-map.json"),
        "data/kernel-facts.md": (DATA_SRC / "kernel-facts.md", dst / "data" / "kernel-facts.md"),
    }
    hashes: dict[str, str] = {}
    for label, (s_file, d_file) in checks.items():
        sh, dh = sha256_short(s_file), sha256_short(d_file)
        if sh != dh:
            raise RuntimeError(f"SHA-256 mismatch for {SKILL_NAME}/{label}: {sh} != {dh}")
        hashes[label] = sh

    return {
        "skill": SKILL_NAME,
        "installed_to": str(dst),
        "removed_legacy": removed_legacy,
        "hashes": hashes,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Install standalone gaussdb-variant-hunt skill.")
    parser.add_argument(
        "--target",
        action="append",
        default=[],
        help="Target skills root directory (repeatable). Defaults to ~/.claude/skills and ~/.gemini/config/skills.",
    )
    parser.add_argument(
        "--replace-legacy",
        action="store_true",
        help="Remove legacy `gaussdb-bug-generalize` directory in target(s) if present.",
    )
    args = parser.parse_args()

    home = Path.home()
    targets = (
        [Path(t).expanduser().resolve() for t in args.target]
        if args.target
        else [home / ".claude" / "skills", home / ".gemini" / "config" / "skills"]
    )
    results = [install_to(t, replace_legacy=args.replace_legacy) for t in targets]
    print(json.dumps({"status": "ok", "installed_count": len(results), "results": results}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
