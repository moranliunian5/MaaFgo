"""PC 端 MXU 任务：周常任务规划。"""
import os
import sys
import webbrowser

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

import mfaalog
import run_observer

_AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _AGENT_DIR not in sys.path:
    sys.path.insert(0, _AGENT_DIR)

from mission_solver import planner


def _progress_value(raw) -> int:
    if isinstance(raw, bool):
        return -1
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        try:
            return int(raw.strip() or "0")
        except ValueError:
            return -1
    return -1


@AgentServer.custom_action("weekly_plan")
class WeeklyPlanAction(CustomAction):
    def run(self, context, argv):
        if not run_observer.is_pc():
            return CustomAction.RunResult(success=False)
        node = context.get_node_data("周常规划-配置") or {}
        attach = node.get("attach") or {}
        region = str(attach.get("region", "CN")).upper()
        progress = _progress_value(attach.get("progress", 0))
        data_update = str(attach.get("data_update", "auto"))
        result = planner.build_plan(region, progress, data_update=data_update)
        try:
            _json_path, html_path = planner.write_plan_artifacts(
                result, run_observer.project_root(),
            )
        except Exception as exc:
            mfaalog.error(f"[周常规划] 写入报告失败：{exc}")
            return CustomAction.RunResult(success=False)
        if result.get("ok"):
            for line in planner.summary_text(result).splitlines():
                mfaalog.info(f"[周常规划] {line}")
        else:
            mfaalog.error(f"[周常规划] {result.get('message', '未知错误')}")
        mfaalog.info(f"[周常规划] 报告已生成：{html_path}")
        try:
            if webbrowser.open(html_path.resolve().as_uri()):
                mfaalog.info("[周常规划] 已打开浏览器查看报告")
            else:
                mfaalog.warning("[周常规划] 未能自动打开浏览器，请手动打开报告文件")
        except Exception as exc:
            mfaalog.warning(f"[周常规划] 未能自动打开浏览器：{exc}")
        return CustomAction.RunResult(success=bool(result.get("ok")))
