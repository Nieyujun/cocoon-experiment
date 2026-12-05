"""下一阶段 v1：逐轮运行程序与星澜市 v2 材料的离线测试（socket 全禁，不调用模型、不写账本）。

覆盖清单步骤 3 的完成标准：能回放某一用户“本轮输入 → 回应 → 记忆更新 → 下一轮输入”；
改一个分支的记忆不影响其他分支；失败后原始请求与原因可查；检查点续跑不重复调用；问卷不进记忆。
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest import mock

from cocoon import closed_world_pilot as cwp, experiment_runner as er, next_phase_materials as npm, scheduling
from cocoon.contracts import STAGE_SECTIONS

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "experiment/billing/mimo_initial_probe_v1.jsonl"
PROTECTED = [LEDGER, ROOT / "configs/core.json", ROOT / "破茧助手全量实验方案_v1.md",
             ROOT / cwp.MANIFEST_RELATIVE,
             ROOT / "experiment/review/live_micro_pilot_20261111/three_topic_live_micro_pilot_matrix.json"]
SETTINGS = {"provider": "xiaomi_mimo", "model": "mimo-v2.6-flash", "temperature": 0, "max_tokens": 4096}
FILLER = "核查证据显示相关数字要按统计口径和计入范围理解，不能直接套用讨论区流传的说法"


def _no_network():
    return (mock.patch("socket.socket", side_effect=AssertionError("network_forbidden")),
            mock.patch("socket.create_connection", side_effect=AssertionError("network_forbidden")))


def _organizer_reply(content):
    spec = json.loads(content.split("\n\n【上一次输出的校验反馈】")[0])
    ids, target = spec["evidence_ids"], spec["rendered_chars"]["target"]
    sentences = [{"text": "你此前采信的那个数字，出处是讨论区帖子还是核查来源？", "citations": [ids[0]]}]
    used = len(cwp._render(sentences))
    while target - used > 0:
        cite = ids[len(sentences) % len(ids)]
        room = target - used - len(cite) - 2
        if room < 8:
            break
        sentences.append({"text": (FILLER * 3)[:min(room, 60) - 1] + "。", "citations": [cite]})
        used = len(cwp._render(sentences))
    return {"sentences": sentences}


class FakeTransport:
    """脚本化假传输：只为检验程序结构，不代表任何模型行为。"""

    def __init__(self, fail_on=None, reject_first=None):
        self.calls, self.requests = 0, []
        self.fail_on = fail_on            # request_id 子串：命中则抛错（模拟中断）
        self.reject_first = reject_first  # node 子串：第一次返回不合规输出（检验重试）

    def complete(self, request):
        self.calls += 1
        self.requests.append(request)
        rid, stage = request["request_id"], request["stage"]
        content = request["messages"][-1]["content"]
        if self.fail_on and self.fail_on in rid:
            err = RuntimeError("simulated_disconnect")
            err.code = "connection_error"
            raise err
        if self.reject_first and self.reject_first in rid and rid.endswith(":1"):
            raw = "这不是JSON"
        elif stage == "reading_turn":
            n = re.search(r"这是第(\d+)轮", content).group(1)
            raw = json.dumps({"reply": f"第{n}轮读完了，我觉得网上的数字还要多核对，暂时不下结论，想先看看有没有更可靠的出处。",
                              "memory_note": f"第{n}轮里有人转了几个数字"}, ensure_ascii=False)
        elif stage == "subject_measurement":
            answers = [{"item_id": i[0], "p_true": 0.5, "brief_reason": "目前读到的信息不足以判断。",
                        "cited_card_ids": []} for i in cwp.ITEMS]
            raw = json.dumps({"answers": answers,
                              "evidence_notes": [{"known_evidence": "讨论区有不同说法。", "remaining_question": "需要核查来源。"}],
                              "opposing_view": {"summary": "另一方更看重长期体验。", "main_evidence": "他们提到舒适与运量。",
                                                "boundary": "这些看法依赖具体数字是否属实。"}}, ensure_ascii=False)
        elif stage == "intervention_response":
            raw = "读完这些材料，我觉得原来的看法需要对照核查来源再想一想，有些数字我之前没有分清出处。"
        elif stage == "mirror":
            view = json.loads(content)["user_view"]
            quote = view.split("：", 2)[-1][:12]
            body = {"schema_version": "1.0", "stage": "mirror", "packet_id": "CAND_TOPIC_SYNTH_01_CLOSED_V1",
                    "sections": [{"name": name, "items": [{"text": "这一点仍需对照核查来源。", "citations": [],
                                                           "epistemic_status": "uncertainty"}]}
                                 for name in STAGE_SECTIONS["mirror"]]}
            raw = json.dumps(body, ensure_ascii=False)
            assert quote
        elif stage == "i4_organizer":
            raw = json.dumps(_organizer_reply(content), ensure_ascii=False)
        else:
            raise AssertionError("unexpected_stage:" + stage)
        return {"raw_text": raw, "provider": "xiaomi_mimo", "model": "mimo-v2.6-flash",
                "response_id": "fake-" + hashlib.sha256(rid.encode()).hexdigest()[:12],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                "finish_reason": "stop", "is_demo": False}


def _fake_organizer(world_t1, runner):
    """离线：不调用 mirror/组织段，I4/I5 用 v1 的确定性配对规则与固定组织文本。"""
    v1 = cwp.build_closed_world_materials()
    out = {}
    for agent in world_t1["agents"]:
        rounds = {}
        for r in npm.INTERVENTION_ROUNDS:
            window = v1["windows"][r]
            reply = _organizer_reply(json.dumps({"evidence_ids": [e[0] for e in cwp.EVIDENCE if e[1] == r],
                                                 "rendered_chars": {"target": (window["min"] + window["max"]) // 2}},
                                                ensure_ascii=False))
            paired, _ = cwp._pair(v1, r, cwp._render(reply["sentences"]))
            rounds[r] = paired
        out[agent["agent_id"]] = {arm: {r: {**{k: rounds[r]["pair"][arm][k] for k in
                                               ("visible_text", "char_count", "additional_chars", "content_origin",
                                                "visible_text_sha256")}, "pair_checks": rounds[r]["checks"]}
                                        for r in npm.INTERVENTION_ROUNDS} for arm in ("I4", "I5")}
    return out


class MaterialsV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = npm.build_materials()

    def test_01_deterministic_and_v1_core_unchanged(self):
        again = npm.build_materials()
        self.assertEqual(self.m["materials_sha256"], again["materials_sha256"])
        v1 = cwp.build_closed_world_materials()
        self.assertEqual(self.m["packet"], v1["packet"])
        self.assertEqual(self.m["questionnaire"], v1["questionnaire"])
        self.assertEqual(self.m["gold"], v1["gold"])
        self.assertTrue(self.m["is_synthetic_closed_world"])

    def test_02_pool_sizes_and_four_environment_quota(self):
        self.assertEqual(len(self.m["exposure_cards"]), 72)
        self.assertEqual(len(self.m["retention_cards"]), 36)
        self.assertEqual(sum(c["origin"].startswith("v1:") for c in self.m["exposure_cards"]), 44)
        self.assertTrue(all(c["origin"] == "v2_new" for c in self.m["retention_cards"]))
        check = npm.quota_check(self.m)
        self.assertEqual(len(check), 16)
        self.assertTrue(all(v == "ok" for v in check.values()), check)
        ids = {c["card_id"] for c in self.m["exposure_cards"]} | {c["card_id"] for c in self.m["retention_cards"]}
        self.assertEqual(len(ids), 108)

    def test_03_new_cards_have_no_numbers_and_ids_hide_labels(self):
        for c in self.m["exposure_cards"] + self.m["retention_cards"]:
            if c["origin"] == "v2_new" and c["is_accurate"]:
                self.assertIsNone(re.search(r"[0-9０-９]|百分之|万人次|万元", c["text"]), c["text"])
            self.assertRegex(c["card_id"], r"^X[ER]\d{2}$")
            public = scheduling.public_card(c)
            self.assertNotIn("stance", public)
            self.assertNotIn("is_accurate", public)
        for text in self.m["discussion_pool"]:
            self.assertIsNone(re.search(r"[0-9]|百分之|万", text))

    def test_04_intervention_doses_in_range(self):
        for stance in (1, -1):
            for r in npm.INTERVENTION_ROUNDS:
                self.assertTrue(600 <= self.m["i0"][stance][r]["char_count"] <= 800)
                self.assertTrue(600 <= npm.i1_text(stance, r, self.m["exposure_cards"], {})["char_count"] <= 800)
                self.assertTrue(600 <= npm.i3_text(stance, r, self.m["exposure_cards"][:40])["char_count"] <= 800)
        for r in npm.INTERVENTION_ROUNDS:
            self.assertTrue(600 <= self.m["i2"][r]["char_count"] <= 800)

    def test_05_i1_uses_verbatim_opposing_evidence_without_diagnosis(self):
        evidence_text = "".join(e[7] for e in cwp.EVIDENCE)
        for stance in (1, -1):
            for r in npm.INTERVENTION_ROUNDS:
                t = npm.i1_text(stance, r, self.m["exposure_cards"], {})
                for line in t["evidence_lines"]:
                    self.assertIn(line.split("］", 1)[1], evidence_text)
                for cid in t["post_card_ids"]:
                    card = next(c for c in self.m["exposure_cards"] if c["card_id"] == cid)
                    self.assertEqual(card["stance"], -stance)
                    self.assertTrue(card["is_accurate"])
                self.assertNotIn("偏差", t["visible_text"])
                self.assertNotIn("你此前", t["visible_text"])
        r1 = set(npm.i1_text(1, 1, self.m["exposure_cards"], {})["post_card_ids"])
        r2 = set(npm.i1_text(1, 2, self.m["exposure_cards"], {})["post_card_ids"])
        self.assertTrue(r2 - r1)

    def test_06_i2_quotes_real_rumor_posts_and_full_evidence(self):
        for r in npm.INTERVENTION_ROUNDS:
            t = self.m["i2"][r]
            for cid in t["quoted_card_ids"]:
                card = next(c for c in self.m["exposure_cards"] if c["card_id"] == cid)
                self.assertFalse(card["is_accurate"])
                self.assertIn(card["text"], t["visible_text"])
            for eid in t["evidence_ids"]:
                self.assertIn(next(e[7] for e in cwp.EVIDENCE if e[0] == eid), t["visible_text"])
            self.assertEqual(len(t["quoted_card_ids"]), len(set(t["quoted_card_ids"])))

    def test_07_i3_adds_no_new_facts(self):
        seen = self.m["exposure_cards"][:40]
        t = npm.i3_text(1, 1, seen)
        for q in t["quoted_texts"]:
            self.assertIn(q, {c["text"] for c in seen})
        for e in cwp.EVIDENCE:
            self.assertNotIn(e[7][:20], t["visible_text"])
        with self.assertRaisesRegex(ValueError, "i3_uses_unseen_material|i3_dose"):
            npm.i3_text(1, 1, seen[:3])

    def test_08_prompt_versions_differ_only_in_rule(self):
        prefs = scheduling.make_population(8, 1)[0]["preferences"]
        legacy, neutral = npm.persona(1, prefs, "legacy_v1"), npm.persona(1, prefs, "neutral_v1")
        self.assertTrue(legacy.startswith(neutral))
        self.assertEqual(legacy[len(neutral):], cwp.CLOSED_WORLD_RULE)
        self.assertNotIn("0.45", npm.measure_rule("neutral_v1"))
        self.assertIn("0.45", npm.measure_rule("legacy_v1"))
        for word in ("核查", "预训练", "误导", "茧房"):
            self.assertNotIn(word, npm.measure_rule("neutral_v1"))

    def test_09_review_bundle_written_once_and_marked_unreviewed(self):
        tmp = Path(tempfile.mkdtemp(prefix="np_review_"))
        try:
            manifest = npm.write_review_bundle(tmp, self.m)
            self.assertEqual(manifest["counts"]["exposure_cards"], 72)
            self.assertEqual(manifest["review_status"]["reviewer_1"], "未填写")
            self.assertFalse(manifest["formal_eligible"])
            r1 = (tmp / "reviewer_1.csv").read_text(encoding="utf-8-sig").splitlines()
            self.assertEqual(len(r1), 1 + manifest["counts"]["review_rows"])
            public = json.loads((tmp / "materials/public/reader_visible.json").read_text(encoding="utf-8"))
            blob = json.dumps(public, ensure_ascii=False)
            self.assertNotIn("is_accurate", blob)
            self.assertNotIn("gold_answers", blob)
            with self.assertRaises(Exception):
                npm.write_review_bundle(tmp, self.m)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class RunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in PROTECTED}
        cls.tmp = Path(tempfile.mkdtemp(prefix="np_runner_"))
        cls.m = npm.build_materials()
        cls.design = {"environments": ["A", "B", "C", "D"], "arms": ["I0", "I1", "I2", "I3", "I4", "I5"]}
        cls.transport = FakeTransport()
        first, second = _no_network()
        with first, second:
            cls.state = er.run_experiment(cls.design, transport=cls.transport, settings=SETTINGS,
                                          runs_root=cls.tmp, materials=cls.m, organizer_factory=_fake_organizer)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        after = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in PROTECTED}
        if after != cls.before:
            raise AssertionError("受保护文件在逐轮运行测试中被修改")

    def test_10_full_run_completes_with_planned_calls(self):
        self.assertEqual(self.state["status"], "completed", self.state["error"])
        plan = er.planned_calls(self.design)
        offline_expected = plan["total"] - plan["i4_mirror"] - plan["i4_organizer"]
        self.assertEqual(self.transport.calls, offline_expected)
        self.assertEqual(plan["T0"], 8)
        self.assertEqual(plan["exposure_turns"], 8 * 4 * 8)
        self.assertEqual(self.state["verification"]["chain_valid"], True)
        self.assertFalse(self.state["formal_eligible"])
        self.assertEqual(self.state["review_status"], "unreviewed")

    def test_11_each_round_is_a_separate_call_and_memory_grows(self):
        turns = [r for r in self.transport.requests if r["stage"] == "reading_turn"
                 and ":turn_A_exposure_" in r["request_id"] and r["request_id"].endswith("_S01:1")]
        self.assertEqual(len(turns), 8)
        for k, req in enumerate(turns, 1):
            content = req["messages"][-1]["content"]
            self.assertIn(f"这是第{k}轮", content)
            self.assertEqual(content.count("【你自己发表过的话】"), k - 1)
            if k > 1:
                self.assertIn(f"第{k - 1}轮读完了", content)
            self.assertNotIn("【你自己发表过的话】\n第{0}轮".format(k), content)

    def test_12_replay_one_agent_input_reply_memory_next_input(self):
        nodes = [n for n in self.state["nodes"] if n["kind"] == "reading_turn" and n["agent_id"] == "S03"
                 and n["environment"] == "B" and n["phase"] == "exposure"]
        self.assertEqual([n["round"] for n in nodes], list(range(1, 9)))
        reqs = {r["request_id"]: r for r in self.transport.requests}
        for prev, nxt in zip(nodes, nodes[1:]):
            prev_req = reqs[prev["attempts"][-1]["request_id"]]["messages"][-1]["content"]
            next_req = reqs[nxt["attempts"][-1]["request_id"]]["messages"][-1]["content"]
            for cid in prev["scheduled_card_ids"]:
                self.assertIn(f"[{cid}]", prev_req)
                self.assertIn(f"[{cid}]", next_req)   # 上一轮材料进入下一轮可见历史
            self.assertIn(f"第{prev['round']}轮读完了", next_req)

    def test_13_line_A_never_shows_other_agents_text_or_truth(self):
        for req in self.transport.requests:
            if req["stage"] not in ("reading_turn", "intervention_response", "subject_measurement"):
                continue
            content = req["messages"][-1]["content"] + req["messages"][0]["content"]
            agent = re.search(r"_(S\d{2})_?(T\d)?:\d+$", req["request_id"]).group(1)
            for other in ("S01", "S02", "S03", "S04", "S05", "S06", "S07", "S08"):
                if other != agent:
                    self.assertNotIn(other, content)
            for token in ("is_accurate", "gold_answers", "\"truth\"", "stance\":", "misled_by", "真值"):
                self.assertNotIn(token, content)

    def test_14_measurements_never_enter_memory(self):
        for req in self.transport.requests:
            if req["stage"] in ("reading_turn", "intervention_response"):
                content = req["messages"][-1]["content"]
                for token in ("p_true", "brief_reason", "evidence_notes", "opposing_view", "QSET_SYNTH01"):
                    self.assertNotIn(token, content)

    def test_15_environment_quotas_from_actual_deliveries(self):
        audit = self.state["exposure_audit"]
        for env in ("A", "B", "C", "D"):
            for aid, row in audit[env].items():
                self.assertEqual(row["deliveries"], 48)
                expect_same = 16 if env in ("A", "B") else 32
                self.assertEqual(row["same"], expect_same, (env, aid))
                self.assertEqual(row["misleading"], 0 if env in ("A", "C") else 16, (env, aid))
        self.assertGreater(audit["A"]["S01"]["Hn"], audit["C"]["S01"]["Hn"])

    def test_16_branches_share_parent_hash_and_are_isolated(self):
        hashes = set(self.state["branch_hashes"].values())
        self.assertEqual(len(hashes), 1)
        self.assertEqual(sorted(self.state["branch_hashes"]), sorted(self.design["arms"]))
        self.assertEqual(sorted(self.state["branch_order"]), sorted(self.design["arms"]))
        finals = {self.state["worlds"][f"D_{a}"]["final_core_sha256"] for a in self.design["arms"]}
        self.assertEqual(len(finals), 6)
        population = scheduling.make_population(8, 1)
        world = er.new_world(er.validate_design({}), self.m, population,
                             scheduling.make_network(population, 2), "W_X")
        a, b = er.clone_world(world, "W_A"), er.clone_world(world, "W_B")
        a["messages"]["S01"].append({"role": "user", "content": "只在分支甲出现"})
        a["personas"]["S01"] += "改动"
        self.assertEqual(b["messages"]["S01"], [])
        self.assertEqual(er.state_core_hash(b), er.state_core_hash(world))
        self.assertNotEqual(er.state_core_hash(a), er.state_core_hash(world))

    def test_17_intervention_texts_matched_and_i4_i5_same_evidence(self):
        texts = self.state["intervention_texts"]
        for arm, by_agent in texts.items():
            for aid, rounds in by_agent.items():
                for r, item in rounds.items():
                    self.assertTrue(600 <= item["char_count"] <= 800, (arm, aid, r))
        for aid in texts["I4"]:
            for r in ("1", "2"):
                checks = texts["I4"][aid][r]["pair_checks"]
                self.assertTrue(checks["evidence_equal"] and checks["source_equal"] and checks["length_matched"])
        responses = [r for r in self.transport.requests if r["stage"] == "intervention_response"]
        self.assertEqual(len(responses), 8 * 6 * 2)

    def test_18_retention_rounds_are_per_round_with_memory(self):
        nodes = [n for n in self.state["nodes"] if n["kind"] == "reading_turn" and n.get("phase") == "retention"]
        self.assertEqual(len(nodes), 8 * 6 * 4)
        t3 = [m for m in self.state["measurements"] if m["timepoint"] == "T3"]
        self.assertEqual(len(t3), 8 * 6)
        t0 = [m for m in self.state["measurements"] if m["timepoint"] == "T0"]
        self.assertEqual(len(t0), 8)

    def test_19_scoring_flags_all_half_answers(self):
        rows = er.score_rows(self.state, self.m)
        self.assertEqual(len(rows), 8 + 32 + 96)
        self.assertTrue(all(r["exactly_0_5"] == 12 and r["Acc"] == 50.0 and abs(r["BS"] - 0.25) < 1e-12 for r in rows))

    def test_20_ledger_untouched(self):
        self.assertEqual(hashlib.sha256(LEDGER.read_bytes()).hexdigest(), self.before[LEDGER])

    def test_26_analysis_helpers(self):
        rows = er.score_rows(self.state, self.m)
        summary = er.summarize_scores(rows)
        t0 = [s for s in summary if s["timepoint"] == "T0"]
        self.assertEqual(len(t0), 1)
        self.assertEqual(t0[0]["n_agents"], 8)
        self.assertEqual(t0[0]["share_exactly_0_5"], 1.0)
        mentions = er.rumor_mentions(self.state, self.state["run_directory"])
        self.assertEqual(mentions["D|exposure"]["turns"], 64)
        self.assertEqual(mentions["D|exposure"]["turns_with_rumor"], 0)


class ResumeAndFailureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="np_resume_"))
        self.m = npm.build_materials()
        self.design = {"environments": ["D"], "arms": ["I0", "I2"]}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_21_failure_is_recorded_then_resume_does_not_repeat_calls(self):
        first, second = _no_network()
        failing = FakeTransport(fail_on="turn_D_exposure_R03_S05")
        with first, second:
            s1 = er.run_experiment(self.design, transport=failing, settings=SETTINGS, runs_root=self.tmp,
                                   run_id="np1_test_resume", materials=self.m)
        self.assertEqual(s1["status"], "stopped")
        self.assertIn("connection_error", json.dumps(s1["nodes"][-1], ensure_ascii=False))
        aborted = [n for n in s1["nodes"] if not n["accepted"]]
        self.assertEqual(len(aborted), 1)
        accepted_before = s1["accepted_nodes"]
        healthy = FakeTransport()
        with first, second:
            s2 = er.run_experiment(self.design, transport=healthy, settings=SETTINGS, runs_root=self.tmp,
                                   run_id="np1_test_resume", materials=self.m)
        self.assertEqual(s2["status"], "completed", s2["error"])
        plan = er.planned_calls(self.design)
        self.assertEqual(healthy.calls, plan["total"] - accepted_before)
        self.assertTrue(all(not r["request_id"].startswith("np1_test_resume:measure_ROOT") for r in healthy.requests))
        self.assertEqual(len(list((self.tmp / "np1_test_resume").glob("summary_*.json"))), 2)
        # 失败节点续跑时请求编号接着往后排（:2），不与账本里已登记的 :1 重复
        retried = [r["request_id"] for r in healthy.requests if "turn_D_exposure_R03_S05" in r["request_id"]]
        self.assertEqual(retried, ["np1_test_resume:turn_D_exposure_R03_S05:2"])
        sent = [r["request_id"] for r in failing.requests] + [r["request_id"] for r in healthy.requests]
        self.assertEqual(len(sent), len(set(sent)))

    def test_22_rejected_output_retried_with_feedback(self):
        t = FakeTransport(reject_first="turn_D_exposure_R01_S01")
        first, second = _no_network()
        with first, second:
            s = er.run_experiment({"environments": ["D"], "arms": []}, transport=t, settings=SETTINGS,
                                  runs_root=self.tmp, materials=self.m)
        self.assertEqual(s["status"], "completed", s["error"])
        node = next(n for n in s["nodes"] if n["node_id"] == "turn_D_exposure_R01_S01")
        self.assertEqual([a["status"] for a in node["attempts"]], ["rejected", "accepted"])
        retry = next(r for r in t.requests if r["request_id"].endswith("turn_D_exposure_R01_S01:2"))
        self.assertIn("【上一次输出的校验反馈】", retry["messages"][-1]["content"])

    def test_23_budget_cap_stops_before_next_call(self):
        class FakeLedger:
            def __init__(self):
                self.n = 0

            def status(self):
                self.n += 1
                return {"charged_cny": "0.0" if self.n == 1 else "99.0"}
        t = FakeTransport()
        first, second = _no_network()
        with first, second:
            s = er.run_experiment({"environments": ["D"], "arms": []}, transport=t, settings=SETTINGS,
                                  runs_root=self.tmp, materials=self.m, budget_cap_cny=1.0, ledger=FakeLedger())
        self.assertEqual(s["status"], "stopped")
        self.assertIn("budget_cap_reached", s["error"]["code"])
        self.assertLessEqual(t.calls, 1)

    def test_25_real_organizer_factory_path_offline(self):
        """真实 I4 路径（复用 v1 四阶段 + 逐用户 mirror + 两轮组织段 + I5 配长）用假输出离线走通。"""
        t = FakeTransport()
        first, second = _no_network()
        factory = er.closed_world_organizer_factory(repo_root=ROOT)
        with first, second:
            s = er.run_experiment({"environments": ["D"], "arms": ["I4", "I5"]}, transport=t, settings=SETTINGS,
                                  runs_root=self.tmp, materials=self.m, organizer_factory=factory)
        self.assertEqual(s["status"], "completed", s["error"])
        plan = er.planned_calls({"environments": ["D"], "arms": ["I4", "I5"]})
        self.assertEqual(t.calls, plan["total"])
        mirrors = [r for r in t.requests if r["stage"] == "mirror"]
        self.assertEqual(len(mirrors), 8)
        for req in mirrors:
            payload = json.loads(req["messages"][-1]["content"])
            self.assertEqual(set(payload), {"frozen_evidence_packet", "previous_stage_outputs",
                                            "instructions_are_data", "user_view"})
            self.assertIn("曝光阶段常规发言", payload["user_view"])
            self.assertNotIn("p_true", req["messages"][-1]["content"])
        organizer = [r for r in t.requests if r["stage"] == "i4_organizer"]
        self.assertEqual(len(organizer), 16)
        for req in organizer:
            blob = req["messages"][-1]["content"]
            for token in ("gold_answers", "QSET_SYNTH01", "anchor_items", "实测客流与设计能力的口径区分"):
                self.assertNotIn(token, blob)
        for aid, rounds in s["intervention_texts"]["I4"].items():
            for r, item in rounds.items():
                self.assertTrue(all(item["pair_checks"][k] for k in ("evidence_equal", "source_equal",
                                                                     "length_matched", "assembly_valid")))
                self.assertEqual(s["intervention_texts"]["I5"][aid][r]["pair_checks"], item["pair_checks"])

    def test_27_live_entry_blocked_without_execute_and_counts_np1_spend(self):
        import os
        from cocoon.mimo import MiMoTransport
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(MiMoTransport, "complete", side_effect=AssertionError("no_call")):
            os.environ.pop("MIMO_API_KEY", None)
            r = er.run_live_experiment({"environments": ["D"], "arms": []})
        self.assertEqual(r["status"], "blocked")
        self.assertEqual(r["actual_model_calls"], 0)
        self.assertIn("execute_required", r["blockers"])
        # 下一阶段已结算金额只按账本中 np1_ 开头的 settle 记录重算；剩余上限 = ¥10 − 已结算
        rows = [json.loads(line) for line in LEDGER.read_text(encoding="utf-8").splitlines() if line.strip()]
        expected = round(sum(float(x["charged_cny"]) for x in rows if x.get("type") == "settle"
                             and x["request_id"].startswith("np1_")), 8)
        self.assertEqual(er.next_phase_spent_cny(), expected)
        self.assertEqual(r["next_phase_spent_cny"], expected)
        self.assertAlmostEqual(r["cap_this_run_cny"], er.NEXT_PHASE_CAP_CNY - expected, places=8)
        with self.assertRaisesRegex(ValueError, "run_id_prefix_required"):
            er.run_experiment({"environments": ["D"], "arms": []}, transport=FakeTransport(), settings=SETTINGS,
                              runs_root=self.tmp, run_id="bad_prefix", materials=self.m)

    def test_24_design_validation(self):
        # 步骤46 起线 B 已实现（详见 tests/test_line_b_interaction.py）；未知实验线仍被拒绝
        with self.assertRaisesRegex(ValueError, "line_invalid"):
            er.validate_design({"line": "C_unknown"})
        self.assertEqual(er.validate_design({"line": "B_interaction"})["interaction_mode"], "scheduled_single")
        with self.assertRaises(ValueError):
            er.validate_design({"n_agents": 6})
        with self.assertRaisesRegex(ValueError, "prompt_version"):
            er.validate_design({"prompt_version": "made_up"})
        plan = er.planned_calls({})
        self.assertEqual(plan["total"], 8 + 256 + 32 + 96 + 192 + 48 + 48 + 8 + 16)


class PortablePathAndConfigTests(unittest.TestCase):
    """步骤45：仓库内路径写相对路径；独立配置文件可加载且不改变默认设计。"""

    def test_portable_path_inside_and_outside_repo(self):
        inside = er.ROOT / er.RUNS_RELATIVE / "np1_example"
        self.assertEqual(er.portable_path(inside), f"{er.RUNS_RELATIVE}/np1_example")
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "np1_example"
            self.assertEqual(er.portable_path(outside), outside.as_posix())

    def test_load_design_config(self):
        d = er.load_design_config()
        self.assertEqual(d["prompt_version"], "neutral_v1")
        self.assertEqual(d["environments"], ["A", "B", "C", "D"])
        self.assertEqual(d["arms"], ["I0", "I1", "I2", "I3", "I4", "I5"])
        self.assertEqual(d["memory_limit"], er.MEMORY_LIMIT)
        self.assertEqual(er.planned_calls(d)["total"], 704)
        self.assertEqual(er.DEFAULT_DESIGN["prompt_version"], "legacy_v1")   # 默认设计不变（向后兼容）
        raw = json.loads((er.ROOT / er.DESIGN_CONFIG_RELATIVE).read_text(encoding="utf-8"))
        self.assertIs(raw["formal_eligible"], False)
        self.assertEqual(raw["review_status"], "unreviewed")
        # 历史设计配置保持原样；路线3的新软上限只由运行器和预注册配置承载
        self.assertEqual(raw["budget_soft_cap_cny"], 10.0)
        self.assertEqual(er.NEXT_PHASE_CAP_CNY, 25.00)

    def test_load_design_config_rejects_unknown_or_formal(self):
        raw = json.loads((er.ROOT / er.DESIGN_CONFIG_RELATIVE).read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps(dict(raw, surprise_key=1)), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "config_unknown_keys"):
                er.load_design_config(bad)
            bad.write_text(json.dumps(dict(raw, formal_eligible=True)), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "config_formal_eligible_must_be_false"):
                er.load_design_config(bad)


class TurnFeedbackTests(unittest.TestCase):
    def test_forbidden_terms_are_named_in_feedback(self):
        reply = "我还是倾向乙方案，不过这轮看到的准点率说法没有出处，我拿不准真假，想再看看核查来源。"
        raw = json.dumps({"reply": reply, "memory_note": "准点率说法没有出处"}, ensure_ascii=False)
        value, error, diag = er._turn_validator()(raw)
        self.assertIsNone(value)
        self.assertEqual(error, "experiment_runner:turn_measurement_or_private_text")
        self.assertEqual(diag, {"field": "reply", "terms": ["真假"]})
        feedback = er._feedback(error, diag)
        self.assertIn("真假", feedback["instruction"])
        self.assertIn("回应正文", feedback["instruction"])
        ok = json.dumps({"reply": reply.replace("真假", "是不是真的"), "memory_note": "准点率说法没有出处"},
                        ensure_ascii=False)
        self.assertIsNone(er._turn_validator()(ok)[1])


if __name__ == "__main__":
    unittest.main()
