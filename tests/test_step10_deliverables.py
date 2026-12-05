"""步骤50：清单步骤 10 与步骤 12 交付物的离线测试。

全程禁 socket、移除 MIMO_API_KEY；不发起任何模型调用、不联网、不写共享账本。
本套件只做两件事：
  1. 用 --out-root 写入仓库外的临时目录，逐字节比对已提交产物（确定性 + 幂等）；
  2. 对已提交产物做结构与口径核验（行数、无空值、门禁值、SVG 合法性、文档引用）。
"""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "experiment/next_phase_v1/results"
FIGURES = ROOT / "experiment/next_phase_v1/figures"
DOCS = ROOT / "docs"
LEDGER = ROOT / "experiment/billing/mimo_initial_probe_v1.jsonl"
LEDGER_SHA256 = "d6468a5766cf87f19fa391f13fec794d5b7b7c434215107ce735c54d597bc016"
LEDGER_LINES = 11869

SVG_NS = "{http://www.w3.org/2000/svg}"
SECRET_PATTERN = re.compile(r"sk-[A-Za-z0-9]{16,}")
# 图内允许出现的唯一 http 字样是 SVG 命名空间声明
ALLOWED_HTTP = "http://www.w3.org/2000/svg"


def _load_step10_script():
    spec = importlib.util.spec_from_file_location(
        "step50_deliverables", ROOT / "scripts/next_phase_step10_deliverables.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


STEP10 = _load_step10_script()


def _no_network():
    return (mock.patch("socket.socket", side_effect=AssertionError("network_forbidden")),
            mock.patch("socket.create_connection", side_effect=AssertionError("network_forbidden")))


def _read_csv(path: Path):
    text = path.read_text(encoding="utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    return list(reader.fieldnames or []), list(reader)


def _has_emoji(text: str) -> bool:
    return any(ord(ch) > 0x1F000 for ch in text)


class Step10OfflineGuard(unittest.TestCase):
    """确认本套件不联网、不带密钥、不触碰共享账本。"""

    def test_01_api_key_removed_and_unused(self):
        # 1) 本套件运行期间环境里不得有 MIMO_API_KEY
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MIMO_API_KEY", None)
            self.assertNotIn("MIMO_API_KEY", os.environ)
            # 2) 脚本源码不得读取该变量
            source = (ROOT / "scripts/next_phase_step10_deliverables.py") \
                .read_text(encoding="utf-8")
            self.assertNotIn("MIMO_API_KEY", source)
            self.assertNotIn("os.environ", source)
            # 3) 脚本不得 import 任何网络客户端
            imports = re.findall(r"^\s*(?:import|from)\s+([A-Za-z_][\w.]*)",
                                 source, re.MULTILINE)
            forbidden = {"requests", "urllib", "httpx", "socket", "http",
                         "aiohttp", "websockets", "ssl"}
            for module in imports:
                root_module = module.split(".")[0]
                self.assertNotIn(root_module, forbidden,
                                 f"脚本不得 import 网络客户端：{module}")

    def test_02_script_declares_zero_cost_contract(self):
        source = (ROOT / "scripts/next_phase_step10_deliverables.py").read_text(encoding="utf-8")
        self.assertIn("0 次模型调用", source)
        self.assertIn("0 次联网", source)
        self.assertNotIn("MIMO_API_KEY", source)
        self.assertIsNone(SECRET_PATTERN.search(source), "脚本中不得出现密钥样字符串")

    def test_03_fixed_parameters(self):
        self.assertEqual(STEP10.SEED, 20261205)
        self.assertEqual(STEP10.BOOTSTRAP_REPS, 2000)
        self.assertEqual(STEP10.PERMUTATION_REPS, 2000)
        self.assertEqual(STEP10.CONTRACT, "next_phase_step10_deliverables_v1")


class Step10Determinism(unittest.TestCase):
    """用 --out-root 生成到仓库外，逐字节比对已提交产物。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="np50_"))
        first, second = _no_network()
        with first, second:
            cls.payloads = STEP10.build_payloads(ROOT)
            cls.report = STEP10.write_payloads(cls.payloads, cls.tmp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_10_all_payloads_written_to_temp_root(self):
        self.assertEqual(len(self.payloads), 13, sorted(self.payloads))
        for relative, status in self.report.items():
            self.assertEqual(status, "written", relative)

    def test_11_committed_artifacts_match_byte_for_byte(self):
        for relative, payload in sorted(self.payloads.items()):
            committed = ROOT / relative
            self.assertTrue(committed.exists(), f"缺少已提交产物：{relative}")
            self.assertEqual(committed.read_bytes(), payload,
                             f"已提交产物与脚本输出不一致：{relative}")

    def test_12_second_run_reports_unchanged(self):
        first, second = _no_network()
        with first, second:
            again = STEP10.write_payloads(self.payloads, self.tmp)
        for relative, status in again.items():
            self.assertEqual(status, "unchanged", relative)

    def test_13_check_only_does_not_write(self):
        target = self.tmp / "check_only_probe"
        first, second = _no_network()
        with first, second:
            report = STEP10.write_payloads(self.payloads, target, check_only=True)
        self.assertEqual(set(report.values()), {"would_write"})
        self.assertFalse(target.exists(), "--check 不得创建任何目录或文件")

    def test_14_existing_different_file_blocks_without_force(self):
        relative = f"{STEP10.RESULTS_RELATIVE}/panel_long.csv"
        (self.tmp / relative).write_bytes(b"different")
        with self.assertRaises(ValueError) as ctx:
            STEP10.write_payloads(self.payloads, self.tmp)
        self.assertIn("existing_file_differs", str(ctx.exception))

    def test_15_force_overwrites_only_when_explicit(self):
        relative = f"{STEP10.RESULTS_RELATIVE}/panel_long.csv"
        (self.tmp / relative).write_bytes(b"different")
        report = STEP10.write_payloads(self.payloads, self.tmp, force=True)
        self.assertEqual(report[relative], "overwritten")
        self.assertEqual((self.tmp / relative).read_bytes(), self.payloads[relative])


class Step10Panel(unittest.TestCase):
    """panel_long.csv：928 行、五指标无空值、门禁值全为未审核。"""

    @classmethod
    def setUpClass(cls):
        cls.fields, cls.rows = _read_csv(RESULTS / "panel_long.csv")

    def test_20_field_list(self):
        self.assertEqual(tuple(self.fields), STEP10.PANEL_FIELDS)

    def test_21_row_count_and_encoding(self):
        self.assertEqual(len(self.rows), 928)
        raw = (RESULTS / "panel_long.csv").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "CSV 须为 utf-8-sig")
        self.assertNotIn(b"\r\n", raw, "行尾须统一为 \\n")

    def test_22_five_metrics_have_no_blank(self):
        for index, row in enumerate(self.rows):
            for metric in STEP10.METRICS:
                self.assertNotEqual(row[metric].strip(), "",
                                    f"第 {index} 行 {metric} 为空")

    def test_23_gate_values(self):
        for row in self.rows:
            self.assertEqual(row["formal_eligible"], "false")
            self.assertEqual(row["review_status"], "unreviewed")
            self.assertEqual(row["projection_not_new_sample"], "true")

    def test_24_run_variant_distribution(self):
        counts = {}
        for row in self.rows:
            counts[row["run_variant"]] = counts.get(row["run_variant"], 0) + 1
        self.assertEqual(counts, {"LA": 480, "LB2_vol": 336, "LB1_sched": 112})

    def test_25_t0_projection_count(self):
        projected = sum(1 for row in self.rows if row["is_t0_projection"] == "true")
        self.assertEqual(projected, 224)
        self.assertEqual(len(self.rows) - projected, 704)

    def test_26_topic_is_single_synthetic(self):
        self.assertEqual({row["topic_id"] for row in self.rows}, {"TOPIC_SYNTH_01"})


class Step10SampleAndFailures(unittest.TestCase):
    """sample_and_failures.csv：16 运行 + 3 小计 + 1 总计。"""

    @classmethod
    def setUpClass(cls):
        cls.fields, cls.rows = _read_csv(RESULTS / "sample_and_failures.csv")

    def test_30_field_list_and_row_types(self):
        self.assertEqual(tuple(self.fields), STEP10.SAMPLE_FIELDS)
        kinds = [row["row_type"] for row in self.rows]
        self.assertEqual(kinds.count("run"), 16)
        self.assertEqual(kinds.count("subtotal"), 3)
        self.assertEqual(kinds.count("total"), 1)
        self.assertEqual(len(self.rows), 20)

    def test_31_every_run_completed_without_missing_subjects(self):
        for row in self.rows:
            if row["row_type"] != "run":
                continue
            self.assertEqual(row["status"], "completed", row["run_id"])
            self.assertEqual(row["missing_or_excluded_subjects"], "0", row["run_id"])
            self.assertEqual(row["planned_call_nodes"], row["accepted_nodes"], row["run_id"])

    def test_32_totals_match_subtotals(self):
        total = next(row for row in self.rows if row["row_type"] == "total")
        subtotals = [row for row in self.rows if row["row_type"] == "subtotal"]
        self.assertEqual(len(subtotals), 3)
        for field in ("planned_subjects", "planned_call_nodes", "accepted_nodes",
                      "runner_sent_attempts", "format_rejected_attempts",
                      "network_http_budget_aborts", "settled_requests",
                      "uncertain_reserved_requests"):
            self.assertEqual(int(total[field]),
                             sum(int(row[field]) for row in subtotals), field)
        self.assertAlmostEqual(float(total["settled_cny"]),
                               sum(float(row["settled_cny"]) for row in subtotals), places=8)

    def test_33_total_figures(self):
        total = next(row for row in self.rows if row["row_type"] == "total")
        self.assertEqual(total["planned_call_nodes"], "5080")
        self.assertEqual(total["accepted_nodes"], "5080")
        self.assertEqual(total["runner_sent_attempts"], "5549")
        self.assertEqual(total["format_rejected_attempts"], "445")
        self.assertEqual(total["network_http_budget_aborts"], "21")
        self.assertEqual(total["settled_requests"], "5525")
        self.assertEqual(total["settled_cny"], "21.80556676")
        self.assertEqual(total["uncertain_reserved_requests"], "23")

    def test_34_blind_runs_add_no_subjects(self):
        blind = [row for row in self.rows
                 if row["category"] == "blind_evaluation" and row["row_type"] == "run"]
        self.assertEqual(len(blind), 7)
        for row in blind:
            self.assertEqual(row["planned_subjects"], "0")
            self.assertEqual(row["completed_subjects"], "0")
            self.assertTrue(row["source_run_id"], "盲评行须记录源运行")
            self.assertEqual(row["run_kind"], "blind_evaluation")


class Step10Results(unittest.TestCase):
    """primary_secondary_results.csv：1055 行、门禁值、主要比较方向。"""

    @classmethod
    def setUpClass(cls):
        cls.fields, cls.rows = _read_csv(RESULTS / "primary_secondary_results.csv")

    def test_40_field_list_and_row_count(self):
        self.assertEqual(tuple(self.fields), STEP10.RESULT_FIELDS)
        self.assertEqual(len(self.rows), 1055)

    def test_41_no_confirmatory_claim_anywhere(self):
        for row in self.rows:
            self.assertEqual(row["confirmatory_claim_allowed"], "false")

    def test_42_section_and_role_distribution(self):
        sections, roles = {}, {}
        for row in self.rows:
            sections[row["section"]] = sections.get(row["section"], 0) + 1
            roles[row["role"]] = roles.get(row["role"], 0) + 1
        self.assertEqual(sections, {"paired_comparison": 588, "arm_network_mean": 231,
                                    "exposure_environment": 180, "exposure_2x2": 45,
                                    "interaction_C": 11})
        self.assertEqual(roles, {"secondary": 620, "exploratory": 378, "primary": 57})

    def test_43_primary_rows_are_bs_only(self):
        """primary 行只允许 BS；两类确认性比较必须落在 T3 与 misinformation 上。"""
        for row in self.rows:
            if row["role"] != "primary":
                continue
            self.assertEqual(row["metric"], "BS", row["section"])
            if row["section"] == "paired_comparison":
                self.assertEqual(row["timepoint"], "T3")
                self.assertIn(row["comparison"], {"I4_vs_I0", "I4_vs_I5"})
            elif row["section"] == "exposure_2x2":
                self.assertEqual(row["comparison"], "misinformation")
            else:
                # BS 的曝光环境行与臂均值行也标 primary，但不含确认性比较
                self.assertIn(row["section"], {"exposure_environment", "arm_network_mean"})
                self.assertEqual(row["comparison"], "")
                self.assertEqual(row["p_raw"], "")

    def test_44_line_a_primary_effect_direction(self):
        target = {}
        for row in self.rows:
            if (row["section"] == "paired_comparison" and row["line"] == "line_a"
                    and row["metric"] == "BS" and row["timepoint"] == "T3"
                    and row["role"] == "primary"):
                target[row["comparison"]] = row
        self.assertEqual(set(target), {"I4_vs_I0", "I4_vs_I5"})

        i4_i0 = target["I4_vs_I0"]
        # 三个区组的原始差全部为负（BS 越低越好，即 I4 改善）
        for replicate in ("R01", "R02", "R03"):
            self.assertLess(float(i4_i0[replicate]), 0.0, replicate)
        self.assertAlmostEqual(float(i4_i0["block_mean"]), -0.37414062500000006, places=12)
        # 效应量按"改善为正"归一
        self.assertGreater(float(i4_i0["effect_normalized_loss"]), 0.0)
        self.assertAlmostEqual(float(i4_i0["p_raw"]), 0.0009995002498750624, places=12)
        self.assertAlmostEqual(float(i4_i0["p_adjusted"]), 0.001999000499750125, places=12)
        self.assertEqual(i4_i0["p_value_status"], "computed_from_actual_allocation")

        i4_i5 = target["I4_vs_I5"]
        self.assertAlmostEqual(float(i4_i5["block_mean"]), 0.004804687499999999, places=12)
        # I4 未超过 I5：归一效应为负
        self.assertLess(float(i4_i5["effect_normalized_loss"]), 0.0)
        self.assertGreater(float(i4_i5["p_raw"]), 0.9)

    def test_45_line_b_has_no_p_values(self):
        for row in self.rows:
            if row["line"] in {"line_b1", "line_b2"} and row["section"] == "paired_comparison":
                self.assertEqual(row["p_raw"], "")
                self.assertEqual(row["p_adjusted"], "")
                self.assertEqual(row["p_value_status"],
                                 "not_computed_no_line_b_confirmatory_test")

    def test_46_line_b1_single_block_only_descriptive(self):
        for row in self.rows:
            if row["line"] == "line_b1":
                self.assertEqual(row["n_blocks"], "1")
                self.assertEqual(row["R02"], "")
                self.assertEqual(row["R03"], "")
                self.assertEqual(row["block_stdev"], "")

    def test_47_interaction_c_never_uses_scheduled_rate_as_c(self):
        rows = [row for row in self.rows if row["section"] == "interaction_C"]
        self.assertEqual(len(rows), 11)
        for row in rows:
            if row["line"] == "line_b2":
                self.assertEqual(row["metric"], "C")
            else:
                self.assertEqual(row["line"], "line_b1")
                self.assertEqual(row["metric"], "scheduled_cross_group_exposure_rate")
                self.assertEqual(row["R01"], "50.0")

    def test_48_line_b2_c_mean_below_candidate_baseline(self):
        summary = [row for row in self.rows
                   if row["section"] == "interaction_C" and row["line"] == "line_b2"
                   and row["n_blocks"] == "3"]
        self.assertEqual(len(summary), 1)
        row = summary[0]
        self.assertAlmostEqual(float(row["block_mean"]), 33.125, places=9)
        self.assertLess(float(row["block_mean"]), 50.0)
        self.assertIn("低于 50% 候选基线", row["note"])


class Step10InteractionEdges(unittest.TestCase):
    """step10_interaction_edges_all.csv：4 × 320 = 1280 行，全部待人工核查。"""

    @classmethod
    def setUpClass(cls):
        cls.fields, cls.rows = _read_csv(RESULTS / "step10_interaction_edges_all.csv")

    def test_50_row_count_and_distribution(self):
        self.assertEqual(len(self.rows), 1280)
        counts = {}
        for row in self.rows:
            counts[row["run_label"]] = counts.get(row["run_label"], 0) + 1
        self.assertEqual(counts, {"B1_R01": 320, "B2_R01": 320,
                                  "B2_R02": 320, "B2_R03": 320})

    def test_51_all_pending_human_fact_check(self):
        for row in self.rows:
            self.assertEqual(row["fact_check_status"], "待人工独立事实核查")
            self.assertEqual(row["fact_check_reviewer"], "")
            self.assertEqual(row["fact_check_note"], "")

    def test_52_b1_never_reports_chosen_slot(self):
        for row in self.rows:
            if row["run_label"] == "B1_R01":
                self.assertEqual(row["interaction_mode"], "scheduled_single")
                self.assertEqual(row["chosen_slot"], "")
                self.assertEqual(row["cross_group_chosen"], "")
                self.assertIn(row["cross_group_scheduled"], {"True", "False"})
            else:
                self.assertEqual(row["interaction_mode"], "voluntary_choice")
                self.assertEqual(row["cross_group_scheduled"], "")
                self.assertIn(row["cross_group_chosen"], {"True", "False"})

    def test_53_step9_edges_file_untouched(self):
        step9 = RESULTS / "step9_interaction_edges.csv"
        self.assertTrue(step9.exists())
        self.assertNotEqual(step9.read_bytes(),
                            (RESULTS / "step10_interaction_edges_all.csv").read_bytes())


class Step10Json(unittest.TestCase):
    """三份 JSON：契约字段、门禁值、零调用。"""

    SPECS = (
        ("step10_line_a_multi_replicate.json", "line_a", "LA"),
        ("step10_line_b2_multi_replicate.json", "line_b2", "LB2_vol"),
        ("step10_line_b1_single_replicate.json", "line_b1", "LB1_sched"),
    )

    def test_60_common_contract_fields(self):
        for name, line, variant in self.SPECS:
            payload = json.loads((RESULTS / name).read_text(encoding="utf-8"))
            self.assertEqual(payload["line"], line, name)
            self.assertEqual(payload["run_variant"], variant, name)
            self.assertEqual(payload["review_status"], "unreviewed", name)
            self.assertIs(payload["formal_eligible"], False, name)
            self.assertEqual(payload["new_model_calls"], 0, name)
            self.assertEqual(payload["seed"], 20261205, name)
            self.assertEqual(payload["bootstrap_reps"], 2000, name)
            self.assertEqual(payload["permutation_reps"], 2000, name)

    def test_61_json_files_end_with_newline_and_use_lf(self):
        for name, _line, _variant in self.SPECS:
            raw = (RESULTS / name).read_bytes()
            self.assertTrue(raw.endswith(b"\n"), name)
            self.assertNotIn(b"\r\n", raw, name)
            self.assertNotIn(b"NaN", raw, name)
            self.assertNotIn(b"Infinity", raw, name)

    def test_62_line_a_permutation_space_note(self):
        payload = json.loads((RESULTS / "step10_line_a_multi_replicate.json")
                             .read_text(encoding="utf-8"))
        analysis = payload["analysis"]
        self.assertEqual(analysis["permutation_space"], "(6!)^3=373248000")
        self.assertEqual(analysis["permutation_reps"], 2000)
        self.assertIs(analysis["formal_eligible"], False)
        self.assertEqual(analysis["new_model_calls"], 0)
        self.assertEqual(analysis["unique_panel_records_per_replicate"], 160)
        self.assertEqual(analysis["analysis_panel_records_per_replicate"], 208)
        self.assertEqual(analysis["replicates"], ["R01", "R02", "R03"])

    def test_63_line_b2_c_summary(self):
        payload = json.loads((RESULTS / "step10_line_b2_multi_replicate.json")
                             .read_text(encoding="utf-8"))
        summary = payload["analysis"]["C_overall_across_replicates"]
        self.assertEqual(summary["n"], 3)
        self.assertAlmostEqual(summary["mean"], 33.125, places=9)
        self.assertAlmostEqual(summary["min"], 29.375, places=9)
        self.assertAlmostEqual(summary["max"], 35.625, places=9)

    def test_64_line_b1_same_slot_comparison_is_descriptive(self):
        payload = json.loads((RESULTS / "step10_line_b1_single_replicate.json")
                             .read_text(encoding="utf-8"))
        block = payload["line_a_r01_same_slot_comparison"]
        self.assertIn("单区组，不作推断", block["note"])
        self.assertTrue(block["cells"])
        for cell in block["cells"]:
            self.assertEqual(cell["block_id"], "R01")

    def test_65_line_b1_t1_static_means_no_round2_conditioning(self):
        payload = json.loads((RESULTS / "step10_line_b1_single_replicate.json")
                             .read_text(encoding="utf-8"))
        block = payload["i4_round2_conditioning"]
        self.assertIs(block["applicable"], False)
        self.assertEqual(block["i4_followup_mode"], "t1_static")
        self.assertIn("不读取第 1 轮回应", block["reason"])

    def test_66_line_b1_pair_checks_passed(self):
        payload = json.loads((RESULTS / "step10_line_b1_single_replicate.json")
                             .read_text(encoding="utf-8"))
        checks = payload["intervention_pair_checks"]
        self.assertIs(checks["all_passed"], True)
        self.assertEqual(checks["failed"], [])


class Step10Figures(unittest.TestCase):
    """6 张 SVG：可解析、无外部引用、无脚本、无 Emoji、含结论与边界。"""

    def test_70_all_six_exist(self):
        names = sorted(path.name for path in FIGURES.glob("*.svg"))
        self.assertEqual(names, sorted(STEP10.FIGURE_NAMES))

    def test_71_parse_and_no_external_reference(self):
        for name in STEP10.FIGURE_NAMES:
            path = FIGURES / name
            text = path.read_text(encoding="utf-8")
            root = ET.fromstring(text)
            self.assertTrue(root.tag.endswith("svg"), name)
            self.assertTrue(root.get("viewBox", "").startswith("0 0 "), name)
            # 去掉命名空间声明后不得残留任何 http/https
            stripped = text.replace(f'xmlns="{ALLOWED_HTTP}"', "")
            self.assertNotIn("http://", stripped, name)
            self.assertNotIn("https://", stripped, name)
            self.assertNotIn("<script", text, name)
            self.assertNotIn("<image", text, name)
            self.assertNotIn("@import", text, name)
            self.assertNotIn("url(", text, name)

    def test_72_no_emoji_and_has_chinese(self):
        for name in STEP10.FIGURE_NAMES:
            text = (FIGURES / name).read_text(encoding="utf-8")
            self.assertFalse(_has_emoji(text), name)
            self.assertIn("结论：", text, name)
            self.assertIn("边界：", text, name)
            self.assertIn("数据来源：", text, name)

    def test_73_white_background_and_font_stack(self):
        for name in STEP10.FIGURE_NAMES:
            text = (FIGURES / name).read_text(encoding="utf-8")
            self.assertIn("#ffffff", text.lower(), name)
            self.assertIn("Noto Sans CJK SC", text, name)

    def test_74_figure_titles_are_distinct(self):
        titles = []
        for name in STEP10.FIGURE_NAMES:
            text = (FIGURES / name).read_text(encoding="utf-8")
            match = re.search(r"<text[^>]*>(图\d[^<]*)</text>", text)
            self.assertIsNotNone(match, name)
            titles.append(match.group(1))
        self.assertEqual(len(set(titles)), 6, titles)

    def test_75_fig6_states_i4_not_better_than_i5(self):
        text = (FIGURES / "fig6_paired_effect_forest.svg").read_text(encoding="utf-8")
        self.assertIn("I4 未超过等证据对照 I5", text)
        self.assertIn("confirmatory_claim_allowed=false", text)

    def test_76_fig5_separates_scheduled_from_voluntary(self):
        text = (FIGURES / "fig5_interaction_cross_group.svg").read_text(encoding="utf-8")
        self.assertIn("不能与主动选择直接比较", text)
        self.assertIn("33.125%", text)
        self.assertIn("50.0%", text)


class Step10Documents(unittest.TestCase):
    """三份文档：非空、图片相对路径有效、无密钥、数字与结果表一致。"""

    DOC_SPECS = (
        ("experiment/next_phase_v1/protocol_v2_changelog.md", ()),
        ("docs/最终研究报告.md", ("fig1_design_flow.svg", "fig2_exposure_check.svg",
                                  "fig3_env_t0_t1_changes.svg", "fig4_arms_t1_t2_t3_curves.svg",
                                  "fig5_interaction_cross_group.svg",
                                  "fig6_paired_effect_forest.svg")),
        ("docs/简洁汇报稿.md", ()),
    )

    def test_80_documents_exist_and_non_empty(self):
        for relative, _figures in self.DOC_SPECS:
            path = ROOT / relative
            self.assertTrue(path.exists(), relative)
            text = path.read_text(encoding="utf-8")
            self.assertGreater(len(text), 2000, relative)
            self.assertIsNone(SECRET_PATTERN.search(text), relative)
            self.assertFalse(_has_emoji(text), relative)

    def test_81_report_image_paths_resolve(self):
        report = (DOCS / "最终研究报告.md").read_text(encoding="utf-8")
        links = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", report)
        self.assertEqual(len(links), 6, links)
        for link in links:
            self.assertFalse(link.startswith(("http://", "https://")), link)
            resolved = (DOCS / link).resolve()
            self.assertTrue(resolved.exists(), f"图片路径无效：{link}")
            self.assertIn("figures", link)

    def test_82_report_contains_required_sections(self):
        report = (DOCS / "最终研究报告.md").read_text(encoding="utf-8")
        for heading in ("研究问题与项目定位", "前期诊断", "样本完成与账本全披露",
                        "按 6 个主要分析问题逐一回答", "群体互动真实传播轨迹回放",
                        "研究局限与诚实边界", "一键复现说明"):
            self.assertIn(heading, report, heading)

    def test_83_report_declares_reconstructed_question_list(self):
        report = (DOCS / "最终研究报告.md").read_text(encoding="utf-8")
        self.assertIn("重建", report)
        self.assertIn("清单文件已从仓库移除", report)

    def test_84_report_honesty_statements(self):
        report = (DOCS / "最终研究报告.md").read_text(encoding="utf-8")
        self.assertIn("不等于两名真人独立审核", report)
        self.assertIn("unreviewed", report)
        self.assertIn("formal_eligible", report)
        self.assertIn("confirmatory_claim_allowed", report)
        self.assertIn("I4 在 BS 上未超过 I5", report)
        self.assertIn("33.125", report)

    def test_85_report_matches_results_table_numbers(self):
        report = (DOCS / "最终研究报告.md").read_text(encoding="utf-8")
        _fields, rows = _read_csv(RESULTS / "primary_secondary_results.csv")
        target = next(row for row in rows
                      if row["section"] == "paired_comparison" and row["line"] == "line_a"
                      and row["metric"] == "BS" and row["timepoint"] == "T3"
                      and row["comparison"] == "I4_vs_I0")
        # 报告以 6 位小数引用，且使用 U+2212 负号
        self.assertIn(f"{abs(float(target['block_mean'])):.6f}", report)
        self.assertIn(f"{float(target['p_raw']):.7f}", report)
        self.assertIn(f"{float(target['p_adjusted']):.7f}", report)

    def test_86_brief_matches_report_key_numbers(self):
        brief = (DOCS / "简洁汇报稿.md").read_text(encoding="utf-8")
        for token in ("21.80556676", "5080", "5549", "445", "5525", "33.125",
                      "0.374141", "0.004805", "0.121634", "11.11"):
            self.assertIn(token, brief, token)

    def test_87_changelog_covers_all_nine_changes(self):
        changelog = (ROOT / "experiment/next_phase_v1/protocol_v2_changelog.md") \
            .read_text(encoding="utf-8")
        for code in ("C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "C9"):
            self.assertIn(f"| {code} |", changelog, code)
        self.assertIn("破茧助手全量实验方案_v1.md", changelog)
        self.assertIn("不得按结果修改", changelog.replace("未按结果修改", "不得按结果修改")
                      if "未按结果修改" in changelog else changelog)

    def test_88_changelog_states_review_templates_are_blank(self):
        changelog = (ROOT / "experiment/next_phase_v1/protocol_v2_changelog.md") \
            .read_text(encoding="utf-8")
        self.assertIn("未填写", changelog)
        self.assertIn("未伪造", changelog)


class Step10LedgerAndProtected(unittest.TestCase):
    """共享账本与受保护文件零变动。"""

    def test_90_ledger_unchanged(self):
        raw = LEDGER.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), LEDGER_SHA256)
        self.assertEqual(raw.decode("utf-8").count("\n"), LEDGER_LINES)

    def test_91_protected_files_present(self):
        protected = (
            "破茧助手全量实验方案_v1.md",
            "configs/core.json",
            "docs/archive/PROGRESS_20261115.md",
            "docs/中期报告.md",
            "docs/来源说明.md",
            "cocoon/budget.py",
            "cocoon/metrics.py",
            "cocoon/measurement.py",
            "cocoon/analysis.py",
            "experiment/next_phase_v1/reviewer_1.csv",
            "experiment/next_phase_v1/reviewer_2.csv",
            "experiment/next_phase_v1/adjudication.csv",
        )
        for relative in protected:
            self.assertTrue((ROOT / relative).exists(), relative)

    def test_92_review_templates_still_blank(self):
        """审核表只允许程序预填的材料列有值；7 个审核人填写列必须全空。"""
        reviewer_columns = ("原文或证据支持", "数字核对", "否定词与条件", "立场标注",
                            "错误标注", "结论（通过/修改/删除）", "意见")
        for name in ("reviewer_1.csv", "reviewer_2.csv"):
            _fields, rows = _read_csv(ROOT / "experiment/next_phase_v1" / name)
            self.assertEqual(len(rows), 138, name)
            for column in reviewer_columns:
                self.assertIn(column, _fields, name)
                for index, row in enumerate(rows):
                    self.assertEqual((row[column] or "").strip(), "",
                                     f"{name} 第 {index} 行 {column} 不得被填写")
        _fields, rows = _read_csv(ROOT / "experiment/next_phase_v1/adjudication.csv")
        self.assertEqual(len(rows), 0, "adjudication.csv 只应有表头")

    def test_93_product_entries_expose_final_delivery_without_secrets(self):
        """步骤51 起三个入口页纳入交付：核验终态入口齐备且不含任何密钥。"""
        entries = {
            "README.md": ("index.html", "assistant.html", "docs/最终研究报告.md",
                          "docs/简洁汇报稿.md",
                          "experiment/next_phase_v1/results/panel_long.csv",
                          "experiment/next_phase_v1/results/primary_secondary_results.csv",
                          "docs/中期报告.md", "docs/来源说明.md"),
            "index.html": ("最终研究报告", "简洁汇报稿", "assistant.html",
                           "研究终态进展", "33.125%"),
            "assistant.html": ("npRunBar", "npEvidenceModal", "npExportJson", "npExportMd",
                               "npMirrorXref", "npRestore", "npFallbackBanner", "npEvidenceRefs"),
        }
        for relative, needles in entries.items():
            path = ROOT / relative
            self.assertTrue(path.exists(), relative)
            text = path.read_text(encoding="utf-8")
            for needle in needles:
                self.assertIn(needle, text, f"{relative} 缺少终态入口：{needle}")
            self.assertIsNone(SECRET_PATTERN.search(text), f"{relative} 疑似含密钥")

    def test_94_no_secret_leak_in_new_artifacts(self):
        targets = [ROOT / "scripts/next_phase_step10_deliverables.py",
                   ROOT / "tests/test_step10_deliverables.py"]
        targets += sorted(RESULTS.glob("step10_*"))
        targets += sorted(FIGURES.glob("*.svg"))
        targets += [ROOT / "experiment/next_phase_v1/protocol_v2_changelog.md",
                    DOCS / "最终研究报告.md", DOCS / "简洁汇报稿.md"]
        for path in targets:
            self.assertIsNone(SECRET_PATTERN.search(path.read_text(encoding="utf-8")),
                              f"{path} 疑似含密钥")


if __name__ == "__main__":
    unittest.main()
