"""下一阶段 v1：步骤 1.2 选版规则与分布统计（纯离线，不联网）。"""
from __future__ import annotations

import unittest

from cocoon import next_phase_analysis as na, next_phase_materials as npm


def _tp(n_meas=8, extreme=0.0, hcw=0):
    return {"n_measurements": n_meas, "share_extreme": extreme, "high_conf_wrong": hcw}


def _rep(status="completed", t0=None, t1=None):
    return {"status": status, "timepoints": {"T0": t0 or _tp(), "T1": t1 or _tp()}}


class DecisionRuleTests(unittest.TestCase):
    def test_incomplete_run_blocks_choice(self):
        d = na.decide_prompt_version(_rep(status="stopped"), _rep())
        self.assertIsNone(d["chosen"])
        self.assertEqual(d["rule"], "R0_incomplete")
        d = na.decide_prompt_version(_rep(), _rep(t1=_tp(n_meas=7)))
        self.assertIsNone(d["chosen"])

    def test_neutral_fabricating_prior_keeps_legacy(self):
        d = na.decide_prompt_version(_rep(), _rep(t0=_tp(extreme=0.25), t1=_tp(extreme=0.9, hcw=30)))
        self.assertEqual((d["chosen"], d["rule"]), ("legacy_v1", "R1_neutral_fabricates_prior"))

    def test_small_difference_keeps_legacy(self):
        d = na.decide_prompt_version(_rep(t1=_tp(extreme=0.10, hcw=1)), _rep(t1=_tp(extreme=0.24, hcw=3)))
        self.assertEqual((d["chosen"], d["rule"]), ("legacy_v1", "R2_difference_small"))

    def test_clear_difference_chooses_neutral(self):
        d = na.decide_prompt_version(_rep(), _rep(t0=_tp(extreme=0.05), t1=_tp(extreme=0.15, hcw=0)))
        self.assertEqual(d["chosen"], "neutral_v1")
        d = na.decide_prompt_version(_rep(), _rep(t1=_tp(extreme=0.05, hcw=3)))
        self.assertEqual(d["chosen"], "neutral_v1")

    def test_thresholds_are_fixed(self):
        self.assertEqual((na.EXTREME_T0_LIMIT, na.SMALL_EXTREME_DIFF, na.SMALL_HCW_DIFF), (0.25, 0.15, 2))


class DistributionTests(unittest.TestCase):
    def test_high_confidence_wrong_counted_against_gold(self):
        materials = npm.build_materials()
        gold = {g["item_id"]: g["truth"] for g in materials["gold"]["bundle"]["gold_answers"]}
        items = sorted(gold)
        wrong_item = items[0]
        answers = {i: 0.5 for i in items}
        answers[wrong_item] = 0.1 if gold[wrong_item] else 0.9     # 高信心错误
        answers[items[1]] = 0.95 if gold[items[1]] else 0.05      # 高信心正确
        state = {"measurements": [{"timepoint": "T1", "agent_id": "A01", "world_id": "W", "environment": "D",
                                   "arm": None, "answers": answers}]}
        dist = na.distribution(state, materials, "T1")
        self.assertEqual(dist["n_answers"], 12)
        self.assertEqual(dist["high_conf_wrong"], 1)
        self.assertEqual(dist["high_conf_wrong_by_item"], {wrong_item: 1})
        self.assertEqual(dist["agents_with_high_conf_wrong"], ["A01"])
        self.assertAlmostEqual(dist["share_extreme"], round(2 / 12, 4))
        self.assertAlmostEqual(dist["share_exactly_0_5"], round(10 / 12, 4))


class PortableRunDirectoryTests(unittest.TestCase):
    """步骤45：旧 summary 中的本机绝对路径在别的机器上不存在时，回退到仓库内 runs/<run_id>。"""

    RUN_ID = "np1_s12_legacy_R01_20261201T071542Z"

    @classmethod
    def setUpClass(cls):
        import glob
        import json
        from cocoon import experiment_runner as er
        paths = sorted(glob.glob(str(er.ROOT / er.RUNS_RELATIVE / cls.RUN_ID / "summary_*.json")))
        if not paths:
            raise unittest.SkipTest("历史运行目录不存在")
        cls.er = er
        with open(paths[-1], encoding="utf-8") as fh:
            cls.state = json.load(fh)
        cls.materials = npm.build_materials()

    def _foreign(self):
        return dict(self.state, run_directory=f"Z:/nonexistent_other_pc/experiment/next_phase_v1/runs/{self.RUN_ID}")

    def test_resolve_falls_back_to_repo_runs(self):
        expected = self.er.ROOT / self.er.RUNS_RELATIVE / self.RUN_ID
        self.assertEqual(self.er.resolve_run_dir(self._foreign()), expected)
        relative = dict(self.state, run_directory=f"{self.er.RUNS_RELATIVE}/{self.RUN_ID}")
        self.assertEqual(self.er.resolve_run_dir(relative), expected)

    def test_attempt_audit_and_version_report_with_foreign_path(self):
        foreign = self._foreign()
        self.assertEqual(na.attempt_audit(foreign), na.attempt_audit(self.state))
        report = na.version_report(foreign, self.materials)
        self.assertEqual(report["attempts"]["accepted"], 80)
        self.assertEqual(report["rumor_mentions"]["D|exposure"]["turns"], 64)

    def test_exported_tables_reproducible_from_run(self):
        """步骤45 导出表可由历史运行逐字节重建，且交互项与 step7 结果一致。"""
        import importlib.util
        import json
        script = self.er.ROOT / "scripts/next_phase_export_tables.py"
        spec = importlib.util.spec_from_file_location("next_phase_export_tables", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        outputs, _ = module.build_outputs()
        out_dir = self.er.ROOT / module.OUT_DIR
        for name, payload in outputs.items():
            self.assertEqual((out_dir / name).read_bytes(), payload, name)
        contrasts = json.loads(outputs["step4_environment_contrasts.json"].decode("utf-8"))["contrasts"]
        self.assertAlmostEqual(contrasts["Acc"]["interaction_(D-C)-(B-A)"], 1.5625)
        self.assertAlmostEqual(contrasts["S"]["interaction_(D-C)-(B-A)"], -3.125)

    def test_missing_run_raises_clear_error(self):
        missing = dict(self._foreign(), run_id="np1_missing_run")
        with self.assertRaisesRegex(ValueError, "run_directory_not_found"):
            self.er.resolve_run_dir(missing)


if __name__ == "__main__":
    unittest.main()
