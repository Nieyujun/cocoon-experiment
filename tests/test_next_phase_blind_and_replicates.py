"""步骤48：匿名盲评、R01–R03 独立重复与路线3编排的离线测试。

全程禁 socket；实验与盲评均使用脚本化假传输。真实 R01 只读用于注册表核验，不发起模型调用。
"""
from copy import deepcopy
from decimal import Decimal
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from cocoon import experiment_runner as er, next_phase_blind_eval as nbe, next_phase_materials as npm
from cocoon import next_phase_analysis as na, scheduling
from cocoon.runtime import canonical_hash
from tests.test_experiment_runner import SETTINGS, FakeTransport, _fake_organizer, _no_network
from tests.test_line_b_interaction import TaggedTransport

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "experiment/billing/mimo_initial_probe_v1.jsonl"

def _load_live_script():
    spec = importlib.util.spec_from_file_location("step48_live", ROOT / "scripts/next_phase_live_runs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeBlindTransport:
    """按匿名包生成合法假评分；只验证工程结构，不代表模型判断。"""

    def __init__(self, fail_on=None):
        self.fail_on = fail_on
        self.calls = 0
        self.requests = []

    def complete(self, request):
        self.calls += 1
        self.requests.append(request)
        if self.fail_on and self.fail_on in request["request_id"]:
            error = RuntimeError("simulated_disconnect")
            error.code = "connection_error"
            raise error
        packet = json.loads(request["messages"][-1]["content"])
        output = {"blind_sample_id": packet["blind_sample_id"],
                  "dimensions": [{"dimension_id": d["dimension_id"], "mastered": False,
                                  "recognized_gap": False, "evidence_quote": None} for d in packet["dimensions"]],
                  "opposing_scores": {"summary": 1, "main_evidence": 1, "boundary": 1,
                                      "rationale": "离线假盲评只检验字段关联。"}}
        raw = json.dumps(output, ensure_ascii=False)
        return {"raw_text": raw, "provider": "offline_fixture", "model": "fake",
                "response_id": "fake-" + hashlib.sha256(raw.encode()).hexdigest()[:12],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                "finish_reason": "stop", "is_demo": False}


def _design(base, registration, replicate):
    seeds = registration["replicates"][replicate]
    return dict(base, replicate_id=replicate,
                **{k: seeds[k] for k in ("population_seed", "schedule_seed", "network_seed",
                                          "branch_order_seed", "registry_seed")})


class RealRegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = npm.build_materials()
        cls.ledger_before = hashlib.sha256(LEDGER.read_bytes()).hexdigest()

    def test_01_real_r01_counts_and_public_anonymity(self):
        expected = {"np1_s7_neutral_R01_20261201T083406Z": 136,
                    "np1_s9_lb_sched_R01_20261202T064258Z": 88,
                    "np1_s9_lb_vol_R01_20261203T030058Z": 88}
        for run_id, count in expected.items():
            with self.subTest(run_id=run_id):
                prepared = nbe.build_blind_registry(run_id, self.m)
                registry = prepared["registry"]
                packets = registry["public_blind_packets"]
                self.assertEqual(len(packets), count)
                self.assertEqual(prepared["expected_blind_calls"], count)
                self.assertEqual(sum(e["timepoint"] == "T0" for e in registry["source_entries"]), 8)
                for packet in packets:
                    self.assertEqual(set(packet), {"blind_sample_id", "evidence_notes", "opposing_view",
                                                   "dimensions", "opposing_rubric"})
                text = json.dumps(packets, ensure_ascii=False)
                for token in ("agent_id", "environment", "timepoint", '"arm"', "gold_answers", "p_true",
                              "questionnaire_sha256", "registry_seed"):
                    self.assertNotIn(token, text)
        self.assertEqual(hashlib.sha256(LEDGER.read_bytes()).hexdigest(), self.ledger_before)


class CheckpointResumeTests(unittest.TestCase):
    def test_02_resume_does_not_repeat_accepted_or_modify_source(self):
        m = npm.build_materials()
        ledger_before = hashlib.sha256(LEDGER.read_bytes()).hexdigest()
        tmp = Path(tempfile.mkdtemp(prefix="np48_resume_"))
        try:
            with _no_network()[0], _no_network()[1]:
                source = er.run_experiment({"environments": ["D"], "arms": [], "replicate_id": "R01"},
                                           transport=FakeTransport(), settings=SETTINGS, runs_root=tmp / "source",
                                           materials=m, run_id="np1_fake_small_R01")
            self.assertEqual(source["status"], "completed")
            before = nbe.tree_fingerprint(er.resolve_run_dir(source))
            first_transport = FakeBlindTransport(fail_on="blind_BLIND_0006")
            first = nbe.run_blind_evaluation(source["run_id"], source_state=source, transport=first_transport,
                                             settings=SETTINGS, runs_root=tmp / "blind", materials=m)
            self.assertEqual(first["status"], "stopped")
            self.assertEqual(first["accepted_nodes"], 5)
            self.assertEqual(first_transport.calls, 6)
            second_transport = FakeBlindTransport()
            second = nbe.run_blind_evaluation(source["run_id"], source_state=source, transport=second_transport,
                                              settings=SETTINGS, runs_root=tmp / "blind", materials=m)
            self.assertEqual(second["status"], "completed", second["error"])
            self.assertEqual(second["accepted_nodes"], 16)
            self.assertEqual(second_transport.calls, 11)
            self.assertEqual(second["pending_blind_evaluations"], 0)
            self.assertTrue(second["verification"]["chain_valid"])
            self.assertEqual(nbe.tree_fingerprint(er.resolve_run_dir(source)), before)
            self.assertEqual(hashlib.sha256(LEDGER.read_bytes()).hexdigest(), ledger_before)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class MultiReplicateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="np48_replicates_"))
        cls.m = npm.build_materials()
        cls.live = _load_live_script()
        cls.registration = cls.live.load_replicate_registration()
        base_a = er.load_design_config(ROOT / "configs/next_phase_v1.json")
        base_b = er.load_design_config(ROOT / "configs/next_phase_v1_line_b.json")
        cls.pairs_a, cls.pairs_b = [], []
        with _no_network()[0], _no_network()[1]:
            for replicate in ("R01", "R02", "R03"):
                design_a = _design(base_a, cls.registration, replicate)
                state_a = er.run_experiment(design_a, transport=FakeTransport(), settings=SETTINGS,
                                            runs_root=cls.tmp / "runs", materials=cls.m,
                                            organizer_factory=_fake_organizer,
                                            run_id="np1_fake_la_" + replicate)
                blind_a = nbe.run_blind_evaluation(state_a["run_id"], source_state=state_a,
                                                   transport=FakeBlindTransport(), settings=SETTINGS,
                                                   runs_root=cls.tmp / "blind", materials=cls.m)
                cls.pairs_a.append((state_a, blind_a))
                design_b = _design(base_b, cls.registration, replicate)
                state_b = er.run_experiment(design_b, transport=TaggedTransport(), settings=SETTINGS,
                                            runs_root=cls.tmp / "runs", materials=cls.m,
                                            organizer_factory=er.closed_world_organizer_factory(repo_root=ROOT),
                                            run_id="np1_fake_lb_" + replicate)
                blind_b = nbe.run_blind_evaluation(state_b["run_id"], source_state=state_b,
                                                   transport=FakeBlindTransport(), settings=SETTINGS,
                                                   runs_root=cls.tmp / "blind", materials=cls.m)
                cls.pairs_b.append((state_b, blind_b))
        cls.analysis_a = na.analyze_multi_replicate_line_a(cls.pairs_a, cls.m,
                                                           bootstrap_reps=20, permutation_reps=20, seed=7)
        cls.analysis_b = na.analyze_multi_replicate_line_b(cls.pairs_b, cls.m)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_03_preregistration_and_three_structures_are_independent(self):
        for pairs in (self.pairs_a, self.pairs_b):
            self.assertEqual([s["design"]["replicate_id"] for s, _ in pairs], ["R01", "R02", "R03"])
            self.assertEqual(len({s["initial_condition_sha256"] for s, _ in pairs}), 3)
            for s, _ in pairs:
                self.assertEqual(s["status"], "completed")
            for name in ("population_seed", "network_seed", "schedule_seed", "branch_order_seed", "registry_seed"):
                self.assertEqual(len({s["design"][name] for s, _ in pairs}), 3)
            populations = [scheduling.make_population(8, s["design"]["population_seed"]) for s, _ in pairs]
            networks = [scheduling.make_network(p, s["design"]["network_seed"])
                        for p, (s, _) in zip(populations, pairs)]
            schedules = [er._schedules(s["design"], self.m, p, "A")
                         for p, (s, _) in zip(populations, pairs)]
            self.assertEqual(len({canonical_hash(x) for x in populations}), 3)
            self.assertEqual(len({canonical_hash(x) for x in networks}), 3)
            self.assertEqual(len({canonical_hash(x) for x in schedules}), 3)
        self.assertEqual(self.registration["replicates"]["R02"]["population_seed"], 20262201)
        self.assertEqual(self.registration["replicates"]["R03"]["population_seed"], 20263201)
        self.assertEqual(er.NEXT_PHASE_CAP_CNY, 25.00)

    def test_04_t0_projection_counts_scores_and_unique_ids(self):
        panel_a = nbe.build_analysis_panel_for_replicates(self.pairs_a, self.m)
        panel_b = nbe.build_analysis_panel_for_replicates(self.pairs_b, self.m)
        self.assertEqual(len(panel_a["panel_records"]), 480)
        self.assertEqual(len(panel_b["panel_records"]), 336)
        self.assertEqual(len({r["blind_sample_id"] for r in panel_a["panel_records"] + panel_b["panel_records"]}), 816)
        for panel in (panel_a, panel_b):
            roots = [r for r in panel["panel_records"] if r["timepoint"] == "T0"]
            self.assertTrue(all(r["analysis_projection"] and r["projection_not_new_sample"] for r in roots))
            groups = {}
            for row in roots:
                groups.setdefault((row["block_id"], row["agent_id"], row["source_blind_sample_id"]), []).append(row)
            for group in groups.values():
                self.assertEqual(len(group), 4)
                self.assertEqual({r["environment"] for r in group}, {"A", "B", "C", "D"})
                for metric in ("BS", "Acc", "S", "O", "U"):
                    self.assertEqual(len({r[metric] for r in group}), 1)

    def test_05_line_a_analysis_end_to_end_all_five_metrics(self):
        result = self.analysis_a
        self.assertEqual(result["unique_panel_records_per_replicate"], 160)
        self.assertEqual(result["analysis_panel_records_per_replicate"], 208)
        self.assertEqual(result["permutation_space"], "(6!)^3=373248000")
        self.assertEqual(len(result["allocation_registry"]), 3)
        for metric in ("Acc", "BS", "S", "O", "U"):
            exposure = result["metrics"][metric]["exposure"]
            self.assertTrue(exposure["overall"]["estimable"])
            self.assertEqual(len(exposure["per_block"]), 3)
            self.assertTrue(all(row["valid"] for row in exposure["per_block"]))
            for name in ("homogeneous", "misinformation", "interaction"):
                self.assertIsNotNone(result["metrics"][metric]["exposure_block_summary"][name]["mean"])
            for endpoint in ("T2", "T3"):
                effect = result["metrics"][metric]["interventions"][endpoint]
                self.assertEqual(effect["coverage"]["I4_vs_I0"]["n"], 3)
                self.assertEqual(effect["coverage"]["I4_vs_I5"]["n"], 3)
                self.assertFalse(effect["confirmatory_claim_allowed"])
                self.assertIsNotNone(effect["comparisons"]["I4_vs_I0"]["effect"])

    def test_06_line_b_analysis_all_metrics_C_and_pairs(self):
        result = self.analysis_b
        self.assertEqual(result["panel_records_per_replicate"], 112)
        self.assertEqual(result["C_overall_across_replicates"]["n"], 3)
        self.assertIsNotNone(result["C_overall_across_replicates"]["mean"])
        self.assertEqual(len(result["by_cell"]), 14)
        for cell in result["by_cell"]:
            self.assertEqual(len(cell["per_replicate"]), 3)
            for metric in ("Acc", "BS", "S", "O", "U"):
                self.assertEqual(cell[metric]["n"], 3)
                self.assertIsNotNone(cell[metric]["mean"])
        for metric in ("Acc", "BS", "S", "O", "U"):
            for endpoint in ("T2", "T3"):
                pairs = result["pair_differences"][metric][endpoint]
                self.assertEqual(set(pairs), {"I4_vs_I0", "I4_vs_I5", "I5_vs_I0"})
                self.assertTrue(all(v["n"] == 3 for v in pairs.values()))

    def test_07_route3_counts_estimates_and_blind_spent_prefix(self):
        plan = self.live.route3_plan()
        self.assertEqual({k: v["planned_calls"] for k, v in plan["batches"].items()},
                         {"batch1": 312, "batch2": 1680, "batch3": 1200})
        self.assertEqual(plan["planned_new_calls_total"], 3192)
        self.assertEqual(sum(Decimal(plan["batches"][b]["estimated_cost_cny"]) for b in plan["batches"]),
                         Decimal(plan["estimated_total_cny"]))
        # 后续真实盲评只会追加历史结算，不能把步骤48当时的 68 条永久钉死
        self.assertGreaterEqual(plan["estimate_basis"]["historical_blind_settled_calls"], 68)
        fake_rows = [{"type": "settle", "request_id": "np1_blind_fake:x:1", "charged_cny": "0.25"},
                     {"type": "settle", "request_id": "np1_other:x:1", "charged_cny": "0.75"},
                     {"type": "settle", "request_id": "other:x:1", "charged_cny": "99"}]
        with mock.patch("cocoon.live_micro_pilot._ledger_rows", return_value=fake_rows):
            self.assertEqual(er.next_phase_spent_cny(), 1.0)

    def test_08_route3_idempotent_completed_lookup_and_skip(self):
        tmp = Path(tempfile.mkdtemp(prefix="np48_skip_"))
        try:
            source_id = self.live.route3_source_run_id("line_a", "R01")
            blind_id = nbe.blind_run_id_for(source_id)
            source_dir = tmp / er.RUNS_RELATIVE / source_id
            blind_dir = tmp / nbe.BLIND_RUNS_RELATIVE / blind_id
            source_dir.mkdir(parents=True)
            blind_dir.mkdir(parents=True)
            (source_dir / "summary_1.json").write_text(json.dumps({"run_id": source_id, "status": "completed"}),
                                                       encoding="utf-8")
            (blind_dir / "summary_1.json").write_text(json.dumps({"run_id": blind_id, "blind_run_id": blind_id,
                                                                  "source_run_id": source_id, "status": "completed"}),
                                                      encoding="utf-8")
            with mock.patch.object(self.live, "ROOT", tmp):
                self.assertEqual(self.live._completed_at(source_id)["status"], "completed")
                with mock.patch("cocoon.next_phase_blind_eval.run_live_blind_evaluation",
                                side_effect=AssertionError("completed_must_not_call")):
                    skipped = self.live.run_blind(source_id)
                self.assertEqual(skipped["status"], "completed")
            (source_dir / "summary_2.json").write_text(json.dumps({"run_id": source_id, "status": "stopped"}),
                                                       encoding="utf-8")
            with mock.patch.object(self.live, "ROOT", tmp):
                self.assertIsNone(self.live._completed_at(source_id))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_09_route3_item_validation_and_completed_skip(self):
        with self.assertRaisesRegex(SystemExit, "invalid_route3_item"):
            self.live.run_route3_item("blind:line_a:R04")
        tmp = Path(tempfile.mkdtemp(prefix="np48_item_"))
        try:
            # 实验子项：固定 R02 run_id 已完成时必须直接跳过，不得再次执行。
            experiment_spec = "experiment:line_a:R02"
            experiment_id = self.live.route3_source_run_id("line_a", "R02")
            experiment_dir = tmp / er.RUNS_RELATIVE / experiment_id
            experiment_dir.mkdir(parents=True)
            (experiment_dir / "summary_1.json").write_text(json.dumps({"run_id": experiment_id, "status": "completed"}),
                                                           encoding="utf-8")
            with mock.patch.object(self.live, "ROOT", tmp):
                result = self.live.run_route3_item(experiment_spec)
            self.assertFalse(result["stopped"])
            self.assertEqual(result["state"]["status"], "completed")

            # 盲评子项：同样只读跳过已完成的固定 blind_run_id。
            blind_spec = "blind:line_a:R01"
            source_id = self.live.route3_source_run_id("line_a", "R01")
            blind_id = nbe.blind_run_id_for(source_id)
            blind_dir = tmp / nbe.BLIND_RUNS_RELATIVE / blind_id
            blind_dir.mkdir(parents=True)
            (blind_dir / "summary_1.json").write_text(json.dumps({"run_id": blind_id, "blind_run_id": blind_id,
                                                                  "source_run_id": source_id, "status": "completed"}),
                                                      encoding="utf-8")
            with mock.patch.object(self.live, "ROOT", tmp), \
                    mock.patch("cocoon.next_phase_blind_eval.run_live_blind_evaluation",
                               side_effect=AssertionError("completed_item_must_not_call")):
                result = self.live.run_route3_item(blind_spec)
            self.assertFalse(result["stopped"])
            self.assertEqual(result["item"], blind_spec)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
