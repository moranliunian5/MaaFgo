"""汇总 MaaFgo 运行历史并显示失败现场目录。

用法：
    python tools/run_report.py
    python tools/run_report.py --days 7
    python tools/run_report.py --task 日常战斗 --limit 20
    python tools/run_report.py --json
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent" / "custom"))
import run_observer  # noqa: E402


def _parse_ts(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def filter_records(records: list[dict], *, days: int, task: str) -> list[dict]:
    now = datetime.now().astimezone()
    cutoff = now - timedelta(days=days) if days > 0 else None
    result = []
    for record in records:
        if task:
            haystack = " ".join(str(record.get(key, "")) for key in ("name", "entry", "task"))
            if task.lower() not in haystack.lower():
                continue
        if cutoff is not None:
            stamp = _parse_ts(str(record.get("ts", "")))
            if stamp is None or stamp < cutoff:
                continue
        result.append(record)
    return result


def _format_seconds(value) -> str:
    if not isinstance(value, (int, float)):
        return "-"
    if value >= 60:
        return f"{value / 60:.1f} 分钟"
    return f"{value:.1f} 秒"


def print_text(summary: dict, *, task: str = "", days: int = 0, limit: int = 10) -> None:
    scope = []
    if days > 0:
        scope.append(f"最近 {days} 天")
    if task:
        scope.append(f"任务包含“{task}”")
    header = "MaaFgo 运行报告" + (f"（{'，'.join(scope)}）" if scope else "")
    print(header)
    print("=" * max(12, len(header) + 4))
    total = summary["tasks"]
    if not total:
        print("暂无任务记录。运行任务后，记录会写入 config/Reports/runs.jsonl。")
    else:
        rate = summary["success_rate"]
        rate_text = f"{rate * 100:.1f}%" if isinstance(rate, (int, float)) else "-"
        print(
            f"任务：{total} 次（成功 {summary['succeeded']}，失败 {summary['failed']}，"
            f"停止 {summary['stopped']}）；成功率：{rate_text}"
        )
        print(f"平均耗时：{_format_seconds(summary['average_duration_s'])}")
        print(
            f"战斗：{summary['battles']} 场（成功 {summary['battle_succeeded']}），"
            f"平均回合：{summary['average_turns'] if summary['average_turns'] is not None else '-'}"
        )
        if summary["top_reasons"]:
            print("失败/停止原因：")
            for reason, count in summary["top_reasons"]:
                print(f"  - {reason} ×{count}")
        print("最近任务：")
        recent = summary["recent_tasks"][-limit:]
        for record in reversed(recent):
            status = {"succeeded": "成功", "failed": "失败", "stopped": "停止"}.get(
                record.get("status"), str(record.get("status"))
            )
            name = record.get("name") or record.get("entry") or f"任务 {record.get('task_id')}"
            detail = []
            detail.append(f"{_format_seconds(record.get('duration_s'))}")
            if record.get("battles"):
                detail.append(f"{record['battles']} 场")
            if record.get("reason"):
                detail.append(str(record["reason"])[:60])
            print(f"  {record.get('ts', '-')}  {status}  {name}（{'，'.join(detail)}）")
            if record.get("evidence"):
                print(f"      现场：{record['evidence']}")
    evidence = sorted(
        (p for p in (ROOT / run_observer.EVIDENCE_DIR).glob(run_observer.EVIDENCE_PREFIX + "*") if p.is_dir()),
        key=lambda p: p.stat().st_mtime, reverse=True,
    )[:5]
    if evidence:
        print("最近失败现场（debug/evidence）：")
        for directory in evidence:
            print(f"  - {directory}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="查看 MaaFgo 运行历史与失败现场")
    parser.add_argument("--days", type=int, default=7, help="仅统计最近 N 天；0 表示不限（默认 7）")
    parser.add_argument("--task", default="", help="仅统计任务名/入口包含该文本的记录")
    parser.add_argument("--limit", type=int, default=10, help="最近任务显示条数（默认 10）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--html", action="store_true", help="生成本地 HTML 报告而非终端输出")
    parser.add_argument("--open", action="store_true", help="生成 HTML 报告并用默认浏览器打开（隐含 --html）")
    args = parser.parse_args(argv)

    if args.html or args.open:
        path = run_observer.write_report_html(ROOT)
        print(f"运行报告已生成：{path}")
        if args.open:
            import webbrowser
            if not webbrowser.open(path.resolve().as_uri()):
                print("未能自动打开浏览器，请手动打开上述文件。")
        return 0

    records = filter_records(run_observer.read_history(ROOT), days=args.days, task=args.task)
    summary = run_observer.summarize_history(records)
    if args.json:
        print(json.dumps({
            "root": str(ROOT),
            "history": str(run_observer.history_path(ROOT)),
            "filters": {"days": args.days, "task": args.task},
            "summary": summary,
        }, ensure_ascii=False, indent=2))
    else:
        print_text(summary, task=args.task, days=args.days, limit=max(1, args.limit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
