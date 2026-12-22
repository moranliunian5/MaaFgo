"""PC 端周常任务规划命令行（与 MXU 任务「周常任务规划」共用核心）。

用法：
    python tools/weekly_plan.py
    python tools/weekly_plan.py --region CN --progress 0 --data-update auto
    python tools/weekly_plan.py --json
    python tools/weekly_plan.py --open
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from mission_solver import planner  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="MaaFgo 周常任务规划（PC 端）")
    parser.add_argument("--region", default="CN", choices=["CN", "JP"], help="服务器区域（默认 CN）")
    parser.add_argument("--progress", type=int, default=0, help="主线进度 War ID（0 表示不限）")
    parser.add_argument("--data-update", default="auto", choices=["auto", "off", "force"],
                        help="周常数据更新策略（默认 auto）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--html", action="store_true", help="生成 config/Reports/weekly_plan.html")
    parser.add_argument("--open", action="store_true", help="生成 HTML 并用默认浏览器打开")
    args = parser.parse_args(argv)

    result = planner.build_plan(args.region, args.progress, data_update=args.data_update)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(planner.summary_text(result))
    if args.html or args.open:
        json_path, html_path = planner.write_plan_artifacts(result, ROOT)
        print(f"报告已生成：{html_path}")
        if args.open:
            try:
                webbrowser.open(html_path.resolve().as_uri())
            except Exception as exc:
                print(f"未能自动打开浏览器：{exc}")
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
