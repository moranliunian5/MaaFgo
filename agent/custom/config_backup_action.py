"""PC 端 MXU 任务：配置备份与恢复最近一次备份。"""
import os
import webbrowser

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

import config_backup
import mfaalog
import run_observer


def _open_folder(path: str) -> bool:
    try:
        if os.name == "nt" and hasattr(os, "startfile"):
            os.startfile(path)  # type: ignore[attr-defined]
            return True
        return bool(webbrowser.open(f"file://{path}"))
    except Exception:
        return False


@AgentServer.custom_action("config_backup")
class ConfigBackupAction(CustomAction):
    def run(self, context, argv):
        if not run_observer.is_pc():
            return CustomAction.RunResult(success=False)
        node = context.get_node_data("配置备份-配置") or {}
        attach = node.get("attach") or {}
        operation = str(attach.get("operation", "backup"))
        root = run_observer.project_root()
        try:
            if operation == "restore_latest":
                result = config_backup.restore_backup(root)
                mfaalog.info(
                    f"[配置备份] 已从 {result['name']} 恢复 {result['restored']} 个文件；"
                    f"恢复前自动备份：{result['pre_backup']}"
                )
                mfaalog.info("[配置备份] 如编队编辑器正在运行，请刷新页面或重启编辑器以读取恢复后的方案。")
                return CustomAction.RunResult(success=True)
            result = config_backup.create_backup(root)
            mfaalog.info(
                f"[配置备份] 已备份 {result['file_count']} 个文件（{result['total_size']} 字节）：{result['path']}"
            )
            backup_dir = str(root / config_backup.BACKUP_DIR)
            if _open_folder(backup_dir):
                mfaalog.info(f"[配置备份] 已打开备份目录：{backup_dir}")
            else:
                mfaalog.info(f"[配置备份] 备份目录：{backup_dir}")
            return CustomAction.RunResult(success=True)
        except config_backup.BackupError as exc:
            mfaalog.error(f"[配置备份] {exc}")
            return CustomAction.RunResult(success=False)
        except Exception as exc:
            mfaalog.error(f"[配置备份] 操作失败：{exc}")
            return CustomAction.RunResult(success=False)
