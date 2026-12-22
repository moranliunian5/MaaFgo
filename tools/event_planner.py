"""PC 端活动商店与素材规划命令行（与 MXU 任务「活动商店规划」共用核心）。

只读规划：不连接游戏、不自动兑换。数据来自 Atlas Academy 镜像并缓存在本地。

用法：
    python tools/event_planner.py                        # 自动选择当前进行中且有商店的活动
    python tools/event_planner.py --region JP --event 80646
    python tools/event_planner.py --event 万圣节 --focus "传承结晶,虚数环" --open
    python tools/event_planner.py --list-events
    python tools/event_planner.py --json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent" / "custom"), str(ROOT / "agent")]
import event_planner  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="MaaFgo 活动商店与素材规划（PC 端，只读建议）")
    parser.add_argument("--region", default="CN", choices=["CN", "JP"], help="服务器区域（默认 CN）")
    parser.add_argument("--event", default="", help="活动 ID 或名称关键词；留空自动选择进行中且有商店的活动")
    parser.add_argument("--focus", default="", help="只统计名称/说明包含这些关键词的商店条目，逗号分隔")
    parser.add_argument("--refresh", action="store_true", help="忽略本地缓存，强制联网刷新")
    parser.add_argument("--list-events", action="store_true", help="列出进行中与近期带关卡的活动")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--html", action="store_true", help="生成 config/Reports/event_planner/report.html")
    parser.add_argument("--open", action="store_true", help="生成 HTML 并用默认浏览器打开")
    parser.add_argument("--output", "-o", type=Path, default=None, help="报告 HTML 路径（配合 --html/--open）")
    args = parser.parse_args(argv)

    try:
        if args.list_events:
            data = event_planner.list_events(ROOT, region=args.region, refresh=args.refresh)
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                print(f"活动列表（{data['region']}，生成于 {data['generated_at']}）：")
                for item in data["events"]:
                    state = "进行中" if item.get("active") else ("常驻" if item.get("permanent") else "已结束/未开始")
                    print(f"  {item['id']:>6}  [{state}]  {item.get('started', '-')} ~ {item.get('ended', '-')}  {item.get('name', '')}")
            return 0
        result = event_planner.build_plan(
            ROOT, region=args.region, event=args.event, focus=args.focus, refresh=args.refresh,
        )
    except event_planner.PlannerError as exc:
        print(f"活动商店规划失败：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # pragma: no cover - unexpected runtime errors
        print(f"活动商店规划异常：{exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(event_planner.summary_text(result))
    if args.html or args.open:
        paths = event_planner.write_plan_report(result, ROOT, output=args.output)
        if not args.json:
            print(f"报告：{paths['html_path']}")
        if args.open:
            try:
                webbrowser.open(paths["html_path"].resolve().as_uri())
            except Exception as exc:  # pragma: no cover
                print(f"未能自动打开浏览器：{exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
