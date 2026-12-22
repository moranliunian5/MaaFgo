"""PC 端 MXU 任务：生成并打开运行报告页面。"""
import webbrowser

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

import mfaalog
import run_observer


@AgentServer.custom_action("open_run_report")
class OpenRunReportAction(CustomAction):
    def run(self, context, argv):
        if not run_observer.is_pc():
            return CustomAction.RunResult(success=False)
        try:
            path = run_observer.write_report_html(run_observer.project_root())
        except Exception as exc:
            mfaalog.error(f"[运行报告] 生成失败：{exc}")
            return CustomAction.RunResult(success=False)
        opened = False
        try:
            opened = bool(webbrowser.open(path.resolve().as_uri()))
        except Exception as exc:
            mfaalog.warning(f"[运行报告] 未能自动打开浏览器：{exc}")
        mfaalog.info(
            f"[运行报告] 已生成：{path}" if opened
            else f"[运行报告] 已生成：{path}（请手动用浏览器打开该文件）"
        )
        return CustomAction.RunResult(success=True)
