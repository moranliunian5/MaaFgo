"""MaaFramework 运行观测入口：注册任务生命周期钩子并暴露共享观察器。"""
from maa.agent.agent_server import AgentServer
from maa.event_sink import NotificationType
from maa.tasker import TaskerEventSink

import mfaalog
import run_observer

OBSERVER = run_observer.RunObserver(log=mfaalog)


def record_battle_result(context, result, *, profile=None, plan=None, evidence: str = "") -> None:
    """Record one automatic-battle result for the current root task."""
    if not run_observer.is_pc():
        return
    try:
        task_id = getattr(context.get_task_job(), "job_id", 0)
        OBSERVER.record_battle(
            task_id, result, profile=profile, plan=plan, evidence=evidence,
        )
    except Exception as exc:
        mfaalog.warning(f"[运行观测] 记录自动战斗结果失败：{exc}")


@AgentServer.tasker_sink()
class RunObserverLifecycle(TaskerEventSink):
    """Writes task history and sends completion/failure notifications."""

    def __init__(self, root=None):
        self.observer = run_observer.RunObserver(root, log=mfaalog) if root is not None else OBSERVER

    def on_tasker_task(self, tasker, noti_type, detail):
        if not run_observer.is_pc():
            return
        try:
            entry = getattr(detail, "entry", "") or ""
            if entry == "MaaTaskerPostStop":
                self.observer.stop_owner(getattr(detail, "uuid", "") or "")
                return
            task_id = getattr(detail, "task_id", 0)
            if noti_type == NotificationType.Starting:
                self.observer.task_started(
                    task_id,
                    getattr(detail, "uuid", "") or "",
                    getattr(detail, "name", "") or "",
                    entry,
                )
            elif noti_type in (NotificationType.Succeeded, NotificationType.Failed):
                status = "succeeded" if noti_type == NotificationType.Succeeded else "failed"
                error = str(getattr(detail, "error", "") or "")
                self.observer.task_finished(task_id, status, error)
        except Exception as exc:
            mfaalog.warning(f"[运行观测] 处理任务事件失败：{exc}")
