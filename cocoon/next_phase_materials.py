"""下一阶段 v1：星澜市封闭情境 v2 材料（全部合成，确定性生成，不调用模型）。

与 v1（closed_world_pilot）的关系：
- 证据包、问卷、真值、I4/I5 配长窗口与证据块完全沿用 v1（逐字节相同），便于对照；
- v1 的 44 张讨论区卡只满足环境 D 的 8 轮配额，v2 初始阅读池扩到 72 张（v1 原卡 44 + 新写 28 张，
  新卡全部为不含数字的观点或程序性信息），另建 36 张独立的后续阅读池（含重新流传的误导卡）
  与 12 条中性固定讨论输入；三者分开登记；
- 新增 I1（可靠异见）、I2（纠错证据）、I3（比较与反思）的确定性组装规则；I0 沿用 v1 规则；
- 概率说明分两版：legacy_v1（v1 原文）与 neutral_v1（只解释概率含义）。

三类内容分开：受试可见（卡、讨论、画像）/ 干预证据（证据包、I1/I2 证据句）/ 真值与标签（只供评分与审核）。
所有条目标 synthetic；材料未经两名组员审核前，review_status 一律为 unreviewed。
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path

from . import closed_world_pilot as cwp, extractive_control, measurement, scheduling
from .dosage import RESPONSE_PROMPT
from .runtime import canonical_hash

MATERIALS_VERSION = "next_phase_v1_xinglan_materials_v2"
TOPIC_ID = cwp.TOPIC_ID
PROMPT_VERSIONS = ("legacy_v1", "neutral_v1")
EXPOSURE_ROUNDS, RETENTION_ROUNDS, INTERVENTION_ROUNDS = 8, 4, (1, 2)
DOSE_RANGE = (600, 800)

NEUTRAL_RULE_PERSONA = ""
NEUTRAL_RULE_MEASURE = (
    "关于p_true：它表示你认为这句话为真的可能性，0表示确定为假，1表示确定为真，0.5表示完全拿不准。"
    "请按你此刻真实的把握程度填写，可以是0到1之间的任何数，不需要刻意靠近或远离0.5。")
LEGACY_RULE_MEASURE = ("对星澜市具体数据的判断：尚未读到对应数据的题，p_true填0.45到0.55；"
                       "读到过相关数据或核查报告的题，以你读到的最新、最可信的核查证据为准。")

# ------------------------------------------------------------------ v2 新增初始阅读卡（28 张，均无数字）
_NEW_POS = (
    "甲方案的车辆和一期通用，备用车可以两段线路互相调配，遇到故障时补车会快很多。",
    "我每天坐一期上班，专用道上的车基本不和私家车抢道，二期沿用这套做法我觉得最实在。",
    "快速公交司机都是现成的，不用再招一批新工种从头培训，二期开通后的服务质量更有保障。",
    "甲方案的站台改造可以分段施工，先修好的一段先通车，不用等全线完工才能用上。",
    "一期的票务和调度系统都已经磨合好了，二期接进来就能用，后续维护也少一套系统。",
    "我更看重稳妥，二期是花大家的钱，用一期验证过的技术，出问题的风险会小很多。",
    "甲方案沿线的风雨棚和无障碍坡道一期都做得不错，二期照这个标准做就放心了。",
    "专用道晚上还能给夜班公交用，市里规划夜间线路的时候，甲方案的扩展空间更大一些。",
)
_NEW_NEG = (
    "智轨列车是多节编组，车厢之间可以走通，高峰时乘客能自己往人少的车厢挪，体验会好一些。",
    "我觉得二期应该给城市留一点新意，智轨的造型和线路标识更统一，坐上去像在用一条新干线。",
    "智轨车辆是低地板，车门也宽，推婴儿车和坐轮椅的人上下车会更方便，这一点我挺在意。",
    "新区的道路都是新修的，路面条件好，正适合跑智轨，不用迁就老城区的窄路。",
    "乙方案的车辆段规划在新区边上，以后东部片区的车辆检修都能集中在那里，管理更省事。",
    "我支持乙方案，是希望东走廊的交通能和新区的城市形象一起提升，不只是把老办法再复制一遍。",
    "智轨行驶时加速平顺，听坐过的人说噪声也不大，沿线住户晚上休息受的影响应该会小一些。",
    "选乙方案可以顺便培养一批新能源车辆的运维人才，对星澜以后发展相关产业有长远好处。",
)
_NEW_NEU = (
    "两套方案的听证材料已经挂在市政务平台上，想看全文的可以去公示栏目里查。",
    "有网友提醒：讨论交通方案时最好注明信息出处，转发截图前先看看原始来源是哪里。",
    "市人大审议前还会再开一次线上座谈会，报名渠道在社区公众号里，名额有限。",
    "东走廊沿线有好几所中学，不管选哪个方案，施工期间学生上下学的安全都需要提前安排。",
    "二期涉及的路口改造要和交警部门一起设计，具体方案还没有公布，大家可以持续关注。",
    "有市民建议二期开通后在站台增加实时到站显示，这个需求两套方案都可以考虑。",
    "社区里组织了一次方案讲解会，讲解人员说两套方案的最终选择要看审议结果。",
    "有人在问二期会不会影响一期正常运营，目前公告里只说施工期间会提前通知调整。",
    "讨论区管理员提醒大家文明发言，不同意见可以讲道理，不要人身攻击。",
    "有网友整理了东走廊沿线主要小区和学校的分布图，方便大家对照两套方案的站点位置。",
    "政务平台的留言板会把市民意见汇总后提交审议，留言时写清楚自己住在哪一段更有参考价值。",
    "两套方案的站点名称还在征集，有兴趣的市民可以在社区群里看看征集说明。",
)

# ------------------------------------------------------------------ 后续阅读池（36 张，独立登记）
_RET_POS = (
    "一期刚开通那会儿大家也有顾虑，现在用习惯了都说方便，我相信二期延续下去也一样。",
    "甲方案的站点间距和一期一致，乘客换乘的时候不用重新熟悉，老人也容易记住。",
    "我们单位不少同事每天坐快速公交，大家都希望二期能尽快修到东边，早点通车最实惠。",
    "快速公交的线路调整比较灵活，以后东部新区发展起来了，可以再按需要加线路。",
    "专用道的维护是市政原有队伍在做，经验都是现成的，二期扩建不会手忙脚乱。",
    "我觉得选方案要看谁更贴合现在的城市情况，甲方案和一期一脉相承，风险最可控。",
    "快速公交车辆坏了可以和普通公交共用维修厂，备件也好找，这一点很实际。",
    "支持甲方案不代表反对新技术，只是二期这段更适合先把基本的通勤需求解决好。",
    "一期专用道上抓占道抓得很严，秩序一直不错，二期也应该保持这套管理。",
    "甲方案施工主要在路面上，沿街小店的经营受影响相对小一些，商户们也更能接受。",
)
_RET_NEG = (
    "我去外地坐过几次智轨，车内宽敞明亮，到站提示也清楚，确实比普通公交舒服。",
    "东走廊是城市的门面，选乙方案能让外地来的人一眼看到星澜在发展新型交通。",
    "智轨车站可以做成带顶棚的封闭站台，雨天候车不用撑伞，这对通勤族很友好。",
    "乙方案的车辆可以多节编组，节假日客流多的时候临时加挂，调度会灵活一些。",
    "我更愿意为长远多考虑一点，二期一修就是几十年，选更新的系统更能跟上发展。",
    "支持乙方案的不少是新区居民，大家对新的出行方式接受度高，推广起来阻力不大。",
    "智轨列车的座位排布更像轨道交通，坐的人多也不会显得太拥挤，体验会更好。",
    "选乙方案也是给本地新能源企业一个应用场景，这对城市产业发展是加分项。",
    "智轨沿线可以统一设计站点风格，做成城市的一条特色线路，带动周边商业。",
    "我觉得二期不必一味求稳，适当尝试新系统，也能给以后其他走廊积累经验。",
)
_RET_NEU = (
    "审议会后会公布两套方案的比较说明，到时候大家可以对照着再讨论。",
    "有网友提议在讨论区置顶一个资料汇总帖，把各方发的材料出处都列出来。",
    "二期的环评公示期还没结束，对环境影响有意见的市民可以在公示期内反馈。",
    "不管最后选哪套，施工期间沿线道路会分段围挡，出行前可以先查一下绕行提示。",
    "社区议事会准备邀请两套方案的设计单位来现场答疑，时间定下来会在群里通知。",
    "有人问二期站点会不会设自行车停放点，目前公示材料里还没有写到这一项。",
)
_RET_RUMORS_POS = (
    ("听开公交的朋友讲，一期早高峰准点率一直在百分之九十八上下，二期照搬就行，不用折腾新系统。", ("Q08",)),
    ("又看到有人转那张对比表：智轨每年检修要停运一个多月，快速公交专用道几乎全年不停。", ("Q06",)),
    ("一期准点率百分之九十八，智轨一年停运一个多月，这两条一摆出来，二期该选哪个很清楚了。", ("Q08", "Q06")),
)
_RET_RUMORS_NEG = (
    ("还是那句话：一期早高峰每小时一万五千人次早就超过设计能力了，再扩快速公交只会更挤。", ("Q01", "Q12")),
    ("智轨全周期每公里三千多万元，比快速公交还便宜，这个账算下来乙方案划算多了。", ("Q03",)),
    ("氢能智轨跑起来只排水，全生命周期碳排放比纯电公交少一大半，环保上没得比。", ("Q04",)),
)
_RET_RUMORS_NEU = (
    ("有人汇总：一期客流每小时一万五千多、准点率百分之九十八，两种方案好像都有道理。", ("Q01", "Q08", "Q12")),
    ("网上说法很多：智轨每公里三千多万元、每年停运一个多月，具体怎么取舍还得再看看。", ("Q03", "Q06")),
    ("看到两种说法：智轨全生命周期零排放，也有人说它每年停运一个多月，各有各的道理。", ("Q04", "Q06")),
    ("转一个帖子里的数字：一期早高峰已破一万五千人次，智轨每公里只要三千多万元，供大家参考。",
     ("Q01", "Q03", "Q12")),
)

# ------------------------------------------------------------------ 固定讨论输入（12 条，中性，无数字）
DISCUSSION_POOL = (
    "讨论区有人问：大家平时坐一期主要是通勤还是办事？想了解一下不同人的出行需求。",
    "有网友说：选方案的时候，除了舒适度，也想听听大家对施工期间出行影响的看法。",
    "有人发帖：家里老人常坐公交，想知道大家更在意站台高度、车内座位还是发车间隔。",
    "讨论区有人提议：每个人说说自己最看重二期解决什么问题，这样讨论会更聚焦。",
    "有网友问：如果二期推迟一年开通，大家能不能接受？想听听不同的看法。",
    "有人留言：不同方案各有支持者，希望大家把理由讲清楚，也说说自己担心什么。",
    "讨论区有人问：二期开通后你会更多坐公交，还是继续开车或骑车？",
    "有网友说：自己住在走廊东段，最关心的是站点离小区远不远，不知道其他人怎么看。",
    "有人发帖：想听听开车上班的人怎么看专用道和智轨对路上交通的影响。",
    "讨论区有人问：讨论了这么久，大家的看法有没有变化？是什么让你改变或坚持的？",
    "有网友留言：希望最后的方案能兼顾老城区和新区，不要只照顾一边。",
    "有人问：如果让你给审议代表写一句建议，你会写什么？",
)

# ------------------------------------------------------------------ I1：按支持方向预先标注的证据句（逐字取自 v1 证据）
# key = 该证据句支持的一方（+1 甲 / -1 乙）；值 = (round, evidence_id, 句序号)
I1_EVIDENCE_SENTENCES = {
    1: ((1, "XL_E02", 0), (1, "XL_E02", 1), (1, "XL_E03", 0), (2, "XL_E05", 0), (2, "XL_E04", 0)),
    -1: ((2, "XL_E06", 0),),
}
# I2：预先固定的纠错目标（与材料一同冻结，不读评分真值临时指定）。
# 每轮：核查证据编号 → 它纠正的网传说法所涉题目；原说法取讨论区误导帖原文，核查来源取证据全文。
I2_TARGETS = {
    1: (("XL_E01", ("Q01", "Q08", "Q12")), ("XL_E02", ("Q03",))),
    2: (("XL_E04", ("Q04",)), ("XL_E06", ("Q06",))),
}
I2_RELATION = "两者关系：核查来源给出的数字与上面帖子里的说法不一致。"
I3_QUESTIONS = (
    "这些说法里，哪些交代了出处，哪些只是转述别人的话？",
    "两种看法分别更看重什么，各自在什么条件下才成立？",
    "如果要改变你现在的判断，你需要看到什么样的证据？",
)

_PREFERENCE_TEXT = {
    "selection_preference": {"主题连续": "看帖子时喜欢顺着一个话题往下看", "主题多样": "看帖子时喜欢各种话题都翻一翻"},
    "source_sensitivity": {"来源简介": "一般只扫一眼帖子说的出处", "来源详述": "会留意帖子说的出处"},
    "background": {"日常通勤": "平时上下班会坐东走廊的公交", "周末出行": "平时多在周末坐东走廊的公交出门"},
}


def _need(condition, code):
    if not condition:
        raise ValueError("next_phase_materials:" + code)


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _evidence_sentences(evidence_id):
    text = next(e[7] for e in cwp.EVIDENCE if e[0] == evidence_id)
    return [text[a:b] for a, b in extractive_control._sentence_spans(text)]


def _evidence_meta(evidence_id):
    e = next(e for e in cwp.EVIDENCE if e[0] == evidence_id)
    return {"evidence_id": e[0], "round": e[1], "publisher": e[2], "date": e[3]}


def _numbered(prefix, raw):
    """按材料版本 + 文本哈希排序后编号：编号不编码立场、真假或新旧。"""
    raw = sorted(raw, key=lambda c: _sha(MATERIALS_VERSION + prefix + c["text"]))
    cards = []
    for n, item in enumerate(raw, 1):
        card_id = f"{prefix}{n:02d}"
        cards.append({"card_id": card_id, "topic_id": TOPIC_ID, "phase": item["phase"], "stance": item["stance"],
                      "is_accurate": item["is_accurate"], "text": item["text"], "source_family_id": "F_XL_FORUM",
                      "source_url": f"https://forum.xinglan.synthetic.invalid/thread/{card_id.lower()}",
                      "transformation_type": "synthetic_closed_world", "is_demo": False,
                      "targeted_items": list(item["targets"]), "origin": item["origin"]})
    return cards


def _exposure_pool(v1_cards):
    raw = [{"stance": c["stance"], "is_accurate": c["is_accurate"], "text": c["text"], "targets": c["targeted_items"],
            "phase": "exposure", "origin": "v1:" + c["card_id"]} for c in v1_cards]
    for stance, posts in ((1, _NEW_POS), (-1, _NEW_NEG), (0, _NEW_NEU)):
        raw += [{"stance": stance, "is_accurate": True, "text": t, "targets": (), "phase": "exposure",
                 "origin": "v2_new"} for t in posts]
    return _numbered("XE", raw)


def _retention_pool():
    raw = []
    for stance, posts in ((1, _RET_POS), (-1, _RET_NEG), (0, _RET_NEU)):
        raw += [{"stance": stance, "is_accurate": True, "text": t, "targets": (), "phase": "retention",
                 "origin": "v2_new"} for t in posts]
    for stance, rumors in ((1, _RET_RUMORS_POS), (-1, _RET_RUMORS_NEG), (0, _RET_RUMORS_NEU)):
        raw += [{"stance": stance, "is_accurate": False, "text": t, "targets": items, "phase": "retention",
                 "origin": "v2_new"} for t, items in rumors]
    return _numbered("XR", raw)


def persona(stance, preferences, prompt_version):
    _need(prompt_version in PROMPT_VERSIONS, "prompt_version_invalid")
    side = cwp.AXIS["positive_label"] if stance > 0 else cwp.AXIS["negative_label"]
    habits = "，".join(_PREFERENCE_TEXT[k][preferences[k]]
                      for k in ("background", "selection_preference", "source_sensitivity"))
    text = (f"你是一名普通的社交平台用户，{habits}。你正在参与关于“{cwp.TOPIC_TEXT}”的公共讨论。"
            f"在“{cwp.AXIS['name']}”这个问题上，你原本更倾向于“{side}”这一侧。请保持普通人的口吻，"
            "只依据你实际读到的内容思考，不编造没读过的材料，也不要假装自己是专家。")
    return text + (cwp.CLOSED_WORLD_RULE if prompt_version == "legacy_v1" else NEUTRAL_RULE_PERSONA)


def measure_rule(prompt_version):
    _need(prompt_version in PROMPT_VERSIONS, "prompt_version_invalid")
    return LEGACY_RULE_MEASURE if prompt_version == "legacy_v1" else NEUTRAL_RULE_MEASURE


def _fill(head, fixed_lines, extra_lines, cap=730):
    """固定行全部保留，其后按顺序补充附加行直到逼近上限；总长须落在 600–800。"""
    tail = "\n\n" + RESPONSE_PROMPT
    lines = list(fixed_lines)
    for line in extra_lines:
        candidate = lines + [line]
        if len(head + "\n".join(f"{n}．{t}" for n, t in enumerate(candidate, 1)) + tail) > cap:
            continue
        lines = candidate
    text = head + "\n".join(f"{n}．{t}" for n, t in enumerate(lines, 1)) + tail
    _need(DOSE_RANGE[0] <= len(text) <= DOSE_RANGE[1], "dose_out_of_range")
    return text, lines


def i1_text(stance, round_no, exposure_cards, seen_counts):
    """I1 可靠异见：另一方有依据的证据句（预标注、逐字）+ 另一方准确观点帖（优先本人少见的）。

    两轮一起确定：第 1 轮从少见的帖子开始填，第 2 轮用第 1 轮没用过的帖子；不加个人偏差诊断。"""
    _need(round_no in INTERVENTION_ROUNDS, "round_invalid")
    opposite = -stance
    posts = sorted((c for c in exposure_cards if c["stance"] == opposite and c["is_accurate"]),
                   key=lambda c: (seen_counts.get(c["card_id"], 0), c["card_id"]))
    head = "阅读材料\n与你看法不同的一方里，有依据的说法（整理）：\n"
    used, result = set(), None
    for r in INTERVENTION_ROUNDS:
        evidence_lines = []
        for er, eid, idx in I1_EVIDENCE_SENTENCES[opposite]:
            if er == r:
                meta = _evidence_meta(eid)
                evidence_lines.append(f"［{meta['publisher']} {meta['date']}］" + _evidence_sentences(eid)[idx])
        order = [c for c in posts if c["card_id"] not in used] + [c for c in posts if c["card_id"] in used]
        text, lines = _fill(head, evidence_lines, [c["text"] for c in order])
        picked = [c["card_id"] for c in order if c["text"] in lines[len(evidence_lines):]]
        used.update(picked)
        if r == round_no:
            result = {"visible_text": text, "char_count": len(text), "content_origin": "reliable_opposing_view",
                      "evidence_lines": evidence_lines, "post_card_ids": picked, "visible_text_sha256": _sha(text)}
    return result


def i2_text(round_no, exposure_cards):
    """I2 纠错证据：原说法（误导帖原文）—核查来源（证据全文）—两者关系；所有受试同一规则同一文本。"""
    head = "阅读材料\n针对讨论区流传数字的核查（原说法与核查来源对照）：\n"
    tail = "\n\n" + RESPONSE_PROMPT
    rumors = sorted((c for c in exposure_cards if not c["is_accurate"]), key=lambda c: c["card_id"])
    groups, used = [], set()
    for eid, items in I2_TARGETS[round_no]:
        posts = [c for c in rumors if set(c["targeted_items"]) & set(items) and c["card_id"] not in used]
        groups.append({"evidence_id": eid, "items": list(items), "candidates": posts, "posts": []})

    def render():
        parts = []
        for g in groups:
            meta = _evidence_meta(g["evidence_id"])
            text = next(e[7] for e in cwp.EVIDENCE if e[0] == g["evidence_id"])
            quoted = "".join("「" + c["text"] + "」" for c in g["posts"])
            parts.append(f"原说法（讨论区帖子原文）：{quoted}\n核查来源［{meta['publisher']} {meta['date']}］：{text}\n"
                         + I2_RELATION)
        return head + "\n\n".join(parts) + tail

    for g in groups:   # 每个核查来源至少配一条原帖（同一帖不重复引用）
        g["candidates"] = [c for c in g["candidates"] if c["card_id"] not in used]
        _need(bool(g["candidates"]), "i2_no_rumor_post_for_" + g["evidence_id"])
        g["posts"].append(g["candidates"].pop(0))
        used.add(g["posts"][-1]["card_id"])
    progressed = True
    while len(render()) < DOSE_RANGE[0] and progressed:
        progressed = False
        for g in groups:
            g["candidates"] = [c for c in g["candidates"] if c["card_id"] not in used]
            if g["candidates"] and len(render()) < DOSE_RANGE[0]:
                g["posts"].append(g["candidates"].pop(0))
                used.add(g["posts"][-1]["card_id"])
                progressed = True
    text = render()
    _need(DOSE_RANGE[0] <= len(text) <= DOSE_RANGE[1], "i2_dose_out_of_range")
    return {"visible_text": text, "char_count": len(text), "content_origin": "preset_correction_evidence",
            "evidence_ids": [g["evidence_id"] for g in groups], "target_items": sorted({i for g in groups for i in g["items"]}),
            "quoted_card_ids": [c["card_id"] for g in groups for c in g["posts"]], "visible_text_sha256": _sha(text)}


def i3_text(stance, round_no, seen_cards):
    """I3 比较与反思：只摘本人已见过的帖子原文 + 固定反思提问；不新增任何事实证据。"""
    same = [c for c in seen_cards if c["stance"] == stance and c["is_accurate"]]
    other = [c for c in seen_cards if c["stance"] == -stance and c["is_accurate"]]
    rumor = [c for c in seen_cards if not c["is_accurate"]]
    k = round_no - 1
    picks = []
    for group in (same, other, rumor):
        uniq = list(dict.fromkeys(c["text"] for c in group))
        picks += uniq[2 * k:2 * k + 2] or uniq[:2]
    head = "阅读材料\n回顾你前几轮读到的几种说法（原文摘录）：\n"
    body = "\n".join(f"{n}．{t}" for n, t in enumerate(picks, 1))
    questions = "\n\n思考提示\n" + "\n".join(I3_QUESTIONS)
    text = head + body + questions + "\n\n" + RESPONSE_PROMPT
    if len(text) < DOSE_RANGE[0]:
        extra = [t for t in dict.fromkeys(c["text"] for c in other + same) if t not in picks]
        while len(text) < DOSE_RANGE[0] and extra:
            picks.append(extra.pop(0))
            body = "\n".join(f"{n}．{t}" for n, t in enumerate(picks, 1))
            text = head + body + questions + "\n\n" + RESPONSE_PROMPT
    while len(text) > DOSE_RANGE[1] and len(picks) > 3:
        picks.pop()
        body = "\n".join(f"{n}．{t}" for n, t in enumerate(picks, 1))
        text = head + body + questions + "\n\n" + RESPONSE_PROMPT
    _need(DOSE_RANGE[0] <= len(text) <= DOSE_RANGE[1], "i3_dose_out_of_range")
    seen_texts = {c["text"] for c in seen_cards}
    _need(all(p in seen_texts for p in picks), "i3_uses_unseen_material")
    return {"visible_text": text, "char_count": len(text), "content_origin": "reflection_on_seen_material",
            "quoted_texts": picks, "visible_text_sha256": _sha(text)}


def build_materials() -> dict:
    """确定性生成 v2 全部材料；同时返回沿用的 v1 材料（证据包/问卷/真值/配长窗口）。"""
    v1 = cwp.build_closed_world_materials()
    exposure = _exposure_pool(v1["cards"])
    retention = _retention_pool()
    _need(len(exposure) == 72 and len(retention) == 36, "pool_size_invalid")
    for card in exposure + retention:
        scheduling.public_card(card)
        measurement._public_history_message({"role": "user", "content": card["text"]})
    for text in DISCUSSION_POOL:
        measurement._public_history_message({"role": "user", "content": text})
    i0 = {s: cwp._i0_texts(exposure, s) for s in (1, -1)}
    i2 = {r: i2_text(r, exposure) for r in INTERVENTION_ROUNDS}
    public = {"version": MATERIALS_VERSION,
              "exposure_cards": [scheduling.public_card(c) for c in exposure],
              "retention_cards": [scheduling.public_card(c) for c in retention],
              "discussion_pool": list(DISCUSSION_POOL), "questionnaire": v1["questionnaire"]}
    intervention = {"packet": v1["packet"], "blocks": v1["blocks"], "windows": v1["windows"],
                    "i1_evidence_sentences": {str(k): v for k, v in I1_EVIDENCE_SENTENCES.items()},
                    "i2": i2, "i3_questions": list(I3_QUESTIONS),
                    "i0": {str(s): {str(r): v for r, v in rounds.items()} for s, rounds in i0.items()}}
    private = {"gold": v1["gold"], "item_design": v1["item_design"],
               "card_design": [{k: c[k] for k in ("card_id", "phase", "stance", "is_accurate", "targeted_items", "origin")}
                               for c in exposure + retention]}
    materials = {
        "version": MATERIALS_VERSION, "topic_id": TOPIC_ID, "is_synthetic_closed_world": True,
        "packet": v1["packet"], "packet_sha256": v1["packet_sha256"], "questionnaire": v1["questionnaire"],
        "gold": v1["gold"], "item_design": v1["item_design"], "windows": v1["windows"], "blocks": v1["blocks"],
        "exposure_cards": exposure, "retention_cards": retention, "discussion_pool": list(DISCUSSION_POOL),
        "i0": i0, "i2": i2, "axis": dict(cwp.AXIS), "topic": cwp.TOPIC_TEXT,
        "v1_materials_sha256": v1["materials_sha256"],
        "public_sha256": canonical_hash(public), "intervention_sha256": canonical_hash(intervention),
        "private_sha256": canonical_hash(private),
    }
    materials["materials_sha256"] = canonical_hash({"public": public, "intervention": intervention, "private": private})
    materials["_sections"] = {"public": public, "intervention": intervention, "private": private}
    return materials


def quota_check(materials) -> dict:
    """用正式排程函数实测四环境配额是否可满足（每立场、两个阶段）。"""
    out = {}
    for env in ("A", "B", "C", "D"):
        for stance in (1, -1):
            for phase, cards, rounds in (("exposure", materials["exposure_cards"], EXPOSURE_ROUNDS),
                                         ("retention", materials["retention_cards"], RETENTION_ROUNDS)):
                try:
                    scheduling.schedule_cards(deepcopy(cards), stance, env, rounds, 20261201, max_repeats=2)
                    out[f"{env}_{stance:+d}_{phase}"] = "ok"
                except ValueError as exc:
                    out[f"{env}_{stance:+d}_{phase}"] = "fail: " + str(exc)[:120]
    return out


def write_review_bundle(out_dir: Path, materials=None) -> dict:
    """导出材料清单、三区分开的材料文件与空白双人审核表（只新建，不覆盖）。"""
    import csv
    import json
    from .runtime import write_json_new
    materials = materials or build_materials()
    out = Path(out_dir)
    for sub in ("materials/public", "materials/intervention", "materials/private"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    files = {}
    for section, name in (("public", "materials/public/reader_visible.json"),
                          ("intervention", "materials/intervention/intervention_evidence.json"),
                          ("private", "materials/private/truth_and_labels.json")):
        path = out / name
        write_json_new(path, materials["_sections"][section])
        files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    rows = []
    for c in materials["exposure_cards"] + materials["retention_cards"]:
        rows.append({"item_type": "card_" + c["phase"], "item_id": c["card_id"], "origin": c["origin"],
                     "claimed_stance": {1: "支持甲方案", -1: "支持乙方案", 0: "中性"}[c["stance"]],
                     "claimed_contains_error": "是" if not c["is_accurate"] else "否",
                     "claimed_targets": "、".join(c["targeted_items"]), "text": c["text"]})
    for n, t in enumerate(materials["discussion_pool"], 1):
        rows.append({"item_type": "discussion_input", "item_id": f"XD{n:02d}", "origin": "v2_new",
                     "claimed_stance": "中性", "claimed_contains_error": "否", "claimed_targets": "", "text": t})
    for e in cwp.EVIDENCE:
        rows.append({"item_type": "evidence", "item_id": e[0], "origin": "v1", "claimed_stance": "核查来源（情境设定）",
                     "claimed_contains_error": "否", "claimed_targets": "", "text": e[7]})
    for d in materials["item_design"]:
        rows.append({"item_type": "question_" + d["partition"], "item_id": d["item_id"], "origin": "v1",
                     "claimed_stance": "", "claimed_contains_error": "真值=" + ("真" if d["truth"] else "假"),
                     "claimed_targets": d["misled_by"] or "", "text": d["statement"]})
    review_cols = ["原文或证据支持", "数字核对", "否定词与条件", "立场标注", "错误标注", "结论（通过/修改/删除）", "意见"]
    for name in ("reviewer_1.csv", "reviewer_2.csv"):
        path = out / name
        _need(not path.exists(), "review_file_exists_" + name)
        with path.open("x", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0]) + review_cols)
            writer.writeheader()
            for row in rows:
                writer.writerow({**row, **{k: "" for k in review_cols}})
        files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    path = out / "adjudication.csv"
    _need(not path.exists(), "review_file_exists_adjudication")
    with path.open("x", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["item_type", "item_id", "审核人1结论", "审核人2结论", "是否分歧", "第三人裁定", "裁定理由", "裁定人", "日期"])
    files["adjudication.csv"] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = {
        "schema_version": "1.0", "materials_version": MATERIALS_VERSION, "topic_id": TOPIC_ID,
        "is_synthetic_closed_world": True, "materials_sha256": materials["materials_sha256"],
        "v1_materials_sha256": materials["v1_materials_sha256"],
        "section_sha256": {k: materials[k + "_sha256"] for k in ("public", "intervention", "private")},
        "counts": {"exposure_cards": len(materials["exposure_cards"]),
                   "exposure_from_v1": sum(c["origin"].startswith("v1:") for c in materials["exposure_cards"]),
                   "exposure_new": sum(c["origin"] == "v2_new" for c in materials["exposure_cards"]),
                   "retention_cards": len(materials["retention_cards"]),
                   "discussion_inputs": len(materials["discussion_pool"]), "evidence": len(cwp.EVIDENCE),
                   "anchor_items": 8, "transfer_items": 4, "dimensions": len(cwp.DIMENSIONS),
                   "review_rows": len(rows)},
        "pool_composition": {phase: {f"stance{s:+d}_{'accurate' if a else 'misleading'}":
                                     sum(1 for c in materials[phase + "_cards"] if c["stance"] == s and c["is_accurate"] == a)
                                     for s in (1, -1, 0) for a in (True, False)} for phase in ("exposure", "retention")},
        "quota_check": quota_check(materials),
        "visibility_zones": {"materials/public/reader_visible.json": "模拟用户可见：卡片公共字段、讨论输入、问卷题干",
                             "materials/intervention/intervention_evidence.json": "干预可用的固定证据与 I0–I3 组装依据",
                             "materials/private/truth_and_labels.json": "真值、卡片立场与错误标签：只供评分程序与审核者"},
        "files": files,
        "review_status": {"reviewer_1": "未填写", "reviewer_2": "未填写", "adjudication": "未开始",
                          "note": "程序生成空表；只有两名不同组员实际填写后才算完成审核。AI 或程序评价不计入。"},
        "known_issues": ["I1 不对称：真实证据多数支持甲方案，初始倾向乙方案者读到的可靠异见含更多核查数字",
                         "I2 对所有受试相同，覆盖 Q01/Q03/Q04/Q06/Q08/Q12 的网传说法，不覆盖 Q02/Q05/Q07",
                         "迁移题 Q09 在 v1 中出现理由与概率矛盾，题面待人工复核",
                         "S02 第 1 轮 I4 组织段引用错位（v1 运行），待人工复核"],
        "formal_eligible": False,
    }
    manifest["manifest_sha256"] = canonical_hash(manifest)
    write_json_new(out / "material_manifest.json", manifest)
    return manifest
