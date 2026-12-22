"""PC 端活动商店与素材规划：读取 Atlas 活动商店/关卡掉落，计算搬空货币与最省 AP 刷取方案。

只读规划，不连接游戏、不自动兑换、不写游戏数据；仅 PC 端可用。
数据源为 Atlas Academy 镜像（api.atlas.chaldea.center），结果缓存在本地 config/Reports 下。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import difflib
import hashlib
import html
import json
import math
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import run_observer

ATLAS_URL = "https://api.atlas.chaldea.center"
REPORT_DIR = Path("config") / "Reports" / "event_planner"
CACHE_DIR = REPORT_DIR / "cache"
TTL_EVENTS = 6 * 3600
TTL_DETAIL = 6 * 3600
TTL_QUEST = 12 * 3600
TTL_ITEM = 7 * 86400
HTTP_TIMEOUT = 12
MAX_BYTES = 12 * 1024 * 1024
MAX_EVENT_CANDIDATES = 8
FOCUS_SPLIT = re.compile(r"[,，;；\r\n]+")
WHITESPACE = re.compile(r"\s+")
NON_MATERIAL_TYPES = {"eventPoint", "eventItem"}

PURCHASE_TYPE_LABELS = {
    "item": "道具",
    "servant": "从者",
    "equip": "礼装",
    "servantEquip": "礼装",
    "costumeRelease": "灵衣",
    "commandCode": "指令纹章",
    "eventSvtJoin": "活动从者加入",
    "eventSvtGet": "活动从者获得",
    "eventFactory": "活动设施",
    "assist": "助战",
    "lotteryShop": "兑换",
    "setItem": "组合道具",
    "partsSkill": "附加技能",
    "kiaraPunisherReset": "重置",
}


class PlannerError(ValueError):
    """活动规划的可展示错误。"""


def project_root() -> Path:
    return run_observer.project_root()


def split_focus(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = [value]
    else:
        items = list(value)
    tokens: list[str] = []
    for item in items:
        if item is None:
            continue
        tokens.extend(part.strip() for part in FOCUS_SPLIT.split(str(item)) if part.strip())
    seen: set[str] = set()
    result: list[str] = []
    for token in tokens:
        key = token.casefold()
        if key not in seen:
            seen.add(key)
            result.append(token)
    return result


def _clean(value: Any, limit: int = 300) -> str:
    if value is None:
        return ""
    text = WHITESPACE.sub(" ", str(value)).strip()
    return text[:limit]


def _int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _fmt_time(ts: Any) -> str:
    if not isinstance(ts, (int, float)) or ts <= 0:
        return "-"
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return "-"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_get_json(url: str, timeout: float = HTTP_TIMEOUT):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "api.atlas.chaldea.center" or parsed.port not in (None, 443):
        raise PlannerError(f"拒绝访问非 Atlas 镜像地址：{url}")
    request = Request(url, headers={
        "User-Agent": "MaaFGO-EventPlanner/1.0",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    })
    opener = build_opener(_NoRedirect())
    with opener.open(request, timeout=timeout) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise PlannerError("Atlas 返回的数据超过大小限制")
    return json.loads(raw.decode("utf-8"))


class AtlasClient:
    """带本地缓存与失败回退的 Atlas 只读客户端。"""

    def __init__(self, root: Path, region: str, *, refresh: bool = False,
                 now: float | None = None, fetcher: Callable[[str], Any] | None = None,
                 cache_dir: Path | None = None):
        self.root = Path(root)
        self.region = region.upper()
        self.refresh = bool(refresh)
        self.now = float(now) if now is not None else time.time()
        self.wall_now = time.time()
        self.fetcher = fetcher or _http_get_json
        self.cache_dir = Path(cache_dir) if cache_dir is not None else self.root / CACHE_DIR / self.region
        self.warnings: list[str] = []
        self._lock = threading.Lock()
        self._warning_keys: set[str] = set()

    def _warn(self, message: str) -> None:
        with self._lock:
            if message not in self._warning_keys:
                self._warning_keys.add(message)
                self.warnings.append(message)

    def _cache_path(self, url: str) -> Path:
        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
        return self.cache_dir / f"{digest}.json"

    def get(self, path: str, *, ttl: float):
        if not path.startswith("/"):
            raise PlannerError(f"无效的 Atlas 路径：{path}")
        url = ATLAS_URL + path
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname != "api.atlas.chaldea.center":
            raise PlannerError(f"拒绝访问非 Atlas 镜像地址：{url}")
        cache_file = self._cache_path(url)
        stale = None
        with self._lock:
            if cache_file.is_file():
                try:
                    cached = json.loads(cache_file.read_text(encoding="utf-8"))
                    age = self.wall_now - cache_file.stat().st_mtime
                    if not self.refresh and age <= ttl:
                        return cached
                    stale = cached
                except (OSError, ValueError):
                    stale = None
        try:
            data = self.fetcher(url)
        except Exception as exc:
            if stale is not None:
                self._warn(f"联网获取失败，已使用本地缓存：{path}（{exc}）")
                return stale
            raise PlannerError(f"无法获取活动数据：{path}（{exc}）") from exc
        with self._lock:
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                temp = cache_file.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
                temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                os.replace(temp, cache_file)
            except OSError:
                pass
        return data


def _map_concurrent(func: Callable[[Any], Any], items: Iterable[Any], workers: int = 6) -> list[Any]:
    values = list(items)
    if not values:
        return []
    if len(values) == 1 or workers <= 1:
        return [func(value) for value in values]
    with ThreadPoolExecutor(max_workers=min(workers, len(values))) as pool:
        return list(pool.map(func, values))


def _is_active(event: dict, now: float) -> bool:
    started = _int(event.get("startedAt"))
    ended = _int(event.get("endedAt"))
    return started <= now < ended


def _is_permanent(event: dict) -> bool:
    started = _int(event.get("startedAt"))
    ended = _int(event.get("endedAt"))
    return started > 0 and ended - started > 365 * 86400


def _event_info(basic: dict, detail: dict | None, now: float) -> dict:
    detail = detail if isinstance(detail, dict) else {}
    event_id = _int(basic.get("id") or detail.get("id"))
    name = _clean(detail.get("name") or basic.get("name") or f"活动 {event_id}")
    started = _int(detail.get("startedAt") or basic.get("startedAt"))
    ended = _int(detail.get("endedAt") or basic.get("endedAt"))
    active = started <= now < ended
    permanent = _is_permanent({"startedAt": started, "endedAt": ended})
    remaining = None
    if active and ended > now:
        remaining = round((ended - now) / 86400, 1)
    return {
        "id": event_id,
        "name": name,
        "type": _clean(detail.get("type") or basic.get("type") or ""),
        "started_at": started or None,
        "ended_at": ended or None,
        "started": _fmt_time(started),
        "ended": _fmt_time(ended),
        "active": active,
        "permanent": permanent,
        "remaining_days": remaining,
        "war_ids": [_int(x) for x in (detail.get("warIds") or basic.get("warIds") or []) if _int(x)],
    }


def extract_shop(event_data: dict) -> tuple[list[dict], dict]:
    """把活动详情中的商店条目规范化为可计算结构。"""
    entries: list[dict] = []
    ignored_infinite = 0
    ignored_other = 0
    for raw in event_data.get("shop") or []:
        if not isinstance(raw, dict):
            continue
        cost = raw.get("cost") if isinstance(raw.get("cost"), dict) else {}
        item = cost.get("item") if isinstance(cost.get("item"), dict) else {}
        amount = _int(cost.get("amount"))
        item_id = _int(item.get("id"))
        if item_id <= 0 or amount <= 0:
            continue
        if str(item.get("type") or "") != "eventItem":
            ignored_other += 1
            continue
        limit = _int(raw.get("limitNum"))
        if limit <= 0:
            ignored_infinite += 1
            continue
        set_num = max(_int(raw.get("setNum")), 1)
        purchase_type = _clean(raw.get("purchaseType") or "")
        entries.append({
            "id": _int(raw.get("id")),
            "name": _clean(raw.get("name") or item.get("name") or f"商品 {raw.get('id', '')}"),
            "detail": _clean(raw.get("detail") or "", 160),
            "purchase_type": purchase_type,
            "purchase_type_label": PURCHASE_TYPE_LABELS.get(purchase_type, purchase_type or "其他"),
            "cost_item_id": item_id,
            "cost_item_name": _clean(item.get("name") or item_id),
            "cost_amount": amount,
            "limit": limit,
            "set_num": set_num,
            "total_cost": amount * limit,
            "priority": _int(raw.get("priority")),
        })
    return entries, {"ignored_infinite": ignored_infinite, "ignored_other": ignored_other}


def _has_planable_shop(detail: dict) -> bool:
    entries, _meta = extract_shop(detail)
    return bool(entries)


def _fetch_event_detail(client: AtlasClient, region: str, event_id: int) -> dict:
    data = client.get(f"/nice/{region}/event/{event_id}", ttl=TTL_DETAIL)
    if not isinstance(data, dict):
        raise PlannerError("活动详情格式异常")
    return data


def select_event(events: list, query: str, client: AtlasClient, region: str, now: float) -> tuple[dict, dict]:
    """按 ID/名称选择活动；留空时自动选择进行中且带商店的活动。"""
    items = [item for item in events if isinstance(item, dict) and _int(item.get("id"))]
    text = str(query or "").strip()
    if text:
        if text.isdigit():
            event_id = int(text)
            basic = next((item for item in items if _int(item.get("id")) == event_id), None)
            if basic is None:
                basic = {"id": event_id}
            detail = _fetch_event_detail(client, region, event_id)
            return basic, detail
        needle = text.casefold()
        matches = [
            item for item in items
            if needle in _clean(item.get("name") or "").casefold()
            or needle in _clean(item.get("shortName") or "").casefold()
        ]
        if matches:
            chosen = max(matches, key=lambda item: (1 if _is_active(item, now) else 0, _int(item.get("startedAt"))))
            return chosen, _fetch_event_detail(client, region, _int(chosen.get("id")))
        active = sorted(
            (item for item in items if _is_active(item, now) and item.get("warIds")),
            key=lambda item: _int(item.get("startedAt")), reverse=True,
        )[:5]
        hints = "、".join(f"{_clean(item.get('name'))[:28]}（{_int(item.get('id'))}）" for item in active)
        raise PlannerError(
            f"未找到名称包含「{text}」的活动。"
            + (f"当前进行中的活动：{hints}。" if hints else "可用 --list-events 查看活动列表。")
        )

    candidates = sorted(
        (item for item in items if _is_active(item, now) and item.get("warIds")),
        key=lambda item: _int(item.get("startedAt")), reverse=True,
    )
    for basic in candidates[:MAX_EVENT_CANDIDATES]:
        try:
            detail = _fetch_event_detail(client, region, _int(basic.get("id")))
        except PlannerError:
            continue
        if _has_planable_shop(detail):
            return basic, detail
    active_hints = "、".join(
        f"{_clean(item.get('name'))[:28]}（{_int(item.get('id'))}）" for item in candidates[:5]
    )
    raise PlannerError(
        "当前没有找到进行中且带活动兑换商店的活动。"
        "请在「活动」中填写活动 ID 或名称关键词，或用 --list-events 查看活动列表。"
        + (f"进行中活动：{active_hints}。" if active_hints else "")
    )


def _collect_quests(event_data: dict, client: AtlasClient, region: str, warnings: list[str]) -> list[dict]:
    quests: list[dict] = []
    seen: set[int] = set()
    for war_id in event_data.get("warIds") or []:
        war_id_int = _int(war_id)
        if war_id_int <= 0:
            continue
        try:
            war = client.get(f"/nice/{region}/war/{war_id_int}", ttl=TTL_DETAIL)
        except PlannerError as exc:
            warnings.append(f"无法读取活动地图 {war_id_int}：{exc}")
            continue
        if not isinstance(war, dict):
            continue
        for spot in war.get("spots") or []:
            if not isinstance(spot, dict):
                continue
            for quest in spot.get("quests") or []:
                if not isinstance(quest, dict) or quest.get("type") != "event":
                    continue
                quest_id = _int(quest.get("id"))
                ap = _int(quest.get("consume"))
                if quest_id <= 0 or ap <= 0 or quest_id in seen:
                    continue
                flags = [str(flag) for flag in (quest.get("flags") or [])]
                if "noBattle" in flags:
                    continue
                if quest.get("consumeItem"):
                    # 需要消耗活动道具才能挑战的关卡不适合作为 AP 刷取推荐。
                    continue
                if str(quest.get("consumeType") or "ap") != "ap":
                    continue
                seen.add(quest_id)
                quests.append({
                    "id": quest_id,
                    "name": _clean(quest.get("name") or f"关卡 {quest_id}"),
                    "ap": ap,
                    "war_id": war_id_int,
                    "spot": _clean(spot.get("name") or ""),
                    "after_clear": str(quest.get("afterClear") or ""),
                    "flags": flags,
                })
    return quests


def _normalize_drops(raw_drops: Any) -> tuple[dict[int, float], int]:
    drops: dict[int, float] = {}
    sample_runs = 0
    for drop in raw_drops or []:
        if not isinstance(drop, dict):
            continue
        if str(drop.get("type") or "") == "servant":
            continue
        item_id = _int(drop.get("objectId"))
        if item_id <= 0:
            continue
        runs = _int(drop.get("runs"))
        if runs > sample_runs:
            sample_runs = runs
        num = max(_int(drop.get("num"), 1), 1)
        expected = drop.get("dropExpected")
        if not isinstance(expected, (int, float)) or expected <= 0:
            drop_count = drop.get("dropCount")
            if isinstance(drop_count, (int, float)) and runs > 0:
                expected = float(drop_count) / runs
            else:
                expected = 0.0
        quantity = float(expected) * num
        if quantity > 0:
            drops[item_id] = drops.get(item_id, 0.0) + quantity
    return drops, sample_runs


def _fetch_quest_drops(client: AtlasClient, region: str, quest: dict) -> dict:
    data = None
    drops: list = []
    fallback = False
    try:
        response = client.get(f"/nice/{region}/quest/{quest['id']}/1", ttl=TTL_QUEST)
        if isinstance(response, dict):
            data = response
            drops = response.get("drops") or []
    except PlannerError:
        data = None
    if region == "CN" and not drops:
        try:
            jp = client.get(f"/nice/JP/quest/{quest['id']}/1", ttl=TTL_QUEST)
            if isinstance(jp, dict) and jp.get("drops"):
                drops = jp.get("drops") or []
                fallback = True
        except PlannerError:
            pass
    normalized, sample_runs = _normalize_drops(drops)
    return {"drops": normalized, "sample_runs": sample_runs, "fallback_to_jp": fallback}


def _fetch_item_info(client: AtlasClient, region: str, item_id: int) -> dict:
    regions = [region, "JP"] if region == "CN" else [region]
    for attempt_region in regions:
        try:
            data = client.get(f"/nice/{attempt_region}/item/{item_id}", ttl=TTL_ITEM)
        except PlannerError:
            continue
        if isinstance(data, dict) and data.get("name"):
            return {
                "id": item_id,
                "name": _clean(data.get("name")),
                "type": _clean(data.get("type") or ""),
            }
    return {"id": item_id, "name": f"道具 {item_id}", "type": ""}


def _append_warning(warnings: list[str], message: str) -> None:
    if message and message not in warnings:
        warnings.append(message)


def build_plan(root: str | Path | None = None, *, region: str = "CN", event: str = "",
               focus: str = "", refresh: bool = False, now: float | None = None,
               fetcher: Callable[[str], Any] | None = None) -> dict:
    """读取活动数据并生成活动商店/素材规划结果。"""
    if not run_observer.is_pc():
        raise PlannerError("活动商店规划仅支持 PC 端。")
    root = Path(root) if root else project_root()
    region = str(region or "CN").strip().upper()
    if region not in ("CN", "JP"):
        raise PlannerError(f"不支持的区服：{region}（仅支持 CN / JP）")
    now_ts = float(now) if now is not None else time.time()
    client = AtlasClient(root, region, refresh=refresh, now=now_ts, fetcher=fetcher)
    warnings: list[str] = []

    events = client.get(f"/export/{region}/basic_event.json", ttl=TTL_EVENTS)
    if not isinstance(events, list):
        raise PlannerError("Atlas 活动列表格式异常。")
    basic, event_data = select_event(events, event, client, region, now_ts)
    event_info = _event_info(basic, event_data, now_ts)

    shop_all, shop_meta = extract_shop(event_data)
    if not shop_all:
        raise PlannerError(f"活动「{event_info['name']}」没有可规划的活动兑换商店。")
    if shop_meta["ignored_infinite"]:
        _append_warning(warnings, f"已忽略 {shop_meta['ignored_infinite']} 个无限兑换条目（例如 QP 兑换）。")
    if shop_meta["ignored_other"]:
        _append_warning(warnings, f"已忽略 {shop_meta['ignored_other']} 个非活动兑换道具商店条目。")

    focus_tokens = split_focus(focus)
    if focus_tokens:
        lowered = [token.casefold() for token in focus_tokens]
        shop = [
            entry for entry in shop_all
            if any(token in f"{entry['name']} {entry['detail']}".casefold() for token in lowered)
        ]
        if not shop:
            names = [entry["name"] for entry in shop_all]
            close: list[str] = []
            for token in focus_tokens:
                close.extend(difflib.get_close_matches(token, names, n=3, cutoff=0.3))
            hint = "相近条目：" + "、".join(dict.fromkeys(close)) if close else "示例条目：" + "、".join(dict.fromkeys(names[:6]))
            raise PlannerError(f"活动商店中没有匹配「{'、'.join(focus_tokens)}」的条目。{hint}")
        _append_warning(
            warnings,
            f"已按目标关键词筛选：显示 {len(shop)} / {len(shop_all)} 条商店条目，所需货币仅统计筛选后的条目。",
        )
    else:
        shop = list(shop_all)

    currency_totals: dict[int, dict] = {}
    for entry in shop:
        currency_id = entry["cost_item_id"]
        record = currency_totals.setdefault(currency_id, {
            "item_id": currency_id,
            "name": entry["cost_item_name"],
            "needed": 0,
            "entries": 0,
        })
        record["needed"] += entry["total_cost"]
        record["entries"] += 1

    quests = _collect_quests(event_data, client, region, warnings)
    missing_drop_quests = 0
    fallback_quests = 0
    if quests:
        results = _map_concurrent(lambda q: _fetch_quest_drops(client, region, q), quests)
        for quest, result in zip(quests, results):
            quest["drops"] = result["drops"]
            quest["sample_runs"] = result["sample_runs"]
            quest["fallback_to_jp"] = result["fallback_to_jp"]
            if not result["drops"]:
                missing_drop_quests += 1
            if result["fallback_to_jp"]:
                fallback_quests += 1
    else:
        _append_warning(warnings, "没有找到可重复挑战的活动关卡，无法计算刷取 AP。")
    if missing_drop_quests:
        _append_warning(warnings, f"{missing_drop_quests} 个活动关卡没有可用掉落数据，未计入刷取推荐。")
    if fallback_quests:
        _append_warning(
            warnings,
            f"{fallback_quests} 个国服关卡缺少掉落率统计，已回退使用日服同期关卡掉落数据。",
        )

    currency_ids = set(currency_totals)
    material_ids = sorted({
        item_id for quest in quests for item_id in quest.get("drops", {})
        if item_id not in currency_ids
    })
    item_infos: dict[int, dict] = {}
    if material_ids:
        infos = _map_concurrent(lambda item_id: _fetch_item_info(client, region, item_id), material_ids)
        item_infos = {info["id"]: info for info in infos}
        material_ids = [
            item_id for item_id in material_ids
            if (item_infos.get(item_id) or {}).get("type") not in NON_MATERIAL_TYPES
        ]

    currency_plan: list[dict] = []
    for currency_id, record in currency_totals.items():
        needed = record["needed"]
        best = None
        for quest in quests:
            expected = float(quest.get("drops", {}).get(currency_id, 0.0))
            if expected <= 0:
                continue
            key = (expected / quest["ap"], expected, -quest["ap"])
            if best is None or key > best[0]:
                best = (key, quest, expected)
        if best is None:
            currency_plan.append({
                "item_id": currency_id,
                "name": record["name"],
                "needed": needed,
                "entries": record["entries"],
                "quest_id": None,
                "quest_name": "",
                "ap": None,
                "expected_per_run": 0.0,
                "runs": None,
                "total_ap": None,
                "sample_runs": 0,
                "fallback_to_jp": False,
            })
            _append_warning(warnings, f"货币「{record['name']}」没有对应的活动关卡掉落数据，无法估算刷取 AP。")
            continue
        _key, quest, expected = best
        runs = int(math.ceil(needed / expected)) if needed > 0 else 0
        currency_plan.append({
            "item_id": currency_id,
            "name": record["name"],
            "needed": needed,
            "entries": record["entries"],
            "quest_id": quest["id"],
            "quest_name": quest["name"],
            "ap": quest["ap"],
            "expected_per_run": round(expected, 4),
            "runs": runs,
            "total_ap": runs * quest["ap"],
            "sample_runs": quest["sample_runs"],
            "fallback_to_jp": quest["fallback_to_jp"],
        })

    groups: dict[int, dict] = {}
    for row in currency_plan:
        if not row["quest_id"]:
            continue
        group = groups.setdefault(row["quest_id"], {
            "quest_id": row["quest_id"],
            "quest_name": row["quest_name"],
            "ap": row["ap"],
            "sample_runs": row["sample_runs"],
            "fallback_to_jp": row["fallback_to_jp"],
            "currencies": [],
            "runs": 0,
        })
        group["currencies"].append({
            "item_id": row["item_id"],
            "name": row["name"],
            "needed": row["needed"],
            "expected_per_run": row["expected_per_run"],
            "runs": row["runs"],
        })
        group["runs"] = max(group["runs"], row["runs"])
    farm_plan = []
    for group in sorted(groups.values(), key=lambda item: item["quest_id"]):
        group["total_ap"] = group["runs"] * group["ap"]
        farm_plan.append(group)

    drop_rows: list[dict] = []
    for item_id in material_ids:
        candidates = []
        for quest in quests:
            expected = float(quest.get("drops", {}).get(item_id, 0.0))
            if expected > 0:
                candidates.append((quest["ap"] / expected, expected, quest))
        if not candidates:
            continue
        candidates.sort(key=lambda item: (item[0], item[2]["ap"], item[2]["id"]))
        rate, expected, quest = candidates[0]
        info = item_infos.get(item_id, {"id": item_id, "name": f"道具 {item_id}", "type": ""})
        drop_rows.append({
            "item_id": item_id,
            "name": info.get("name") or f"道具 {item_id}",
            "type": info.get("type") or "",
            "best_quest_id": quest["id"],
            "best_quest_name": quest["name"],
            "ap": quest["ap"],
            "expected_per_run": round(expected, 4),
            "ap_per_item": round(quest["ap"] / expected, 2),
            "sample_runs": quest["sample_runs"],
            "quest_count": len(candidates),
            "fallback_to_jp": quest["fallback_to_jp"],
        })
    drop_rows.sort(key=lambda row: (row["ap_per_item"], row["ap"], row["name"]))
    _append_warning(
        warnings,
        "预计 AP 仅按关卡掉落期望计算，未计入活动点数/任务/首通奖励、活动加成与礼装加成。",
    )
    for message in client.warnings:
        _append_warning(warnings, message)

    estimated_ap = sum(group["total_ap"] for group in farm_plan)
    estimated_runs = sum(group["runs"] for group in farm_plan)
    return {
        "schema_version": 1,
        "tool": "event_planner",
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "root": str(root),
        "region": region,
        "event": event_info,
        "focus": focus_tokens,
        "totals": {
            "shop_items_total": len(shop_all),
            "shop_items_selected": len(shop),
            "currency_count": len(currency_totals),
            "currencies": [
                {"item_id": currency_id, "name": record["name"], "needed": record["needed"]}
                for currency_id, record in currency_totals.items()
            ],
            "estimated_ap": estimated_ap,
            "estimated_runs": estimated_runs,
            "quest_count": len(quests),
            "material_count": len(drop_rows),
        },
        "currencies": currency_plan,
        "farm_plan": farm_plan,
        "shop": shop,
        "drops": drop_rows,
        "warnings": warnings,
    }


def list_events(root: str | Path | None = None, *, region: str = "CN", refresh: bool = False,
                now: float | None = None, fetcher: Callable[[str], Any] | None = None) -> dict:
    """列出进行中与近期带关卡的活动，便于手动选择活动 ID。"""
    if not run_observer.is_pc():
        raise PlannerError("活动商店规划仅支持 PC 端。")
    root = Path(root) if root else project_root()
    region = str(region or "CN").strip().upper()
    if region not in ("CN", "JP"):
        raise PlannerError(f"不支持的区服：{region}（仅支持 CN / JP）")
    now_ts = float(now) if now is not None else time.time()
    client = AtlasClient(root, region, refresh=refresh, now=now_ts, fetcher=fetcher)
    events = client.get(f"/export/{region}/basic_event.json", ttl=TTL_EVENTS)
    if not isinstance(events, list):
        raise PlannerError("Atlas 活动列表格式异常。")
    rows = []
    for item in events:
        if not isinstance(item, dict) or not _int(item.get("id")) or not item.get("warIds"):
            continue
        info = _event_info(item, None, now_ts)
        if info["permanent"]:
            continue
        rows.append(info)
    active = sorted((item for item in rows if item["active"]), key=lambda item: item.get("started_at") or 0, reverse=True)
    others = sorted((item for item in rows if not item["active"]), key=lambda item: item.get("started_at") or 0, reverse=True)[:15]
    return {
        "schema_version": 1,
        "region": region,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "events": active + others,
        "warnings": list(client.warnings),
    }


def summary_text(result: dict) -> str:
    event = result.get("event") or {}
    totals = result.get("totals") or {}
    lines = []
    state = "进行中" if event.get("active") else ("常驻" if event.get("permanent") else "已结束/未开始")
    extra = ""
    if event.get("remaining_days") is not None:
        extra = f"，剩余约 {event['remaining_days']:g} 天"
    lines.append(
        f"活动：{event.get('name') or '-'}（{result.get('region', '-')}，{state}{extra}；"
        f"{event.get('started', '-')} ~ {event.get('ended', '-')}）"
    )
    selected = totals.get("shop_items_selected", 0)
    total = totals.get("shop_items_total", 0)
    shop_text = f"{selected} / {total} 条（已按目标筛选）" if result.get("focus") else f"{total} 条"
    lines.append(f"活动商店：{shop_text}")
    currencies = totals.get("currencies") or []
    if currencies:
        lines.append("所需货币：" + "、".join(f"{item['name']} {item['needed']}" for item in currencies))
    farm_plan = result.get("farm_plan") or []
    if farm_plan:
        merge_note = "多货币共用副本按最大次数合并" if len(currencies) > 1 else "按最优副本计算"
        lines.append(
            f"预计总 AP：{totals.get('estimated_ap', 0)}（{totals.get('estimated_runs', 0)} 次，{merge_note}）"
        )
        for group in farm_plan:
            parts = "；".join(
                f"{row['name']} 需 {row['needed']}，{row['expected_per_run']:.2f}/次 → {row['runs']} 次"
                for row in group.get("currencies", [])
            )
            lines.append(
                f"  - {group['quest_name']}（AP {group['ap']}）× {group['runs']} 次 = {group['total_ap']} AP"
                + (f"：{parts}" if parts else "")
            )
    else:
        lines.append("暂无可计算的刷取方案（缺少活动关卡或掉落数据）。")
    drops = result.get("drops") or []
    if drops:
        lines.append(f"素材掉落：{len(drops)} 项有掉落期望（详见报告）")
    for warning in result.get("warnings") or []:
        lines.append(f"提示：{warning}")
    return "\n".join(lines)


def _format_num(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "-"
    if number.is_integer():
        return f"{int(number)}"
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _render_warning_html(result: dict) -> str:
    warnings = result.get("warnings") or []
    if not warnings:
        return ""
    items = "".join(f"<li>{html.escape(str(item))}</li>" for item in warnings)
    return f'<section><h2>提示</h2><ul class="warnings">{items}</ul></section>'


def _render_farm_plan(result: dict) -> str:
    farm_plan = result.get("farm_plan") or []
    currencies = result.get("currencies") or []
    if not farm_plan:
        return '<p class="empty">暂无可计算的刷取方案：活动没有可重复挑战的关卡，或缺少对应掉落数据。</p>'
    rows = []
    for group in farm_plan:
        parts = []
        for row in group.get("currencies", []):
            parts.append(
                f"{html.escape(str(row['name']))}：需 {html.escape(_format_num(row['needed']))}，"
                f"期望 {html.escape(_format_num(row['expected_per_run']))}/次 → {html.escape(str(row['runs']))} 次"
            )
        search = " ".join(str(row.get("name") or "") for row in group.get("currencies", []))
        sample = f"{group['sample_runs']} 次" if group.get("sample_runs") else "-"
        if group.get("fallback_to_jp"):
            sample += "（日服数据）"
        rows.append(
            f'<tr data-search="{html.escape((group.get("quest_name", "") + " " + search).lower(), quote=True)}">'
            f'<td class="node">{html.escape(str(group.get("quest_name") or ""))}</td>'
            f'<td class="num">{html.escape(str(group.get("ap") or ""))}</td>'
            f'<td class="num">{html.escape(str(group.get("runs") or ""))}</td>'
            f'<td class="num"><b>{html.escape(str(group.get("total_ap") or ""))}</b></td>'
            f'<td>{"<br>".join(parts)}</td>'
            f'<td class="num muted">{html.escape(sample)}</td>'
            "</tr>"
        )
    missing = [row for row in currencies if not row.get("quest_id")]
    missing_html = ""
    if missing:
        items = "；".join(f"{html.escape(str(row['name']))}（无掉落数据）" for row in missing)
        missing_html = f'<p class="muted note">无法估算：{items}</p>'
    totals = result.get("totals") or {}
    return (
        '<div class="table-wrap"><table>'
        '<thead><tr><th>推荐副本</th><th>AP / 次</th><th>预计次数</th><th>预计 AP</th>'
        '<th>对应货币</th><th>掉落样本</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody>'
        '</table></div>'
        f'<p class="total-line">合计：<b>{html.escape(str(totals.get("estimated_runs", 0)))}</b> 次 · '
        f'<b>{html.escape(str(totals.get("estimated_ap", 0)))}</b> AP'
        '<span class="muted">（同一副本同时掉落多种所需货币时，按所需次数最大值合并计算）</span></p>'
        f'{missing_html}'
    )


def _render_shop(shop: list[dict]) -> str:
    if not shop:
        return '<p class="empty">没有可显示的商店条目。</p>'
    rows = []
    for entry in shop:
        search = f"{entry.get('name', '')} {entry.get('detail', '')} {entry.get('cost_item_name', '')} {entry.get('purchase_type_label', '')}"
        rows.append(
            f'<tr data-search="{html.escape(search.lower(), quote=True)}">'
            f'<td class="nowrap">{html.escape(str(entry.get("cost_item_name") or ""))}</td>'
            f'<td class="node">{html.escape(str(entry.get("name") or ""))}</td>'
            f'<td class="num">{html.escape(str(entry.get("cost_amount") or ""))}</td>'
            f'<td class="num">{html.escape(str(entry.get("limit") or ""))}</td>'
            f'<td class="num"><b>{html.escape(str(entry.get("total_cost") or ""))}</b></td>'
            f'<td class="num muted">×{html.escape(str(entry.get("set_num") or 1))}</td>'
            f'<td class="nowrap muted">{html.escape(str(entry.get("purchase_type_label") or ""))}</td>'
            f'<td class="detail">{html.escape(str(entry.get("detail") or ""))}</td>'
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table>'
        '<thead><tr><th>所需货币</th><th>商品</th><th>单价</th><th>限购</th><th>小计货币</th>'
        '<th>每次数量</th><th>类型</th><th>说明</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody>'
        '</table></div>'
    )


def _render_drops(drops: list[dict]) -> str:
    if not drops:
        return '<p class="empty">没有可统计的非货币素材掉落。</p>'
    rows = []
    for row in drops:
        search = f"{row.get('name', '')} {row.get('best_quest_name', '')}"
        sample = f"{row['sample_runs']} 次" if row.get("sample_runs") else "-"
        if row.get("fallback_to_jp"):
            sample += "（日服）"
        rows.append(
            f'<tr data-search="{html.escape(search.lower(), quote=True)}">'
            f'<td class="node">{html.escape(str(row.get("name") or ""))}</td>'
            f'<td>{html.escape(str(row.get("best_quest_name") or ""))}</td>'
            f'<td class="num">{html.escape(str(row.get("ap") or ""))}</td>'
            f'<td class="num">{html.escape(_format_num(row.get("expected_per_run")))}</td>'
            f'<td class="num"><b>{html.escape(_format_num(row.get("ap_per_item")))}</b></td>'
            f'<td class="num muted">{html.escape(sample)}</td>'
            f'<td class="num muted">{html.escape(str(row.get("quest_count") or ""))}</td>'
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table>'
        '<thead><tr><th>素材</th><th>最佳副本</th><th>AP / 次</th><th>期望 / 次</th>'
        '<th>平均 AP / 个</th><th>掉落样本</th><th>可用副本数</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody>'
        '</table></div>'
    )


_REPORT_CSS = """
:root { color-scheme: light dark; --bg:#f5f7fb; --panel:#fff; --text:#172033; --muted:#6b768a; --line:#e3e8f0; --accent:#2457d6; --ok:#167a45; --ok-bg:#e7f6ed; --warn:#8a5a00; --warn-bg:#fff4db; --chips:#eef2f9; }
@media (prefers-color-scheme: dark) { :root { --bg:#111827; --panel:#1b2435; --text:#e8eefb; --muted:#9aa7bd; --line:#334155; --accent:#7aa2ff; --ok:#7ee2a8; --ok-bg:#123524; --warn:#ffd27a; --warn-bg:#3a2c12; --chips:#25324a; } }
* { box-sizing:border-box; }
body { margin:0; padding:24px; background:var(--bg); color:var(--text); font-family:"Segoe UI","Microsoft YaHei",system-ui,sans-serif; line-height:1.5; }
main { max-width:1240px; margin:0 auto; }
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
td.nowrap, th.nowrap { white-space:nowrap; }
td.num { white-space:nowrap; text-align:right; }
td.detail { max-width:360px; color:var(--muted); word-break:break-word; }
.muted { color:var(--muted); }
.small { font-size:12px; }
.empty { text-align:center; color:var(--muted); padding:26px 16px; margin:0; }
.note { padding:0 16px 12px; margin:0; font-size:12px; }
.total-line { margin:0; padding:12px 16px; border-top:1px solid var(--line); font-size:13px; }
.total-line .muted { margin-left:8px; }
.toolbar { display:flex; align-items:center; gap:10px; padding:12px 16px; border-bottom:1px solid var(--line); }
.toolbar input { flex:1 1 260px; padding:8px 10px; border:1px solid var(--line); border-radius:8px; background:var(--bg); color:var(--text); font-size:13px; }
footer { color:var(--muted); font-size:12px; padding:4px 2px; }
code { font-family:Consolas,monospace; }
"""

_REPORT_JS = """
(function(){
  var input = document.getElementById('q');
  var rows = Array.prototype.slice.call(document.querySelectorAll('tr[data-search]'));
  var counter = document.getElementById('visible');
  function apply(){
    var text = (input && input.value ? input.value : '').trim().toLowerCase();
    var shown = 0;
    rows.forEach(function(row){
      var match = !text || (row.getAttribute('data-search') || '').indexOf(text) >= 0;
      row.style.display = match ? '' : 'none';
      if (match) shown++;
    });
    if (counter) counter.textContent = '显示 ' + shown + ' / ' + rows.length + ' 行';
  }
  if (input) input.addEventListener('input', apply);
  apply();
})();
"""


def render_html(result: dict) -> str:
    """把 build_plan 的结果渲染为离线可读的单文件 HTML 报告。"""
    event = result.get("event") or {}
    totals = result.get("totals") or {}
    focus = result.get("focus") or []
    state = "进行中" if event.get("active") else ("常驻" if event.get("permanent") else "已结束 / 未开始")
    remaining = event.get("remaining_days")
    state_text = state + (f" · 剩余约 {remaining:g} 天" if remaining is not None else "")
    selected = totals.get("shop_items_selected", 0)
    total_items = totals.get("shop_items_total", 0)
    cards = [
        ("活动商店", f"{selected} / {total_items}" if focus else str(total_items)),
        ("所需货币", str(totals.get("currency_count", 0))),
        ("预计总 AP", str(totals.get("estimated_ap", 0))),
        ("素材掉落", str(totals.get("material_count", 0))),
    ]
    cards_html = "".join(
        f'<div class="card"><div class="k">{html.escape(label)}</div><div class="v">{html.escape(value)}</div></div>'
        for label, value in cards
    )
    focus_note = ""
    if focus:
        focus_note = f'<div class="meta">目标关键词：{html.escape("、".join(focus))}（仅统计匹配条目）</div>'
    warning_html = _render_warning_html(result)
    generated = html.escape(str(result.get("generated_at") or ""))
    region = html.escape(str(result.get("region") or ""))
    event_name = html.escape(str(event.get("name") or "-"))
    period = html.escape(f"{event.get('started', '-')} ~ {event.get('ended', '-')}")
    state_escaped = html.escape(state_text)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MaaFgo 活动商店规划助手</title>
<style>{_REPORT_CSS}</style>
</head>
<body>
<main>
<header>
  <div>
    <h1>MaaFgo 活动商店规划助手 <span class="muted" style="font-size:13px;font-weight:400">PC 端</span></h1>
    <div class="meta">活动：<b>{event_name}</b>（{html.escape(str(event.get('id') or '-'))}，{region}，{state_escaped}）　{period}</div>
    <div class="meta">生成时间：{generated}　数据源：Atlas Academy（api.atlas.chaldea.center）　{region} 资源
    </div>
    {focus_note}
  </div>
  <button type="button" onclick="location.reload()" style="border:1px solid var(--line);background:var(--panel);color:var(--text);border-radius:8px;padding:8px 14px;cursor:pointer">刷新</button>
</header>
<div class="cards">{cards_html}</div>
{warning_html}
<section>
  <h2>推荐刷取方案</h2>
  {_render_farm_plan(result)}
</section>
<section>
  <div class="toolbar">
    <input id="q" type="search" placeholder="搜索商店商品、素材名或副本名…">
    <span id="visible" class="muted small"></span>
  </div>
  <h2>活动商店清单（{len(result.get("shop") or [])} 条）</h2>
  {_render_shop(result.get("shop") or [])}
  <h2>素材掉落期望（{len(result.get("drops") or [])} 项）</h2>
  {_render_drops(result.get("drops") or [])}
</section>
<footer>仅提供规划建议：不连接游戏、不自动兑换、不操作商店。掉落期望来自 Atlas 统计，实际受活动加成、关卡难度、编成与随机波动影响；报告与数据缓存仅保存在本机。</footer>
</main>
<script>{_REPORT_JS}</script>
</body>
</html>
"""


def write_plan_report(result: dict, root: str | Path | None = None,
                      output: str | Path | None = None) -> dict:
    if not run_observer.is_pc():
        raise PlannerError("活动商店规划仅支持 PC 端。")
    root = Path(root) if root else project_root()
    out_path = Path(output) if output else root / REPORT_DIR / "report.html"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    json_path = out_path.parent / "report.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    out_path.write_text(render_html(result), encoding="utf-8")
    return {"html_path": out_path, "json_path": json_path, "out_dir": out_path.parent}
