"""周常任务规划：求解、过期提示、联网更新、报告与 PC-only 接线。"""
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from mission_solver import data_loader, planner, updater  # noqa: E402


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
        self.request = None
        self.timeout = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class PlannerTests(unittest.TestCase):
    def test_historical_week_solves_and_sums_match(self):
        result = planner.build_plan("CN", 0, data_update="off", target_date=date(2026, 4, 22))
        self.assertTrue(result["ok"], result.get("message"))
        self.assertEqual(result["data_source"], "local")
        self.assertGreater(result["quest_count"], 0)
        self.assertEqual(sum(row["ap"] for row in result["rows"]), result["total_ap"])
        self.assertEqual(sum(row["runs"] for row in result["rows"]), result["total_runs"])
        self.assertTrue(result["missions"])
        self.assertTrue(all("\n" not in item["description"] for item in result["missions"]))
        for row in result["rows"]:
            self.assertEqual(row["ap"], row["consume"] * row["runs"])
            self.assertTrue(row["contributions"])
        text = planner.summary_text(result)
        self.assertIn("合计 AP", text)
        self.assertIn(result["rows"][0]["name"], text)

    def test_stale_data_reports_until_date_without_network(self):
        def fail(*_args, **_kwargs):
            raise AssertionError("offline mode must not use network")

        result = planner.build_plan(
            "CN", 0, data_update="off", target_date=date(2026, 12, 22), opener=fail,
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "data_stale")
        self.assertEqual(result["data_until"], "2026-04-26")
        self.assertIn("截至 2026-04-26", result["message"])
        self.assertIn("tools/update_quest_data.py", result["message"])

    def test_auto_refresh_uses_fresh_schedule_when_local_stale(self):
        schedule = data_loader.load_master_missions_schedule("CN")
        entry = next(e for e in schedule if e.get("id") == 100457)
        fresh = [dict(entry, startedAt="2026-12-21", endedAt="2026-12-27")]
        with patch.object(planner, "refresh_missions", return_value={
            "schedule": fresh, "saved": "", "save_error": "",
        }) as refresh:
            result = planner.build_plan("CN", 0, data_update="auto", target_date=date(2026, 12, 22))
        refresh.assert_called_once()
        self.assertTrue(result["ok"], result.get("message"))
        self.assertEqual(result["data_source"], "refreshed")
        self.assertEqual(result["data_until"], "2026-12-27")

    def test_auto_refresh_failure_is_actionable_and_force_falls_back(self):
        schedule = data_loader.load_master_missions_schedule("CN")
        entry = next(e for e in schedule if e.get("id") == 100457)
        with patch.object(planner, "refresh_missions", side_effect=TimeoutError("timed out")):
            failed = planner.build_plan("CN", 0, data_update="auto", target_date=date(2026, 12, 22))
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["code"], "data_stale")
        self.assertIn("联网更新失败", failed["message"])
        self.assertIn("timed out", failed["message"])
        with patch.object(planner, "refresh_missions", side_effect=TimeoutError("timed out")):
            fallback = planner.build_plan("CN", 0, data_update="force", target_date=date(2026, 4, 22))
        self.assertTrue(fallback["ok"], fallback.get("message"))
        self.assertEqual(fallback["data_source"], "local")
        self.assertTrue(any("强制联网更新失败" in item for item in fallback["warnings"]))

    def test_invalid_inputs_and_no_plan_errors(self):
        self.assertEqual(planner.build_plan("TW")["code"], "invalid_region")
        self.assertEqual(planner.build_plan("CN", -1)["code"], "invalid_progress")
        self.assertEqual(planner.build_plan("CN", 99999)["code"], "invalid_progress")
        with patch.object(planner, "solve") as solve:
            solve.return_value = type("R", (), {"plan": {}, "details": {}, "total_ap": 0, "total_runs": 0})()
            result = planner.build_plan("CN", 0, data_update="off", target_date=date(2026, 4, 22))
        self.assertEqual(result["code"], "no_plan")

    def test_html_report_escapes_and_handles_error(self):
        result = planner.build_plan("CN", 0, data_update="off", target_date=date(2026, 4, 22))
        result = json.loads(json.dumps(result, ensure_ascii=False))
        result["missions"][0]["description"] = "<script>alert(1)</script>"
        result["rows"][0]["name"] = "<b>关卡</b>"
        html = planner.render_plan_html(result)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("<b>关卡</b>", html)
        self.assertIn("&lt;b&gt;关卡&lt;/b&gt;", html)
        self.assertIn("总 AP", html)

        error = {"ok": False, "code": "data_stale", "region": "CN", "generated_at": "now",
                 "message": "<script>bad</script>", "data_until": "2026-04-26"}
        error_html = planner.render_plan_html(error)
        self.assertIn("&lt;script&gt;bad&lt;/script&gt;", error_html)
        self.assertIn("2026-04-26", error_html)
        self.assertIn("数据更新", error_html)

    def test_artifacts_write_json_and_html(self):
        result = planner.build_plan("CN", 0, data_update="off", target_date=date(2026, 4, 22))
        with tempfile.TemporaryDirectory() as temp:
            json_path, html_path = planner.write_plan_artifacts(result, temp)
            self.assertTrue(json_path.is_file())
            self.assertTrue(html_path.is_file())
            self.assertEqual(json.loads(json_path.read_text("utf-8"))["total_ap"], result["total_ap"])
            self.assertIn("周常任务规划", html_path.read_text("utf-8"))


class UpdaterTests(unittest.TestCase):
    def raw_payload(self):
        start = int(datetime(2026, 12, 21, tzinfo=timezone.utc).timestamp())
        end = int(datetime(2026, 12, 28, tzinfo=timezone.utc).timestamp())
        return [{
            "id": 100999, "startedAt": start, "endedAt": end,
            "missions": [{
                "name": "测试任务",
                "conds": [{
                    "missionProgressType": "clear",
                    "condType": "missionConditionDetail",
                    "conditionMessage": "通关『测试』3次",
                    "targetNum": 3,
                    "details": [{"missionCondType": 9, "targetIds": [93000001]}],
                }],
            }],
        }, {
            "id": 100998, "startedAt": start, "endedAt": end,
            "missions": [{
                "name": "AND特性",
                "conds": [{
                    "missionProgressType": "clear",
                    "condType": "missionConditionDetail",
                    "conditionMessage": "击败持有A且B的敌人",
                    "targetNum": 5,
                    "details": [{"missionCondType": 13, "targetIds": [100, 200]}],
                }],
            }],
        }]

    def test_convert_schedule_and_fetch(self):
        schedule = updater.convert_schedule(self.raw_payload())
        self.assertEqual(sorted(e["id"] for e in schedule), [100998, 100999])
        by_id = {e["id"]: e for e in schedule}
        self.assertEqual(by_id[100999]["startedAt"], "2026-12-21")
        self.assertEqual(by_id[100999]["endedAt"], "2026-12-28")
        mission = by_id[100999]["missions"][0]
        self.assertEqual((mission["description"], mission["count"], mission["condAnd"]),
                         ("通关『测试』3次", 3, False))
        self.assertEqual(mission["conds"], [{"type": "quest", "targetIds": [93000001], "useAnd": False}])
        self.assertEqual(by_id[100998]["missions"][0]["conds"][0]["useAnd"], True)

        calls = []
        responses = []

        def opener(request, timeout):
            calls.append((request.full_url, timeout))
            response = FakeResponse(self.raw_payload())
            responses.append(response)
            return response

        fetched = updater.fetch_schedule("CN", timeout=12, opener=opener)
        self.assertEqual(len(fetched), 2)
        self.assertTrue(calls[0][0].endswith("/export/CN/nice_master_mission.json"))
        self.assertEqual(calls[0][1], 12)

    def test_refresh_saves_atomically_to_configured_dir(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(updater, "RESOURCE_DIR", temp):
                info = updater.refresh_missions("CN", opener=lambda _req, timeout: FakeResponse(self.raw_payload()))
                saved = Path(info["saved"])
                self.assertTrue(saved.is_file())
                self.assertEqual(saved.name, "master_missions_CN.json")
                self.assertEqual(info["save_error"], "")
                data = json.loads(saved.read_text("utf-8"))
                self.assertEqual(sorted(e["id"] for e in data), [100998, 100999])
                self.assertEqual(list(Path(temp).glob(".master_missions_*")), [])

    def test_convert_rejects_non_list_and_accepts_empty_list(self):
        with self.assertRaises(ValueError):
            updater.convert_schedule({"bad": []})
        self.assertEqual(updater.convert_schedule([]), [])


class WeeklyWiringTests(unittest.TestCase):
    def test_interface_task_options_pipeline_and_android_removal(self):
        interface = json.loads((ROOT / "assets/interface.json").read_text("utf-8"))
        options = json.loads((ROOT / "assets/options/周常规划.json").read_text("utf-8"))["option"]
        task = json.loads((ROOT / "assets/tasks/周常规划.json").read_text("utf-8"))["task"][0]
        pipeline = json.loads((ROOT / "assets/resource/base/pipeline/周常规划.json").read_text("utf-8"))
        self.assertIn("options/周常规划.json", interface["import"])
        self.assertIn("tasks/周常规划.json", interface["import"])
        self.assertEqual(task["entry"], "周常规划")
        self.assertEqual(set(task["option"]), set(options))
        self.assertEqual(pipeline["周常规划"]["action"]["param"]["custom_action"], "weekly_plan")
        self.assertEqual(pipeline["周常规划-配置"]["attach"],
                         {"region": "CN", "progress": 0, "data_update": "auto"})
        self.assertEqual(options["周常规划-数据更新"]["default_case"], "auto")
        self.assertEqual(options["周常规划-服务器"]["default_case"], "CN")
        try:
            from tools.prepare_android import adapt_interface, load_interface
            mobile = adapt_interface(load_interface(ROOT / "assets"), ROOT / "assets")
        except Exception as exc:
            self.skipTest(f"prepare_android unavailable: {exc}")
        self.assertNotIn("周常任务规划", [t["name"] for t in mobile.get("task", [])])
        for name in options:
            self.assertNotIn(name, mobile.get("option", {}))


if __name__ == "__main__":
    unittest.main()
