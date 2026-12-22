"""PC 端配置备份与恢复：打包范围、校验、恢复与接口接线。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent" / "custom"))
import config_backup as cb  # noqa: E402


def write(root: Path, relative: str, content: str):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class ConfigBackupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        write(self.root, "config/Battle/a.json", '{"a": 1}')
        write(self.root, "config/Battle/sub/b.json", '{"b": 2}')
        write(self.root, "config/BattleEditor/library.json", '{"version": 1, "files": {}}')
        write(self.root, "config/BattleEditor/drafts/d1.json", '{"id": "d1"}')
        write(self.root, "config/BattleEditor/service.log", "log")
        write(self.root, "config/BattleEditor/backups/old.json", "old")
        write(self.root, "config/BattleEditor/ai-team/cache.json", "cache")
        write(self.root, "config/Inventory/player_servants.json", "[]")
        write(self.root, "config/Inventory/capture_backups/old.json", "old")
        write(self.root, "config/run_observability.json", '{"webhook_url": "secret"}')
        write(self.root, "config/mxu-MaaFgo.json", '{"api_key": "secret"}')
        write(self.root, "config/Reports/runs.jsonl", "{}")

    def test_backup_scope_excludes_logs_cache_secrets_and_old_backups(self):
        result = cb.create_backup(self.root, now=1_700_000_000)
        self.assertTrue(Path(result["path"]).is_file())
        self.assertTrue(result["name"].startswith("MaaFgo-backup-"))
        self.assertTrue(result["name"].endswith(".zip"))
        manifest = json.loads(zipfile.ZipFile(result["path"]).read(cb.MANIFEST_NAME).decode("utf-8"))
        paths = sorted(item["path"] for item in manifest["files"])
        self.assertEqual(paths, [
            "config/Battle/a.json",
            "config/Battle/sub/b.json",
            "config/BattleEditor/drafts/d1.json",
            "config/BattleEditor/library.json",
            "config/Inventory/player_servants.json",
        ])
        with zipfile.ZipFile(result["path"]) as archive:
            names = set(archive.namelist())
        self.assertEqual(names, {cb.MANIFEST_NAME, *paths})
        text = json.dumps(manifest)
        self.assertNotIn("secret", text)
        self.assertNotIn("service.log", text)
        self.assertNotIn("capture_backups", text)

    def test_unique_names_list_and_latest_backup_ignores_pre_restore(self):
        first = cb.create_backup(self.root, now=1_700_000_000)
        second = cb.create_backup(self.root, now=1_700_000_000)
        self.assertNotEqual(first["path"], second["path"])
        self.assertTrue(second["name"].endswith("-2.zip"))
        self.assertEqual(cb.latest_backup(self.root).name, second["name"])
        listing = cb.list_backups(self.root)
        self.assertEqual({item["name"] for item in listing}, {first["name"], second["name"]})

        write(self.root, "config/Battle/a.json", '{"a": 999}')
        restored = cb.restore_backup(self.root, now=1_700_000_100)
        self.assertTrue(Path(restored["pre_backup"]).is_file())
        self.assertTrue(Path(restored["pre_backup"]).name.startswith(cb.PRE_RESTORE_PREFIX))
        # 恢复前自动备份不应被当作下一次“恢复最近一次备份”的来源。
        self.assertEqual(cb.latest_backup(self.root).name, second["name"])

    def test_restore_overwrites_backup_files_but_keeps_newer_extra_files(self):
        backup = cb.create_backup(self.root, now=1_700_000_000)
        write(self.root, "config/Battle/a.json", '{"a": 999}')
        (self.root / "config/Battle/sub/b.json").unlink()
        write(self.root, "config/Battle/new.json", '{"new": true}')
        result = cb.restore_backup(self.root, backup["path"], now=1_700_000_100)
        self.assertEqual(result["restored"], 5)
        self.assertEqual((self.root / "config/Battle/a.json").read_text("utf-8"), '{"a": 1}')
        self.assertEqual((self.root / "config/Battle/sub/b.json").read_text("utf-8"), '{"b": 2}')
        # 备份后新增的文件保留，不做破坏性清空。
        self.assertTrue((self.root / "config/Battle/new.json").is_file())
        self.assertTrue(Path(result["pre_backup"]).is_file())
        self.assertEqual(list((self.root / "config").glob(".restore-*")), [])

    def test_validation_rejects_traversal_tampering_and_extra_entries(self):
        self.assertFalse(cb.is_allowed_relative("../config/Battle/a.json"))
        self.assertFalse(cb.is_allowed_relative("config/Battle/../run_observability.json"))
        self.assertFalse(cb.is_allowed_relative("config/Battle/a.log"))
        self.assertFalse(cb.is_allowed_relative("config/BattleEditor/backups/x.json"))
        self.assertFalse(cb.is_allowed_relative("config/mxu-MaaFgo.json"))
        self.assertTrue(cb.is_allowed_relative("config/Battle/a.json"))

        def make_zip(name, manifest, entries):
            path = self.root / name
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(cb.MANIFEST_NAME, json.dumps(manifest))
                for arcname, data in entries.items():
                    archive.writestr(arcname, data)
            return path

        good_entry = {"path": "config/Battle/a.json", "size": 8, "sha256": cb._sha256(b'{"a": 1}')}
        manifest = {"schema": 1, "files": [good_entry]}
        bad_path = make_zip("bad-path.zip", {"schema": 1, "files": [dict(good_entry, path="../evil.json")]},
                            {"../evil.json": b'{"a": 1}'})
        with self.assertRaises(cb.BackupError):
            cb.validate_backup(self.root, bad_path)
        tampered = make_zip("tampered.zip", manifest, {"config/Battle/a.json": b'{"a": 2}'})
        with self.assertRaises(cb.BackupError):
            cb.validate_backup(self.root, tampered)
        extra = make_zip("extra.zip", manifest, {
            "config/Battle/a.json": b'{"a": 1}', "config/Battle/extra.json": b"{}",
        })
        with self.assertRaises(cb.BackupError):
            cb.validate_backup(self.root, extra)
        missing_manifest = self.root / "plain.zip"
        with zipfile.ZipFile(missing_manifest, "w") as archive:
            archive.writestr("config/Battle/a.json", b'{"a": 1}')
        with self.assertRaises(cb.BackupError):
            cb.validate_backup(self.root, missing_manifest)
        not_zip = self.root / "not.zip"
        not_zip.write_text("not a zip", "utf-8")
        with self.assertRaises(cb.BackupError):
            cb.validate_backup(self.root, not_zip)
        # 校验失败不应产生恢复动作或 pre-restore 备份。
        before = (self.root / "config/Battle/a.json").read_text("utf-8")
        with self.assertRaises(cb.BackupError):
            cb.restore_backup(self.root, tampered)
        self.assertEqual((self.root / "config/Battle/a.json").read_text("utf-8"), before)
        self.assertFalse(list((self.root / "config/Backups").glob(f"{cb.PRE_RESTORE_PREFIX}-*")))

    def test_restore_without_backup_fails_cleanly(self):
        with self.assertRaises(cb.BackupError) as ctx:
            cb.restore_backup(self.root)
        self.assertIn("没有可恢复的备份", str(ctx.exception))


class ConfigBackupWiringTests(unittest.TestCase):
    def test_interface_pipeline_task_and_android_removal(self):
        interface = json.loads((ROOT / "assets/interface.json").read_text("utf-8"))
        options = json.loads((ROOT / "assets/options/配置备份.json").read_text("utf-8"))["option"]
        task = json.loads((ROOT / "assets/tasks/配置备份.json").read_text("utf-8"))["task"][0]
        pipeline = json.loads((ROOT / "assets/resource/base/pipeline/配置备份.json").read_text("utf-8"))
        self.assertIn("options/配置备份.json", interface["import"])
        self.assertIn("tasks/配置备份.json", interface["import"])
        self.assertEqual(task["entry"], "配置备份")
        self.assertEqual(task["option"], ["配置备份-操作"])
        self.assertEqual(pipeline["配置备份"]["action"]["param"]["custom_action"], "config_backup")
        self.assertEqual(pipeline["配置备份-配置"]["attach"], {"operation": "backup"})
        self.assertEqual(options["配置备份-操作"]["default_case"], "backup")
        try:
            from tools.prepare_android import adapt_interface, load_interface
            mobile = adapt_interface(load_interface(ROOT / "assets"), ROOT / "assets")
        except Exception as exc:
            self.skipTest(f"prepare_android unavailable: {exc}")
        self.assertNotIn("配置备份与恢复", [t["name"] for t in mobile.get("task", [])])
        for name in options:
            self.assertNotIn(name, mobile.get("option", {}))

    def test_action_backup_and_restore_with_temp_root(self):
        try:
            sys.path.insert(0, str(ROOT / "agent" / "custom"))
            import config_backup_action as action
        except Exception as exc:
            self.skipTest(f"maafw unavailable: {exc}")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        write(root, "config/Battle/a.json", '{"a": 1}')
        class Context:
            def __init__(self, operation):
                self.operation = operation
            def get_node_data(self, _name):
                return {"attach": {"operation": self.operation}}
        with patch.object(action.run_observer, "project_root", return_value=root), \
             patch.object(action.run_observer, "is_pc", return_value=True), \
             patch.object(action, "_open_folder", return_value=True), \
             patch.object(action.mfaalog, "info"), patch.object(action.mfaalog, "error"):
            ok = action.ConfigBackupAction().run(Context("backup"), object())
            self.assertTrue(ok.success)
            write(root, "config/Battle/a.json", '{"a": 2}')
            ok = action.ConfigBackupAction().run(Context("restore_latest"), object())
            self.assertTrue(ok.success)
        self.assertEqual((root / "config/Battle/a.json").read_text("utf-8"), '{"a": 1}')
        with patch.object(action.run_observer, "is_pc", return_value=False):
            self.assertFalse(action.ConfigBackupAction().run(Context("backup"), object()).success)


if __name__ == "__main__":
    unittest.main()
