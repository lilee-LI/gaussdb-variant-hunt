#!/usr/bin/env python3
"""
Deterministic stdlib unit tests for standalone `gaussdb-variant-hunt` (v1.0).
Uses synthetic temporary C++ git repositories — requires no external repo or network.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
DATA_DIR = REPO_ROOT / "data"

sys.path.insert(0, str(SCRIPTS_DIR))
import extract_seed  # noqa: E402
import report_to_sarif  # noqa: E402
import verify_facts  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return proc.stdout.strip()


def _init_synth_repo(base: Path) -> tuple[Path, str]:
    """Create a synthetic openGauss-like C++ git repo with 2 commits."""
    repo = base / "synth_gauss"
    repo.mkdir(parents=True)
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test Engineer")
    _git(repo, "config", "user.email", "test@example.com")

    walsender = repo / "src/gausskernel/storage/replication/walsender.cpp"
    walsender.parent.mkdir(parents=True, exist_ok=True)
    walsender.write_text(
        "\n".join([
            "#include \"postgres.h\"",
            "static void HelperInternal(int x) {",
            "    return;",
            "}",
            "void ProcessStandbyMessage(int msg_len) {",
            "    /* handle standby replication protocol frame */",
            "    char *buf = (char *)palloc(msg_len);",
            "    HelperInternal(msg_len);",
            "    pfree(buf);",
            "}",
            "void ProcessStandbyReply(int reply_len) {",
            "    if (reply_len < 0) {",
            "        return;",
            "    }",
            "}",
        ]) + "\n",
        encoding="utf-8",
    )

    datasender = repo / "src/gausskernel/storage/replication/datasender.cpp"
    datasender.write_text(
        "\n".join([
            "void DataSenderLoop(int nbytes) {",
            "    ProcessStandbyMessage(nbytes);",
            "}",
        ]) + "\n",
        encoding="utf-8",
    )

    wlm = repo / "src/gausskernel/cbb/workload/wlm_proto.cpp"
    wlm.parent.mkdir(parents=True, exist_ok=True)
    wlm.write_text(
        "\n".join([
            "void WlmRecvPacket(int pkt_len) {",
            "    int cap = pkt_len;",
            "    (void)cap;",
            "}",
        ]) + "\n",
        encoding="utf-8",
    )

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")

    # Commit 2: co-change walsender.cpp & datasender.cpp with macro noise and comment
    walsender.write_text(
        "\n".join([
            "#include \"postgres.h\"",
            "static void HelperInternal(int x) {",
            "    return;",
            "}",
            "void ProcessStandbyMessage(int msg_len) {",
            "#ifdef ENABLE_MULTIPLE_NODES",
            "    /* ignore comment_noise_token */",
            "    if (msg_len > MAX_REPL_FRAME_LEN) {",
            "        return;",
            "    }",
            "#endif",
            "    char *buf = (char *)palloc(msg_len);",
            "    HelperInternal(msg_len);",
            "    pfree(buf);",
            "}",
            "void ProcessStandbyReply(int reply_len) {",
            "    if (reply_len < 0) {",
            "        return;",
            "    }",
            "}",
        ]) + "\n",
        encoding="utf-8",
    )
    datasender.write_text(
        "\n".join([
            "void DataSenderLoop(int nbytes) {",
            "    if (nbytes > MAX_REPL_FRAME_LEN) {",
            "        return;",
            "    }",
            "    ProcessStandbyMessage(nbytes);",
            "}",
        ]) + "\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "cap replication frame length")
    commit_sha = _git(repo, "rev-parse", "HEAD")
    return repo, commit_sha


def _run_py(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


class TestVariantHunt(unittest.TestCase):
    def test_commit_mode_extracts_anchors_siblings_cochange_and_facts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, sha = _init_synth_repo(Path(tmp))
            proc = _run_py(SCRIPTS_DIR / "extract_seed.py", "--repo", str(repo), "--commit", sha)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)

            self.assertEqual(payload["schema_version"], "2.3")
            self.assertEqual(payload["mode"], "commit")
            self.assertIn("MAX_REPL_FRAME_LEN", payload["anchors"]["top_diff_identifiers"])
            self.assertNotIn("ENABLE_MULTIPLE_NODES", payload["anchors"]["top_diff_identifiers"])
            self.assertNotIn("comment_noise_token", payload["anchors"]["top_diff_identifiers"])
            self.assertTrue(payload["pre_fix_calibration_snippets"])
            sib_names = {s["function"] for s in payload["same_file_sibling_functions"]}
            self.assertIn("ProcessStandbyReply", sib_names)
            fam_ids = {f["id"] for f in payload["matched_symmetry_families"]}
            rel_ids = {f["id"] for f in payload["related_symmetry_families"]}
            self.assertIn("replication_channels", fam_ids)
            self.assertIn("wlm_internode_protocol", rel_ids)
            fact_ids = {f["id"] for f in payload["matched_kernel_facts"]}
            self.assertIn("FACT-001", fact_ids)
            self.assertIn("FACT-014", fact_ids)
            self.assertIn(payload["scope_hint"]["tier"], {"light", "standard", "deep"})
            self.assertIn(payload["scope_hint"]["recommended_hunters"], {2, 3})
            # Check co-change and caller co-occurrence on single-file query
            single_proc = _run_py(
                SCRIPTS_DIR / "extract_seed.py",
                "--repo", str(repo),
                "--location", "src/gausskernel/storage/replication/walsender.cpp:5-10",
            )
            self.assertEqual(single_proc.returncode, 0, single_proc.stderr)
            single_data = json.loads(single_proc.stdout)
            co_files = {c["file"] for c in single_data["historical_cochange_files"]}
            self.assertIn("src/gausskernel/storage/replication/datasender.cpp", co_files)
            caller_syms = {c["symbol"] for c in single_data["caller_cooccurrence"]}
            self.assertIn("ProcessStandbyMessage", caller_syms)

    def test_diff_mode_balanced_budget_and_tiny_diff_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo, _ = _init_synth_repo(tmp_path)
            big_a = "\n".join(f"+    int alpha_{i} = {i};" for i in range(40))
            big_b = "\n".join(f"+    int beta_{i} = {i};" for i in range(40))
            diff_text = (
                "diff --git a/src/gausskernel/storage/replication/walsender.cpp b/src/gausskernel/storage/replication/walsender.cpp\n"
                "--- a/src/gausskernel/storage/replication/walsender.cpp\n"
                "+++ b/src/gausskernel/storage/replication/walsender.cpp\n"
                "@@ -1,5 +1,45 @@\n"
                f"{big_a}\n"
                "diff --git a/src/gausskernel/storage/replication/datasender.cpp b/src/gausskernel/storage/replication/datasender.cpp\n"
                "--- a/src/gausskernel/storage/replication/datasender.cpp\n"
                "+++ b/src/gausskernel/storage/replication/datasender.cpp\n"
                "@@ -1,3 +1,43 @@\n"
                f"{big_b}\n"
            )
            patch_path = tmp_path / "multi.patch"
            patch_path.write_text(diff_text, encoding="utf-8")
            proc = _run_py(
                SCRIPTS_DIR / "extract_seed.py",
                "--repo", str(repo),
                "--diff", str(patch_path),
                "--max-diff-lines", "40",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["mode"], "diff")
            self.assertTrue(data["diff_truncated"])
            self.assertIn("walsender.cpp", data["diff"])
            self.assertIn("datasender.cpp", data["diff"])
            self.assertEqual(len(data["file_diff_stats"]), 2)

            tiny_patch = tmp_path / "tiny.patch"
            tiny_patch.write_text(
                "diff --git a/src/gausskernel/storage/replication/walsender.cpp b/src/gausskernel/storage/replication/walsender.cpp\n"
                "--- a/src/gausskernel/storage/replication/walsender.cpp\n"
                "+++ b/src/gausskernel/storage/replication/walsender.cpp\n"
                "@@ -5,1 +5,1 @@\n"
                "-    return;\n"
                "+    return;\n",
                encoding="utf-8",
            )
            tiny_proc = _run_py(SCRIPTS_DIR / "extract_seed.py", "--repo", str(repo), "--diff", str(tiny_patch))
            self.assertEqual(tiny_proc.returncode, 0, tiny_proc.stderr)
            tiny_data = json.loads(tiny_proc.stdout)
            self.assertIn("fallback_body_identifiers", tiny_data["anchors"])
            self.assertTrue(tiny_data["anchors"]["fallback_body_identifiers"])

    def test_pre_fix_location_mode_with_lines_and_func_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, _ = _init_synth_repo(Path(tmp))
            proc_lines = _run_py(
                SCRIPTS_DIR / "extract_seed.py",
                "--repo", str(repo),
                "--location", "src/gausskernel/storage/replication/walsender.cpp:5-11",
                "--rca", "missing replication frame length validation",
            )
            self.assertEqual(proc_lines.returncode, 0, proc_lines.stderr)
            d1 = json.loads(proc_lines.stdout)
            self.assertEqual(d1["mode"], "pre_fix_rca")
            self.assertEqual(d1["commit"]["body"], "missing replication frame length validation")
            self.assertIn("ProcessStandbyMessage", d1["anchors"]["modified_function_names"])

            proc_func = _run_py(
                SCRIPTS_DIR / "extract_seed.py",
                "--repo", str(repo),
                "--location", "src/gausskernel/storage/replication/walsender.cpp",
                "--func", "ProcessStandbyReply",
            )
            self.assertEqual(proc_func.returncode, 0, proc_func.stderr)
            d2 = json.loads(proc_func.stdout)
            self.assertEqual(d2["mode"], "pre_fix_rca")
            span = d2["changed_hunk_spans"][0]
            self.assertGreaterEqual(span["start_line"], 12)
            self.assertIn("ProcessStandbyReply", d2["anchors"]["modified_function_names"])
            self.assertEqual(d2["pre_fix_calibration_snippets"][0]["source"], "workspace_current")

    def test_scope_hint_tiers(self) -> None:
        light = extract_seed.compute_scope_hint(
            "commit",
            ["src/gausskernel/optimizer/commands/online_ddl/foo.cpp"],
            [{"substantive_lines": 2}],
            [],
            [],
        )
        self.assertEqual(light["tier"], "light")
        self.assertEqual(light["recommended_hunters"], 2)

        deep = extract_seed.compute_scope_hint(
            "commit",
            ["src/a.cpp", "src/b.cpp", "src/c.cpp"],
            [{"substantive_lines": 40}],
            [{"id": "replication_channels"}],
            [{"id": "wlm_internode_protocol"}],
        )
        self.assertEqual(deep["tier"], "deep")
        self.assertEqual(deep["recommended_hunters"], 2)
        self.assertEqual(deep["wave1_hunters"], 2)
        self.assertEqual(deep["wave2_mode"], "conditional")

    def test_verify_facts_pass_and_detect_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            src = repo / "src/include/c.h"
            src.parent.mkdir(parents=True)
            src.write_text("#define EXEC_BACKEND 1\n", encoding="utf-8")
            data_dir = tmp_path / "data"
            data_dir.mkdir()
            (data_dir / "kernel-facts.md").write_text(
                "# Facts\n\n"
                "### [FACT-001] Test EXEC_BACKEND\n"
                "- **范围**：`global` | **证据**：`src/include/c.h:1` | **类型**：`build-fact`\n"
                "- **事实**：`EXEC_BACKEND` is defined.\n",
                encoding="utf-8",
            )
            ok = _run_py(
                SCRIPTS_DIR / "verify_facts.py",
                "--repo", str(repo),
                "--data-dir", str(data_dir),
                "--strict",
            )
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertEqual(json.loads(ok.stdout)["status"], "PASS")

            # Missing file & out-of-range line
            (data_dir / "kernel-facts.md").write_text(
                "# Facts\n\n"
                "### [FACT-001] Missing\n"
                "- **范围**：`global` | **证据**：`src/missing.h:1` | **类型**：`build-fact`\n"
                "- **事实**：`SomeMissingSymbol`.\n\n"
                "### [FACT-002] Bad line\n"
                "- **范围**：`global` | **证据**：`src/include/c.h:99` | **类型**：`build-fact`\n"
                "- **事实**：`EXEC_BACKEND`.\n",
                encoding="utf-8",
            )
            bad = _run_py(SCRIPTS_DIR / "verify_facts.py", "--repo", str(repo), "--data-dir", str(data_dir))
            self.assertEqual(bad.returncode, 1)
            self.assertEqual(json.loads(bad.stdout)["status"], "FAIL")

            # Drifted symbol warning fails under --strict
            (data_dir / "kernel-facts.md").write_text(
                "# Facts\n\n"
                "### [FACT-001] Drift\n"
                "- **范围**：`global` | **证据**：`src/include/c.h:1` | **类型**：`build-fact`\n"
                "- **事实**：`CompletelyDriftedSymbol` is absent.\n",
                encoding="utf-8",
            )
            warn_proc = _run_py(SCRIPTS_DIR / "verify_facts.py", "--repo", str(repo), "--data-dir", str(data_dir))
            self.assertEqual(warn_proc.returncode, 0)
            self.assertEqual(json.loads(warn_proc.stdout)["status"], "WARN")
            strict_proc = _run_py(
                SCRIPTS_DIR / "verify_facts.py",
                "--repo", str(repo),
                "--data-dir", str(data_dir),
                "--strict",
            )
            self.assertEqual(strict_proc.returncode, 1)

    def test_report_to_sarif_chinese_and_english(self) -> None:
        zh_report = (
            "# 举一反三报告 — `6bbabeb1ff`（复制协议长度上限）\n\n"
            "## 2. 经反证存活的同类缺陷\n\n"
            "### [P1] 缺陷 #1：datasender 缺少帧长校验\n"
            "- **轴向**：`Axis B`\n"
            "- **位置**：`src/gausskernel/storage/replication/datasender.cpp:42-48`（`DataSenderLoop`）\n"
            "- **适用范围**：单机与分布式通用\n"
            "- **修复建议**：复用 `MAX_REPLICATION_PROTOCOL_MSG_LEN` 校验。\n\n"
            "### [P2] 缺陷 #2：调试日志越界\n"
            "- **轴向**：`Axis D`\n"
            "- **位置**：`src/gausskernel/cbb/workload/wlm_proto.cpp:15`（`WlmRecvPacket`）\n"
            "- **适用范围**：仅 Debug\n"
            "- **修复建议**：先判长再打印。\n\n"
            "## 3. 存疑项与契约外顺带发现（可选）\n\n"
            "### [P1] 不应计入的契约外问题\n"
            "- **位置**：`src/other.cpp:1`\n\n"
            "## 4. 可审计覆盖账本\n\n"
            "| 轴向 | 目标（file:function） | 裁决 | 证据（file:line 与一句话结论） |\n"
            "| :--- | :--- | :--- | :--- |\n"
            "| Axis B | `datasender.cpp:DataSenderLoop` | SURVIVED | 无上限 |\n"
            "| Axis D | `wlm_proto.cpp:WlmRecvPacket` | SURVIVED | Debug 风险 |\n"
            "| Axis A | `walsender.cpp:ProcessStandbyReply` | CLEARED | 已有检查 |\n\n"
            "## 5. 信号汇总与建议沉淀的新内核事实\n"
        )
        parsed_zh = report_to_sarif.parse_report_markdown(zh_report)
        self.assertEqual(parsed_zh["seed_commit"], "6bbabeb1ff")
        self.assertEqual(parsed_zh["counts"], {"P0": 0, "P1": 1, "P2": 1, "total": 2})
        self.assertEqual(parsed_zh["ledger_row_count"], 3)
        sarif_zh = report_to_sarif.to_sarif(parsed_zh)
        self.assertEqual(sarif_zh["version"], "2.1.0")
        self.assertEqual(sarif_zh["runs"][0]["tool"]["driver"]["name"], "gaussdb-variant-hunt")
        self.assertEqual(len(sarif_zh["runs"][0]["results"]), 2)
        self.assertEqual(sarif_zh["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["region"], {"startLine": 42, "endLine": 48})

        en_report = (
            "# Bug Generalization Report — `abcdef1234` (Test)\n\n"
            "## 2. Verified Findings\n\n"
            "### [P0] Finding #1: Crash repro\n"
            "- **Axis**: `Axis 0`\n"
            "- **Location**: `src/foo.cpp:12` (`FooFunc`)\n"
            "- **Scope**: Release\n"
            "- **Recommended Fix**: Add bounds check.\n\n"
            "## 4. Auditable Coverage Ledger\n\n"
            "| Axis | Target | Verdict | Evidence |\n"
            "| :--- | :--- | :--- | :--- |\n"
            "| Axis 0 | `foo.cpp:FooFunc` | SURVIVED | crash |\n\n"
            "## 5. Signal Summary\n"
        )
        parsed_en = report_to_sarif.parse_report_markdown(en_report)
        self.assertEqual(parsed_en["seed_commit"], "abcdef1234")
        self.assertEqual(parsed_en["counts"], {"P0": 1, "P1": 0, "P2": 0, "total": 1})
        self.assertEqual(parsed_en["ledger_row_count"], 1)

    def test_verify_sql_repro_no_sandbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sql_file = Path(tmp) / "repro.sql"
            sql_file.write_text("SELECT 1;\n", encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith("GAUSS_SANDBOX_")}
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "verify_sql_repro.py"), "--sql", str(sql_file)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["status"], "NO_SANDBOX_CONFIGURED")

    def test_install_script_bundles_and_verifies_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "skills"
            legacy = target / "gaussdb-bug-generalize"
            legacy.mkdir(parents=True)
            (legacy / "dummy.txt").write_text("old", encoding="utf-8")

            proc = _run_py(
                SCRIPTS_DIR / "install.py",
                "--target", str(target),
                "--replace-legacy",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            res = json.loads(proc.stdout)
            self.assertEqual(res["status"], "ok")
            installed = target / "gaussdb-variant-hunt"
            self.assertTrue((installed / "SKILL.md").is_file())
            self.assertTrue((installed / "references" / "hunt-and-skeptic.md").is_file())
            self.assertTrue((installed / "references" / "report-template.md").is_file())
            self.assertTrue((installed / "scripts" / "extract_seed.py").is_file())
            self.assertFalse((installed / "scripts" / "install.py").exists())
            self.assertTrue((installed / "data" / "symmetry-map.json").is_file())
            self.assertTrue((installed / "data" / "kernel-facts.md").is_file())
            self.assertTrue((installed / "scripts" / "bootstrap_domain.py").is_file())
            self.assertFalse(legacy.exists())

    def test_real_data_files_well_formed(self) -> None:
        sym_map = extract_seed.load_symmetry_map(DATA_DIR)
        families = sym_map.get("families", [])
        self.assertGreaterEqual(len(families), 17)
        fam_ids = {f["id"] for f in families}
        self.assertEqual(len(fam_ids), len(families))
        for fam in families:
            for rel_id in fam.get("related_families", []):
                self.assertIn(rel_id, fam_ids, f"Broken related_family edge {fam['id']} -> {rel_id}")

        facts = extract_seed.load_kernel_facts(DATA_DIR)
        self.assertGreaterEqual(len(facts), 18)
        fact_ids = [f["id"] for f in facts]
        self.assertEqual(len(fact_ids), len(set(fact_ids)))
        raw_facts = (DATA_DIR / "kernel-facts.md").read_text(encoding="utf-8")
        self.assertNotIn("RULE-", raw_facts)
        self.assertNotIn("error-knowledge", raw_facts)
        allowed_types = {"build-fact", "reachability-gate", "skeptic-exemption", "design-contract"}
        for f in facts:
            self.assertIn(f["type"], allowed_types, f"Unexpected fact type on {f['id']}: {f['type']}")
            self.assertTrue(f["evidence"], f"Empty evidence on {f['id']}")
            self.assertTrue(f["fact"], f"Empty fact body on {f['id']}")

    def test_v2_origin_archaeology_and_disjoint_hunter_partitions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, sha = _init_synth_repo(Path(tmp))
            # Add a sibling file to initial commit scenario by blaming commit^ of a 3rd commit
            # Here commit 2 modifies walsender.cpp & datasender.cpp; commit 1 introduced ProcessStandbyMessage + wlm_proto.cpp
            proc = _run_py(SCRIPTS_DIR / "extract_seed.py", "--repo", str(repo), "--commit", sha)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)

            origins = payload["origin_archaeology"]
            self.assertTrue(origins, "Expected git blame origin commit archaeology")
            origin_siblings = {f for o in origins for f in o["sibling_files"]}
            self.assertIn("src/gausskernel/cbb/workload/wlm_proto.cpp", origin_siblings)

            parts = payload["hunter_partitions"]
            a_files = set(parts["wave1_hunter_a"]["files"])
            b_files = set(parts["wave1_hunter_b"]["files"])
            w2_files = set(parts["wave2_escalation_pool"]["files"])
            self.assertTrue(a_files)
            self.assertTrue(b_files)
            self.assertTrue(a_files.isdisjoint(b_files), f"Overlap A vs B: {a_files & b_files}")
            self.assertTrue((a_files | b_files).isdisjoint(w2_files), f"Overlap W1 vs W2: {(a_files | b_files) & w2_files}")

    def test_verify_suspects_grounding_ifdef_and_callers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, _ = _init_synth_repo(Path(tmp))
            proc = _run_py(
                SCRIPTS_DIR / "verify_suspects.py",
                "--repo", str(repo),
                "--loc", "src/gausskernel/storage/replication/walsender.cpp:8-10",
                "--loc", "src/gausskernel/storage/replication/walsender.cpp:999",
                "--loc", "src/does/not/exist.cpp:1",
                "--context", "2",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["ok_count"], 1)
            self.assertEqual(data["failed_count"], 2)

            s1, s2, s3 = data["suspects"]
            self.assertEqual(s1["grounding_status"], "OK")
            self.assertEqual(s1["enclosing_function"], "ProcessStandbyMessage")
            self.assertIn("#ifdef ENABLE_MULTIPLE_NODES", s1["active_ifdef_stack"])
            self.assertIn("MAX_REPL_FRAME_LEN", s1["code_window"])
            caller_files = {c["file"] for c in s1["external_callers"]}
            self.assertIn("src/gausskernel/storage/replication/datasender.cpp", caller_files)
            self.assertEqual(s2["grounding_status"], "LINE_OUT_OF_RANGE")
            self.assertEqual(s3["grounding_status"], "FILE_NOT_FOUND")

    def test_verify_suspects_coalescing_and_max_items_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo, _ = _init_synth_repo(Path(tmp))
            proc = _run_py(
                SCRIPTS_DIR / "verify_suspects.py",
                "--repo", str(repo),
                "--loc", "src/gausskernel/storage/replication/walsender.cpp:5-7",
                "--loc", "src/gausskernel/storage/replication/walsender.cpp:9-11",
                "--loc", "src/gausskernel/storage/replication/datasender.cpp:1-2",
                "--loc", "src/gausskernel/cbb/workload/wlm_proto.cpp:1-2",
                "--merge-gap", "15",
                "--max-items", "2",
                "--context", "1",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["schema_version"], "2.0")
            self.assertEqual(data["coalesced_from_total"], 4)
            self.assertEqual(data["total"], 2)
            self.assertEqual(len(data["overflow_locations"]), 1)
            # First merged item should combine lines 5-7 and 9-11 into 5-11
            wal_items = [s for s in data["suspects"] if s["file"].endswith("walsender.cpp")]
            self.assertEqual(len(wal_items), 1)
            self.assertEqual(wal_items[0]["start_line"], 5)
            self.assertEqual(wal_items[0]["end_line"], 11)
            self.assertEqual(len(wal_items[0]["merged_from"]), 2)

    def test_v23_guard_and_switch_signals_and_env_data_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo, _ = _init_synth_repo(tmp_path)
            # Add a patch with an explicit guard and a switch case
            patch_file = tmp_path / "guard.patch"
            patch_file.write_text(
                "diff --git a/src/gausskernel/storage/replication/walsender.cpp b/src/gausskernel/storage/replication/walsender.cpp\n"
                "--- a/src/gausskernel/storage/replication/walsender.cpp\n"
                "+++ b/src/gausskernel/storage/replication/walsender.cpp\n"
                "@@ -5,3 +5,8 @@\n"
                "+    if (!enable_custom_guard) {\n"
                "+        return;\n"
                "+    }\n"
                "+    case SPECIAL_FRAME_TAG:\n"
                "+        break;\n",
                encoding="utf-8",
            )
            # Custom data dir via GAUSSDB_VH_DATA_DIR env var
            custom_data = tmp_path / "custom_data"
            custom_data.mkdir()
            (custom_data / "symmetry-map.json").write_text(
                json.dumps({"schema_version": "1.0", "families": [], "lifecycle_checklists": []}, ensure_ascii=False),
                encoding="utf-8",
            )
            (custom_data / "kernel-facts.md").write_text(
                "# Custom Facts\n\n"
                "### [FACT-901] Custom ProcessStandbyMessage fact\n"
                "- **范围**：`global` | **证据**：`src/gausskernel/storage/replication/walsender.cpp:5` | **类型**：`build-fact`\n"
                "- **事实**：`ProcessStandbyMessage` custom team fact.\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["GAUSSDB_VH_DATA_DIR"] = str(custom_data)

            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "extract_seed.py"), "--repo", str(repo), "--diff", str(patch_file)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["schema_version"], "2.3")
            sigs = payload["guard_and_switch_signals"]
            self.assertIn("enable_custom_guard", sigs["added_guards"])
            self.assertIn("SPECIAL_FRAME_TAG", sigs["switch_cases"])
            fact_ids = [f["id"] for f in payload["matched_kernel_facts"]]
            self.assertEqual(fact_ids, ["FACT-901"])

            vf = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "verify_facts.py"), "--repo", str(repo), "--strict"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            )
            self.assertEqual(vf.returncode, 0, vf.stdout + vf.stderr)
            self.assertEqual(json.loads(vf.stdout)["status"], "PASS")

    def test_bootstrap_domain_mines_cochange_and_build_macros(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "company_db"
            repo.mkdir()
            _git(repo, "init")
            _git(repo, "config", "user.name", "Test")
            _git(repo, "config", "user.email", "test@example.com")

            mod_a = repo / "src/gausskernel/custom_mod_a/engine_a.cpp"
            mod_b = repo / "src/gausskernel/custom_mod_b/engine_b.cpp"
            cmake = repo / "CMakeLists.txt"
            mod_a.parent.mkdir(parents=True, exist_ok=True)
            mod_b.parent.mkdir(parents=True, exist_ok=True)

            cmake.write_text("add_definitions(-DENABLE_COMPANY_ENGINE -DPGXC)\n", encoding="utf-8")
            for i in range(4):
                mod_a.write_text(f"void EngineAFunc{i}() {{}}\n", encoding="utf-8")
                mod_b.write_text(f"void EngineBFunc{i}() {{}}\n", encoding="utf-8")
                _git(repo, "add", ".")
                _git(repo, "commit", "-m", f"cochange custom modules {i}")

            out_dir = tmp_path / "boot_out"
            proc = _run_py(
                SCRIPTS_DIR / "bootstrap_domain.py",
                "--repo", str(repo),
                "--commits", "20",
                "--min-cochange", "2",
                "--out-dir", str(out_dir),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            meta = json.loads(proc.stdout)
            self.assertEqual(meta["status"], "ok")
            self.assertGreaterEqual(meta["cochange_clusters"], 1)
            self.assertGreaterEqual(meta["uncovered_hot_dirs"], 2)
            self.assertGreaterEqual(meta["candidate_build_facts"], 1)

            self.assertTrue((out_dir / "bootstrap-summary.json").is_file())
            self.assertTrue((out_dir / "symmetry-map.draft.json").is_file())
            self.assertTrue((out_dir / "bootstrap-report.md").is_file())
            summary = json.loads((out_dir / "bootstrap-summary.json").read_text(encoding="utf-8"))
            macros = {m["macro"] for m in summary["candidate_build_facts"]}
            self.assertIn("ENABLE_COMPANY_ENGINE", macros)
            draft = json.loads((out_dir / "symmetry-map.draft.json").read_text(encoding="utf-8"))
            self.assertTrue(any(f["id"].startswith("cand_") for f in draft["families"]))


if __name__ == "__main__":
    unittest.main()
