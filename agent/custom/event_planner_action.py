"""PC 端 MXU 任务：活动商店与素材规划（只读建议，不自动兑换、不操作游戏）。"""
import webbrowser

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

import event_planner
import mfaalog
import run_observer


@AgentServer.custom_action("event_planner")
class EventPlannerAction(CustomAction):
    def run(self, context, argv):
        if not run_observer.is_pc():
            return CustomAction.RunResult(success=False)
        try:
            node = context.get_node_data("活动规划-配置") or {}
            attach = node.get("attach") or {}
            region = str(attach.get("region") or "CN").strip().upper()
            event = str(attach.get("event") or "")
            focus = str(attach.get("focus") or "")
            refresh = bool(attach.get("refresh", False))
        except Exception as exc:
            mfaalog.error(f"[活动规划] 读取任务配置失败：{exc}")
            return CustomAction.RunResult(success=False)
        root = run_observer.project_root()
        try:
            result = event_planner.build_plan(
                root, region=region, event=event, focus=focus, refresh=refresh,
            )
            paths = event_planner.write_plan_report(result, root)
        except event_planner.PlannerError as exc:
            mfaalog.error(f"[活动规划] {exc}")
            return CustomAction.RunResult(success=False)
        except Exception as exc:
            mfaalog.error(f"[活动规划] 生成失败：{exc}")
            return CustomAction.RunResult(success=False)
        for line in event_planner.summary_text(result).splitlines():
            mfaalog.info(f"[活动规划] {line}")
        opened = False
        try:
            opened = bool(webbrowser.open(paths["html_path"].resolve().as_uri()))
        except Exception as exc:
            mfaalog.warning(f"[活动规划] 未能自动打开浏览器：{exc}")
        mfaalog.info(
            f"[活动规划] 报告已生成：{paths['html_path']}" if opened
            else f"[活动规划] 报告已生成：{paths['html_path']}（请手动用浏览器打开该文件）"
        )
        return CustomAction.RunResult(success=True)
