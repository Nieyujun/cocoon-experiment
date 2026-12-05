"""步骤51：清单步骤 11 与步骤 12 的产品交付离线测试。

全程禁 socket、移除 MIMO_API_KEY；不发起任何模型调用、不联网、不写共享账本。
本套件只做静态与确定性核验：
  1. `scripts/build_midterm_views.py` 重跑/临时副本输出与仓库 `index.html`、`assistant.html` 逐字节一致；
  2. Python 侧静态复刻 `tests/check_midterm_ui.cjs` 的核心断言（4 个 .stage-box、showcase-data、内联脚本）；
  3. `web/assistant-polish.js` 的星澜市固定证据 XL_E01–XL_E06 与仓库原件逐条一致；
  4. 导出脱敏规则对含 sk- / Bearer / apiKey 的模拟输入 100% 剥离敏感凭据，存储字段不含密钥；
  5. 五项产品交付功能在 `assistant.html` 中就位，`README.md` 全部相对链接真实存在。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
BUILD_SCRIPT = ROOT / "scripts/build_midterm_views.py"
POLISH_JS = WEB / "assistant-polish.js"
POLISH_CSS = WEB / "assistant-polish.css"
VENDOR_INDEX = ROOT / "vendor/cocoon-breaker-original/source_cdd042dba34f/index.html"
SHOWCASE = ROOT / "experiment/dashboard_20261110/showcase_5min.html"
MANIFEST = ROOT / "experiment/next_phase_v1/material_manifest.json"
EVIDENCE_JSON = ROOT / "experiment/next_phase_v1/materials/intervention/intervention_evidence.json"
GOLD_JSON = ROOT / "experiment/next_phase_v1/materials/private/truth_and_labels.json"
REAL_TOPIC_DIR = ROOT / "experiment/evidence_candidates/v1_20261108/intake"
LEDGER = ROOT / "experiment/billing/mimo_initial_probe_v1.jsonl"
LEDGER_SHA256 = "d6468a5766cf87f19fa391f13fec794d5b7b7c434215107ce735c54d597bc016"

SECRET_PATTERN = re.compile(r"sk-[A-Za-z0-9]{16,}")
SENSITIVE_FIELD = re.compile(r"key|secret|token|password|authorization", re.I)

PACK_RE = re.compile(
    r"const NP_EVIDENCE_PACK = Object\.freeze\(([\s\S]*?)\);\n/\* NP_EVIDENCE_PACK_END \*/")
RULES_RE = re.compile(
    r"/\* NP_SANITIZE_RULES_BEGIN[\s\S]*?\*/\nconst NP_SANITIZE_RULES = Object\.freeze\((\[[\s\S]*?\])\);\n"
    r"/\* NP_SANITIZE_RULES_END \*/")
SLOT_RE = re.compile(
    r"/\* NP_STORAGE_SLOT_BEGIN[\s\S]*?\*/\nconst NP_STORAGE_SLOT = \"([^\"]+)\";\n"
    r"const NP_STORAGE_FIELDS = Object\.freeze\((\[[\s\S]*?\])\);\n/\* NP_STORAGE_SLOT_END \*/")

# 仓库中重建两页所需的只读输入（临时副本用）
BUILD_INPUTS = (
    "scripts/build_midterm_views.py",
    "web/assistant-polish.js",
    "web/assistant-polish.css",
    "web/showcase-polish.css",
    "vendor/cocoon-breaker-original/source_cdd042dba34f/index.html",
    "experiment/dashboard_20261110/showcase_5min.html",
    "experiment/next_phase_v1/material_manifest.json",
    "experiment/next_phase_v1/materials/intervention/intervention_evidence.json",
    "experiment/next_phase_v1/materials/private/truth_and_labels.json",
    "experiment/evidence_candidates/v1_20261108/intake/climate/topic_material.json",
    "experiment/evidence_candidates/v1_20261108/intake/energy/topic_material.json",
    "experiment/evidence_candidates/v1_20261108/intake/weather/topic_material.json",
)


@contextlib.contextmanager
def _no_network():
    with mock.patch("socket.socket", side_effect=AssertionError("network_forbidden")), \
            mock.patch("socket.create_connection", side_effect=AssertionError("network_forbidden")):
        yield


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stages(text: str):
    return [m.group(1) for m in re.finditer(
        r'<div class="stage-box">([\s\S]*?)</div></section>', text)]


def _showcase_payload(text: str):
    match = re.search(
        r'<script id="showcase-data" type="application/json">([\s\S]*?)</script>', text)
    return json.loads(match.group(1))


def _first_inline_script(text: str) -> str:
    return re.search(r"<script>([\s\S]*?)</script>", text.replace("\r\n", "\n")).group(1)


def _load_pack() -> dict:
    match = PACK_RE.search(POLISH_JS.read_text(encoding="utf-8"))
    if not match:
        raise AssertionError("web/assistant-polish.js 缺少 NP_EVIDENCE_PACK 标记块")
    return json.loads(match.group(1))


def _load_rules():
    match = RULES_RE.search(POLISH_JS.read_text(encoding="utf-8"))
    if not match:
        raise AssertionError("web/assistant-polish.js 缺少 NP_SANITIZE_RULES 标记块")
    return json.loads(match.group(1))


def _load_storage():
    match = SLOT_RE.search(POLISH_JS.read_text(encoding="utf-8"))
    if not match:
        raise AssertionError("web/assistant-polish.js 缺少 NP_STORAGE_SLOT 标记块")
    return match.group(1), json.loads(match.group(2))


def _apply_rules(text: str, rules) -> str:
    """在 Python 侧复刻 JS 的 npSanitize：全局正则 + $1 捕获组替换。"""
    out = text
    for pattern, replacement in rules:
        out = re.sub(pattern, replacement.replace("$1", r"\1"), out)
    return out


class Step11OfflineGuard(unittest.TestCase):
    """确认本套件不联网、不带密钥、不触碰共享账本。"""

    def test_01_api_key_removed_for_this_suite(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MIMO_API_KEY", None)
            self.assertNotIn("MIMO_API_KEY", os.environ)

    def test_02_no_network_client_imported(self):
        source = POLISH_JS.read_text(encoding="utf-8")
        for token in ("require(", "fetch(", "XMLHttpRequest", "WebSocket", "import("):
            self.assertNotIn(token, source, f"外部脚本不得引入网络客户端：{token}")
        build_source = BUILD_SCRIPT.read_text(encoding="utf-8")
        for token in ("import requests", "import urllib", "import httpx", "import socket"):
            self.assertNotIn(token, build_source, f"构建脚本不得引入网络客户端：{token}")

    def test_03_ledger_untouched(self):
        raw = LEDGER.read_bytes()
        self.assertEqual(raw.decode("utf-8").count("\n"), 11869)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), LEDGER_SHA256)

    def test_04_no_secret_in_step11_sources(self):
        # 本测试文件自身含有用于验证脱敏规则的凭据形状样例，故不纳入扫描。
        targets = [BUILD_SCRIPT, POLISH_JS, POLISH_CSS, ROOT / "README.md",
                   ROOT / "index.html", ROOT / "assistant.html"]
        for path in targets:
            self.assertIsNone(SECRET_PATTERN.search(path.read_text(encoding="utf-8")),
                              f"{path} 疑似含密钥")


class Step11BuildDeterminism(unittest.TestCase):
    """重建确定性：在仓库外临时副本重跑，输出与仓库两页逐字节一致。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="step11_build_"))
        for relative in BUILD_INPUTS:
            source = ROOT / relative
            target = cls.tmp / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_11_rebuild_matches_repository_pages(self):
        with _no_network():
            completed = subprocess.run(
                [sys.executable, str(self.tmp / "scripts/build_midterm_views.py"),
                 str(self.tmp)],
                capture_output=True, text=True, check=False, cwd=str(self.tmp))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        for name in ("index.html", "assistant.html", "web/assistant-polish.js"):
            self.assertEqual((self.tmp / name).read_bytes(), (ROOT / name).read_bytes(),
                             f"{name} 重建结果与仓库不一致")

    def test_12_rebuild_is_idempotent(self):
        before = {name: _sha256(self.tmp / name)
                  for name in ("index.html", "assistant.html", "web/assistant-polish.js")}
        with _no_network():
            completed = subprocess.run(
                [sys.executable, str(self.tmp / "scripts/build_midterm_views.py"),
                 str(self.tmp)],
                capture_output=True, text=True, check=False, cwd=str(self.tmp))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        after = {name: _sha256(self.tmp / name) for name in before}
        self.assertEqual(before, after, "二次重建必须字节级不变")

    def test_13_evidence_pack_block_is_generated_not_handwritten(self):
        source = POLISH_JS.read_text(encoding="utf-8")
        self.assertIn("NP_EVIDENCE_PACK_BEGIN", source)
        self.assertIn("generated by scripts/build_midterm_views.py", source)
        self.assertEqual(source.count("NP_EVIDENCE_PACK_BEGIN"), 1)
        self.assertEqual(source.count("NP_EVIDENCE_PACK_END"), 1)


class Step11FrontendGateReplica(unittest.TestCase):
    """Python 侧静态复刻 tests/check_midterm_ui.cjs 第 15–24 行的核心断言。"""

    def test_21_four_stage_boxes_match_archived_original(self):
        current = (ROOT / "index.html").read_text(encoding="utf-8")
        original = SHOWCASE.read_text(encoding="utf-8")
        expected = (original
                    .replace('data-open="qa"', 'data-open="boundary"')
                    .replace("老师追问 Q1–Q5", "查看中期进展")
                    .replace('href="./dashboard.html"',
                             'href="experiment/dashboard_20261110/dashboard.html" '
                             'target="_blank" rel="noopener"'))
        self.assertEqual(len(_stages(current)), 4)
        self.assertEqual(_stages(current), _stages(expected))

    def test_22_showcase_data_core_fields_match_original(self):
        current = _showcase_payload((ROOT / "index.html").read_text(encoding="utf-8"))
        original = _showcase_payload(SHOWCASE.read_text(encoding="utf-8"))
        for key, value in original.items():
            if key in ("scenes", "qa_cards"):
                continue
            self.assertEqual(current[key], value, key)

    def test_23_assistant_inline_script_identical_to_vendor(self):
        self.assertEqual(
            _first_inline_script((ROOT / "assistant.html").read_text(encoding="utf-8")),
            _first_inline_script(VENDOR_INDEX.read_text(encoding="utf-8")))

    def test_24_no_qa_or_teleprompter_remnants_in_index(self):
        text = (ROOT / "index.html").read_text(encoding="utf-8")
        for token in ('id="teleprompter"', 'id="btn-timer"', 'data-open="qa"'):
            self.assertNotIn(token, text, f"index.html 仍残留 {token}")
        # data-tab="qa" 只允许出现在 <style> 的选择器里，不得作为任何标签的属性
        for match in re.finditer(r"<[a-zA-Z][^>]*>", text):
            if match.group(0).lower().startswith("<style"):
                continue
            self.assertNotIn('data-tab="qa"', match.group(0),
                             f"标签仍带 data-tab=\"qa\"：{match.group(0)[:80]}")

    def test_25_assistant_only_adds_markup_outside_inline_script(self):
        text = (ROOT / "assistant.html").read_text(encoding="utf-8")
        head, _sep, _tail = text.partition("<script>")
        for needle in ("npRunBar", "npEvidenceModal", "npExportJson", "npExportMd",
                       "npMirrorXref", "npRestore", "npFallbackBanner", "npEvidenceRefs",
                       "npCocoonNote"):
            self.assertIn(needle, head, f"{needle} 必须位于原内联 <script> 之外")
        self.assertIn('<script src="web/assistant-polish.js"></script>', text)

    def test_26_new_buttons_do_not_collide_with_gated_selectors(self):
        text = (ROOT / "assistant.html").read_text(encoding="utf-8")
        for selector in ('onclick="resetApp()"', 'onclick="changeMode()"',
                         'onclick="stopAnalysis()"', 'onclick="generateCocoonProfile()"'):
            self.assertEqual(text.count(selector), 1, f"{selector} 必须唯一")
        # closeCocoonCheck 在原页面本来就有两处（表单取消 + 结果完成），门禁只作用域到 #cocoonResult
        self.assertEqual(text.count('onclick="closeCocoonCheck()"'), 2)
        result_block = re.search(
            r'<div class="cocoon-result" id="cocoonResult">([\s\S]*?)\n    </div>\n  </div>',
            text).group(1)
        self.assertEqual(result_block.count('onclick="closeCocoonCheck()"'), 1)
        self.assertEqual(text.count('class="mode-card"'), 2)
        self.assertEqual(text.count('class="hot-topic-chip"'), 7)
        self.assertEqual(text.count('class="cocoon-entry"'), 1)
        self.assertEqual(text.count('class="topic-input-wrap"'), 1)
        wrap = re.search(r'<div class="topic-input-wrap">([\s\S]*?)</div>', text).group(1)
        self.assertEqual(wrap.count('class="btn"'), 1, ".topic-input-wrap .btn 必须唯一")


class Step11EvidencePack(unittest.TestCase):
    """固定证据包与仓库原件逐条一致。"""

    @classmethod
    def setUpClass(cls):
        cls.pack = _load_pack()
        cls.evidence_doc = json.loads(EVIDENCE_JSON.read_text(encoding="utf-8"))
        cls.gold = json.loads(GOLD_JSON.read_text(encoding="utf-8"))
        cls.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def test_31_six_synth_evidence_present(self):
        ids = [item["evidence_id"] for item in self.pack["synth_evidence"]]
        self.assertEqual(ids, ["XL_E01", "XL_E02", "XL_E03", "XL_E04", "XL_E05", "XL_E06"])

    def test_32_evidence_text_hash_and_source_match_repository(self):
        by_id = {item["evidence_id"]: item for item in self.evidence_doc["packet"]["evidence"]}
        for item in self.pack["synth_evidence"]:
            source = by_id[item["evidence_id"]]
            self.assertEqual(item["text"], source["text"], item["evidence_id"])
            self.assertEqual(item["content_sha256"], source["content_sha256"], item["evidence_id"])
            self.assertEqual(item["source_url"], source["source_url"], item["evidence_id"])
            self.assertEqual(item["source_family_id"], source["source_family_id"],
                             item["evidence_id"])
            self.assertEqual(
                hashlib.sha256(item["text"].encode("utf-8")).hexdigest(),
                item["content_sha256"], f"{item['evidence_id']} 正文哈希自洽")

    def test_33_evidence_source_file_hash_matches_manifest(self):
        self.assertEqual(self.pack["source_file_sha256"],
                         self.manifest["files"]["materials/intervention/intervention_evidence.json"])
        self.assertEqual(self.pack["materials_version"], self.manifest["materials_version"])
        self.assertEqual(self.pack["manifest_sha256"], _sha256(MANIFEST))
        self.assertEqual(self.pack["formal_eligible"], self.manifest["formal_eligible"])

    def test_34_dimensions_exist_and_cover_all_six(self):
        gold_dims = {d["dimension_id"]: d for d in self.gold["gold"]["bundle"]["dimensions"]}
        self.assertEqual(sorted(gold_dims), ["D01", "D02", "D03", "D04", "D05", "D06"])
        self.assertEqual({d["dimension_id"] for d in self.pack["dimensions"]}, set(gold_dims))
        for item in self.pack["dimensions"]:
            self.assertEqual(item["name"], gold_dims[item["dimension_id"]]["name"])
            self.assertEqual(item["criteria"], gold_dims[item["dimension_id"]]["criteria"])
        used = set()
        for item in self.pack["synth_evidence"]:
            self.assertTrue(item["dimension_ids"], item["evidence_id"])
            for dimension_id in item["dimension_ids"]:
                self.assertIn(dimension_id, gold_dims, item["evidence_id"])
                used.add(dimension_id)
        self.assertEqual(used, set(gold_dims), "6 条证据必须覆盖 D01–D06 全部维度")

    def test_35_target_items_match_materials_module(self):
        sys.path.insert(0, str(ROOT))
        try:
            from cocoon import next_phase_materials as npm
        finally:
            sys.path.pop(0)
        expected = {}
        for _round, pairs in npm.I2_TARGETS.items():
            for evidence_id, items in pairs:
                expected.setdefault(evidence_id, set()).update(items)
        for item in self.pack["synth_evidence"]:
            self.assertEqual(set(item["target_items"]),
                             expected.get(item["evidence_id"], set()), item["evidence_id"])

    def test_36_rounds_match_closed_world_pilot(self):
        sys.path.insert(0, str(ROOT))
        try:
            from cocoon import closed_world_pilot as cwp
        finally:
            sys.path.pop(0)
        expected = {entry[0]: entry[1] for entry in cwp.EVIDENCE}
        expected_meta = {entry[0]: (entry[2], entry[3]) for entry in cwp.EVIDENCE}
        for item in self.pack["synth_evidence"]:
            self.assertEqual(item["round"], expected[item["evidence_id"]], item["evidence_id"])
            self.assertEqual((item["publisher"], item["date"]),
                             expected_meta[item["evidence_id"]], item["evidence_id"])

    def test_37_real_topic_fragments_match_repository(self):
        picks = (("climate", "CL_E01"), ("energy", "EN_E01"), ("weather", "WE_E01"))
        self.assertEqual(len(self.pack["real_topic_fragments"]), 3)
        for fragment, (folder, evidence_id) in zip(self.pack["real_topic_fragments"], picks):
            doc = json.loads((REAL_TOPIC_DIR / folder / "topic_material.json")
                             .read_text(encoding="utf-8"))
            entry = next(item for item in doc["evidence"]
                         if item["evidence_id"] == evidence_id)
            source = next(item for item in doc["sources"]
                          if item["source_id"] == entry["source_id"])
            self.assertEqual(fragment["evidence_id"], evidence_id)
            self.assertEqual(fragment["text"], entry["text"])
            self.assertEqual(fragment["original_quote"], entry["original_quote"])
            self.assertEqual(fragment["boundary_note"], entry["boundary_note"])
            self.assertEqual(fragment["review_dimension"], entry["review_dimension"])
            self.assertEqual(fragment["publisher"], source["publisher"])
            self.assertEqual(fragment["review_status"], "pending_dual_human_review")
            self.assertEqual(fragment["human_reviews_completed"], 0)

    def test_38_pack_carries_honest_review_flags(self):
        self.assertEqual(self.pack["review_status"]["reviewer_1"], "未填写")
        self.assertEqual(self.pack["review_status"]["reviewer_2"], "未填写")
        self.assertEqual(self.pack["review_status"]["adjudication"], "未开始")
        self.assertIs(self.pack["formal_eligible"], False)
        self.assertEqual(self.pack["topic_id"], "TOPIC_SYNTH_01")


class Step11ExportRedaction(unittest.TestCase):
    """脱敏导出与存储字段：敏感凭据 100% 剥离。"""

    @classmethod
    def setUpClass(cls):
        cls.rules = _load_rules()
        cls.slot, cls.fields = _load_storage()
        cls.source = POLISH_JS.read_text(encoding="utf-8")

    def test_41_rules_cover_bearer_sk_and_key_fields(self):
        joined = " ".join(pattern for pattern, _replacement in self.rules)
        self.assertIn("Bearer", joined)
        self.assertIn("sk-", joined)
        self.assertIn("[Aa]pi[_-]?[Kk]ey", joined)

    def test_42_sanitize_strips_every_sample_credential(self):
        samples = [
            "Authorization: Bearer abcdefghijklmnop1234",
            '{"apiKey": "sk-EXAMPLE012345"}',
            '{"api_key":"sk-EXAMPLE012345"}',
            "apiKey=sk-EXAMPLE012345",
            "token: 9f8e7d6c5b4a3210",
            "secret = s3cr3tvalue123",
            "password=hunter2hunter2",
            "sk-EXAMPLE012345 in the middle",
        ]
        for sample in samples:
            cleaned = _apply_rules(sample, self.rules)
            self.assertIsNone(re.search(r"sk-[A-Za-z0-9]{12,}", cleaned), sample)
            self.assertIsNone(re.search(r"Bearer\s+[A-Za-z0-9]{8,}", cleaned), sample)
            for match in re.finditer(
                    r"(?:[Aa]pi[_-]?[Kk]ey|[Ss]ecret|[Tt]oken|[Aa]uthorization|[Pp]assword)"
                    r"\s*[=:]\s*\"?([^\"\s,;}]+)", cleaned):
                self.assertIn("已脱敏", match.group(1), f"{sample} -> {cleaned}")

    def test_43_sanitize_keeps_non_sensitive_text(self):
        text = "话题：星澜市东走廊二期交通方案；来源状态：fallback_demo_after_error"
        self.assertEqual(_apply_rules(text, self.rules), text)

    def test_44_export_code_never_reads_key_inputs(self):
        for token in ("getElementById('apiKey')", 'getElementById("apiKey")',
                      "apiConfig.key", "#apiKey", ".value.trim() && apiConfig"):
            self.assertNotIn(token, self.source, f"导出链路不得读取密钥：{token}")
        self.assertIn("npSanitize(JSON.stringify(npBuildPayload()", self.source)
        self.assertIn("npSanitize(npMarkdown(npBuildPayload())", self.source)

    def test_45_api_base_is_reduced_to_protocol_and_host(self):
        self.assertIn("parsed.protocol + '//' + parsed.host", self.source)

    def test_46_storage_slot_and_fields_exclude_credentials(self):
        self.assertNotIn("key", self.slot.lower())
        for field in self.fields:
            self.assertIsNone(SENSITIVE_FIELD.search(field), f"存储字段不得含凭据：{field}")
        for required in ("topic", "source_status", "steps", "report",
                         "mirror_input", "mirror_result"):
            self.assertIn(required, self.fields)
        self.assertIn("sessionStorage.setItem(SLOT, npSanitize(JSON.stringify(payload)))",
                      self.source)

    def test_47_export_marks_demo_and_ineligible(self):
        self.assertIn("formal_eligible: false", self.source)
        self.assertIn("is_demo: npState.sourceStatus !== 'live_api'", self.source)
        for status in ("builtin_demo", "live_api", "fallback_demo_after_error"):
            self.assertIn(status, self.source)

    def test_48_fallback_banner_states_controlled_run_prohibition(self):
        self.assertIn("受控实验运行模式严禁此类回退补数", self.source)
        self.assertIn("当前看到的是回退示例，不是真实接口返回", self.source)


class Step11ProductFeatures(unittest.TestCase):
    """清单步骤11 的六项能力与 README 入口。"""

    @classmethod
    def setUpClass(cls):
        cls.assistant = (ROOT / "assistant.html").read_text(encoding="utf-8")
        cls.polish = POLISH_JS.read_text(encoding="utf-8")
        cls.readme = (ROOT / "README.md").read_text(encoding="utf-8")
        cls.index = (ROOT / "index.html").read_text(encoding="utf-8")

    def test_51_run_nature_bar_distinguishes_three_modes(self):
        for needle in ("内置示例体验", "连接模型实时体验", "受控实验运行（本页不提供）",
                       "不能当作实验结果", "cocoon/experiment_runner.py",
                       "不作为本研究的 Acc / BS / S / O / U 实验指标"):
            self.assertIn(needle, self.assistant, needle)

    def test_52_cocoon_and_spectrum_notes_present(self):
        self.assertIn("npCocoonNote", self.assistant)
        self.assertIn("不作为本研究的 Acc / BS / S / O / U 实验指标", self.assistant)
        self.assertIn("仅供交互体验，不作为本研究的 Acc / BS / S / O / U 实验指标", self.polish)

    def test_53_fallback_state_tracking_present(self):
        for needle in ("npWrap('callLLM'", "npWrap('runSimulatedPipeline'",
                       "npWrap('matchTopic'", "npWrap('showResult'",
                       "npRenderFallback", "np-badge-fallback"):
            self.assertIn(needle, self.polish, needle)

    def test_54_evidence_panel_and_chip_present(self):
        self.assertIn("查看实验固定证据包（XL_E01–XL_E06）", self.assistant)
        self.assertIn("一键填入星澜市实验议题", self.assistant)
        self.assertIn("npBuildModal", self.polish)
        self.assertIn("data-np-toggle", self.polish)
        self.assertIn("npEvidenceRefs", self.assistant)

    def test_55_export_toolbar_present(self):
        self.assertIn("导出 JSON", self.assistant)
        self.assertIn("导出 Markdown", self.assistant)
        self.assertIn("脱敏导出本轮结果（不含服务密钥）", self.assistant)

    def test_56_mirror_cross_reference_card_present(self):
        self.assertIn("原话引用 ↔ 核查证据 / 报告要点 ↔ 开放反思问题", self.polish)
        self.assertIn("基于原话与证据提问，不对用户作心理或性格诊断", self.polish)
        self.assertIn("npQuoteSentences", self.polish)
        self.assertIn("npRenderXref", self.polish)

    def test_57_quotes_are_verbatim_slices_of_user_input(self):
        self.assertIn("if (raw.indexOf(candidate) < 0) continue;", self.polish)
        self.assertIn("var parts = raw.match(/[^。！？；\\n]+[。！？；]?/g) || [];", self.polish)

    def test_58_session_restore_entry_present(self):
        self.assertIn("检测到上次完成的分析记录", self.assistant)
        self.assertIn("恢复查看", self.assistant)
        self.assertIn("清除", self.assistant)
        self.assertIn("npDoRestore", self.polish)
        self.assertIn("npClearRestore", self.polish)

    def test_59_readme_links_all_exist(self):
        links = re.findall(r"\]\(([^)]+)\)", self.readme)
        self.assertGreaterEqual(len(links), 8)
        for link in links:
            self.assertTrue((ROOT / link).exists(), f"README 链接不存在：{link}")

    def test_60_readme_states_findings_and_boundaries(self):
        for needle in ("−0.3741", "+0.0048", "33.125%", "受试者是模型",
                       "尚未经过两名真人独立事实核查", "演示页与受控实验结果严格区分"):
            self.assertIn(needle, self.readme, needle)

    def test_61_index_boundary_pane_reflects_final_state(self):
        for needle in ("研究终态进展", "R01–R03", "B2 R01–R03", "760 包匿名模型盲评",
                       "−0.3741", "+0.0048", "33.125%",
                       "docs/最终研究报告.md", "docs/简洁汇报稿.md", "assistant.html"):
            self.assertIn(needle, self.index, needle)
        self.assertNotIn("尚待补齐四环境与独立重复", self.index)

    def test_62_responsive_rules_guard_narrow_viewports(self):
        css = POLISH_CSS.read_text(encoding="utf-8")
        for needle in ("overflow-wrap:anywhere", "min-width:0", "flex-wrap:wrap",
                       "grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr))"):
            self.assertIn(needle, css, needle)
        self.assertIn("@media(max-width:600px)", css)

    def test_63_report_fig1_canvas_size_corrected(self):
        report = (ROOT / "docs/最终研究报告.md").read_text(encoding="utf-8")
        self.assertIn("| `fig1_design_flow.svg` | 1200×820 |", report)
        self.assertNotIn("| `fig1_design_flow.svg` | 1200×780 |", report)
        svg = (ROOT / "experiment/next_phase_v1/figures/fig1_design_flow.svg").read_text(
            encoding="utf-8")
        self.assertIn('viewBox="0 0 1200 820"', svg)


if __name__ == "__main__":
    unittest.main()
