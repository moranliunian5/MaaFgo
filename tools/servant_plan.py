"""PC 端从者养成素材规划命令行（与 MXU 任务「从者素材规划」共用核心）。

按目标灵基再临与技能/追加技能等级计算所需素材与 QP；只读计算，不读取库存。

用法：
    python tools/servant_plan.py --servant 阿尔托莉雅
    python tools/servant_plan.py --servant 2 --ascension 4 --skills 10 --append 10,10,1
    python tools/servant_plan.py --servant 100100 --region JP --skills 6,10,10 --open
    python tools/servant_plan.py --servant 阿尔托莉雅 --json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent" / "custom"), str(ROOT / "agent")]
import servant_plan  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="MaaFgo 从者养成素材规划（PC 端，只读计算）")
    parser.add_argument("--servant", required=True, help="从者图鉴编号、6 位从者 ID 或名称（中/日文）")
    parser.add_argument("--region", default="CN", choices=["CN", "JP"], help="服务器区域（默认 CN）")
    parser.add_argument("--ascension", type=int, default=4, help="目标灵基再临阶段 0~4（默认 4）")
    parser.add_argument("--skills", default="10", help="三个技能目标等级 1~10；1 个值或逗号分隔 3 个值（默认 10）")
    parser.add_argument("--append", default="1,1,1", help="三个追加技能目标等级 1~10；1 表示不强化（默认 1,1,1）")
    parser.add_argument("--refresh", action="store_true", help="忽略本地缓存，强制联网刷新")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--html", action="store_true", help="生成 config/Reports/servant_plan/report.html")
    parser.add_argument("--open", action="store_true", help="生成 HTML 并用默认浏览器打开")
    parser.add_argument("--output", "-o", type=Path, default=None, help="报告 HTML 路径（配合 --html/--open）")
    args = parser.parse_args(argv)

    try:
        result = servant_plan.build_plan(
            ROOT, args.servant, region=args.region, ascension=args.ascension,
            skills=args.skills, append=args.append, refresh=args.refresh,
        )
    except servant_plan.ServantPlanError as exc:
        print(f"从者素材规划失败：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # pragma: no cover - unexpected runtime errors
        print(f"从者素材规划异常：{exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(servant_plan.summary_text(result))
    if args.html or args.open:
        paths = servant_plan.write_plan_report(result, ROOT, output=args.output)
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
