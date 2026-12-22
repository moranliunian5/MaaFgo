"""离线截图识别调试的真实框架回归：只识别内存图片，不连接设备或点击。"""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent" / "custom")]
import recognition_debug as debug  # noqa: E402

HAS_MAAFW = importlib.util.find_spec("maa") is not None and importlib.util.find_spec("cv2") is not None


@unittest.skipUnless(HAS_MAAFW, "maafw/opencv unavailable")
class FrameworkProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = debug.build_catalog(ROOT, "cn")
        try:
            cls.recognizer = debug.OfflineRecognizer(ROOT, "cn")
        except debug.DebugError as exc:
            raise unittest.SkipTest(str(exc))
        cls.image = debug.read_image(ROOT / "tests/fixtures/4399/test_1.png")

    def test_template_hit_reports_box_score_and_threshold(self):
        target = self.catalog["4399-关闭弹窗-我知道了前往查看"]
        result = self.recognizer.probe(self.image, target)
        self.assertTrue(result["hit"], result)
        self.assertEqual(result["type"], "TemplateMatch")
        self.assertEqual(result["threshold"], 0.78)
        self.assertGreater(result["score"], 0.78)
        x, y, w, h = result["box"]
        self.assertGreaterEqual(x, 500)
        self.assertLessEqual(x + w, 800)
        self.assertGreaterEqual(y, 440)
        self.assertLessEqual(y + h, 520)
        self.assertGreaterEqual(result["elapsed_ms"], 0)

    def test_template_miss_reports_best_candidate(self):
        target = self.catalog["4399-关闭弹窗-前往游戏盒领取-小"]
        result = self.recognizer.probe(self.image, target)
        self.assertFalse(result["hit"])
        self.assertIsNone(result["box"])
        self.assertEqual(result["threshold"], 0.9)
        candidate = result["candidate"]
        self.assertIsInstance(candidate, dict)
        self.assertLess(candidate["score"], 0.9)
        self.assertEqual(len(candidate["box"]), 4)

    def test_or_node_runs_without_error(self):
        target = self.catalog["助战选择-界面标题锚点"]
        result = self.recognizer.probe(self.image, target)
        self.assertEqual(result["type"], "Or")
        self.assertFalse(result["hit"])
        self.assertEqual(result["error"], "")
        self.assertIn("子项命中", result["note"])

    def test_run_debug_writes_report_annotation_and_json(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "report.html"
            result = debug.run_debug(
                ROOT, [str(ROOT / "tests/fixtures/4399/test_1.png")], region="cn",
                nodes=["4399-关闭弹窗-我知道了前往查看", "4399-关闭弹窗-前往游戏盒领取-小"],
                output=output,
            )
            report = result["report"]
            self.assertEqual(report["totals"]["screenshots"], 1)
            self.assertEqual(report["totals"]["nodes"], 2)
            self.assertEqual(report["totals"]["probes"], 2)
            self.assertEqual(report["totals"]["hits"], 1)
            shot = report["screenshots"][0]
            self.assertEqual(shot["size"], [1280, 720])
            self.assertTrue(shot["results"][0]["hit"])
            self.assertEqual(shot["results"][0]["index"], 1)
            self.assertEqual(shot["results"][1]["index"], 2)
            self.assertTrue(output.is_file())
            self.assertTrue(result["json_path"].is_file())
            self.assertTrue((Path(temp) / shot["annotated"]).is_file())
            html = output.read_text("utf-8")
            self.assertIn("4399-关闭弹窗-我知道了前往查看", html)
            self.assertIn("report-shot-01.png", html)
            saved = json.loads(result["json_path"].read_text("utf-8"))
            self.assertEqual(saved["totals"]["hits"], 1)

    def test_custom_node_is_skipped(self):
        custom = next(node for node in self.catalog.values() if node.recognition_type == "Custom")
        with tempfile.TemporaryDirectory() as temp:
            result = debug.run_debug(
                ROOT, [str(ROOT / "tests/fixtures/4399/test_1.png")],
                nodes=[custom.name], output=Path(temp) / "report.html",
            )
            item = result["report"]["screenshots"][0]["results"][0]
            self.assertTrue(item["skipped"])
            self.assertIsNone(item["hit"])
            self.assertIn("Agent", item["skip_reason"])
            self.assertEqual(result["report"]["totals"]["hits"], 0)

    def test_pipeline_scan_on_4399_includes_disabled_nodes(self):
        with tempfile.TemporaryDirectory() as temp:
            result = debug.run_debug(
                ROOT, [str(ROOT / "tests/fixtures/4399/test_1.png")],
                pipelines=["4399登录弹窗"], output=Path(temp) / "report.html",
            )
            report = result["report"]
            self.assertEqual(report["mode"], "pipelines")
            self.assertEqual(report["totals"]["nodes"], 8)
            self.assertGreater(report["totals"]["hits"], 0)
            self.assertTrue(any(not item["enabled"] for item in report["targets"]))


if __name__ == "__main__":
    unittest.main()
