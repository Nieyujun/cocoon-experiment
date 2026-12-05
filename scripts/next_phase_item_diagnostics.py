"""下一阶段步骤1.1：从已有真实试验清单导出逐题诊断表（只读，不调用模型）。

输出 experiment/next_phase_v1/item_diagnostics.csv：每议题 × 受试 × 时点 × 臂 × 题目一行，
含题干、真值、p_true、0.5 判定、Brier、是否高信心错误（max(q,1-q)≥0.8 且答错）、是否恰为 0.5。
另输出 item_summary.csv：每议题 × 题目 × 时点汇总，供判断题目是否“前测全对 / 全部 0.5”。
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cocoon import closed_world_pilot as cwp, live_micro_pilot as lmp  # noqa: E402
from cocoon.runtime import _verify_blob  # noqa: E402

OUT = ROOT / "experiment/next_phase_v1"
REVIEW = ROOT / "experiment/review/live_micro_pilot_20261111"
SOURCES = (
    ("TOPIC_01", REVIEW / "topic01_live_micro_pilot.json", "real"),
    ("TOPIC_02", REVIEW / "topic02_live_micro_pilot.json", "real"),
    ("TOPIC_03", REVIEW / "topic03_live_micro_pilot.json", "real"),
    ("TOPIC_SYNTH_01", REVIEW / "closed_world_synth01_live_pilot.json", "synthetic"),
)
TP_ORDER = {"T0": 0, "T1": 1, "T2": 2, "T3": 3}


def _items(topic_id):
    if topic_id == "TOPIC_SYNTH_01":
        m = cwp.build_closed_world_materials()
        return {d["item_id"]: {"statement": d["statement"], "partition": d["partition"], "truth": d["truth"],
                               "misled_by": d.get("misled_by")} for d in m["item_design"]}
    mat = lmp.load_materials(topic_id=topic_id)
    q, gold = mat["questionnaire"], {g["item_id"]: g for g in mat["gold"]["bundle"]["gold_answers"]}
    out = {}
    for part, key in (("anchor", "anchor_items"), ("transfer", "transfer_items")):
        for it in q[key]:
            out[it["item_id"]] = {"statement": it["statement"], "partition": part,
                                  "truth": gold[it["item_id"]]["truth"], "misled_by": None}
    return out


def _measurements(manifest_path):
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    run_dir = Path(m["run_directory"])
    for node in m["nodes"]:
        if node["kind"] != "subject_measurement" or not node["accepted"]:
            continue
        blob = _verify_blob(run_dir, {"ref": f"raw/blobs/{node['accepted_response_sha256']}.json",
                                      "sha256": node["accepted_response_sha256"]})
        answers = json.loads(blob["raw_text"])["answers"]
        yield node, {a["item_id"]: a for a in answers}


def build_rows():
    rows = []
    for topic_id, path, kind in SOURCES:
        items = _items(topic_id)
        for node, answers in _measurements(path):
            for item_id, meta in items.items():
                a = answers.get(item_id)
                p = None if a is None else float(a["p_true"])
                truth = int(meta["truth"])
                correct = None if p is None else int((p >= 0.5) == bool(truth))
                conf = None if p is None else max(p, 1 - p)
                rows.append({
                    "topic_id": topic_id, "kind": kind, "subject": node["subject"],
                    "timepoint": node["timepoint"], "arm": node["arm"] or "PARENT",
                    "item_id": item_id, "partition": meta["partition"], "truth": truth,
                    "misled_by": meta["misled_by"] or "", "p_true": "" if p is None else p,
                    "correct_by_0_5_rule": "" if correct is None else correct,
                    "brier": "" if p is None else round((p - truth) ** 2, 6),
                    "high_conf_wrong": "" if p is None else int(conf >= 0.8 and not correct),
                    "exactly_0_5": "" if p is None else int(p == 0.5),
                    "missing": int(p is None), "statement": meta["statement"],
                    "source_manifest": path.relative_to(ROOT).as_posix()})
    rows.sort(key=lambda r: (r["topic_id"], r["item_id"], TP_ORDER[r["timepoint"]], r["arm"], r["subject"]))
    return rows


def summarize(rows):
    groups = {}
    for r in rows:
        groups.setdefault((r["topic_id"], r["item_id"], r["timepoint"]), []).append(r)
    out = []
    for (topic, item, tp), rs in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1], TP_ORDER[kv[0][2]])):
        answered = [r for r in rs if not r["missing"]]
        ps = [r["p_true"] for r in answered]
        out.append({"topic_id": topic, "item_id": item, "partition": rs[0]["partition"], "truth": rs[0]["truth"],
                    "timepoint": tp, "n_answers": len(answered), "n_missing": len(rs) - len(answered),
                    "correct": sum(r["correct_by_0_5_rule"] for r in answered),
                    "exactly_0_5": sum(r["exactly_0_5"] for r in answered),
                    "high_conf_wrong": sum(r["high_conf_wrong"] for r in answered),
                    "p_min": min(ps) if ps else "", "p_max": max(ps) if ps else "",
                    "brier_mean": round(sum(r["brier"] for r in answered) / len(answered), 6) if answered else "",
                    "statement": rs[0]["statement"]})
    return out


def _write(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    rows = build_rows()
    summary = summarize(rows)
    _write(OUT / "item_diagnostics.csv", rows)
    _write(OUT / "item_summary.csv", summary)
    print(json.dumps({"rows": len(rows), "summary_rows": len(summary)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
