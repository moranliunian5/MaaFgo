"""PC 端 MXU 任务：离线截图识别调试（子进程运行，避免干扰 Agent 的 MaaFramework 模式）。"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import webbrowser

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

import mfaalog
import run_observer

RUN_TIMEOUT_S = 600


def _split_nodes(value) -> list[str]:
    import re
    if not value:
        return []
    return [part.strip() for part in re.split(r"[,，;；\r\n]+", str(value)) if part.strip()]


def _split_paths(value) -> list[str]:
    import re
    if not value:
        return []
    return [part.strip() for part in re.split(r"[;；\r\n]+", str(value)) if part.strip()]


@AgentServer.custom_action("recognition_debug")
class RecognitionDebugAction(CustomAction):
    def run(self, context, argv):
        if not run_observer.is_pc():
            return CustomAction.RunResult(success=False)
        try:
            node = context.get_node_data("截图调试-配置") or {}
            attach = node.get("attach") or {}
            region = str(attach.get("region") or "cn").strip().lower()
            if region not in ("cn", "jp"):
                region = "cn"
            images = _split_paths(attach.get("images") or "")
            nodes = _split_nodes(attach.get("nodes") or "")
            pipelines = _split_nodes(attach.get("pipelines") or "")
        except Exception as exc:
            mfaalog.error(f"[截图调试] 读取任务配置失败：{exc}")
            return CustomAction.RunResult(success=False)
        if not nodes and not pipelines:
            mfaalog.error(
                "[截图调试] 请至少填写一个「识别节点」或「管线文件」，例如："
                "识别节点=4399-关闭弹窗-我知道了前往查看，或 管线文件=4399登录弹窗。"
            )
            return CustomAction.RunResult(success=False)

        root = run_observer.project_root()
        script = root / "tools" / "recognition_debug.py"
        if not script.is_file():
            mfaalog.error(f"[截图调试] 缺少命令行工具：{script}")
            return CustomAction.RunResult(success=False)
        output = root / "config" / "Reports" / "recognition_debug" / "report.html"
        command = [
            sys.executable, str(script),
            "--region", region,
            "--output", str(output),
        ]
        for node_name in nodes:
            command.extend(["--node", node_name])
        for pipeline in pipelines:
            command.extend(["--pipeline", pipeline])
        command.append("--")
        command.extend(images)

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        mfaalog.info("[截图调试] 开始离线识别（不连接游戏、不点击）：" + " ".join(command[2:]))
        try:
            proc = subprocess.run(
                command, cwd=str(root), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=RUN_TIMEOUT_S,
                env=env, creationflags=creationflags,
            )
        except subprocess.TimeoutExpired:
            mfaalog.error("[截图调试] 识别超时（超过 10 分钟），已终止。可减少节点或按管线分批调试。")
            return CustomAction.RunResult(success=False)
        except OSError as exc:
            mfaalog.error(f"[截图调试] 无法启动识别进程：{exc}")
            return CustomAction.RunResult(success=False)

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            mfaalog.error(f"[截图调试] 识别失败：{detail[-800:] or f'退出码 {proc.returncode}'}")
            return CustomAction.RunResult(success=False)
        for line in (proc.stdout or "").strip().splitlines()[-8:]:
            mfaalog.info(f"[截图调试] {line}")
        for line in (proc.stderr or "").strip().splitlines():
            if line.startswith("[进度]"):
                continue
            mfaalog.warning(f"[截图调试] {line}")

        opened = False
        try:
            opened = bool(webbrowser.open(output.resolve().as_uri()))
        except Exception as exc:
            mfaalog.warning(f"[截图调试] 未能自动打开浏览器：{exc}")
        mfaalog.info(
            f"[截图调试] 报告已生成：{output}" if opened
            else f"[截图调试] 报告已生成：{output}（请手动用浏览器打开该文件）"
        )
        return CustomAction.RunResult(success=True)
