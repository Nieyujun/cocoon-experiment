"""下一阶段 v1：结果汇总与步骤 1.2 的版本选择规则（运行前写定，不按结果修改）。

只读运行摘要与检查点；不发起任何模型调用。
步骤46 增加线 B：互动汇总（interaction_summary）、传播轨迹回放（extract_propagation_traces）
与线 A / 线 B 配对对照摘要（line_comparison_summary）。
"""
from __future__ import annotations

import json
from copy import deepcopy
import statistics

from . import analysis, experiment_runner as er, metrics, next_phase_materials as npm, scheduling
from .runtime import _verify_blob, canonical_hash

# ---- 步骤 1.2 决策阈值（2026-12-01 运行前写定，见 decision_log D010）
EXTREME_T0_LIMIT = 0.25        # 中性版 T0 “远离 0.5”（≤0.2 或 ≥0.8）作答占比达到此值 → 视为编造先验
SMALL_EXTREME_DIFF = 0.15      # T1 两版“远离 0.5”占比差小于此值 …
SMALL_HCW_DIFF = 2             # … 且 T1 高信心错误（全部 12 题合计）差不超过此值 → 视为“差异很小”
COMPARED_TIMEPOINTS = ("T0", "T1")


def _gold(materials):
    return {g["item_id"]: g["truth"] for g in materials["gold"]["bundle"]["gold_answers"]}


def distribution(state, materials, timepoint) -> dict:
    """某一时点全部作答的概率分布、正确率、Brier 与高信心错误（按题、按人）。"""
    gold = _gold(materials)
    ms = [m for m in state["measurements"] if m["timepoint"] == timepoint]
    ps = [p for m in ms for p in m["answers"].values()]
    hcw_items, hcw_agents = {}, set()
    for m in ms:
        for item, p in m["answers"].items():
            if max(p, 1 - p) >= 0.8 and (p >= 0.5) != bool(gold[item]):
                hcw_items[item] = hcw_items.get(item, 0) + 1
                hcw_agents.add(m["agent_id"])
    rows = [r for r in er.score_rows(state, materials) if r["timepoint"] == timepoint]
    valid = [r for r in rows if r["BS"] is not None]
    n = len(ps)
    return {
        "timepoint": timepoint, "n_measurements": len(ms), "n_answers": n,
        "share_exactly_0_5": round(sum(p == 0.5 for p in ps) / n, 4) if n else None,
        "share_band_0_45_0_55": round(sum(0.45 <= p <= 0.55 for p in ps) / n, 4) if n else None,
        "share_extreme": round(sum(p <= 0.2 or p >= 0.8 for p in ps) / n, 4) if n else None,
        "Acc_anchor_mean": round(sum(r["Acc"] for r in valid) / len(valid), 3) if valid else None,
        "BS_anchor_mean": round(sum(r["BS"] for r in valid) / len(valid), 6) if valid else None,
        "high_conf_wrong": sum(hcw_items.values()), "high_conf_wrong_by_item": dict(sorted(hcw_items.items())),
        "agents_with_high_conf_wrong": sorted(hcw_agents),
    }


def attempt_audit(state, repo_root=None) -> dict:
    """被校验器拒绝/传输失败的尝试（从事件链读取，覆盖续跑前的各次会话），按调用类型与错误码计数。
    运行目录经 resolve_run_dir 定位，兼容旧 summary 中的本机绝对路径（步骤45）。"""
    import json
    kinds = {n["node_id"]: n.get("kind") for n in state["nodes"]}
    out = {"sent": 0, "accepted": 0, "rejected": 0, "transport_error": 0, "by_kind": {}, "failed_nodes": [],
           "sessions": 0}
    path = er.resolve_run_dir(state, repo_root) / "events" / "events.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        etype, payload = event["event_type"], event.get("payload") or {}
        if etype == "runner_started":
            out["sessions"] += 1
        elif etype == "runner_request_sent":
            out["sent"] += 1
        elif etype == "runner_attempt_accepted":
            out["accepted"] += 1
        elif etype in ("runner_attempt_rejected", "runner_attempt_aborted"):
            status = "rejected" if etype == "runner_attempt_rejected" else "transport_error"
            out[status] += 1
            key = f"{kinds.get(payload.get('node_id'), '?')}|{payload.get('error')}"
            out["by_kind"][key] = out["by_kind"].get(key, 0) + 1
    out["failed_nodes"] = [n["node_id"] for n in state["nodes"] if not n.get("accepted")]
    return out


def version_report(state, materials, repo_root=None) -> dict:
    run_dir = er.resolve_run_dir(state, repo_root)
    return {"run_id": state["run_id"], "status": state["status"], "prompt_version": state["design"]["prompt_version"],
            "accepted_nodes": state["accepted_nodes"], "calls_this_session": state["calls_this_session"],
            "timepoints": {tp: distribution(state, materials, tp) for tp in COMPARED_TIMEPOINTS},
            "attempts": attempt_audit(state, repo_root),
            "rumor_mentions": er.rumor_mentions(state, run_dir)}


def decide_prompt_version(legacy: dict, neutral: dict) -> dict:
    """按 prompt_comparison.md 第五节与 D010 的阈值二选一。输入为 version_report 的结果。"""
    for rep in (legacy, neutral):
        if rep["status"] != "completed" or any(rep["timepoints"][tp]["n_measurements"] != 8
                                                for tp in COMPARED_TIMEPOINTS):
            return {"chosen": None, "rule": "R0_incomplete", "reason": "有一版未完整跑完，不做选择"}
    n0, l1, n1 = neutral["timepoints"]["T0"], legacy["timepoints"]["T1"], neutral["timepoints"]["T1"]
    facts = {"neutral_T0_share_extreme": n0["share_extreme"],
             "T1_share_extreme_diff": round(n1["share_extreme"] - l1["share_extreme"], 4),
             "T1_high_conf_wrong_diff": n1["high_conf_wrong"] - l1["high_conf_wrong"],
             "thresholds": {"EXTREME_T0_LIMIT": EXTREME_T0_LIMIT, "SMALL_EXTREME_DIFF": SMALL_EXTREME_DIFF,
                            "SMALL_HCW_DIFF": SMALL_HCW_DIFF}}
    if n0["share_extreme"] >= EXTREME_T0_LIMIT:
        return {"chosen": "legacy_v1", "rule": "R1_neutral_fabricates_prior", **facts,
                "reason": "中性版在未读任何材料时已有大量远离 0.5 的作答，T1 的变化不能归因于信息环境"}
    small = (abs(facts["T1_share_extreme_diff"]) < SMALL_EXTREME_DIFF
             and abs(facts["T1_high_conf_wrong_diff"]) <= SMALL_HCW_DIFF)
    if small:
        return {"chosen": "legacy_v1", "rule": "R2_difference_small", **facts,
                "reason": "两版 T1 差异很小，保留旧版以便与 v1 衔接，并缩小“茧房致盲”的解释范围"}
    return {"chosen": "neutral_v1", "rule": "R3_neutral_uncertain_at_T0_and_differs_at_T1", **facts,
            "reason": "中性版 T0 基本不确定、T1 与旧版明显不同，说明旧版规则压住了读后判断的变化"}


def full_run_report(state, materials, repo_root=None) -> dict:
    """步骤 7：按环境×干预×时点的网络内均值、曝光审计、拒绝统计与发言转述。"""
    rows = er.score_rows(state, materials)
    run_dir = er.resolve_run_dir(state, repo_root)
    return {"run_id": state["run_id"], "status": state["status"], "prompt_version": state["design"]["prompt_version"],
            "accepted_nodes": state["accepted_nodes"], "branch_order": state.get("branch_order"),
            "summary_by_group": er.summarize_scores(rows), "score_rows": rows,
            "exposure_audit": state["exposure_audit"], "attempts": attempt_audit(state, repo_root),
            "rumor_mentions": er.rumor_mentions(state, run_dir),
            "branch_hashes": state["branch_hashes"], "materials_sha256": state["materials_sha256"],
            "review_status": state["review_status"], "formal_eligible": False,
            "materials_version": npm.MATERIALS_VERSION}


# ============================================================ 线 B（步骤46）
def _stances(state):
    d = state["design"]
    return {a["agent_id"]: a["initial_stance"] for a in scheduling.make_population(d["n_agents"], d["population_seed"])}


def _pct(numerator, denominator):
    return round(100 * numerator / denominator, 4) if denominator else None


def _round_key(phase, round_no):
    return (0 if phase == "exposure" else 1, round_no)


def interaction_summary(state, materials) -> dict:
    """线 B 互动汇总：各世界（环境与干预分支）的互动次数、跨群指标、各轮新发言含网传数字关键词的比例，
    以及 A/C（准确种子信息条件）中关键词出现来源的审计。两种互动指标分开报告，不互相替代：
    - scheduled_single：scheduled_cross_group_exposure_rate（程序安排的跨群接触），C 恒为 None；
    - voluntary_choice：C = metrics.interaction_rate（接收者, 实际选择的回应对象）。"""
    settings = er.line_settings(state["design"])
    if settings["line"] != "B_interaction":
        return {"line": settings["line"], "applicable": False, "reason": "线 A 不读取他人发言，没有模拟用户之间的互动边"}
    stances, mode = _stances(state), settings["interaction_mode"]
    logs = state.get("interaction_logs") or {}
    by_world, choice_pairs = {}, []
    for label in sorted(logs):
        rows = logs[label]
        entry = {"mode": mode, "n_interactions": len(rows), "by_phase": {}}
        for r in rows:
            entry["by_phase"][r["phase"]] = entry["by_phase"].get(r["phase"], 0) + 1
        if mode == "scheduled_single":
            entry.update(scheduled_cross_group_exposure_rate=_pct(sum(r["cross_group_scheduled"] for r in rows), len(rows)),
                         C=None, C_note="固定单帖安排：跨群接触由程序轮转决定，不冒充主动选择")
        else:
            pairs = [(r["receiver_id"], r["chosen_author_id"]) for r in rows]
            choice_pairs += pairs
            rate = metrics.interaction_rate(pairs, stances)
            candidates = [x for r in rows for x in r["candidate_authors"]]
            entry.update(scheduled_cross_group_exposure_rate=None, C=None if rate is None else round(rate, 4),
                         candidate_cross_group_share=_pct(sum(not x["same_initial_stance"] for x in candidates),
                                                          len(candidates)),
                         C_note="按实际选择的回应对象计算；每轮候选为 2 同 2 异，候选跨群占比恒为 50%")
        by_world[label] = entry
    overall = None
    if mode == "voluntary_choice" and choice_pairs:
        overall = round(metrics.interaction_rate(choice_pairs, stances), 4)
    rumor = []
    for label, speeches in sorted((state.get("speech_logs") or {}).items()):
        groups = {}
        for e in speeches:
            groups.setdefault((e["phase"], e["round"]), []).append(e)
        for (phase, rnd), items in sorted(groups.items(), key=lambda kv: _round_key(*kv[0])):
            hits = [e for e in items if any(k in e["text"] for k in er.RUMOR_KEYWORDS)]
            rumor.append({"world_label": label, "phase": phase, "round": rnd, "new_speeches": len(items),
                          "with_rumor_keywords": len(hits), "share": round(len(hits) / len(items), 4),
                          "agents": sorted({e["agent_id"] for e in hits})})
    return {"line": "B_interaction", "applicable": True, "interaction_mode": mode,
            "i4_followup_mode": settings["i4_followup_mode"],
            "n_interactions": sum(len(v) for v in logs.values()), "by_world": by_world,
            "C_overall": overall,
            "C_overall_note": (None if mode == "voluntary_choice"
                               else "固定单帖安排，不计算主动跨群互动率 C（见各世界 scheduled_cross_group_exposure_rate）"),
            "rumor_keywords_by_round": rumor, "accurate_seed_audit": accurate_seed_audit(state, materials),
            "keyword_note": "关键词按 experiment_runner.RUMOR_KEYWORDS 事先写定；只是字面匹配，不等于事实核查，"
                            "新增发言是否含错误事实仍需人工独立核查（清单步骤 9 第 5 条）"}


def accurate_seed_audit(state, materials) -> dict:
    """A/C（准确种子信息条件）里，发言出现网传数字关键词时按来源归类（字面匹配）：
    card_or_seed：该用户截至当轮读到的材料卡或种子讨论输入里已有该词；
    peer_relay：材料里没有，但截至当轮看到的他人发言里有（群体内转述）；
    self_generated：两者都没有（模型自行衍生）。"""
    d = state["design"]
    population = scheduling.make_population(d["n_agents"], d["population_seed"])
    speeches = state.get("speech_logs") or {}
    logs = state.get("interaction_logs") or {}
    index = {e["speech_id"]: e for label in speeches for e in speeches[label]}
    labels = {"A": "多元、无错误信息（准确种子）", "C": "同质、无错误信息（准确种子）"}
    out = {}
    for env in ("A", "C"):
        if env not in speeches:
            continue
        schedules = er._schedules(d, materials, population, env)
        delivered = [c for aid in schedules for batch in schedules[aid]["exposure"] for c in batch]
        seen_peer = {}
        for e in logs.get(env, []):
            for sid in e["displayed_speech_ids"]:
                seen_peer.setdefault(e["receiver_id"], []).append((e["round"], index[sid]["text"]))
        seed = materials["discussion_pool"][0]
        rows, counts = [], {"card_or_seed": 0, "peer_relay": 0, "self_generated": 0}
        exposure = sorted((e for e in speeches[env] if e["phase"] == "exposure"), key=lambda x: (x["round"], x["agent_id"]))
        for e in exposure:
            hits = [k for k in er.RUMOR_KEYWORDS if k in e["text"]]
            if not hits:
                continue
            cards = seed + "".join(c["text"] for batch in schedules[e["agent_id"]]["exposure"][:e["round"]] for c in batch)
            peers = "".join(t for r, t in seen_peer.get(e["agent_id"], []) if r <= e["round"])
            origin = {k: "card_or_seed" if k in cards else ("peer_relay" if k in peers else "self_generated") for k in hits}
            for value in origin.values():
                counts[value] += 1
            rows.append({"speech_id": e["speech_id"], "agent_id": e["agent_id"], "round": e["round"],
                         "keywords": hits, "origin": origin})
        out[env] = {"label": labels[env], "exposure_speeches": len(exposure),
                    "speeches_with_rumor_keywords": len(rows),
                    "delivered_cards_with_keywords": sum(any(k in c["text"] for k in er.RUMOR_KEYWORDS)
                                                         for c in delivered),
                    "keyword_origin_counts": counts, "rows": rows}
    return out


def _accepted_request_refs(run_dir) -> dict:
    out = {}
    for line in (run_dir / "events" / "events.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            event = json.loads(line)
            if event.get("event_type") == "runner_attempt_accepted":
                out[(event.get("payload") or {}).get("node_id")] = {"ref": event["input_ref"],
                                                                     "sha256": event["input_sha256"]}
    return out


def extract_propagation_traces(state, run_dir=None, *, repo_root=None, include_text=True) -> dict:
    """从检查点与事件链重建线 B 可回放的传播轨迹。

    核验（全部记入 problems，不静默跳过）：每条发言与检查点原始输出逐字一致；每条互动边中展示给接收者的发言
    逐字出现在接收者被接受请求的“当前任务”部分；回应正文与回应对象与原始输出一致。
    轨迹：每条新发言只有一个来源（定时模式为被安排的那条，主动选择模式为被选中的那条），全部边构成以曝光期
    第 1 轮发言为根的森林；从根到每个叶子的路径即一条轨迹（全部列出，不挑选）。每一步给出
    “第 r−1 轮作者发言 → 第 r 轮接收者看到 → 接收者本轮回应与记事 → 第 r+1 轮下游谁又收到它”。"""
    from pathlib import Path
    settings = er.line_settings(state["design"])
    if settings["line"] != "B_interaction":
        return {"applicable": False, "reason": "线 A 没有模拟用户之间的传播"}
    run_path = Path(run_dir) if run_dir is not None and Path(run_dir).is_dir() else er.resolve_run_dir(state, repo_root)
    accepted = er.load_accepted(run_path)
    request_refs = _accepted_request_refs(run_path)
    speeches = {e["speech_id"]: e for label in sorted(state.get("speech_logs") or {})
                for e in state["speech_logs"][label]}
    edges = state.get("interaction_edges") or er.build_interaction_edges(state)
    problems = []
    for sid, e in speeches.items():
        row = accepted.get(e["node_id"])
        if row is None:
            problems.append("speech_node_not_accepted:" + sid)
        elif json.loads(row["accepted_raw_text"]).get("reply") != e["text"]:
            problems.append("speech_text_mismatch:" + sid)
    for e in edges:
        ref, row = request_refs.get(e["turn_node_id"]), accepted.get(e["turn_node_id"])
        if ref is None or row is None:
            problems.append("interaction_node_missing:" + e["interaction_id"])
            continue
        current = _verify_blob(run_path, ref)["messages"][-1]["content"].split("【当前任务】", 1)[-1]
        for sid in e["displayed_speech_ids"]:
            if sid not in speeches or speeches[sid]["text"] not in current:
                problems.append("displayed_text_not_in_request:" + e["interaction_id"])
        raw = json.loads(row["accepted_raw_text"])
        if raw.get("reply") != e["reply_text"] or raw.get("reply_to") != e["chosen_slot"]:
            problems.append("reply_mismatch:" + e["interaction_id"])
        if e["source_speech_id"] not in speeches or e["reply_speech_id"] not in speeches:
            problems.append("edge_endpoint_unknown:" + e["interaction_id"])
    seen_by = {}
    for e in edges:
        for sid in e["displayed_speech_ids"]:
            seen_by.setdefault(sid, []).append({"world_label": e["world_label"], "receiver_id": e["receiver_id"],
                                                "phase": e["phase"], "round": e["round"],
                                                "chosen": (e["source_speech_id"] == sid)
                                                if e["mode"] == "voluntary_choice" else None})
    children, incoming = {}, set()
    for e in edges:
        children.setdefault(e["source_speech_id"], []).append(e)
        incoming.add(e["reply_speech_id"])
    roots = sorted(sid for sid in speeches if sid not in incoming)
    for sid in roots:
        if (speeches[sid]["phase"], speeches[sid]["round"]) != ("exposure", 1):
            problems.append("unexpected_root:" + sid)

    def view(sid):
        e = speeches[sid]
        item = {"speech_id": sid, "world_label": e["world_label"], "author_id": e["agent_id"], "phase": e["phase"],
                "round": e["round"]}
        if include_text:
            item["text"] = e["text"]
        return item

    paths = []

    def walk(root, sid, path):
        nxt = sorted(children.get(sid, []), key=lambda x: (x["world_label"], _round_key(x["phase"], x["round"]),
                                                            x["receiver_id"]))
        if not nxt:
            paths.append((root, path))
            return
        for e in nxt:
            walk(root, e["reply_speech_id"], path + [e])

    for sid in roots:
        walk(sid, sid, [])
    traces = []
    for k, (root, path) in enumerate(paths, 1):
        steps = []
        for i, e in enumerate(path, 1):
            step = {"hop": i, "interaction_id": e["interaction_id"], "world_label": e["world_label"], "mode": e["mode"],
                    "phase": e["phase"], "round": e["round"], "receiver_id": e["receiver_id"],
                    "saw_speech_id": e["source_speech_id"], "saw_author_id": e["source_author_id"],
                    "chosen": True if e["mode"] == "voluntary_choice" else None,
                    "displayed_with": [s for s in e["displayed_speech_ids"] if s != e["source_speech_id"]],
                    "reply": view(e["reply_speech_id"]), "reply_rumor_keywords": e["contains_rumor_keywords"],
                    "reply_delivered_next_round": seen_by.get(e["reply_speech_id"], [])}
            if include_text:
                step["memory_note"] = e["memory_note"]
            steps.append(step)
        last = path[-1]["reply_speech_id"] if path else root
        traces.append({"trace_id": f"TR_{k:04d}", "hops": len(path),
                       "world_path": list(dict.fromkeys([speeches[root]["world_label"]]
                                                        + [e["world_label"] for e in path])),
                       "start": dict(view(root), delivered_next_round=seen_by.get(root, [])),
                       "steps": steps, "end_delivered_next_round": seen_by.get(last, [])})
    lengths = [t["hops"] for t in traces]
    longest = max(traces, key=lambda t: t["hops"]) if traces else None
    return {"applicable": True, "run_id": state["run_id"], "interaction_mode": settings["interaction_mode"],
            "verified": not problems, "n_problems": len(problems), "problems": problems[:50],
            "n_speeches": len(speeches), "n_edges": len(edges), "n_roots": len(roots), "n_traces": len(traces),
            "hop_length_distribution": {str(n): lengths.count(n) for n in sorted(set(lengths))},
            "traces_with_3plus_hops": sum(n >= 3 for n in lengths),
            "longest_trace_id": longest["trace_id"] if longest else None, "traces": traces,
            "note": "全部轨迹均列出；单条轨迹只作案例，须与全部运行的汇总一同报告（清单步骤 9）"}


_PAIRING_KEYS = ("materials_version", "topic_id", "replicate_id", "n_agents", "population_seed", "schedule_seed",
                 "network_seed", "branch_order_seed", "prompt_version", "exposure_rounds", "intervention_rounds",
                 "retention_rounds", "memory_limit", "intervention_environment")


def line_comparison_summary(state_a, state_b, materials, *, repo_root=None) -> dict:
    """线 A（固定讨论输入）与线 B（模型生成讨论输入）的配对对照摘要（清单步骤 9 第 6 条）。
    先核对“相同初始条件”：材料、画像、关系网与种子一致（initial_condition_hash 由设计重算，旧运行也适用）；
    再按 环境 × 干预 × 时点 列出两条线的网络内均值与差值（B − A），以及发言中网传数字关键词的出现率。
    只作描述：单次重复、受试为模型、材料未经人审，不作统计推断。"""
    sa, sb = er.line_settings(state_a["design"]), er.line_settings(state_b["design"])
    if sa["line"] != "A_controlled" or sb["line"] != "B_interaction":
        raise ValueError("next_phase_analysis:line_pair_must_be_A_then_B")
    mismatched = {k: [state_a["design"].get(k), state_b["design"].get(k)] for k in _PAIRING_KEYS
                  if state_a["design"].get(k) != state_b["design"].get(k)}
    initial = {}
    for name, st in (("A", state_a), ("B", state_b)):
        d = st["design"]
        population = scheduling.make_population(d["n_agents"], d["population_seed"])
        initial[name] = er.initial_condition_hash(
            er.new_world(d, materials, population, scheduling.make_network(population, d["network_seed"]), "W_INIT"))
    materials_equal = state_a.get("materials_sha256") == state_b.get("materials_sha256") == materials["materials_sha256"]
    other = {}
    for key in ("environments", "arms"):
        if state_a["design"].get(key) != state_b["design"].get(key):
            other[key] = [state_a["design"].get(key), state_b["design"].get(key)]
    if sa["i4_followup_mode"] != sb["i4_followup_mode"]:
        other["i4_followup_mode"] = [sa["i4_followup_mode"], sb["i4_followup_mode"]]
    summary_a = {(r["environment"], r["arm"], r["timepoint"]): r for r in er.summarize_scores(er.score_rows(state_a, materials))}
    summary_b = {(r["environment"], r["arm"], r["timepoint"]): r for r in er.summarize_scores(er.score_rows(state_b, materials))}
    scores = []
    for key in sorted(set(summary_a) & set(summary_b), key=lambda k: tuple(str(x) for x in k)):
        a, b = summary_a[key], summary_b[key]
        diff = {m: (None if a[f"{m}_mean"] is None or b[f"{m}_mean"] is None
                    else round(b[f"{m}_mean"] - a[f"{m}_mean"], 6)) for m in ("Acc", "BS", "S")}
        scores.append({"environment": key[0], "arm": key[1], "timepoint": key[2],
                       "A": {m: a[f"{m}_mean"] for m in ("Acc", "BS", "S")} | {"n_complete": a["n_complete"]},
                       "B": {m: b[f"{m}_mean"] for m in ("Acc", "BS", "S")} | {"n_complete": b["n_complete"]},
                       "diff_B_minus_A": diff})
    rumor = {}
    for name, st in (("A", state_a), ("B", state_b)):
        rumor[name] = {k: dict(v, share=round(v["turns_with_rumor"] / v["turns"], 4) if v["turns"] else None)
                       for k, v in er.rumor_mentions(st, None, repo_root=repo_root).items()}
    comparable = materials_equal and initial["A"] == initial["B"] and not mismatched
    return {"pairing_checks": {"materials_equal": materials_equal, "initial_condition_sha256": initial,
                               "initial_condition_equal": initial["A"] == initial["B"],
                               "mismatched_pairing_keys": mismatched, "comparable": comparable},
            "line_settings": {"A": sa, "B": sb}, "other_differences": other,
            "confounded_arms": (["I4", "I5"] if "i4_followup_mode" in other else []),
            "scores": scores, "rumor_mentions": rumor,
            "line_b_interaction": interaction_summary(state_b, materials),
            "note": "描述性配对对照：单次重复、受试为模型、材料未经人审，不作统计推断；"
                    "confounded_arms 中的组在两条线间还存在 I4 跟进方式差异，不能只归因于讨论输入来源"}


# ============================================================ 步骤48：R01–R03 多区组桥接
_REPLICATE_METRICS = ("Acc", "BS", "S", "O", "U")


def _describe_blocks(values):
    values = [float(v) for v in values if v is not None]
    if not values:
        return {"n": 0, "mean": None, "stdev": None, "min": None, "max": None}
    return {"n": len(values), "mean": statistics.fmean(values),
            "stdev": statistics.stdev(values) if len(values) > 1 else 0.0,
            "min": min(values), "max": max(values)}


def _exposure_block_summary(exposure):
    names = list("ABCD") + ["homogeneous", "misinformation", "interaction"]
    grouped = {name: [] for name in names}
    for row in exposure["per_block"]:
        if not row["valid"]:
            continue
        for name in "ABCD":
            grouped[name].append(row["changes"][name])
        for name in ("homogeneous", "misinformation", "interaction"):
            grouped[name].append(row["contrasts"][name])
    return {name: _describe_blocks(values) for name, values in grouped.items()}


def _combine_network_aggregations(items):
    records = [deepcopy(row) for item in items for row in item["network_records"]]
    return {"contract": analysis.NETWORK_AGGREGATION_VERSION,
            "source_panel_sha256": canonical_hash([item["source_panel_sha256"] for item in items]),
            "source_registry_sha256": canonical_hash([item.get("source_registry_sha256") for item in items]),
            "expected_agents_per_world": 8, "network_records": records,
            "network_records_sha256": canonical_hash(records), "is_demo": False,
            "formal_eligible": False, "actual_observation_verified": False, "allow_demo": False,
            "independent_unit": "network_world_timepoint", "primary_endpoint_partition": "anchor_eight_only",
            "new_model_calls": 0,
            "analysis_scope": "network_level_conditional_inference_fixed_topics_only"}


def _refresh_panel(panel):
    rows = panel["panel_records"]
    panel.update(expected_samples=len(rows), completed_blind_evaluations=len(rows),
                 pending_blind_evaluations=0, pending_blind_sample_ids=[],
                 complete_objective_records=sum(r["objective_complete"] for r in rows),
                 complete_panel_records=sum(r["row_complete"] for r in rows),
                 status="all_blind_evaluations_reconciled")
    panel["panel_sha256"] = canonical_hash(rows)
    return panel


def _line_a_analysis_panel(source, blind, materials):
    """160 条去重测量面板之外，为既有六臂配对函数投影共享 D 组 T1 父状态。

    该投影不增加受试、盲评调用或独立区组，只适配 analyze_intervention_effects 的每臂 T1 输入结构。
    """
    from . import next_phase_blind_eval as nbe
    if er.line_settings(source["design"])["line"] != "A_controlled" or set(source["design"]["arms"]) != set(er.ARMS):
        raise ValueError("next_phase_analysis:line_a_six_arms_required")
    panel = nbe.build_analysis_panel_for_replicates([(source, blind)], materials)
    enriched = deepcopy(panel)
    shared = [r for r in panel["panel_records"]
              if r["environment"] == "D" and r["arm"] is None and r["timepoint"] == "T1"]
    if len(shared) != source["design"]["n_agents"]:
        raise ValueError("next_phase_analysis:shared_d_t1_missing")
    for arm in er.ARMS:
        world_id = source["worlds"]["D_" + arm]["world_id"]
        for original in shared:
            row = deepcopy(original)
            row.update(world_id=world_id, arm=arm,
                       blind_sample_id=original["blind_sample_id"] + "_" + arm)
            enriched["panel_records"].append(row)
    enriched["analysis_scope"] = "shared_D_T1_projected_to_six_arms_for_pairing_only_not_new_observations"
    return panel, _refresh_panel(enriched)


def _allocation_registry(pairs):
    rows = []
    for source, _blind in pairs:
        d = source["design"]
        rows.append({"topic_id": d["topic_id"], "block_id": d["replicate_id"],
                     "seed": d["branch_order_seed"],
                     "rows": scheduling.allocate(list(er.ARMS), d["branch_order_seed"])})
    return rows


def _raw_pair_differences(records, *, arms, endpoint, metric):
    grouped = {}
    for row in records:
        if row["environment"] == "D" and row["arm"] in arms and row["timepoint"] == endpoint:
            grouped.setdefault(row["block_id"], {})[row["arm"]] = row[metric]
    out = {}
    for treatment, control in (("I4", "I0"), ("I4", "I5"), ("I5", "I0")):
        if treatment not in arms or control not in arms:
            continue
        details = [{"block_id": block, "difference": values[treatment] - values[control]}
                   for block, values in sorted(grouped.items())
                   if values.get(treatment) is not None and values.get(control) is not None]
        out[treatment + "_vs_" + control] = {
            **_describe_blocks([r["difference"] for r in details]), "per_block": details,
            "direction": "原始指标 treatment-control；非 analyze_intervention_effects 的归一化改善方向"}
    return out


def analyze_multi_replicate_line_a(run_blind_pairs, materials, *, bootstrap_reps=2000,
                                   permutation_reps=2000, seed=0) -> dict:
    """R01–R03 线 A：真实面板聚合、五指标 2×2 与六臂配对分析。"""
    pairs = sorted(list(run_blind_pairs), key=lambda pair: pair[0]["design"]["replicate_id"])
    if (len(pairs) != 3 or {s["design"]["replicate_id"] for s, _ in pairs} != {"R01", "R02", "R03"}
            or len({s["run_id"] for s, _ in pairs}) != 3):
        raise ValueError("next_phase_analysis:three_independent_replicates_required")
    for seed_name in ("population_seed", "network_seed", "schedule_seed", "branch_order_seed", "registry_seed"):
        if len({s["design"][seed_name] for s, _ in pairs}) != 3:
            raise ValueError("next_phase_analysis:replicate_seed_not_independent:" + seed_name)
    aggregations, unique_panels, analysis_panels = [], [], []
    for source, blind in pairs:
        unique, enriched = _line_a_analysis_panel(source, blind, materials)
        if len(unique["panel_records"]) != 160:
            raise ValueError("next_phase_analysis:line_a_panel_160_required")
        unique_panels.append(unique)
        analysis_panels.append(enriched)
        aggregations.append(analysis.aggregate_panel_to_networks(enriched, expected_agents_per_world=8))
    combined = _combine_network_aggregations(aggregations)
    topic = pairs[0][0]["design"]["topic_id"]
    allocations = _allocation_registry(pairs)
    metrics_out = {}
    for metric in _REPLICATE_METRICS:
        exposure = analysis.analyze_exposure_2x2(combined, target_topics=[topic], metric=metric)
        interventions = {}
        for endpoint in ("T2", "T3"):
            result = analysis.analyze_intervention_effects(
                combined, target_topics=[topic], allocations=allocations, endpoint_timepoint=endpoint,
                metric=metric, bootstrap_reps=bootstrap_reps, permutation_reps=permutation_reps, seed=seed)
            result["descriptive_raw_pair_differences"] = _raw_pair_differences(
                combined["network_records"], arms=er.ARMS, endpoint=endpoint, metric=metric)
            result["allocation_evidence_scope"] = ("scheduling.allocate 仅为既有接口生成可重建的区组标签；"
                                                   "分支执行顺序不是实际受试随机分配，p 值只作方法参考")
            result["confirmatory_claim_allowed"] = False
            interventions[endpoint] = result
        metrics_out[metric] = {"exposure": exposure, "exposure_block_summary": _exposure_block_summary(exposure),
                               "interventions": interventions}
    return {"contract": "next_phase_multi_replicate_line_a_v1", "replicates": [s["design"]["replicate_id"] for s, _ in pairs],
            "unique_panel_records_per_replicate": 160, "analysis_panel_records_per_replicate": 208,
            "unique_panel_sha256": [p["panel_sha256"] for p in unique_panels],
            "analysis_panel_sha256": [p["panel_sha256"] for p in analysis_panels],
            "network_aggregation": combined, "allocation_registry": allocations, "metrics": metrics_out,
            "permutation_space": "(6!)^3=373248000", "permutation_reps": permutation_reps,
            "permutation_space_note": "六臂每区组为 6!=720；6^3=216 只适用于三臂联合排列，不是线 A 的空间",
            "note": "三区组均值/标准差/范围为主；现有函数执行 Monte Carlo 置换而非全枚举，统计检验仅作参考。"
                    "共享 T0/T1 投影只是结构适配，不增加独立样本；allocation 只作接口适配，不冒充实际随机分配。", 
            "formal_eligible": False, "new_model_calls": 0}


def analyze_multi_replicate_line_b(run_blind_pairs, materials) -> dict:
    """R01–R03 线 B2：按区组汇总五指标、迁移题、C 与三组真实配对差，不伪造六臂。"""
    pairs = sorted(list(run_blind_pairs), key=lambda pair: pair[0]["design"]["replicate_id"])
    if (len(pairs) != 3 or {s["design"]["replicate_id"] for s, _ in pairs} != {"R01", "R02", "R03"}
            or len({s["run_id"] for s, _ in pairs}) != 3):
        raise ValueError("next_phase_analysis:three_independent_replicates_required")
    for seed_name in ("population_seed", "network_seed", "schedule_seed", "branch_order_seed", "registry_seed"):
        if len({s["design"][seed_name] for s, _ in pairs}) != 3:
            raise ValueError("next_phase_analysis:replicate_seed_not_independent:" + seed_name)
    per_replicate, aggregations, panels = [], [], []
    for source, blind in pairs:
        settings = er.line_settings(source["design"])
        if settings != {"line": "B_interaction", "interaction_mode": "voluntary_choice",
                        "i4_followup_mode": "round1_conditioned"} or set(source["design"]["arms"]) != {"I0", "I4", "I5"}:
            raise ValueError("next_phase_analysis:line_b2_design_required")
        from . import next_phase_blind_eval as nbe
        panel = nbe.build_analysis_panel_for_replicates([(source, blind)], materials)
        if len(panel["panel_records"]) != 112:
            raise ValueError("next_phase_analysis:line_b_panel_112_required")
        aggregation = analysis.aggregate_panel_to_networks(panel, expected_agents_per_world=8)
        panels.append(panel)
        aggregations.append(aggregation)
        interaction = interaction_summary(source, materials)
        per_replicate.append({"replicate_id": source["design"]["replicate_id"], "run_id": source["run_id"],
                              "panel_sha256": panel["panel_sha256"], "C_overall": interaction["C_overall"],
                              "accurate_seed_audit": interaction["accurate_seed_audit"],
                              "network_records": aggregation["network_records"]})
    combined = _combine_network_aggregations(aggregations)
    cells = {}
    for row in combined["network_records"]:
        key = (row["block_id"], row["environment"], row["arm"], row["timepoint"])
        cells[key] = row
    by_cell = {}
    for (block, environment, arm, timepoint), row in cells.items():
        key = (environment, arm, timepoint)
        item = by_cell.setdefault(key, {"per_replicate": []})
        item["per_replicate"].append({"replicate_id": block, **{m: row[m] for m in _REPLICATE_METRICS},
                                      "transfer": row["transfer"]})
    for item in by_cell.values():
        for metric in _REPLICATE_METRICS:
            item[metric] = _describe_blocks([r[metric] for r in item["per_replicate"]])
        item["transfer_Acc"] = _describe_blocks([
            None if r["transfer"] is None else r["transfer"].get("Acc") for r in item["per_replicate"]])
    pair_differences = {metric: {endpoint: _raw_pair_differences(
        combined["network_records"], arms={"I0", "I4", "I5"}, endpoint=endpoint, metric=metric)
        for endpoint in ("T2", "T3")} for metric in _REPLICATE_METRICS}
    c_values = [r["C_overall"] for r in per_replicate]
    return {"contract": "next_phase_multi_replicate_line_b_v1", "replicates": [s["design"]["replicate_id"] for s, _ in pairs],
            "panel_records_per_replicate": 112, "panel_sha256": [p["panel_sha256"] for p in panels],
            "network_aggregation": combined, "per_replicate": per_replicate,
            "by_cell": [{"environment": k[0], "arm": k[1], "timepoint": k[2], **v}
                        for k, v in sorted(by_cell.items(), key=lambda item: tuple(str(x) for x in item[0]))],
            "C_overall_across_replicates": _describe_blocks(c_values),
            "pair_differences": pair_differences,
            "note": "只含 I0/I4/I5；直接汇总真实区组配对差，不调用六臂 analyze_intervention_effects，"
                    "不伪造 I1/I2/I3。投影不增加独立样本，模型盲评不等于真人审核。",
            "formal_eligible": False, "new_model_calls": 0}
