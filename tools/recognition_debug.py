"""PC 端离线截图识别调试命令行（与 MXU 任务「截图识别调试」共用核心）。

不连接设备、不点击游戏，只对本地截图运行 Pipeline 识别并生成 HTML/JSON 报告。

用法：
    python tools/recognition_debug.py shot.png --node "4399-关闭弹窗-我知道了前往查看"
    python tools/recognition_debug.py shot.png --pipeline 4399登录弹窗 --open
    python tools/recognition_debug.py shot.png --node "4399-*" --json
    python tools/recognition_debug.py                 # 使用 debug/evidence 下最新失败现场截图
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent" / "custom"), str(ROOT / "agent")]
import recognition_debug  # noqa: E402


def _progress_printer(total: int):
    state = {"last": 0.0}

    def report(done: int, count: int, name: str) -> None:
        now = time.monotonic()
        if done == count or done % 50 == 0 or now - state["last"] >= 2.0:
            state["last"] = now
            print(f"[进度] {done}/{count}  {name}", file=sys.stderr, flush=True)

    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="MaaFgo 离线截图识别调试（PC 端）：对截图运行 Pipeline 节点识别并生成报告",
    )
    parser.add_argument("images", nargs="*", help="截图文件或目录（目录会读取图片及证据目录中的 screen.png）；留空使用最新失败现场截图")
    parser.add_argument("--region", default="cn", choices=["cn", "jp"], help="区服资源：cn（默认）或 jp")
    parser.add_argument("--node", action="append", default=[], help="识别节点名，可多次或逗号分隔；支持 * 通配")
    parser.add_argument("--pipeline", action="append", default=[], help="管线文件名（不带 .json），可多次或逗号分隔")
    parser.add_argument("--all", action="store_true", help="扫描全部启用且带显式识别的节点（较慢）")
    parser.add_argument("--include-disabled", action="store_true", help="与 --all 配合，包含默认禁用的节点")
    parser.add_argument("--output", "-o", type=Path, default=None, help="报告 HTML 路径（默认 config/Reports/recognition_debug/report.html）")
    parser.add_argument("--open", action="store_true", help="生成后用默认浏览器打开报告")
    parser.add_argument("--json", action="store_true", help="把 JSON 报告输出到标准输出")
    parser.add_argument("--quiet", action="store_true", help="不输出进度与摘要，仅输出错误")
    args = parser.parse_args(argv)

    progress = None if (args.quiet or args.json) else _progress_printer(0)
    try:
        result = recognition_debug.run_debug(
            ROOT,
            images=args.images,
            region=args.region,
            nodes=args.node,
            pipelines=args.pipeline,
            scan_all=args.all,
            include_disabled=args.include_disabled,
            output=args.output,
            progress=progress,
        )
    except recognition_debug.DebugError as exc:
        print(f"离线截图识别调试失败：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # pragma: no cover - unexpected runtime errors
        print(f"离线截图识别调试异常：{exc}", file=sys.stderr)
        return 2

    report = result["report"]
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif not args.quiet:
        totals = report["totals"]
        print(
            f"离线截图识别调试完成：{totals['screenshots']} 张截图 × {totals['nodes']} 个节点，"
            f"命中 {totals['hits']}，耗时 {totals['elapsed_ms'] / 1000:.2f} 秒"
        )
        for warning in report.get("warnings", []):
            print(f"提示：{warning}", file=sys.stderr)
        for shot in report["screenshots"]:
            hits = [item for item in shot["results"] if item.get("hit")]
            names = "、".join(f"{item['node']}({item['score']:.2f})" if item.get("score") is not None
                              else item["node"] for item in hits[:5])
            suffix = f"：{names}{' 等' if len(hits) > 5 else ''}" if hits else ""
            print(f"  {shot['name']}（{shot['size'][0]}×{shot['size'][1]}）命中 {shot['hits']}/{len(shot['results'])}{suffix}")
        print(f"报告：{result['html_path']}")
        print(f"JSON：{result['json_path']}")
        print(f"标注图目录：{result['out_dir']}")

    if args.open:
        try:
            webbrowser.open(Path(result["html_path"]).resolve().as_uri())
        except Exception as exc:  # pragma: no cover
            print(f"未能自动打开浏览器：{exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
