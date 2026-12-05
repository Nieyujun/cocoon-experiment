"""步骤48：非破坏式匿名盲评补跑与多重复面板桥接。

原实验运行目录只读；盲评请求、事件链、检查点和回填面板全部写入独立 blind_runs/ 目录。
T0 共同起点的每份回答只评一次，仅在建模分析面板时确定性投影到四个环境。
本模块本身不自动选择真实传输；真实运行必须显式调用 run_live_blind_evaluation。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from . import experiment_runner as er, live_micro_pilot as lmp, measurement
from .runtime import EventStore, _verify_blob, canonical_hash, write_json_new

ROOT = Path(__file__).resolve().parents[1]
BLIND_CONTRACT = "next_phase_blind_eval_v1"
BLIND_RUNS_RELATIVE = "experiment/next_phase_v1/blind_runs"
BLIND_PREFIX = "np1_blind_"
REPLICATES_CONFIG = ROOT / "configs/next_phase_v1_replicates.json"


def _need(condition, code):
    if not condition:
        raise ValueError("next_phase_blind_eval:" + code)


def _ts():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def blind_run_id_for(source_run_id: str) -> str:
    _need(type(source_run_id) is str and source_run_id.startswith(er.NEXT_PHASE_REQUEST_PREFIX)
          and not source_run_id.startswith(BLIND_PREFIX), "source_run_id_invalid")
    return BLIND_PREFIX + source_run_id


def latest_summary_in(run_dir: Path, *, completed=False) -> dict:
    paths = sorted(Path(run_dir).glob("summary_*.json"))
    _need(paths, "summary_missing")
    for path in reversed(paths):
        state = json.loads(path.read_text(encoding="utf-8"))
        if not completed or state.get("status") == "completed":
            return state
    raise ValueError("next_phase_blind_eval:completed_summary_missing")


def load_source_state(source_run_id: str, *, repo_root=ROOT) -> dict:
    state = latest_summary_in(Path(repo_root) / er.RUNS_RELATIVE / source_run_id)
    _need(state.get("run_id") == source_run_id, "source_run_id_mismatch")
    return state


def tree_fingerprint(run_dir: Path) -> dict:
    """只读计算整目录指纹，用于证明补跑前后原运行逐字节不变。"""
    run_dir = Path(run_dir)
    rows = {}
    for path in sorted(run_dir.rglob("*")):
        if path.is_file():
            rows[path.relative_to(run_dir).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"file_count": len(rows), "files_sha256": rows, "tree_sha256": canonical_hash(rows)}


def build_blind_registry(source_run_id: str, materials=None, *, repo_root=ROOT, source_state=None) -> dict:
    """从已接受测量重建匿名注册表；不读取原运行以外的私有题目材料给评审模型。"""
    from . import next_phase_materials as npm
    materials = materials or npm.build_materials()
    state = source_state if source_state is not None else load_source_state(source_run_id, repo_root=repo_root)
    _need(state.get("run_id") == source_run_id and state.get("status") == "completed", "source_not_completed")
    _need(state.get("materials_sha256") == materials["materials_sha256"], "source_materials_mismatch")
    design = state["design"]
    run_dir = er.resolve_run_dir(state, repo_root)
    _need(er.verify_events(run_dir).get("chain_valid") is True, "source_event_chain_invalid")
    accepted = er.load_accepted(run_dir)
    nodes = {n["node_id"]: n for n in state["nodes"] if n.get("kind") == "subject_measurement"}
    entries = []
    for measured in state["measurements"]:
        label = measured["label"]
        node_id = f"measure_{label}_{measured['agent_id']}_{measured['timepoint']}"
        node = nodes.get(node_id)
        _need(node is not None and node.get("accepted") is True and node_id in accepted,
              "accepted_measurement_missing:" + node_id)
        raw = accepted[node_id]["accepted_raw_text"]
        response_sha = accepted[node_id]["accepted_response_sha256"]
        response = _verify_blob(run_dir, {"ref": f"raw/blobs/{response_sha}.json", "sha256": response_sha})
        _need(response.get("raw_text") == raw, "source_response_blob_mismatch:" + node_id)
        record, error, diag = lmp._measure_validator(materials, node["visible_card_ids"], measured["timepoint"])(raw)
        _need(error is None, "source_measurement_reparse_failed:" + node_id + ":" + str(error))
        _need(canonical_hash(record) == measured["record_sha256"], "source_measurement_hash_mismatch:" + node_id)
        is_root = measured["timepoint"] == "T0" and label == "ROOT"
        entries.append({
            "parsed_measurement": record, "gold_bundle": materials["gold"],
            "world_id": measured["world_id"], "agent_id": measured["agent_id"],
            # ROOT 的环境只是注册表控制器占位；公开盲评包不含此字段，也不会因投影重复调用。
            "environment": "A" if is_root else measured["environment"],
            "arm": measured["arm"], "timepoint": measured["timepoint"],
            "block_id": design["replicate_id"],
        })
    expected = design["n_agents"] * (1 + len(design["environments"]) + 2 * len(design["arms"]))
    _need(len(entries) == expected, "registry_entry_count_mismatch")
    registry = measurement.create_blind_sample_registry(entries, registry_seed=design["registry_seed"])
    _need(len(registry["public_blind_packets"]) == expected, "blind_packet_count_mismatch")
    summary_paths = sorted(run_dir.glob("summary_*.json"))
    _need(summary_paths, "source_summary_file_missing")
    return {"source_state": state, "source_run_dir": run_dir, "registry": registry,
            "source_summary_sha256": hashlib.sha256(summary_paths[-1].read_bytes()).hexdigest(),
            "expected_blind_calls": expected}


def _write_same_json(path: Path, value) -> None:
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        _need(canonical_hash(saved) == canonical_hash(value), "existing_json_content_mismatch:" + path.name)
    else:
        write_json_new(path, value)


def run_blind_evaluation(source_run_id: str, *, transport, settings, repo_root=ROOT, materials=None,
                         blind_run_id=None, runs_root=None, budget_cap_cny=None, ledger=None,
                         source_state=None, _store_hook=None) -> dict:
    """执行或续跑匿名盲评。真实调用是否发生完全由调用方提供的 transport 决定。"""
    from . import next_phase_materials as npm
    materials = materials or npm.build_materials()
    prepared = build_blind_registry(source_run_id, materials, repo_root=repo_root, source_state=source_state)
    state, source_dir, registry = prepared["source_state"], prepared["source_run_dir"], prepared["registry"]
    before = tree_fingerprint(source_dir)
    blind_run_id = blind_run_id or blind_run_id_for(source_run_id)
    _need(blind_run_id == blind_run_id_for(source_run_id), "blind_run_id_mismatch")
    parent = Path(runs_root) if runs_root is not None else Path(repo_root) / BLIND_RUNS_RELATIVE
    parent.mkdir(parents=True, exist_ok=True)
    run_dir = parent / blind_run_id
    run_dir.mkdir(exist_ok=True)
    store = EventStore(run_dir, {"contract": BLIND_CONTRACT, "source_run_id": source_run_id,
                                 "registry_sha256": registry["registry_sha256"], "settings": settings},
                       materials["materials_sha256"], False, blind_run_id)
    if _store_hook is not None:
        _store_hook(store)
    runner = er.Runner(run_dir, store, transport, blind_run_id, settings,
                       budget_cap_cny=budget_cap_cny, ledger=ledger)
    _write_same_json(run_dir / "controller_private_registry.json", registry)
    evaluations = []
    error = None
    try:
        for packet in registry["public_blind_packets"]:
            sid = packet["blind_sample_id"]
            messages = [{"role": "system", "content": lmp.BLIND_SYSTEM},
                        {"role": "user", "content": json.dumps(packet, ensure_ascii=False)}]
            evaluation = runner.call(f"blind_{sid}", "blind_evaluation", messages,
                                     lmp._blind_validator(packet), max_tokens=2048,
                                     meta={"blind_sample_id": sid, "subject": None, "arm": None,
                                           "timepoint": None, "world_id": None})
            evaluations.append(evaluation)
    except Exception as exc:
        error = {"code": getattr(exc, "code", None) or str(exc)[:200], "type": type(exc).__name__}
        store.append("blind_stopped", payload=error)
    # 续跑时 evaluations 只含本轮对象；全部节点从检查点/本轮结果重新解析，保证回填完整。
    if not error and len(runner.done) == len(registry["public_blind_packets"]):
        evaluations = []
        for packet in registry["public_blind_packets"]:
            sid = packet["blind_sample_id"]
            raw = runner.done[f"blind_{sid}"]["accepted_raw_text"]
            evaluations.append(measurement.parse_blind_evaluation_output(raw, packet))
    panel = None
    if not error:
        by_id = {sid: registry["source_entries"][bound["source_entry_index"]]["parsed_measurement"]
                 for sid, bound in registry["private_mapping"].items()}
        panel = measurement.reconcile_blind_evaluations(
            registry, evaluations, by_id, materials["gold"], expected_registry_sha256=registry["registry_sha256"])
        _need(panel["pending_blind_evaluations"] == 0 and panel["writes_to_memory"] is False,
              "reconciliation_incomplete")
        _write_same_json(run_dir / "reconciled_panel.json", panel)
    after = tree_fingerprint(source_dir)
    _need(before == after, "source_run_directory_changed")
    result = {
        "contract": BLIND_CONTRACT, "run_id": blind_run_id, "blind_run_id": blind_run_id,
        "source_run_id": source_run_id, "source_replicate_id": state["design"]["replicate_id"],
        "source_status": state["status"], "source_tree_before_sha256": before["tree_sha256"],
        "source_tree_after_sha256": after["tree_sha256"], "source_file_count": before["file_count"],
        "source_unchanged": True, "status": "stopped" if error else "completed", "error": error,
        "planned_calls": len(registry["public_blind_packets"]), "accepted_nodes": len(runner.done),
        "calls_this_session": runner.calls_this_session,
        "actual_model_calls": getattr(transport, "actual_model_calls", runner.calls_this_session),
        "registry_seed": registry["registry_seed"], "registry_sha256": registry["registry_sha256"],
        "public_packets_sha256": registry["public_packets_sha256"],
        "evaluations_sha256": canonical_hash(evaluations), "reconciled_panel": panel,
        "pending_blind_evaluations": None if panel is None else panel["pending_blind_evaluations"],
        "writes_to_memory": False, "verification": er.verify_events(run_dir),
        "next_phase_spent_cny_after": er.next_phase_spent_cny(repo_root),
        "review_status": "unreviewed", "formal_eligible": False,
        "note": "匿名模型盲评不是真人审核；原运行只读，T0 每份共同起点回答只评一次",
    }
    write_json_new(run_dir / f"summary_{_ts()}.json", result)
    return result


def run_live_blind_evaluation(source_run_id: str, *, repo_root=ROOT, blind_run_id=None) -> dict:
    """真实盲评的显式入口；未通过门禁时 0 调用返回 blocked。"""
    from .mimo import MiMoTransport
    from .mimo_probe import _ledger, mimo_status
    repo = Path(repo_root).resolve()
    config = lmp._load_config(repo)
    status = mimo_status(config, repo)
    spent = er.next_phase_spent_cny(repo)
    remaining = round(er.NEXT_PHASE_CAP_CNY - spent, 8)
    if status["blockers"] or remaining <= 0:
        return {"contract": BLIND_CONTRACT, "source_run_id": source_run_id, "status": "blocked",
                "blockers": list(status["blockers"]) + (["next_phase_cap_exhausted"] if remaining <= 0 else []),
                "actual_model_calls": 0, "next_phase_spent_cny": spent}
    settings = lmp._settings(config)
    ledger = _ledger(config, repo)
    holder = {}

    class _LateTransport:
        actual_model_calls = 0

        def complete(self, request):
            if "transport" not in holder:
                holder["transport"] = MiMoTransport(config["models"]["assistant"], holder["store"], ledger)
            self.actual_model_calls = holder["transport"].actual_model_calls
            return holder["transport"].complete(request)

    transport = _LateTransport()
    return run_blind_evaluation(source_run_id, repo_root=repo, transport=transport, settings=settings,
                                blind_run_id=blind_run_id, budget_cap_cny=remaining, ledger=ledger,
                                _store_hook=lambda store: holder.__setitem__("store", store))


def load_completed_blind_result(source_run_id: str, *, repo_root=ROOT) -> dict | None:
    run_dir = Path(repo_root) / BLIND_RUNS_RELATIVE / blind_run_id_for(source_run_id)
    if not run_dir.is_dir():
        return None
    try:
        result = latest_summary_in(run_dir, completed=True)
    except ValueError:
        return None
    return result if result.get("source_run_id") == source_run_id else None


def _projected_id(row, replicate, line, suffix=None):
    line_tag = "LA" if line == "A_controlled" else "LB"
    return row["blind_sample_id"] + "_" + line_tag + "_" + replicate + ("" if suffix is None else "_" + suffix)


def build_analysis_panel_for_replicates(run_blind_pairs, materials) -> dict:
    """合并 (source_state, blind_result)；T0 投影只改控制器元数据和匿名ID，不改任何分数。

    线 A 单重复产生 160 条去重测量面板，线 B 三干预组单重复产生 112 条。
    所有匿名ID附加区组后缀，避免不同重复中的 BLIND_0001 等互相冲突。
    """
    rows, registry_hashes, pair_info = [], [], []
    for source, blind in run_blind_pairs:
        _need(source["status"] == "completed" and blind["status"] == "completed", "pair_not_completed")
        _need(blind["source_run_id"] == source["run_id"], "pair_source_mismatch")
        _need(blind["source_unchanged"] is True, "pair_source_changed")
        panel = blind["reconciled_panel"]
        _need(panel is not None and panel["pending_blind_evaluations"] == 0
              and panel["writes_to_memory"] is False, "pair_panel_incomplete")
        design = source["design"]
        replicate = design["replicate_id"]
        expected = design["n_agents"] * (2 * len(design["environments"]) + 2 * len(design["arms"]))
        start = len(rows)
        for original in panel["panel_records"]:
            is_root = original["timepoint"] == "T0" and original["world_id"].endswith("_ROOT")
            targets = list(design["environments"]) if is_root else [original["environment"]]
            for environment in targets:
                row = deepcopy(original)
                row["block_id"] = replicate
                row["source_blind_sample_id"] = original["blind_sample_id"]
                row["blind_sample_id"] = _projected_id(original, replicate, design["line"],
                                                       environment if is_root else None)
                row["analysis_projection"] = True
                row["projection_not_new_sample"] = True
                if is_root:
                    world = source["worlds"][environment]["world_id"]
                    row.update(world_id=world, environment=environment, arm=None)
                rows.append(row)
        _need(len(rows) - start == expected, "projected_panel_count_mismatch")
        registry_hashes.append(panel["registry_sha256"])
        pair_info.append({"run_id": source["run_id"], "blind_run_id": blind["blind_run_id"],
                          "replicate_id": replicate, "panel_records": expected,
                          "source_panel_sha256": panel["panel_sha256"]})
    result = {
        "contract": "reconciled_blind_panel_v1",
        "registry_sha256": canonical_hash(registry_hashes), "source_registry_sha256": registry_hashes,
        "trusted_registry_digest_supplied": True, "panel_records": rows, "pending_blind_sample_ids": [],
        "expected_samples": len(rows), "completed_blind_evaluations": len(rows),
        "pending_blind_evaluations": 0, "complete_objective_records": sum(r["objective_complete"] for r in rows),
        "complete_panel_records": sum(r["row_complete"] for r in rows),
        "status": "all_blind_evaluations_reconciled", "controller_private_only": True,
        "send_to_evaluator": False, "writes_to_memory": False, "new_model_calls": 0,
        "is_demo": False, "formal_eligible": False,
        "analysis_scope": "deduplicated_measurements_with_deterministic_T0_projection_not_new_subjects",
        "run_blind_pairs": pair_info,
    }
    result["panel_sha256"] = canonical_hash(rows)
    return result
