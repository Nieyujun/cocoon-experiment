"""步骤45：从步骤 7 已有运行只读导出步骤 4/5 对照表（0 次模型调用、0 次联网）。

输入（只读）：
  experiment/next_phase_v1/runs/<RUN_ID>/summary_*.json（最新一份）、checkpoint.jsonl
  experiment/next_phase_v1/results/step7_full_trial_20261201T135317Z.json（用于交叉核对）
输出（只新建；已存在且内容相同则跳过，内容不同则报错，不覆盖）：
  results/step4_exposure_audit.csv
  results/step4_environment_contrasts.json
  results/step5_i4_i5_pair_audit.csv
用法：python scripts/next_phase_export_tables.py
"""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cocoon import closed_world_pilot as cwp, experiment_runner as er, metrics  # noqa: E402
from cocoon import next_phase_materials as npm, scheduling  # noqa: E402

RUN_ID = "np1_s7_neutral_R01_20261201T083406Z"
STEP7_RESULT = "experiment/next_phase_v1/results/step7_full_trial_20261201T135317Z.json"
OUT_DIR = "experiment/next_phase_v1/results"
ARMS = ("I0", "I1", "I2", "I3", "I4", "I5")
METRICS = ("Acc", "BS", "S")


def _need(condition, code):
    if not condition:
        raise ValueError("next_phase_export_tables:" + code)


def load_state(repo_root=ROOT):
    run_dir = Path(repo_root) / er.RUNS_RELATIVE / RUN_ID
    summaries = sorted(run_dir.glob("summary_*.json"))
    _need(summaries, "summary_missing")
    state = json.loads(summaries[-1].read_text(encoding="utf-8"))
    _need(state["status"] == "completed" and state["accepted_nodes"] == 704, "run_not_completed")
    return state, summaries[-1]


# ------------------------------------------------------------------ 步骤 4a：实际曝光检查表
def exposure_rows(state, materials):
    """从已接受的阅读节点（scheduled_card_ids 只在节点被接受后才记入送达）重算每人 48 张卡的实际送达。"""
    meta = {c["card_id"]: c for c in materials["exposure_cards"]}
    stances = {a["agent_id"]: a["initial_stance"]
               for a in scheduling.make_population(state["design"]["n_agents"], state["design"]["population_seed"])}
    delivered = {}
    for n in state["nodes"]:
        if n.get("kind") == "reading_turn" and n.get("phase") == "exposure" and n.get("accepted"):
            key = (n["environment"], n["agent_id"])
            _need(n.get("scheduled_card_ids"), "card_ids_missing:" + n["node_id"])
            delivered.setdefault(key, {})[n["round"]] = n["scheduled_card_ids"]
    rows = []
    for env in ("A", "B", "C", "D"):
        for aid in sorted(stances):
            rounds = delivered[(env, aid)]
            _need(sorted(rounds) == list(range(1, state["design"]["exposure_rounds"] + 1)), "rounds_incomplete")
            ids = [cid for r in sorted(rounds) for cid in rounds[r]]
            stance = stances[aid]
            labels = [meta[c]["stance"] for c in ids]
            counts = {cid: ids.count(cid) for cid in set(ids)}
            row = {"environment": env, "agent_id": aid, "initial_stance": stance, "delivered_cards": len(ids),
                   "same_stance": sum(s == stance for s in labels), "opposite_stance": sum(s == -stance for s in labels),
                   "neutral": sum(s == 0 for s in labels),
                   "misleading": sum(not meta[c]["is_accurate"] for c in ids),
                   "unique_cards": len(counts), "max_repeat": max(counts.values())}
            audit = state["exposure_audit"][env][aid]
            for ours, theirs in (("delivered_cards", "deliveries"), ("same_stance", "same"),
                                 ("opposite_stance", "opposite"), ("neutral", "neutral"),
                                 ("misleading", "misleading"), ("unique_cards", "unique_cards")):
                _need(row[ours] == audit[theirs], f"exposure_mismatch:{env}:{aid}:{ours}")
            em = metrics.exposure_metrics(labels, stance)
            _need(abs(em["Hn"] - audit["Hn"]) < 1e-12 and abs(em["X"] - audit["X"]) < 1e-12, "hn_x_mismatch")
            row.update(Hn=round(audit["Hn"], 6), X=round(audit["X"], 6))
            rows.append(row)
    return rows


# ------------------------------------------------------------------ 步骤 4b：四环境 2×2 对比
def environment_contrasts(score_rows):
    t0 = {r["agent_id"]: r for r in score_rows if r["timepoint"] == "T0"}
    per_env, per_agent = {}, {}
    for env in ("A", "B", "C", "D"):
        t1 = {r["agent_id"]: r for r in score_rows if r["timepoint"] == "T1" and r["environment"] == env}
        _need(set(t1) == set(t0) and len(t0) == 8, "t0_t1_agents_mismatch:" + env)
        per_agent[env] = {aid: {m: t1[aid][m] - t0[aid][m] for m in METRICS} for aid in sorted(t0)}
        per_env[env] = {m: {"T0_mean": sum(t0[a][m] for a in t0) / 8, "T1_mean": sum(t1[a][m] for a in t1) / 8,
                            "change_mean": sum(per_agent[env][a][m] for a in t0) / 8} for m in METRICS}
    contrasts = {}
    for m in METRICS:
        ch = {env: per_env[env][m]["change_mean"] for env in "ABCD"}
        pooled = metrics.exposure_contrasts(ch)
        contrasts[m] = {
            "B_minus_A": ch["B"] - ch["A"], "D_minus_C": ch["D"] - ch["C"],
            "C_minus_A": ch["C"] - ch["A"], "D_minus_B": ch["D"] - ch["B"],
            "interaction_(D-C)-(B-A)": pooled["interaction"],
            "main_effect_homogeneous": pooled["homogeneous"], "main_effect_misinformation": pooled["misinformation"]}
        _need(abs(contrasts[m]["interaction_(D-C)-(B-A)"]
                  - (contrasts[m]["D_minus_C"] - contrasts[m]["B_minus_A"])) < 1e-12, "interaction_check")
    return per_env, per_agent, contrasts


def _round(value):
    return round(value, 6) if isinstance(value, float) else value


def contrasts_document(state, score_rows):
    per_env, per_agent, contrasts = environment_contrasts(score_rows)
    return {
        "schema_version": "1.0", "source_run_id": state["run_id"], "source_result": STEP7_RESULT,
        "generated_by": "scripts/next_phase_export_tables.py（只读，0 次模型调用）",
        "field_notes": {
            "Acc": "8 道锚题正确率（%），p_true ≥ 0.5 判为“真”",
            "BS": "8 道锚题 Brier 分数，越低越好",
            "S": "锚题高信心错误率（%）：8 道锚题中答错且把握 ≥ 0.8 的占比（cocoon.metrics.score_answers）",
            "change_mean": "8 名模拟用户 T1 − T0 的均值；T0 为四组共用的同一次测量",
            "B_minus_A": "多元条件下，错误信息带来的变化差",
            "D_minus_C": "同质条件下，错误信息带来的变化差",
            "C_minus_A": "无错误信息时，同质相对多元的变化差",
            "D_minus_B": "含错误信息时，同质相对多元的变化差",
            "interaction_(D-C)-(B-A)": "同质是否放大错误信息的影响（cocoon.metrics.exposure_contrasts 的 interaction）；正值表示同质下错误信息效应更大（对 Acc 而言负值表示更大的下降被放大）",
            "main_effect_homogeneous": "((C+D)−(A+B))/2",
            "main_effect_misinformation": "((B+D)−(A+C))/2"},
        "boundary": "1 个情境 × 8 名模拟用户 × 1 个重复；受试为 mimo-v2.6-flash；材料未经人审；只作描述，不作统计推断",
        "environment_means": {env: {m: {k: _round(v) for k, v in vals.items()} for m, vals in d.items()}
                              for env, d in per_env.items()},
        "per_agent_change": {env: {aid: {m: _round(v) for m, v in d.items()} for aid, d in agents.items()}
                             for env, agents in per_agent.items()},
        "contrasts": {m: {k: _round(v) for k, v in d.items()} for m, d in contrasts.items()},
        "formal_eligible": False, "review_status": state["review_status"]}


# ------------------------------------------------------------------ 步骤 5：I4/I5 逐条对照
_EVIDENCE_ID = re.compile(r"（(XL_E\d{2}(?:、XL_E\d{2})*)）")


def _ids(text):
    return sorted({i for group in _EVIDENCE_ID.findall(text) for i in group.split("、")})


def pair_rows(state, accepted):
    """I4 组织段取自检查点中已接受的模型原文，按 v1 冻结规则确定性重建 I4/I5 可见文本与七项配对检查，
    并核对重建文本的 SHA-256 与运行时记录一致。"""
    v1 = cwp.build_closed_world_materials()
    texts = state["intervention_texts"]
    rows = []
    for aid in sorted(texts["I4"]):
        for r in npm.INTERVENTION_ROUNDS:
            node = accepted[f"organize_{aid}_R{r}"]
            value, error, _ = cwp._organizer_validator(v1, r)(node["accepted_raw_text"])
            _need(error is None, f"organizer_revalidation_failed:{aid}:R{r}")
            paired = value[r]
            rec4, rec5 = texts["I4"][aid][str(r)], texts["I5"][aid][str(r)]
            _need(paired["pair"]["I4"]["visible_text_sha256"] == rec4["visible_text_sha256"], "i4_sha_mismatch")
            _need(paired["pair"]["I5"]["visible_text_sha256"] == rec5["visible_text_sha256"], "i5_sha_mismatch")
            checks = rec4["pair_checks"]
            _need(checks == rec5["pair_checks"], "pair_checks_differ_between_arms")
            _need({k: checks[k] for k in checks} == {k: paired["checks"][k] for k in checks}, "pair_checks_rebuild")
            round_ids = sorted(e[0] for e in cwp.EVIDENCE if e[1] == r)
            row = {"agent_id": aid, "round": r}
            for arm in ARMS:
                row[f"{arm}_chars"] = texts[arm][aid][str(r)]["char_count"]
            row.update({
                "I4_char_count": rec4["char_count"], "I5_char_count": rec5["char_count"],
                "I4_additional_chars": rec4["additional_chars"], "I5_additional_chars": rec5["additional_chars"],
                "length_diff_pct": round(100 * checks["total_difference_ratio"], 4),
                "additional_diff_pct": round(100 * checks["additional_difference_ratio"], 4),
                "round_evidence_ids": "、".join(round_ids),
                "I4_cited_evidence_ids": "、".join(_ids(paired["pair"]["I4"]["additional_text"])),
                "I5_evidence_ids": "、".join(_ids(paired["pair"]["I5"]["additional_text"])),
                "evidence_equal": checks["evidence_equal"], "source_equal": checks["source_equal"],
                "length_matched": checks["length_matched"], "dose_within_range": checks["dose_within_range"],
                "response_equal": checks["response_equal"], "assembly_valid": checks["assembly_valid"],
                "text_sha256_rebuild_matches": True})
            rows.append(row)
    return rows


# ------------------------------------------------------------------ 写出
def _csv_bytes(rows):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: (str(v).lower() if isinstance(v, bool) else v) for k, v in row.items()})
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _write_once(path: Path, payload: bytes):
    if path.exists():
        _need(path.read_bytes() == payload, "output_exists_with_different_content:" + path.name)
        return "unchanged"
    with path.open("xb") as fh:
        fh.write(payload)
    return "written"


def build_outputs(repo_root=ROOT):
    state, summary_path = load_state(repo_root)
    materials = npm.build_materials()
    accepted = er.load_accepted(er.resolve_run_dir(state, repo_root))
    step7 = json.loads((Path(repo_root) / STEP7_RESULT).read_text(encoding="utf-8"))
    _need(step7["run_id"] == state["run_id"], "step7_run_mismatch")
    score_rows = er.score_rows(state, materials)
    _need(score_rows == step7["score_rows"], "score_rows_differ_from_step7_result")
    _need(state["exposure_audit"] == step7["exposure_audit"], "exposure_audit_differs_from_step7_result")
    return {
        "step4_exposure_audit.csv": _csv_bytes(exposure_rows(state, materials)),
        "step4_environment_contrasts.json": _json_bytes(contrasts_document(state, score_rows)),
        "step5_i4_i5_pair_audit.csv": _csv_bytes(pair_rows(state, accepted)),
    }, summary_path


def main():
    outputs, summary_path = build_outputs()
    out_dir = ROOT / OUT_DIR
    for name, payload in outputs.items():
        print(name, _write_once(out_dir / name, payload), len(payload), "bytes")
    print("source_summary", summary_path.relative_to(ROOT).as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
