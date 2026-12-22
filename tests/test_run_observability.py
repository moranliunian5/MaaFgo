"""运行观测：配置、通知、历史与失败取证；不连接设备、不依赖 maafw。"""
import base64
from datetime import datetime
from pathlib import Path
import json
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent" / "custom")]
import run_observer as observer


def encrypted_input(project, option, field, value):
    material = f"MXU-INPUT-{project}-{option}-{field}".encode("utf-8")
    data = value.encode("utf-8")
    encoded = base64.b64encode(
        bytes(byte ^ material[i % len(material)] for i, byte in enumerate(data))
    ).decode("ascii")
    return {"type": "input", "values": {field: ""}, "encryptedValues": {field: encoded}}


class ObserverConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_missing_config_is_disabled_and_private(self):
        config = observer.load_config(self.root)
        self.assertFalse(config.enabled)
        self.assertEqual(config.webhook_url, "")
        self.assertFalse(config.notify_success)

    def test_local_config_overrides_mxu(self):
        folder = self.root / "config"
        folder.mkdir()
        (folder / "run_observability.json").write_text(json.dumps({
            "enabled": True,
            "webhook_url": "https://example.invalid/hook?key=secret",
            "events": "all",
            "max_evidence": 3,
        }), "utf-8")
        config = observer.load_config(self.root)
        self.assertTrue(config.enabled)
        self.assertEqual(config.webhook_url, "https://example.invalid/hook?key=secret")
        self.assertTrue(config.notify_success)
        self.assertEqual(config.max_evidence, 3)
        self.assertNotIn("secret", repr(config))

    def test_mxu_global_options_read_encrypted_webhook(self):
        (self.root / "interface.json").write_text(json.dumps({"name": "MaaFgo"}), "utf-8")
        folder = self.root / "config"
        folder.mkdir()
        url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=webhook-secret"
        payload = {
            "globalOptionValues": {
                observer.OPTION_ENABLED: {"type": "switch", "value": True},
                observer.OPTION_WEBHOOK: encrypted_input(
                    "MaaFgo", observer.OPTION_WEBHOOK, "url", url
                ),
                observer.OPTION_EVENTS: {"type": "select", "caseName": "all"},
            }
        }
        (folder / "mxu-MaaFgo.json").write_text(json.dumps(payload), "utf-8")
        config = observer.load_config(self.root)
        self.assertTrue(config.enabled)
        self.assertEqual(config.webhook_url, url)
        self.assertTrue(config.notify_success)

    def test_mxu_source_checkout_layout_and_plain_input(self):
        assets = self.root / "assets"
        assets.mkdir()
        (assets / "interface.json").write_text(json.dumps({"name": "Maa.Fgo"}), "utf-8")
        folder = self.root / "config"
        folder.mkdir()
        payload = {"globalOptionValues": {
            observer.OPTION_ENABLED: {"type": "switch", "value": False},
            observer.OPTION_WEBHOOK: {"type": "input", "values": {"url": "https://example.invalid/x"}},
            observer.OPTION_EVENTS: {"type": "select", "caseName": "failures"},
        }}
        (folder / "mxu-Maa_Fgo.json").write_text(json.dumps(payload), "utf-8")
        config = observer.load_config(self.root)
        self.assertFalse(config.enabled)
        self.assertEqual(config.webhook_url, "https://example.invalid/x")
        self.assertFalse(config.notify_success)


class FakeResponse:
    def __init__(self, status=200, body=b""):
        self.status = status
        self.body = body

    def read(self, _limit=-1):
        return self.body

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class NotificationTests(unittest.TestCase):
    def test_provider_payloads(self):
        structured = {"event": "task.failed", "task": "日常战斗"}
        wecom = observer.build_webhook_payload(
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x", "标题", "正文", structured
        )
        self.assertEqual(wecom["msgtype"], "markdown")
        self.assertIn("正文", wecom["markdown"]["content"])
        ding = observer.build_webhook_payload(
            "https://oapi.dingtalk.com/robot/send?access_token=x", "标题", "正文", structured
        )
        self.assertEqual(ding["msgtype"], "markdown")
        self.assertEqual(ding["markdown"]["title"], "标题")
        feishu = observer.build_webhook_payload(
            "https://open.feishu.cn/open-apis/bot/v2/hook/x", "标题", "正文", structured
        )
        self.assertEqual(feishu["msg_type"], "text")
        generic = observer.build_webhook_payload("https://example.invalid/hook", "标题", "正文", structured)
        self.assertEqual(generic["source"], "MaaFgo")
        self.assertEqual(generic["task"], "日常战斗")

    def test_task_notification_contains_reason_and_evidence(self):
        record = {
            "status": "failed", "name": "日常战斗", "duration_s": 12.34,
            "battles": 2, "reason": "stuck_unknown_scene", "evidence": "debug/evidence/x",
            "ts": "2026-12-22T21:00:00+08:00",
        }
        title, text, payload = observer.build_task_notification(
            "https://example.invalid/hook", record,
        )
        self.assertIn("任务失败", title)
        self.assertIn("stuck_unknown_scene", text)
        self.assertIn("debug/evidence/x", text)
        self.assertEqual(payload["event"], "task.failed")
        self.assertEqual(payload["battles"], 2)

    def test_send_webhook_validates_status_and_provider_error(self):
        ok, error = observer.send_webhook("ftp://example.invalid/x", {})
        self.assertFalse(ok)
        self.assertIn("地址", error)
        ok, error = observer.send_webhook(
            "https://example.invalid/x", {},
            urlopen_fn=lambda *_a, **_k: FakeResponse(500, b"err"),
        )
        self.assertFalse(ok)
        self.assertIn("HTTP 500", error)
        ok, error = observer.send_webhook(
            "https://qyapi.weixin.qq.com/x", {},
            urlopen_fn=lambda *_a, **_k: FakeResponse(200, b'{"errcode":93000,"errmsg":"bad"}'),
        )
        self.assertFalse(ok)
        self.assertIn("93000", error)
        ok, error = observer.send_webhook(
            "https://example.invalid/x", {},
            urlopen_fn=lambda *_a, **_k: FakeResponse(200, b'{"ok":true}'),
        )
        self.assertTrue(ok)
        self.assertEqual(error, "")


class HistoryAndObserverTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        folder = self.root / "config"
        folder.mkdir()
        (folder / "run_observability.json").write_text(json.dumps({
            "enabled": True,
            "webhook_url": "https://example.invalid/hook",
            "events": "all",
        }), "utf-8")
        self.sent = []

    def observer(self, *, clock=None, config=True):
        sent = self.sent
        return observer.RunObserver(
            self.root, send=lambda url, payload: (sent.append((url, payload)) or (True, "")),
            async_send=False, clock=clock,
        )

    def test_lifecycle_history_summary_and_notification(self):
        timeline = iter([1_700_000_000.0, 1_700_000_001.0, 1_700_000_012.5])
        obs = self.observer(clock=lambda: next(timeline))
        obs.task_started(7, "owner-a", "日常战斗", "日常战斗")
        obs.record_battle(7, NS(ok=False, reason="stuck_unknown_scene", turns=2), evidence="debug/evidence/a")
        obs.task_finished(7, "failed", "")
        records = observer.read_history(self.root)
        self.assertEqual([r["type"] for r in records], ["battle", "task"])
        self.assertEqual(records[1]["status"], "failed")
        self.assertEqual(records[1]["reason"], "stuck_unknown_scene")
        self.assertEqual(records[1]["battles"], 1)
        self.assertEqual(records[1]["duration_s"], 12.5)
        self.assertEqual(records[1]["evidence"], "debug/evidence/a")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][1]["event"], "task.failed")
        summary = observer.summarize_history(records)
        self.assertEqual(summary["tasks"], 1)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["top_reasons"], [("stuck_unknown_scene", 1)])
        self.assertEqual(summary["battles"], 1)

    def test_battle_without_active_task_is_ignored(self):
        obs = self.observer()
        obs.record_battle(99, NS(ok=True, reason="victory", turns=3))
        self.assertEqual(observer.read_history(self.root), [])
        self.assertEqual(self.sent, [])

    def test_success_only_notifies_when_configured_all(self):
        config = self.observer()
        config.task_started(1, "owner", "种树", "种树")
        config.task_finished(1, "succeeded")
        self.assertEqual(len(self.sent), 1)
        # Switch local config to failures-only.
        (self.root / "config" / "run_observability.json").write_text(json.dumps({
            "enabled": True, "webhook_url": "https://example.invalid/hook", "events": "failures",
        }), "utf-8")
        config.task_started(2, "owner", "种树", "种树")
        config.task_finished(2, "succeeded")
        self.assertEqual(len(self.sent), 1)

    def test_stop_owner_records_stopped_and_notifies(self):
        obs = self.observer()
        obs.task_started(3, "owner-a", "任务A", "entry-a")
        obs.task_started(4, "owner-b", "任务B", "entry-b")
        obs.stop_owner("owner-a")
        records = observer.read_history(self.root)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], "stopped")
        self.assertEqual(records[0]["task_id"], 3)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][1]["event"], "task.stopped")


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "config").mkdir()
        (self.root / "config" / "run_observability.json").write_text(
            json.dumps({"enabled": False, "max_evidence": 2}), "utf-8"
        )

    def fake_context(self, image="image"):
        class Response:
            def wait(self):
                return self

            def get(self):
                return image

        context = NS(
            tasker=NS(controller=NS(post_screencap=lambda: Response())),
            get_node_data=lambda _name: {"attach": {
                "api_key": "top-secret", "token": "abc", "normal": "keep",
                "nested": {"password": "hidden", "note": "x" * 3000},
            }},
            get_task_job=lambda: NS(job_id=42),
        )
        return context

    def test_evidence_redacts_sensitive_fields_and_writes_files(self):
        result = NS(ok=False, reason="stuck_unknown_scene", turns=4)
        profile = NS(id="farm-safe-v1", max_turns=40)
        with patch.object(observer, "_write_screenshot", side_effect=lambda _img, path: (path.write_bytes(b"png") or True)):
            directory = observer.save_failure_evidence(
                self.root, self.fake_context(), result, node_name="原生自动战斗入口",
                param={"chaldea_import_source": "x", "api_key": "leak", "card": 1},
                profile=profile, plan=None, now=1_700_000_000.0,
            )
        self.assertIsNotNone(directory)
        files = {p.name for p in directory.iterdir()}
        self.assertTrue({"summary.json", "node.json", "screen.png", "report.html", "README.txt"} <= files)
        summary_text = (directory / "summary.json").read_text("utf-8")
        self.assertNotIn("leak", summary_text)
        self.assertNotIn("top-secret", summary_text)
        node = json.loads((directory / "node.json").read_text("utf-8"))
        self.assertEqual(node["attach"]["api_key"], "[REDACTED]")
        self.assertEqual(node["attach"]["token"], "[REDACTED]")
        self.assertEqual(node["attach"]["normal"], "keep")
        self.assertEqual(node["attach"]["nested"]["password"], "[REDACTED]")
        self.assertIn("stuck_unknown_scene", summary_text)
        self.assertIn("stuck_unknown_scene", (directory / "README.txt").read_text("utf-8"))

    def test_evidence_prunes_old_dirs_and_log_tail_redacts(self):
        log = self.root / "debug" / f"recognition-{observer.os.getpid()}.log"
        log.parent.mkdir()
        log.write_text("api_key=secret-value\nnormal tail\n", "utf-8")
        result = NS(ok=False, reason="bad state", turns=1)
        with patch.object(observer, "_write_screenshot", return_value=False):
            for index in range(3):
                observer.save_failure_evidence(
                    self.root, self.fake_context(image=None), result, now=1_700_000_000.0 + index,
                )
        dirs = [p for p in (self.root / "debug" / "evidence").iterdir() if p.is_dir()]
        self.assertEqual(len(dirs), 2)
        tails = [p / "log_tail.txt" for p in dirs if (p / "log_tail.txt").is_file()]
        self.assertTrue(tails)
        text = tails[0].read_text("utf-8")
        self.assertNotIn("secret-value", text)
        self.assertIn("[REDACTED]", text)

    def test_evidence_handles_capture_error(self):
        class Broken:
            def post_screencap(self):
                raise RuntimeError("capture failed")

        context = NS(tasker=NS(controller=Broken()), get_task_job=lambda: NS(job_id=1),
                     get_node_data=lambda _n: {})
        directory = observer.save_failure_evidence(
            self.root, context, NS(ok=False, reason="capture error", turns=0), now=1_700_000_100.0,
        )
        summary = json.loads((directory / "summary.json").read_text("utf-8"))
        self.assertFalse(summary["screenshot"])
        self.assertIn("capture failed", summary["screenshot_error"])


class InterfaceTests(unittest.TestCase):
    def test_options_interface_and_android_adaptation(self):
        interface = json.loads((ROOT / "assets/interface.json").read_text("utf-8"))
        options = json.loads((ROOT / "assets/options/运行通知.json").read_text("utf-8"))["option"]
        self.assertIn("options/运行通知.json", interface["import"])
        self.assertIn("tasks/运行报告.json", interface["import"])
        for name in (observer.OPTION_ENABLED, observer.OPTION_WEBHOOK, observer.OPTION_EVENTS):
            self.assertIn(name, interface["global_option"])
        group, = [g for g in interface["setting"] if g["name"] == "运行通知"]
        self.assertEqual(set(group["option"]), set(options))
        self.assertEqual(options[observer.OPTION_ENABLED]["default_case"], "No")
        self.assertEqual(options[observer.OPTION_EVENTS]["default_case"], "failures")
        self.assertTrue(options[observer.OPTION_WEBHOOK]["inputs"][0]["password"])
        task = json.loads((ROOT / "assets/tasks/运行报告.json").read_text("utf-8"))["task"][0]
        self.assertEqual(task["entry"], "运行报告")
        pipeline = json.loads((ROOT / "assets/resource/base/pipeline/运行报告.json").read_text("utf-8"))
        self.assertEqual(pipeline["运行报告"]["action"]["param"]["custom_action"], "open_run_report")
        try:
            from tools.prepare_android import adapt_interface, load_interface
            mobile = adapt_interface(load_interface(ROOT / "assets"), ROOT / "assets")
        except Exception as exc:  # optional deps absent in minimal test env
            self.skipTest(f"prepare_android unavailable: {exc}")
        self.assertNotIn("运行通知", [g["name"] for g in mobile.get("setting", [])])
        self.assertNotIn("运行报告", [t["name"] for t in mobile.get("task", [])])
        for name in options:
            self.assertNotIn(name, mobile.get("global_option", []))
            self.assertNotIn(name, mobile.get("option", {}))


class PcOnlyTests(unittest.TestCase):
    def test_android_environment_disables_all_observability_outputs(self):
        from unittest.mock import patch
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "config").mkdir()
        (root / "config" / "run_observability.json").write_text(json.dumps({
            "enabled": True, "webhook_url": "https://example.invalid/hook", "events": "all",
        }), "utf-8")
        sent = []
        with patch.dict("os.environ", {"MAAFGO_PLATFORM": "android"}):
            self.assertFalse(observer.is_pc())
            self.assertFalse(observer.load_config(root).enabled)
            obs = observer.RunObserver(
                root, send=lambda url, payload: (sent.append(payload) or (True, "")),
                async_send=False,
            )
            obs.task_started(1, "owner", "任务", "entry")
            obs.record_battle(1, NS(ok=False, reason="stuck", turns=1))
            obs.task_finished(1, "failed")
            self.assertEqual(observer.read_history(root), [])
            self.assertEqual(sent, [])
            context = NS(tasker=NS(controller=NS()), get_task_job=lambda: NS(job_id=1))
            self.assertIsNone(observer.save_failure_evidence(
                root, context, NS(ok=False, reason="stuck", turns=1), now=1_700_000_000.0,
            ))
            self.assertFalse((root / "debug" / "evidence").exists())


class ReportHtmlTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_empty_history_renders_helpful_page(self):
        path = observer.write_report_html(self.root)
        self.assertTrue(path.is_file())
        text = path.read_text("utf-8")
        self.assertIn("MaaFgo 运行报告", text)
        self.assertIn("暂无运行记录", text)

    def test_report_escapes_text_links_evidence_and_shows_stats(self):
        evidence = self.root / "debug" / "evidence" / "auto-battle-x"
        evidence.mkdir(parents=True)
        (evidence / "report.html").write_text("<html>evidence</html>", "utf-8")
        records = [
            {"type": "battle", "ts": "2026-12-22T21:00:00+08:00", "task_id": 1,
             "ok": False, "reason": "stuck", "turns": 4},
            {"type": "task", "ts": "2026-12-22T21:00:01+08:00", "task_id": 1,
             "name": "<script>alert(1)</script>", "status": "failed", "duration_s": 12.3,
             "battles": 1, "reason": "stuck <b>bad</b>", "evidence": str(evidence)},
            {"type": "task", "ts": "2026-12-22T21:05:00+08:00", "task_id": 2,
             "name": "种树", "status": "succeeded", "duration_s": 3.0, "battles": 0},
        ]
        path = observer.write_report_html(self.root, records=records)
        text = path.read_text("utf-8")
        self.assertNotIn("<script>alert(1)</script>", text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", text)
        self.assertIn("stuck &lt;b&gt;bad&lt;/b&gt;", text)
        self.assertIn("50.0%", text)  # 1 succeeded / 1 failed
        self.assertIn("查看现场", text)
        self.assertIn(evidence.joinpath("report.html").resolve().as_uri(), text)
        self.assertIn("12.3 秒", text)


class ReportCliTests(unittest.TestCase):
    def test_filter_records_days_and_task(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import run_report
        now = datetime.now().astimezone()
        records = [
            {"type": "task", "ts": now.isoformat(timespec="seconds"), "name": "日常战斗", "status": "failed"},
            {"type": "task", "ts": (now.replace(year=now.year - 1)).isoformat(timespec="seconds"),
             "name": "种树", "status": "succeeded"},
        ]
        filtered = run_report.filter_records(records, days=7, task="")
        self.assertEqual([r["name"] for r in filtered], ["日常战斗"])
        filtered = run_report.filter_records(records, days=0, task="种树")
        self.assertEqual([r["name"] for r in filtered], ["种树"])


class TaskerSinkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "config").mkdir()
        (self.root / "config" / "run_observability.json").write_text(json.dumps({
            "enabled": True, "webhook_url": "https://example.invalid/hook", "events": "all",
        }), "utf-8")
        self.sent = []

    def test_sink_forwards_task_lifecycle_and_battle_result(self):
        try:
            from types import SimpleNamespace as NS_local
            from maa.event_sink import NotificationType
            import run_observability
        except Exception as exc:
            self.skipTest(f"maafw unavailable: {exc}")
        lifecycle = run_observability.RunObserverLifecycle(self.root)
        lifecycle.observer = observer.RunObserver(
            self.root,
            send=lambda url, payload: (self.sent.append(payload) or (True, "")),
            async_send=False,
        )
        lifecycle.on_tasker_task(None, NotificationType.Starting, NS_local(
            task_id=55, uuid="owner", entry="日常战斗", name="日常战斗"))
        lifecycle.observer.record_battle(
            55, NS_local(ok=False, reason="stuck_unknown_scene", turns=2),
            profile=NS_local(id="farm-safe-v1"), plan=None,
        )
        lifecycle.on_tasker_task(None, NotificationType.Failed, NS_local(
            task_id=55, uuid="owner", entry="日常战斗", name="日常战斗"))
        records = observer.read_history(self.root)
        self.assertEqual([r["type"] for r in records], ["battle", "task"])
        self.assertEqual(records[1]["status"], "failed")
        self.assertEqual(records[1]["reason"], "stuck_unknown_scene")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["event"], "task.failed")

    def test_stop_notification_and_shared_record_helper(self):
        try:
            from types import SimpleNamespace as NS_local
            from maa.event_sink import NotificationType
            import run_observability
        except Exception as exc:
            self.skipTest(f"maafw unavailable: {exc}")
        previous = run_observability.OBSERVER
        fake = observer.RunObserver(
            self.root,
            send=lambda url, payload: (self.sent.append(payload) or (True, "")),
            async_send=False,
        )
        run_observability.OBSERVER = fake
        self.addCleanup(setattr, run_observability, "OBSERVER", previous)
        fake.task_started(77, "owner", "任务", "entry")
        context = NS(get_task_job=lambda: NS(job_id=77))
        run_observability.record_battle_result(
            context, NS(ok=True, reason="victory", turns=3),
            profile=NS(id="farm-safe-v1"), plan=None,
        )
        lifecycle = run_observability.RunObserverLifecycle(self.root)
        lifecycle.observer = fake
        lifecycle.on_tasker_task(None, NotificationType.Starting, NS_local(
            entry="MaaTaskerPostStop", uuid="owner"))
        records = observer.read_history(self.root)
        self.assertEqual(records[-1]["status"], "stopped")
        self.assertEqual(records[0]["type"], "battle")
        self.assertEqual(self.sent[-1]["event"], "task.stopped")


if __name__ == "__main__":
    unittest.main()
