"""下一阶段 v1 付费试跑编排：步骤 1.2（两版概率说明）→ 按事先写定规则选版 → 步骤 7（8 人完整试跑）；
步骤 9（实验线 B）：B1 定时单帖 + t1_static、B2 主动选择 + round1_conditioned。

用法（密钥只经环境变量 MIMO_API_KEY 传入；进程环境里没有时，Windows 下自动读取“用户级”环境变量，不打印、不落盘）：
  python scripts/next_phase_live_runs.py all
  python scripts/next_phase_live_runs.py step7 <prompt_version> [resume_run_id]
  python scripts/next_phase_live_runs.py step9 B1|B2 [resume_run_id]
  python scripts/next_phase_live_runs.py step9report B1|B2 <run_id>     # 只读：从已完成运行重新生成结果文件
  python scripts/next_phase_live_runs.py blind <source_run_id> [resume_blind_run_id]
  python scripts/next_phase_live_runs.py route3 plan                     # 零调用计划与估算
  python scripts/next_phase_live_runs.py route3 item <kind:line:replicate>  # 单个预注册子项
  python scripts/next_phase_live_runs.py route3 batch1|batch2|batch3|all
任一运行未完成即停止，不进入下一步；同一 run_id 可从检查点续跑。
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cocoon import experiment_runner as er, live_micro_pilot as lmp  # noqa: E402
from cocoon import next_phase_analysis as na, next_phase_materials as npm  # noqa: E402
from cocoon.runtime import write_json_new  # noqa: E402

OUT = ROOT / "experiment/next_phase_v1/results"
STEP12 = {"environments": ["D"], "arms": [], "intervention_environment": None}


def _ts():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _save(name, data):
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{name}_{_ts()}.json"
    write_json_new(path, data)
    return path.as_posix()


def _brief(state):
    return {k: state.get(k) for k in ("run_id", "status", "error", "accepted_nodes", "calls_this_session",
                                      "actual_model_calls", "next_phase_spent_cny_after", "blockers")}


AUTO_RESUMES = 30  # 单节点三次被拒或连接类错误后从检查点续跑的最多次数；断线次数另由账本持有上限兜底（D014/D015）
PROBE_URL = "https://api.xiaomimimo.com/v1/models"   # 不带密钥，只看能否连通（返回 401 即算通），不计费


def _network_ok(timeout=8):
    import urllib.error
    import urllib.request
    try:
        urllib.request.urlopen(PROBE_URL, timeout=timeout).close()
        return True
    except urllib.error.HTTPError:
        return True          # 401 等 HTTP 回应说明网络可达
    except Exception:
        return False


def _wait_network(max_wait_seconds=1800):
    """本机网络短暂中断时先等待恢复：连续 3 次探测都通才继续；最长等 30 分钟（D015）。"""
    import time
    start, streak, failures = time.monotonic(), 0, 0
    while time.monotonic() - start < max_wait_seconds:
        if _network_ok():
            streak += 1
            if streak >= 3:
                if failures:
                    print(f"network recovered after {int(time.monotonic() - start)}s", flush=True)
                return True
            time.sleep(5)
        else:
            streak, failures = 0, failures + 1
            time.sleep(30)
    print("network still down after wait", flush=True)
    return False


def mark_orphaned_reservations(run_id):
    """上一个进程被外部终止时，账本里本运行可能留有“只有预留、没有结果”的请求。
    启动前把它们登记为 uncertain/interrupted（如实记录，不伪造结算）；是否放行仍由 budget 的白名单决定，
    未获授权的照旧阻塞，运行会以 billing_reconciliation_required 停下等用户（D019/D020）。"""
    from cocoon.mimo_probe import _ledger
    rows = lmp._ledger_rows(ROOT)
    reserved, closed = {}, set()
    for row in rows:
        rid = str(row.get("request_id", ""))
        if not rid.startswith(run_id + ":"):
            continue
        if row.get("type") == "reserve":
            reserved[rid] = row
        elif row.get("type") in ("settle", "uncertain", "blocked"):
            closed.add(rid)
    orphans = sorted(set(reserved) - closed)
    if orphans:
        ledger = _ledger(lmp._load_config(ROOT), ROOT)
        for rid in orphans:
            ledger.mark_uncertain(rid, "interrupted")
            print("marked_interrupted", rid, flush=True)
    return orphans


def _run_live(design, run_id):
    state = None
    mark_orphaned_reservations(run_id)
    for session in range(AUTO_RESUMES + 1):
        if not _wait_network():
            return state or {"run_id": run_id, "status": "stopped", "error": {"code": "network_down"}}
        state = er.run_live_experiment(design, execute=True, run_id=run_id)
        print(f"session {session + 1}", json.dumps(_brief(state), ensure_ascii=False), flush=True)
        code = str((state.get("error") or {}).get("code") or "")
        if state.get("status") != "stopped" or not (code.startswith("node_failed:")
                                                    or code in ("connection_error", "timeout", "network_error")):
            break
    return state


def run_step12(resume=None):
    materials = npm.build_materials()
    reports = {}
    for version in ("legacy_v1", "neutral_v1"):
        run_id = (resume or {}).get(version) or f"np1_s12_{version.split('_')[0]}_R01_{_ts()}"
        state = _run_live(dict(STEP12, prompt_version=version), run_id)
        print(version, json.dumps(_brief(state), ensure_ascii=False), flush=True)
        if state.get("status") != "completed":
            return None, {"stopped_at": version, "state": _brief(state)}
        reports[version] = na.version_report(state, materials)
    decision = na.decide_prompt_version(reports["legacy_v1"], reports["neutral_v1"])
    path = _save("step12_prompt_comparison", {"reports": reports, "decision": decision,
                                              "next_phase_spent_cny": er.next_phase_spent_cny()})
    print("STEP12", path, json.dumps(decision, ensure_ascii=False), flush=True)
    return decision, None


def run_step7(version, run_id=None):
    materials = npm.build_materials()
    run_id = run_id or f"np1_s7_{version.split('_')[0]}_R01_{_ts()}"
    state = _run_live({"prompt_version": version}, run_id)
    print("STEP7", json.dumps(_brief(state), ensure_ascii=False), flush=True)
    if state.get("status") != "completed":
        return {"stopped": True, "state": _brief(state)}
    path = _save("step7_full_trial", na.full_run_report(state, materials))
    print("STEP7_REPORT", path, flush=True)
    return {"stopped": False, "report": path}


# ============================================================ 步骤 9：实验线 B（步骤47）
STEP9 = {
    "B1": {"config": "configs/next_phase_v1_line_b_scheduled.json", "prefix": "np1_s9_lb_sched_R01_",
           "result": "step9_line_b_scheduled", "mode": "scheduled_single"},
    "B2": {"config": "configs/next_phase_v1_line_b.json", "prefix": "np1_s9_lb_vol_R01_",
           "result": "step9_line_b_voluntary", "mode": "voluntary_choice"},
}
RUNTIME_TMP = ROOT / "tests" / "_runtime_tmp"
STEP7_RUN_ID = "np1_s7_neutral_R01_20261201T083406Z"


def ensure_api_key_from_user_env() -> bool:
    """进程环境里没有 MIMO_API_KEY 时，Windows 下从“用户级”环境变量（注册表 HKCU\\Environment）读入内存。
    只返回是否已就绪；任何情况下都不打印、不写文件。"""
    if os.environ.get("MIMO_API_KEY"):
        return True
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value, _kind = winreg.QueryValueEx(key, "MIMO_API_KEY")
        except OSError:
            value = None
        if isinstance(value, str) and value.strip():
            os.environ["MIMO_API_KEY"] = value.strip()
            return True
    return False


def redirect_temp_to_d() -> Path:
    """运行期间把 TEMP/TMP/TMPDIR 指向仓库内 tests/_runtime_tmp（D 盘），避免占用 C 盘。"""
    import tempfile
    RUNTIME_TMP.mkdir(parents=True, exist_ok=True)
    for name in ("TEMP", "TMP", "TMPDIR"):
        os.environ[name] = str(RUNTIME_TMP)
    tempfile.tempdir = None     # 让 tempfile 重新读取环境变量
    return RUNTIME_TMP


def cleanup_runtime_tmp() -> list:
    """只删除空的临时项（自底向上删空目录，最后删空的 _runtime_tmp 本身）；非空文件原样保留并返回列表。"""
    if not RUNTIME_TMP.exists():
        return []
    left = []
    for path in sorted(RUNTIME_TMP.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir():
            try:
                path.rmdir()
            except OSError:
                pass
        elif path.stat().st_size == 0:
            path.unlink()
        else:
            left.append(path.as_posix())
    try:
        RUNTIME_TMP.rmdir()
    except OSError:
        pass
    return left


def _latest_summary(run_id):
    paths = sorted((ROOT / er.RUNS_RELATIVE / run_id).glob("summary_*.json"))
    if not paths:
        raise SystemExit("no_summary:" + run_id)
    return json.loads(paths[-1].read_text(encoding="utf-8"))


def step9_report(which, state):
    """只读：从已完成的 B1/B2 状态生成结果文件；B1 另生成与步骤 7 线 A 的配对对照（固定文件名）。"""
    sys.path.insert(0, str(ROOT / "scripts"))
    import next_phase_export_step9 as ex      # noqa: E402
    materials = npm.build_materials()
    result = ex.build_line_b_result(state, materials, repo_root=ROOT)
    path = _save(STEP9[which]["result"], result)
    print(f"STEP9_{which}_REPORT", path, flush=True)
    out = {"result": path}
    if which == "B1":
        comparison = ex.build_line_a_vs_b1(_latest_summary(STEP7_RUN_ID), state, materials, repo_root=ROOT)
        target = OUT / "step9_line_a_vs_b1_comparison.json"
        write_json_new(target, comparison)
        print("STEP9_A_VS_B1", target.as_posix(), json.dumps(
            {k: comparison["pairing_checks"][k] for k in ("comparable", "initial_condition_equal")}
            | {"confounded_arms": comparison["confounded_arms"]}, ensure_ascii=False), flush=True)
        out["comparison"] = target.as_posix()
    return out


def run_step9(which, run_id=None):
    spec = STEP9[which]
    design = er.load_design_config(ROOT / spec["config"])
    if design["interaction_mode"] != spec["mode"]:
        raise SystemExit("step9_config_mode_mismatch")
    run_id = run_id or spec["prefix"] + _ts()
    if not run_id.startswith(spec["prefix"]):
        raise SystemExit("step9_run_id_prefix_mismatch")
    spent = er.next_phase_spent_cny()
    print("STEP9_START", which, run_id, json.dumps({"planned_calls": er.planned_calls(design)["total"],
                                                    "next_phase_spent_cny": spent,
                                                    "remaining_cny": round(er.NEXT_PHASE_CAP_CNY - spent, 8)}),
          flush=True)
    state = _run_live(design, run_id)
    print("STEP9", which, json.dumps(_brief(state), ensure_ascii=False), flush=True)
    if state.get("status") != "completed":
        return {"stopped": True, "state": _brief(state)}
    try:
        return {"stopped": False, **step9_report(which, state)}
    except Exception as exc:     # 结果汇总出错不影响已完成的运行；可用 step9report 只读重算
        print("STEP9_REPORT_ERROR", which, type(exc).__name__, str(exc)[:300], flush=True)
        return {"stopped": False, "report_error": type(exc).__name__}


# ============================================================ 步骤48：匿名盲评与路线3分批编排
REPLICATES_PATH = ROOT / "configs/next_phase_v1_replicates.json"


def load_replicate_registration():
    return json.loads(REPLICATES_PATH.read_text(encoding="utf-8"))


def _completed_at(run_id, *, blind=False):
    from cocoon import next_phase_blind_eval as nbe
    if blind:
        return nbe.load_completed_blind_result(run_id, repo_root=ROOT)
    run_dir = ROOT / er.RUNS_RELATIVE / run_id
    if not run_dir.is_dir():
        return None
    try:
        state = _latest_summary(run_id)
    except SystemExit:
        return None
    return state if state.get("status") == "completed" else None


def route3_design(line, replicate):
    registration = load_replicate_registration()
    base = er.load_design_config(ROOT / registration["base_configs"][line])
    seeds = registration["replicates"][replicate]
    return dict(base, replicate_id=replicate,
                **{k: seeds[k] for k in ("population_seed", "schedule_seed", "network_seed",
                                          "branch_order_seed", "registry_seed")})


def route3_source_run_id(line, replicate):
    return load_replicate_registration()["replicates"][replicate][line + "_run_id"]


def _route3_item_calls(item):
    kind, line, replicate = item.split(":")
    if kind == "blind":
        return 136 if line == "line_a" else 88
    return er.planned_calls(route3_design(line, replicate))["total"]


def route3_plan(*, estimate=True):
    """零调用计算批次规模；费用按历史真实结算校准，不是新的收费或账单。"""
    registration = load_replicate_registration()
    batches = {}
    for name, spec in registration["batch_plans"].items():
        items = [{"item": item, "planned_calls": _route3_item_calls(item)} for item in spec["items"]]
        total = sum(item["planned_calls"] for item in items)
        if total != spec["planned_calls"]:
            raise ValueError("route3_plan_count_mismatch:" + name)
        batches[name] = {"items": items, "planned_calls": total}
    total = sum(v["planned_calls"] for v in batches.values())
    if total != registration["planned_new_calls_total"]:
        raise ValueError("route3_plan_total_mismatch")
    out = {"contract": "next_phase_route3_plan_v1", "batches": batches, "planned_new_calls_total": total,
           "estimate_basis": None}
    if estimate:
        from decimal import Decimal
        rows = lmp._ledger_rows(ROOT)

        def settled(run_id):
            mine = [r for r in rows if str(r.get("request_id", "")).startswith(run_id + ":")
                    and r.get("type") == "settle"]
            return sum(Decimal(r.get("charged_cny", "0")) for r in mine)

        blind = [r for r in rows if r.get("type") == "settle" and ":blind_" in str(r.get("request_id", ""))]
        if not blind:
            raise ValueError("route3_no_historical_blind_calibration")
        blind_rate = sum(Decimal(r.get("charged_cny", "0")) for r in blind) / Decimal(len(blind))
        line_a_rate = settled(route3_source_run_id("line_a", "R01")) / Decimal(704)
        line_b_rate = settled(route3_source_run_id("line_b2", "R01")) / Decimal(512)
        estimates = {"batch1": Decimal(312) * blind_rate,
                     "batch2": Decimal(1408) * line_a_rate + Decimal(272) * blind_rate,
                     "batch3": Decimal(1024) * line_b_rate + Decimal(176) * blind_rate}
        for name, value in estimates.items():
            batches[name]["estimated_cost_cny"] = str(value.quantize(Decimal("0.00000001")))
        # 总额必须等于对外展示的分批金额之和，避免未舍入总值与分批舍入值相差 1e-8
        out["estimated_total_cny"] = str(sum(Decimal(batches[name]["estimated_cost_cny"])
                                             for name in batches).quantize(Decimal("0.00000001")))
        out["estimate_basis"] = {
            "historical_blind_settled_calls": len(blind),
            "historical_blind_charged_cny": str(sum(Decimal(r.get("charged_cny", "0")) for r in blind)),
            "blind_cny_per_planned_call": str(blind_rate),
            "line_a_cny_per_planned_node_from_R01": str(line_a_rate),
            "line_b2_cny_per_planned_node_from_R01": str(line_b_rate),
            "note": "按历史实收/计划节点校准，含历史重试影响；盲评未逐包按新长度重估，实际以账本为准"}
    return out


def run_blind(source_run_id, resume_blind_run_id=None):
    """补跑一个已完成源运行的匿名盲评；完成则跳过，否则用固定盲评编号续跑。"""
    from cocoon import next_phase_blind_eval as nbe
    blind_run_id = nbe.blind_run_id_for(source_run_id)
    if resume_blind_run_id is not None and resume_blind_run_id != blind_run_id:
        raise SystemExit("blind_run_id_mismatch")
    existing = _completed_at(source_run_id, blind=True)
    if existing is not None:
        print("BLIND_SKIP_COMPLETED", source_run_id, existing["blind_run_id"], flush=True)
        return existing
    mark_orphaned_reservations(blind_run_id)
    state = None
    for session in range(AUTO_RESUMES + 1):
        if not _wait_network():
            return {"status": "stopped", "error": {"code": "network_down"}}
        state = nbe.run_live_blind_evaluation(source_run_id, repo_root=ROOT, blind_run_id=blind_run_id)
        print("BLIND", source_run_id, json.dumps(_brief(state), ensure_ascii=False), flush=True)
        code = str((state.get("error") or {}).get("code") or "")
        if state.get("status") != "stopped" or not (code.startswith("node_failed:")
                                                    or code in ("connection_error", "timeout", "network_error")):
            break
    if state.get("status") == "completed":
        path = _save("step6_blind_" + source_run_id, state)
        print("BLIND_REPORT", path, flush=True)
    return state


def _run_route3_experiment(line, replicate):
    run_id = route3_source_run_id(line, replicate)
    existing = _completed_at(run_id)
    if existing is not None:
        print("ROUTE3_SKIP_COMPLETED", run_id, flush=True)
        return existing
    state = _run_live(route3_design(line, replicate), run_id)
    print("ROUTE3_RUN", line, replicate, json.dumps(_brief(state), ensure_ascii=False), flush=True)
    if state.get("status") != "completed":
        return state
    materials = npm.build_materials()
    if line == "line_a":
        result = na.full_run_report(state, materials)
    else:
        sys.path.insert(0, str(ROOT / "scripts"))
        import next_phase_export_step9 as ex
        result = ex.build_line_b_result(state, materials, repo_root=ROOT)
    path = _save("step8_" + line + "_" + replicate, result)
    print("ROUTE3_RUN_REPORT", path, flush=True)
    return state


def route3_registered_items():
    registration = load_replicate_registration()
    return [item for batch in registration["batch_plans"].values() for item in batch["items"]]


def run_route3_item(spec):
    """只执行一个预注册子项，避免无人值守进程承载整个长批次。"""
    if spec not in route3_registered_items():
        raise SystemExit("invalid_route3_item:" + spec)
    kind, line, replicate = spec.split(":")
    state = (_run_route3_experiment(line, replicate) if kind == "experiment"
             else run_blind(route3_source_run_id(line, replicate)))
    stopped = state.get("status") != "completed"
    print("ROUTE3_ITEM", spec, json.dumps(_brief(state), ensure_ascii=False), flush=True)
    return {"stopped": stopped, "state": state, "item": spec}


def run_route3(batch):
    registration = load_replicate_registration()
    batches = list(registration["batch_plans"]) if batch == "all" else [batch]
    if any(name not in registration["batch_plans"] for name in batches):
        raise SystemExit("usage: route3 batch1|batch2|batch3|all|plan")
    for name in batches:
        print("ROUTE3_BATCH_START", name, registration["batch_plans"][name]["planned_calls"], flush=True)
        for item in registration["batch_plans"][name]["items"]:
            kind, line, replicate = item.split(":")
            state = (_run_route3_experiment(line, replicate) if kind == "experiment"
                     else run_blind(route3_source_run_id(line, replicate)))
            if state.get("status") != "completed":
                print("ROUTE3_STOP", name, item, json.dumps(_brief(state), ensure_ascii=False), flush=True)
                return {"stopped": True, "state": state}
        print("ROUTE3_BATCH_COMPLETED", name, flush=True)
    return {"stopped": False}


def main(argv):
    mode = argv[1] if len(argv) > 1 else "all"
    if mode == "route3" and len(argv) > 2 and argv[2] == "plan":
        print("ROUTE3_PLAN", json.dumps(route3_plan(), ensure_ascii=False), flush=True)
        return 0
    if mode in ("blind", "route3"):
        if mode == "blind" and len(argv) < 3:
            raise SystemExit("usage: blind <source_run_id> [resume_blind_run_id]")
        if mode == "route3" and len(argv) > 2 and argv[2] == "item":
            if len(argv) != 4 or argv[3] not in route3_registered_items():
                raise SystemExit("usage: route3 item <kind:line:replicate>（必须是预注册条目）")
        elif mode == "route3" and (len(argv) < 3 or argv[2] not in ("batch1", "batch2", "batch3", "all")):
            raise SystemExit("usage: route3 item <spec>|batch1|batch2|batch3|all|plan")
        if not ensure_api_key_from_user_env():
            print("STOP missing_MIMO_API_KEY：请先设置用户级环境变量（本次 0 次调用）", flush=True)
            return 5
        redirect_temp_to_d()
        try:
            result = (run_blind(argv[2], argv[3] if len(argv) > 3 else None) if mode == "blind"
                      else run_route3_item(argv[3]) if mode == "route3" and argv[2] == "item"
                      else run_route3(argv[2]))
            stopped = result.get("status") != "completed" if mode == "blind" else result["stopped"]
        finally:
            left = cleanup_runtime_tmp()
            if left:
                print("runtime_tmp_left", len(left), flush=True)
        return 4 if stopped else 0
    if mode in ("step9", "step9report"):
        which = argv[2] if len(argv) > 2 else ""
        if which not in STEP9:
            raise SystemExit("usage: step9 B1|B2 [resume_run_id] | step9report B1|B2 <run_id>")
        if mode == "step9report":
            step9_report(which, _latest_summary(argv[3]))
            return 0
        if not ensure_api_key_from_user_env():
            print("STOP missing_MIMO_API_KEY：请先在 Windows 用户环境变量中设置 MIMO_API_KEY（本次 0 次调用）", flush=True)
            return 5
        redirect_temp_to_d()
        try:
            result = run_step9(which, argv[3] if len(argv) > 3 else None)
        finally:
            left = cleanup_runtime_tmp()
            if left:
                print("runtime_tmp_left", len(left), flush=True)
        return 0 if not result["stopped"] else 4
    if mode == "all":   # 可选：all <legacy_run_id> [neutral_run_id] 从检查点续跑
        resume = {v: argv[i] for i, v in ((2, "legacy_v1"), (3, "neutral_v1")) if len(argv) > i}
        decision, stop = run_step12(resume or None)
        if stop:
            print("STOP", json.dumps(stop, ensure_ascii=False))
            return 2
        if decision["chosen"] is None:
            print("STOP no decision")
            return 3
        result = run_step7(decision["chosen"])
        return 0 if not result["stopped"] else 4
    if mode == "step7":
        result = run_step7(argv[2], argv[3] if len(argv) > 3 else None)
        return 0 if not result["stopped"] else 4
    raise SystemExit("unknown mode")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
