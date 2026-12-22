"""活动商店与素材规划：数据解析、刷取计算、缓存、报告与 PC 端接线（不联网）。"""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent" / "custom")]
import event_planner as planner  # noqa: E402

NOW = 1_800_000_000
DAY = 86400


def fixture_data():
    active_start = NOW - 3600
    active_end = NOW + 3 * DAY
    events = [
        {"id": 90001, "type": "eventQuest", "name": "测试活动 万圣节",
         "startedAt": active_start, "endedAt": active_end, "warIds": [9200]},
        {"id": 90003, "type": "eventQuest", "name": "无商店活动",
         "startedAt": NOW - 100, "endedAt": NOW + 2 * DAY, "warIds": [9201]},
        {"id": 90004, "type": "eventQuest", "name": "旧活动 圣诞",
         "startedAt": NOW - 10 * DAY, "endedAt": NOW - DAY, "warIds": [9200]},
        {"id": 90002, "type": "loginBonus", "name": "签到活动",
         "startedAt": active_start, "endedAt": active_end, "warIds": []},
    ]
    shop = [
        {"id": 1, "name": "传承结晶", "detail": "突破素材", "purchaseType": "item",
         "cost": {"amount": 100, "item": {"id": 900, "name": "活动券A", "type": "eventItem"}},
         "limitNum": 2, "setNum": 1},
        {"id": 2, "name": "虚数环", "detail": "技能素材", "purchaseType": "item",
         "cost": {"amount": 50, "item": {"id": 900, "name": "活动券A", "type": "eventItem"}},
         "limitNum": 3, "setNum": 1},
        {"id": 3, "name": "活动礼装", "detail": "", "purchaseType": "equip",
         "cost": {"amount": 200, "item": {"id": 901, "name": "活动券B", "type": "eventItem"}},
         "limitNum": 1, "setNum": 1},
        {"id": 4, "name": "QP", "detail": "无限兑换", "purchaseType": "item",
         "cost": {"amount": 3, "item": {"id": 900, "name": "活动券A", "type": "eventItem"}},
         "limitNum": 0, "setNum": 10000},
        {"id": 5, "name": "付费礼包", "detail": "", "purchaseType": "item",
         "cost": {"amount": 1, "item": {"id": 902, "name": "圣晶石", "type": "stone"}},
         "limitNum": 1, "setNum": 1},
    ]
    war = {
        "id": 9200, "name": "活动地图",
        "spots": [{
            "id": 920001, "name": "活动会场",
            "quests": [
                {"id": 940001, "name": "A本 活动币", "type": "event", "consume": 30,
                 "consumeItem": [], "flags": ["displayLoopmark"], "afterClear": "repeatLast"},
                {"id": 940002, "name": "B本 高收益", "type": "event", "consume": 40,
                 "consumeItem": [], "flags": ["displayLoopmark"], "afterClear": "repeatLast"},
                {"id": 940003, "name": "剧情关", "type": "main", "consume": 5,
                 "consumeItem": [], "flags": [], "afterClear": "close"},
                {"id": 940004, "name": "道具关", "type": "event", "consume": 40,
                 "consumeItem": [{"item": {"id": 94150004}, "amount": 1}],
                 "flags": ["displayLoopmark"], "afterClear": "repeatLast"},
            ],
        }],
    }
    data = {
        "/export/CN/basic_event.json": events,
        "/export/JP/basic_event.json": events,
        "/nice/CN/event/90003": {"id": 90003, "name": "无商店活动", "type": "eventQuest",
                                 "startedAt": NOW - 100, "endedAt": NOW + 2 * DAY,
                                 "warIds": [9201], "shop": []},
        "/nice/CN/event/90001": {"id": 90001, "name": "测试活动 万圣节", "type": "eventQuest",
                                 "startedAt": active_start, "endedAt": active_end,
                                 "warIds": [9200], "shop": shop},
        "/nice/CN/event/90004": {"id": 90004, "name": "旧活动 圣诞", "type": "eventQuest",
                                 "startedAt": NOW - 10 * DAY, "endedAt": NOW - DAY,
                                 "warIds": [9200], "shop": shop[:1]},
        "/nice/CN/war/9200": war,
        "/nice/CN/quest/940001/1": {"id": 940001, "consume": 30, "drops": []},
        "/nice/JP/quest/940001/1": {"id": 940001, "consume": 30, "drops": [
            {"type": "item", "objectId": 900, "num": 3, "dropExpected": 2.0, "runs": 100, "dropCount": 200},
            {"type": "item", "objectId": 6001, "num": 1, "dropExpected": 0.5, "runs": 100, "dropCount": 50},
            {"type": "item", "objectId": 7000, "num": 100, "dropExpected": 100.0, "runs": 100, "dropCount": 10000},
            {"type": "servant", "objectId": 1234, "num": 1, "dropExpected": 0.01, "runs": 100, "dropCount": 1},
        ]},
        "/nice/CN/quest/940002/1": {"id": 940002, "consume": 40, "drops": [
            {"type": "item", "objectId": 900, "num": 1, "dropExpected": 10.0, "runs": 50, "dropCount": 500},
            {"type": "item", "objectId": 901, "num": 2, "dropExpected": 1.0, "runs": 50, "dropCount": 50},
            {"type": "item", "objectId": 6002, "num": 1, "dropExpected": 1.0, "runs": 50, "dropCount": 50},
        ]},
        "/nice/CN/item/6001": {"id": 6001, "name": "龙之牙", "type": "item"},
        "/nice/CN/item/6002": {"id": 6002, "name": "英雄之证", "type": "item"},
        "/nice/CN/item/7000": {"id": 7000, "name": "活动点数", "type": "eventPoint"},
    }
    return data


class FakeAtlas:
    def __init__(self, data=None, fail=False):
        self.data = data if data is not None else fixture_data()
        self.calls = []
        self.fail = fail

    def __call__(self, url):
        self.calls.append(url)
        if self.fail:
            raise RuntimeError("network down")
        path = url[len(planner.ATLAS_URL):]
        if path not in self.data:
            raise planner.PlannerError(f"404 {path}")
        return json.loads(json.dumps(self.data[path], ensure_ascii=False))


class BuildPlanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def build(self, **kwargs):
        fetcher = kwargs.pop("fetcher", None) or FakeAtlas()
        return planner.build_plan(self.root, now=NOW, fetcher=fetcher, **kwargs)

    def test_auto_selects_active_event_with_shop_and_computes_plan(self):
        result = self.build()
        self.assertEqual(result["event"]["id"], 90001)
        self.assertEqual(result["event"]["name"], "测试活动 万圣节")
        self.assertTrue(result["event"]["active"])
        self.assertEqual(result["event"]["remaining_days"], 3.0)
        totals = result["totals"]
        self.assertEqual(totals["shop_items_total"], 3)
        self.assertEqual(totals["shop_items_selected"], 3)
        self.assertEqual(totals["currency_count"], 2)
        self.assertEqual(
            [(item["name"], item["needed"]) for item in totals["currencies"]],
            [("活动券A", 350), ("活动券B", 200)],
        )
        self.assertEqual(totals["quest_count"], 2)
        self.assertEqual(totals["material_count"], 2)
        self.assertEqual(totals["estimated_runs"], 100)
        self.assertEqual(totals["estimated_ap"], 4000)
        # 两个货币的最优副本都是 940002，按最大次数合并
        self.assertEqual(len(result["farm_plan"]), 1)
        group = result["farm_plan"][0]
        self.assertEqual(group["quest_id"], 940002)
        self.assertEqual(group["runs"], 100)
        self.assertEqual(group["total_ap"], 4000)
        self.assertEqual({row["item_id"]: row["runs"] for row in group["currencies"]}, {900: 35, 901: 100})
        # 掉落素材按平均 AP 升序
        self.assertEqual([row["name"] for row in result["drops"]], ["英雄之证", "龙之牙"])
        by_name = {row["name"]: row for row in result["drops"]}
        self.assertEqual(by_name["龙之牙"]["best_quest_id"], 940001)
        self.assertEqual(by_name["龙之牙"]["ap_per_item"], 60.0)
        self.assertEqual(by_name["英雄之证"]["ap_per_item"], 40.0)
        self.assertEqual(by_name["英雄之证"]["best_quest_id"], 940002)
        # 活动点数/活动兑换道具不属于素材掉落
        self.assertNotIn("活动点数", [row["name"] for row in result["drops"]])
        # 无限兑换与非活动货币被忽略并提示，CN 掉落回退日服并提示
        warnings = " ".join(result["warnings"])
        self.assertIn("无限兑换", warnings)
        self.assertIn("非活动兑换道具", warnings)
        self.assertIn("日服", warnings)
        self.assertTrue(any("龙之牙" == row["name"] for row in result["drops"]))

    def test_focus_filters_shop_and_raises_on_unknown(self):
        focus = self.build(focus="传承结晶")
        self.assertEqual([entry["name"] for entry in focus["shop"]], ["传承结晶"])
        self.assertEqual(focus["totals"]["shop_items_selected"], 1)
        self.assertEqual(focus["totals"]["shop_items_total"], 3)
        self.assertEqual(focus["totals"]["estimated_runs"], 20)
        self.assertEqual(focus["totals"]["estimated_ap"], 800)
        self.assertTrue(any("目标关键词" in item for item in focus["warnings"]))
        with self.assertRaises(planner.PlannerError) as ctx:
            self.build(focus="完全不存在的素材")
        message = str(ctx.exception)
        self.assertIn("没有匹配", message)
        self.assertTrue("相近条目" in message or "示例条目" in message)

    def test_event_selection_by_id_keyword_and_error(self):
        by_id = self.build(event="90004")
        self.assertEqual(by_id["event"]["id"], 90004)
        self.assertFalse(by_id["event"]["active"])
        by_name = self.build(event="测试活动")
        self.assertEqual(by_name["event"]["id"], 90001)
        with self.assertRaises(planner.PlannerError) as ctx:
            self.build(event="不存在活动名")
        self.assertIn("未找到名称包含", str(ctx.exception))

    def test_explicit_id_not_in_list_still_fetches_detail(self):
        data = fixture_data()
        # 只保留活动列表为空也能通过 ID 取详情
        events = []
        data["/export/CN/basic_event.json"] = events
        result = self.build(event="90001", fetcher=FakeAtlas(data))
        self.assertEqual(result["event"]["id"], 90001)

    def test_no_active_shop_reports_useful_error(self):
        data = fixture_data()
        data["/nice/CN/event/90003"]["shop"] = []
        events = [item for item in data["/export/CN/basic_event.json"] if item["id"] in (90002, 90003)]
        data["/export/CN/basic_event.json"] = events
        with self.assertRaises(planner.PlannerError) as ctx:
            self.build(fetcher=FakeAtlas(data))
        self.assertIn("进行中且带活动兑换商店", str(ctx.exception))

    def test_list_events_active_first_and_excludes_warless(self):
        data = {"/export/CN/basic_event.json": fixture_data()["/export/CN/basic_event.json"]}
        result = planner.list_events(self.root, region="CN", now=NOW, fetcher=FakeAtlas(data))
        ids = [item["id"] for item in result["events"]]
        self.assertEqual(ids, [90003, 90001, 90004])
        self.assertTrue(result["events"][0]["active"])
        self.assertNotIn(90002, ids)


class CacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_second_call_uses_cache_and_refresh_bypasses_it(self):
        first = FakeAtlas()
        planner.build_plan(self.root, region="CN", event="90001", now=NOW, fetcher=first)
        self.assertGreater(len(first.calls), 0)
        second = FakeAtlas()
        planner.build_plan(self.root, region="CN", event="90001", now=NOW, fetcher=second)
        self.assertEqual(second.calls, [])
        third = FakeAtlas()
        planner.build_plan(self.root, region="CN", event="90001", now=NOW, refresh=True, fetcher=third)
        self.assertGreater(len(third.calls), 0)

    def test_stale_cache_fallback_warns_when_network_fails(self):
        planner.build_plan(self.root, region="CN", event="90001", now=NOW, fetcher=FakeAtlas())
        cache_dir = self.root / planner.CACHE_DIR / "CN"
        old = time.time() - 30 * 86400
        for path in cache_dir.rglob("*.json"):
            os.utime(path, (old, old))
        result = planner.build_plan(
            self.root, region="CN", event="90001", now=NOW, fetcher=FakeAtlas(fail=True),
        )
        self.assertEqual(result["event"]["id"], 90001)
        self.assertTrue(any("本地缓存" in item for item in result["warnings"]))

    def test_client_rejects_non_atlas_hosts(self):
        with self.assertRaises(planner.PlannerError):
            planner._http_get_json("http://example.com/export/CN/basic_event.json")


class ReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.result = planner.build_plan(
            self.root, region="CN", now=NOW, fetcher=FakeAtlas(),
        )

    def test_summary_text_contains_plan(self):
        text = planner.summary_text(self.result)
        self.assertIn("测试活动 万圣节", text)
        self.assertIn("活动券A 350", text)
        self.assertIn("B本 高收益", text)
        self.assertIn("预计总 AP", text)
        self.assertIn("4000", text)

    def test_html_escapes_and_renders_sections(self):
        data = json.loads(json.dumps(self.result, ensure_ascii=False))
        data["event"]["name"] = "<script>alert(1)</script>"
        data["shop"][0]["name"] = "<b>商品</b>"
        data["drops"][0]["name"] = "<img src=x>"
        html = planner.render_html(data)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("<b>商品</b>", html)
        self.assertIn("&lt;b&gt;商品&lt;/b&gt;", html)
        self.assertNotIn("<img src=x>", html)
        for marker in ("推荐刷取方案", "活动商店清单", "素材掉落期望", "预计总 AP", "data-search", "搜索商店商品"):
            self.assertIn(marker, html)

    def test_write_report_files(self):
        paths = planner.write_plan_report(self.result, self.root)
        self.assertTrue(paths["html_path"].is_file())
        self.assertTrue(paths["json_path"].is_file())
        saved = json.loads(paths["json_path"].read_text("utf-8"))
        self.assertEqual(saved["event"]["id"], 90001)
        self.assertIn("推荐刷取方案", paths["html_path"].read_text("utf-8"))


class InterfaceAndActionTests(unittest.TestCase):
    def test_interface_registration_and_android_removal(self):
        interface = json.loads((ROOT / "assets/interface.json").read_text("utf-8"))
        options = json.loads((ROOT / "assets/options/活动商店规划.json").read_text("utf-8"))["option"]
        self.assertIn("options/活动商店规划.json", interface["import"])
        self.assertIn("tasks/活动商店规划.json", interface["import"])
        expected = {"活动规划-服务器", "活动规划-活动", "活动规划-目标关键词", "活动规划-刷新策略"}
        self.assertEqual(set(options), expected)
        self.assertEqual(options["活动规划-服务器"]["default_case"], "CN")
        task = json.loads((ROOT / "assets/tasks/活动商店规划.json").read_text("utf-8"))["task"][0]
        self.assertEqual(task["entry"], "活动规划")
        self.assertEqual(set(task["option"]), expected)
        pipeline = json.loads((ROOT / "assets/resource/base/pipeline/活动规划.json").read_text("utf-8"))
        self.assertEqual(pipeline["活动规划"]["action"]["param"]["custom_action"], "event_planner")
        self.assertEqual(set(pipeline["活动规划-配置"]["attach"]), {"region", "event", "focus", "refresh"})
        try:
            from tools.prepare_android import adapt_interface, load_interface
            mobile = adapt_interface(load_interface(ROOT / "assets"), ROOT / "assets")
        except Exception as exc:  # optional deps absent in minimal test env
            self.skipTest(f"prepare_android unavailable: {exc}")
        self.assertNotIn("活动商店规划", [item["name"] for item in mobile.get("task", [])])
        for name in expected:
            self.assertNotIn(name, mobile.get("option", {}))

    def test_android_environment_is_rejected(self):
        with patch.dict("os.environ", {"MAAFGO_PLATFORM": "android"}):
            with self.assertRaises(planner.PlannerError):
                planner.build_plan(ROOT, region="CN")
            with self.assertRaises(planner.PlannerError):
                planner.list_events(ROOT, region="CN")


class ActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from maa.agent.agent_server import AgentServer
        with patch.object(AgentServer, "custom_action", lambda *args, **kwargs: (lambda cls: cls)):
            import event_planner_action as action
        cls.action = action

    def context(self, **attach):
        class Context:
            def get_node_data(self, target):
                self.target = target
                return {"attach": attach}

        return Context()

    def sample_result(self):
        return {
            "event": {"id": 90001, "name": "测试活动", "active": True, "remaining_days": 3.0,
                      "started": "2027-01-01 00:00", "ended": "2027-01-04 00:00"},
            "region": "CN", "focus": [],
            "totals": {"shop_items_selected": 3, "shop_items_total": 3, "currencies": [], "estimated_ap": 0},
            "farm_plan": [], "drops": [], "warnings": [],
        }

    def test_success_builds_plan_writes_report_and_opens(self):
        paths = {"html_path": ROOT / "config" / "Reports" / "event_planner" / "report.html"}
        with patch.object(self.action.event_planner, "build_plan", return_value=self.sample_result()) as build, \
                patch.object(self.action.event_planner, "write_plan_report", return_value=paths) as write, \
                patch.object(self.action.webbrowser, "open", return_value=True) as opened:
            result = self.action.EventPlannerAction().run(
                self.context(region="JP", event="80646", focus="传承结晶", refresh=True), None,
            )
        self.assertTrue(result.success)
        build.assert_called_once()
        kwargs = build.call_args.kwargs
        self.assertEqual(kwargs["region"], "JP")
        self.assertEqual(kwargs["event"], "80646")
        self.assertEqual(kwargs["focus"], "传承结晶")
        self.assertTrue(kwargs["refresh"])
        write.assert_called_once()
        opened.assert_called_once()

    def test_failure_is_reported_without_opening_browser(self):
        with patch.object(self.action.event_planner, "build_plan",
                          side_effect=planner.PlannerError("没有找到活动")), \
                patch.object(self.action.webbrowser, "open") as opened:
            result = self.action.EventPlannerAction().run(self.context(event="bad"), None)
        self.assertFalse(result.success)
        opened.assert_not_called()

    def test_android_platform_is_rejected(self):
        with patch.dict("os.environ", {"MAAFGO_PLATFORM": "android"}):
            result = self.action.EventPlannerAction().run(self.context(event="90001"), None)
        self.assertFalse(result.success)


if __name__ == "__main__":
    unittest.main()
