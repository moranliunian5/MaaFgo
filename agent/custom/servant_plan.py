"""PC 端从者养成素材规划：按目标灵基再临与技能/追加技能等级计算所需素材与 QP。

数据来自 Atlas Academy 镜像（api.atlas.chaldea.center）的从者详情；只读计算，
不读取游戏库存、不自动强化、不连接设备；仅 PC 端可用。
"""
from __future__ import annotations

import difflib
import html
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

import event_planner
import run_observer

REPORT_DIR = Path("config") / "Reports" / "servant_plan"
CACHE_DIR = REPORT_DIR / "cache"
TTL_SERVANT = 7 * 86400
LEVEL_SPLIT = re.compile(r"[,，、\s]+")
LOCAL_CATALOG = Path("agent") / "custom" / "servant_list.json"

ITEM_TYPE_LABELS = {
    "tdLvUp": "灵基再临素材",
    "skillLvUp": "技能强化素材",
    "ascension": "灵基再临素材",
    "eventItem": "活动道具",
    "eventPoint": "活动点数",
    "svtCoin": "从者币",
    "item": "道具",
}
CATEGORY_LABELS = {
    "ascension": "灵基再临",
    "skill": "技能",
    "append": "追加技能",
}
TYPE_ORDER = {"tdLvUp": 0, "skillLvUp": 1}


class ServantPlanError(ValueError):
    """从者素材规划的可展示错误。"""


def project_root() -> Path:
    return run_observer.project_root()


def _clean(value: Any, limit: int = 120) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()[:limit]


def _int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_levels(value: Any, default: str = "10") -> list[int]:
    """解析 1 个或 3 个 1~10 的等级，返回长度为 3 的列表。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        value = default
    if isinstance(value, int) and not isinstance(value, bool):
        parts = [value]
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        parts = [part for part in LEVEL_SPLIT.split(str(value).strip()) if part]
    if not parts:
        parts = [int(default)]
    try:
        numbers = [int(part) for part in parts]
    except (TypeError, ValueError) as exc:
        raise ServantPlanError(f"等级必须是 1~10 的整数：{value!r}") from exc
    if len(numbers) == 1:
        numbers = numbers * 3
    elif len(numbers) != 3:
        raise ServantPlanError(f"等级请填写 1 个（三个技能相同）或 3 个（用逗号分隔）：{value!r}")
    if any(number < 1 or number > 10 for number in numbers):
        raise ServantPlanError(f"等级必须在 1~10 之间：{value!r}")
    return numbers


def parse_ascension(value: Any) -> int:
    number = _int(value, -1)
    if number < 0 or number > 4:
        raise ServantPlanError(f"灵基再临目标必须是 0~4 的整数：{value!r}")
    return number


def _load_catalog(root: Path) -> tuple[list[dict], dict]:
    path = root / LOCAL_CATALOG
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], {}
    servants = [item for item in data.get("servants") or [] if isinstance(item, dict)]
    class_cn = data.get("class_cn") if isinstance(data.get("class_cn"), dict) else {}
    return servants, class_cn


def resolve_servant(root: Path, query: Any) -> dict:
    """按图鉴编号、从者 ID 或名称（中文/日文）解析从者。"""
    text = _clean(query)
    if not text:
        raise ServantPlanError("请填写从者图鉴编号、从者 ID 或名称。")
    servants, class_cn = _load_catalog(Path(root))
    entries = []
    for item in servants:
        entry = dict(item)
        entry["id"] = _int(item.get("id"))
        if entry["id"] <= 0:
            continue
        entry["collection_no"] = _int(item.get("collection_no")) if item.get("collection_no") is not None else None
        entry["_class_cn"] = class_cn.get(str(item.get("class") or ""), str(item.get("class") or ""))
        entries.append(entry)

    if text.isdigit():
        number = int(text)
        if number >= 10000:
            local = next((item for item in entries if item["id"] == number), None)
            if local is not None:
                return local
            return {"id": number, "collection_no": None, "name": "", "name_jp": "",
                    "_class_cn": "", "rarity": None}
        matched = next((item for item in entries if item.get("collection_no") == number), None)
        if matched is not None:
            return matched
        raise ServantPlanError(
            f"未在随包图鉴中找到编号 {number}。请确认图鉴编号；若是较新的从者，"
            "可直接填写 6 位从者 ID（如 100100）或使用名称。"
        )

    lowered = text.casefold()
    exact = [
        item for item in entries
        if _clean(item.get("name")).casefold() == lowered or _clean(item.get("name_jp")).casefold() == lowered
    ]
    if len(exact) == 1:
        return exact[0]
    partial = [
        item for item in entries
        if lowered in _clean(item.get("name")).casefold() or lowered in _clean(item.get("name_jp")).casefold()
    ]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        examples = "、".join(
            f"{item.get('name') or item.get('name_jp')}（No.{item.get('collection_no') or item['id']}）"
            for item in partial[:6]
        )
        raise ServantPlanError(f"名称「{text}」匹配到多个从者：{examples}。请填写图鉴编号或更完整的名称。")
    names = [str(item.get("name") or item.get("name_jp") or "") for item in entries]
    close = difflib.get_close_matches(text, names, n=3, cutoff=0.3)
    hint = f"相近名称：{'、'.join(close)}" if close else "请检查名称或改用图鉴编号。"
    raise ServantPlanError(f"未找到名称包含「{text}」的从者。{hint}")


def _collect_materials(group_map: dict, targets: list[tuple[str, list[str]]], category: str,
                       groups: list[dict], materials: dict) -> int:
    """按 (阶段标签, [材料键]) 聚合素材与 QP，返回该类的 QP 合计。"""
    total_qp = 0
    for label, keys in targets:
        qp = 0
        items: dict[int, dict] = {}
        for key in keys:
            group = group_map.get(str(key))
            if not isinstance(group, dict):
                continue
            qp += _int(group.get("qp"))
            for entry in group.get("items") or []:
                if not isinstance(entry, dict):
                    continue
                item = entry.get("item") if isinstance(entry.get("item"), dict) else {}
                item_id = _int(item.get("id"))
                amount = _int(entry.get("amount"))
                if item_id <= 0 or amount <= 0:
                    continue
                record = items.setdefault(item_id, {
                    "item_id": item_id,
                    "name": _clean(item.get("name") or f"道具 {item_id}"),
                    "type": _clean(item.get("type") or ""),
                    "amount": 0,
                })
                record["amount"] += amount
        if not items and qp <= 0:
            continue
        item_list = sorted(items.values(), key=lambda row: (row["name"], row["item_id"]))
        groups.append({
            "label": label,
            "category": category,
            "category_label": CATEGORY_LABELS.get(category, category),
            "qp": qp,
            "items": item_list,
        })
        total_qp += qp
        for row in item_list:
            material = materials.setdefault(row["item_id"], {
                "item_id": row["item_id"],
                "name": row["name"],
                "type": row["type"],
                "amount": 0,
                "breakdown": {},
            })
            if row["name"] and material["name"].startswith("道具 "):
                material["name"] = row["name"]
            material["amount"] += row["amount"]
            material["breakdown"][category] = material["breakdown"].get(category, 0) + row["amount"]
    return total_qp


def build_plan(root: str | Path | None = None, servant: Any = "", *, region: str = "CN",
               ascension: Any = 4, skills: Any = "10", append: Any = "1,1,1",
               refresh: bool = False, fetcher: Callable[[str], Any] | None = None) -> dict:
    """计算从者目标养成所需素材、QP 与分阶段明细。"""
    if not run_observer.is_pc():
        raise ServantPlanError("从者素材规划仅支持 PC 端。")
    root = Path(root) if root else project_root()
    region = str(region or "CN").strip().upper()
    if region not in ("CN", "JP"):
        raise ServantPlanError(f"不支持的区服：{region}（仅支持 CN / JP）")
    target_ascension = parse_ascension(ascension)
    target_skills = parse_levels(skills, default="10")
    target_append = parse_levels(append, default="1")

    local = resolve_servant(root, servant)
    servant_id = int(local["id"])
    client = event_planner.AtlasClient(
        root, region, refresh=refresh, fetcher=fetcher,
        cache_dir=root / CACHE_DIR / region,
    )
    try:
        detail = client.get(f"/nice/{region}/servant/{servant_id}", ttl=TTL_SERVANT)
    except event_planner.PlannerError as exc:
        raise ServantPlanError(f"无法获取从者数据（ID {servant_id}）：{exc}") from exc
    if not isinstance(detail, dict):
        raise ServantPlanError(f"从者数据格式异常（ID {servant_id}）。")

    name = _clean(detail.get("name") or local.get("name") or f"从者 {servant_id}", 80)
    name_jp = _clean(detail.get("originalName") or local.get("name_jp") or "", 80)
    class_id = str(detail.get("className") or local.get("class") or "")
    class_cn = local.get("_class_cn") or class_id
    rarity = _int(detail.get("rarity"), _int(local.get("rarity"), 0))
    collection_no = _int(detail.get("collectionNo")) or local.get("collection_no")

    asc_map = detail.get("ascensionMaterials") if isinstance(detail.get("ascensionMaterials"), dict) else {}
    skill_map = detail.get("skillMaterials") if isinstance(detail.get("skillMaterials"), dict) else {}
    append_map = detail.get("appendSkillMaterials") if isinstance(detail.get("appendSkillMaterials"), dict) else {}

    groups: list[dict] = []
    materials: dict[int, dict] = {}
    asc_groups = [(f"灵基再临 {step}→{step + 1}", [str(step)]) for step in range(target_ascension)]
    skill_groups = [
        (f"技能{index} Lv1→{level}", [str(key) for key in range(1, level)])
        for index, level in enumerate(target_skills, start=1) if level > 1
    ]
    append_groups = [
        (f"追加技能{index} Lv1→{level}", [str(key) for key in range(1, level)])
        for index, level in enumerate(target_append, start=1) if level > 1
    ]
    warnings: list[str] = []
    if asc_groups and not asc_map:
        warnings.append("该从者没有灵基再临素材数据（可能无需再临或数据缺失）。")
    if skill_groups and not skill_map:
        warnings.append("该从者没有技能强化素材数据。")
    if append_groups and not append_map:
        warnings.append("该从者没有追加技能素材数据。")

    total_qp = 0
    total_qp += _collect_materials(asc_map, asc_groups, "ascension", groups, materials)
    total_qp += _collect_materials(skill_map, skill_groups, "skill", groups, materials)
    total_qp += _collect_materials(append_map, append_groups, "append", groups, materials)
    for message in client.warnings:
        if message not in warnings:
            warnings.append(message)

    material_rows = []
    for material in materials.values():
        material["type_label"] = ITEM_TYPE_LABELS.get(material["type"], material["type"] or "其他")
        material["breakdown_labels"] = [
            {"category": category, "label": CATEGORY_LABELS.get(category, category), "amount": amount}
            for category, amount in material["breakdown"].items()
        ]
        material_rows.append(material)
    material_rows.sort(key=lambda row: (TYPE_ORDER.get(row["type"], 9), row["type"], row["name"], row["item_id"]))

    detail_rows = []
    for group in groups:
        detail_rows.append({
            "label": group["label"],
            "category": group["category"],
            "category_label": group["category_label"],
            "qp": group["qp"],
            "items": group["items"],
        })

    return {
        "schema_version": 1,
        "tool": "servant_plan",
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "root": str(root),
        "region": region,
        "servant": {
            "id": servant_id,
            "collection_no": collection_no,
            "name": name,
            "name_jp": name_jp,
            "class": class_id,
            "class_cn": class_cn,
            "rarity": rarity,
        },
        "target": {
            "ascension": target_ascension,
            "skills": target_skills,
            "append": target_append,
        },
        "totals": {
            "material_kinds": len(material_rows),
            "material_quantity": sum(row["amount"] for row in material_rows),
            "qp": total_qp,
            "group_count": len(detail_rows),
        },
        "materials": material_rows,
        "details": detail_rows,
        "warnings": warnings,
    }


def format_qp(value: Any) -> str:
    number = _int(value)
    if number >= 100_000_000:
        return f"{number / 100_000_000:.2f} 亿"
    if number >= 10_000:
        return f"{number / 10_000:.0f} 万"
    return str(number)


def summary_text(result: dict) -> str:
    servant = result.get("servant") or {}
    target = result.get("target") or {}
    totals = result.get("totals") or {}
    label = servant.get("name") or f"从者 {servant.get('id')}"
    number = f"No.{servant['collection_no']}" if servant.get("collection_no") else f"ID {servant.get('id')}"
    stars = f"★{servant['rarity']}" if servant.get("rarity") else ""
    lines = [
        f"从者：{label}（{number}，{servant.get('class_cn') or servant.get('class') or '-'} {stars}，{result.get('region')}）",
        f"目标：灵基再临 → {target.get('ascension')}；技能 {'/'.join(map(str, target.get('skills') or []))}；"
        f"追加技能 {'/'.join(map(str, target.get('append') or []))}",
        f"素材：{totals.get('material_kinds', 0)} 种，共 {totals.get('material_quantity', 0)} 件；QP 合计 {format_qp(totals.get('qp', 0))}",
    ]
    for row in (result.get("materials") or [])[:12]:
        lines.append(f"  - {row['name']}（{row['type_label']}）×{row['amount']}")
    if len(result.get("materials") or []) > 12:
        lines.append(f"  …其余 {len(result['materials']) - 12} 种见报告")
    for warning in result.get("warnings") or []:
        lines.append(f"提示：{warning}")
    return "\n".join(lines)


def _render_materials(result: dict) -> str:
    rows = result.get("materials") or []
    if not rows:
        return '<p class="empty">目标无需任何素材（或该从者没有对应素材数据）。</p>'
    html_rows = []
    for row in rows:
        breakdown = "；".join(
            f"{item['label']} ×{item['amount']}" for item in row.get("breakdown_labels") or []
        )
        html_rows.append(
            "<tr>"
            f"<td class='node'>{html.escape(str(row.get('name') or ''))}</td>"
            f"<td class='nowrap muted'>{html.escape(str(row.get('type_label') or ''))}</td>"
            f"<td class='num'><b>{html.escape(str(row.get('amount') or 0))}</b></td>"
            f"<td>{html.escape(breakdown)}</td>"
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table>'
        '<thead><tr><th>素材</th><th>类型</th><th>数量</th><th>用途</th></tr></thead>'
        f"<tbody>{''.join(html_rows)}</tbody></table></div>"
    )


def _render_details(result: dict) -> str:
    rows = result.get("details") or []
    if not rows:
        return '<p class="empty">没有需要计算的养成阶段。</p>'
    html_rows = []
    for row in rows:
        items = "、".join(f"{html.escape(str(item.get('name') or ''))}×{item.get('amount', 0)}" for item in row.get("items") or [])
        if len(items) > 240:
            items = items[:240] + "…"
        items_html = items or '<span class="muted">-</span>'
        html_rows.append(
            "<tr>"
            f"<td class='node'>{html.escape(str(row.get('label') or ''))}</td>"
            f"<td class='nowrap muted'>{html.escape(str(row.get('category_label') or ''))}</td>"
            f"<td class='num'>{html.escape(format_qp(row.get('qp', 0)))}</td>"
            f"<td>{items_html}</td>"
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table>'
        '<thead><tr><th>阶段</th><th>类别</th><th>QP</th><th>所需素材</th></tr></thead>'
        f"<tbody>{''.join(html_rows)}</tbody></table></div>"
    )


_REPORT_CSS = """
:root { color-scheme: light dark; --bg:#f5f7fb; --panel:#fff; --text:#172033; --muted:#6b768a; --line:#e3e8f0; --accent:#2457d6; --warn:#8a5a00; --warn-bg:#fff4db; --ok:#167a45; --ok-bg:#e7f6ed; }
@media (prefers-color-scheme: dark) { :root { --bg:#111827; --panel:#1b2435; --text:#e8eefb; --muted:#9aa7bd; --line:#334155; --accent:#7aa2ff; --warn:#ffd27a; --warn-bg:#3a2c12; --ok:#7ee2a8; --ok-bg:#123524; } }
* { box-sizing:border-box; }
body { margin:0; padding:24px; background:var(--bg); color:var(--text); font-family:"Segoe UI","Microsoft YaHei",system-ui,sans-serif; line-height:1.5; }
main { max-width:1120px; margin:0 auto; }
header { display:flex; align-items:flex-start; justify-content:space-between; gap:16px; margin-bottom:18px; }
h1 { margin:0; font-size:24px; }
h2 { font-size:15px; margin:0; padding:12px 16px; border-bottom:1px solid var(--line); }
.meta { color:var(--muted); font-size:13px; margin-top:4px; word-break:break-word; }
.cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; margin-bottom:18px; }
.card { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:14px 16px; }
.card .k { color:var(--muted); font-size:12px; }
.card .v { font-size:22px; font-weight:650; margin-top:2px; }
section { background:var(--panel); border:1px solid var(--line); border-radius:10px; margin-bottom:18px; overflow:hidden; }
ul.warnings { margin:0; padding:12px 16px 12px 30px; font-size:13px; color:var(--warn); }
.table-wrap { overflow-x:auto; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th, td { text-align:left; padding:9px 12px; border-bottom:1px solid var(--line); vertical-align:top; }
th { color:var(--muted); font-weight:600; white-space:nowrap; background:var(--bg); }
tr:last-child td { border-bottom:none; }
td.node { font-weight:600; word-break:break-word; }
td.nowrap { white-space:nowrap; }
td.num { white-space:nowrap; text-align:right; }
.muted { color:var(--muted); }
.empty { text-align:center; color:var(--muted); padding:26px 16px; margin:0; }
footer { color:var(--muted); font-size:12px; padding:4px 2px; }
code { font-family:Consolas,monospace; }
"""


def render_html(result: dict) -> str:
    servant = result.get("servant") or {}
    target = result.get("target") or {}
    totals = result.get("totals") or {}
    name = html.escape(str(servant.get("name") or "-"))
    number = f"No.{servant['collection_no']}" if servant.get("collection_no") else f"ID {servant.get('id')}"
    stars = f"★{servant['rarity']}" if servant.get("rarity") else ""
    target_text = (
        f"灵基再临 → {target.get('ascension')}；"
        f"技能 {'/'.join(map(str, target.get('skills') or []))}；"
        f"追加技能 {'/'.join(map(str, target.get('append') or []))}"
    )
    cards = [
        ("素材种类", str(totals.get("material_kinds", 0))),
        ("素材总数", str(totals.get("material_quantity", 0))),
        ("QP 合计", format_qp(totals.get("qp", 0))),
        ("计算阶段", str(totals.get("group_count", 0))),
    ]
    cards_html = "".join(
        f'<div class="card"><div class="k">{html.escape(label)}</div><div class="v">{html.escape(value)}</div></div>'
        for label, value in cards
    )
    warnings = result.get("warnings") or []
    warnings_html = ""
    if warnings:
        items = "".join(f"<li>{html.escape(str(item))}</li>" for item in warnings)
        warnings_html = f'<section><h2>提示</h2><ul class="warnings">{items}</ul></section>'
    generated = html.escape(str(result.get("generated_at") or ""))
    region = html.escape(str(result.get("region") or ""))
    name_jp = html.escape(str(servant.get("name_jp") or ""))
    class_text = html.escape(str(servant.get("class_cn") or servant.get("class") or "-"))
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MaaFgo 从者养成素材规划</title>
<style>{_REPORT_CSS}</style>
</head>
<body>
<main>
<header>
  <div>
    <h1>MaaFgo 从者养成素材规划 <span class="muted" style="font-size:13px;font-weight:400">PC 端</span></h1>
    <div class="meta">从者：<b>{name}</b>（{html.escape(number)}，{class_text} {html.escape(stars)}，{region}）{f"　原名：{name_jp}" if name_jp else ""}</div>
    <div class="meta">目标：{html.escape(target_text)}</div>
    <div class="meta">生成时间：{generated}　数据源：Atlas Academy（api.atlas.chaldea.center）</div>
  </div>
  <button type="button" onclick="location.reload()" style="border:1px solid var(--line);background:var(--panel);color:var(--text);border-radius:8px;padding:8px 14px;cursor:pointer">刷新</button>
</header>
<div class="cards">{cards_html}</div>
{warnings_html}
<section>
  <h2>素材清单（{totals.get('material_kinds', 0)} 种 · 共 {totals.get('material_quantity', 0)} 件）</h2>
  {_render_materials(result)}
</section>
<section>
  <h2>计算明细</h2>
  {_render_details(result)}
</section>
<footer>仅按目标等级计算所需素材与 QP：不读取游戏库存、不自动强化、不连接设备。素材与 QP 数据来自 Atlas 从者详情，国日服进度可能不同，请以游戏内为准；报告与缓存仅保存在本机。</footer>
</main>
</body>
</html>
"""


def write_plan_report(result: dict, root: str | Path | None = None,
                      output: str | Path | None = None) -> dict:
    if not run_observer.is_pc():
        raise ServantPlanError("从者素材规划仅支持 PC 端。")
    root = Path(root) if root else project_root()
    out_path = Path(output) if output else root / REPORT_DIR / "report.html"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    json_path = out_path.parent / "report.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    out_path.write_text(render_html(result), encoding="utf-8")
    return {"html_path": out_path, "json_path": json_path, "out_dir": out_path.parent}
