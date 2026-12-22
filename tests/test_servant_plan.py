"""从者养成素材规划：解析、素材/QP 计算、缓存、报告与 PC 端接线（不联网）。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent" / "custom")]
import servant_plan as planner  # noqa: E402


def fixture_catalog():
    return {
        "class_cn": {"saber": "剑(saber)", "caster": "术(caster)"},
        "servants": [
            {"id": "100100", "collection_no": 2, "name": "测试从者A", "name_jp": "テストA", "class": "saber", "rarity": 5},
            {"id": "100200", "collection_no": 3, "name": "测试从者B", "name_jp": "テストB", "class": "caster", "rarity": 4},
        ],
    }


def fixture_detail():
    def skill_map():
        return {
            str(level): {
                "items": [{"item": {"id": 6100 + level, "name": f"技能素材{level}", "type": "skillLvUp"}, "amount": 1}],
                "qp": 10000 * level,
            }
            for level in range(1, 10)
        }

    return {
        "id": 100100,
        "collectionNo": 2,
        "name": "测试从者A",
        "originalName": "テストA",
        "className": "saber",
        "rarity": 5,
        "ascensionMaterials": {
            "0": {"items": [{"item": {"id": 7001, "name": "剑阶银棋", "type": "tdLvUp"}, "amount": 5}], "qp": 100000},
            "1": {"items": [
                {"item": {"id": 7001, "name": "剑阶银棋", "type": "tdLvUp"}, "amount": 12},
                {"item": {"id": 6512, "name": "龙之牙", "type": "skillLvUp"}, "amount": 18},
            ], "qp": 300000},
            "2": {"items": [
                {"item": {"id": 7002, "name": "剑阶金像", "type": "tdLvUp"}, "amount": 5},
                {"item": {"id": 6002, "name": "英雄之证", "type": "skillLvUp"}, "amount": 29},
            ], "qp": 1000000},
            "3": {"items": [
                {"item": {"id": 7002, "name": "剑阶金像", "type": "tdLvUp"}, "amount": 12},
                {"item": {"id": 6512, "name": "龙之牙", "type": "skillLvUp"}, "amount": 5},
            ], "qp": 3000000},
        },
        "skillMaterials": skill_map(),
        "appendSkillMaterials": skill_map(),
    }


class FakeAtlas:
    def __init__(self, details=None, fail=False):
        self.details = details if details is not None else {100100: fixture_detail()}
        self.calls = []
        self.fail = fail

    def __call__(self, url):
        self.calls.append(url)
        if self.fail:
            raise RuntimeError("network down")
        path = url[len(planner.event_planner.ATLAS_URL):]
        parts = path.strip("/").split("/")
        if len(parts) == 4 and parts[0] == "nice" and parts[2] == "servant":
            servant_id = int(parts[3])
            if servant_id in self.details:
                return json.loads(json.dumps(self.details[servant_id], ensure_ascii=False))
        raise planner.event_planner.PlannerError(f"404 {path}")


class ServantPlanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        path = self.root / "agent" / "custom" / "servant_list.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(fixture_catalog(), ensure_ascii=False), "utf-8")

    def build(self, **kwargs):
        fetcher = kwargs.pop("fetcher", None) or FakeAtlas()
        return planner.build_plan(self.root, fetcher=fetcher, **kwargs)

    def test_default_target_computes_materials_and_qp(self):
        result = self.build(servant="2")
        self.assertEqual(result["servant"]["id"], 100100)
        self.assertEqual(result["servant"]["collection_no"], 2)
        self.assertEqual(result["servant"]["name"], "测试从者A")
        self.assertEqual(result["servant"]["class_cn"], "剑(saber)")
        self.assertEqual(result["target"], {"ascension": 4, "skills": [10, 10, 10], "append": [1, 1, 1]})
        self.assertEqual(result["totals"]["material_kinds"], 13)
        self.assertEqual(result["totals"]["material_quantity"], 113)
        self.assertEqual(result["totals"]["qp"], 5750000)
        self.assertEqual(result["totals"]["group_count"], 7)
        materials = {row["name"]: row for row in result["materials"]}
        self.assertEqual(materials["剑阶银棋"]["amount"], 17)
        self.assertEqual(materials["剑阶金像"]["amount"], 17)
        self.assertEqual(materials["龙之牙"]["amount"], 23)
        self.assertEqual(materials["英雄之证"]["amount"], 29)
        self.assertEqual(materials["技能素材1"]["amount"], 3)
        self.assertEqual(materials["技能素材1"]["type_label"], "技能强化素材")
        self.assertEqual(
            {row["category"]: row["amount"] for row in materials["技能素材1"]["breakdown_labels"]},
            {"skill": 3},
        )
        self.assertEqual(result["details"][0]["label"], "灵基再临 0→1")
        self.assertEqual(result["details"][0]["items"][0]["amount"], 5)
        self.assertEqual(len(result["details"]), 7)

    def test_append_skills_add_materials_and_qp(self):
        result = self.build(servant="100100", append="10,10,1")
        self.assertEqual(result["target"]["append"], [10, 10, 1])
        self.assertEqual(result["totals"]["material_quantity"], 131)
        self.assertEqual(result["totals"]["qp"], 6650000)
        self.assertEqual(result["totals"]["group_count"], 9)
        materials = {row["name"]: row for row in result["materials"]}
        self.assertEqual(materials["技能素材1"]["amount"], 5)
        self.assertEqual(
            {row["category"]: row["amount"] for row in materials["技能素材1"]["breakdown_labels"]},
            {"skill": 3, "append": 2},
        )

    def test_per_skill_levels_and_zero_target(self):
        result = self.build(servant="测试从者A", skills="6,10,1")
        self.assertEqual(result["target"]["skills"], [6, 10, 1])
        self.assertEqual(result["totals"]["qp"], 5000000)
        self.assertEqual(result["totals"]["material_quantity"], 100)
        materials = {row["name"]: row for row in result["materials"]}
        self.assertEqual(materials["技能素材1"]["amount"], 2)
        self.assertEqual(materials["技能素材6"]["amount"], 1)
        empty = self.build(servant="2", ascension=0, skills=1, append=1)
        self.assertEqual(empty["totals"], {"material_kinds": 0, "material_quantity": 0, "qp": 0, "group_count": 0})
        self.assertEqual(empty["materials"], [])
        html = planner.render_html(empty)
        self.assertIn("目标无需任何素材", html)

    def test_resolve_servant_by_number_name_and_id(self):
        self.assertEqual(planner.resolve_servant(self.root, "2")["id"], 100100)
        self.assertEqual(planner.resolve_servant(self.root, "テストB")["id"], 100200)
        self.assertEqual(planner.resolve_servant(self.root, "100100")["id"], 100100)
        unknown = planner.resolve_servant(self.root, "123456")
        self.assertEqual(unknown["id"], 123456)
        with self.assertRaises(planner.ServantPlanError) as ctx:
            planner.resolve_servant(self.root, "测试")
        self.assertIn("匹配到多个从者", str(ctx.exception))
        with self.assertRaises(planner.ServantPlanError) as ctx:
            planner.resolve_servant(self.root, "不存在的从者")
        self.assertIn("未找到名称包含", str(ctx.exception))
        with self.assertRaises(planner.ServantPlanError) as ctx:
            planner.resolve_servant(self.root, "999")
        self.assertIn("未在随包图鉴中找到编号", str(ctx.exception))
        with self.assertRaises(planner.ServantPlanError):
            planner.resolve_servant(self.root, " ")

    def test_validation_errors(self):
        for kwargs in ({"ascension": 5}, {"ascension": -1}, {"skills": "0"}, {"skills": "10,10"},
                       {"skills": "abc"}, {"append": "1,2"}, {"append": "11"}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(planner.ServantPlanError):
                    self.build(servant="2", **kwargs)
        with self.assertRaises(planner.ServantPlanError):
            self.build(servant="")

    def test_cache_and_refresh(self):
        first = FakeAtlas()
        planner.build_plan(self.root, "2", fetcher=first)
        self.assertEqual(len(first.calls), 1)
        second = FakeAtlas()
        planner.build_plan(self.root, "2", fetcher=second)
        self.assertEqual(second.calls, [])
        third = FakeAtlas()
        planner.build_plan(self.root, "2", refresh=True, fetcher=third)
        self.assertEqual(len(third.calls), 1)

    def test_network_error_without_cache_is_actionable(self):
        with self.assertRaises(planner.ServantPlanError) as ctx:
            planner.build_plan(self.root, "2", fetcher=FakeAtlas(fail=True))
        self.assertIn("无法获取从者数据", str(ctx.exception))

    def test_format_qp_and_summary(self):
        self.assertEqual(planner.format_qp(5750000), "575 万")
        self.assertEqual(planner.format_qp(123000000), "1.23 亿")
        self.assertEqual(planner.format_qp(1200), "1200")
        result = self.build(servant="2")
        text = planner.summary_text(result)
        self.assertIn("测试从者A", text)
        self.assertIn("No.2", text)
        self.assertIn("技能 10/10/10", text)
        self.assertIn("13 种，共 113 件", text)
        self.assertIn("575 万", text)


class ReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        path = self.root / "agent" / "custom" / "servant_list.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(fixture_catalog(), ensure_ascii=False), "utf-8")
        self.result = planner.build_plan(self.root, "2", fetcher=FakeAtlas())

    def test_html_escapes_and_renders_sections(self):
        data = json.loads(json.dumps(self.result, ensure_ascii=False))
        data["servant"]["name"] = "<script>alert(1)</script>"
        data["materials"][0]["name"] = "<b>素材</b>"
        data["details"][0]["label"] = "<i>阶段</i>"
        html = planner.render_html(data)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("<b>素材</b>", html)
        self.assertIn("&lt;b&gt;素材&lt;/b&gt;", html)
        self.assertIn("&lt;i&gt;阶段&lt;/i&gt;", html)
        for marker in ("素材清单", "计算明细", "QP 合计", "575 万", "No.2", "目标："):
            self.assertIn(marker, html)

    def test_write_report_files(self):
        paths = planner.write_plan_report(self.result, self.root)
        self.assertTrue(paths["html_path"].is_file())
        self.assertTrue(paths["json_path"].is_file())
        saved = json.loads(paths["json_path"].read_text("utf-8"))
        self.assertEqual(saved["servant"]["id"], 100100)
        self.assertIn("素材清单", paths["html_path"].read_text("utf-8"))


class InterfaceAndActionTests(unittest.TestCase):
    def test_interface_registration_and_android_removal(self):
        interface = json.loads((ROOT / "assets/interface.json").read_text("utf-8"))
        options = json.loads((ROOT / "assets/options/从者素材规划.json").read_text("utf-8"))["option"]
        self.assertIn("options/从者素材规划.json", interface["import"])
        self.assertIn("tasks/从者素材规划.json", interface["import"])
        expected = {"从者规划-服务器", "从者规划-从者", "从者规划-灵基再临", "从者规划-技能等级",
                    "从者规划-追加技能", "从者规划-刷新策略"}
        self.assertEqual(set(options), expected)
        self.assertEqual(options["从者规划-服务器"]["default_case"], "CN")
        task = json.loads((ROOT / "assets/tasks/从者素材规划.json").read_text("utf-8"))["task"][0]
        self.assertEqual(task["entry"], "从者素材规划")
        self.assertEqual(set(task["option"]), expected)
        pipeline = json.loads((ROOT / "assets/resource/base/pipeline/从者素材规划.json").read_text("utf-8"))
        self.assertEqual(pipeline["从者素材规划"]["action"]["param"]["custom_action"], "servant_plan")
        self.assertEqual(set(pipeline["从者素材规划-配置"]["attach"]),
                         {"region", "servant", "ascension", "skills", "append", "refresh"})
        try:
            from tools.prepare_android import adapt_interface, load_interface
            mobile = adapt_interface(load_interface(ROOT / "assets"), ROOT / "assets")
        except Exception as exc:  # optional deps absent in minimal test env
            self.skipTest(f"prepare_android unavailable: {exc}")
        self.assertNotIn("从者素材规划", [item["name"] for item in mobile.get("task", [])])
        for name in expected:
            self.assertNotIn(name, mobile.get("option", {}))

    def test_android_environment_is_rejected(self):
        with patch.dict("os.environ", {"MAAFGO_PLATFORM": "android"}):
            with self.assertRaises(planner.ServantPlanError):
                planner.build_plan(ROOT, "2")
            with self.assertRaises(planner.ServantPlanError):
                planner.write_plan_report({}, ROOT)


class ActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from maa.agent.agent_server import AgentServer
        with patch.object(AgentServer, "custom_action", lambda *args, **kwargs: (lambda cls: cls)):
            import servant_plan_action as action
        cls.action = action

    def context(self, **attach):
        class Context:
            def get_node_data(self, target):
                self.target = target
                return {"attach": attach}

        return Context()

    def sample_result(self):
        return {
            "servant": {"id": 100100, "collection_no": 2, "name": "测试从者A", "class_cn": "剑(saber)",
                        "rarity": 5},
            "region": "CN", "target": {"ascension": 4, "skills": [10, 10, 10], "append": [1, 1, 1]},
            "totals": {"material_kinds": 0, "material_quantity": 0, "qp": 0},
            "materials": [], "details": [], "warnings": [],
        }

    def test_success_builds_plan_writes_report_and_opens(self):
        paths = {"html_path": ROOT / "config" / "Reports" / "servant_plan" / "report.html"}
        with patch.object(self.action.servant_plan, "build_plan", return_value=self.sample_result()) as build, \
                patch.object(self.action.servant_plan, "write_plan_report", return_value=paths) as write, \
                patch.object(self.action.webbrowser, "open", return_value=True) as opened:
            result = self.action.ServantPlanAction().run(
                self.context(region="JP", servant="阿尔托莉雅", ascension=4, skills="10,10,6",
                             append="10,10,1", refresh=True), None,
            )
        self.assertTrue(result.success)
        kwargs = build.call_args.kwargs
        self.assertEqual(kwargs["region"], "JP")
        self.assertEqual(kwargs["servant"], "阿尔托莉雅")
        self.assertEqual(kwargs["ascension"], 4)
        self.assertEqual(kwargs["skills"], "10,10,6")
        self.assertEqual(kwargs["append"], "10,10,1")
        self.assertTrue(kwargs["refresh"])
        write.assert_called_once()
        opened.assert_called_once()

    def test_failure_is_reported_without_opening_browser(self):
        with patch.object(self.action.servant_plan, "build_plan",
                          side_effect=planner.ServantPlanError("未找到从者")), \
                patch.object(self.action.webbrowser, "open") as opened:
            result = self.action.ServantPlanAction().run(self.context(servant="不存在"), None)
        self.assertFalse(result.success)
        opened.assert_not_called()

    def test_android_platform_is_rejected(self):
        with patch.dict("os.environ", {"MAAFGO_PLATFORM": "android"}):
            result = self.action.ServantPlanAction().run(self.context(servant="2"), None)
        self.assertFalse(result.success)


if __name__ == "__main__":
    unittest.main()
