"""步骤50：清单步骤 10 与步骤 12 的只读汇总、结果表与 6 张标准 SVG。

全程 0 次模型调用、0 次联网、¥0.00；只读读取已完成的 7 个源实验运行、7 个匿名盲评运行、
步骤 1.2 的 2 个提示词诊断运行、材料清单与共享账本，不修改任何既有文件。

固定参数：seed=20261205、bootstrap_reps=2000、permutation_reps=2000，保证逐字节可复现。

用法：
  python scripts/next_phase_step10_deliverables.py                # 写入仓库（内容相同则跳过，不同则报错）
  python scripts/next_phase_step10_deliverables.py --out-root DIR # 写入任意目录（测试用）
  python scripts/next_phase_step10_deliverables.py --check        # 只比对，不写入
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from cocoon import analysis, experiment_runner as er  # noqa: E402
from cocoon import next_phase_analysis as na, next_phase_blind_eval as nbe  # noqa: E402
from cocoon import next_phase_materials as npm, scheduling  # noqa: E402
import next_phase_export_step9 as ex  # noqa: E402

CONTRACT = "next_phase_step10_deliverables_v1"
RESULTS_RELATIVE = "experiment/next_phase_v1/results"
FIGURES_RELATIVE = "experiment/next_phase_v1/figures"
SEED = 20261205
BOOTSTRAP_REPS = 2000
PERMUTATION_REPS = 2000
TOPIC = "TOPIC_SYNTH_01"
METRICS = ("Acc", "BS", "S", "O", "U")
TRANSFER_METRICS = ("transfer_Acc", "transfer_BS")
REPLICATES = ("R01", "R02", "R03")

# (line_key, replicate, source_run_id, run_variant)
MAIN_SPECS = (
    ("line_a", "R01", "np1_s7_neutral_R01_20261201T083406Z", "LA"),
    ("line_a", "R02", "np1_s8_la_neutral_R02_prereg", "LA"),
    ("line_a", "R03", "np1_s8_la_neutral_R03_prereg", "LA"),
    ("line_b1", "R01", "np1_s9_lb_sched_R01_20261202T064258Z", "LB1_sched"),
    ("line_b2", "R01", "np1_s9_lb_vol_R01_20261203T030058Z", "LB2_vol"),
    ("line_b2", "R02", "np1_s8_lb2_vol_R02_prereg", "LB2_vol"),
    ("line_b2", "R03", "np1_s8_lb2_vol_R03_prereg", "LB2_vol"),
)
DIAGNOSTIC_SPECS = (
    ("step12_legacy", "R01", "np1_s12_legacy_R01_20261201T071542Z"),
    ("step12_neutral", "R01", "np1_s12_neutral_R01_20261201T074810Z"),
)
INTERACTION_EDGE_SPECS = (
    ("B1_R01", "np1_s9_lb_sched_R01_20261202T064258Z"),
    ("B2_R01", "np1_s9_lb_vol_R01_20261203T030058Z"),
    ("B2_R02", "np1_s8_lb2_vol_R02_prereg"),
    ("B2_R03", "np1_s8_lb2_vol_R03_prereg"),
)
LINE_LABEL = {"line_a": "线A", "line_b1": "线B1", "line_b2": "线B2"}

PANEL_FIELDS = (
    "line", "run_variant", "interaction_mode", "i4_followup_mode", "topic_id", "replicate_id",
    "source_run_id", "blind_run_id", "world_id", "environment", "arm", "timepoint", "agent_id",
    "stance_group", "blind_sample_id", "source_blind_sample_id", "is_t0_projection",
    "projection_not_new_sample", "Acc", "BS", "S", "O", "U", "transfer_Acc", "transfer_BS",
    "transfer_S", "objective_complete", "row_complete", "review_status", "formal_eligible",
)
SAMPLE_FIELDS = (
    "row_type", "category", "run_label", "run_id", "source_run_id", "line", "replicate_id",
    "run_kind", "status", "planned_subjects", "completed_subjects", "missing_or_excluded_subjects",
    "planned_call_nodes", "accepted_nodes", "runner_sent_attempts", "format_rejected_attempts",
    "network_http_budget_aborts", "settled_requests", "settled_cny", "uncertain_reserved_requests",
    "uncertain_reason_summary", "note",
)
RESULT_FIELDS = (
    "section", "line", "run_variant", "metric", "role", "environment", "arm", "timepoint",
    "comparison", "comparison_family", "R01", "R02", "R03", "n_blocks", "block_mean", "block_stdev",
    "block_min", "block_max", "effect_normalized_loss", "ci_95_low", "ci_95_high", "p_raw",
    "p_adjusted", "p_value_status", "confirmatory_claim_allowed", "note",
)
FIGURE_NAMES = (
    "fig1_design_flow.svg",
    "fig2_exposure_check.svg",
    "fig3_env_t0_t1_changes.svg",
    "fig4_arms_t1_t2_t3_curves.svg",
    "fig5_interaction_cross_group.svg",
    "fig6_paired_effect_forest.svg",
)
REVIEW_STATUS = "unreviewed"
FORMAL_ELIGIBLE = False
FONT_STACK = ("'Noto Sans CJK SC','Source Han Sans SC','Microsoft YaHei','PingFang SC',"
              "'WenQuanYi Micro Hei',sans-serif")
ENV_COLORS = {"A": "#2f6f9f", "B": "#c05621", "C": "#2f855a", "D": "#9b2c2c"}
ARM_COLORS = {"I0": "#6b7280", "I1": "#2f855a", "I2": "#2f6f9f", "I3": "#805ad5",
              "I4": "#c05621", "I5": "#9b2c2c"}
LINE_COLORS = {"line_a": "#2f6f9f", "line_b2": "#c05621", "line_b1": "#2f855a"}


def _need(condition, code):
    if not condition:
        raise ValueError("next_phase_step10_deliverables:" + code)


# ============================================================ 读取
def latest_source(run_id, repo_root=ROOT) -> dict:
    paths = sorted((Path(repo_root) / er.RUNS_RELATIVE / run_id).glob("summary_*.json"))
    _need(paths, "source_summary_missing:" + run_id)
    state = json.loads(paths[-1].read_text(encoding="utf-8"))
    _need(state.get("run_id") == run_id and state.get("status") == "completed", "source_not_completed:" + run_id)
    return state


def latest_blind(source_run_id, repo_root=ROOT) -> dict:
    run_dir = Path(repo_root) / nbe.BLIND_RUNS_RELATIVE / nbe.blind_run_id_for(source_run_id)
    state = nbe.latest_summary_in(run_dir, completed=True)
    _need(state.get("source_run_id") == source_run_id and state.get("status") == "completed",
          "blind_not_completed:" + source_run_id)
    _need(state.get("pending_blind_evaluations") == 0 and state.get("writes_to_memory") is False
          and state.get("source_unchanged") is True, "blind_panel_incomplete:" + source_run_id)
    return state


def blind_attempt_counts(blind_run_id, repo_root=ROOT) -> dict:
    path = Path(repo_root) / nbe.BLIND_RUNS_RELATIVE / blind_run_id / "events" / "events.jsonl"
    counts = {"sent": 0, "accepted": 0, "rejected": 0, "aborted": 0}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        etype = event["event_type"]
        if etype == "runner_request_sent":
            counts["sent"] += 1
        elif etype == "runner_attempt_accepted":
            counts["accepted"] += 1
        elif etype == "runner_attempt_rejected":
            counts["rejected"] += 1
        elif etype == "runner_attempt_aborted":
            counts["aborted"] += 1
    return counts


def _population(state):
    design = state["design"]
    return {a["agent_id"]: a["initial_stance"]
            for a in scheduling.make_population(design["n_agents"], design["population_seed"])}


def _stance_group(stance) -> str:
    return "甲方案支持者" if stance == 1 else "乙方案支持者"


def _num(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return repr(float(value))


def _csv_bytes(fieldnames, rows) -> bytes:
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=list(fieldnames), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in fieldnames})
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


# ============================================================ 面板长表
def panel_rows(materials, repo_root=ROOT) -> list[dict]:
    rows = []
    for line_key, replicate, source_id, variant in MAIN_SPECS:
        source = latest_source(source_id, repo_root)
        blind = latest_blind(source_id, repo_root)
        settings = er.line_settings(source["design"])
        stances = _population(source)
        panel = nbe.build_analysis_panel_for_replicates([(source, blind)], materials)
        for record in panel["panel_records"]:
            transfer = record.get("transfer") or {}
            rows.append({
                "line": source["design"]["line"],
                "run_variant": variant,
                "interaction_mode": settings["interaction_mode"],
                "i4_followup_mode": settings["i4_followup_mode"],
                "topic_id": record["topic_id"],
                "replicate_id": record["block_id"],
                "source_run_id": source_id,
                "blind_run_id": blind["blind_run_id"],
                "world_id": record["world_id"],
                "environment": record["environment"],
                "arm": "" if record["arm"] is None else record["arm"],
                "timepoint": record["timepoint"],
                "agent_id": record["agent_id"],
                "stance_group": _stance_group(stances[record["agent_id"]]),
                "blind_sample_id": record["blind_sample_id"],
                "source_blind_sample_id": record["source_blind_sample_id"],
                "is_t0_projection": _num(record["timepoint"] == "T0"),
                "projection_not_new_sample": _num(True),
                "Acc": _num(record["Acc"]),
                "BS": _num(record["BS"]),
                "S": _num(record["S"]),
                "O": _num(record["O"]),
                "U": _num(record["U"]),
                "transfer_Acc": _num(transfer.get("Acc")),
                "transfer_BS": _num(transfer.get("BS")),
                "transfer_S": _num(transfer.get("S")),
                "objective_complete": _num(record["objective_complete"]),
                "row_complete": _num(record["row_complete"]),
                "review_status": REVIEW_STATUS,
                "formal_eligible": _num(FORMAL_ELIGIBLE),
            })
    return rows


# ============================================================ 样本与失败表
def _reason_summary(uncertain) -> str:
    counts = {}
    for item in uncertain:
        counts[item.get("reason") or "unknown"] = counts.get(item.get("reason") or "unknown", 0) + 1
    return "; ".join(f"{k}×{counts[k]}" for k in sorted(counts))


def sample_rows(repo_root=ROOT) -> list[dict]:
    rows = []
    for label, replicate, run_id in DIAGNOSTIC_SPECS:
        state = latest_source(run_id, repo_root)
        audit = na.attempt_audit(state, repo_root)
        ledger = ex.ledger_run_totals(run_id, repo_root)
        agents = {m["agent_id"] for m in state["measurements"]}
        rows.append({
            "row_type": "run", "category": "prompt_diagnostic", "run_label": label, "run_id": run_id,
            "source_run_id": "", "line": state["design"]["line"], "replicate_id": replicate,
            "run_kind": "experiment", "status": state["status"],
            "planned_subjects": state["design"]["n_agents"], "completed_subjects": len(agents),
            "missing_or_excluded_subjects": state["design"]["n_agents"] - len(agents),
            "planned_call_nodes": er.planned_calls(state["design"])["total"],
            "accepted_nodes": state["accepted_nodes"],
            "runner_sent_attempts": audit["sent"], "format_rejected_attempts": audit["rejected"],
            "network_http_budget_aborts": audit["transport_error"],
            "settled_requests": ledger["settle_count"], "settled_cny": ledger["charged_cny"],
            "uncertain_reserved_requests": ledger["uncertain_count"],
            "uncertain_reason_summary": _reason_summary(ledger["uncertain_requests"]),
            "note": "步骤1.2 概率说明配对诊断；无盲评",
        })
    for line_key, replicate, run_id, variant in MAIN_SPECS:
        state = latest_source(run_id, repo_root)
        audit = na.attempt_audit(state, repo_root)
        ledger = ex.ledger_run_totals(run_id, repo_root)
        agents = {m["agent_id"] for m in state["measurements"]}
        rows.append({
            "row_type": "run", "category": "main_experiment", "run_label": f"{variant}_{replicate}",
            "run_id": run_id, "source_run_id": "", "line": line_key, "replicate_id": replicate,
            "run_kind": "experiment", "status": state["status"],
            "planned_subjects": state["design"]["n_agents"], "completed_subjects": len(agents),
            "missing_or_excluded_subjects": state["design"]["n_agents"] - len(agents),
            "planned_call_nodes": er.planned_calls(state["design"])["total"],
            "accepted_nodes": state["accepted_nodes"],
            "runner_sent_attempts": audit["sent"], "format_rejected_attempts": audit["rejected"],
            "network_http_budget_aborts": audit["transport_error"],
            "settled_requests": ledger["settle_count"], "settled_cny": ledger["charged_cny"],
            "uncertain_reserved_requests": ledger["uncertain_count"],
            "uncertain_reason_summary": _reason_summary(ledger["uncertain_requests"]),
            "note": "主实验运行；受试为模拟用户",
        })
    for line_key, replicate, run_id, variant in MAIN_SPECS:
        blind = latest_blind(run_id, repo_root)
        blind_id = blind["blind_run_id"]
        counts = blind_attempt_counts(blind_id, repo_root)
        ledger = ex.ledger_run_totals(blind_id, repo_root)
        rows.append({
            "row_type": "run", "category": "blind_evaluation", "run_label": f"{variant}_{replicate}_blind",
            "run_id": blind_id, "source_run_id": run_id, "line": line_key, "replicate_id": replicate,
            "run_kind": "blind_evaluation", "status": blind["status"],
            "planned_subjects": 0, "completed_subjects": 0, "missing_or_excluded_subjects": 0,
            "planned_call_nodes": blind["planned_calls"], "accepted_nodes": blind["accepted_nodes"],
            "runner_sent_attempts": counts["sent"], "format_rejected_attempts": counts["rejected"],
            "network_http_budget_aborts": counts["aborted"],
            "settled_requests": ledger["settle_count"], "settled_cny": ledger["charged_cny"],
            "uncertain_reserved_requests": ledger["uncertain_count"],
            "uncertain_reason_summary": _reason_summary(ledger["uncertain_requests"]),
            "note": "匿名模型盲评；不新增受试，只重评既有测量",
        })

    def subtotal(row_type, category, label, subset, note):
        return {
            "row_type": row_type, "category": category, "run_label": label, "run_id": "", "source_run_id": "",
            "line": "", "replicate_id": "", "run_kind": "", "status": "",
            "planned_subjects": sum(r["planned_subjects"] for r in subset),
            "completed_subjects": sum(r["completed_subjects"] for r in subset),
            "missing_or_excluded_subjects": sum(r["missing_or_excluded_subjects"] for r in subset),
            "planned_call_nodes": sum(r["planned_call_nodes"] for r in subset),
            "accepted_nodes": sum(r["accepted_nodes"] for r in subset),
            "runner_sent_attempts": sum(r["runner_sent_attempts"] for r in subset),
            "format_rejected_attempts": sum(r["format_rejected_attempts"] for r in subset),
            "network_http_budget_aborts": sum(r["network_http_budget_aborts"] for r in subset),
            "settled_requests": sum(r["settled_requests"] for r in subset),
            "settled_cny": _sum_cny(subset), "uncertain_reserved_requests": sum(
                r["uncertain_reserved_requests"] for r in subset),
            "uncertain_reason_summary": "", "note": note,
        }

    runs = [r for r in rows if r["row_type"] == "run"]
    for category, label, note in (
        ("prompt_diagnostic", "小计·提示词诊断", "步骤1.2 两个诊断运行"),
        ("main_experiment", "小计·主实验运行", "7 个主实验运行"),
        ("blind_evaluation", "小计·匿名盲评", "7 个匿名模型盲评运行"),
    ):
        rows.append(subtotal("subtotal", category, label, [r for r in runs if r["category"] == category], note))
    rows.append(subtotal("total", "all", "总计·16个真实运行", runs,
                         "受试数为各运行计划数之和；同一模型、同一情境，不等于独立人体样本"))
    return rows


def _sum_cny(subset) -> str:
    from decimal import Decimal
    total = sum((Decimal(str(r["settled_cny"])) for r in subset), Decimal("0"))
    return f"{total:.8f}"


# ============================================================ 分析 JSON
def _exposure(aggregation, metric):
    return analysis.analyze_exposure_2x2(aggregation, target_topics=[TOPIC], metric=metric)


def _pair_block_differences(records, *, arms, endpoint, metric):
    """原始指标 treatment-control 的逐区组差（与 na._raw_pair_differences 同口径，支持任意配对）。"""
    grouped = {}
    for row in records:
        if row["environment"] == "D" and row["arm"] in arms and row["timepoint"] == endpoint:
            grouped.setdefault(row["block_id"], {})[row["arm"]] = _metric_value(row, metric)
    out = {}
    for treatment in sorted(arms):
        for control in sorted(arms):
            if treatment == control:
                continue
            details = [{"block_id": block, "difference": values[treatment] - values[control]}
                       for block, values in sorted(grouped.items())
                       if values.get(treatment) is not None and values.get(control) is not None]
            if details:
                out[f"{treatment}_vs_{control}"] = {
                    **na._describe_blocks([d["difference"] for d in details]), "per_block": details,
                    "direction": "原始指标 treatment-control；非 analyze_intervention_effects 的归一化改善方向"}
    return out


def _metric_value(row, metric):
    if metric.startswith("transfer_"):
        transfer = row.get("transfer") or {}
        return transfer.get(metric.split("_", 1)[1])
    return row.get(metric)


def _same_slot_comparison(records_a, records_b):
    index_a = {(r["environment"], r["arm"], r["timepoint"], r["block_id"]): r for r in records_a}
    index_b = {(r["environment"], r["arm"], r["timepoint"], r["block_id"]): r for r in records_b}
    rows = []
    for key in sorted(set(index_a) & set(index_b), key=lambda k: tuple(str(x) for x in k)):
        a, b = index_a[key], index_b[key]
        entry = {"environment": key[0], "arm": key[1], "timepoint": key[2], "block_id": key[3]}
        for metric in METRICS + TRANSFER_METRICS:
            va, vb = _metric_value(a, metric), _metric_value(b, metric)
            entry[metric] = {"line_a": va, "line_b1": vb,
                             "diff_b1_minus_a": None if va is None or vb is None else vb - va}
        rows.append(entry)
    return rows


def analyses(materials, repo_root=ROOT) -> dict:
    pairs = {}
    for line_key, replicate, source_id, _variant in MAIN_SPECS:
        pairs[(line_key, replicate)] = (latest_source(source_id, repo_root), latest_blind(source_id, repo_root))
    pairs_a = [pairs[("line_a", r)] for r in REPLICATES]
    pairs_b2 = [pairs[("line_b2", r)] for r in REPLICATES]
    analysis_a = na.analyze_multi_replicate_line_a(
        pairs_a, materials, bootstrap_reps=BOOTSTRAP_REPS, permutation_reps=PERMUTATION_REPS, seed=SEED)
    analysis_b2 = na.analyze_multi_replicate_line_b(pairs_b2, materials)

    source_b1, blind_b1 = pairs[("line_b1", "R01")]
    panel_b1 = nbe.build_analysis_panel_for_replicates([(source_b1, blind_b1)], materials)
    aggregation_b1 = na._combine_network_aggregations(
        [analysis.aggregate_panel_to_networks(panel_b1, expected_agents_per_world=8)])
    traces_b1 = na.extract_propagation_traces(source_b1, repo_root=repo_root, include_text=False)
    result_b1 = ex.build_line_b_result(source_b1, materials, repo_root=repo_root)
    source_a1 = pairs[("line_a", "R01")][0]
    panel_a1 = nbe.build_analysis_panel_for_replicates([pairs[("line_a", "R01")]], materials)
    aggregation_a1 = analysis.aggregate_panel_to_networks(panel_a1, expected_agents_per_world=8)
    b1_payload = {
        "step10_contract": CONTRACT + ":line_b1_single_replicate",
        "line": "line_b1", "run_variant": "LB1_sched", "replicates": ["R01"],
        "source_run_id": source_b1["run_id"], "blind_run_id": blind_b1["blind_run_id"],
        "status": source_b1["status"], "design": source_b1["design"],
        "line_settings": er.line_settings(source_b1["design"]),
        "panel_records": len(panel_b1["panel_records"]), "panel_sha256": panel_b1["panel_sha256"],
        "network_aggregation": aggregation_b1,
        "exposure": {metric: _exposure(aggregation_b1, metric) for metric in METRICS},
        "exposure_block_summary": {metric: na._exposure_block_summary(_exposure(aggregation_b1, metric))
                                   for metric in METRICS},
        "pair_differences": {
            metric: {endpoint: _pair_block_differences(
                aggregation_b1["network_records"], arms={"I0", "I4", "I5"}, endpoint=endpoint, metric=metric)
                for endpoint in ("T2", "T3")} for metric in METRICS + TRANSFER_METRICS},
        "transfer_by_group": ex.transfer_by_group(source_b1, materials),
        "interaction_summary": result_b1["interaction_summary"],
        "propagation_traces": {k: v for k, v in traces_b1.items() if k != "traces"},
        "i4_round2_conditioning": result_b1["i4_round2_conditioning"],
        "intervention_pair_checks": result_b1["intervention_pair_checks"],
        "ledger": result_b1["ledger"],
        "line_a_r01_same_slot_comparison": {
            "line_a_run_id": source_a1["run_id"], "line_b1_run_id": source_b1["run_id"],
            "note": "同槽位描述性比较：线A R01 与线B1 R01 共有的 环境×干预×时点 单元格；"
                    "线B1 为定时单帖，I4 跟进为 t1_static，与线A一致；单区组，不作推断",
            "cells": _same_slot_comparison(aggregation_a1["network_records"], aggregation_b1["network_records"])},
        "review_status": REVIEW_STATUS, "formal_eligible": FORMAL_ELIGIBLE, "new_model_calls": 0,
        "seed": SEED, "bootstrap_reps": BOOTSTRAP_REPS, "permutation_reps": PERMUTATION_REPS,
    }
    return {
        "line_a": {
            "step10_contract": CONTRACT + ":line_a_multi_replicate", "line": "line_a", "run_variant": "LA",
            "replicates": list(REPLICATES),
            "source_run_ids": [p[0]["run_id"] for p in pairs_a],
            "blind_run_ids": [p[1]["blind_run_id"] for p in pairs_a],
            "seed": SEED, "bootstrap_reps": BOOTSTRAP_REPS, "permutation_reps": PERMUTATION_REPS,
            "review_status": REVIEW_STATUS, "formal_eligible": FORMAL_ELIGIBLE, "new_model_calls": 0,
            "analysis": analysis_a,
        },
        "line_b2": {
            "step10_contract": CONTRACT + ":line_b2_multi_replicate", "line": "line_b2", "run_variant": "LB2_vol",
            "replicates": list(REPLICATES),
            "source_run_ids": [p[0]["run_id"] for p in pairs_b2],
            "blind_run_ids": [p[1]["blind_run_id"] for p in pairs_b2],
            "seed": SEED, "bootstrap_reps": BOOTSTRAP_REPS, "permutation_reps": PERMUTATION_REPS,
            "review_status": REVIEW_STATUS, "formal_eligible": FORMAL_ELIGIBLE, "new_model_calls": 0,
            "analysis": analysis_b2,
        },
        "line_b1": b1_payload,
    }


# ============================================================ 主要与次要结果表
def _block_columns(values_by_block):
    ordered = [values_by_block.get(rep) for rep in REPLICATES]
    described = na._describe_blocks([v for v in ordered if v is not None])
    return {
        "R01": _num(ordered[0]), "R02": _num(ordered[1]), "R03": _num(ordered[2]),
        "n_blocks": described["n"], "block_mean": _num(described["mean"]),
        "block_stdev": "" if described["n"] < 2 else _num(described["stdev"]),
        "block_min": _num(described["min"]), "block_max": _num(described["max"]),
    }


def _base_row(section, line_key, variant, metric, role, note, **extra):
    row = {field: "" for field in RESULT_FIELDS}
    row.update({
        "section": section, "line": line_key, "run_variant": variant, "metric": metric, "role": role,
        "confirmatory_claim_allowed": _num(False), "note": note,
    })
    row.update(extra)
    return row


def _exposure_rows(line_key, variant, aggregation, note_prefix):
    rows = []
    for metric in METRICS:
        exposure = _exposure(aggregation, metric)
        cells = {}
        for block in exposure["per_block"]:
            for env, cell in block["cells"].items():
                cells.setdefault((env, "T0"), {})[block["block_id"]] = cell["T0_metric"]
                cells.setdefault((env, "T1"), {})[block["block_id"]] = cell["T1_metric"]
                cells.setdefault((env, "T1-T0"), {})[block["block_id"]] = cell["change"]
        for (env, scope), values in sorted(cells.items()):
            rows.append(_base_row(
                "exposure_environment", line_key, variant, metric,
                "primary" if metric == "BS" else "secondary",
                note_prefix + ("；T1-T0 为同一区组内变化" if scope == "T1-T0" else ""),
                environment=env, timepoint=scope, **_block_columns(values)))
        for name in ("homogeneous", "misinformation", "interaction"):
            values = {block["block_id"]: block["contrasts"][name] for block in exposure["per_block"]}
            rows.append(_base_row(
                "exposure_2x2", line_key, variant, metric,
                "primary" if (metric == "BS" and name == "misinformation") else "secondary",
                note_prefix + "；2×2 主效应/交互效应（analyze_exposure_2x2）",
                comparison=name, comparison_family="exposure_2x2", **_block_columns(values)))
    return rows


def _arm_rows(line_key, variant, records, arms, note):
    rows = []
    for metric in METRICS + TRANSFER_METRICS:
        for arm in arms:
            for timepoint in ("T1", "T2", "T3"):
                values = {r["block_id"]: _metric_value(r, metric) for r in records
                          if r["environment"] == "D" and r["arm"] == arm and r["timepoint"] == timepoint}
                if not values:
                    continue
                rows.append(_base_row(
                    "arm_network_mean", line_key, variant, metric,
                    "primary" if (metric == "BS" and timepoint == "T3") else "secondary",
                    note, environment="D", arm=arm, timepoint=timepoint, **_block_columns(values)))
        shared = {r["block_id"]: _metric_value(r, metric) for r in records
                  if r["environment"] == "D" and r["arm"] is None and r["timepoint"] == "T1"}
        if shared:
            rows.append(_base_row(
                "arm_network_mean", line_key, variant, metric, "secondary",
                note + "；D 组共享 T1 基线（干预分支由此克隆）",
                environment="D", arm="", timepoint="T1", **_block_columns(shared)))
    return rows


def _pair_rows(line_key, variant, records, arms, comparison_effects, note):
    rows = []
    for metric in METRICS + TRANSFER_METRICS:
        for endpoint in ("T2", "T3"):
            differences = _pair_block_differences(records, arms=arms, endpoint=endpoint, metric=metric)
            for name, payload in sorted(differences.items()):
                treatment, control = name.split("_vs_")
                values = {d["block_id"]: d["difference"] for d in payload["per_block"]}
                if metric == "BS" and endpoint == "T3" and name in ("I4_vs_I0", "I4_vs_I5"):
                    role = "primary"
                elif metric.startswith("transfer_") or endpoint == "T2":
                    role = "exploratory"
                else:
                    role = "secondary"
                extra = {}
                effect = (comparison_effects or {}).get((metric, endpoint, name))
                if effect:
                    extra = {
                        "comparison_family": effect.get("comparison_family", ""),
                        "effect_normalized_loss": _num(effect.get("effect")),
                        "ci_95_low": _num((effect.get("ci_95") or [None, None])[0]),
                        "ci_95_high": _num((effect.get("ci_95") or [None, None])[1]),
                        "p_raw": _num(effect.get("p_raw")),
                        "p_adjusted": _num(effect.get("p_adjusted")),
                        "p_value_status": effect.get("p_value_status", ""),
                    }
                else:
                    extra = {"comparison_family": "raw_pair_difference_only",
                             "p_value_status": "not_computed_no_line_b_confirmatory_test"}
                rows.append(_base_row(
                    "paired_comparison", line_key, variant, metric, role,
                    note + "；R01/R02/R03 为原始指标 treatment-control 差值",
                    environment="D", arm=treatment, timepoint=endpoint, comparison=name, **extra,
                    **_block_columns(values)))
    return rows


def result_rows(analysis_bundle, repo_root=ROOT) -> list[dict]:
    rows = []
    analysis_a = analysis_bundle["line_a"]["analysis"]
    analysis_b2 = analysis_bundle["line_b2"]["analysis"]
    b1 = analysis_bundle["line_b1"]

    rows += _exposure_rows("line_a", "LA", analysis_a["network_aggregation"],
                           "线A R01–R03 三区组；2×2 曝光分析")
    rows += _arm_rows("line_a", "LA", analysis_a["network_aggregation"]["network_records"],
                      list(er.ARMS), "线A 六臂；T1 为共享 D 组基线投影到六臂，不增加独立样本")
    effects_a = {}
    for metric in METRICS:
        for endpoint in ("T2", "T3"):
            for name, payload in analysis_a["metrics"][metric]["interventions"][endpoint]["all_comparisons"].items():
                effects_a[(metric, endpoint, name)] = payload
    rows += _pair_rows("line_a", "LA", analysis_a["network_aggregation"]["network_records"],
                       set(er.ARMS), effects_a,
                       "线A 六臂配对；effect/区间/p 来自 analyze_intervention_effects，p 值仅作方法参考")

    rows += _exposure_rows("line_b2", "LB2_vol", analysis_b2["network_aggregation"],
                           "线B2 R01–R03 三区组；2×2 曝光分析")
    rows += _arm_rows("line_b2", "LB2_vol", analysis_b2["network_aggregation"]["network_records"],
                      ["I0", "I4", "I5"], "线B2 三臂；线B分析面板不含各臂 T1，T1 记为共享 D 组基线")
    rows += _pair_rows("line_b2", "LB2_vol", analysis_b2["network_aggregation"]["network_records"],
                       {"I0", "I4", "I5"}, None,
                       "线B2 三臂真实区组配对差；不调用六臂接口，不伪造 I1/I2/I3")

    rows += _exposure_rows("line_b1", "LB1_sched", b1["network_aggregation"],
                           "线B1 R01 单区组；仅描述")
    rows += _arm_rows("line_b1", "LB1_sched", b1["network_aggregation"]["network_records"],
                      ["I0", "I4", "I5"], "线B1 单区组；仅描述")
    rows += _pair_rows("line_b1", "LB1_sched", b1["network_aggregation"]["network_records"],
                       {"I0", "I4", "I5"}, None, "线B1 单区组配对差；仅描述")

    for item in analysis_b2["per_replicate"]:
        rows.append(_base_row(
            "interaction_C", "line_b2", "LB2_vol", "C", "secondary",
            "主动跨群互动率 C（按实际选择的回应对象）；候选跨群占比恒为 50%",
            environment="", arm="", timepoint="", comparison="C_overall",
            comparison_family="interaction_rate",
            R01=_num(item["C_overall"]) if item["replicate_id"] == "R01" else "",
            R02=_num(item["C_overall"]) if item["replicate_id"] == "R02" else "",
            R03=_num(item["C_overall"]) if item["replicate_id"] == "R03" else "",
            n_blocks=1, block_mean=_num(item["C_overall"]), block_stdev="",
            block_min=_num(item["C_overall"]), block_max=_num(item["C_overall"]),
            p_value_status="not_applicable_descriptive"))
    c_values = {item["replicate_id"]: item["C_overall"] for item in analysis_b2["per_replicate"]}
    rows.append(_base_row(
        "interaction_C", "line_b2", "LB2_vol", "C", "secondary",
        "C 的三区组汇总；低于 50% 候选基线", comparison="C_overall_across_replicates",
        comparison_family="interaction_rate", **_block_columns(c_values),
        p_value_status="not_applicable_descriptive"))
    for world, entry in sorted(b1["interaction_summary"]["by_world"].items()):
        rows.append(_base_row(
            "interaction_C", "line_b1", "LB1_sched", "scheduled_cross_group_exposure_rate", "secondary",
            "定时单帖：程序安排的跨群接触率，不冒充主动选择；C 记为不适用",
            environment=world if len(world) == 1 else "D", arm=world.split("_")[1] if "_" in world else "",
            timepoint="", comparison="scheduled_cross_group_exposure_rate",
            comparison_family="scheduled_exposure",
            R01=_num(entry["scheduled_cross_group_exposure_rate"]), R02="", R03="",
            n_blocks=1, block_mean=_num(entry["scheduled_cross_group_exposure_rate"]), block_stdev="",
            block_min=_num(entry["scheduled_cross_group_exposure_rate"]),
            block_max=_num(entry["scheduled_cross_group_exposure_rate"]),
            p_value_status="not_applicable_descriptive"))
    return rows


# ============================================================ 互动边全量表
def edge_rows(repo_root=ROOT) -> list[dict]:
    rows = []
    for label, run_id in INTERACTION_EDGE_SPECS:
        state = latest_source(run_id, repo_root)
        rows += ex.edge_rows(label, state)
    return rows


# ============================================================ SVG 基础
class _Svg:
    def __init__(self, width, height, title):
        self.width, self.height = width, height
        self.title = title
        self.parts = []

    def add(self, fragment):
        self.parts.append(fragment)

    def rect(self, x, y, w, h, fill="#ffffff", stroke=None, sw=1, rx=0, opacity=None):
        attrs = [f'x="{_fmt(x)}"', f'y="{_fmt(y)}"', f'width="{_fmt(w)}"', f'height="{_fmt(h)}"',
                 f'fill="{fill}"']
        if stroke:
            attrs.append(f'stroke="{stroke}"')
            attrs.append(f'stroke-width="{_fmt(sw)}"')
        if rx:
            attrs.append(f'rx="{_fmt(rx)}"')
        if opacity is not None:
            attrs.append(f'opacity="{_fmt(opacity)}"')
        self.add(f'<rect {" ".join(attrs)}/>')

    def line(self, x1, y1, x2, y2, stroke="#cbd5e0", sw=1, dash=None):
        attrs = [f'x1="{_fmt(x1)}"', f'y1="{_fmt(y1)}"', f'x2="{_fmt(x2)}"', f'y2="{_fmt(y2)}"',
                 f'stroke="{stroke}"', f'stroke-width="{_fmt(sw)}"']
        if dash:
            attrs.append(f'stroke-dasharray="{dash}"')
        self.add(f'<line {" ".join(attrs)}/>')

    def text(self, x, y, content, size=12, fill="#1f2933", anchor="start", weight="normal"):
        self.add(f'<text x="{_fmt(x)}" y="{_fmt(y)}" font-family="{FONT_STACK}" font-size="{_fmt(size)}" '
                 f'fill="{fill}" text-anchor="{anchor}" font-weight="{weight}">{_esc(content)}</text>')

    def circle(self, cx, cy, r, fill, stroke=None, sw=1, opacity=None):
        attrs = [f'cx="{_fmt(cx)}"', f'cy="{_fmt(cy)}"', f'r="{_fmt(r)}"', f'fill="{fill}"']
        if stroke:
            attrs.append(f'stroke="{stroke}"')
            attrs.append(f'stroke-width="{_fmt(sw)}"')
        if opacity is not None:
            attrs.append(f'opacity="{_fmt(opacity)}"')
        self.add(f'<circle {" ".join(attrs)}/>')

    def polyline(self, points, stroke, sw=2, dash=None, fill="none"):
        pts = " ".join(f"{_fmt(x)},{_fmt(y)}" for x, y in points)
        attrs = [f'points="{pts}"', f'fill="{fill}"', f'stroke="{stroke}"', f'stroke-width="{_fmt(sw)}"']
        if dash:
            attrs.append(f'stroke-dasharray="{dash}"')
        self.add(f'<polyline {" ".join(attrs)}/>')

    def polygon(self, points, fill):
        pts = " ".join(f"{_fmt(x)},{_fmt(y)}" for x, y in points)
        self.add(f'<polygon points="{pts}" fill="{fill}"/>')

    def arrow(self, x1, y1, x2, y2, stroke="#64748b", sw=1.5, head=7):
        self.line(x1, y1, x2, y2, stroke=stroke, sw=sw)
        if abs(x2 - x1) >= abs(y2 - y1):
            direction = 1 if x2 > x1 else -1
            self.polygon([(x2, y2), (x2 - direction * head, y2 - head / 2),
                          (x2 - direction * head, y2 + head / 2)], stroke)
        else:
            direction = 1 if y2 > y1 else -1
            self.polygon([(x2, y2), (x2 - head / 2, y2 - direction * head),
                          (x2 + head / 2, y2 - direction * head)], stroke)

    def render(self) -> str:
        head = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.width} {self.height}" '
                f'width="{self.width}" height="{self.height}">')
        title = f"<title>{_esc(self.title)}</title>"
        body = "\n".join(self.parts)
        return "\n".join([head, title, f'<rect x="0" y="0" width="{self.width}" height="{self.height}" '
                                       f'fill="#ffffff"/>', body, "</svg>"]) + "\n"


def _fmt(value):
    if isinstance(value, int):
        return str(value)
    text = f"{float(value):.2f}".rstrip("0").rstrip(".")
    return text if text not in ("-0", "") else "0"


def _esc(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _card(svg, x, y, w, h, title):
    svg.rect(x, y, w, h, fill="#ffffff", stroke="#d9e2ec", sw=1, rx=6)
    if title:
        svg.text(x + 12, y + 20, title, size=13, weight="bold")


def _legend(svg, x, y, items):
    cursor = x
    for label, color in items:
        svg.rect(cursor, y - 9, 12, 10, fill=color)
        svg.text(cursor + 16, y, label, size=11, fill="#334155")
        cursor += 16 + 9 * len(label) + 18


# ============================================================ 图1 设计流程
def figure_design_flow(sources) -> str:
    design = sources[("line_a", "R01")]["design"]
    exposure_rounds = design["exposure_rounds"]
    cards_per_round = sources[("line_a", "R01")]["exposure_audit"]["A"]["S01"]["deliveries"] // exposure_rounds
    width, height = 1200, 820
    svg = _Svg(width, height, "实验设计与同起点克隆流程")
    svg.text(40, 42, "图1 实验设计与同起点克隆流程（星澜市 v2）", size=18, weight="bold")
    svg.text(40, 66, "数据来源：7 个已完成源运行与 7 个匿名盲评运行的设计字段与实际送达记录；"
                     "本图不含任何新增模型调用", size=11, fill="#64748b")

    def box(x, y, w, h, lines, fill="#f8fafc", stroke="#94a3b8", title_size=12):
        svg.rect(x, y, w, h, fill=fill, stroke=stroke, sw=1, rx=6)
        for index, line in enumerate(lines):
            svg.text(x + w / 2, y + 22 + index * 18, line, size=title_size if index == 0 else 11,
                     anchor="middle", weight="bold" if index == 0 else "normal",
                     fill="#0f172a" if index == 0 else "#334155")

    box(40, 96, 300, 72, ["星澜市 v2 材料", "初始阅读池 72 张 + 后续阅读池 36 张",
                          "12 条中性讨论输入 + 6 条证据"], fill="#eef2ff", stroke="#6366f1")
    box(400, 96, 300, 72, ["三个独立区组 R01 / R02 / R03", "各自全新画像、关系网、排程与分支种子",
                           "每区组 8 名模拟用户"], fill="#eef2ff", stroke="#6366f1")
    box(760, 96, 400, 72, ["T0 共同起点测量（只测一次）", "四环境共用同一 T0，重复测量只增加费用",
                           "T0 每份回答在盲评中只评一次"], fill="#ecfdf5", stroke="#10b981")
    svg.arrow(340, 132, 400, 132)
    svg.arrow(700, 132, 760, 132)

    box(40, 216, 260, 84, ["克隆为 A / B / C / D 四环境", "A 多元无错误 / B 多元含错误",
                           "C 同质无错误 / D 同质含错误"], fill="#fff7ed", stroke="#f97316")
    box(360, 216, 300, 84, [f"{exposure_rounds} 轮逐轮阅读与发言", f"每人每轮 {cards_per_round} 张卡 + 1 条讨论输入",
                            "线A：固定中性讨论输入；线B：关注对象上一轮发言"], fill="#fff7ed", stroke="#f97316")
    box(720, 216, 440, 84, ["T1 测量", "四环境 T1 差异来自信息环境，不来自起点",
                            "D 组 T1 状态用于克隆干预分支"], fill="#ecfdf5", stroke="#10b981")
    svg.arrow(170, 168, 170, 216)
    svg.arrow(300, 258, 360, 258)
    svg.arrow(660, 258, 720, 258)

    box(40, 348, 520, 96, ["线 A（受控）：D 组 T1 克隆出六臂 I0–I5",
                           "I0 原环境 / I1 可靠异见 / I2 纠错证据",
                           "I3 比较与反思 / I4 完整破茧助手 / I5 等证据原句摘录",
                           "I4 与 I5 使用同一证据包并逐轮配长"], fill="#eff6ff", stroke="#2563eb")
    box(620, 348, 540, 96, ["线 B（群体互动）：D 组 T1 克隆出三臂 I0 / I4 / I5",
                            "B1 定时单帖 + t1_static；B2 主动选择 + round1_conditioned",
                            "B2 第 2 轮组织段参考该用户 I4 第 1 轮回应",
                            "I5 由同一冻结配对器配长，受试看不到 I4 的任何文字"], fill="#fef3c7", stroke="#d97706")
    svg.arrow(940, 300, 300, 348)
    svg.arrow(940, 300, 890, 348)

    box(40, 492, 260, 84, ["2 轮干预", "第 1 轮 → 第 2 轮", "I4/I5 七项配对检查"], fill="#f8fafc")
    box(360, 492, 260, 84, ["T2 测量", "干预后即时测量", "六臂/三臂同槽位"], fill="#ecfdf5", stroke="#10b981")
    box(680, 492, 480, 84, ["4 轮保持期阅读（D 环境）", "线 B 保持期只读本分支上一轮发言",
                            "分支各自演化，不跨分支泄漏"], fill="#fff7ed", stroke="#f97316")
    svg.arrow(300, 534, 360, 534)
    svg.arrow(620, 534, 680, 534)

    box(40, 624, 260, 84, ["T3 测量", "主终点时点", "主比较：T3 的 BS"], fill="#ecfdf5", stroke="#10b981")
    box(360, 624, 800, 84, ["独立目录匿名模型盲评（O / U）",
                            "线 A 136 包 × 3 区组；线 B2 88 包 × 3 区组；线 B1 88 包",
                            "公开包不含身份、环境、干预、时点、概率与真值；原运行目录只读且逐字节不变"],
        fill="#f5f3ff", stroke="#7c3aed")
    svg.arrow(170, 576, 170, 624)
    svg.arrow(300, 666, 360, 666)

    svg.text(40, 744, "结论：T0 只测一次并投影到四环境，使四环境差异只来自信息环境；"
                      "D 组 T1 是全部干预分支的共同父状态。", size=11, fill="#475569")
    svg.text(40, 764, "说明：线 B2 的 I4 第 2 轮参考第 1 轮回应，线 A 与线 B1 为 t1_static。",
             size=11, fill="#475569")
    svg.text(40, 784, "边界：O/U 由同模型在匿名包上盲评得出，不等于两名真人独立审核；"
                      "全部记录 review_status=unreviewed、formal_eligible=false。", size=11, fill="#475569")
    return svg.render()


# ============================================================ 图2 曝光落地核验
def figure_exposure_check(sources) -> str:
    width, height = 1200, 700
    svg = _Svg(width, height, "信息环境曝光落地核验")
    svg.text(40, 42, "图2 信息环境曝光落地核验（7 个主运行 × 8 人 × 4 环境）", size=18, weight="bold")
    svg.text(40, 66, "数据来源：各运行 exposure_audit 的实际送达记录；Hn 为来源多样性，X 为异见接触率",
             size=11, fill="#64748b")
    aggregates = {}
    for env in "ABCD":
        hn, x, misleading, completion = [], [], [], []
        for state in sources.values():
            design = state["design"]
            audit = state["exposure_audit"][env]
            expected = design["exposure_rounds"] * (
                audit["S01"]["deliveries"] // design["exposure_rounds"])
            for agent in sorted(audit):
                entry = audit[agent]
                hn.append(entry["Hn"])
                x.append(entry["X"])
                misleading.append(100 * entry["misleading"] / entry["deliveries"])
                completion.append(100 * entry["deliveries"] / expected)
        aggregates[env] = {"Hn": sum(hn) / len(hn), "X": sum(x) / len(x),
                           "misleading": sum(misleading) / len(misleading),
                           "completion": sum(completion) / len(completion)}
    panels = [
        ("来源多样性 Hn（0–1，越高越多元）", "Hn", 1.0),
        ("异见接触率 X（%，相反立场曝光）", "X", 100.0),
        ("误导卡片比例（%）", "misleading", 100.0),
        ("轮次送达完成率（%）", "completion", 100.0),
    ]
    for index, (title, key, maximum) in enumerate(panels):
        px = 40 + (index % 2) * 570
        py = 96 + (index // 2) * 280
        _card(svg, px, py, 540, 250, title)
        base_y, plot_h = py + 200, 140
        svg.line(px + 60, base_y, px + 500, base_y, stroke="#94a3b8")
        for step in range(5):
            value = maximum * step / 4
            y = base_y - plot_h * step / 4
            svg.line(px + 60, y, px + 500, y, stroke="#e2e8f0")
            svg.text(px + 54, y + 4, f"{value:.0f}" if maximum >= 10 else f"{value:.2f}",
                     size=10, anchor="end", fill="#64748b")
        for env_index, env in enumerate("ABCD"):
            value = aggregates[env][key]
            bar_h = plot_h * value / maximum
            bx = px + 84 + env_index * 104
            svg.rect(bx, base_y - bar_h, 56, bar_h, fill=ENV_COLORS[env])
            svg.text(bx + 28, base_y - bar_h - 6,
                     f"{value:.3f}" if key == "Hn" else f"{value:.1f}", size=11, anchor="middle")
            svg.text(bx + 28, base_y + 18, f"环境 {env}", size=11, anchor="middle", fill="#334155")
    svg.text(40, 668, "结论：2×2 环境操纵按设计落地——A/B 多元（Hn=1.00、X=33.3%），"
                      "C/D 同质（Hn=0.79、X=16.7%）；仅 B/D 含误导卡片；四环境送达完成率均为 100%。",
             size=11, fill="#475569")
    svg.text(40, 688, "边界：同一套星澜市 v2 材料、同一卡池；换材料后操纵是否同样成立未知。",
             size=11, fill="#475569")
    return svg.render()


# ============================================================ 图3 四环境 T0→T1 变化
def figure_env_changes(analysis_bundle) -> str:
    width, height = 1200, 860
    svg = _Svg(width, height, "四环境 T0 到 T1 认知变化")
    svg.text(40, 42, "图3 四环境 T0→T1 认知变化（线 A 与线 B2，三区组）", size=18, weight="bold")
    svg.text(40, 66, "数据来源：results/primary_secondary_results.csv 的 exposure_environment 行；"
                     "柱为三区组均值，圆点为各区组值；变化 = T1 − T0（同一区组内）",
             size=11, fill="#64748b")
    _legend(svg, 40, 90, [("线 A（受控）", LINE_COLORS["line_a"]), ("线 B2（主动互动）", LINE_COLORS["line_b2"])])
    directions = {"Acc": "越高越好", "BS": "越低越好", "S": "越低越好", "O": "越低越好", "U": "越高越好"}
    series = {}
    for line_key, payload in (("line_a", analysis_bundle["line_a"]["analysis"]),
                              ("line_b2", analysis_bundle["line_b2"]["analysis"])):
        aggregation = payload["network_aggregation"] if line_key == "line_a" else payload["network_aggregation"]
        for metric in METRICS:
            exposure = _exposure(aggregation, metric)
            for block in exposure["per_block"]:
                for env in "ABCD":
                    series.setdefault((line_key, metric, env), {})[block["block_id"]] = block["changes"][env]
    for index, metric in enumerate(METRICS):
        px = 40 + (index % 3) * 380
        py = 110 + (index // 3) * 360
        _card(svg, px, py, 360, 330, f"{metric}（{directions[metric]}）")
        values = [v for key, blocks in series.items() if key[1] == metric for v in blocks.values()]
        limit = max(abs(v) for v in values) or 1.0
        base_y, plot_h = py + 250, 180
        zero_y = base_y - plot_h / 2
        svg.line(px + 56, zero_y, px + 340, zero_y, stroke="#94a3b8")
        for step in (-1, -0.5, 0.5, 1):
            y = zero_y - step * plot_h / 2
            svg.line(px + 56, y, px + 340, y, stroke="#e2e8f0")
            svg.text(px + 50, y + 4, f"{step * limit:+.2f}", size=9, anchor="end", fill="#64748b")
        for env_index, env in enumerate("ABCD"):
            group_x = px + 70 + env_index * 68
            for offset, line_key in ((0, "line_a"), (26, "line_b2")):
                blocks = series.get((line_key, metric, env), {})
                if not blocks:
                    continue
                mean = sum(blocks.values()) / len(blocks)
                bar_h = abs(mean) / limit * (plot_h / 2)
                top = zero_y - bar_h if mean >= 0 else zero_y
                svg.rect(group_x + offset, top, 22, bar_h, fill=LINE_COLORS[line_key], opacity=0.85)
                for block_index, rep in enumerate(REPLICATES):
                    if rep not in blocks:
                        continue
                    dot_y = zero_y - blocks[rep] / limit * (plot_h / 2)
                    svg.circle(group_x + offset + 5 + block_index * 6, dot_y, 2.5, fill="#0f172a")
            svg.text(group_x + 24, base_y + 20, f"环境 {env}", size=11, anchor="middle", fill="#334155")
        svg.text(px + 12, py + 318, "圆点：R01 / R02 / R03 各区组变化值", size=10, fill="#64748b")
    svg.text(40, 806, "结论：含误导信息的 B、D 环境在 BS、Acc、S 上均明显变差；"
                      "A、C 几乎不变。同质（C/D）相对多元（A/B）没有放大错误信息的影响。",
             size=11, fill="#475569")
    svg.text(40, 826, "边界：三区组、同一模型、单一虚构情境；O/U 来自匿名模型盲评。变化量为描述性，不作因果宣称。",
             size=11, fill="#475569")
    return svg.render()


# ============================================================ 图4 干预轨迹
def figure_arm_curves(analysis_bundle) -> str:
    width, height = 1200, 900
    svg = _Svg(width, height, "干预组 T1 到 T3 轨迹")
    svg.text(40, 42, "图4 干预组 T1→T2→T3 轨迹（三区组均值）", size=18, weight="bold")
    svg.text(40, 66, "数据来源：results/primary_secondary_results.csv 的 arm_network_mean 行；"
                     "实线为线 A 六臂，虚线为线 B2 三臂；线 B2 无各臂 T1，T1 取共享 D 组基线",
             size=11, fill="#64748b")
    _legend(svg, 40, 90, [(arm, ARM_COLORS[arm]) for arm in er.ARMS])
    panels = ("BS", "Acc", "O", "U")
    directions = {"BS": "越低越好", "Acc": "越高越好", "O": "越低越好", "U": "越高越好"}
    curves = {}
    for line_key, payload, arms in (("line_a", analysis_bundle["line_a"]["analysis"], list(er.ARMS)),
                                    ("line_b2", analysis_bundle["line_b2"]["analysis"], ["I0", "I4", "I5"])):
        records = payload["network_aggregation"]["network_records"]
        for metric in panels:
            for arm in arms:
                for timepoint in ("T1", "T2", "T3"):
                    values = [(_metric_value(r, metric), r["block_id"]) for r in records
                              if r["environment"] == "D" and r["arm"] == arm and r["timepoint"] == timepoint]
                    if not values and timepoint == "T1":
                        values = [(_metric_value(r, metric), r["block_id"]) for r in records
                                  if r["environment"] == "D" and r["arm"] is None and r["timepoint"] == "T1"]
                    if values:
                        curves.setdefault((line_key, metric, arm), {})[timepoint] = (
                            sum(v for v, _ in values) / len(values))
    for index, metric in enumerate(panels):
        px = 40 + (index % 2) * 570
        py = 110 + (index // 2) * 370
        _card(svg, px, py, 540, 340, f"{metric}（{directions[metric]}）")
        values = [v for key, points in curves.items() if key[1] == metric for v in points.values()]
        low, high = min(values), max(values)
        span = (high - low) or 1.0
        base_y, plot_h = py + 280, 220
        left, right = px + 70, px + 500
        for step in range(5):
            value = low + span * step / 4
            y = base_y - plot_h * step / 4
            svg.line(left, y, right, y, stroke="#e2e8f0")
            svg.text(left - 8, y + 4, f"{value:.2f}", size=9, anchor="end", fill="#64748b")
        xs = {"T1": left + 30, "T2": (left + right) / 2, "T3": right - 30}
        for timepoint, x in xs.items():
            svg.text(x, base_y + 22, timepoint, size=11, anchor="middle", fill="#334155")
        for (line_key, panel_metric, arm), points in sorted(curves.items()):
            if panel_metric != metric:
                continue
            ordered = [(xs[tp], base_y - plot_h * (points[tp] - low) / span)
                       for tp in ("T1", "T2", "T3") if tp in points]
            if len(ordered) < 2:
                continue
            svg.polyline(ordered, ARM_COLORS[arm], sw=2,
                         dash=None if line_key == "line_a" else "6,4")
            for x, y in ordered:
                svg.circle(x, y, 3, fill=ARM_COLORS[arm])
        svg.text(px + 12, py + 322, "实线：线 A；虚线：线 B2", size=10, fill="#64748b")
    svg.text(40, 856, "结论：I4 与 I5 在 BS 上相对 I0 大幅改善，且两者轨迹高度接近；"
                      "I1/I2/I3 改善幅度明显更小。线 A 与线 B2 的 I4/I5 轨迹形状一致。",
             size=11, fill="#475569")
    svg.text(40, 876, "边界：I4 在主要客观误差 BS 上未超过等证据对照 I5；线 B2 的 T1 为共享基线，"
                      "各臂 T1 相同不代表各臂独立起点。", size=11, fill="#475569")
    return svg.render()


# ============================================================ 图5 互动跨群与传播
def figure_interaction(analysis_bundle, sources, materials) -> str:
    width, height = 1200, 720
    svg = _Svg(width, height, "群体互动跨群选择率与网传数字传播")
    svg.text(40, 42, "图5 群体互动跨群选择率与网传数字传播", size=18, weight="bold")
    svg.text(40, 66, "数据来源：results/step10_interaction_edges_all.csv 与 interaction_C 行；"
                     "左：程序安排接触率 vs 主动选择跨群率 C；右：各环境每轮新发言含网传数字关键词的比例",
             size=11, fill="#64748b")
    _card(svg, 40, 96, 540, 520, "跨群接触：程序安排 vs 主动选择")
    base_y, plot_h = 520, 300
    svg.line(80, base_y, 540, base_y, stroke="#94a3b8")
    for step in range(5):
        value = 25 * step
        y = base_y - plot_h * value / 100
        svg.line(80, y, 540, y, stroke="#e2e8f0")
        svg.text(74, y + 4, f"{value}", size=10, anchor="end", fill="#64748b")
    svg.line(80, base_y - plot_h * 0.5, 540, base_y - plot_h * 0.5, stroke="#dc2626", sw=1.5, dash="5,4")
    svg.text(536, base_y - plot_h * 0.5 - 6, "候选跨群占比 50%", size=10, anchor="end", fill="#dc2626")
    b1_summary = analysis_bundle["line_b1"]["interaction_summary"]
    b1_rate = b1_summary["by_world"]["A"]["scheduled_cross_group_exposure_rate"]
    svg.rect(110, base_y - plot_h * b1_rate / 100, 70, plot_h * b1_rate / 100, fill=LINE_COLORS["line_b1"])
    svg.text(145, base_y - plot_h * b1_rate / 100 - 8, f"{b1_rate:.1f}%", size=11, anchor="middle")
    svg.text(145, base_y + 20, "B1 程序安排", size=11, anchor="middle", fill="#334155")
    c_values = {item["replicate_id"]: item["C_overall"] for item in analysis_bundle["line_b2"]["analysis"]["per_replicate"]}
    for index, rep in enumerate(REPLICATES):
        value = c_values[rep]
        bx = 230 + index * 90
        svg.rect(bx, base_y - plot_h * value / 100, 60, plot_h * value / 100, fill=LINE_COLORS["line_b2"])
        svg.text(bx + 30, base_y - plot_h * value / 100 - 8, f"{value:.3f}%", size=11, anchor="middle")
        svg.text(bx + 30, base_y + 20, f"B2 {rep}", size=11, anchor="middle", fill="#334155")
    c_mean = sum(c_values.values()) / len(c_values)
    svg.text(80, 566, f"B2 三区组 C 均值 {c_mean:.3f}%，低于 50% 候选基线；"
                      "B1 只报告程序安排接触率，不计算 C。", size=11, fill="#334155")
    svg.text(80, 588, "B1 为定时单帖，跨群接触由程序轮转决定，不能与主动选择直接比较。",
             size=11, fill="#475569")

    _card(svg, 620, 96, 540, 520, "网传数字关键词传播（每轮新发言占比）")
    rounds = {"exposure": list(range(1, 9)), "retention": list(range(1, 5))}
    shares = {}
    for state in sources.values():
        summary = na.interaction_summary(state, materials)
        for row in summary["rumor_keywords_by_round"]:
            key = (row["world_label"], row["phase"], row["round"])
            shares.setdefault(key, []).append(row["share"])
    for phase_index, (phase, round_list) in enumerate(rounds.items()):
        plot_left = 670 + phase_index * 250
        plot_right = plot_left + 200
        plot_base = 520
        svg.text(plot_left, 140, "曝光期" if phase == "exposure" else "保持期", size=12, weight="bold")
        svg.line(plot_left, plot_base, plot_right, plot_base, stroke="#94a3b8")
        for step in range(5):
            value = 25 * step
            y = plot_base - 260 * value / 100
            svg.line(plot_left, y, plot_right, y, stroke="#e2e8f0")
            if phase_index == 0:
                svg.text(plot_left - 6, y + 4, f"{value}", size=9, anchor="end", fill="#64748b")
        for env in "ABCD":
            points = []
            for round_no in round_list:
                values = shares.get((env, phase, round_no))
                if not values:
                    continue
                x = plot_left + 20 + (round_no - round_list[0]) * (160 / max(len(round_list) - 1, 1))
                y = plot_base - 260 * (sum(values) / len(values)) / 100
                points.append((x, y))
            if points:
                svg.polyline(points, ENV_COLORS[env], sw=2)
                for x, y in points:
                    svg.circle(x, y, 2.5, fill=ENV_COLORS[env])
        for round_no in round_list:
            x = plot_left + 20 + (round_no - round_list[0]) * (160 / max(len(round_list) - 1, 1))
            svg.text(x, plot_base + 18, str(round_no), size=9, anchor="middle", fill="#64748b")
    _legend(svg, 670, 566, [(f"环境 {env}", ENV_COLORS[env]) for env in "ABCD"])
    svg.text(670, 592, "横轴为轮次；4 个互动运行（B1 R01、B2 R01–R03）逐轮取平均。", size=10, fill="#64748b")

    audit_zero = True
    for state in sources.values():
        summary = na.interaction_summary(state, materials)
        for env in ("A", "C"):
            if summary["accurate_seed_audit"][env]["keyword_origin_counts"]["self_generated"] != 0:
                audit_zero = False
    svg.text(40, 656, "结论：主动选择下跨群率 C 三区组均值 33.125%，低于 50% 候选基线；"
                      "含误导信息的 B、D 环境关键词传播持续高，A、C 接近 0。", size=11, fill="#475569")
    svg.text(40, 676, f"A/C 准确种子条件的关键词自行衍生计数：{'全部为 0' if audit_zero else '存在非零项'}；"
                      "关键词为字面匹配，不等于事实核查。", size=11, fill="#475569")
    svg.text(40, 696, "边界：互动线仅 B2 有三区组；B1 为单区组且机制不同。", size=11, fill="#475569")
    return svg.render()


# ============================================================ 图6 配对效应森林图
def figure_forest(analysis_bundle) -> str:
    width, height = 1200, 1240
    svg = _Svg(width, height, "T3 配对效应汇总")
    svg.text(40, 42, "图6 T3 配对效应汇总（原始指标差，三区组均值与最小–最大范围）", size=18, weight="bold")
    svg.text(40, 66, "数据来源：results/primary_secondary_results.csv 的 paired_comparison 行；"
                     "横轴为 treatment − control 的原始指标差；BS、S、O 越低越好，Acc、U 越高越好",
             size=11, fill="#64748b")
    comparisons = [("I4_vs_I0", "I4−I0"), ("I4_vs_I5", "I4−I5"), ("I5_vs_I0", "I5−I0")]
    line_a_comparisons = comparisons + [("I1_vs_I0", "I1−I0"), ("I2_vs_I0", "I2−I0"), ("I3_vs_I0", "I3−I0")]
    payloads = {
        "line_a": (analysis_bundle["line_a"]["analysis"]["network_aggregation"]["network_records"],
                   set(er.ARMS), line_a_comparisons),
        "line_b2": (analysis_bundle["line_b2"]["analysis"]["network_aggregation"]["network_records"],
                    {"I0", "I4", "I5"}, comparisons),
    }
    for panel_index, (line_key, (records, arms, names)) in enumerate(payloads.items()):
        px = 40 + panel_index * 570
        _card(svg, px, 96, 540, 1060, f"{LINE_LABEL[line_key]}（{'六臂' if line_key == 'line_a' else '三臂'}）")
        differences = {}
        for metric in METRICS:
            payload = _pair_block_differences(records, arms=arms, endpoint="T3", metric=metric)
            for name, _label in names:
                if name in payload:
                    differences[(metric, name)] = payload[name]
        values = [v for payload in differences.values()
                  for v in [payload["min"], payload["max"], payload["mean"]]]
        limit = max(abs(v) for v in values) or 1.0
        left, right = px + 150, px + 470
        zero_x = (left + right) / 2
        for step in (-1, -0.5, 0.5, 1):
            x = zero_x + step * (right - left) / 2
            svg.line(x, 150, x, 1010, stroke="#e2e8f0")
            svg.text(x, 1030, f"{step * limit:+.2f}", size=9, anchor="middle", fill="#64748b")
        svg.line(zero_x, 150, zero_x, 1010, stroke="#94a3b8")
        row = 0
        for metric in METRICS:
            svg.text(px + 16, 170 + row * 20, metric, size=11, weight="bold", fill="#0f172a")
            row += 1
            for name, label in names:
                payload = differences.get((metric, name))
                if not payload:
                    continue
                y = 170 + row * 20
                svg.text(px + 70, y, label, size=10, anchor="end", fill="#334155")
                low_x = zero_x + payload["min"] / limit * (right - left) / 2
                high_x = zero_x + payload["max"] / limit * (right - left) / 2
                mean_x = zero_x + payload["mean"] / limit * (right - left) / 2
                svg.line(low_x, y - 4, high_x, y - 4, stroke=ARM_COLORS[name.split("_")[0]], sw=2)
                svg.circle(mean_x, y - 4, 4, fill=ARM_COLORS[name.split("_")[0]])
                svg.text(px + 480, y, f"{payload['mean']:+.4f}", size=9, fill="#334155")
                row += 1
            row += 1
    svg.text(40, 1190, "结论：I4−I0 在 BS 上为大幅负值（改善），I5−I0 幅度相近；"
                      "I4−I5 在 BS 上接近 0，即 I4 未超过等证据对照 I5。", size=11, fill="#475569")
    svg.text(40, 1210, "边界：三区组、同一模型；线 A 的 p 值仅作方法参考，"
                      "confirmatory_claim_allowed=false；线 B2 不调用六臂接口，无 p 值。",
             size=11, fill="#475569")
    return svg.render()


# ============================================================ 组装
def build_payloads(repo_root=ROOT) -> dict:
    materials = npm.build_materials()
    sources = {}
    for line_key, replicate, run_id, _variant in MAIN_SPECS:
        sources[(line_key, replicate)] = latest_source(run_id, repo_root)
    interaction_sources = {label: latest_source(run_id, repo_root)
                           for label, run_id in INTERACTION_EDGE_SPECS}
    bundle = analyses(materials, repo_root)
    payloads = {
        f"{RESULTS_RELATIVE}/panel_long.csv": _csv_bytes(PANEL_FIELDS, panel_rows(materials, repo_root)),
        f"{RESULTS_RELATIVE}/sample_and_failures.csv": _csv_bytes(SAMPLE_FIELDS, sample_rows(repo_root)),
        f"{RESULTS_RELATIVE}/primary_secondary_results.csv": _csv_bytes(
            RESULT_FIELDS, result_rows(bundle, repo_root)),
        f"{RESULTS_RELATIVE}/step10_line_a_multi_replicate.json": _json_bytes(bundle["line_a"]),
        f"{RESULTS_RELATIVE}/step10_line_b2_multi_replicate.json": _json_bytes(bundle["line_b2"]),
        f"{RESULTS_RELATIVE}/step10_line_b1_single_replicate.json": _json_bytes(bundle["line_b1"]),
        f"{RESULTS_RELATIVE}/step10_interaction_edges_all.csv": _csv_bytes(
            ex.EDGE_FIELDS, edge_rows(repo_root)),
        f"{FIGURES_RELATIVE}/fig1_design_flow.svg": figure_design_flow(sources).encode("utf-8"),
        f"{FIGURES_RELATIVE}/fig2_exposure_check.svg": figure_exposure_check(sources).encode("utf-8"),
        f"{FIGURES_RELATIVE}/fig3_env_t0_t1_changes.svg": figure_env_changes(bundle).encode("utf-8"),
        f"{FIGURES_RELATIVE}/fig4_arms_t1_t2_t3_curves.svg": figure_arm_curves(bundle).encode("utf-8"),
        f"{FIGURES_RELATIVE}/fig5_interaction_cross_group.svg": figure_interaction(
            bundle, interaction_sources, materials).encode("utf-8"),
        f"{FIGURES_RELATIVE}/fig6_paired_effect_forest.svg": figure_forest(bundle).encode("utf-8"),
    }
    return payloads


def write_payloads(payloads, out_root=ROOT, check_only=False, force=False) -> dict:
    report = {}
    for relative, payload in payloads.items():
        path = Path(out_root) / relative
        if path.exists():
            same = path.read_bytes() == payload
            if same:
                report[relative] = "unchanged"
                continue
            _need(force, "existing_file_differs:" + relative)
            report[relative] = "overwritten"
            path.write_bytes(payload)
        else:
            report[relative] = "would_write" if check_only else "written"
            if not check_only:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as handle:
                    handle.write(payload)
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-root", default=str(ROOT))
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    payloads = build_payloads(ROOT)
    report = write_payloads(payloads, Path(args.out_root), check_only=args.check, force=args.force)
    for relative, status in report.items():
        print(status, relative, len(payloads[relative]), "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
