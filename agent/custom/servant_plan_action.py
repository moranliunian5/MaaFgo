"""PC 端 MXU 任务：从者养成素材规划（只读计算，不读取库存、不自动强化）。"""
import webbrowser

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

import mfaalog
import run_observer
import servant_plan


@AgentServer.custom_action("servant_plan")
class ServantPlanAction(CustomAction):
    def run(self, context, argv):
        if not run_observer.is_pc():
            return CustomAction.RunResult(success=False)
        try:
            node = context.get_node_data("从者素材规划-配置") or {}
            attach = node.get("attach") or {}
            region = str(attach.get("region") or "CN").strip().upper()
            servant = str(attach.get("servant") or "")
            ascension = attach.get("ascension", 4)
            skills = attach.get("skills", "10")
            append = attach.get("append", "1,1,1")
            refresh = bool(attach.get("refresh", False))
        except Exception as exc:
            mfaalog.error(f"[从者规划] 读取任务配置失败：{exc}")
            return CustomAction.RunResult(success=False)
        root = run_observer.project_root()
        try:
            result = servant_plan.build_plan(
                root, servant=servant, region=region, ascension=ascension, skills=skills,
                append=append, refresh=refresh,
            )
            paths = servant_plan.write_plan_report(result, root)
        except servant_plan.ServantPlanError as exc:
            mfaalog.error(f"[从者规划] {exc}")
            return CustomAction.RunResult(success=False)
        except Exception as exc:
            mfaalog.error(f"[从者规划] 生成失败：{exc}")
            return CustomAction.RunResult(success=False)
        for line in servant_plan.summary_text(result).splitlines():
            mfaalog.info(f"[从者规划] {line}")
        opened = False
        try:
            opened = bool(webbrowser.open(paths["html_path"].resolve().as_uri()))
        except Exception as exc:
            mfaalog.warning(f"[从者规划] 未能自动打开浏览器：{exc}")
        mfaalog.info(
            f"[从者规划] 报告已生成：{paths['html_path']}" if opened
            else f"[从者规划] 报告已生成：{paths['html_path']}（请手动用浏览器打开该文件）"
        )
        return CustomAction.RunResult(success=True)
