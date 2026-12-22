"""运行观测核心：任务历史、完成/失败通知与失败现场取证。

本模块只依赖标准库（截图落盘时再按需使用 cv2），便于离线测试和复用：
- 配置：优先读取 ``config/run_observability.json``，否则读取 MXU
  ``globalOptionValues`` 中「运行通知」的三个全局选项。
- 历史：追加写入 ``config/Reports/runs.jsonl``。
- 通知：失败/停止始终发送，成功需在配置中选择“完成与失败都通知”。
- 取证：仅用于自动战斗失败，写入 ``debug/evidence/auto-battle-*``；
  只保留最近若干次，且不对敏感键落盘。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime
import html
import json
import os
from pathlib import Path
import re
import shutil
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

PROJECT_NAME_FALLBACK = "MaaFgo"
OPTION_ENABLED = "运行通知-启用"
OPTION_WEBHOOK = "运行通知-Webhook地址"
OPTION_EVENTS = "运行通知-发送时机"
OPTIONS_PATH = Path("options/运行通知.json")
LOCAL_CONFIG_PATH = Path("config/run_observability.json")
HISTORY_PATH = Path("config/Reports/runs.jsonl")
EVIDENCE_DIR = Path("debug/evidence")
EVIDENCE_PREFIX = "auto-battle-"
DEFAULT_MAX_EVIDENCE = 20
WEBHOOK_TIMEOUT_S = 5.0
WEBHOOK_FIELD = "url"

_SENSITIVE_KEY = re.compile(
    r"(?i)(key|token|secret|password|passwd|authorization|cookie|webhook)"
)
_SENSITIVE_TEXT = re.compile(
    r"(?i)(api[_-]?key|token|secret|password|authorization)(\s*[:=]\s*)([^\s,;\"']+)"
)
_HISTORY_LOCK = threading.RLock()


def project_root() -> Path:
    """Return the MaaFgo project root from this module's location."""
    return Path(__file__).resolve().parents[2]


def is_pc() -> bool:
    """运行观测仅用于 PC 端；Android/MaaFwApp 保持原有行为。"""
    return sys.platform != "android" and os.environ.get("MAAFGO_PLATFORM") != "android"


def _now() -> float:
    return time.time()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


@dataclass(frozen=True)
class ObserverConfig:
    enabled: bool = False
    webhook_url: str = field(default="", repr=False)
    notify_success: bool = False
    max_evidence: int = DEFAULT_MAX_EVIDENCE


def _wire_bool(item) -> bool:
    if not isinstance(item, dict):
        return False
    for key in ("value", "v", "checked"):
        value = item.get(key)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"true", "1", "yes", "on", "开启"}
    case = item.get("caseName") or item.get("c")
    return isinstance(case, str) and case.strip().lower() in {"yes", "on", "true", "开启"}


def _wire_select(item, default: str) -> str:
    if not isinstance(item, dict):
        return default
    for key in ("caseName", "value", "v", "c"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return default


def _wire_input(item, project: str, option_name: str, field_name: str) -> str:
    """Read one MXU input, decrypting password fields written by MXU."""
    if not isinstance(item, dict):
        return ""
    encrypted = item.get("encryptedValues")
    if isinstance(encrypted, dict):
        encoded = encrypted.get(field_name)
        if isinstance(encoded, str):
            try:
                data = base64.b64decode(encoded, validate=True)
                material = f"MXU-INPUT-{project}-{option_name}-{field_name}".encode("utf-8")
                raw = bytes(byte ^ material[i % len(material)] for i, byte in enumerate(data))
                return raw.decode("utf-8").strip()
            except (ValueError, UnicodeDecodeError):
                return ""
    values = item.get("values")
    if isinstance(values, dict) and isinstance(values.get(field_name), str):
        return values[field_name].strip()
    value = item.get("value")
    return value.strip() if isinstance(value, str) else ""


def _interface_assets(root: Path) -> Path:
    assets = root / "assets"
    return root if (root / "interface.json").is_file() else assets


def _read_local_config(root: Path) -> ObserverConfig | None:
    path = root / LOCAL_CONFIG_PATH
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ObserverConfig()
    if not isinstance(document, dict):
        return ObserverConfig()
    url = document.get("webhook_url")
    if not isinstance(url, str):
        url = ""
    keep = document.get("max_evidence")
    if type(keep) is not int or keep < 1:
        keep = DEFAULT_MAX_EVIDENCE
    events = document.get("events")
    notify_success = document.get("notify_success") is True or events == "all"
    return ObserverConfig(
        enabled=document.get("enabled") is True,
        webhook_url=url.strip(),
        notify_success=notify_success,
        max_evidence=keep,
    )


def _read_mxu_config(root: Path) -> ObserverConfig:
    assets = _interface_assets(root)
    try:
        interface = json.loads((assets / "interface.json").read_text(encoding="utf-8-sig"))
        project = interface.get("name") or PROJECT_NAME_FALLBACK
    except (OSError, ValueError, AttributeError):
        project = PROJECT_NAME_FALLBACK
    # Keep the option file readable for validation of field names in future
    # versions; current lookup uses the documented field name.
    filename = "mxu-" + re.sub(r"[/\\.:]", "_", str(project)) + ".json"
    path = root / "config" / filename
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
        values = document.get("globalOptionValues", {})
        if not isinstance(values, dict):
            values = {}
    except (OSError, ValueError, AttributeError):
        values = {}
    enabled = _wire_bool(values.get(OPTION_ENABLED))
    url = _wire_input(values.get(OPTION_WEBHOOK), str(project), OPTION_WEBHOOK, WEBHOOK_FIELD)
    events = _wire_select(values.get(OPTION_EVENTS), "failures")
    return ObserverConfig(enabled=enabled, webhook_url=url, notify_success=events == "all")


def load_config(root: str | Path | None = None) -> ObserverConfig:
    if not is_pc():
        return ObserverConfig()
    root = Path(root) if root else project_root()
    local = _read_local_config(root)
    return local if local is not None else _read_mxu_config(root)


# ------------------------------ 历史记录 ------------------------------

def history_path(root: str | Path | None = None) -> Path:
    return (Path(root) if root else project_root()) / HISTORY_PATH


def append_history(root: str | Path, record: dict) -> None:
    path = history_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    with _HISTORY_LOCK:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def read_history(root: str | Path | None = None) -> list[dict]:
    path = history_path(root)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    records: list[dict] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            records.append(item)
    return records


def summarize_history(records: list[dict]) -> dict:
    tasks = [r for r in records if r.get("type") == "task"]
    battles = [r for r in records if r.get("type") == "battle"]
    succeeded = sum(1 for r in tasks if r.get("status") == "succeeded")
    failed = sum(1 for r in tasks if r.get("status") == "failed")
    stopped = sum(1 for r in tasks if r.get("status") == "stopped")
    decided = succeeded + failed
    durations = [
        float(r["duration_s"]) for r in tasks
        if isinstance(r.get("duration_s"), (int, float)) and r["duration_s"] >= 0
    ]
    battle_count = len(battles) if battles else sum(
        int(r.get("battles") or 0) for r in tasks
    )
    turns = [
        int(r["turns"]) for r in battles
        if isinstance(r.get("turns"), int) and r["turns"] > 0
    ]
    reasons: dict[str, int] = {}
    for record in tasks:
        if record.get("status") not in {"failed", "stopped"}:
            continue
        reason = str(record.get("reason") or record.get("error") or "").strip()
        if reason:
            reasons[reason] = reasons.get(reason, 0) + 1
    top_reasons = sorted(reasons.items(), key=lambda item: (-item[1], item[0]))[:5]
    return {
        "tasks": len(tasks),
        "succeeded": succeeded,
        "failed": failed,
        "stopped": stopped,
        "success_rate": (succeeded / decided) if decided else None,
        "average_duration_s": (sum(durations) / len(durations)) if durations else None,
        "battles": battle_count,
        "battle_records": len(battles),
        "battle_succeeded": sum(1 for r in battles if r.get("ok") is True),
        "average_turns": (sum(turns) / len(turns)) if turns else None,
        "top_reasons": top_reasons,
        "recent_tasks": tasks[-10:],
    }


# ------------------------------ 通知 ------------------------------

def _provider(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if host == "qyapi.weixin.qq.com" or host.endswith(".qyapi.weixin.qq.com"):
        return "wecom"
    if host == "oapi.dingtalk.com" or host.endswith(".oapi.dingtalk.com"):
        return "dingtalk"
    if host in {"open.feishu.cn", "open.larksuite.com"}:
        return "feishu"
    return "generic"


def webhook_url_valid(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in {"http", "https"} and bool(parts.netloc)


def build_webhook_payload(url: str, title: str, text: str, structured: dict) -> dict:
    provider = _provider(url)
    if provider == "wecom":
        return {"msgtype": "markdown", "markdown": {"content": f"**{title}**\n{text}"}}
    if provider == "dingtalk":
        return {"msgtype": "markdown", "markdown": {"title": title, "text": f"### {title}\n{text}"}}
    if provider == "feishu":
        return {"msg_type": "text", "content": {"text": f"{title}\n{text}"}}
    payload = {"source": "MaaFgo", "title": title, "message": text}
    payload.update(structured)
    return payload


def build_task_notification(url: str, record: dict) -> tuple[str, str, dict]:
    status = str(record.get("status") or "")
    labels = {"failed": "任务失败", "succeeded": "任务完成", "stopped": "任务已停止"}
    label = labels.get(status, "任务状态")
    title = f"【MaaFgo】{label}"
    name = record.get("name") or record.get("entry") or f"任务 #{record.get('task_id', '?')}"
    lines = [f"任务：{name}", f"结果：{label}"]
    duration = record.get("duration_s")
    if isinstance(duration, (int, float)) and duration >= 0:
        lines.append(f"耗时：{duration:.1f} 秒")
    battles = record.get("battles")
    if isinstance(battles, int) and battles > 0:
        lines.append(f"战斗：{battles} 场")
    detail = str(record.get("reason") or record.get("error") or "").strip()
    if detail:
        lines.append(f"原因：{detail[:300]}")
    evidence = str(record.get("evidence") or "").strip()
    if evidence:
        lines.append(f"现场：{evidence}")
    text = "\n".join(lines)[:1500]
    structured = {
        "event": f"task.{status or 'unknown'}",
        "task_id": record.get("task_id"),
        "task": name,
        "entry": record.get("entry") or "",
        "status": status,
        "duration_seconds": round(duration, 2) if isinstance(duration, (int, float)) else None,
        "battles": battles,
        "reason": detail[:300],
        "evidence": evidence,
        "timestamp": record.get("ts") or _iso(_now()),
    }
    return title, text, build_webhook_payload(url, title, text, structured)


def send_webhook(url: str, payload: dict, timeout: float = WEBHOOK_TIMEOUT_S,
                 urlopen_fn=None) -> tuple[bool, str]:
    if not webhook_url_valid(url):
        return False, "Webhook 地址无效，需要 http:// 或 https:// 地址"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "MaaFgo-RunObserver/1.0",
    })
    opener = urlopen_fn or urlopen
    try:
        with opener(request, timeout=timeout) as response:
            status = getattr(response, "status", None)
            if status is None and hasattr(response, "getcode"):
                status = response.getcode()
            raw = response.read(4096) or b""
        if not isinstance(status, int) or not 200 <= status < 300:
            return False, f"HTTP {status}"
        text = raw.decode("utf-8", "replace").strip()
        if not text:
            return True, ""
        try:
            parsed = json.loads(text)
        except ValueError:
            return True, ""
        if isinstance(parsed, dict):
            code = parsed.get("errcode", parsed.get("code"))
            if isinstance(code, int) and code != 0:
                message = parsed.get("errmsg") or parsed.get("msg") or ""
                return False, f"接口返回错误码 {code}: {str(message)[:120]}"
        return True, ""
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        return False, str(exc) or exc.__class__.__name__


# ------------------------------ 失败现场取证 ------------------------------

def _sanitize(value, depth: int = 0):
    if depth > 8:
        return "[depth-limit]"
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            name = str(key)
            if _SENSITIVE_KEY.search(name):
                result[name] = "[REDACTED]"
            else:
                result[name] = _sanitize(item, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        items = [_sanitize(item, depth + 1) for item in list(value)[:200]]
        if len(value) > 200:
            items.append(f"[truncated {len(value) - 200} items]")
        return items
    if isinstance(value, str):
        return value if len(value) <= 2000 else value[:2000] + "…[truncated]"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return repr(value)[:500]


def _write_screenshot(image, path: Path) -> bool:
    if image is None:
        return False
    try:
        import cv2

        return bool(cv2.imwrite(str(path), image))
    except Exception:
        return False


def _redact_text(text: str) -> str:
    return _SENSITIVE_TEXT.sub(r"\1\2[REDACTED]", text)


def _recent_log_tail(root: Path, limit: int = 8000) -> tuple[str, str]:
    directory = root / "debug"
    candidate = directory / f"recognition-{os.getpid()}.log"
    if not candidate.is_file():
        logs = sorted(directory.glob("recognition-*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        candidate = logs[0] if logs else None
    if candidate is None:
        return "", ""
    try:
        data = candidate.read_bytes()
    except OSError:
        return "", ""
    tail = data[-limit:].decode("utf-8", "replace")
    return candidate.name, _redact_text(tail)


def prune_evidence(root: Path, keep: int) -> None:
    directory = Path(root) / EVIDENCE_DIR
    if not directory.is_dir():
        return
    dirs = [item for item in directory.glob(EVIDENCE_PREFIX + "*") if item.is_dir()]
    dirs.sort(key=lambda item: item.stat().st_mtime, reverse=True)
    for stale in dirs[max(1, keep):]:
        try:
            shutil.rmtree(stale)
        except OSError:
            pass


def save_failure_evidence(root: str | Path, context, result, *,
                          node_name: str = "", param=None, profile=None,
                          plan=None, now: float | None = None) -> Path | None:
    """Save a compact, sanitized failure package for an auto-battle failure."""
    if not is_pc():
        return None
    root = Path(root)
    reason = str(getattr(result, "reason", "") or "unknown")
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", reason).strip("-")[:40] or "unknown"
    stamp = datetime.fromtimestamp(now if now is not None else _now()).strftime("%Y%m%d-%H%M%S")
    parent = root / EVIDENCE_DIR
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / f"{EVIDENCE_PREFIX}{stamp}-{slug}"
    suffix = 2
    while target.exists():
        target = parent / f"{EVIDENCE_PREFIX}{stamp}-{slug}-{suffix}"
        suffix += 1
    target.mkdir(parents=True, exist_ok=False)

    screenshot_ok = False
    screenshot_error = ""
    try:
        controller = context.tasker.controller
        image = controller.post_screencap().wait().get()
        screenshot_ok = _write_screenshot(image, target / "screen.png")
        if not screenshot_ok:
            screenshot_error = "截图失败或无法写入 PNG"
    except Exception as exc:
        screenshot_error = f"{exc.__class__.__name__}: {exc}"[:300]

    node_data = None
    if node_name:
        try:
            raw = context.get_node_data(node_name)
            if raw:
                node_data = _sanitize(raw)
                (target / "node.json").write_text(
                    json.dumps(node_data, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        except Exception:
            node_data = None

    log_name, log_tail = _recent_log_tail(root)
    if log_tail:
        (target / "log_tail.txt").write_text(log_tail, encoding="utf-8")

    task_id = None
    try:
        task_id = getattr(context.get_task_job(), "job_id", None)
    except Exception:
        pass

    plan_turns = len(getattr(plan, "turns", []) or []) if plan is not None else 0
    summary = {
        "schema": 1,
        "created_at": _iso(now if now is not None else _now()),
        "kind": "auto_battle_failure",
        "task_id": task_id,
        "node_name": node_name,
        "reason": reason,
        "ok": bool(getattr(result, "ok", False)),
        "turns": int(getattr(result, "turns", 0) or 0),
        "profile": {
            "id": getattr(profile, "id", ""),
            "max_turns": getattr(profile, "max_turns", None),
        },
        "plan": {"loaded": plan is not None, "turns": plan_turns},
        "param": _sanitize(param if isinstance(param, dict) else {}),
        "screenshot": screenshot_ok,
        "screenshot_error": screenshot_error,
        "log_file": log_name,
    }
    (target / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (target / "README.txt").write_text(
        "MaaFgo 自动战斗失败现场\n"
        f"时间：{summary['created_at']}\n"
        f"原因：{reason}\n"
        "内容：screen.png（失败画面）、summary.json（参数与结果）、"
        "node.json（当前节点，已脱敏）、log_tail.txt（日志尾部）。\n"
        "隐私提示：截图可能包含玩家昵称、好友、库存等信息，仅在本地保存；"
        "上传 issue 前请自行检查并遮盖敏感内容。\n",
        encoding="utf-8",
    )
    image_tag = '<img src="screen.png" alt="failure screenshot">' if screenshot_ok else ""
    (target / "report.html").write_text(
        "<!doctype html><meta charset='utf-8'><title>MaaFgo 失败现场</title>"
        "<style>body{font-family:sans-serif;margin:20px;line-height:1.5}"
        "pre{background:#f5f5f5;padding:12px;overflow:auto}img{max-width:100%;border:1px solid #ccc}</style>"
        "<h1>MaaFgo 自动战斗失败现场</h1>"
        f"<p><b>原因：</b>{html.escape(reason)}　<b>回合：</b>{summary['turns']}</p>"
        f"<p><b>时间：</b>{html.escape(summary['created_at'])}</p>"
        f"{image_tag}<h2>summary.json</h2><pre>"
        f"{html.escape(json.dumps(summary, ensure_ascii=False, indent=2))}</pre>"
        f"<h2>log_tail.txt</h2><pre>{html.escape(log_tail or '（无日志）')}</pre>",
        encoding="utf-8",
    )
    config = load_config(root)
    prune_evidence(root, config.max_evidence or DEFAULT_MAX_EVIDENCE)
    return target


def _format_duration(seconds) -> str:
    if not isinstance(seconds, (int, float)):
        return "-"
    return f"{seconds / 60:.1f} 分钟" if seconds >= 60 else f"{seconds:.1f} 秒"


def _evidence_href(root: Path, evidence: str) -> str:
    if not evidence:
        return ""
    path = Path(evidence)
    if not path.is_absolute():
        path = root / path
    candidate = path / "report.html"
    target = candidate if candidate.is_file() else path
    try:
        return target.resolve().as_uri()
    except (OSError, ValueError):
        return ""


def render_report_html(root: str | Path | None = None, records: list[dict] | None = None,
                        *, limit: int = 50) -> str:
    root = Path(root) if root else project_root()
    if records is None:
        records = read_history(root)
    summary = summarize_history(records)
    tasks = [r for r in records if r.get("type") == "task"][-max(1, limit):]
    rate = summary["success_rate"]
    rate_text = f"{rate * 100:.1f}%" if isinstance(rate, (int, float)) else "-"
    cards = [
        ("任务次数", str(summary["tasks"])),
        ("成功率", rate_text),
        ("平均耗时", _format_duration(summary["average_duration_s"])),
        ("战斗场次", f"{summary['battles']} 场"),
        ("平均回合", "-" if summary["average_turns"] is None else f"{summary['average_turns']:.1f}"),
    ]
    cards_html = "".join(
        f'<div class="card"><div class="k">{html.escape(label)}</div><div class="v">{html.escape(value)}</div></div>'
        for label, value in cards
    )
    if summary["top_reasons"]:
        reasons_html = "".join(
            f'<li><span>{html.escape(reason)}</span><b>×{count}</b></li>'
            for reason, count in summary["top_reasons"]
        )
    else:
        reasons_html = '<li class="muted">暂无失败或停止原因</li>'
    status_labels = {"succeeded": "成功", "failed": "失败", "stopped": "已停止"}
    status_class = {"succeeded": "ok", "failed": "fail", "stopped": "stop"}
    rows = []
    for record in reversed(tasks):
        status = str(record.get("status") or "")
        name = record.get("name") or record.get("entry") or f"任务 {record.get('task_id', '?')}"
        reason = str(record.get("reason") or "")
        reason_text = html.escape(reason[:200])
        reason_html = reason_text if reason_text else '<span class="muted">-</span>'
        evidence = str(record.get("evidence") or "")
        href = _evidence_href(root, evidence)
        if href:
            evidence_html = f'<a href="{html.escape(href, quote=True)}">查看现场</a>'
        else:
            evidence_html = '<span class="muted">-</span>'
        rows.append(
            "<tr>"
            f"<td class='nowrap'>{html.escape(str(record.get('ts') or '-'))}</td>"
            f"<td><span class='badge {status_class.get(status, '')}'>{html.escape(status_labels.get(status, status or '-'))}</span></td>"
            f"<td>{html.escape(str(name))}</td>"
            f"<td class='nowrap'>{html.escape(_format_duration(record.get('duration_s')))}</td>"
            f"<td class='num'>{html.escape(str(record.get('battles') or 0))}</td>"
            f"<td class='reason'>{reason_html}</td>"
            f"<td>{evidence_html}</td>"
            "</tr>"
        )
    if not rows:
        rows.append('<tr><td colspan="7" class="empty">暂无运行记录。启动并完成一个任务后，点击“刷新”即可看到统计。</td></tr>')
    table_rows = "\n".join(rows)
    generated = _iso(_now())
    history = history_path(root)
    evidence_dir = root / EVIDENCE_DIR
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MaaFgo 运行报告</title>
<style>
:root {{ color-scheme: light dark; --bg:#f5f7fb; --panel:#fff; --text:#172033; --muted:#6b768a; --line:#e3e8f0; --accent:#2457d6; --ok:#167a45; --ok-bg:#e7f6ed; --fail:#b42318; --fail-bg:#fdecea; --stop:#8a5a00; --stop-bg:#fff4db; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#111827; --panel:#1b2435; --text:#e8eefb; --muted:#9aa7bd; --line:#334155; --accent:#7aa2ff; --ok:#7ee2a8; --ok-bg:#123524; --fail:#ff9b93; --fail-bg:#3a1c1a; --stop:#ffd27a; --stop-bg:#3a2c12; }} }}
* {{ box-sizing: border-box; }}
body {{ margin:0; padding:24px; background:var(--bg); color:var(--text); font-family:"Segoe UI","Microsoft YaHei",system-ui,sans-serif; line-height:1.5; }}
main {{ max-width:1180px; margin:0 auto; }}
header {{ display:flex; align-items:center; justify-content:space-between; gap:16px; margin-bottom:18px; }}
h1 {{ margin:0; font-size:24px; }}
.meta {{ color:var(--muted); font-size:13px; margin-top:4px; }}
button {{ border:1px solid var(--line); background:var(--panel); color:var(--text); border-radius:8px; padding:8px 14px; cursor:pointer; font-size:14px; }}
button:hover {{ border-color:var(--accent); color:var(--accent); }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; margin-bottom:18px; }}
.card {{ background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:14px 16px; }}
.card .k {{ color:var(--muted); font-size:12px; }}
.card .v {{ font-size:22px; font-weight:650; margin-top:2px; }}
section {{ background:var(--panel); border:1px solid var(--line); border-radius:10px; margin-bottom:18px; overflow:hidden; }}
section h2 {{ font-size:15px; margin:0; padding:12px 16px; border-bottom:1px solid var(--line); }}
ul.reasons {{ list-style:none; margin:0; padding:12px 16px; display:grid; gap:6px; }}
ul.reasons li {{ display:flex; justify-content:space-between; gap:16px; font-size:14px; }}
.table-wrap {{ overflow-x:auto; }}
table {{ width:100%; border-collapse:collapse; font-size:13px; }}
th, td {{ text-align:left; padding:10px 12px; border-bottom:1px solid var(--line); vertical-align:top; }}
th {{ color:var(--muted); font-weight:600; white-space:nowrap; background:var(--bg); }}
tr:last-child td {{ border-bottom:none; }}
.nowrap {{ white-space:nowrap; }}
.num {{ text-align:right; }}
.reason {{ max-width:320px; word-break:break-word; }}
.muted {{ color:var(--muted); }}
.empty {{ text-align:center; color:var(--muted); padding:28px 16px; }}
.badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; }}
.badge.ok {{ color:var(--ok); background:var(--ok-bg); }}
.badge.fail {{ color:var(--fail); background:var(--fail-bg); }}
.badge.stop {{ color:var(--stop); background:var(--stop-bg); }}
a {{ color:var(--accent); }}
footer {{ color:var(--muted); font-size:12px; padding:4px 2px; }}
code {{ font-family:Consolas,monospace; }}
</style>
</head>
<body>
<main>
<header>
  <div>
    <h1>MaaFgo 运行报告 <span class="muted" style="font-size:13px;font-weight:400">PC 端</span></h1>
    <div class="meta">生成时间：{html.escape(generated)}　历史：<code>{html.escape(str(history))}</code></div>
  </div>
  <button type="button" onclick="location.reload()">刷新</button>
</header>
<div class="cards">{cards_html}</div>
<section>
  <h2>失败 / 停止原因</h2>
  <ul class="reasons">{reasons_html}</ul>
</section>
<section>
  <h2>最近任务（最多显示 {max(1, limit)} 条）</h2>
  <div class="table-wrap">
    <table>
      <thead><tr><th>时间</th><th>结果</th><th>任务</th><th>耗时</th><th>战斗</th><th>原因</th><th>失败现场</th></tr></thead>
      <tbody>
{table_rows}
      </tbody>
    </table>
  </div>
</section>
<footer>失败现场目录：<code>{html.escape(str(evidence_dir))}</code>　仅保存在本机；上传到公开 issue 前请检查截图中的账号、好友与库存信息。</footer>
</main>
</body>
</html>
"""


def write_report_html(root: str | Path | None = None, output: str | Path | None = None,
                      *, limit: int = 50, records: list[dict] | None = None) -> Path:
    if not is_pc():
        raise PermissionError("运行报告仅支持 PC 端")
    root = Path(root) if root else project_root()
    path = Path(output) if output else root / "config" / "Reports" / "report.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_report_html(root, records=records, limit=limit), encoding="utf-8")
    return path


# ------------------------------ 任务级观察器 ------------------------------

@dataclass
class _ActiveTask:
    uuid: str
    name: str
    entry: str
    started_at: float
    battles: int = 0
    last_reason: str = ""
    last_ok: bool | None = None
    evidence: str = ""
    battle_records: list[dict] = field(default_factory=list)


class RunObserver:
    """Track task start/finish, persist history and dispatch notifications."""

    def __init__(self, root: str | Path | None = None, *, log=None, send=None,
                 async_send: bool = True, clock=None):
        self.root = Path(root) if root else project_root()
        self._log = log
        self._send = send or send_webhook
        self._async = async_send
        self._clock = clock or _now
        self._lock = threading.RLock()
        self._tasks: dict[int, _ActiveTask] = {}

    def _warning(self, message: str) -> None:
        if self._log is not None:
            try:
                self._log.warning(message)
            except Exception:
                pass

    def _info(self, message: str) -> None:
        if self._log is not None:
            try:
                self._log.info(message)
            except Exception:
                pass

    def task_started(self, task_id: int, uuid: str = "", name: str = "", entry: str = "") -> None:
        if not is_pc():
            return
        with self._lock:
            self._tasks[task_id] = _ActiveTask(
                uuid=uuid or "", name=name or "", entry=entry or "", started_at=self._clock(),
            )

    def record_battle(self, task_id: int, result, *, profile=None, plan=None,
                      evidence: str = "") -> None:
        if not is_pc():
            return
        ts = self._clock()
        ok = bool(getattr(result, "ok", False))
        reason = str(getattr(result, "reason", "") or "")
        turns = int(getattr(result, "turns", 0) or 0)
        plan_turns = len(getattr(plan, "turns", []) or []) if plan is not None else 0
        record = {
            "type": "battle",
            "ts": _iso(ts),
            "task_id": task_id,
            "ok": ok,
            "reason": reason,
            "turns": turns,
            "profile": getattr(profile, "id", ""),
            "plan_turns": plan_turns,
        }
        if evidence:
            record["evidence"] = evidence
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            task.battles += 1
            task.last_reason = reason
            task.last_ok = ok
            if evidence:
                task.evidence = evidence
            task.battle_records.append(record)

    def _send_with_log(self, url: str, payload: dict) -> None:
        try:
            ok, detail = self._send(url, payload)
        except Exception as exc:
            ok, detail = False, str(exc) or exc.__class__.__name__
        if not ok:
            self._warning(f"[运行通知] 发送失败：{detail}")

    def _notify(self, record: dict) -> None:
        try:
            config = load_config(self.root)
        except Exception:
            return
        if not config.enabled or not config.webhook_url:
            return
        if record.get("status") == "succeeded" and not config.notify_success:
            return
        try:
            _title, _text, payload = build_task_notification(config.webhook_url, record)
        except Exception as exc:
            self._warning(f"[运行通知] 生成通知失败：{exc}")
            return
        if self._async:
            thread = threading.Thread(
                target=self._send_with_log, args=(config.webhook_url, payload),
                daemon=True, name="maa-run-notify",
            )
            thread.start()
        else:
            self._send_with_log(config.webhook_url, payload)

    def _finish(self, task_id: int, task: _ActiveTask | None, status: str,
                error: str = "") -> None:
        ts = self._clock()
        started = task.started_at if task is not None else ts
        duration = max(0.0, ts - started)
        reason = error.strip() or ((task.last_reason if task else "") or "")
        record = {
            "type": "task",
            "ts": _iso(ts),
            "task_id": task_id,
            "uuid": task.uuid if task else "",
            "name": task.name if task else "",
            "entry": task.entry if task else "",
            "status": status,
            "duration_s": round(duration, 2),
            "battles": task.battles if task else 0,
            "reason": reason[:500],
        }
        if task is not None and task.evidence:
            record["evidence"] = task.evidence
        try:
            for battle in (task.battle_records if task is not None else []):
                append_history(self.root, battle)
            append_history(self.root, record)
        except OSError as exc:
            self._warning(f"[运行观测] 写入运行历史失败：{exc}")
        self._notify(record)
        self._info(
            f"[运行观测] 任务 {record['name'] or record['entry'] or task_id} "
            f"{status}，耗时 {record['duration_s']} 秒，战斗 {record['battles']} 场"
        )

    def task_finished(self, task_id: int, status: str, error: str = "") -> None:
        if not is_pc() or status not in {"succeeded", "failed", "stopped"}:
            return
        with self._lock:
            task = self._tasks.pop(task_id, None)
        self._finish(task_id, task, status, error)

    def stop_owner(self, owner: str) -> None:
        if not is_pc():
            return
        finished: list[tuple[int, _ActiveTask | None]] = []
        with self._lock:
            for task_id, task in list(self._tasks.items()):
                if not owner or task.uuid == owner:
                    finished.append((task_id, self._tasks.pop(task_id)))
        for task_id, task in finished:
            self._finish(task_id, task, "stopped")
