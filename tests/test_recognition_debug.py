"""离线截图识别调试：节点解析、截图收集、报告渲染与真实框架识别（不连接设备）。"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent" / "custom")]
import recognition_debug as debug  # noqa: E402


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")


class CatalogAndTargetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        demo = {
            "节点A": {"recognition": {"type": "TemplateMatch", "param": {
                "template": "a.png", "threshold": 0.82}}},
            "节点B": {"enabled": False, "recognition": "OCR", "roi": [0, 0, 100, 40],
                    "expected": ["开始"]},
            "节点C": {"action": {"type": "DoNothing"}},
            "节点D": {"recognition": {"type": "Custom", "param": {"custom_recognition": "x"}}},
            "节点E": {"recognition": {"type": "Or", "param": {"any_of": ["节点A", "节点B"]}}},
        }
        write_json(self.root / "assets/resource/base/pipeline/示例.json", demo)
        write_json(self.root / "assets/resource/cn/pipeline/覆盖.json", {
            "节点A": {"recognition": {"type": "ColorMatch", "param": {
                "lower": [1, 2, 3], "upper": [4, 5, 6]}}},
            "区服节点": {"recognition": {"type": "DirectHit"}},
        })

    def test_catalog_reads_region_override_and_types(self):
        catalog = debug.build_catalog(self.root, "cn")
        self.assertIn("节点A", catalog)
        self.assertEqual(catalog["节点A"].recognition_type, "ColorMatch")
        self.assertEqual(catalog["节点A"].pipeline, "覆盖")
        self.assertEqual(catalog["节点A"].layer, "cn")
        self.assertEqual(catalog["节点B"].recognition_type, "OCR")
        self.assertFalse(catalog["节点B"].enabled)
        self.assertFalse(catalog["节点C"].has_recognition)
        self.assertEqual(catalog["节点D"].recognition_type, "Custom")
        # jp 不存在时仅加载 base
        jp = debug.build_catalog(self.root, "jp")
        self.assertEqual(jp["节点A"].recognition_type, "TemplateMatch")
        self.assertNotIn("区服节点", jp)

    def test_pipeline_scan_skips_default_and_custom_but_keeps_disabled(self):
        catalog = debug.build_catalog(self.root, "cn")
        # 节点A 已被 cn/覆盖 重定义，归入「覆盖」管线；「示例」剩节点B（禁用）与节点E
        targets, warnings = debug.resolve_targets(catalog, pipelines=["示例"])
        names = [item.name for item in targets]
        self.assertEqual(names, ["节点B", "节点E"])
        self.assertEqual(targets[0].pipeline, "示例")
        self.assertTrue(any("跳过" in item for item in warnings))
        covered, _ = debug.resolve_targets(catalog, pipelines=["覆盖"])
        self.assertEqual([item.name for item in covered], ["节点A"])
        self.assertEqual(covered[0].recognition_type, "ColorMatch")

    def test_node_tokens_exact_wildcard_and_close_match(self):
        catalog = debug.build_catalog(self.root, "cn")
        targets, warnings = debug.resolve_targets(catalog, nodes=["节点A", "节点D", "节点*"])
        self.assertEqual([item.name for item in targets], ["节点A", "节点D", "节点B", "节点C", "节点E"])
        self.assertEqual(warnings, [])
        targets, warnings = debug.resolve_targets(catalog, nodes=["节点ZZZ"])
        self.assertEqual(targets, [])
        self.assertTrue(any("未找到节点" in item and "相近节点" in item for item in warnings))
        targets, warnings = debug.resolve_targets(catalog, pipelines=["不存在的管线"])
        self.assertEqual(targets, [])
        self.assertTrue(any("未找到管线" in item for item in warnings))

    def test_scan_all_respects_enabled_flag(self):
        catalog = debug.build_catalog(self.root, "cn")
        targets, warnings = debug.resolve_targets(catalog, scan_all=True)
        self.assertEqual([item.name for item in targets], ["节点A", "节点E"])
        self.assertTrue(any("默认禁用" in item for item in warnings))
        targets, _ = debug.resolve_targets(catalog, scan_all=True, include_disabled=True)
        self.assertEqual([item.name for item in targets], ["节点A", "节点B", "节点E"])

    def test_split_tokens_and_paths(self):
        self.assertEqual(debug.split_tokens("a, b；c\nd;e"), ["a", "b", "c", "d", "e"])
        self.assertEqual(debug.split_tokens(["x,y", " z "]), ["x", "y", "z"])
        self.assertEqual(debug.split_paths("C:/a,b/shot.png;C:/c/shot.png"), ["C:/a,b/shot.png", "C:/c/shot.png"])
        self.assertEqual(debug.format_threshold([0.8]), "0.8")
        self.assertEqual(debug.format_threshold(0.75), "0.75")
        self.assertEqual(debug.format_threshold(None), "")

    def test_packaged_layout_uses_resource_directory(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        pipeline = root / "resource" / "base" / "pipeline" / "打包示例.json"
        pipeline.parent.mkdir(parents=True)
        pipeline.write_text(json.dumps({
            "打包节点": {"recognition": {"type": "TemplateMatch", "param": {
                "template": "missing.png", "threshold": 0.8}}},
        }, ensure_ascii=False), "utf-8")
        self.assertEqual(debug.resource_root(root), root / "resource")
        catalog = debug.build_catalog(root, "cn")
        self.assertEqual(catalog["打包节点"].pipeline, "打包示例")
        self.assertEqual(catalog["打包节点"].recognition_type, "TemplateMatch")
        # 源码仓库仍优先使用 assets/resource
        self.assertEqual(debug.resource_root(ROOT), ROOT / "assets" / "resource")


class CollectImagesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_directory_collects_images_and_evidence_screens(self):
        folder = self.root / "shots"
        folder.mkdir(parents=True)
        (folder / "a.png").write_bytes(b"a")
        (folder / "note.txt").write_text("x", "utf-8")
        evidence = folder / "auto-battle-x"
        evidence.mkdir()
        (evidence / "screen.png").write_bytes(b"s")
        paths, warnings = debug.collect_images(self.root, [str(folder)])
        self.assertEqual([p.name for p in paths], ["a.png", "screen.png"])
        self.assertEqual(warnings, [])

    def test_missing_or_unsupported_paths_warn_and_fail(self):
        with self.assertRaises(debug.DebugError) as ctx:
            debug.collect_images(self.root, ["missing.png"])
        self.assertIn("没有可用的截图", str(ctx.exception))
        (self.root / "bad.txt").write_text("x", "utf-8")
        with self.assertRaises(debug.DebugError) as ctx:
            debug.collect_images(self.root, ["bad.txt", "missing.png"])
        message = str(ctx.exception)
        self.assertIn("不是支持的图片文件", message)
        self.assertIn("截图不存在", message)

    def test_fallback_uses_latest_evidence_screenshot(self):
        evidence_root = self.root / "debug" / "evidence"
        old = evidence_root / "auto-battle-old"
        new = evidence_root / "auto-battle-new"
        for folder in (old, new):
            folder.mkdir(parents=True)
            (folder / "screen.png").write_bytes(b"png")
        os.utime(old / "screen.png", (1_700_000_000, 1_700_000_000))
        os.utime(new / "screen.png", (1_700_000_100, 1_700_000_100))
        self.assertEqual(debug.latest_evidence_screenshot(self.root), new / "screen.png")
        paths, warnings = debug.collect_images(self.root, [])
        self.assertEqual(paths, [new / "screen.png"])
        self.assertTrue(any("最新失败现场" in item for item in warnings))

    def test_no_evidence_and_no_input_raises_helpful_error(self):
        with self.assertRaises(debug.DebugError) as ctx:
            debug.collect_images(self.root, [])
        self.assertIn("debug/evidence", str(ctx.exception))


class ReportHtmlTests(unittest.TestCase):
    def sample_report(self):
        return {
            "schema_version": 1,
            "tool": "recognition_debug",
            "generated_at": "2026-12-22T22:00:00+08:00",
            "root": "/tmp/project",
            "region": "cn",
            "layers": ["base", "cn"],
            "mode": "nodes",
            "targets": [],
            "warnings": ["示例提示 <tag>"],
            "totals": {"screenshots": 1, "nodes": 4, "probes": 4, "hits": 1, "elapsed_ms": 1234.5},
            "screenshots": [{
                "index": 1,
                "path": "C:/shots/<x>.png",
                "name": "shot<1>.png",
                "size": [1280, 720],
                "resolution_warning": "分辨率提示",
                "elapsed_ms": 500.0,
                "annotated": "report-shot-01.png",
                "hits": 1,
                "results": [
                    {"index": 1, "node": "<script>alert(1)</script>", "pipeline": "demo",
                     "type": "OCR", "enabled": False, "hit": True, "box": [1, 2, 30, 40],
                     "score": 0.9812, "text": "<b>你好</b>", "count": None, "note": "",
                     "candidate": None, "elapsed_ms": 12.3, "skipped": False,
                     "skip_reason": "", "error": "", "threshold": 0.3},
                    {"index": 2, "node": "未命中节点", "pipeline": "demo", "type": "TemplateMatch",
                     "enabled": True, "hit": False, "box": None, "score": None, "text": None,
                     "count": None, "note": "", "candidate": {"score": 0.451, "box": [1, 1, 2, 2]},
                     "elapsed_ms": 10.0, "skipped": False, "skip_reason": "", "error": "",
                     "threshold": 0.8},
                    {"index": 3, "node": "跳过节点", "pipeline": "demo", "type": "Custom",
                     "enabled": True, "hit": None, "box": None, "score": None, "text": None,
                     "count": None, "note": "", "candidate": None, "elapsed_ms": 0.0,
                     "skipped": True, "skip_reason": "需要 Agent", "error": "", "threshold": None},
                    {"index": 4, "node": "错误节点", "pipeline": "demo", "type": "TemplateMatch",
                     "enabled": True, "hit": None, "box": None, "score": None, "text": None,
                     "count": None, "note": "", "candidate": None, "elapsed_ms": 0.0,
                     "skipped": False, "skip_reason": "", "error": "识别参数无效", "threshold": None},
                ],
            }],
        }

    def test_html_escapes_and_renders_statuses_and_annotation(self):
        text = debug.render_html(self.sample_report())
        self.assertNotIn("<script>alert(1)</script>", text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", text)
        self.assertIn("&lt;b&gt;你好&lt;/b&gt;", text)
        self.assertIn("示例提示 &lt;tag&gt;", text)
        self.assertIn("report-shot-01.png", text)
        self.assertIn("默认禁用", text)
        self.assertIn("最高候选 0.451", text)
        self.assertIn("阈值 0.8", text)
        self.assertIn("跳过：需要 Agent", text)
        self.assertIn("识别参数无效", text)
        self.assertIn("命中 1 / 4", text)
        self.assertIn("分辨率提示", text)
        self.assertIn("data-filter=\"hit\"", text)
        self.assertIn("仅命中", text)
        self.assertIn("1.23 秒", text)

    def test_empty_report_renders_placeholder(self):
        report = self.sample_report()
        report["screenshots"] = []
        report["warnings"] = []
        text = debug.render_html(report)
        self.assertIn("没有截图结果", text)


class InterfaceAndPcOnlyTests(unittest.TestCase):
    def test_interface_registration_and_android_removal(self):
        interface = json.loads((ROOT / "assets/interface.json").read_text("utf-8"))
        options = json.loads((ROOT / "assets/options/截图调试.json").read_text("utf-8"))["option"]
        self.assertIn("options/截图调试.json", interface["import"])
        self.assertIn("tasks/截图调试.json", interface["import"])
        expected_options = {"截图调试-服务器", "截图调试-截图路径", "截图调试-识别节点", "截图调试-管线文件"}
        self.assertEqual(set(options), expected_options)
        self.assertEqual(options["截图调试-服务器"]["default_case"], "cn")
        task = json.loads((ROOT / "assets/tasks/截图调试.json").read_text("utf-8"))["task"][0]
        self.assertEqual(task["entry"], "截图调试")
        self.assertEqual(set(task["option"]), expected_options)
        pipeline = json.loads((ROOT / "assets/resource/base/pipeline/截图调试.json").read_text("utf-8"))
        self.assertEqual(pipeline["截图调试"]["action"]["param"]["custom_action"], "recognition_debug")
        attach = pipeline["截图调试-配置"]["attach"]
        self.assertEqual(set(attach), {"region", "images", "nodes", "pipelines"})
        try:
            from tools.prepare_android import adapt_interface, load_interface
            mobile = adapt_interface(load_interface(ROOT / "assets"), ROOT / "assets")
        except Exception as exc:  # optional deps absent in minimal test env
            self.skipTest(f"prepare_android unavailable: {exc}")
        self.assertNotIn("截图识别调试", [item["name"] for item in mobile.get("task", [])])
        for name in expected_options:
            self.assertNotIn(name, mobile.get("option", {}))

    def test_android_platform_is_rejected(self):
        with patch.dict("os.environ", {"MAAFGO_PLATFORM": "android"}):
            with self.assertRaises(debug.DebugError) as ctx:
                debug.run_debug(ROOT, ["x.png"], nodes=["节点A"])
        self.assertIn("仅支持 PC 端", str(ctx.exception))


HAS_MAAFW = importlib.util.find_spec("maa") is not None


@unittest.skipUnless(HAS_MAAFW, "maafw unavailable")
class ActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from unittest.mock import patch as _patch
        from maa.agent.agent_server import AgentServer
        with _patch.object(AgentServer, "custom_action", lambda *args, **kwargs: (lambda cls: cls)):
            import recognition_debug_action as action
        cls.action = action

    def context(self, **attach):
        action = self.action

        class Context:
            def get_node_data(self, target):
                self.target = target
                return {"attach": attach}

        return Context()

    def test_empty_selection_fails_before_starting_subprocess(self):
        with patch.object(self.action.subprocess, "run") as run:
            result = self.action.RecognitionDebugAction().run(self.context(), None)
        self.assertFalse(result.success)
        run.assert_not_called()

    def test_success_builds_command_and_opens_report(self):
        calls = []

        class Proc:
            returncode = 0
            stdout = "离线截图识别调试完成：1 张截图 × 1 个节点，命中 1，耗时 0.1 秒\n"
            stderr = "提示：示例\n"

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            return Proc()

        with patch.object(self.action.subprocess, "run", side_effect=fake_run), \
                patch.object(self.action.webbrowser, "open", return_value=True) as opened:
            result = self.action.RecognitionDebugAction().run(self.context(
                region="cn", nodes="4399-关闭弹窗-我知道了前往查看, 4399-*",
                pipelines="", images="tests/fixtures/4399/test_1.png",
            ), None)
        self.assertTrue(result.success)
        command, kwargs = calls[0]
        self.assertEqual(command[0], sys.executable)
        self.assertIn("tools", command[1])
        self.assertIn("--node", command)
        self.assertEqual(command.count("--node"), 2)
        self.assertIn("--", command)
        self.assertEqual(command[command.index("--") + 1:], ["tests/fixtures/4399/test_1.png"])
        self.assertEqual(kwargs["cwd"], str(ROOT))
        self.assertTrue(kwargs["env"]["PYTHONUTF8"])
        opened.assert_called_once()

    def test_failure_returns_false_with_stderr_logged(self):
        class Proc:
            returncode = 2
            stdout = ""
            stderr = "离线截图识别调试失败：未找到节点"

        with patch.object(self.action.subprocess, "run", return_value=Proc()), \
                patch.object(self.action.webbrowser, "open") as opened:
            result = self.action.RecognitionDebugAction().run(
                self.context(nodes="不存在节点"), None,
            )
        self.assertFalse(result.success)
        opened.assert_not_called()

    def test_android_platform_is_rejected(self):
        with patch.dict("os.environ", {"MAAFGO_PLATFORM": "android"}):
            result = self.action.RecognitionDebugAction().run(self.context(nodes="节点A"), None)
        self.assertFalse(result.success)


if __name__ == "__main__":
    unittest.main()
