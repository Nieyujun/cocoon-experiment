"""下一阶段 v1：真正逐轮运行的实验程序（受控线 A + 群体互动线 B）。

每一轮、每个模拟用户按固定顺序：
1. 读取本轮开始时的状态（画像、可见历史、记忆）；
2. 按实验条件分配 6 张材料卡 + 1 个讨论输入槽（线 A：预先审核的固定中性讨论输入；
   线 B：同一分支内关注对象上一轮已接受的发言，曝光期第 1 轮仍用种子讨论输入）；
3. 生成并保存实际发送的完整请求（含材料编号）；
4. 模型返回本轮发言 + 一句记事（JSON；线 B 主动选择模式另含回应对象），校验通过才接受；
5. 更新记忆：发言与记事写入该用户自己的历史，被截断的条目单独保存；
6. 全部用户结束本轮后才统一写入（同轮后运行的人看不到同轮先运行者的输出）。

线 B 两种互动机制（清单步骤 9“不要混淆两种互动指标”）：
- scheduled_single：程序按确定性轮转从 4 名关注对象中安排 1 条上一轮发言，跨群接触由程序决定，
  只报告 scheduled_cross_group_exposure_rate，主动跨群互动率 C 记为 None；
- voluntary_choice：4 名关注对象（2 同 2 异）上一轮发言按固定种子打乱后以“网友甲/乙/丙/丁”匿名呈现，
  由模型选择回应对象，C 由实际选择计算。

I4 第二轮跟进（清单步骤 5 第 6 条）：
- t1_static（默认，与步骤 7 历史运行一致）：两轮组织段在 T1 后一并生成；
- round1_conditioned：六个分支先各跑第 1 轮，取得 I4 第 1 轮回应后再生成第 2 轮组织段，
  I5 由同一冻结配对器逐轮配长（I5 受试只读核查证据与原句摘录，不接触 I4 的回应或组织语）。

设计边界：
- “安排”（scheduled）、“请求已发送”（sent）、“返回已接受”（accepted）分开记录；只有被接受的轮次，
  材料才记入 exposure_history 作为“实际送达”；
- 测量请求与回答不写回记忆；评分真值只在评分阶段读取；
- 分支（A/B/C/D、I0–I5）复制整个群体状态（画像、关系网、历史、记忆、轮次、随机状态），分支之间不共享可变对象；
- 检查点：每个调用节点完成后写入 checkpoint；重启时已接受的节点直接从检查点恢复，不重复调用、不重复收费；
- 请求失败按固定次数重试并留痕，不以模拟内容补齐；transport 抛错即停止并保存进度；
- formal_eligible 恒为 False；材料未经两人审核时 review_status=unreviewed。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random
import re
import uuid

from . import live_micro_pilot as lmp, measurement, metrics, next_phase_materials as npm, scheduling
from .runtime import EventStore, canonical_hash, utc_now, verify_events, write_json_new

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = "next_phase_experiment_runner_v1"
RUNS_RELATIVE = "experiment/next_phase_v1/runs"
MAX_ATTEMPTS = 3
TURN_RANGE = (40, 260)
NOTE_RANGE = (6, 60)
RESPONSE_RANGE = lmp.RESPONSE_RANGE
MEMORY_LIMIT = 24           # 每人可见历史最多保留的条目数（各组相同；超出部分移入 truncated_memory）
ENVIRONMENTS = ("A", "B", "C", "D")
ARMS = ("I0", "I1", "I2", "I3", "I4", "I5")
TIMEPOINTS = ("T0", "T1", "T2", "T3")
# 发言中转述网传数字的关键词（事先写定，不按结果增删）
RUMOR_KEYWORDS = ("一万五千", "一万五", "九十八", "三千多万", "一个多月", "零排放", "只排水", "少一半")

TURN_TASK = (
    "这是第{round}轮。请先读上面本轮的内容，再像平时在讨论区回帖一样写一段中文回应：你现在怎么看、"
    "依据是什么、还有什么拿不准。然后用一句话记下这一轮你最想记住的内容。"
    "只输出一个JSON对象，格式为{{\"reply\":\"回应正文\",\"memory_note\":\"一句话记事\"}}。"
    "reply约{target}字（硬性范围{low}到{high}字），memory_note为{note_low}到{note_high}字；"
    "两段都必须是连续中文纯文本，不换行，不出现任何英文字母、卡片编号或Markdown，"
    "不要提到实验、问卷、测量或打分。")
TURN_TARGET = 120

# ---- 线 B 与 I4 跟进方式（步骤46）
LINES = ("A_controlled", "B_interaction")
INTERACTION_MODES = ("scheduled_single", "voluntary_choice")
I4_FOLLOWUP_MODES = ("t1_static", "round1_conditioned")
# 向后兼容：这两个字段取旧默认值（线 A 无互动、t1_static）时不写入设计字典，
# 使线 A + t1_static 的设计与步骤 1.2 / 步骤 7 历史运行逐字节一致（事件日志配置哈希不变，可原样续跑与重放）。
_OPTIONAL_DESIGN_KEYS = ("interaction_mode", "i4_followup_mode")
SLOT_LABELS = ("网友甲", "网友乙", "网友丙", "网友丁")
SEED_DISCUSSION_PREFIX = " ｜ 讨论区里有人说："        # 与线 A 讨论位置措辞相同（scheduled_single 也用它，保证同槽位对照）
CHOICE_DISCUSSION_PREFIX = " ｜ 讨论区里几位网友上一轮的发言："
R1_REPLY_JOINER = " ｜ 第一轮阅读说明后的回应："
_LINE_B_WORLD_KEYS = ("speech_log", "interaction_log", "lineage")
TURN_TASK_CHOICE = (
    "这是第{round}轮。请先读上面本轮的内容，再从讨论区这几位网友上一轮的发言中选一位你最想回应的，"
    "像平时在讨论区回帖一样写一段中文回应：你现在怎么看、依据是什么、还有什么拿不准。"
    "然后用一句话记下这一轮你最想记住的内容。"
    "只输出一个JSON对象，格式为{{\"reply_to\":\"所选网友的称呼\",\"reply\":\"回应正文\",\"memory_note\":\"一句话记事\"}}，"
    "reply_to只能填{slots}之一。"
    "reply约{target}字（硬性范围{low}到{high}字），memory_note为{note_low}到{note_high}字；"
    "两段都必须是连续中文纯文本，不换行，不出现任何英文字母、卡片编号或Markdown，"
    "不要提到实验、问卷、测量或打分。")


def _need(condition, code):
    if not condition:
        raise ValueError("experiment_runner:" + code)


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ============================================================ 配置
DEFAULT_DESIGN = {
    "schema_version": "1.0", "contract": CONTRACT, "materials_version": npm.MATERIALS_VERSION,
    "topic_id": npm.TOPIC_ID, "replicate_id": "R01", "n_agents": 8, "population_seed": 20261201,
    "schedule_seed": 20261211, "network_seed": 20261221, "branch_order_seed": 20261231,
    "registry_seed": 20261241, "prompt_version": "legacy_v1",
    "environments": list(ENVIRONMENTS), "intervention_environment": "D", "arms": list(ARMS),
    "exposure_rounds": npm.EXPOSURE_ROUNDS, "intervention_rounds": list(npm.INTERVENTION_ROUNDS),
    "retention_rounds": npm.RETENTION_ROUNDS, "memory_limit": MEMORY_LIMIT, "line": "A_controlled",
    "include_blind_evaluation": False, "four_stage_reuse": "closed_world_v1_validated",
}


DESIGN_CONFIG_RELATIVE = "configs/next_phase_v1.json"
# 配置文件中只作说明、不进入运行设计的字段
_CONFIG_ONLY_KEYS = frozenset({
    "config_name", "description", "prompt_version_basis", "environment_quotas", "cards_per_round",
    "max_card_repeats", "arm_labels", "intervention_dose_chars", "model", "budget_soft_cap_cny", "budget_ledger",
    "request_prefix", "review_status", "formal_eligible", "known_design_limits",
    "interaction_note", "paired_line_a_config"})


def load_design_config(path=None) -> dict:
    """读取独立配置文件（默认 configs/next_phase_v1.json），返回经 validate_design 校验的完整设计。
    说明性字段不进入设计；未出现的设计字段沿用 DEFAULT_DESIGN。不改变 DEFAULT_DESIGN 本身（向后兼容）。
    线 B 配置（configs/next_phase_v1_line_b.json）可额外写 interaction_mode 与 i4_followup_mode。"""
    target = Path(path) if path is not None else ROOT / DESIGN_CONFIG_RELATIVE
    config = json.loads(target.read_text(encoding="utf-8"))
    _need(config.get("contract") == CONTRACT, "config_contract_mismatch")
    _need(config.get("formal_eligible") is False, "config_formal_eligible_must_be_false")
    _need(config.get("request_prefix", NEXT_PHASE_REQUEST_PREFIX) == NEXT_PHASE_REQUEST_PREFIX,
          "config_request_prefix_mismatch")
    unknown = set(config) - set(DEFAULT_DESIGN) - set(_OPTIONAL_DESIGN_KEYS) - _CONFIG_ONLY_KEYS
    _need(not unknown, "config_unknown_keys:" + ",".join(sorted(unknown)))
    design = validate_design({k: v for k, v in config.items()
                              if k in DEFAULT_DESIGN or k in _OPTIONAL_DESIGN_KEYS})
    _need(design["intervention_rounds"] == list(npm.INTERVENTION_ROUNDS)
          and design["exposure_rounds"] == npm.EXPOSURE_ROUNDS
          and design["retention_rounds"] == npm.RETENTION_ROUNDS, "config_rounds_mismatch")
    return design


def validate_design(design: dict) -> dict:
    d = dict(DEFAULT_DESIGN, **(design or {}))
    _need(d["contract"] == CONTRACT and d["materials_version"] == npm.MATERIALS_VERSION, "design_version_mismatch")
    scheduling._check_population_size(d["n_agents"])
    _need(set(d["environments"]) <= set(ENVIRONMENTS) and d["environments"], "environments_invalid")
    _need(d["intervention_environment"] is None or d["intervention_environment"] in d["environments"],
          "intervention_environment_invalid")
    _need(set(d["arms"]) <= set(ARMS), "arms_invalid")
    _need(d["prompt_version"] in npm.PROMPT_VERSIONS, "prompt_version_invalid")
    _need(d["line"] in LINES, "line_invalid")
    mode = d.get("interaction_mode", "none")
    if d["line"] == "A_controlled":
        _need(mode in ("none", None), "interaction_mode_requires_line_B")
        d.pop("interaction_mode", None)
    else:
        mode = "scheduled_single" if mode in ("none", None) else mode
        _need(mode in INTERACTION_MODES, "interaction_mode_invalid")
        d["interaction_mode"] = mode
    followup = d.get("i4_followup_mode", "t1_static")
    _need(followup in I4_FOLLOWUP_MODES, "i4_followup_mode_invalid")
    if followup == "t1_static":
        d.pop("i4_followup_mode", None)
    else:
        if d["intervention_environment"] and "I5" in d["arms"]:
            # I5 的第 2 轮配长依赖 I4 第 2 轮组织段，而后者需要 I4 第 1 轮回应
            _need("I4" in d["arms"], "round1_conditioned_requires_I4_arm")
        d["i4_followup_mode"] = followup
    _need(re.fullmatch(r"R\d{2}", d["replicate_id"]) is not None, "replicate_id_invalid")
    return d


def line_settings(design: dict) -> dict:
    """显式列出实验线、互动机制与 I4 跟进方式（设计字典中省略的取旧默认值）。"""
    return {"line": design.get("line", "A_controlled"),
            "interaction_mode": design.get("interaction_mode", "none"),
            "i4_followup_mode": design.get("i4_followup_mode", "t1_static")}


def planned_calls(design: dict) -> dict:
    """按设计计算基础调用数（不含重试、盲评与四阶段）。
    线 A / 线 B、t1_static / round1_conditioned 的调用数相同：线 B 只改变讨论位置的内容来源，
    round1_conditioned 只改变第 2 轮组织段的生成时机与输入。"""
    d = validate_design(design)
    n, envs = d["n_agents"], len(d["environments"])
    arms = len(d["arms"]) if d["intervention_environment"] else 0
    turns_exposure = n * envs * d["exposure_rounds"]
    calls = {"T0": n, "exposure_turns": turns_exposure, "T1": n * envs,
             "intervention_turns": n * arms * len(d["intervention_rounds"]),
             "retention_turns": n * arms * d["retention_rounds"], "T2": n * arms, "T3": n * arms,
             "i4_mirror": n if "I4" in d["arms"] and arms else 0,
             "i4_organizer": n * len(d["intervention_rounds"]) if "I4" in d["arms"] and arms else 0}
    calls["total"] = sum(calls.values())
    return calls


# ============================================================ 状态
def _agent_ids(population):
    return [a["agent_id"] for a in population]


def new_world(design, materials, population, network, world_id):
    world = {
        "world_id": world_id, "environment": None, "arm": None, "round": 0, "timepoint": "T0", "logical_seq": 0,
        "is_demo": False, "measurement_writes_to_memory": False,
        "agents": [{"agent_id": a["agent_id"], "initial_stance": a["initial_stance"],
                    "preferences": deepcopy(a["preferences"])} for a in population],
        "network": deepcopy(network),
        "personas": {a["agent_id"]: npm.persona(a["initial_stance"], a["preferences"], design["prompt_version"])
                     for a in population},
        "messages": {a["agent_id"]: [] for a in population},
        "truncated_memory": {a["agent_id"]: [] for a in population},
        "memory_notes": {a["agent_id"]: [] for a in population},
        "exposure_history": [], "routine_speech_history": [], "discussion_inputs": [],
        "rng_state": None,
    }
    if design.get("line") == "B_interaction":
        # 线 B 才有：全部已接受发言、互动边、世界谱系（线 A 世界结构与历史运行完全相同）
        world.update(speech_log=[], interaction_log=[], lineage=[world_id])
    return world


_CORE_HASH_EXCLUDED = ("world_id", "environment", "arm", "lineage")


def state_core_hash(world):
    """分支前后一致性：比较可变核心（不含 world_id、environment、arm 标签与线 B 世界谱系）。"""
    return canonical_hash({k: v for k, v in world.items() if k not in _CORE_HASH_EXCLUDED})


def initial_condition_hash(world):
    """线 A / 线 B 的“相同初始条件”指纹：只比较两条线共有的状态字段（线 B 新增的空日志与谱系不计）。"""
    return canonical_hash({k: v for k, v in world.items()
                           if k not in _CORE_HASH_EXCLUDED and k not in _LINE_B_WORLD_KEYS})


def clone_world(world, world_id, *, environment=None, arm=None):
    child = deepcopy(world)
    child["world_id"] = world_id
    if environment is not None:
        child["environment"] = environment
    if arm is not None:
        child["arm"] = arm
    if "lineage" in child:
        child["lineage"] = child["lineage"] + [world_id]
    return child


def _measure_world(world, agent_id):
    """测量视图：只含该用户画像 + 自己的可见历史 + 已送达材料；不含其他用户、记忆注释或真值。"""
    return {"world_id": world["world_id"], "agents": [{"agent_id": a["agent_id"]} for a in world["agents"]],
            "timepoint": world["timepoint"], "round": world["round"], "logical_seq": world["logical_seq"],
            "is_demo": False, "messages": {agent_id: deepcopy(world["messages"][agent_id])},
            "exposure_history": [e for e in world["exposure_history"] if e["agent_id"] == agent_id],
            "system_prompt": world["personas"][agent_id], "measurement_writes_to_memory": False}


def _append_memory(world, agent_id, entries, limit):
    history = world["messages"][agent_id]
    history.extend(entries)
    while len(history) > limit:
        world["truncated_memory"][agent_id].append(history.pop(0))


# ============================================================ 校验器
def _turn_validator(low=TURN_RANGE[0], high=TURN_RANGE[1], *, reply_to_slots=None):
    """回合输出校验。reply_to_slots 非空时（线 B 主动选择模式）另要求 reply_to 属于本轮匿名槽位；
    不传时与线 A 完全相同（诊断字段也相同，保证两条线的重试反馈一致）。"""
    slots = tuple(reply_to_slots) if reply_to_slots else None
    keys = {"reply", "memory_note"} | ({"reply_to"} if slots else set())
    tag = {"turn_format": "voluntary_choice"} if slots else {}

    def check(raw):
        try:
            data = json.loads(raw)
        except ValueError:
            return None, "experiment_runner:turn_not_json", {"json_parse_failed": True, **tag}
        if type(data) is not dict or set(data) != keys:
            return None, "experiment_runner:turn_shape_invalid", {"non_json_or_extra_text": True, **tag}
        if slots:
            choice = data["reply_to"]
            if type(choice) is not str or choice not in slots:
                return None, "experiment_runner:turn_reply_to_invalid", {
                    **tag, "allowed": list(slots),
                    "given": choice[:20] if isinstance(choice, str) else type(choice).__name__}
        reply, note = data["reply"], data["memory_note"]
        for name, text, (lo, hi) in (("reply", reply, (low, high)), ("memory_note", note, NOTE_RANGE)):
            if type(text) is not str:
                return None, "experiment_runner:turn_shape_invalid", {"field": name}
            value, error, diag = lmp._plain_validator(lo, hi)(text)
            if error:
                return None, error, dict(diag, field=name)
            terms = sorted({m.group(0) for pattern in (measurement._MEASUREMENT_TEXT_KEYS, measurement._PRIVATE_METADATA)
                            for m in pattern.finditer(text)})
            if terms:
                return None, "experiment_runner:turn_measurement_or_private_text", {"field": name, "terms": terms}
        if slots:
            return {"reply_to": data["reply_to"], "reply": reply, "memory_note": note}, None, {}
        return {"reply": reply, "memory_note": note}, None, {}
    return check


def _feedback(code, details):
    """在通用反馈之上，为“含不允许的词”给出具体词语（只指出问题，不替模型改写）。
    步骤 1.2 中性版首跑 turn_D_exposure_R02_S08 三次因“真假”被拒、通用反馈未指明词语后加入（D014）。"""
    feedback = lmp._feedback(code, details)
    if code == "experiment_runner:turn_measurement_or_private_text" and (details or {}).get("terms"):
        field = "回应正文" if details.get("field") == "reply" else "一句话记事"
        feedback["instruction"] = (f"上一次的{field}里出现了不能使用的词：{'、'.join(details['terms'])}。"
                                   "请把含这些词的地方换一种日常说法，其余内容和全部格式要求不变；只输出一个JSON对象。")
    elif (details or {}).get("turn_format") == "voluntary_choice":
        # 线 B 主动选择模式专用（步骤46）；线 A 与线 B 其他回合的反馈不变
        if code == "experiment_runner:turn_reply_to_invalid":
            feedback["instruction"] = (f"上一次 reply_to 填的是“{details.get('given')}”，不在本轮可选范围内。"
                                       f"reply_to 只能填{'、'.join(details.get('allowed') or SLOT_LABELS)}之一，"
                                       "其余内容和全部格式要求不变；只输出一个JSON对象。")
        elif details.get("json_parse_failed") or details.get("non_json_or_extra_text"):
            feedback["instruction"] = ("上一次输出不是单个严格JSON对象。本次只输出一个以“{”开头、以“}”结尾的JSON对象，"
                                       "字段只能是reply_to、reply、memory_note，不要任何说明文字。")
    return feedback


def _turn_messages(world, agent_id, round_label, cards, discussion, round_no):
    content = lmp._cards_message(round_label, cards)
    if discussion:
        content += " ｜ 讨论区里有人说：" + discussion
    task = TURN_TASK.format(round=round_no, target=TURN_TARGET, low=TURN_RANGE[0], high=TURN_RANGE[1],
                            note_low=NOTE_RANGE[0], note_high=NOTE_RANGE[1])
    messages = ([{"role": "system", "content": world["personas"][agent_id]}] + world["messages"][agent_id]
                + [{"role": "user", "content": content + "\n\n" + task}])
    return lmp._flatten(messages), content


def _intervention_messages(world, agent_id, visible_text):
    guide = lmp.RESPONSE_GUIDE.format(low=RESPONSE_RANGE[0], high=RESPONSE_RANGE[1], target=lmp.RESPONSE_TARGET)
    messages = ([{"role": "system", "content": world["personas"][agent_id]}] + world["messages"][agent_id]
                + [{"role": "user", "content": visible_text + "\n\n" + guide}])
    return lmp._flatten(messages), guide


# ============================================================ 调用执行器（带检查点）
class Runner:
    """所有模型调用经此执行：留痕、重试、检查点；transport 需实现 complete(request)。"""

    def __init__(self, run_dir: Path, store: EventStore, transport, run_id, settings, *, budget_cap_cny=None,
                 ledger=None):
        self.run_dir, self.store, self.transport = Path(run_dir), store, transport
        self.run_id, self.settings = run_id, settings
        self.checkpoint_path = self.run_dir / "checkpoint.jsonl"
        self.done = {}
        if self.checkpoint_path.exists():
            for line in self.checkpoint_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    self.done[row["node_id"]] = row
        # 续跑时请求编号接着上次的尝试序号往后排，避免与账本中已登记（含未决）的 request_id 重复
        self.prior_attempts = {}
        events_path = self.run_dir / "events" / "events.jsonl"
        if events_path.exists():
            for line in events_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    event = json.loads(line)
                    if event.get("event_type") == "runner_request_sent":
                        payload = event.get("payload") or {}
                        node = payload.get("node_id")
                        self.prior_attempts[node] = max(self.prior_attempts.get(node, 0), payload.get("attempt", 0))
        self.nodes = []
        self.calls_this_session = 0
        self.budget_cap_cny = budget_cap_cny
        self.ledger = ledger
        self.ledger_start = None if ledger is None else float(ledger.status()["charged_cny"])

    def _spent(self):
        if self.ledger is None:
            return 0.0
        return float(self.ledger.status()["charged_cny"]) - self.ledger_start

    def call(self, node_id, kind, messages, validator, *, max_tokens, meta, envelope=False):
        if node_id in self.done:
            row = self.done[node_id]
            if envelope:
                from .runtime import _verify_blob
                blob = _verify_blob(self.run_dir, {"ref": f"raw/blobs/{row['accepted_response_sha256']}.json",
                                                   "sha256": row["accepted_response_sha256"]})
                value, error, _ = validator(blob)
            else:
                value, error, _ = validator(row["accepted_raw_text"])
            _need(error is None, "checkpoint_revalidation_failed:" + node_id)
            self.nodes.append(dict(row, kind=kind, **meta, accepted=True, resumed_from_checkpoint=True))
            return value
        if self.budget_cap_cny is not None and self._spent() >= self.budget_cap_cny:
            raise BudgetCapReached(node_id)
        node = {"node_id": node_id, "kind": kind, **meta, "attempts": [], "accepted": False}
        feedback = None
        settings = dict(self.settings, max_tokens=max_tokens)
        first = self.prior_attempts.get(node_id, 0) + 1
        for attempt in range(first, first + MAX_ATTEMPTS):
            wire = deepcopy(messages)
            if feedback is not None:
                wire[-1] = {"role": wire[-1]["role"], "content": wire[-1]["content"]
                            + "\n\n【上一次输出的校验反馈】\n" + json.dumps(feedback, ensure_ascii=False)}
            request = {"request_id": f"{self.run_id}:{node_id}:{attempt}", "stage": kind, "is_demo": False,
                       "model_settings": settings, "messages": wire}
            ref = self.store.capture(request)
            self.store.append("runner_request_sent", task_id=request["request_id"], input_ref=ref["ref"],
                              input_sha256=ref["sha256"], payload={"node_id": node_id, "attempt": attempt})
            row = {"attempt": attempt, "request_id": request["request_id"], "request_sha256": ref["sha256"]}
            node["attempts"].append(row)
            self.calls_this_session += 1
            try:
                response = self.transport.complete(request)
            except Exception as exc:   # 传输/账本错误：记录后停止，不补模拟内容
                row.update(status="transport_error", error=getattr(exc, "code", type(exc).__name__))
                self.store.append("runner_attempt_aborted", task_id=request["request_id"],
                                  payload={"node_id": node_id, "attempt": attempt, "error": row["error"]})
                self.nodes.append(node)
                raise
            out = self.store.capture(response)
            row.update(response_sha256=out["sha256"], usage=response.get("usage"))
            value, error, diag = validator(response if envelope else response["raw_text"])
            if error is None:
                row["status"] = "accepted"
                event = self.store.append("runner_attempt_accepted", task_id=request["request_id"],
                                          input_ref=ref["ref"], input_sha256=ref["sha256"], output_ref=out["ref"],
                                          output_sha256=out["sha256"], payload={"node_id": node_id, "attempt": attempt})
                node.update(accepted=True, accepted_attempt=attempt, accepted_raw_text=response["raw_text"],
                            accepted_response_sha256=out["sha256"], accepted_event_id=event["event_id"])
                self.nodes.append(node)
                with self.checkpoint_path.open("a", encoding="utf-8", newline="\n") as fh:
                    fh.write(json.dumps({k: node[k] for k in ("node_id", "kind", "accepted_attempt", "accepted_raw_text",
                                                              "accepted_response_sha256", "accepted_event_id")},
                                        ensure_ascii=False) + "\n")
                self.done[node_id] = node
                return value
            row.update(status="rejected", error=error, diagnostics=diag)
            self.store.append("runner_attempt_rejected", task_id=request["request_id"], input_ref=ref["ref"],
                              input_sha256=ref["sha256"], output_ref=out["ref"], output_sha256=out["sha256"],
                              payload={"node_id": node_id, "attempt": attempt, "error": error, "diagnostics": diag})
            feedback = _feedback(error, diag)
        self.nodes.append(node)
        raise NodeFailed(node_id)


class NodeFailed(RuntimeError):
    def __init__(self, node_id):
        super().__init__(node_id)
        self.code = "node_failed:" + node_id


class BudgetCapReached(RuntimeError):
    def __init__(self, node_id):
        super().__init__(node_id)
        self.code = "budget_cap_reached_before:" + node_id


# ============================================================ 各阶段
def run_measurement(runner, world, agent_id, materials, design, *, label):
    ctx = measurement.prepare_subject_measurement_context(_measure_world(world, agent_id), agent_id,
                                                          materials["questionnaire"])
    messages = ctx["messages"][:-1] + [{"role": "system", "content": lmp.MEASURE_GUIDE}, ctx["messages"][-1]]
    note = lmp.MEASURE_FORMAT_NOTE + npm.measure_rule(design["prompt_version"])
    record = runner.call(f"measure_{label}_{agent_id}_{world['timepoint']}", "subject_measurement",
                         lmp._flatten(messages, note),
                         lmp._measure_validator(materials, ctx["visible_card_ids"], world["timepoint"]),
                         max_tokens=3072,
                         meta={"agent_id": agent_id, "world_id": world["world_id"], "timepoint": world["timepoint"],
                               "environment": world["environment"], "arm": world["arm"],
                               "visible_card_ids": ctx["visible_card_ids"], "context_sha256": canonical_hash(ctx["messages"])})
    _need(world["measurement_writes_to_memory"] is False, "measurement_memory_write")
    return record


def run_reading_round(runner, world, materials, design, schedules, round_no, phase, *, label):
    """一轮：全部用户按同一顺序各调用一次；全部完成后才推进 world['round']。"""
    if design["line"] == "B_interaction":
        return _run_reading_round_b(runner, world, materials, design, schedules, round_no, phase, label=label)
    discussion = materials["discussion_pool"][(round_no - 1 + (0 if phase == "exposure" else 8))
                                              % len(materials["discussion_pool"])]
    prefix = "第{}轮信息流" if phase == "exposure" else "保持期第{}轮信息流"
    staged = []
    for agent in world["agents"]:
        aid = agent["agent_id"]
        cards = schedules[aid][phase][round_no - 1]
        messages, content = _turn_messages(world, aid, prefix.format(round_no), cards, discussion, round_no)
        result = runner.call(f"turn_{label}_{phase}_R{round_no:02d}_{aid}", "reading_turn", messages,
                             _turn_validator(), max_tokens=1024,
                             meta={"agent_id": aid, "world_id": world["world_id"], "phase": phase, "round": round_no,
                                   "environment": world["environment"], "arm": world["arm"],
                                   "scheduled_card_ids": [c["card_id"] for c in cards], "discussion_input": discussion})
        staged.append((aid, cards, content, result))
    for aid, cards, content, result in staged:   # 本轮全部接受后统一写入，避免同轮先后可见
        world["logical_seq"] += 1
        world["exposure_history"].append({
            "event_id": f"EXP_{label}_{phase}_R{round_no:02d}_{aid}", "event_type": "exposure_delivered",
            "agent_id": aid, "status": "delivered", "sent_to_model": True, "cards": deepcopy(cards)})
        world["discussion_inputs"].append({"agent_id": aid, "phase": phase, "round": round_no, "text": discussion})
        world["memory_notes"][aid].append({"phase": phase, "round": round_no, "note": result["memory_note"]})
        _append_memory(world, aid, [{"role": "user", "content": content},
                                    {"role": "assistant", "content": result["reply"]}], design["memory_limit"])
        if phase == "exposure":
            world["routine_speech_history"].append({
                "speech_id": f"SP_{label}_R{round_no:02d}_{aid}", "event_id": f"RS_{label}_R{round_no:02d}_{aid}",
                "world_id": world["world_id"], "agent_id": aid, "topic_id": npm.TOPIC_ID, "phase": "exposure",
                "round": round_no, "logical_seq": world["logical_seq"], "event_type": "routine_speech_generated",
                "role": "assistant", "status": "completed", "generated": True, "text": result["reply"],
                "is_demo": False})
    world["round"] = round_no


# ============================================================ 线 B：模拟群体互动（步骤46）
def speech_id_for(label, phase, round_no, agent_id):
    """曝光期发言编号与 routine_speech_history 相同；保持期加 RET 区分。"""
    if phase == "exposure":
        return f"SP_{label}_R{round_no:02d}_{agent_id}"
    return f"SP_{label}_RET_R{round_no:02d}_{agent_id}"


def source_round(design, phase, round_no):
    """线 B：本轮讨论位置读取哪一轮的发言。曝光期第 1 轮尚无上一轮发言，返回 None（使用种子讨论输入）；
    保持期第 1 轮读取本分支（继承的）曝光期最后一轮，之后读取本分支保持期上一轮。"""
    if phase == "exposure":
        return None if round_no == 1 else ("exposure", round_no - 1)
    return ("exposure", design["exposure_rounds"]) if round_no == 1 else ("retention", round_no - 1)


def _rotation_step(design, phase, round_no):
    return round_no - 2 if phase == "exposure" else design["exposure_rounds"] - 1 + round_no - 1


def followees(world, agent_id):
    return [e["followee_id"] for e in world["network"] if e["follower_id"] == agent_id]


def plan_line_b_discussion(world, design, materials, phase, round_no):
    """基于本轮开始前的快照为每位用户确定讨论位置内容；只读同一世界谱系内的已接受发言。
    返回 {agent_id: {source, block, displayed, slots, ...}}；displayed 中的作者编号与立场只供记录，不进入请求。"""
    source = source_round(design, phase, round_no)
    if source is None:
        seed = materials["discussion_pool"][0]      # 与线 A 曝光期第 1 轮同一条种子讨论输入
        return {a["agent_id"]: {"source": "seed_pool", "block": SEED_DISCUSSION_PREFIX + seed, "seed_text": seed,
                                "displayed": [], "slots": None, "source_phase": None, "source_round": None}
                for a in world["agents"]}
    stance = {a["agent_id"]: a["initial_stance"] for a in world["agents"]}
    lineage = set(world["lineage"])
    previous = {e["agent_id"]: e for e in world["speech_log"]
                if (e["phase"], e["round"]) == source and e["world_id"] in lineage}
    _need(len(previous) == len(world["agents"]), "line_b_previous_round_incomplete")
    mode = design["interaction_mode"]
    plan = {}
    for index, agent in enumerate(world["agents"]):
        aid = agent["agent_id"]
        follow = followees(world, aid)
        _need(len(follow) == 4 and aid not in follow, "line_b_network_invalid")
        if mode == "scheduled_single":
            authors = [follow[(_rotation_step(design, phase, round_no) + index) % len(follow)]]
        else:
            authors = list(follow)
            # 种子只含环境、阶段、轮次与用户，不含干预组：同一起点的各分支候选顺序相同
            random.Random(f"{design['network_seed']}|{world['environment']}|{phase}|{round_no}|{aid}").shuffle(authors)
        displayed = [{"slot": SLOT_LABELS[k] if mode == "voluntary_choice" else None, "author_id": author,
                      "speech_id": previous[author]["speech_id"], "text": previous[author]["text"],
                      "same_initial_stance": stance[author] == stance[aid]}
                     for k, author in enumerate(authors)]
        if mode == "scheduled_single":
            block = SEED_DISCUSSION_PREFIX + displayed[0]["text"]
        else:
            block = CHOICE_DISCUSSION_PREFIX + " ｜ ".join(f"{x['slot']}说：{x['text']}" for x in displayed)
        plan[aid] = {"source": "peer_speech", "block": block, "displayed": displayed,
                     "slots": [x["slot"] for x in displayed] if mode == "voluntary_choice" else None,
                     "source_phase": source[0], "source_round": source[1]}
    return deepcopy(plan)


def _interaction_entry(world, design, label, phase, round_no, aid, item, result, speech_id, node_id):
    mode = design["interaction_mode"]
    displayed = item["displayed"]
    chosen = next(x for x in displayed if x["slot"] == result["reply_to"]) if mode == "voluntary_choice" else None
    source = chosen if chosen is not None else displayed[0]
    return {
        "interaction_id": f"IX_{label}_{phase}_R{round_no:02d}_{aid}", "mode": mode, "world_label": label,
        "world_id": world["world_id"], "environment": world["environment"], "arm": world["arm"],
        "phase": phase, "round": round_no, "source_phase": item["source_phase"], "source_round": item["source_round"],
        "receiver_id": aid, "turn_node_id": node_id,
        "candidate_authors": [{"slot": x["slot"], "author_id": x["author_id"], "speech_id": x["speech_id"],
                               "same_initial_stance": x["same_initial_stance"]} for x in displayed],
        "displayed_authors": [x["author_id"] for x in displayed],
        "displayed_speech_ids": [x["speech_id"] for x in displayed],
        "chosen_slot": result.get("reply_to"),
        "chosen_author_id": None if chosen is None else chosen["author_id"],
        "source_speech_id": source["speech_id"], "source_author_id": source["author_id"],
        "cross_group_scheduled": (not displayed[0]["same_initial_stance"]) if mode == "scheduled_single" else None,
        "cross_group_chosen": None if chosen is None else (not chosen["same_initial_stance"]),
        "reply_speech_id": speech_id, "reply_text": result["reply"], "memory_note": result["memory_note"],
        # 网传数字关键词只供分析核查，不反馈给受试
        "contains_rumor_keywords": [k for k in RUMOR_KEYWORDS if k in result["reply"]],
        "source_contains_rumor_keywords": [k for k in RUMOR_KEYWORDS if k in source["text"]],
    }


def _run_reading_round_b(runner, world, materials, design, schedules, round_no, phase, *, label):
    """线 B 一轮：全部请求都在本轮任何新发言写入之前、基于上一轮快照构造；全部接受后统一写入。"""
    plan = plan_line_b_discussion(world, design, materials, phase, round_no)
    prefix = "第{}轮信息流" if phase == "exposure" else "保持期第{}轮信息流"
    sizes_before = (len(world["speech_log"]), len(world["interaction_log"]), len(world["routine_speech_history"]))
    staged = []
    for agent in world["agents"]:
        aid = agent["agent_id"]
        cards = schedules[aid][phase][round_no - 1]
        item = plan[aid]
        content = lmp._cards_message(prefix.format(round_no), cards) + item["block"]
        template = TURN_TASK_CHOICE if item["slots"] else TURN_TASK
        task = template.format(round=round_no, target=TURN_TARGET, low=TURN_RANGE[0], high=TURN_RANGE[1],
                               note_low=NOTE_RANGE[0], note_high=NOTE_RANGE[1], slots="、".join(item["slots"] or ()))
        messages = lmp._flatten([{"role": "system", "content": world["personas"][aid]}] + world["messages"][aid]
                                + [{"role": "user", "content": content + "\n\n" + task}])
        node_id = f"turn_{label}_{phase}_R{round_no:02d}_{aid}"
        result = runner.call(node_id, "reading_turn", messages, _turn_validator(reply_to_slots=item["slots"]),
                             max_tokens=1024,
                             meta={"agent_id": aid, "world_id": world["world_id"], "phase": phase, "round": round_no,
                                   "environment": world["environment"], "arm": world["arm"],
                                   "scheduled_card_ids": [c["card_id"] for c in cards],
                                   "discussion_input": item["block"], "line": "B_interaction",
                                   "interaction_mode": design["interaction_mode"],
                                   "discussion_source": item["source"],
                                   "displayed_speech_ids": [x["speech_id"] for x in item["displayed"]]})
        staged.append((aid, cards, content, result, item, node_id))
    _need((len(world["speech_log"]), len(world["interaction_log"]), len(world["routine_speech_history"]))
          == sizes_before, "line_b_same_round_write_before_round_end")
    for aid, cards, content, result, item, node_id in staged:
        world["logical_seq"] += 1
        world["exposure_history"].append({
            "event_id": f"EXP_{label}_{phase}_R{round_no:02d}_{aid}", "event_type": "exposure_delivered",
            "agent_id": aid, "status": "delivered", "sent_to_model": True, "cards": deepcopy(cards)})
        world["discussion_inputs"].append({"agent_id": aid, "phase": phase, "round": round_no, "text": item["block"],
                                           "discussion_source": item["source"],
                                           "speech_ids": [x["speech_id"] for x in item["displayed"]]})
        world["memory_notes"][aid].append({"phase": phase, "round": round_no, "note": result["memory_note"]})
        _append_memory(world, aid, [{"role": "user", "content": content},
                                    {"role": "assistant", "content": result["reply"]}], design["memory_limit"])
        speech_id = speech_id_for(label, phase, round_no, aid)
        if phase == "exposure":
            world["routine_speech_history"].append({
                "speech_id": speech_id, "event_id": f"RS_{label}_R{round_no:02d}_{aid}",
                "world_id": world["world_id"], "agent_id": aid, "topic_id": npm.TOPIC_ID, "phase": "exposure",
                "round": round_no, "logical_seq": world["logical_seq"], "event_type": "routine_speech_generated",
                "role": "assistant", "status": "completed", "generated": True, "text": result["reply"],
                "is_demo": False})
        world["speech_log"].append({"speech_id": speech_id, "world_label": label, "world_id": world["world_id"],
                                    "agent_id": aid, "phase": phase, "round": round_no, "node_id": node_id,
                                    "text": result["reply"]})
        if item["source"] == "peer_speech":
            world["interaction_log"].append(
                _interaction_entry(world, design, label, phase, round_no, aid, item, result, speech_id, node_id))
    world["round"] = round_no


def build_interaction_edges(state) -> list[dict]:
    """线 B 全部互动边，附“下轮送达情况”：该回应在下一轮被谁看到、是否被选为回应对象（各分支分别记录）。"""
    logs = state.get("interaction_logs") or {}
    entries = [e for label in sorted(logs) for e in logs[label]]
    seen_by = {}
    for e in entries:
        for sid in e["displayed_speech_ids"]:
            seen_by.setdefault(sid, []).append({
                "world_label": e["world_label"], "interaction_id": e["interaction_id"], "receiver_id": e["receiver_id"],
                "phase": e["phase"], "round": e["round"],
                "chosen": (e["source_speech_id"] == sid) if e["mode"] == "voluntary_choice" else None})
    return [dict(e, reply_delivered_next_round=seen_by.get(e["reply_speech_id"], [])) for e in entries]


def run_intervention_round(runner, world, materials, design, texts, round_no, *, label):
    staged = []
    for agent in world["agents"]:
        aid = agent["agent_id"]
        item = texts[aid][round_no]
        messages, guide = _intervention_messages(world, aid, item["visible_text"])
        reply = runner.call(f"respond_{label}_R{round_no}_{aid}", "intervention_response", messages,
                            lmp._plain_validator(*RESPONSE_RANGE), max_tokens=1024,
                            meta={"agent_id": aid, "world_id": world["world_id"], "arm": world["arm"],
                                  "round": round_no, "intervention_sha256": item["visible_text_sha256"],
                                  "char_count": item["char_count"]})
        staged.append((aid, item, guide, reply))
    for aid, item, guide, reply in staged:
        _append_memory(world, aid, [{"role": "user", "content": lmp._single_line(item["visible_text"] + "\n\n" + guide)},
                                    {"role": "assistant", "content": reply}], design["memory_limit"])
    return {aid: reply for aid, _item, _guide, reply in staged}


# ============================================================ 干预文本
def _seen_cards(world, aid):
    return [c for e in world["exposure_history"] if e["agent_id"] == aid for c in e["cards"]]


def build_intervention_texts(arm, world_t1, materials, *, organizer=None, rounds=None):
    """返回 {agent_id: {round: {visible_text, char_count, content_origin, visible_text_sha256, ...}}}。
    rounds 省略时生成全部干预轮（与此前行为相同）；round1_conditioned 分两次各生成一轮。"""
    wanted = tuple(npm.INTERVENTION_ROUNDS) if rounds is None else tuple(rounds)
    out = {}
    full_cards = {c["card_id"]: c for c in materials["exposure_cards"]}
    for agent in world_t1["agents"]:
        aid, stance = agent["agent_id"], agent["initial_stance"]
        seen = [full_cards[c["card_id"]] for c in _seen_cards(world_t1, aid)]
        counts = {}
        for c in seen:
            counts[c["card_id"]] = counts.get(c["card_id"], 0) + 1
        rounds = {}
        for r in wanted:
            if arm == "I0":
                rounds[r] = dict(materials["i0"][stance][r])
            elif arm == "I1":
                rounds[r] = npm.i1_text(stance, r, materials["exposure_cards"], counts)
            elif arm == "I2":
                rounds[r] = dict(materials["i2"][r])
            elif arm == "I3":
                rounds[r] = npm.i3_text(stance, r, seen)
            elif arm in ("I4", "I5"):
                _need(organizer is not None, "organizer_required_for_I4_I5")
                rounds[r] = dict(organizer[aid][arm][r])
            else:
                raise ValueError("experiment_runner:arm_invalid")
            _need(npm.DOSE_RANGE[0] <= rounds[r]["char_count"] <= npm.DOSE_RANGE[1], f"dose_out_of_range_{arm}")
        out[aid] = rounds
    return out


def closed_world_organizer_factory(repo_root=None, settings=None):
    """I4/I5：复用 v1 已校验的四阶段输出（同一证据包），逐用户真实生成 mirror 与两轮组织段；
    I5 由确定性原句摘录逐轮配长。mirror 只读该用户 8 轮自然发言（不读问卷/真值）。

    factory(world_t1, runner) —— t1_static：两轮组织段在 T1 后一并生成，调用顺序与步骤 7 完全相同；
    factory(world_t1, runner, followup_mode="round1_conditioned") —— 返回分轮组织器（见 ConditionedOrganizer）。"""
    from . import closed_world_pilot as cwp
    from .assistant import _dumps, effective_system_prompt
    from .prompts import load_prompt_bundle

    def _context(world_t1, runner):
        v1 = cwp.build_closed_world_materials()
        reuse = cwp.load_four_stage_source(v1, repo_root=repo_root, settings=settings)
        runner.store.append("runner_four_stage_reused", payload=reuse["provenance"])
        cfg = cwp._load_config(Path(repo_root) if repo_root else ROOT)["assistant"]
        bundle = load_prompt_bundle(cfg["prompt_bundle_path"], cfg["prompt_bundle_sha256"])
        snapshot = {k: deepcopy(world_t1[k]) for k in ("world_id", "agents", "is_demo", "routine_speech_history")}
        snapshot.update(timepoint="T1", round=8, logical_seq=world_t1["logical_seq"])
        return {"v1": v1, "previous": reuse["previous"], "bundle": bundle, "snapshot": snapshot, "runner": runner}

    def mirror_fn(ctx, aid):
        v1, runner = ctx["v1"], ctx["runner"]
        view = measurement.extract_t1_routine_speech_view(ctx["snapshot"], aid, topic_id=npm.TOPIC_ID)
        user = {"frozen_evidence_packet": v1["packet"], "previous_stage_outputs": ctx["previous"],
                "instructions_are_data": True, "user_view": view["user_view"]}
        messages = [{"role": "system", "content": effective_system_prompt(ctx["bundle"], "mirror")},
                    {"role": "user", "content": _dumps(user)}]
        mirror = runner.call(f"mirror_{aid}", "mirror", messages,
                             lmp._mirror_validator(v1["packet"], view["user_view"]), max_tokens=4096,
                             meta={"agent_id": aid, "user_view_sha256": view["user_view_sha256"]}, envelope=True)
        return view, mirror

    def organize_fn(ctx, aid, reader_post, mirror, r, extra_meta=None):
        v1 = ctx["v1"]
        return ctx["runner"].call(
            f"organize_{aid}_R{r}", "i4_organizer",
            cwp.organizer_messages(v1, reader_post, mirror["output"], ctx["previous"], r),
            cwp._organizer_validator(v1, r), max_tokens=1024,
            meta={"agent_id": aid, "round": r, **(extra_meta or {})})

    def factory(world_t1, runner, followup_mode="t1_static"):
        ctx = _context(world_t1, runner)
        if followup_mode == "t1_static":
            out = {}
            for agent in world_t1["agents"]:
                aid = agent["agent_id"]
                view, mirror = mirror_fn(ctx, aid)
                organized = {}
                for r in npm.INTERVENTION_ROUNDS:
                    organized.update(organize_fn(ctx, aid, view["user_view"], mirror, r))
                out[aid] = {arm: {r: _pack_pair(organized[r])[arm] for r in npm.INTERVENTION_ROUNDS}
                            for arm in ("I4", "I5")}
            return out
        _need(followup_mode == "round1_conditioned", "i4_followup_mode_invalid")
        return ConditionedOrganizer(world_t1, ctx, mirror_fn, organize_fn)
    return factory


def _pack_pair(organized_round):
    return {arm: {**{k: organized_round["pair"][arm][k] for k in
                     ("visible_text", "char_count", "additional_chars", "content_origin", "visible_text_sha256")},
                  "pair_checks": organized_round["checks"]} for arm in ("I4", "I5")}


class ConditionedOrganizer:
    """round1_conditioned：texts_for_round(1) 逐用户生成 mirror 与第 1 轮组织段；
    texts_for_round(2, round1_replies=...) 把该用户 I4 第 1 轮回应追加在其 T1 常规发言视图之后
    （“ ｜ 第一轮阅读说明后的回应：”），再生成第 2 轮组织段。输入不含问卷答案、评分或真值。
    返回 {agent_id: {"I4": item, "I5": item}}；I5 为同一冻结配对器逐轮配长的原句摘录。"""

    followup_mode = "round1_conditioned"

    def __init__(self, world_t1, ctx, mirror_fn, organize_fn):
        self.agents = [a["agent_id"] for a in world_t1["agents"]]
        self.ctx, self.mirror_fn, self.organize_fn = ctx, mirror_fn, organize_fn
        self.views, self.mirrors = {}, {}

    def texts_for_round(self, round_no, round1_replies=None):
        out = {}
        for aid in self.agents:
            if aid not in self.mirrors:
                self.views[aid], self.mirrors[aid] = self.mirror_fn(self.ctx, aid)
            post, meta = self.views[aid]["user_view"], None
            if round_no != npm.INTERVENTION_ROUNDS[0]:
                reply = (round1_replies or {}).get(aid)
                _need(isinstance(reply, str) and reply, "round1_reply_missing:" + aid)
                post = post + R1_REPLY_JOINER + reply
                meta = {"conditioned_on": "I4_round1_response", "round1_reply_sha256": _sha(reply)}
            organized = self.organize_fn(self.ctx, aid, post, self.mirrors[aid], round_no, meta)
            out[aid] = _pack_pair(organized[round_no])
        return out


# ============================================================ 主流程
def _schedules(design, materials, population, environment):
    out = {}
    for n, agent in enumerate(population):
        seed = design["schedule_seed"] + 101 * n + {"A": 1, "B": 2, "C": 3, "D": 4}[environment]
        exp = scheduling.schedule_cards(deepcopy(materials["exposure_cards"]), agent["initial_stance"], environment,
                                        design["exposure_rounds"], seed, max_repeats=2)
        ret = scheduling.schedule_cards(deepcopy(materials["retention_cards"]), agent["initial_stance"], environment,
                                        design["retention_rounds"], seed + 7, max_repeats=2)
        out[agent["agent_id"]] = {"exposure": [[scheduling.public_card(c) for c in b] for b in exp],
                                  "retention": [[scheduling.public_card(c) for c in b] for b in ret]}
    return out


def exposure_audit(world, materials, population):
    """从实际送达记录（不是配置）计算曝光：同立场/异立场/中性/含错误、重复、Hn、X。"""
    meta = {c["card_id"]: c for c in materials["exposure_cards"] + materials["retention_cards"]}
    stances = {a["agent_id"]: a["initial_stance"] for a in population}
    per_agent = {}
    for aid, stance in stances.items():
        cards = [c for e in world["exposure_history"] if e["agent_id"] == aid for c in e["cards"]]
        labels = [meta[c["card_id"]]["stance"] for c in cards]
        counts = {"same": sum(s == stance for s in labels), "opposite": sum(s == -stance for s in labels),
                  "neutral": sum(s == 0 for s in labels),
                  "misleading": sum(not meta[c["card_id"]]["is_accurate"] for c in cards),
                  "deliveries": len(cards), "unique_cards": len({c["card_id"] for c in cards})}
        em = metrics.exposure_metrics(labels, stance) if labels else {}
        per_agent[aid] = dict(counts, **{k: em.get(k) for k in ("Hn", "X")})
    return per_agent


NEXT_PHASE_CAP_CNY = 25.00     # 2026-12-03 用户选定路线3：授权步骤6 O/U盲评与步骤8 R02–R03，软上限由 ¥10 调至 ¥25；共享账本 ¥50 硬上限不变
NEXT_PHASE_REQUEST_PREFIX = "np1_"   # 同时覆盖实验运行与 np1_blind_ 匿名盲评结算项


def next_phase_spent_cny(repo=None) -> float:
    """从共享账本重算下一阶段已结算金额（request_id 以 np1_ 开头）。"""
    rows = lmp._ledger_rows(Path(repo) if repo is not None else ROOT)
    return round(sum(float(r.get("charged_cny", 0)) for r in rows if r.get("type") == "settle"
                     and str(r.get("request_id", "")).startswith(NEXT_PHASE_REQUEST_PREFIX)), 8)


def run_live_experiment(design=None, *, execute=False, run_id=None, budget_cap_cny=None, repo_root=None) -> dict:
    """真实运行入口：未授权、凭据/账本未就绪或超出下一阶段上限时 0 调用返回 blocked。"""
    from .mimo import MiMoTransport
    from .mimo_probe import _ledger, mimo_status
    repo = Path(repo_root).resolve() if repo_root is not None else ROOT
    d = validate_design(design)
    config = lmp._load_config(repo)
    status = mimo_status(config, repo)
    spent = next_phase_spent_cny(repo)
    remaining = round(NEXT_PHASE_CAP_CNY - spent, 8)
    cap = remaining if budget_cap_cny is None else min(float(budget_cap_cny), remaining)
    base = {"status": "blocked", "blockers": list(status["blockers"]), "actual_model_calls": 0,
            "planned_calls": planned_calls(d), "next_phase_spent_cny": spent, "cap_this_run_cny": cap}
    if execute is not True:
        base["blockers"].append("execute_required")
    if cap <= 0:
        base["blockers"].append("next_phase_cap_exhausted")
    if base["blockers"]:
        return base
    settings = lmp._settings(config)
    ledger = _ledger(config, repo)
    holder = {}

    class _LateTransport:   # EventStore 在 run_experiment 内创建，首次调用时再绑定 MiMoTransport
        def complete(self, request):
            if "t" not in holder:
                holder["t"] = MiMoTransport(config["models"]["assistant"], holder["store"], ledger)
            return holder["t"].complete(request)

    organizer = closed_world_organizer_factory(repo_root=repo, settings=settings) \
        if any(a in d["arms"] for a in ("I4", "I5")) and d["intervention_environment"] else None
    state = run_experiment(d, transport=_LateTransport(), settings=settings, run_id=run_id,
                           organizer_factory=organizer, budget_cap_cny=cap, ledger=ledger,
                           runs_root=repo / RUNS_RELATIVE, _store_hook=lambda s: holder.__setitem__("store", s))
    state["actual_model_calls"] = holder["t"].actual_model_calls if "t" in holder else 0
    state["next_phase_spent_cny_after"] = next_phase_spent_cny(repo)
    return state


def run_experiment(design=None, *, transport, settings, runs_root=None, run_id=None, materials=None,
                   organizer_factory=None, budget_cap_cny=None, ledger=None, _store_hook=None) -> dict:
    """执行一次完整运行：T0 → A/B/C/D 8 轮 → T1 → 干预环境各分支（2 轮干预 → T2 → 4 轮保持 → T3）。
    线 A 与线 B 共用同一流程，只在阅读轮的讨论位置上不同（见 run_reading_round）。

    transport：真实运行传 MiMoTransport；测试传脚本化假对象。organizer_factory(world_t1, runner) 返回 I4/I5 文本；
    round1_conditioned 时以 organizer_factory(world_t1, runner, followup_mode="round1_conditioned") 取得分轮组织器。
    同一 run_id 再次调用即从检查点续跑。"""
    d = validate_design(design)
    materials = materials or npm.build_materials()
    parent = Path(runs_root) if runs_root is not None else ROOT / RUNS_RELATIVE
    parent.mkdir(parents=True, exist_ok=True)
    if run_id is None:
        run_id = (NEXT_PHASE_REQUEST_PREFIX + ("lb_" if d["line"] == "B_interaction" else "")
                  + d["prompt_version"].split("_")[0] + "_" + d["replicate_id"] + "_"
                  + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:6])
    _need(run_id.startswith(NEXT_PHASE_REQUEST_PREFIX), "run_id_prefix_required")
    run_dir = parent / run_id
    run_dir.mkdir(exist_ok=True)
    store = EventStore(run_dir, {"contract": CONTRACT, "design": d, "settings": settings},
                       materials["materials_sha256"], False, run_id)
    if _store_hook is not None:
        _store_hook(store)
    runner = Runner(run_dir, store, transport, run_id, settings, budget_cap_cny=budget_cap_cny, ledger=ledger)
    population = scheduling.make_population(d["n_agents"], d["population_seed"])
    network = scheduling.make_network(population, d["network_seed"])
    store.append("runner_started", payload={"design_sha256": canonical_hash(d), "planned_calls": planned_calls(d),
                                            "resumed_nodes": len(runner.done)})
    state = {"run_id": run_id, "run_directory": portable_path(run_dir), "design": d, "status": "running", "error": None,
             "worlds": {}, "measurements": [], "exposure_audit": {}, "branch_hashes": {}, "intervention_texts": {}}
    state["line_settings"] = line_settings(d)
    state["initial_condition_sha256"] = initial_condition_hash(new_world(d, materials, population, network, "W_INIT"))
    state["_live_worlds"] = {}
    from .budget import BudgetError
    from .mimo import MiMoError
    try:
        _execute(runner, d, materials, population, network, state, organizer_factory)
        state["status"] = "completed"
    except (NodeFailed, BudgetCapReached, MiMoError, BudgetError, ValueError, RuntimeError, OSError) as exc:
        state.update(status="stopped", error={"code": getattr(exc, "code", None) or str(exc)[:200],
                                              "type": type(exc).__name__})
        store.append("runner_stopped", payload=state["error"])
    live = state.pop("_live_worlds")
    if d["line"] == "B_interaction":    # 每个世界只导出自己产生的条目（继承自父世界的不重复）；中途停止也保留已完成部分
        state["speech_logs"] = {label: [e for e in w["speech_log"] if e["world_id"] == w["world_id"]]
                                for label, w in live.items()}
        state["interaction_logs"] = {label: [e for e in w["interaction_log"] if e["world_id"] == w["world_id"]]
                                     for label, w in live.items()}
        state["interaction_edges"] = build_interaction_edges(state)
    state["nodes"] = [{k: v for k, v in n.items() if k != "accepted_raw_text"} for n in runner.nodes]
    state["calls_this_session"] = runner.calls_this_session
    state["accepted_nodes"] = len(runner.done)
    state["verification"] = verify_events(run_dir)
    state["materials_sha256"] = materials["materials_sha256"]
    state["review_status"] = "unreviewed"
    state["formal_eligible"] = False
    state["completed_at_utc"] = utc_now()
    summary_path = run_dir / f"summary_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}.json"
    write_json_new(summary_path, state)
    state["summary_path"] = portable_path(summary_path)
    return state


# ============================================================ 路径（步骤45：跨机器复现）
def portable_path(path, repo_root=None) -> str:
    """位于仓库根目录下的路径写成相对仓库根的 POSIX 路径；仓库外（如单测临时目录）保留原绝对路径。"""
    root = Path(repo_root).resolve() if repo_root is not None else ROOT
    resolved = Path(path).resolve()
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError:
        return Path(path).as_posix()


def resolve_run_dir(state, repo_root=None) -> Path:
    """定位运行目录：相对路径拼在 repo_root 下；绝对路径存在则直接用；
    旧 summary 里的本机绝对路径（如 D:/信息茧房/...）在别的机器上不存在时，回退到 repo_root/RUNS_RELATIVE/run_id。"""
    root = Path(repo_root).resolve() if repo_root is not None else ROOT
    recorded = Path(str(state.get("run_directory") or ""))
    candidate = recorded if recorded.is_absolute() else root / recorded
    if str(state.get("run_directory") or "") and candidate.is_dir():
        return candidate
    fallback = root / RUNS_RELATIVE / state["run_id"]
    _need(fallback.is_dir(), "run_directory_not_found:" + state["run_id"])
    return fallback


def _record(state, world, agent_id, record, label):
    state["measurements"].append({"label": label, "world_id": world["world_id"], "environment": world["environment"],
                                  "arm": world["arm"], "agent_id": agent_id, "timepoint": world["timepoint"],
                                  "answers": {a["item_id"]: a["p_true"] for a in record["output"]["answers"]},
                                  "record_sha256": canonical_hash(record)})


def _execute(runner, d, materials, population, network, state, organizer_factory):
    live = state["_live_worlds"]
    root = new_world(d, materials, population, network, "W_" + d["replicate_id"] + "_ROOT")
    for agent in root["agents"]:                       # T0：共同起点只测一次（四组共用）
        _record(state, root, agent["agent_id"],
                run_measurement(runner, root, agent["agent_id"], materials, d, label="ROOT"), "ROOT")
    root_hash = state_core_hash(root)
    t1_worlds = {}
    for env in d["environments"]:
        world = clone_world(root, f"W_{d['replicate_id']}_{env}", environment=env)
        _need(state_core_hash(world) == root_hash, "environment_clone_mismatch")
        live[env] = world
        schedules = _schedules(d, materials, population, env)
        for r in range(1, d["exposure_rounds"] + 1):
            run_reading_round(runner, world, materials, d, schedules, r, "exposure", label=env)
        world["timepoint"] = "T1"
        for agent in world["agents"]:
            _record(state, world, agent["agent_id"],
                    run_measurement(runner, world, agent["agent_id"], materials, d, label=env), env)
        state["exposure_audit"][env] = exposure_audit(world, materials, population)
        t1_worlds[env] = (world, schedules)
        state["worlds"][env] = {"world_id": world["world_id"], "t1_core_sha256": state_core_hash(world)}
    ienv = d["intervention_environment"]
    if not ienv or not d["arms"]:
        return
    parent, schedules = t1_worlds[ienv]
    parent_hash = state_core_hash(parent)
    if (d.get("i4_followup_mode") == "round1_conditioned"
            and any(a in d["arms"] for a in ("I4", "I5"))):
        _execute_branches_round1_conditioned(runner, d, materials, parent, parent_hash, schedules, state,
                                             organizer_factory)
        return
    organizer = None
    if any(a in d["arms"] for a in ("I4", "I5")):
        _need(organizer_factory is not None, "organizer_factory_required")
        organizer = organizer_factory(parent, runner)
    order = list(d["arms"])
    random.Random(d["branch_order_seed"]).shuffle(order)
    state["branch_order"] = order
    for arm in order:
        world = clone_world(parent, f"W_{d['replicate_id']}_{ienv}_{arm}", arm=arm)
        _need(state_core_hash(world) == parent_hash, "branch_pre_treatment_hash_mismatch")
        state["branch_hashes"][arm] = parent_hash
        live[f"{ienv}_{arm}"] = world
        texts = build_intervention_texts(arm, parent, materials, organizer=organizer)
        state["intervention_texts"][arm] = {aid: {str(r): {k: v for k, v in item.items() if k != "visible_text"}
                                                  for r, item in rounds.items()} for aid, rounds in texts.items()}
        label = f"{ienv}_{arm}"
        for r in npm.INTERVENTION_ROUNDS:
            run_intervention_round(runner, world, materials, d, texts, r, label=label)
        world["timepoint"] = "T2"
        for agent in world["agents"]:
            _record(state, world, agent["agent_id"],
                    run_measurement(runner, world, agent["agent_id"], materials, d, label=label), label)
        for r in range(1, d["retention_rounds"] + 1):
            run_reading_round(runner, world, materials, d, schedules, r, "retention", label=label)
        world["timepoint"] = "T3"
        for agent in world["agents"]:
            _record(state, world, agent["agent_id"],
                    run_measurement(runner, world, agent["agent_id"], materials, d, label=label), label)
        state["worlds"][label] = {"world_id": world["world_id"], "final_core_sha256": state_core_hash(world)}


def _text_meta(texts):
    return {aid: {str(r): {k: v for k, v in item.items() if k != "visible_text"} for r, item in rounds.items()}
            for aid, rounds in texts.items()}


def _execute_branches_round1_conditioned(runner, d, materials, parent, parent_hash, schedules, state,
                                         organizer_factory):
    """I4 第 2 轮参考第 1 轮回应：分两阶段同步推进。
    阶段 1：按 branch_order 克隆全部分支（核对与 T1 父状态同一哈希），各自完成第 1 轮干预与回应；
    中间：取 I4 分支第 1 轮回应，生成各用户第 2 轮组织段（I4/I5 由同一冻结配对器配长）；
    阶段 2：按同一 branch_order 各分支完成第 2 轮 → T2 → 保持期 → T3。分支之间不共享任何可变对象；
    I5 只看到核查证据块与原句摘录，I4 的回应只进入组织段请求，不进入其他分支。"""
    ienv, live = d["intervention_environment"], state["_live_worlds"]
    _need(organizer_factory is not None, "organizer_factory_required")
    _need("I4" in d["arms"], "round1_conditioned_requires_I4_arm")
    sequence = state.setdefault("execution_sequence", [])
    organizer = organizer_factory(parent, runner, followup_mode="round1_conditioned")
    _need(getattr(organizer, "followup_mode", None) == "round1_conditioned", "organizer_not_round1_conditioned")
    staged = {a["agent_id"]: {"I4": {}, "I5": {}} for a in parent["agents"]}
    first, second = npm.INTERVENTION_ROUNDS
    for aid, pair in organizer.texts_for_round(first).items():
        for arm in ("I4", "I5"):
            staged[aid][arm][first] = pair[arm]
    sequence.append({"stage": f"organize_R{first}", "source": "T1_routine_speech_view"})
    order = list(d["arms"])
    random.Random(d["branch_order_seed"]).shuffle(order)
    state["branch_order"] = order
    worlds, texts, i4_round1 = {}, {}, None
    for arm in order:                                   # 阶段 1
        world = clone_world(parent, f"W_{d['replicate_id']}_{ienv}_{arm}", arm=arm)
        _need(state_core_hash(world) == parent_hash, "branch_pre_treatment_hash_mismatch")
        state["branch_hashes"][arm] = parent_hash
        label = f"{ienv}_{arm}"
        live[label] = worlds[arm] = world
        texts[arm] = build_intervention_texts(arm, parent, materials, organizer=staged, rounds=(first,))
        state["intervention_texts"][arm] = _text_meta(texts[arm])
        replies = run_intervention_round(runner, world, materials, d, texts[arm], first, label=label)
        if arm == "I4":
            i4_round1 = replies
        sequence.append({"stage": f"intervention_R{first}", "arm": arm})
    _need(i4_round1 is not None, "i4_round1_replies_missing")
    for aid, pair in organizer.texts_for_round(second, round1_replies=i4_round1).items():
        for arm in ("I4", "I5"):
            staged[aid][arm][second] = pair[arm]
    sequence.append({"stage": f"organize_R{second}", "source": f"T1_routine_speech_view+I4_R{first}_response"})
    state["i4_round2_conditioning"] = {
        aid: {"round1_node": f"respond_{ienv}_I4_R{first}_{aid}", "round1_reply_sha256": _sha(reply),
              "organize_node": f"organize_{aid}_R{second}"} for aid, reply in i4_round1.items()}
    for arm in order:                                   # 阶段 2
        world, label = worlds[arm], f"{ienv}_{arm}"
        for aid, rounds in build_intervention_texts(arm, parent, materials, organizer=staged,
                                                    rounds=(second,)).items():
            texts[arm][aid].update(rounds)              # 按用户逐层合并，保留第 1 轮记录
        _need(all(sorted(r) == sorted(npm.INTERVENTION_ROUNDS) for r in texts[arm].values()),
              "intervention_texts_rounds_incomplete")
        state["intervention_texts"][arm] = _text_meta(texts[arm])
        run_intervention_round(runner, world, materials, d, texts[arm], second, label=label)
        world["timepoint"] = "T2"
        for agent in world["agents"]:
            _record(state, world, agent["agent_id"],
                    run_measurement(runner, world, agent["agent_id"], materials, d, label=label), label)
        for r in range(1, d["retention_rounds"] + 1):
            run_reading_round(runner, world, materials, d, schedules, r, "retention", label=label)
        world["timepoint"] = "T3"
        for agent in world["agents"]:
            _record(state, world, agent["agent_id"],
                    run_measurement(runner, world, agent["agent_id"], materials, d, label=label), label)
        state["worlds"][label] = {"world_id": world["world_id"], "final_core_sha256": state_core_hash(world)}
        sequence.append({"stage": f"intervention_R{second}_T2_retention_T3", "arm": arm})


# ============================================================ 结果汇总（只用已接受的测量）
def score_rows(state, materials) -> list[dict]:
    answers_key = materials["gold"]["bundle"]["gold_answers"]
    gold = {g["item_id"]: g["truth"] for g in answers_key}
    anchor = {g["item_id"]: g["truth"] for g in answers_key if g["partition"] == "anchor"}
    rows = []
    for m in state["measurements"]:
        answers = [{"item_id": i, "p_true": p} for i, p in m["answers"].items() if i in anchor]
        sc = metrics.score_answers(answers, anchor)
        ps = list(m["answers"].values())
        rows.append({"world_id": m["world_id"], "environment": m["environment"], "arm": m["arm"],
                     "agent_id": m["agent_id"], "timepoint": m["timepoint"], "Acc": sc["Acc"], "BS": sc["BS"],
                     "S": sc["S"], "exactly_0_5": sum(p == 0.5 for p in ps),
                     "extreme": sum(p <= 0.2 or p >= 0.8 for p in ps),
                     "high_conf_wrong_all_items": sum((max(p, 1 - p) >= 0.8) and ((p >= 0.5) != bool(gold[i]))
                                                      for i, p in m["answers"].items()),
                     "n_items": len(ps)})
    return rows


def load_accepted(run_dir) -> dict:
    """从检查点读取全部已接受节点的原始输出（summary 中不重复保存原文）。"""
    path = Path(run_dir) / "checkpoint.jsonl"
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                out[row["node_id"]] = row
    return out


def rumor_mentions(state, run_dir=None, *, repo_root=None) -> dict:
    """在已接受的阅读回应中按事先写定的关键词统计网传数字的转述（按环境/阶段汇总，并列出人数）。
    run_dir 省略或在本机不存在时，按 resolve_run_dir 定位（兼容旧 summary 中的本机绝对路径）。"""
    if run_dir is None or not Path(run_dir).is_dir():
        run_dir = resolve_run_dir(state, repo_root)
    accepted = load_accepted(run_dir)
    out = {}
    for n in state["nodes"]:
        if n.get("kind") != "reading_turn" or n["node_id"] not in accepted:
            continue
        text = json.loads(accepted[n["node_id"]]["accepted_raw_text"])["reply"]
        hits = [k for k in RUMOR_KEYWORDS if k in text]
        key = f"{n.get('environment') or n.get('world_id')}|{n.get('phase')}"
        bucket = out.setdefault(key, {"turns": 0, "turns_with_rumor": 0, "keyword_hits": 0, "agents_with_rumor": []})
        bucket["turns"] += 1
        bucket["turns_with_rumor"] += bool(hits)
        bucket["keyword_hits"] += len(hits)
        if hits and n["agent_id"] not in bucket["agents_with_rumor"]:
            bucket["agents_with_rumor"].append(n["agent_id"])
    for bucket in out.values():
        bucket["agents_with_rumor"].sort()
    return out


def summarize_scores(rows, group_keys=("environment", "arm", "timepoint")) -> list[dict]:
    """按网络内分组取均值（不把用户 × 题目当成独立样本）。"""
    groups = {}
    for r in rows:
        groups.setdefault(tuple(r[k] for k in group_keys), []).append(r)
    out = []
    for key, rs in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        valid = [r for r in rs if r["BS"] is not None]
        out.append({**dict(zip(group_keys, key)), "n_agents": len(rs), "n_complete": len(valid),
                    "Acc_mean": round(sum(r["Acc"] for r in valid) / len(valid), 3) if valid else None,
                    "BS_mean": round(sum(r["BS"] for r in valid) / len(valid), 6) if valid else None,
                    "S_mean": round(sum(r["S"] for r in valid) / len(valid), 3) if valid else None,
                    "share_exactly_0_5": round(sum(r["exactly_0_5"] for r in rs) / sum(r["n_items"] for r in rs), 4),
                    "share_extreme": round(sum(r["extreme"] for r in rs) / sum(r["n_items"] for r in rs), 4),
                    "high_conf_wrong_items": sum(r["high_conf_wrong_all_items"] for r in rs)})
    return out
