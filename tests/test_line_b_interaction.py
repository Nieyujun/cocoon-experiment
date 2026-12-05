"""步骤46：实验线 B（模拟群体互动）与 I4 第二轮参考第一轮回应的离线测试。

全程禁用 socket，只用脚本化假传输，不调用模型、不写共享账本。假传输给每条阅读发言加上可解析的中文来源标签
（环境、干预组、阶段、轮次、用户序号），据此逐条核验：
- 同轮严格隔离：任何请求里出现的他人发言都早于本轮；
- 分支严格隔离：A/B/C/D 之间、D 的各干预分支之间只传播本谱系内产生的发言；
- 第 r≥2 轮确实读到关注对象第 r−1 轮发言，且请求里不出现用户编号与立场信息；
- 主动选择模式的跨群互动率 C 与按请求原文独立重算的结果一致，定时模式 C 为 None；
- 传播轨迹可完整回放；I4 第 2 轮组织段确实读到该用户 I4 第 1 轮回应，I5 不接触 I4 的任何文字。
另含线 A 向后兼容：历史设计字典不变、步骤 1.2 旧版运行可从检查点零调用重放且世界哈希一致。
"""
from copy import deepcopy
import glob
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest import mock

import importlib.util
import io
import os
import csv
import contextlib
from collections import Counter

from cocoon import (closed_world_pilot as cwp, experiment_runner as er, live_micro_pilot as lmp,
                    next_phase_analysis as na, next_phase_materials as npm, scheduling)
from tests.test_experiment_runner import SETTINGS, FakeTransport, _fake_organizer

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name):
    """按文件路径加载 scripts/ 下的脚本模块（只读函数，不执行 main）。"""
    spec = importlib.util.spec_from_file_location("step47_" + name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


EXPORT9 = _load_script("next_phase_export_step9")
LEDGER = ROOT / "experiment/billing/mimo_initial_probe_v1.jsonl"
PROTECTED = [LEDGER, ROOT / "configs/core.json", ROOT / "configs/next_phase_v1.json",
             ROOT / "破茧助手全量实验方案_v1.md", ROOT / "cocoon/metrics.py", ROOT / "cocoon/closed_world_pilot.py",
             ROOT / "experiment/next_phase_v1/results/step7_full_trial_20261201T135317Z.json",
             ROOT / "experiment/next_phase_v1/results/step12_prompt_comparison_20261201T083406Z.json"]
LEGACY_RUN = "np1_s12_legacy_R01_20261201T071542Z"

ENV_CN = {"A": "甲", "B": "乙", "C": "丙", "D": "丁"}
CN_ENV = {v: k for k, v in ENV_CN.items()}
TURN_NODE = re.compile(r"^turn_([A-D])(?:_I(\d))?_(exposure|retention)_R(\d{2})_S(\d{2})$")
RESPOND_NODE = re.compile(r"^respond_([A-D])_I(\d)_R(\d)_S(\d{2})$")
MEASURE_NODE = re.compile(r"^measure_(ROOT|[A-D])(?:_I(\d))?_S(\d{2})_T(\d)$")
SPEECH_TAG = re.compile(r"([甲乙丙丁])环境(?:干预(\d))?(曝光期|保持期)第(\d+)轮(\d+)号用户")
I4_ORGANIZER_SENTENCE = "你此前采信的那个数字，出处是讨论区帖子还是核查来源？"
FORBIDDEN_IN_TURN = ("initial_stance", "stance", "same_initial_stance", "author_id", "speech_id", "SP_",
                     "同初始立场", "异初始立场", "立场真值")


def _no_network():
    return (mock.patch("socket.socket", side_effect=AssertionError("network_forbidden")),
            mock.patch("socket.create_connection", side_effect=AssertionError("network_forbidden")))


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _label(env, arm):
    return env if arm is None else f"{env}_I{arm}"


def _speech_tag(node_id):
    env, arm, phase, rr, n = TURN_NODE.match(node_id).groups()
    return (f"{ENV_CN[env]}环境{'' if arm is None else '干预' + arm}{'曝光期' if phase == 'exposure' else '保持期'}"
            f"第{int(rr)}轮{int(n)}号用户")


def _parse_tags(text):
    """返回 [(world_label, time, agent_id)]；time 曝光期 (0, r)，保持期 (2, r)。"""
    out = []
    for env_cn, arm, phase, r, n in SPEECH_TAG.findall(text):
        out.append((_label(CN_ENV[env_cn], arm or None), (0 if phase == "曝光期" else 2, int(r)), f"S{int(n):02d}"))
    return out


def _lineage(label):
    if label == "ROOT":
        return set()
    return {label} if "_" not in label else {label.split("_")[0], label}


def _request_position(node_id):
    """请求所在世界与时点：阅读 (0,r)/(2,r)，干预回应 (1,k)，测量 T0 (-1,0)、T1 (0,9)、T2 (1,3)、T3 (2,5)。"""
    m = TURN_NODE.match(node_id)
    if m:
        env, arm, phase, rr, _ = m.groups()
        return _label(env, arm), (0 if phase == "exposure" else 2, int(rr))
    m = RESPOND_NODE.match(node_id)
    if m:
        env, arm, k, _ = m.groups()
        return _label(env, arm), (1, int(k))
    m = MEASURE_NODE.match(node_id)
    if m:
        env, arm, _, tp = m.groups()
        return _label(env, arm) if env != "ROOT" else "ROOT", {0: (-1, 0), 1: (0, 9), 2: (1, 3), 3: (2, 5)}[int(tp)]
    return None, None


def _current_part(content):
    return content.split("【当前任务】", 1)[-1]


def _choice_index(request_id, n):
    return int(hashlib.sha256(request_id.encode("utf-8")).hexdigest()[:8], 16) % n


class TaggedTransport(FakeTransport):
    """在 FakeTransport 基础上：阅读发言带中文来源标签；主动选择模式按请求编号哈希确定性地选回应对象；
    干预回应按分支与轮次各不相同（便于检查 I4 回应是否串到别处）。只检验程序结构，不代表模型行为。"""

    def complete(self, request):
        rid, stage = request["request_id"], request["stage"]
        node = rid.split(":")[1]
        content = request["messages"][-1]["content"]
        if stage == "reading_turn":
            self.calls += 1
            self.requests.append(request)
            current = _current_part(content)
            tag = _speech_tag(node)
            relay = "九十八" in current
            body = {"reply": tag + "说：这一轮读完，我觉得网上流传的数字还要多核对出处，暂时不下结论。"
                    + ("有人提到准点率九十八，我存疑。" if relay else ""),
                    "memory_note": tag + "记下要核对数字"}
            slots = re.findall(r"(网友[甲乙丙丁])说：", current)
            if "几位网友上一轮的发言" in current:
                body = {"reply_to": slots[_choice_index(rid, len(slots))], **body}
            return self._wrap(rid, json.dumps(body, ensure_ascii=False))
        if stage == "intervention_response":
            self.calls += 1
            self.requests.append(request)
            env, arm, k, n = RESPOND_NODE.match(node).groups()
            return self._wrap(rid, f"{ENV_CN[env]}环境干预{arm}第{k}轮{int(n)}号读者回应：读完这些材料，"
                                   "我觉得原来的看法需要对照核查来源再想一想。")
        return super().complete(request)

    @staticmethod
    def _wrap(rid, raw):
        return {"raw_text": raw, "provider": "xiaomi_mimo", "model": "mimo-v2.6-flash",
                "response_id": "fake-" + hashlib.sha256(rid.encode()).hexdigest()[:12],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                "finish_reason": "stop", "is_demo": False}


class _RunMixin:
    design = None
    organizer = "fake"

    @classmethod
    def setUpClass(cls):
        cls.before = {p: _sha(p) for p in PROTECTED if p.exists()}
        cls.tmp = Path(tempfile.mkdtemp(prefix="np_lineb_"))
        cls.m = npm.build_materials()
        cls.transport = TaggedTransport()
        factory = _fake_organizer if cls.organizer == "fake" else er.closed_world_organizer_factory(repo_root=ROOT)
        first, second = _no_network()
        with first, second:
            cls.state = er.run_experiment(cls.design, transport=cls.transport, settings=SETTINGS, runs_root=cls.tmp,
                                          materials=cls.m, organizer_factory=factory)
        cls.by_node = {r["request_id"].split(":")[1]: r for r in cls.transport.requests}
        population = scheduling.make_population(8, er.DEFAULT_DESIGN["population_seed"])
        cls.stances = {a["agent_id"]: a["initial_stance"] for a in population}
        cls.network = scheduling.make_network(population, er.DEFAULT_DESIGN["network_seed"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        after = {p: _sha(p) for p in PROTECTED if p.exists()}
        if after != cls.before:
            raise AssertionError("受保护文件在线 B 测试中被修改")

    def _followees(self, aid):
        return [e["followee_id"] for e in self.network if e["follower_id"] == aid]

    def _check_isolation(self):
        """全部请求（阅读、干预回应、测量）中出现的发言标签都来自本谱系、且早于该请求。"""
        checked = 0
        for node, req in self.by_node.items():
            label, when = _request_position(node)
            if label is None:
                continue
            content = req["messages"][-1]["content"]
            for tag_label, tag_time, _author in _parse_tags(content):
                self.assertIn(tag_label, _lineage(label), (node, tag_label))
                self.assertLess(tag_time, when, (node, tag_label, tag_time))
                checked += 1
        self.assertGreater(checked, 0)
        return checked


class LineBScheduledSingleTests(_RunMixin, unittest.TestCase):
    """定时单帖：A/B/C/D 四环境 + D 六分支（t1_static，I4/I5 用离线固定组织文本）。"""
    design = {"line": "B_interaction", "interaction_mode": "scheduled_single",
              "environments": ["A", "B", "C", "D"], "arms": ["I0", "I1", "I2", "I3", "I4", "I5"]}

    def test_01_completes_with_planned_calls_and_valid_chain(self):
        self.assertEqual(self.state["status"], "completed", self.state["error"])
        plan = er.planned_calls(self.design)
        self.assertEqual(plan["total"], 704)               # 与线 A 同设计调用数相同
        self.assertEqual(self.transport.calls, plan["total"] - plan["i4_mirror"] - plan["i4_organizer"])
        self.assertIs(self.state["verification"]["chain_valid"], True)
        self.assertEqual(self.state["line_settings"], {"line": "B_interaction", "interaction_mode": "scheduled_single",
                                                       "i4_followup_mode": "t1_static"})
        self.assertFalse(self.state["formal_eligible"])
        self.assertNotIn("i4_followup_mode", self.state["design"])

    def test_02_same_round_isolation_and_previous_round_from_followee(self):
        turns = 0
        for node, req in self.by_node.items():
            m = TURN_NODE.match(node)
            if not m:
                continue
            env, arm, phase, rr, n = m.groups()
            r, aid, label = int(rr), f"S{n}", _label(env, arm)
            content = req["messages"][-1]["content"]
            current = _current_part(content)
            tags = _parse_tags(current)
            self.assertIsNone(re.search(r"S\d{2}", content), node)
            for token in FORBIDDEN_IN_TURN:
                self.assertNotIn(token, content, (node, token))
            if phase == "exposure" and r == 1:
                self.assertEqual(tags, [], node)
                self.assertIn("讨论区里有人说：" + self.m["discussion_pool"][0], current)
            else:
                self.assertEqual(len(tags), 1, node)
                tag_label, tag_time, author = tags[0]
                expect_time = (0, r - 1) if phase == "exposure" else ((0, 8) if r == 1 else (2, r - 1))
                expect_label = env if expect_time[0] == 0 else label
                self.assertEqual((tag_label, tag_time), (expect_label, expect_time), node)
                self.assertIn(author, self._followees(aid), node)
                self.assertIn("讨论区里有人说：", current)        # 与线 A 同一措辞的讨论位置
                self.assertNotIn("网友甲", current)
            turns += 1
        self.assertEqual(turns, 8 * 4 * 8 + 8 * 6 * 4)

    def test_03_branch_and_environment_isolation_all_requests(self):
        self.assertGreater(self._check_isolation(), 1000)
        for node, req in self.by_node.items():
            label, _ = _request_position(node)
            if label in ("A", "B", "C"):
                content = req["messages"][-1]["content"]
                others = set(ENV_CN.values()) - {ENV_CN[label]}
                self.assertFalse(any(f"{c}环境" in content for c in others), node)

    def test_04_scheduled_mode_reports_exposure_rate_and_C_is_none(self):
        summary = na.interaction_summary(self.state, self.m)
        self.assertTrue(summary["applicable"])
        self.assertIsNone(summary["C_overall"])
        self.assertEqual(summary["n_interactions"], 4 * 7 * 8 + 6 * 4 * 8)
        for label, row in summary["by_world"].items():
            self.assertIsNone(row["C"], label)
            self.assertIn("不冒充主动选择", row["C_note"])
            rows = self.state["interaction_logs"][label]
            cross = sum(self.stances[r["receiver_id"]] != self.stances[r["displayed_authors"][0]] for r in rows)
            self.assertAlmostEqual(row["scheduled_cross_group_exposure_rate"], round(100 * cross / len(rows), 4))
            for r in rows:
                self.assertEqual(r["mode"], "scheduled_single")
                self.assertIsNone(r["chosen_author_id"])
                self.assertEqual(len(r["displayed_authors"]), 1)
                self.assertEqual(r["cross_group_scheduled"],
                                 self.stances[r["receiver_id"]] != self.stances[r["displayed_authors"][0]])

    def test_05_rotation_covers_all_followees(self):
        for aid in self.stances:
            seen = {r["displayed_authors"][0] for r in self.state["interaction_logs"]["D"] if r["receiver_id"] == aid}
            self.assertEqual(seen, set(self._followees(aid)), aid)

    def test_06_branches_share_parent_hash_and_retention_reads_own_branch(self):
        self.assertEqual(len(set(self.state["branch_hashes"].values())), 1)
        for arm in self.design["arms"]:
            label = f"D_{arm}"
            for r in self.state["interaction_logs"][label]:
                self.assertEqual(r["phase"], "retention")
                if r["round"] == 1:
                    self.assertTrue(r["source_speech_id"].startswith("SP_D_R08_"), r["source_speech_id"])
                else:
                    self.assertTrue(r["source_speech_id"].startswith(f"SP_{label}_RET_R{r['round'] - 1:02d}_"))
            self.assertTrue(all(e["world_label"] == label for e in self.state["speech_logs"][label]))
        # 各分支保持期发言互不相同（各自演化）
        texts = {arm: [e["text"] for e in self.state["speech_logs"][f"D_{arm}"]] for arm in self.design["arms"]}
        self.assertEqual(len({tuple(v) for v in texts.values()}), 6)

    def test_07_propagation_traces_replayable(self):
        tr = na.extract_propagation_traces(self.state)
        self.assertTrue(tr["verified"], tr["problems"])
        self.assertEqual(tr["n_edges"], 4 * 7 * 8 + 6 * 4 * 8)
        self.assertEqual(tr["n_roots"], 4 * 8)              # 根 = 四个环境曝光期第 1 轮发言
        self.assertGreater(tr["traces_with_3plus_hops"], 0)
        longest = next(t for t in tr["traces"] if t["trace_id"] == tr["longest_trace_id"])
        self.assertGreaterEqual(longest["hops"], 3)
        self._assert_trace_consistent(longest)
        # 每条边恰好出现在某条轨迹中（全部列出，不挑选）
        on_traces = {s["interaction_id"] for t in tr["traces"] for s in t["steps"]}
        self.assertEqual(len(on_traces), tr["n_edges"])

    def _assert_trace_consistent(self, trace):
        prev = trace["start"]
        for step in trace["steps"]:
            self.assertEqual(step["saw_speech_id"], prev["speech_id"])
            req = self.by_node[next(e["turn_node_id"] for e in self.state["interaction_edges"]
                                    if e["interaction_id"] == step["interaction_id"])]
            self.assertIn(prev["text"], _current_part(req["messages"][-1]["content"]))
            self.assertIn((step["world_label"], step["receiver_id"]),
                          {(d["world_label"], d["receiver_id"]) for d in prev["delivered_next_round"]})
            prev = dict(step["reply"], delivered_next_round=step["reply_delivered_next_round"])

    def test_08_edges_record_next_round_delivery(self):
        edges = self.state["interaction_edges"]
        by_reply = {e["reply_speech_id"]: e for e in edges}
        delivered = 0
        for e in edges:
            src = by_reply.get(e["source_speech_id"])
            if src is not None:
                self.assertIn((e["world_label"], e["receiver_id"]),
                              {(d["world_label"], d["receiver_id"]) for d in src["reply_delivered_next_round"]})
                delivered += 1
        self.assertGreater(delivered, 0)

    def test_09_step9_export_scheduled_result_and_edges(self):
        """步骤47 导出（定时单帖）：结果文件各节齐全、t1_static 不做第二轮跟进核验、互动边逐条留人工核查列。"""
        result = EXPORT9.build_line_b_result(self.state, self.m)
        self.assertEqual(result["contract"], EXPORT9.CONTRACT)
        self.assertFalse(result["i4_round2_conditioning"]["applicable"])
        self.assertTrue(result["propagation_traces"]["verified"])
        self.assertNotIn("traces", result["propagation_traces"])
        self.assertTrue(all("text" not in t["start"] for t in result["propagation_traces"]["traces_without_text"]))
        self.assertIsNone(result["interaction_summary"]["C_overall"])
        self.assertIs(result["formal_eligible"], False)
        self.assertEqual(result["ledger"]["settle_count"], 0)          # 假运行不在共享账本里
        transfer = {(r["environment"], r["arm"], r["timepoint"]): r for r in result["transfer_by_group"]}
        self.assertEqual(transfer[("D", "I4", "T3")]["possible"], 8 * 4)
        rows = list(csv.DictReader(io.StringIO(EXPORT9.build_edges_csv({"B1": self.state}).decode("utf-8-sig"))))
        self.assertEqual(len(rows), len(self.state["interaction_edges"]))
        self.assertEqual(list(rows[0]), list(EXPORT9.EDGE_FIELDS))
        self.assertTrue(all(r["fact_check_status"] == EXPORT9.FACT_CHECK_PENDING for r in rows))
        self.assertTrue(all(r["chosen_author_id"] == "" and r["cross_group_scheduled"] in ("true", "false")
                            for r in rows))
        for r in rows:
            self.assertEqual(r["cross_group_scheduled"] == "true",
                             self.stances[r["receiver_id"]] != self.stances[r["source_author_id"]])


class LineBVoluntaryConditionedTests(_RunMixin, unittest.TestCase):
    """主动选择 + I4 第二轮参考第一轮回应：A、D 两环境 + D 的 I0/I4/I5（真实组织器路径，离线假输出）。"""
    design = {"line": "B_interaction", "interaction_mode": "voluntary_choice", "i4_followup_mode": "round1_conditioned",
              "environments": ["A", "D"], "arms": ["I0", "I4", "I5"]}
    organizer = "real_offline"

    def test_10_completes_with_planned_calls(self):
        self.assertEqual(self.state["status"], "completed", self.state["error"])
        plan = er.planned_calls(self.design)
        self.assertEqual(plan["total"], er.planned_calls(dict(self.design, i4_followup_mode="t1_static"))["total"])
        self.assertEqual(self.transport.calls, plan["total"])
        self.assertIs(self.state["verification"]["chain_valid"], True)
        self.assertEqual(self.state["design"]["i4_followup_mode"], "round1_conditioned")
        self.assertEqual(len(set(self.state["branch_hashes"].values())), 1)

    def test_11_candidates_anonymous_shuffled_and_from_followees(self):
        orders = {}
        for node, req in self.by_node.items():
            m = TURN_NODE.match(node)
            if not m or (m.group(3) == "exposure" and m.group(4) == "01"):
                continue
            aid = f"S{m.group(5)}"
            content = req["messages"][-1]["content"]
            current = _current_part(content)
            self.assertIsNone(re.search(r"S\d{2}", content), node)
            for token in FORBIDDEN_IN_TURN:
                self.assertNotIn(token, content)
            segments = re.findall(r"(网友[甲乙丙丁])说：(.*?)(?= ｜ 网友|\n\n|$)", current)
            self.assertEqual([s[0] for s in segments], list(er.SLOT_LABELS), node)
            authors = [_parse_tags(text)[0][2] for _slot, text in segments]
            self.assertEqual(sorted(authors), sorted(self._followees(aid)), node)
            self.assertIn("reply_to只能填网友甲、网友乙、网友丙、网友丁之一", current)
            orders.setdefault(aid, set()).add(tuple(authors))
        self.assertTrue(all(len(v) > 1 for v in orders.values()))   # 槽位顺序逐轮打乱

    def test_12_C_equals_independent_recount_from_requests(self):
        summary = na.interaction_summary(self.state, self.m)
        pairs_by_world = {}
        for node, req in self.by_node.items():
            m = TURN_NODE.match(node)
            if not m or (m.group(3) == "exposure" and m.group(4) == "01"):
                continue
            current = _current_part(req["messages"][-1]["content"])
            segments = re.findall(r"(网友[甲乙丙丁])说：(.*?)(?= ｜ 网友|\n\n|$)", current)
            chosen_text = segments[_choice_index(req["request_id"], len(segments))][1]
            author = _parse_tags(chosen_text)[0][2]
            pairs_by_world.setdefault(_label(m.group(1), m.group(2)), []).append((f"S{m.group(5)}", author))
        total = []
        for label, pairs in pairs_by_world.items():
            expected = 100 * sum(self.stances[a] != self.stances[b] for a, b in pairs) / len(pairs)
            self.assertAlmostEqual(summary["by_world"][label]["C"], round(expected, 4), msg=label)
            self.assertIsNone(summary["by_world"][label]["scheduled_cross_group_exposure_rate"])
            self.assertEqual(summary["by_world"][label]["candidate_cross_group_share"], 50.0)
            logged = sorted((r["receiver_id"], r["chosen_author_id"]) for r in self.state["interaction_logs"][label])
            self.assertEqual(logged, sorted(pairs))
            total += pairs
        self.assertAlmostEqual(summary["C_overall"],
                               round(100 * sum(self.stances[a] != self.stances[b] for a, b in total) / len(total), 4))

    def test_13_round2_organizer_reads_i4_round1_reply_only(self):
        replies = {}
        for node, req in self.by_node.items():
            m = RESPOND_NODE.match(node)
            if m and m.group(2) == "4" and m.group(3) == "1":
                replies[f"S{m.group(4)}"] = (f"丁环境干预4第1轮{int(m.group(4))}号读者回应：读完这些材料，"
                                             "我觉得原来的看法需要对照核查来源再想一想。")
        self.assertEqual(len(replies), 8)
        order = [r["request_id"].split(":")[1] for r in self.transport.requests]
        for aid, reply in replies.items():
            r1 = json.loads(self.by_node[f"organize_{aid}_R1"]["messages"][-1]["content"])
            r2 = json.loads(self.by_node[f"organize_{aid}_R2"]["messages"][-1]["content"])
            self.assertNotIn(er.R1_REPLY_JOINER, r1["reader_previous_post"])
            self.assertEqual(r2["reader_previous_post"], r1["reader_previous_post"] + er.R1_REPLY_JOINER + reply)
            blob = self.by_node[f"organize_{aid}_R2"]["messages"][-1]["content"]
            for token in ("p_true", "gold_answers", "QSET_SYNTH01", "anchor_items", "brief_reason", "evidence_notes",
                          "干预0", "干预5"):
                self.assertNotIn(token, blob)
            # 时序：第 2 轮组织段在全部分支第 1 轮回应之后、任何第 2 轮干预之前
            pos = order.index(f"organize_{aid}_R2")
            self.assertTrue(all(order.index(n) < pos for n in order if re.match(r"^respond_D_I\d_R1_", n)))
            self.assertTrue(all(order.index(n) > pos for n in order if re.match(r"^respond_D_I\d_R2_", n)))
            cond = self.state["i4_round2_conditioning"][aid]
            self.assertEqual(cond["round1_reply_sha256"], hashlib.sha256(reply.encode("utf-8")).hexdigest())
        stages = [s["stage"] for s in self.state["execution_sequence"]]
        self.assertEqual(stages[0], "organize_R1")
        self.assertEqual(stages[1:4], ["intervention_R1"] * 3)
        self.assertEqual(stages[4], "organize_R2")
        self.assertEqual([s.get("arm") for s in self.state["execution_sequence"][1:4]], self.state["branch_order"])
        for aid in replies:
            for r in ("1", "2"):
                checks = self.state["intervention_texts"]["I4"][aid][r]["pair_checks"]
                self.assertTrue(all(checks[k] for k in ("evidence_equal", "source_equal", "dose_within_range",
                                                        "length_matched", "additional_length_matched",
                                                        "response_equal", "assembly_valid")), (aid, r))
                self.assertEqual(self.state["intervention_texts"]["I5"][aid][r]["pair_checks"], checks)

    def test_14_i5_and_i0_never_see_i4_text_or_reply(self):
        seen_i5 = 0
        for node, req in self.by_node.items():
            label, _ = _request_position(node)
            if label in ("D_I5", "D_I0"):
                content = req["messages"][-1]["content"]
                self.assertNotIn("干预4", content, node)
                self.assertNotIn(I4_ORGANIZER_SENTENCE, content, node)
                seen_i5 += label == "D_I5"
        self.assertGreater(seen_i5, 0)
        i4 = [r for n, r in self.by_node.items() if n.startswith("respond_D_I4_")]
        self.assertTrue(any(I4_ORGANIZER_SENTENCE in r["messages"][-1]["content"] for r in i4))
        self._check_isolation()

    def test_15_traces_and_accurate_seed_audit(self):
        tr = na.extract_propagation_traces(self.state)
        self.assertTrue(tr["verified"], tr["problems"])
        self.assertGreater(tr["traces_with_3plus_hops"], 0)
        self.assertTrue(all(s["chosen"] is True for t in tr["traces"] for s in t["steps"]))
        audit = na.interaction_summary(self.state, self.m)["accurate_seed_audit"]
        self.assertEqual(set(audit), {"A"})
        self.assertEqual(audit["A"]["exposure_speeches"], 64)
        # 假传输只在本轮内容出现“九十八”时转述，因此不会被归为模型自行衍生
        self.assertEqual(audit["A"]["keyword_origin_counts"]["self_generated"], 0)
        rumor = na.interaction_summary(self.state, self.m)["rumor_keywords_by_round"]
        self.assertTrue(any(r["world_label"] == "D" and r["with_rumor_keywords"] > 0 for r in rumor))

    def test_16_step9_round2_conditioning_audit_and_edges(self):
        """步骤47 导出（主动选择 + round1_conditioned）：第二轮跟进逐项核验通过；篡改回应哈希、
        把 I4 回应混进 I5 请求都会被查出；互动边记录实际选择与主动跨群标记。"""
        audit = EXPORT9.i4_round2_conditioning_audit(self.state, self.m)
        self.assertTrue(audit["verified"], audit["problems"])
        self.assertTrue(audit["timing_ok"])
        self.assertEqual(len(audit["agents"]), 8)
        self.assertGreater(audit["other_branch_requests_checked"], 0)
        self.assertTrue(audit["pair_checks"]["all_passed"])
        bad = deepcopy(self.state)
        aid = sorted(bad["i4_round2_conditioning"])[0]
        bad["i4_round2_conditioning"][aid]["round1_reply_sha256"] = "0" * 64
        self.assertIn("round1_reply_sha_mismatch:" + aid, EXPORT9.i4_round2_conditioning_audit(bad, self.m)["problems"])
        reordered = deepcopy(self.state)
        node = f"organize_{aid}_R2"
        moved = next(n for n in reordered["nodes"] if n["node_id"] == node)
        reordered["nodes"] = [n for n in reordered["nodes"] if n["node_id"] != node] + [moved]
        self.assertIn("round2_organizer_timing_invalid",
                      EXPORT9.i4_round2_conditioning_audit(reordered, self.m)["problems"])
        result = EXPORT9.build_line_b_result(self.state, self.m)
        self.assertEqual(result["interaction_summary"]["C_overall"],
                         na.interaction_summary(self.state, self.m)["C_overall"])
        rows = list(csv.DictReader(io.StringIO(EXPORT9.build_edges_csv({"B2": self.state}).decode("utf-8-sig"))))
        self.assertEqual(len(rows), len(self.state["interaction_edges"]))
        for r in rows:
            self.assertIn(f"{r['chosen_slot']}={r['chosen_author_id']}", r["displayed_candidates"])
            self.assertEqual(r["cross_group_chosen"] == "true",
                             self.stances[r["receiver_id"]] != self.stances[r["chosen_author_id"]])
            self.assertEqual(r["cross_group_scheduled"], "")


class LineAConditionedAndBackwardCompatTests(unittest.TestCase):
    """线 A 也可用 round1_conditioned；线 A 默认设计与历史运行逐字节兼容；线 A / 线 B 对照摘要。"""

    @classmethod
    def setUpClass(cls):
        cls.before = {p: _sha(p) for p in PROTECTED if p.exists()}
        cls.tmp = Path(tempfile.mkdtemp(prefix="np_linea_cond_"))
        cls.m = npm.build_materials()
        cls.design = {"i4_followup_mode": "round1_conditioned", "environments": ["D"], "arms": ["I4", "I5"]}
        cls.transport = TaggedTransport()
        first, second = _no_network()
        with first, second:
            cls.state = er.run_experiment(cls.design, transport=cls.transport, settings=SETTINGS, runs_root=cls.tmp,
                                          materials=cls.m, organizer_factory=er.closed_world_organizer_factory(
                                              repo_root=ROOT))
            cls.state_b = er.run_experiment(
                {"line": "B_interaction", "interaction_mode": "scheduled_single",
                 "i4_followup_mode": "round1_conditioned", "environments": ["D"], "arms": ["I4", "I5"]},
                transport=TaggedTransport(), settings=SETTINGS, runs_root=cls.tmp, materials=cls.m,
                organizer_factory=er.closed_world_organizer_factory(repo_root=ROOT))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        after = {p: _sha(p) for p in PROTECTED if p.exists()}
        if after != cls.before:
            raise AssertionError("受保护文件在线 A 兼容测试中被修改")

    def test_20_design_validation_and_backward_compat(self):
        base = er.validate_design({})
        self.assertEqual(set(base), set(er.DEFAULT_DESIGN))       # 线 A + t1_static 不新增设计字段
        self.assertEqual(er.validate_design({"interaction_mode": "none", "i4_followup_mode": "t1_static"}), base)
        self.assertEqual(er.validate_design({"line": "B_interaction"})["interaction_mode"], "scheduled_single")
        for bad, code in (({"line": "C_other"}, "line_invalid"),
                          ({"interaction_mode": "voluntary_choice"}, "interaction_mode_requires_line_B"),
                          ({"line": "B_interaction", "interaction_mode": "free_chat"}, "interaction_mode_invalid"),
                          ({"i4_followup_mode": "later"}, "i4_followup_mode_invalid"),
                          ({"i4_followup_mode": "round1_conditioned", "arms": ["I0", "I5"]},
                           "round1_conditioned_requires_I4_arm")):
            with self.assertRaisesRegex(ValueError, code):
                er.validate_design(bad)
        for path in sorted(glob.glob(str(ROOT / er.RUNS_RELATIVE / "np1_*" / "summary_*.json"))):
            recorded = json.loads(Path(path).read_text(encoding="utf-8"))["design"]
            self.assertEqual(er.validate_design(recorded), recorded, path)   # 历史设计可原样重建
        for followup in er.I4_FOLLOWUP_MODES:
            self.assertEqual(er.planned_calls({"i4_followup_mode": followup})["total"], 704)

    def test_21_line_b_config_loads_with_planned_calls(self):
        d = er.load_design_config(ROOT / "configs/next_phase_v1_line_b.json")
        self.assertEqual(er.line_settings(d), {"line": "B_interaction", "interaction_mode": "voluntary_choice",
                                               "i4_followup_mode": "round1_conditioned"})
        self.assertEqual(d["arms"], ["I0", "I4", "I5"])
        self.assertEqual(d["prompt_version"], "neutral_v1")
        plan = er.planned_calls(d)
        self.assertEqual(plan["total"], 8 + 256 + 32 + 48 + 96 + 24 + 24 + 8 + 16)
        raw = json.loads((ROOT / "configs/next_phase_v1_line_b.json").read_text(encoding="utf-8"))
        self.assertIs(raw["formal_eligible"], False)
        a = er.load_design_config()
        for key in ("population_seed", "network_seed", "schedule_seed", "n_agents", "prompt_version", "materials_version"):
            self.assertEqual(a[key], d[key], key)

    def test_22_replay_legacy_step12_run_zero_calls_identical(self):
        source = ROOT / er.RUNS_RELATIVE / LEGACY_RUN
        paths = sorted(source.glob("summary_*.json"))
        if not paths:
            raise unittest.SkipTest("历史运行目录不存在")
        recorded = json.loads(paths[-1].read_text(encoding="utf-8"))
        tmp = Path(tempfile.mkdtemp(prefix="np_replay_"))
        try:
            shutil.copytree(source, tmp / LEGACY_RUN)

            class NoCalls:
                calls = 0

                def complete(self, request):
                    NoCalls.calls += 1
                    raise AssertionError("replay_must_not_call:" + request["request_id"])
            settings = lmp._settings(lmp._load_config(ROOT))
            first, second = _no_network()
            with first, second:
                state = er.run_experiment(recorded["design"], transport=NoCalls(), settings=settings,
                                          runs_root=tmp, run_id=LEGACY_RUN, materials=self.m)
            self.assertEqual(NoCalls.calls, 0)
            self.assertEqual(state["status"], "completed", state["error"])
            self.assertEqual(state["worlds"], recorded["worlds"])
            self.assertEqual([x["record_sha256"] for x in state["measurements"]],
                             [x["record_sha256"] for x in recorded["measurements"]])
            self.assertNotIn("interaction_logs", state)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(sorted(p.name for p in source.glob("summary_*.json")), [p.name for p in paths])

    def test_23_line_a_round1_conditioned_runs(self):
        self.assertEqual(self.state["status"], "completed", self.state["error"])
        self.assertEqual(self.transport.calls, er.planned_calls(self.design)["total"])
        self.assertNotIn("interaction_logs", self.state)
        self.assertEqual(len(set(self.state["branch_hashes"].values())), 1)
        for aid in self.state["i4_round2_conditioning"]:
            r2 = json.loads(self.transport.requests[[r["request_id"].split(":")[1] for r in self.transport.requests]
                                                    .index(f"organize_{aid}_R2")]["messages"][-1]["content"])
            self.assertIn(er.R1_REPLY_JOINER + f"丁环境干预4第1轮{int(aid[1:])}号读者回应", r2["reader_previous_post"])
        self.assertEqual(na.interaction_summary(self.state, self.m)["applicable"], False)
        self.assertEqual(na.extract_propagation_traces(self.state)["applicable"], False)

    def test_24_line_comparison_summary(self):
        self.assertEqual(self.state_b["status"], "completed", self.state_b["error"])
        cmp = na.line_comparison_summary(self.state, self.state_b, self.m)
        self.assertTrue(cmp["pairing_checks"]["comparable"])
        self.assertTrue(cmp["pairing_checks"]["initial_condition_equal"])
        self.assertEqual(self.state["initial_condition_sha256"], self.state_b["initial_condition_sha256"])
        self.assertEqual(cmp["confounded_arms"], [])
        keys = {(r["environment"], r["arm"], r["timepoint"]) for r in cmp["scores"]}
        self.assertIn(("D", "I4", "T3"), keys)
        self.assertIn((None, None, "T0"), keys)
        self.assertTrue(cmp["line_b_interaction"]["applicable"])
        mixed = na.line_comparison_summary(dict(self.state, design=dict(self.state["design"], prompt_version="neutral_v1")),
                                           self.state_b, self.m)
        self.assertFalse(mixed["pairing_checks"]["comparable"])
        with self.assertRaisesRegex(ValueError, "line_pair_must_be_A_then_B"):
            na.line_comparison_summary(self.state_b, self.state, self.m)

    def test_25_ledger_untouched(self):
        self.assertEqual(_sha(LEDGER), self.before[LEDGER])

    def test_26_step9_line_a_vs_b_wrapper(self):
        cmp = EXPORT9.build_line_a_vs_b1(self.state, self.state_b, self.m)
        self.assertEqual(cmp["contract"], "next_phase_step9_line_a_vs_b1_v1")
        self.assertTrue(cmp["pairing_checks"]["comparable"])
        self.assertEqual(cmp["confounded_arms"], [])
        self.assertEqual(cmp["paired_arms"], ["I4", "I5"])
        self.assertEqual(cmp["unpaired_line_a_arms"], [])
        self.assertEqual(set(cmp["transfer_by_group"]), {"A", "B"})
        self.assertEqual(cmp["scores"], na.line_comparison_summary(self.state, self.state_b, self.m)["scores"])


class Step9ConfigAndScriptTests(unittest.TestCase):
    """步骤47：B1 配置、运行脚本的密钥读取与临时目录清理、真实结果文件可由运行目录只读重算。"""

    def test_30_b1_config_loads_512_and_differs_only_in_mode(self):
        b1 = er.load_design_config(ROOT / "configs/next_phase_v1_line_b_scheduled.json")
        b2 = er.load_design_config(ROOT / "configs/next_phase_v1_line_b.json")
        self.assertEqual(er.line_settings(b1), {"line": "B_interaction", "interaction_mode": "scheduled_single",
                                                "i4_followup_mode": "t1_static"})
        self.assertEqual(er.planned_calls(b1)["total"], 512)
        self.assertEqual(er.planned_calls(b1), er.planned_calls(b2))
        self.assertEqual({k for k in set(b1) | set(b2) if b1.get(k) != b2.get(k)},
                         {"interaction_mode", "i4_followup_mode"})
        raw1 = json.loads((ROOT / "configs/next_phase_v1_line_b_scheduled.json").read_text(encoding="utf-8"))
        raw2 = json.loads((ROOT / "configs/next_phase_v1_line_b.json").read_text(encoding="utf-8"))
        self.assertEqual({k for k in set(raw1) | set(raw2) if raw1.get(k) != raw2.get(k)},
                         {"config_name", "description", "interaction_mode", "i4_followup_mode", "interaction_note",
                          "arm_labels", "known_design_limits"})
        self.assertIs(raw1["formal_eligible"], False)
        # 与步骤 7 线 A 只在讨论输入来源上不同
        a = er.load_design_config()
        self.assertEqual({k for k in set(a) | set(b1) if a.get(k) != b1.get(k)}, {"line", "interaction_mode", "arms"})
        for seed in ("population_seed", "network_seed", "schedule_seed", "registry_seed", "branch_order_seed"):
            self.assertEqual(b1[seed], a[seed])

    def test_31_live_script_key_loader_never_prints(self):
        live = _load_script("next_phase_live_runs")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MIMO_API_KEY": "sk-" + "x" * 48}), contextlib.redirect_stdout(out):
            self.assertTrue(live.ensure_api_key_from_user_env())
        self.assertEqual(out.getvalue(), "")

        class FakeKey:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False
        fake_winreg = mock.Mock(HKEY_CURRENT_USER=1, OpenKey=mock.Mock(return_value=FakeKey()),
                                QueryValueEx=mock.Mock(return_value=("sk-" + "y" * 48, 1)))
        env = {k: v for k, v in os.environ.items() if k != "MIMO_API_KEY"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.dict("sys.modules", {"winreg": fake_winreg}), \
                mock.patch.object(live.sys, "platform", "win32"), contextlib.redirect_stdout(out):
            self.assertTrue(live.ensure_api_key_from_user_env())
            self.assertEqual(os.environ["MIMO_API_KEY"], "sk-" + "y" * 48)
        self.assertEqual(out.getvalue(), "")
        empty = mock.Mock(HKEY_CURRENT_USER=1, OpenKey=mock.Mock(side_effect=OSError("absent")))
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.dict("sys.modules", {"winreg": empty}), \
                mock.patch.object(live.sys, "platform", "win32"):
            self.assertFalse(live.ensure_api_key_from_user_env())

    def test_32_runtime_tmp_cleanup_keeps_nonempty_files(self):
        live = _load_script("next_phase_live_runs")
        tmp = Path(tempfile.mkdtemp(prefix="np_rt_"))
        try:
            target = tmp / "_runtime_tmp"
            (target / "a" / "b").mkdir(parents=True)
            (target / "a" / "empty.txt").write_bytes(b"")
            (target / "keep.txt").write_bytes(b"x")
            with mock.patch.object(live, "RUNTIME_TMP", target):
                left = live.cleanup_runtime_tmp()
            self.assertEqual([Path(p).name for p in left], ["keep.txt"])
            self.assertEqual(sorted(p.name for p in target.rglob("*")), ["keep.txt"])
            (target / "keep.txt").unlink()
            with mock.patch.object(live, "RUNTIME_TMP", target):
                self.assertEqual(live.cleanup_runtime_tmp(), [])
            self.assertFalse(target.exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_33_real_step9_results_recomputable(self):
        """真实运行结果文件存在时，逐节由运行目录与账本只读重算并比对（不调用模型）。"""
        results = ROOT / EXPORT9.OUT_DIR
        found = 0
        m = npm.build_materials()
        for label, prefix in (("B1", "step9_line_b_scheduled_"), ("B2", "step9_line_b_voluntary_")):
            paths = sorted(results.glob(prefix + "*.json"))
            if not paths:
                continue
            found += 1
            saved = json.loads(paths[-1].read_text(encoding="utf-8"))
            state = EXPORT9.latest_summary(saved["run_id"])
            again = EXPORT9.build_line_b_result(state, m)
            # 阶段累计会随后续运行增加；next_phase_cap_cny 是生成时点的软上限快照，路线3上调后不改历史结果
            for key in set(saved) - {"next_phase_spent_cny", "next_phase_cap_cny"}:
                self.assertEqual(again[key], saved[key], (label, key))
            self.assertEqual(saved["status"], "completed")
            self.assertEqual(saved["accepted_nodes"], 512)
            self.assertIs(saved["verification"]["chain_valid"], True)
            self.assertIs(saved["propagation_traces"]["verified"], True)
        cmp_path = results / "step9_line_a_vs_b1_comparison.json"
        if cmp_path.exists():
            found += 1
            saved = json.loads(cmp_path.read_text(encoding="utf-8"))
            again = EXPORT9.build_line_a_vs_b1(EXPORT9.latest_summary(saved["line_a_run_id"]),
                                              EXPORT9.latest_summary(saved["line_b_run_id"]), m)
            self.assertEqual(again, saved)
            self.assertTrue(saved["pairing_checks"]["comparable"])
            self.assertTrue(saved["pairing_checks"]["initial_condition_equal"])
            self.assertEqual(saved["confounded_arms"], [])
        edges = results / EXPORT9.EDGES_NAME
        if edges.exists():
            found += 1
            text = edges.read_text(encoding="utf-8-sig")
            run_ids = sorted({r["run_id"] for r in csv.DictReader(io.StringIO(text))})
            states = {("B1" if "_sched_" in rid else "B2"): EXPORT9.latest_summary(rid) for rid in run_ids}
            self.assertEqual(EXPORT9.build_edges_csv(states), edges.read_bytes())
        if not found:
            raise unittest.SkipTest("步骤 9 真实结果文件尚未生成")

    def test_34_real_edges_complete_and_byte_rebuildable(self):
        """步骤47 收口：真实 B1/B2 最新摘要各有 320 条互动边，导出 CSV 逐字节可重建且逐条待人审。
        320 = 四环境曝光期 4×8×7 + D 的三分支保持期 3×8×4；不把曝光期第 1 轮种子讨论计为互动边。"""
        edges = ROOT / EXPORT9.OUT_DIR / EXPORT9.EDGES_NAME
        self.assertTrue(edges.is_file())
        states = {"B1": EXPORT9.latest_summary("np1_s9_lb_sched_R01_20261202T064258Z"),
                  "B2": EXPORT9.latest_summary("np1_s9_lb_vol_R01_20261203T030058Z")}
        for state in states.values():
            self.assertEqual(state["status"], "completed")
            self.assertEqual(state["accepted_nodes"], 512)
            self.assertEqual(len(state["interaction_edges"]), 320)
        payload = EXPORT9.build_edges_csv(states)
        self.assertEqual(payload, edges.read_bytes())
        rows = list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 640)
        self.assertEqual(Counter(r["run_label"] for r in rows), {"B1": 320, "B2": 320})
        self.assertTrue(all(r["fact_check_status"] == EXPORT9.FACT_CHECK_PENDING for r in rows))
        comparison = json.loads((ROOT / EXPORT9.OUT_DIR / "step9_line_a_vs_b1_comparison.json").read_text(encoding="utf-8"))
        self.assertTrue(comparison["pairing_checks"]["comparable"])
        self.assertTrue(comparison["pairing_checks"]["initial_condition_equal"])
        self.assertEqual(comparison["confounded_arms"], [])


class VoluntaryValidatorTests(unittest.TestCase):
    def test_reply_to_must_be_offered_slot(self):
        check = er._turn_validator(reply_to_slots=er.SLOT_LABELS)
        reply = "我还是倾向乙方案，这一轮看到几位网友的说法，觉得数字的出处还要再核对一下才放心。"
        ok = json.dumps({"reply_to": "网友丙", "reply": reply, "memory_note": "数字出处还要核对"}, ensure_ascii=False)
        self.assertEqual(check(ok)[0]["reply_to"], "网友丙")
        bad = json.dumps({"reply_to": "网友戊", "reply": reply, "memory_note": "数字出处还要核对"}, ensure_ascii=False)
        value, error, diag = check(bad)
        self.assertIsNone(value)
        self.assertEqual(error, "experiment_runner:turn_reply_to_invalid")
        self.assertIn("网友甲、网友乙、网友丙、网友丁", er._feedback(error, diag)["instruction"])
        missing = json.dumps({"reply": reply, "memory_note": "数字出处还要核对"}, ensure_ascii=False)
        self.assertEqual(check(missing)[1], "experiment_runner:turn_shape_invalid")
        self.assertIn("reply_to、reply、memory_note", er._feedback(*check(missing)[1:])["instruction"])
        # 线 A 校验器不接受 reply_to，诊断与反馈保持原样
        self.assertEqual(er._turn_validator()(ok)[2], {"non_json_or_extra_text": True})


if __name__ == "__main__":
    unittest.main()
