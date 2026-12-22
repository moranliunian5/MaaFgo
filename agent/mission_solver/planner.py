"""PC 端周常任务规划：读取/刷新数据 → 求解 → HTML 报告。"""
from __future__ import annotations

from datetime import date, datetime
import html
import json
from pathlib import Path

from .data_loader import (
    get_free_quests,
    get_schedule_data_range,
    load_master_missions_schedule,
    select_missions,
)
from .solver import solve
from .updater import refresh_missions

UPDATE_MODES = ("auto", "off", "force")
REGIONS = ("CN", "JP")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _error(code: str, message: str, **extra) -> dict:
    result = {"ok": False, "code": code, "message": message, "generated_at": _now_iso()}
    result.update(extra)
    return result


def _clean_text(value) -> str:
    return " ".join(str(value or "").split())


def build_plan(region: str = "CN", progress: int = 0, *, data_update: str = "auto",
               target_date: date | None = None, timeout: float = 30.0, opener=None) -> dict:
    region = str(region or "CN").upper()
    if region not in REGIONS:
        return _error("invalid_region", f"不支持的服务器区域：{region}（支持 CN / JP）")
    if type(progress) is not int or progress < 0 or progress > 9999:
        return _error("invalid_progress", "主线进度必须是 0–9999 的整数（0 表示不限）")
    mode = str(data_update or "auto").lower()
    if mode not in UPDATE_MODES:
        mode = "auto"
    target = target_date or date.today()
    target_text = target.isoformat()
    warnings: list[str] = []
    source = "local"
    data_until = None
    saved_path = ""

    local_schedule = None
    local_error = ""
    try:
        local_schedule = load_master_missions_schedule(region)
    except FileNotFoundError:
        local_error = f"缺少内置数据 master_missions_{region}.json"
    except (OSError, ValueError) as exc:
        local_error = f"读取内置周常数据失败：{exc}"

    if local_schedule is not None:
        _start, data_until = get_schedule_data_range(local_schedule)
        missions = select_missions(local_schedule, target)
    else:
        missions = []

    def refresh():
        nonlocal missions, source, data_until, saved_path
        info = refresh_missions(region, timeout=timeout, opener=opener)
        schedule = info["schedule"]
        _start, data_until = get_schedule_data_range(schedule)
        missions = select_missions(schedule, target)
        source = "refreshed"
        if info.get("save_error"):
            warnings.append(f"联网周常数据已生效，但写回本地文件失败：{info['save_error']}")
        elif info.get("saved"):
            saved_path = info["saved"]

    refresh_error = ""
    if mode == "force":
        try:
            refresh()
        except Exception as exc:
            refresh_error = str(exc) or exc.__class__.__name__
            warnings.append(f"强制联网更新失败，继续使用本地数据：{refresh_error}")
    elif not missions and mode == "auto":
        try:
            refresh()
        except Exception as exc:
            refresh_error = str(exc) or exc.__class__.__name__

    if not missions:
        extra = {
            "region": region, "target_date": target_text, "data_until": data_until,
            "data_source": source, "warnings": warnings,
        }
        if mode == "off" or (mode == "force" and not refresh_error):
            hint = "可在任务选项把「数据更新」改为“自动”或“强制联网更新”，或在 PC 上运行 tools/update_quest_data.py --missions-only。"
        elif refresh_error:
            hint = f"联网更新失败（{refresh_error}），且本地数据没有 {target_text} 对应的周常任务；请稍后重试或在 PC 上运行 tools/update_quest_data.py --missions-only。"
        else:
            hint = "请更新周常数据后重试。"
        if data_until:
            message = f"本地周常数据截至 {data_until}，没有 {target_text} 对应的周常任务。{hint}"
        else:
            message = f"没有 {target_text} 对应的周常任务。{local_error or hint}"
        return _error("data_stale", message, **extra)

    try:
        quests = get_free_quests(region, progress)
    except FileNotFoundError:
        return _error(
            "missing_quests",
            f"缺少 Free 副本数据 quest_enemies_{region}.json；请在 PC 上运行 tools/update_quest_data.py --region {region}。",
            region=region, target_date=target_text, data_until=data_until, data_source=source,
        )
    except Exception as exc:
        return _error("quest_load_failed", f"读取 Free 副本数据失败：{exc}",
                      region=region, target_date=target_text, data_until=data_until, data_source=source)
    if not quests:
        return _error("no_quests", f"主线进度 {progress} 下没有可用的 Free 副本；请检查进度或改为 0（不限）。",
                      region=region, target_date=target_text, data_until=data_until, data_source=source)

    try:
        solved = solve(quests, missions)
    except ImportError as exc:
        return _error("missing_solver", f"缺少求解依赖 highspy：{exc}；请安装 PC 版依赖（requirements.txt 包含 highspy）。",
                      region=region, target_date=target_text, data_until=data_until, data_source=source)
    except Exception as exc:
        return _error("solve_failed", f"求解失败：{exc}",
                      region=region, target_date=target_text, data_until=data_until, data_source=source)

    if not solved.plan:
        return _error(
            "no_plan",
            "没有找到能完成全部周常任务的 Free 本组合；可能是副本数据不全或部分任务条件无法由 Free 本满足。",
            region=region, target_date=target_text, data_until=data_until, data_source=source,
            missions=[{"description": _clean_text(m.description), "count": m.count} for m in missions],
        )

    quest_map = {quest.id: quest for quest in quests}
    rows = []
    for quest_id, count in sorted(
        solved.plan.items(),
        key=lambda item: (
            quest_map[item[0]].war_id if item[0] in quest_map else 0,
            quest_map[item[0]].name if item[0] in quest_map else "",
            item[0],
        ),
    ):
        quest = quest_map.get(quest_id)
        if quest is None:
            continue
        contributions = (solved.details or {}).get(quest_id, {})
        rows.append({
            "quest_id": quest_id,
            "name": quest.name,
            "war_id": quest.war_id,
            "consume": quest.consume,
            "runs": int(count),
            "ap": int(quest.consume * count),
            "contributions": [
                {"mission": _clean_text(name), "amount": int(amount)}
                for name, amount in contributions.items()
            ],
        })
    if not rows:
        return _error("empty_plan", "求解结果为空，无法生成规划。", region=region, target_date=target_text)

    return {
        "ok": True,
        "region": region,
        "progress": progress,
        "target_date": target_text,
        "data_until": data_until,
        "data_source": source,
        "data_saved_to": saved_path,
        "warnings": warnings,
        "generated_at": _now_iso(),
        "missions": [
            {"description": _clean_text(mission.description), "count": mission.count}
            for mission in missions
        ],
        "rows": rows,
        "total_runs": solved.total_runs,
        "total_ap": solved.total_ap,
        "quest_count": len(rows),
    }


def summary_text(result: dict) -> str:
    if not result.get("ok"):
        return f"周常规划失败：{result.get('message', '未知错误')}"
    lines = [
        f"周常规划：{result['region']} / {result['target_date']} / 主线进度 {result['progress']}",
        f"推荐 {result['quest_count']} 个副本，共 {result['total_runs']} 次，合计 AP {result['total_ap']}",
    ]
    for row in result["rows"]:
        lines.append(f"  - {row['name']}（War {row['war_id']}，AP {row['consume']}）× {row['runs']} = AP {row['ap']}")
    return "\n".join(lines)


def render_plan_html(result: dict) -> str:
    ok = bool(result.get("ok"))
    generated = html.escape(str(result.get("generated_at") or ""))
    if ok:
        cards = [
            ("周常任务", f"{len(result.get('missions', []))} 条"),
            ("推荐副本", f"{result.get('quest_count', len(result.get('rows', [])))} 个"),
            ("总次数", str(result.get("total_runs", 0))),
            ("总 AP", str(result.get("total_ap", 0))),
        ]
        cards_html = "".join(
            f'<div class="card"><div class="k">{html.escape(k)}</div><div class="v">{html.escape(v)}</div></div>'
            for k, v in cards
        )
        mission_items = "".join(
            f'<li><span>{html.escape(m["description"])}</span><b>×{int(m["count"])}</b></li>'
            for m in result.get("missions", [])
        )
        rows = []
        for row in result.get("rows", []):
            contributions = "；".join(
                f"{item['mission']} +{item['amount']}" for item in row.get("contributions", [])
            )
            contrib_html = html.escape(contributions) if contributions else '<span class="muted">-</span>'
            rows.append(
                "<tr>"
                f"<td>{html.escape(str(row['name']))}</td>"
                f"<td class='num'>{row['war_id']}</td>"
                f"<td class='num'>{row['consume']}</td>"
                f"<td class='num'>×{row['runs']}</td>"
                f"<td class='num'>{row['ap']}</td>"
                f"<td class='contrib'>{contrib_html}</td>"
                "</tr>"
            )
        rows_html = "\n".join(rows) or '<tr><td colspan="6" class="empty">无推荐副本</td></tr>'
        source = "联网更新" if result.get("data_source") == "refreshed" else "本地数据"
        meta = (
            f"服务器：{html.escape(str(result.get('region')))}　目标日期：{html.escape(str(result.get('target_date')))}"
            f"　主线进度：{html.escape(str(result.get('progress')))}　数据来源：{source}"
            f"　数据截至：{html.escape(str(result.get('data_until') or '-'))}"
        )
        warnings_html = ""
        if result.get("warnings"):
            items = "".join(f"<li>{html.escape(str(item))}</li>" for item in result["warnings"])
            warnings_html = f'<section class="warn"><h2>提示</h2><ul>{items}</ul></section>'
        body = f"""
<div class="cards">{cards_html}</div>
{warnings_html}
<section>
  <h2>本周任务</h2>
  <ul class="missions">{mission_items}</ul>
</section>
<section>
  <h2>推荐刷本</h2>
  <div class="table-wrap">
    <table>
      <thead><tr><th>关卡</th><th>War</th><th>AP/次</th><th>次数</th><th>小计 AP</th><th>完成贡献</th></tr></thead>
      <tbody>
{rows_html}
      </tbody>
    </table>
  </div>
</section>
<p class="note">说明：仅对 Free 本建模并最小化 AP 消耗；不含活动本、修炼场、主线关卡等其他场景。周常任务实际进度与开放状态以游戏内为准；请按推荐顺序手动选择关卡与队伍。</p>
"""
    else:
        message = html.escape(str(result.get("message") or "未知错误"))
        data_until = html.escape(str(result.get("data_until") or "未知"))
        body = f"""
<section class="error">
  <h2>暂时无法生成规划</h2>
  <p class="message">{message}</p>
  <ul class="hints">
    <li>内置周常数据截至：{data_until}</li>
    <li>可在任务选项中把「数据更新」设为“自动”或“强制联网更新”。</li>
    <li>也可以在 PC 上运行 <code>python tools/update_quest_data.py --missions-only</code> 更新后重试。</li>
  </ul>
</section>
"""
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MaaFgo 周常任务规划</title>
<style>
:root {{ color-scheme: light dark; --bg:#f5f7fb; --panel:#fff; --text:#172033; --muted:#6b768a; --line:#e3e8f0; --accent:#2457d6; --ok:#167a45; --ok-bg:#e7f6ed; --warn:#8a5a00; --warn-bg:#fff4db; --err:#b42318; --err-bg:#fdecea; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#111827; --panel:#1b2435; --text:#e8eefb; --muted:#9aa7bd; --line:#334155; --accent:#7aa2ff; --ok:#7ee2a8; --ok-bg:#123524; --warn:#ffd27a; --warn-bg:#3a2c12; --err:#ff9b93; --err-bg:#3a1c1a; }} }}
* {{ box-sizing:border-box; }}
body {{ margin:0; padding:24px; background:var(--bg); color:var(--text); font-family:"Segoe UI","Microsoft YaHei",system-ui,sans-serif; line-height:1.5; }}
main {{ max-width:1180px; margin:0 auto; }}
h1 {{ margin:0 0 4px; font-size:24px; }}
.meta {{ color:var(--muted); font-size:13px; margin-bottom:18px; }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; margin-bottom:18px; }}
.card {{ background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:14px 16px; }}
.card .k {{ color:var(--muted); font-size:12px; }}
.card .v {{ font-size:22px; font-weight:650; }}
section {{ background:var(--panel); border:1px solid var(--line); border-radius:10px; margin-bottom:18px; overflow:hidden; }}
section h2 {{ font-size:15px; margin:0; padding:12px 16px; border-bottom:1px solid var(--line); }}
ul {{ list-style:none; margin:0; padding:12px 16px; display:grid; gap:6px; }}
ul li {{ display:flex; justify-content:space-between; gap:16px; font-size:14px; }}
ul li span {{ flex:1; }}
.table-wrap {{ overflow-x:auto; }}
table {{ width:100%; border-collapse:collapse; font-size:13px; }}
th, td {{ text-align:left; padding:10px 12px; border-bottom:1px solid var(--line); vertical-align:top; }}
th {{ color:var(--muted); font-weight:600; white-space:nowrap; background:var(--bg); }}
tr:last-child td {{ border-bottom:none; }}
.num {{ text-align:right; white-space:nowrap; }}
.contrib {{ max-width:400px; word-break:break-word; }}
.muted {{ color:var(--muted); }}
.note {{ color:var(--muted); font-size:12px; margin:0 4px 16px; }}
.warn {{ border-color:var(--warn); background:var(--warn-bg); }}
.warn ul {{ display:block; }}
.error {{ border-color:var(--err); }}
.error .message {{ padding:0 16px; white-space:pre-wrap; color:var(--err); font-weight:600; }}
.error .hints {{ display:block; color:var(--text); }}
.error .hints li {{ display:list-item; margin-left:18px; list-style:disc; }}
code {{ font-family:Consolas,monospace; }}
</style>
</head>
<body><main>
<h1>MaaFgo 周常任务规划 <span class="muted" style="font-size:13px;font-weight:400">PC 端</span></h1>
<div class="meta">{html.escape(str(result.get("region") or ""))} · 生成时间：{generated}</div>
{body}
</main></body>
</html>
"""


def write_plan_artifacts(result: dict, root: str | Path | None = None) -> tuple[Path, Path]:
    root = Path(root) if root else _project_root()
    directory = root / "config" / "Reports"
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "weekly_plan.json"
    html_path = directory / "weekly_plan.html"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    html_path.write_text(render_plan_html(result), encoding="utf-8")
    return json_path, html_path
