"""步骤47：步骤 9（实验线 B）结果只读汇总（0 次模型调用、0 次联网）。

输入（只读）：
  experiment/next_phase_v1/runs/<run_id>/summary_*.json（最新一份）、checkpoint.jsonl、events/、raw/blobs/
  共享账本 experiment/billing/mimo_initial_probe_v1.jsonl（只读，用于按 run_id 对账）
提供给运行编排脚本（scripts/next_phase_live_runs.py step9）调用的函数：
  build_line_b_result(state, materials)      → results/step9_line_b_scheduled_<ts>.json / step9_line_b_voluntary_<ts>.json
  build_line_a_vs_b1(state_a, state_b, ...)  → results/step9_line_a_vs_b1_comparison.json
本脚本直接运行时只新建（已存在且内容相同则跳过，内容不同则报错，不覆盖）：
  results/step9_interaction_edges.csv        B1 与 B2 全部互动边，逐条留出人工事实核查列
用法：python scripts/next_phase_export_step9.py [B1_run_id B2_run_id]
"""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cocoon import experiment_runner as er, live_micro_pilot as lmp  # noqa: E402
from cocoon import next_phase_analysis as na, next_phase_materials as npm, scheduling  # noqa: E402
from cocoon.runtime import _verify_blob  # noqa: E402

CONTRACT = "next_phase_step9_line_b_result_v1"
OUT_DIR = "experiment/next_phase_v1/results"
EDGES_NAME = "step9_interaction_edges.csv"
STEP7_RUN_ID = "np1_s7_neutral_R01_20261201T083406Z"
RUN_PREFIXES = {"B1": "np1_s9_lb_sched_R01_", "B2": "np1_s9_lb_vol_R01_"}
FEEDBACK_MARK = "\n\n【上一次输出的校验反馈】"
FACT_CHECK_PENDING = "待人工独立事实核查"
PAIR_CHECK_KEYS = ("evidence_equal", "source_equal", "dose_within_range", "length_matched",
                   "additional_length_matched", "response_equal", "assembly_valid")
LEAK_TOKENS = ("p_true", "gold_answers", "QSET_", "anchor_items", "transfer_items", "brief_reason",
               "evidence_notes", "\"truth\"", "partition")


def _need(condition, code):
    if not condition:
        raise ValueError("next_phase_export_step9:" + code)


# ============================================================ 通用
def latest_summary(run_id, repo_root=ROOT) -> dict:
    paths = sorted((Path(repo_root) / er.RUNS_RELATIVE / run_id).glob("summary_*.json"))
    _need(paths, "summary_missing:" + run_id)
    return json.loads(paths[-1].read_text(encoding="utf-8"))


def latest_completed_run(prefix, repo_root=ROOT):
    """按 run_id 排序取最后一个已完成的运行（只读）。"""
    for run_dir in sorted((Path(repo_root) / er.RUNS_RELATIVE).glob(prefix + "*"), reverse=True):
        if sorted(run_dir.glob("summary_*.json")):
            state = latest_summary(run_dir.name, repo_root)
            if state.get("status") == "completed":
                return state
    return None


def ledger_run_totals(run_id, repo_root=ROOT) -> dict:
    """按 run_id 从共享账本重算：结算笔数、金额、用量，以及未决（uncertain）请求。"""
    rows = lmp._ledger_rows(Path(repo_root))
    totals = lmp._ledger_totals(rows, run_id)
    mine = [r for r in rows if str(r.get("request_id", "")).startswith(run_id + ":")]
    uncertain = [{"request_id": r["request_id"], "reason": r.get("reason")} for r in mine if r.get("type") == "uncertain"]
    return {"run_id": run_id, "reserve_count": sum(r.get("type") == "reserve" for r in mine),
            "settle_count": totals["settle_count"], "charged_cny": totals["charged_cny"], "usage": totals["usage"],
            "uncertain_count": len(uncertain), "uncertain_requests": uncertain,
            "note": "charged_cny 只含已结算请求；uncertain 按最坏情况暂扣，不计为花费"}


def transfer_by_group(state, materials) -> list[dict]:
    """迁移题（4 题）按 环境 × 干预 × 时点 汇总答对数（≥0.5 判为真）。"""
    gold = {g["item_id"]: g["truth"] for g in materials["gold"]["bundle"]["gold_answers"] if g["partition"] == "transfer"}
    groups = {}
    for m in state["measurements"]:
        key = (m["environment"], m["arm"], m["timepoint"])
        g = groups.setdefault(key, {"n_agents": 0, "correct": 0, "answered": 0})
        g["n_agents"] += 1
        for item, truth in gold.items():
            if item in m["answers"]:
                g["answered"] += 1
                g["correct"] += (m["answers"][item] >= 0.5) == bool(truth)
    return [{"environment": k[0], "arm": k[1], "timepoint": k[2], **v, "possible": v["n_agents"] * len(gold)}
            for k, v in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0]))]


def pair_checks_summary(state) -> dict:
    """I4/I5 两轮七项配对检查：逐用户逐轮全部为真才算通过；I4 与 I5 记录必须一致。"""
    texts = state.get("intervention_texts") or {}
    if "I4" not in texts or "I5" not in texts:
        return {"applicable": False}
    rows, failed = 0, []
    for aid, rounds in texts["I4"].items():
        for r, meta in rounds.items():
            rows += 1
            checks = meta.get("pair_checks") or {}
            if not all(checks.get(k) is True for k in PAIR_CHECK_KEYS) or texts["I5"][aid][r].get("pair_checks") != checks:
                failed.append(f"{aid}:R{r}")
    return {"applicable": True, "rows": rows, "all_passed": not failed, "failed": failed,
            "I4_char_counts": sorted({m["char_count"] for v in texts["I4"].values() for m in v.values()}),
            "I5_char_counts": sorted({m["char_count"] for v in texts["I5"].values() for m in v.values()})}


# ============================================================ I4 第二轮参考第一轮回应（B2）
def _accepted_requests(run_dir) -> dict:
    """node_id → 被接受那次请求的完整内容（从事件链 input_ref 取 blob 并校验哈希）。"""
    out = {}
    for line in (run_dir / "events" / "events.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            event = json.loads(line)
            if event.get("event_type") == "runner_attempt_accepted":
                out[(event.get("payload") or {}).get("node_id")] = {"ref": event["input_ref"],
                                                                     "sha256": event["input_sha256"]}
    return out


def _request_text(run_dir, ref) -> str:
    return "\n".join(m["content"] for m in _verify_blob(run_dir, ref)["messages"])


def i4_round2_conditioning_audit(state, materials, repo_root=ROOT) -> dict:
    """round1_conditioned 的逐项核验（只读）：
    ① 第 2 轮组织段请求的 reader_previous_post = 第 1 轮组织段的 reader_previous_post + 固定连接语 + 该用户 I4 第 1 轮回应原文；
    ② 回应原文哈希与运行状态记录一致；③ 组织段请求不含问卷题干、答案或真值字段；
    ④ 时序：第 2 轮组织段在全部分支第 1 轮回应之后、任何第 2 轮干预之前；
    ⑤ I0/I5 分支的全部已接受请求不含 I4 第 1 轮回应原文，也不含 I4 组织段的任何句子（与证据块逐字相同的句子除外）；
    ⑥ I4/I5 两轮七项配对检查全部为真。"""
    settings = er.line_settings(state["design"])
    if settings["i4_followup_mode"] != "round1_conditioned":
        return {"applicable": False, "i4_followup_mode": settings["i4_followup_mode"],
                "reason": "t1_static：两轮组织段均在 T1 后生成，不读取第 1 轮回应"}
    run_dir = er.resolve_run_dir(state, repo_root)
    accepted, requests = er.load_accepted(run_dir), _accepted_requests(run_dir)
    ienv = state["design"]["intervention_environment"]
    statements = [i["statement"] for part in ("anchor_items", "transfer_items")
                  for i in materials["questionnaire"][part]]
    # 共享核查证据（证据包原文 + 两轮证据块）：I4 组织段若逐字引用其中句子，该句出现在 I5 请求里属正常
    evidence_text = "".join(e["text"] for e in materials["packet"]["evidence"]) + "".join(
        str(v) for v in materials["blocks"].values())
    problems, per_agent = [], {}
    i4_sentences, i4_replies = [], []
    for aid, cond in sorted((state.get("i4_round2_conditioning") or {}).items()):
        r1_node, org1, org2 = f"respond_{ienv}_I4_R1_{aid}", f"organize_{aid}_R1", cond["organize_node"]
        reply = accepted[r1_node]["accepted_raw_text"]
        i4_replies.append(reply)
        posts = {}
        for node in (org1, org2):
            body = _verify_blob(run_dir, requests[node])["messages"][-1]["content"].split(FEEDBACK_MARK, 1)[0]
            posts[node] = json.loads(body)["reader_previous_post"]
            blob = _request_text(run_dir, requests[node])
            leaks = [t for t in LEAK_TOKENS if t in blob] + [s for s in statements if s in blob]
            if leaks:
                problems.append(f"organizer_request_leak:{node}:{leaks[:3]}")
            for r in json.loads(accepted[node]["accepted_raw_text"])["sentences"]:
                i4_sentences.append(r["text"])
        ok_post = posts[org2] == posts[org1] + er.R1_REPLY_JOINER + reply
        ok_sha = cond["round1_reply_sha256"] == er._sha(reply)
        if not ok_post:
            problems.append("round2_post_not_round1_plus_reply:" + aid)
        if not ok_sha:
            problems.append("round1_reply_sha_mismatch:" + aid)
        per_agent[aid] = {"round1_node": r1_node, "organize_node": org2, "round1_reply_chars": len(reply),
                          "round2_post_equals_round1_post_plus_reply": ok_post, "round1_reply_sha256_matches": ok_sha}
    _need(len(per_agent) == state["design"]["n_agents"], "conditioning_agents_incomplete")
    # ④ 时序（按被接受的先后）
    order = [n["node_id"] for n in state["nodes"]]
    pos = {n: i for i, n in enumerate(order)}
    r1 = [pos[n] for n in order if n.startswith(f"respond_{ienv}_") and "_R1_" in n]
    r2 = [pos[n] for n in order if n.startswith(f"respond_{ienv}_") and "_R2_" in n]
    org2_pos = [pos[f"organize_{aid}_R2"] for aid in per_agent]
    timing_ok = bool(r1 and r2) and max(r1) < min(org2_pos) and max(org2_pos) < min(r2)
    if not timing_ok:
        problems.append("round2_organizer_timing_invalid")
    # ⑤ 其他分支不接触 I4 的文字
    shared = [s for s in i4_sentences if s in evidence_text]
    distinctive = [s for s in i4_sentences if s not in evidence_text and len(s) >= 12]
    checked = 0
    for node, ref in requests.items():
        if not any(node.startswith(p) for p in (f"respond_{ienv}_I0_", f"respond_{ienv}_I5_", f"turn_{ienv}_I0_",
                                                f"turn_{ienv}_I5_", f"measure_{ienv}_I0_", f"measure_{ienv}_I5_")):
            continue
        checked += 1
        text = _request_text(run_dir, ref)
        if any(r in text for r in i4_replies):
            problems.append("i4_reply_in_other_branch:" + node)
        if any(s in text for s in distinctive):
            problems.append("i4_organizer_text_in_other_branch:" + node)
    pairs = pair_checks_summary(state)
    if not pairs.get("all_passed"):
        problems.append("pair_checks_failed:" + ",".join(pairs.get("failed", [])[:8]))
    return {"applicable": True, "i4_followup_mode": "round1_conditioned", "verified": not problems,
            "problems": problems, "agents": per_agent, "timing_ok": timing_ok,
            "other_branch_requests_checked": checked, "i4_organizer_sentences": len(i4_sentences),
            "i4_sentences_identical_to_evidence": len(shared), "pair_checks": pairs,
            "execution_sequence": state.get("execution_sequence")}


# ============================================================ 结果文件
def build_line_b_result(state, materials, repo_root=ROOT) -> dict:
    """单个线 B 运行的结果：全量报告、迁移题、互动汇总、传播轨迹核验（不含原文）、I4 第二轮跟进核验与账本对账。"""
    _need(er.line_settings(state["design"])["line"] == "B_interaction", "not_line_b")
    traces = na.extract_propagation_traces(state, repo_root=repo_root, include_text=False)
    return {
        "schema_version": "1.0", "contract": CONTRACT, "run_id": state["run_id"], "status": state["status"],
        "accepted_nodes": state["accepted_nodes"], "planned_calls": er.planned_calls(state["design"]),
        "design": state["design"], "line_settings": state["line_settings"],
        "initial_condition_sha256": state.get("initial_condition_sha256"),
        "verification": state["verification"], "branch_order": state.get("branch_order"),
        "full_run_report": na.full_run_report(state, materials, repo_root),
        "transfer_by_group": transfer_by_group(state, materials),
        "interaction_summary": na.interaction_summary(state, materials),
        "propagation_traces": {k: v for k, v in traces.items() if k != "traces"} | {"traces_without_text": traces["traces"]},
        "i4_round2_conditioning": i4_round2_conditioning_audit(state, materials, repo_root),
        "intervention_pair_checks": pair_checks_summary(state),
        "ledger": ledger_run_totals(state["run_id"], repo_root),
        "next_phase_spent_cny": er.next_phase_spent_cny(repo_root),
        "next_phase_cap_cny": er.NEXT_PHASE_CAP_CNY,
        "review_status": "unreviewed", "formal_eligible": False,
        "note": "描述性结果：8 名模拟用户、1 个独立重复、受试为语言模型；材料与新增发言未经真人审核，不作统计推断"}


def build_line_a_vs_b1(state_a, state_b, materials, repo_root=ROOT) -> dict:
    """步骤 7 线 A 与 B1（定时单帖 + t1_static）的配对对照。"""
    cmp = na.line_comparison_summary(state_a, state_b, materials, repo_root=repo_root)
    paired_arms = [a for a in state_a["design"]["arms"] if a in state_b["design"]["arms"]]
    return {"schema_version": "1.0", "contract": "next_phase_step9_line_a_vs_b1_v1",
            "line_a_run_id": state_a["run_id"], "line_b_run_id": state_b["run_id"],
            "paired_arms": paired_arms,
            "unpaired_line_a_arms": [a for a in state_a["design"]["arms"] if a not in paired_arms],
            **cmp,
            "transfer_by_group": {"A": transfer_by_group(state_a, materials), "B": transfer_by_group(state_b, materials)},
            "review_status": "unreviewed", "formal_eligible": False}


# ============================================================ 互动边核查表
EDGE_FIELDS = ("run_label", "run_id", "interaction_mode", "i4_followup_mode", "interaction_id", "world_label",
               "world_id", "environment", "arm", "phase", "round", "source_phase", "source_round", "receiver_id",
               "receiver_initial_stance", "displayed_candidates", "chosen_slot", "chosen_author_id",
               "source_author_id", "source_author_initial_stance", "source_speech_id", "reply_speech_id",
               "cross_group_scheduled", "cross_group_chosen", "source_rumor_keywords", "reply_rumor_keywords",
               "reply_delivered_next_round", "source_text", "reply_text", "memory_note",
               "fact_check_status", "fact_check_reviewer", "fact_check_note")


def edge_rows(label, state) -> list[dict]:
    d = state["design"]
    stance = {a["agent_id"]: a["initial_stance"]
              for a in scheduling.make_population(d["n_agents"], d["population_seed"])}
    speeches = {e["speech_id"]: e for lab in (state.get("speech_logs") or {}) for e in state["speech_logs"][lab]}
    settings = er.line_settings(d)
    rows = []
    for e in state.get("interaction_edges") or er.build_interaction_edges(state):
        cands = ";".join((f"{c['slot']}={c['author_id']}" if c["slot"] else c["author_id"]) for c in e["candidate_authors"])
        rows.append({
            "run_label": label, "run_id": state["run_id"], "interaction_mode": e["mode"],
            "i4_followup_mode": settings["i4_followup_mode"], "interaction_id": e["interaction_id"],
            "world_label": e["world_label"], "world_id": e["world_id"], "environment": e["environment"],
            "arm": e["arm"] or "", "phase": e["phase"], "round": e["round"], "source_phase": e["source_phase"],
            "source_round": e["source_round"], "receiver_id": e["receiver_id"],
            "receiver_initial_stance": stance[e["receiver_id"]], "displayed_candidates": cands,
            "chosen_slot": e["chosen_slot"] or "", "chosen_author_id": e["chosen_author_id"] or "",
            "source_author_id": e["source_author_id"], "source_author_initial_stance": stance[e["source_author_id"]],
            "source_speech_id": e["source_speech_id"], "reply_speech_id": e["reply_speech_id"],
            "cross_group_scheduled": "" if e["cross_group_scheduled"] is None else e["cross_group_scheduled"],
            "cross_group_chosen": "" if e["cross_group_chosen"] is None else e["cross_group_chosen"],
            "source_rumor_keywords": "、".join(e["source_contains_rumor_keywords"]),
            "reply_rumor_keywords": "、".join(e["contains_rumor_keywords"]),
            "reply_delivered_next_round": len(e.get("reply_delivered_next_round") or []),
            "source_text": speeches[e["source_speech_id"]]["text"], "reply_text": e["reply_text"],
            "memory_note": e["memory_note"],
            "fact_check_status": FACT_CHECK_PENDING, "fact_check_reviewer": "", "fact_check_note": ""})
    return rows


def _csv_bytes(rows):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=list(EDGE_FIELDS), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: (str(v).lower() if isinstance(v, bool) else v) for k, v in row.items()})
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _write_once(path: Path, payload: bytes):
    if path.exists():
        _need(path.read_bytes() == payload, "output_exists_with_different_content:" + path.name)
        return "unchanged"
    with path.open("xb") as fh:
        fh.write(payload)
    return "written"


def build_edges_csv(states: dict) -> bytes:
    rows = []
    for label in sorted(states):
        rows += edge_rows(label, states[label])
    _need(rows, "no_edges")
    return _csv_bytes(rows)


def main(argv):
    if len(argv) == 3:
        states = {"B1": latest_summary(argv[1]), "B2": latest_summary(argv[2])}
    else:
        states = {k: latest_completed_run(p) for k, p in RUN_PREFIXES.items()}
    _need(all(s is not None and s["status"] == "completed" for s in states.values()), "runs_not_completed")
    payload = build_edges_csv(states)
    out = ROOT / OUT_DIR / EDGES_NAME
    print(EDGES_NAME, _write_once(out, payload), len(payload), "bytes",
          {k: len(v.get("interaction_edges") or []) for k, v in states.items()})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
