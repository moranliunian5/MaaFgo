"""PC 端离线截图识别调试：对本地截图运行 Pipeline 节点识别并生成 HTML 报告。

不连接模拟器/设备、不点击游戏、不改动资源；只读取 assets/resource 与本地截图。
仅支持 PC 端，移动端保持原有行为。
"""
from __future__ import annotations

import dataclasses
import difflib
import fnmatch
import html
import json
import numbers
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

import run_observer

REPORT_DIR = Path("config") / "Reports" / "recognition_debug"
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
RESOLUTION_HINT = (1280, 720)
PROBE_TIMEOUT_S = 15.0
SCAN_SKIP_TYPES = {"DirectHit", "Custom"}
TOKEN_SPLIT = re.compile(r"[,，;；\r\n]+")
MODE_LABELS = {
    "all": "扫描全部节点",
    "pipelines": "按管线扫描",
    "nodes": "指定节点",
    "mixed": "节点 + 管线",
}


class DebugError(ValueError):
    """离线调试的输入或运行错误，消息可直接展示给用户。"""


def project_root() -> Path:
    return run_observer.project_root()


def resource_root(root: str | Path) -> Path:
    """资源目录：源码仓库为 assets/resource，打包版为根目录 resource。"""
    base = Path(root)
    for candidate in (base / "assets" / "resource", base / "resource"):
        if candidate.is_dir():
            return candidate
    return base / "assets" / "resource"


def split_tokens(value) -> list[str]:
    """把逗号/分号/换行分隔的文本拆成去重前的 token 列表。"""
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
        tokens.extend(part.strip() for part in TOKEN_SPLIT.split(str(item)) if part.strip())
    return tokens


def split_paths(value) -> list[str]:
    """拆分多个截图路径；不按逗号拆分，避免误伤带逗号的路径。"""
    if value is None:
        return []
    if isinstance(value, str):
        items = [value]
    else:
        items = list(value)
    paths: list[str] = []
    for item in items:
        if item is None:
            continue
        paths.extend(part.strip() for part in re.split(r"[;；\r\n]+", str(item)) if part.strip())
    return paths


@dataclass
class PipelineNode:
    name: str
    pipeline: str
    layer: str
    recognition_type: str
    enabled: bool
    has_recognition: bool
    threshold: Any = None
    raw: dict = field(default_factory=dict, repr=False)


def _recognition_type(node: dict) -> str:
    recognition = node.get("recognition")
    if isinstance(recognition, str):
        return recognition or "DirectHit"
    if isinstance(recognition, dict):
        value = recognition.get("type")
        return str(value) if value else "DirectHit"
    return "DirectHit"


def _threshold_of(node: dict) -> Any:
    recognition = node.get("recognition")
    if isinstance(recognition, dict):
        param = recognition.get("param")
        if isinstance(param, dict) and "threshold" in param:
            return param.get("threshold")
    if "threshold" in node:
        return node.get("threshold")
    return None


def build_catalog(root: str | Path, region: str = "cn") -> dict[str, PipelineNode]:
    """读取 base + 指定区服的 pipeline，返回按节点名索引的定义（区服覆盖 base）。"""
    root = Path(root)
    layers = ["base"]
    if region and region != "base":
        layers.append(region)
    catalog: dict[str, PipelineNode] = {}
    for layer in layers:
        folder = resource_root(root) / layer / "pipeline"
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            stem = path.stem
            for name, node in data.items():
                if not isinstance(node, dict):
                    continue
                catalog[name] = PipelineNode(
                    name=name,
                    pipeline=stem,
                    layer=layer,
                    recognition_type=_recognition_type(node),
                    enabled=bool(node.get("enabled", True)),
                    has_recognition="recognition" in node,
                    threshold=_threshold_of(node),
                    raw=node,
                )
    return catalog


def resolve_targets(catalog: dict[str, PipelineNode], *, nodes: Iterable[str] = (),
                    pipelines: Iterable[str] = (), scan_all: bool = False,
                    include_disabled: bool = False) -> tuple[list[PipelineNode], list[str]]:
    """根据节点名/管线名/全量扫描解析要调试的节点，返回 (节点列表, 提示列表)。"""
    targets: list[PipelineNode] = []
    seen: set[str] = set()
    warnings: list[str] = []

    def add(node: PipelineNode) -> None:
        if node.name not in seen:
            seen.add(node.name)
            targets.append(node)

    if scan_all:
        skipped_disabled = 0
        for node in catalog.values():
            if not node.has_recognition or node.recognition_type in SCAN_SKIP_TYPES:
                continue
            if not node.enabled and not include_disabled:
                skipped_disabled += 1
                continue
            add(node)
        if skipped_disabled:
            warnings.append(
                f"已跳过 {skipped_disabled} 个默认禁用的节点；需要一并扫描请勾选「包含默认禁用节点」或加 --include-disabled。"
            )

    pipeline_names = sorted({node.pipeline for node in catalog.values()})
    for token in split_tokens(pipelines):
        stem = Path(token).stem if token.lower().endswith(".json") else token
        matched = stem if stem in pipeline_names else next(
            (name for name in pipeline_names if name.casefold() == stem.casefold()), None
        )
        if matched is None:
            close = difflib.get_close_matches(stem, pipeline_names, n=3, cutoff=0.4)
            hint = f"；相近管线：{'、'.join(close)}" if close else ""
            warnings.append(f"未找到管线文件：{token}{hint}")
            continue
        in_pipeline = [node for node in catalog.values() if node.pipeline == matched]
        usable = [node for node in in_pipeline
                  if node.has_recognition and node.recognition_type not in SCAN_SKIP_TYPES]
        for node in usable:
            add(node)
        if not usable:
            warnings.append(f"管线「{matched}」没有可调试的识别节点。")
        elif len(usable) < len(in_pipeline):
            warnings.append(
                f"管线「{matched}」共 {len(usable)} 个可调试节点（跳过 {len(in_pipeline) - len(usable)} 个默认 / DirectHit / Custom 节点）。"
            )

    all_names = list(catalog.keys())
    for token in split_tokens(nodes):
        if token in catalog:
            add(catalog[token])
            continue
        if any(ch in token for ch in "*?["):
            matched_names = [name for name in all_names if fnmatch.fnmatchcase(name, token)]
            if matched_names:
                for name in matched_names:
                    add(catalog[name])
            else:
                warnings.append(f"没有匹配通配符的节点：{token}")
            continue
        close = difflib.get_close_matches(token, all_names, n=3, cutoff=0.45)
        hint = f"；相近节点：{'、'.join(close)}" if close else ""
        warnings.append(f"未找到节点：{token}{hint}")

    return targets, warnings


def latest_evidence_screenshot(root: str | Path) -> Path | None:
    folder = Path(root) / "debug" / "evidence"
    if not folder.is_dir():
        return None
    candidates = [
        item for item in folder.iterdir()
        if item.is_dir() and item.name.startswith("auto-battle-") and (item / "screen.png").is_file()
    ]
    if not candidates:
        return None
    latest = max(candidates, key=lambda item: item.stat().st_mtime)
    return latest / "screen.png"


def collect_images(root: str | Path, inputs: Iterable[str] = ()) -> tuple[list[Path], list[str]]:
    """解析截图文件/目录；未指定时回退到 debug/evidence 下最新失败现场截图。"""
    root = Path(root)
    inputs = list(inputs or [])
    warnings: list[str] = []
    found: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        try:
            key = os.path.normcase(str(path.resolve()))
        except OSError:
            key = str(path)
        if key in seen or not path.is_file():
            return
        seen.add(key)
        found.append(path)

    for raw in inputs:
        text = str(raw).strip()
        if not text:
            continue
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            alt = root / text
            candidate = alt if alt.exists() else candidate
        if candidate.is_dir():
            direct = sorted(
                item for item in candidate.iterdir()
                if item.is_file() and item.suffix.lower() in IMAGE_SUFFIXES
            )
            evidence = sorted(item for item in candidate.glob("*/screen.png") if item.is_file())
            picked = direct + evidence
            if not picked:
                warnings.append(f"目录中没有可用截图：{text}")
            for item in picked:
                add(item)
        elif candidate.is_file():
            if candidate.suffix.lower() not in IMAGE_SUFFIXES:
                warnings.append(f"不是支持的图片文件：{text}")
                continue
            add(candidate)
        else:
            warnings.append(f"截图不存在：{text}")

    if not inputs:
        fallback = latest_evidence_screenshot(root)
        if fallback is None:
            raise DebugError(
                "未指定截图，且 debug/evidence 下没有失败现场截图。请传入截图路径，或先在自动战斗失败后重试。"
            )
        add(fallback)
        warnings.append(f"未指定截图，已使用最新失败现场：{fallback}")
    if not found:
        detail = "；".join(warnings)
        raise DebugError("没有可用的截图。" + (f" {detail}" if detail else ""))
    return found, warnings


def read_image(path: str | Path):
    """读取图片为 BGR ndarray；兼容 Windows 中文路径。"""
    try:
        import cv2
        import numpy as np
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise DebugError(f"缺少图像依赖 numpy/opencv，无法读取截图：{exc}") from exc
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    except OSError as exc:
        raise DebugError(f"无法读取截图：{path}（{exc}）") from exc
    if image is None:
        raise DebugError(f"无法读取截图：{path}")
    return image


def _plain(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, numbers.Integral):
        return int(value)
    if isinstance(value, numbers.Real):
        return round(float(value), 6)
    return value


def _box_list(box: Any) -> list[int] | None:
    if box is None:
        return None
    if hasattr(box, "x"):
        return [int(box.x), int(box.y), int(box.w), int(box.h)]
    try:
        return [int(item) for item in box]
    except (TypeError, ValueError):
        return None


def _candidate_rank(item: dict) -> float:
    for key in ("score", "count"):
        value = item.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    return -1.0


def _best_item(items: list) -> dict | None:
    best: dict | None = None
    for item in items:
        if not isinstance(item, dict):
            continue
        if best is None or _candidate_rank(item) > _candidate_rank(best):
            best = item
    if best is None:
        return None
    result = {key: _plain(best[key]) for key in ("score", "count", "text") if key in best}
    box = _box_list(best.get("box"))
    if box is not None:
        result["box"] = box
    return result or None


def _raw_candidate(raw: Any) -> dict | None:
    if isinstance(raw, dict):
        items = raw.get("all")
        if isinstance(items, list) and items:
            return _best_item(items)
        detail = raw.get("detail")
        if detail is not None and detail is not raw:
            return _raw_candidate(detail)
        return None
    if isinstance(raw, list):
        best: dict | None = None
        for item in raw:
            if not isinstance(item, dict):
                continue
            candidate = _raw_candidate(item.get("detail")) if "detail" in item else None
            if candidate and (best is None or _candidate_rank(candidate) > _candidate_rank(best)):
                best = candidate
        return best
    return None


def _extract_detail(detail: Any) -> dict:
    """把 MaaFramework RecognitionDetail 转成报告用的紧凑字段。"""
    hit = bool(detail.hit)
    box = _box_list(detail.box)
    best = detail.best_result
    raw = detail.raw_detail
    score = text = count = label = cls_index = None
    if best is not None:
        score = _plain(getattr(best, "score", None))
        text = getattr(best, "text", None)
        count = _plain(getattr(best, "count", None))
        label = getattr(best, "label", None)
        cls_index = _plain(getattr(best, "cls_index", None))
    if isinstance(raw, dict):
        data = raw.get("best")
        if isinstance(data, dict):
            if score is None and "score" in data:
                score = _plain(data.get("score"))
            if text is None and "text" in data:
                text = data.get("text")
            if count is None and "count" in data:
                count = _plain(data.get("count"))
    if text is not None:
        text = str(text)
    note_parts: list[str] = []
    candidate = None
    if hit:
        if count is not None:
            note_parts.append(f"count={count}")
        if label not in (None, ""):
            note_parts.append(f"label={label}")
        elif cls_index is not None:
            note_parts.append(f"index={cls_index}")
        sub_results = getattr(best, "sub_results", None)
        if isinstance(sub_results, list):
            note_parts.append(f"子项 {len(sub_results)} 项")
        if isinstance(raw, dict) and raw.get("algorithm") and not note_parts:
            alternate = raw.get("algorithm")
            if alternate:
                note_parts.append(str(alternate))
    else:
        candidate = _raw_candidate(raw)
        if isinstance(raw, list):
            total = len(raw)
            sub_hits = sum(1 for item in raw if isinstance(item, dict) and item.get("box"))
            note_parts.append(f"子项命中 {sub_hits}/{total}")
    result = {
        "hit": hit,
        "box": box,
        "score": score if isinstance(score, (int, float)) else None,
        "text": text,
        "count": count if isinstance(count, int) else None,
        "note": "；".join(note_parts),
        "candidate": candidate,
    }
    return result


class OfflineRecognizer:
    """加载真实 MaaFramework 资源，对内存图片执行 post_recognition。"""

    def __init__(self, root: str | Path | None = None, region: str = "cn",
                 timeout_s: float = PROBE_TIMEOUT_S):
        if not run_observer.is_pc():
            raise DebugError("离线截图识别调试仅支持 PC 端。")
        self.root = Path(root) if root else project_root()
        self.region = region
        self.timeout_s = float(timeout_s)
        try:
            import maa
            from maa.library import Library
            from maa.resource import Resource
            from maa.tasker import Tasker
            from maa.controller import CustomController
            from maa.define import LoggingLevelEnum
            import maa.pipeline as mp
            import cv2
            import numpy as np
        except ImportError as exc:
            raise DebugError(f"缺少 maafw / 图像依赖，无法运行离线识别：{exc}") from exc
        self._cv2 = cv2
        self._np = np
        self._mp = mp
        library = Library
        if getattr(library, "_api_properties_initialized", False) and library.is_agent_server():
            raise DebugError(
                "当前进程处于 Agent 模式，无法直接创建 Tasker；请改用 tools/recognition_debug.py 子进程执行。"
            )
        configured_bin = os.environ.get("MAAFW_BINARY_PATH")
        library_path = Path(configured_bin) if configured_bin else Path(maa.__file__).parent / "bin"
        library.open(library_path)
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)
        self._classes = {
            "DirectHit": mp.JDirectHit,
            "TemplateMatch": mp.JTemplateMatch,
            "FeatureMatch": mp.JFeatureMatch,
            "ColorMatch": mp.JColorMatch,
            "OCR": mp.JOCR,
            "NeuralNetworkClassify": mp.JNeuralNetworkClassify,
            "NeuralNetworkDetect": mp.JNeuralNetworkDetect,
            "And": mp.JAnd,
            "Or": mp.JOr,
            "Custom": mp.JCustomRecognition,
        }
        resource = Resource()
        resource.use_cpu()
        layers = ["base"] + ([region] if region and region != "base" else [])
        for layer in layers:
            bundle = resource_root(self.root) / layer
            if not bundle.is_dir():
                raise DebugError(f"资源目录不存在：{bundle}")
            job = resource.post_bundle(bundle).wait()
            if not job.succeeded:
                raise DebugError(f"加载资源失败：{bundle}")
        controller_cls = self._make_controller_class(CustomController)
        controller = controller_cls()
        if not controller.post_connection().wait().succeeded:
            raise DebugError("初始化离线截图控制器失败。")
        tasker = Tasker()
        if not tasker.bind(resource, controller):
            raise DebugError("绑定离线资源与控制器失败。")
        self._resource = resource
        self._controller = controller
        self._tasker = tasker

    def _make_controller_class(self, base):
        np = self._np

        class _ImageController(base):
            def __init__(self):
                self._image = np.zeros((720, 1280, 3), dtype=np.uint8)
                super().__init__()

            def connect(self):
                return True

            def request_uuid(self):
                return "maafgo-offline-recognition-debug"

            def get_features(self):
                return 0

            def screencap(self):
                return self._image

            def click(self, x, y):
                return True

            def reject_input(self, *args, **kwargs):
                return False

            start_app = stop_app = swipe = touch_down = touch_move = touch_up = reject_input
            click_key = input_text = key_down = key_up = reject_input

        return _ImageController

    def _normalize_params(self, recognition_type: str, params: dict) -> dict:
        result = dict(params)
        if recognition_type in ("TemplateMatch", "FeatureMatch"):
            if isinstance(result.get("template"), str):
                result["template"] = [result["template"]]
            if "threshold" in result and not isinstance(result["threshold"], list):
                result["threshold"] = [result["threshold"]]
        if recognition_type == "OCR":
            if isinstance(result.get("expected"), str):
                result["expected"] = [result["expected"]]
        if recognition_type in ("NeuralNetworkClassify", "NeuralNetworkDetect"):
            for key in ("expected", "labels"):
                if isinstance(result.get(key), str):
                    result[key] = [result[key]]
            if "threshold" in result and not isinstance(result["threshold"], list):
                result["threshold"] = [result["threshold"]]
        if recognition_type == "ColorMatch":
            for key in ("lower", "upper"):
                value = result.get(key)
                if isinstance(value, list) and value and not isinstance(value[0], (list, tuple)):
                    result[key] = [value]
        return result

    def _build_recognition(self, target: PipelineNode):
        node = target.raw
        recognition = node.get("recognition")
        if recognition is None:
            recognition_type = "DirectHit"
            params = dict(node)
        elif isinstance(recognition, str):
            recognition_type = recognition or "DirectHit"
            params = dict(node)
        elif isinstance(recognition, dict):
            recognition_type = str(recognition.get("type") or "DirectHit")
            raw_param = recognition.get("param")
            params = raw_param if isinstance(raw_param, dict) else {}
        else:
            return None, None, "无法解析识别配置"
        cls = self._classes.get(recognition_type)
        if cls is None:
            return None, None, f"不支持的识别类型：{recognition_type}"
        fields = {item.name for item in dataclasses.fields(cls)}
        kwargs = {key: value for key, value in params.items() if key in fields}
        kwargs = self._normalize_params(recognition_type, kwargs)
        try:
            param = cls(**kwargs)
            enum = getattr(self._mp.JRecognitionType, recognition_type)
        except (TypeError, ValueError, AttributeError) as exc:
            return None, None, f"识别参数无效：{exc}"
        return enum, param, ""

    def _wait(self, job) -> bool:
        deadline = time.monotonic() + self.timeout_s
        while not job.done:
            if time.monotonic() > deadline:
                try:
                    self._tasker.post_stop()
                except Exception:
                    pass
                return False
            time.sleep(0.003)
        return True

    def _base_result(self, target: PipelineNode) -> dict:
        return {
            "node": target.name,
            "pipeline": target.pipeline,
            "type": target.recognition_type,
            "enabled": target.enabled,
            "threshold": _plain(target.threshold),
            "hit": None,
            "box": None,
            "score": None,
            "text": None,
            "count": None,
            "note": "",
            "candidate": None,
            "elapsed_ms": 0.0,
            "skipped": False,
            "skip_reason": "",
            "error": "",
        }

    def probe(self, image, target: PipelineNode) -> dict:
        result = self._base_result(target)
        if target.recognition_type == "Custom":
            result.update(
                hit=None,
                skipped=True,
                skip_reason="Custom 识别由 Agent 进程注册，离线调试不执行",
            )
            return result
        enum, param, error = self._build_recognition(target)
        if error:
            result["error"] = error
            return result
        started = time.perf_counter()
        try:
            job = self._tasker.post_recognition(enum, param, image)
            finished = self._wait(job)
            elapsed = round((time.perf_counter() - started) * 1000, 1)
            if not finished:
                result.update(error=f"识别超时（>{self.timeout_s:g}s）", elapsed_ms=elapsed)
                return result
            detail = None
            if job.status.succeeded:
                task_detail = job.get()
                nodes = getattr(task_detail, "nodes", None) or []
                if nodes:
                    detail = nodes[0].recognition
            if detail is None:
                result.update(error="框架未返回识别结果", elapsed_ms=elapsed)
                return result
            result.update(_extract_detail(detail))
            result["elapsed_ms"] = elapsed
            return result
        except Exception as exc:  # pragma: no cover - framework errors
            result.update(
                error=f"识别失败：{exc}",
                elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
            )
            return result


def _sort_results(results: list[dict]) -> list[dict]:
    """命中优先（按分数降序），其余保持原节点顺序。"""
    def key(item: dict):
        hit = item.get("hit")
        if hit:
            return (0, -(item.get("score") or 0.0))
        if hit is None:
            return (1, 0.0)
        return (2, 0.0)

    return sorted(results, key=key)


def _annotate(image, results: list[dict], out_path: Path) -> None:
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover
        raise DebugError(f"缺少 opencv，无法生成标注图：{exc}") from exc
    canvas = image.copy()
    palette = [(74, 163, 42), (52, 120, 246), (190, 90, 46), (200, 70, 180), (40, 170, 230), (60, 180, 180)]
    for item in results:
        box = item.get("box")
        if not item.get("hit") or not box or len(box) != 4:
            continue
        x, y, w, h = (int(value) for value in box)
        if w <= 0 or h <= 0:
            continue
        color = palette[(int(item.get("index", 1)) - 1) % len(palette)]
        cv2.rectangle(canvas, (x, y), (x + w - 1, y + h - 1), color, 2)
        label = f"#{item.get('index', '')}"
        if item.get("score") is not None:
            label += f" {float(item['score']):.2f}"
        (text_w, text_h), baseline = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
        ty = y - 4 if y - text_h - 6 >= 0 else y + h + text_h + 4
        tx = max(0, min(x, canvas.shape[1] - text_w - 4))
        cv2.rectangle(canvas, (tx, ty - text_h - 3), (tx + text_w + 4, ty + baseline + 1), color, -1)
        cv2.putText(canvas, label, (tx + 2, ty - 1), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                    (255, 255, 255), 1, cv2.LINE_AA)
    ok, buffer = cv2.imencode(".png", canvas)
    if not ok:
        raise DebugError("无法生成标注图。")
    buffer.tofile(str(out_path))


def _format_ms(ms: Any) -> str:
    try:
        value = float(ms)
    except (TypeError, ValueError):
        return "-"
    if value >= 1000:
        return f"{value / 1000:.2f} 秒"
    return f"{value:.0f} ms"


def _format_score(value: Any) -> str:
    try:
        return f"{float(value):.3f}"
    except (TypeError, ValueError):
        return str(value)


def format_threshold(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return " / ".join(f"{float(item):g}" for item in value if isinstance(item, (int, float)))
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


def run_debug(root: str | Path | None = None, images: Iterable[str] = (), *,
              region: str = "cn", nodes: Iterable[str] = (), pipelines: Iterable[str] = (),
              scan_all: bool = False, include_disabled: bool = False,
              output: str | Path | None = None,
              progress: Callable[[int, int, str], None] | None = None,
              timeout_s: float = PROBE_TIMEOUT_S) -> dict:
    """执行离线识别调试并写出 HTML/JSON 报告与标注图，返回结果字典。"""
    if not run_observer.is_pc():
        raise DebugError("离线截图识别调试仅支持 PC 端。")
    if region not in ("cn", "jp"):
        raise DebugError(f"不支持的区服：{region}（仅支持 cn / jp）")
    root = Path(root) if root else project_root()
    started = time.perf_counter()

    catalog = build_catalog(root, region)
    if not catalog:
        raise DebugError(f"未找到任何 pipeline 配置：{resource_root(root)}")

    node_tokens = split_tokens(nodes)
    pipeline_tokens = split_tokens(pipelines)
    targets, warnings = resolve_targets(
        catalog, nodes=node_tokens, pipelines=pipeline_tokens,
        scan_all=scan_all, include_disabled=include_disabled,
    )
    if not targets:
        detail = "；".join(warnings)
        raise DebugError("没有可调试的节点。" + (f" {detail}" if detail else
                                                " 请填写识别节点或管线文件，或使用 --all 扫描全部节点。"))

    image_paths, image_warnings = collect_images(root, images)
    warnings.extend(image_warnings)

    output_path = Path(output) if output else root / REPORT_DIR / "report.html"
    out_dir = output_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = output_path.stem or "report"

    if scan_all and not node_tokens and not pipeline_tokens:
        mode = "all"
    elif scan_all:
        mode = "mixed"
    elif node_tokens and pipeline_tokens:
        mode = "mixed"
    elif pipeline_tokens:
        mode = "pipelines"
    else:
        mode = "nodes"

    recognizer = None
    if any(target.recognition_type != "Custom" for target in targets):
        recognizer = OfflineRecognizer(root, region, timeout_s=timeout_s)

    total_probes = len(image_paths) * len(targets)
    done = 0
    shots: list[dict] = []
    total_hits = 0
    for index, image_path in enumerate(image_paths, start=1):
        image = read_image(image_path)
        height, width = int(image.shape[0]), int(image.shape[1])
        resolution_warning = ""
        if (width, height) != RESOLUTION_HINT:
            resolution_warning = (
                f"分辨率 {width}×{height} 与常用 {RESOLUTION_HINT[0]}×{RESOLUTION_HINT[1]} 不同，"
                "ROI 与坐标仍按原图直接匹配，结果可能偏移。"
            )
        shot_started = time.perf_counter()
        results: list[dict] = []
        for target in targets:
            results.append(recognizer.probe(image, target) if recognizer else _skipped_custom(target))
            done += 1
            if progress:
                try:
                    progress(done, total_probes, target.name)
                except Exception:
                    pass
        results = _sort_results(results)
        for order, item in enumerate(results, start=1):
            item["index"] = order
        hit_count = sum(1 for item in results if item.get("hit"))
        total_hits += hit_count
        annotated_name = f"{prefix}-shot-{index:02d}.png"
        annotated_path = out_dir / annotated_name
        try:
            _annotate(image, results, annotated_path)
        except DebugError:
            annotated_name = ""
        shots.append({
            "index": index,
            "path": str(image_path),
            "name": image_path.name,
            "size": [width, height],
            "resolution_warning": resolution_warning,
            "elapsed_ms": round((time.perf_counter() - shot_started) * 1000, 1),
            "annotated": annotated_name,
            "hits": hit_count,
            "results": results,
        })

    total_ms = round((time.perf_counter() - started) * 1000, 1)
    report = {
        "schema_version": 1,
        "tool": "recognition_debug",
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "root": str(root),
        "region": region,
        "layers": ["base", region] if region != "base" else ["base"],
        "mode": mode,
        "filters": {"nodes": node_tokens, "pipelines": pipeline_tokens, "scan_all": bool(scan_all),
                    "include_disabled": bool(include_disabled)},
        "targets": [
            {"name": target.name, "pipeline": target.pipeline,
             "type": target.recognition_type, "enabled": target.enabled}
            for target in targets
        ],
        "warnings": warnings,
        "totals": {
            "screenshots": len(shots),
            "nodes": len(targets),
            "probes": total_probes,
            "hits": total_hits,
            "elapsed_ms": total_ms,
        },
        "screenshots": shots,
    }
    json_path = out_dir / f"{prefix}.json"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    output_path.write_text(render_html(report), encoding="utf-8")
    return {
        "report": report,
        "html_path": output_path,
        "json_path": json_path,
        "out_dir": out_dir,
    }


def _skipped_custom(target: PipelineNode) -> dict:
    result = {
        "node": target.name,
        "pipeline": target.pipeline,
        "type": target.recognition_type,
        "enabled": target.enabled,
        "threshold": _plain(target.threshold),
        "hit": None,
        "box": None,
        "score": None,
        "text": None,
        "count": None,
        "note": "",
        "candidate": None,
        "elapsed_ms": 0.0,
        "skipped": True,
        "skip_reason": "Custom 识别由 Agent 进程注册，离线调试不执行",
        "error": "",
    }
    return result


_REPORT_CSS = """
:root { color-scheme: light dark; --bg:#f5f7fb; --panel:#fff; --text:#172033; --muted:#6b768a; --line:#e3e8f0; --accent:#2457d6; --ok:#167a45; --ok-bg:#e7f6ed; --fail:#b42318; --fail-bg:#fdecea; --skip:#8a5a00; --skip-bg:#fff4db; --err:#b42318; --chips:#eef2f9; }
@media (prefers-color-scheme: dark) { :root { --bg:#111827; --panel:#1b2435; --text:#e8eefb; --muted:#9aa7bd; --line:#334155; --accent:#7aa2ff; --ok:#7ee2a8; --ok-bg:#123524; --fail:#ff9b93; --fail-bg:#3a1c1a; --skip:#ffd27a; --skip-bg:#3a2c12; --err:#ff9b93; --chips:#25324a; } }
* { box-sizing:border-box; }
body { margin:0; padding:24px; background:var(--bg); color:var(--text); font-family:"Segoe UI","Microsoft YaHei",system-ui,sans-serif; line-height:1.5; }
main { max-width:1240px; margin:0 auto; }
header { display:flex; align-items:flex-start; justify-content:space-between; gap:16px; margin-bottom:18px; }
h1 { margin:0; font-size:24px; }
.meta { color:var(--muted); font-size:13px; margin-top:4px; word-break:break-all; }
.cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:12px; margin-bottom:18px; }
.card { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:14px 16px; }
.card .k { color:var(--muted); font-size:12px; }
.card .v { font-size:22px; font-weight:650; margin-top:2px; }
section { background:var(--panel); border:1px solid var(--line); border-radius:10px; margin-bottom:18px; overflow:hidden; }
section h2 { font-size:15px; margin:0; padding:12px 16px; border-bottom:1px solid var(--line); }
ul.warnings { margin:0; padding:12px 16px 12px 30px; font-size:13px; color:var(--skip); }
.toolbar { display:flex; flex-wrap:wrap; align-items:center; gap:10px; padding:12px 16px; border-bottom:1px solid var(--line); }
.toolbar input[type=search] { flex:1 1 240px; min-width:180px; padding:8px 10px; border:1px solid var(--line); border-radius:8px; background:var(--bg); color:var(--text); font-size:13px; }
.seg { display:inline-flex; border:1px solid var(--line); border-radius:8px; overflow:hidden; }
.seg button { border:none; border-right:1px solid var(--line); background:var(--panel); color:var(--text); padding:7px 12px; cursor:pointer; font-size:13px; }
.seg button:last-child { border-right:none; }
.seg button.active { background:var(--accent); color:#fff; }
.shot-head { padding:14px 16px 0; }
.shot-title { font-size:15px; font-weight:650; margin:0; }
.shot-meta { color:var(--muted); font-size:12px; margin-top:3px; word-break:break-all; }
.res-warn { margin:10px 16px 0; padding:8px 10px; border-radius:8px; background:var(--skip-bg); color:var(--skip); font-size:12px; }
.shot-img { padding:12px 16px 0; }
.shot-img img { display:block; max-width:100%; height:auto; border:1px solid var(--line); border-radius:8px; }
.shot-img a { display:block; max-width:900px; }
.table-wrap { overflow-x:auto; margin-top:12px; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th, td { text-align:left; padding:9px 12px; border-bottom:1px solid var(--line); vertical-align:top; }
th { color:var(--muted); font-weight:600; white-space:nowrap; background:var(--bg); position:sticky; top:0; }
tr:last-child td { border-bottom:none; }
td.idx { color:var(--muted); white-space:nowrap; }
td.nowrap { white-space:nowrap; }
td.node { font-weight:600; word-break:break-word; }
td.pipe { color:var(--muted); white-space:nowrap; }
td.num { white-space:nowrap; }
.muted { color:var(--muted); }
.small { font-size:12px; }
.ocr { color:var(--text); }
.badge { display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; white-space:nowrap; }
.badge.ok { color:var(--ok); background:var(--ok-bg); }
.badge.fail { color:var(--fail); background:var(--fail-bg); }
.badge.skip { color:var(--skip); background:var(--skip-bg); }
.tag { display:inline-block; margin-left:4px; padding:1px 6px; border-radius:6px; background:var(--chips); color:var(--muted); font-size:11px; font-weight:500; }
.err { color:var(--err); }
.empty { text-align:center; color:var(--muted); padding:24px 16px; }
footer { color:var(--muted); font-size:12px; padding:4px 2px; }
code { font-family:Consolas,monospace; }
"""

_REPORT_JS = """
(function(){
  var rows = Array.prototype.slice.call(document.querySelectorAll('tr[data-hit]'));
  var mode = 'all';
  var q = document.getElementById('q');
  var visible = document.getElementById('visible');
  function apply(){
    var text = (q && q.value ? q.value : '').trim().toLowerCase();
    var shown = 0;
    rows.forEach(function(row){
      var kind = row.getAttribute('data-hit');
      var ok = mode === 'all' || (mode === 'hit' && kind === 'hit') || (mode === 'miss' && kind === 'miss');
      if (ok && text) ok = (row.getAttribute('data-search') || '').indexOf(text) >= 0;
      row.style.display = ok ? '' : 'none';
      if (ok) shown++;
    });
    if (visible) visible.textContent = '显示 ' + shown + ' / ' + rows.length + ' 条';
  }
  if (q) q.addEventListener('input', apply);
  Array.prototype.forEach.call(document.querySelectorAll('.seg button'), function(btn){
    btn.addEventListener('click', function(){
      mode = btn.getAttribute('data-filter') || 'all';
      Array.prototype.forEach.call(document.querySelectorAll('.seg button'), function(other){
        other.classList.toggle('active', other === btn);
      });
      apply();
    });
  });
  apply();
})();
"""


def _render_detail_cell(item: dict) -> str:
    hit = item.get("hit")
    if item.get("skipped"):
        reason = html.escape(str(item.get("skip_reason") or "已跳过"))
        return f'<span class="muted">跳过：{reason}</span>'
    if item.get("error"):
        return f'<span class="err">{html.escape(str(item["error"]))}</span>'
    parts: list[str] = []
    if hit:
        if item.get("text"):
            full = html.escape(str(item["text"]))
            short = full if len(full) <= 60 else full[:60] + "…"
            parts.append(f'<span class="ocr" title="{full}">「{short}」</span>')
        if item.get("score") is not None:
            parts.append(f'<b>{html.escape(_format_score(item["score"]))}</b>')
        if item.get("note"):
            parts.append(f'<span class="muted small">{html.escape(str(item["note"]))}</span>')
        if not parts:
            parts.append('<span class="muted">命中</span>')
    else:
        candidate = item.get("candidate") or {}
        bits: list[str] = []
        if candidate.get("score") is not None:
            bits.append(f'最高候选 {html.escape(_format_score(candidate["score"]))}')
        if candidate.get("text"):
            text = html.escape(str(candidate["text"]))
            short = text if len(text) <= 40 else text[:40] + "…"
            bits.append(f'识别文本「{short}」')
        if candidate.get("count") is not None and not bits:
            bits.append(f'count={html.escape(str(candidate["count"]))}')
        threshold = format_threshold(item.get("threshold"))
        if threshold:
            bits.append(f'阈值 {html.escape(threshold)}')
        parts.append(f'<span class="muted">{"；".join(bits) or "未命中"}</span>')
        if item.get("note"):
            parts.append(f'<span class="muted small">{html.escape(str(item["note"]))}</span>')
    return " ".join(parts)


def render_html(report: dict) -> str:
    """把 run_debug 的结果渲染成可离线打开的单文件 HTML 报告。"""
    totals = report.get("totals") or {}
    screenshots = report.get("screenshots") or []
    warnings = report.get("warnings") or []
    mode_label = MODE_LABELS.get(str(report.get("mode") or ""), str(report.get("mode") or ""))
    cards = [
        ("截图数", str(totals.get("screenshots", len(screenshots)))),
        ("调试节点", str(totals.get("nodes", 0))),
        ("命中", f"{totals.get('hits', 0)} / {totals.get('probes', 0)}"),
        ("总耗时", _format_ms(totals.get("elapsed_ms"))),
    ]
    cards_html = "".join(
        f'<div class="card"><div class="k">{html.escape(label)}</div><div class="v">{html.escape(value)}</div></div>'
        for label, value in cards
    )
    warnings_html = ""
    if warnings:
        items = "".join(f"<li>{html.escape(str(item))}</li>" for item in warnings)
        warnings_html = f'<section><h2>提示</h2><ul class="warnings">{items}</ul></section>'

    sections: list[str] = []
    for shot in screenshots:
        results = shot.get("results") or []
        hit_count = shot.get("hits", sum(1 for item in results if item.get("hit")))
        size = shot.get("size") or []
        size_text = f"{size[0]}×{size[1]}" if len(size) == 2 else "-"
        rows: list[str] = []
        for item in results:
            hit = item.get("hit")
            if item.get("skipped"):
                badge = '<span class="badge skip">跳过</span>'
                kind = "skip"
            elif item.get("error"):
                badge = '<span class="badge fail">错误</span>'
                kind = "skip"
            elif hit:
                badge = '<span class="badge ok">命中</span>'
                kind = "hit"
            else:
                badge = '<span class="badge fail">未命中</span>'
                kind = "miss"
            box = item.get("box")
            box_text = f"{box[0]}, {box[1]} · {box[2]}×{box[3]}" if isinstance(box, (list, tuple)) and len(box) == 4 else "-"
            node_html = html.escape(str(item.get("node") or ""))
            if item.get("enabled") is False:
                node_html += '<span class="tag">默认禁用</span>'
            detail_html = _render_detail_cell(item)
            candidate = item.get("candidate") or {}
            search_text = " ".join(str(value or "") for value in (
                item.get("node"), item.get("pipeline"), item.get("type"),
                item.get("text"), candidate.get("text"),
            )).lower()
            rows.append(
                f'<tr data-hit="{kind}" data-search="{html.escape(search_text, quote=True)}">'
                f'<td class="idx">{html.escape(str(item.get("index", "")))}</td>'
                f'<td class="nowrap">{badge}</td>'
                f'<td class="node">{node_html}</td>'
                f'<td class="pipe">{html.escape(str(item.get("pipeline") or ""))}</td>'
                f'<td class="nowrap"><span class="muted">{html.escape(str(item.get("type") or ""))}</span></td>'
                f'<td class="num">{html.escape(box_text)}</td>'
                f'<td>{detail_html}</td>'
                f'<td class="num muted">{html.escape(_format_ms(item.get("elapsed_ms")))}</td>'
                "</tr>"
            )
        if not rows:
            rows.append('<tr><td colspan="8" class="empty">没有识别结果。</td></tr>')
        image_html = ""
        annotated = str(shot.get("annotated") or "")
        if annotated:
            image_html = (
                f'<div class="shot-img"><a href="{html.escape(annotated, quote=True)}" target="_blank" rel="noopener">'
                f'<img src="{html.escape(annotated, quote=True)}" alt="识别标注图" loading="lazy"></a></div>'
            )
        res_warn = str(shot.get("resolution_warning") or "")
        res_warn_html = f'<div class="res-warn">{html.escape(res_warn)}</div>' if res_warn else ""
        sections.append(
            '<section class="shot">'
            '<div class="shot-head">'
            f'<p class="shot-title">截图 {shot.get("index", "")} · {html.escape(str(shot.get("name") or ""))}</p>'
            f'<div class="shot-meta">{html.escape(size_text)} · 命中 {hit_count} / {len(results)} · '
            f'耗时 {html.escape(_format_ms(shot.get("elapsed_ms")))} · 路径：<code>{html.escape(str(shot.get("path") or ""))}</code></div>'
            '</div>'
            f'{res_warn_html}{image_html}'
            '<div class="table-wrap"><table>'
            '<thead><tr><th>#</th><th>结果</th><th>节点</th><th>管线</th><th>类型</th>'
            '<th>识别框（x, y · w×h）</th><th>分数 / 文本 / 候选</th><th>耗时</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>'
            '</section>'
        )
    if not sections:
        sections.append('<section><div class="empty">没有截图结果。</div></section>')

    generated = html.escape(str(report.get("generated_at") or ""))
    region = html.escape(str(report.get("region") or "").upper())
    mode_escaped = html.escape(mode_label)
    out_note = html.escape(str(report.get("root") or ""))
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MaaFgo 离线截图识别调试</title>
<style>{_REPORT_CSS}</style>
</head>
<body>
<main>
<header>
  <div>
    <h1>MaaFgo 离线截图识别调试 <span class="muted" style="font-size:13px;font-weight:400">PC 端</span></h1>
    <div class="meta">生成时间：{generated}　区服资源：{region}　模式：{mode_escaped}　项目：<code>{out_note}</code></div>
  </div>
  <button type="button" onclick="location.reload()" style="border:1px solid var(--line);background:var(--panel);color:var(--text);border-radius:8px;padding:8px 14px;cursor:pointer">刷新</button>
</header>
<div class="cards">{cards_html}</div>
{warnings_html}
<section>
  <div class="toolbar">
    <input id="q" type="search" placeholder="搜索节点、管线、识别文本、候选文本…">
    <div class="seg">
      <button type="button" data-filter="all" class="active">全部</button>
      <button type="button" data-filter="hit">仅命中</button>
      <button type="button" data-filter="miss">仅未命中/错误</button>
    </div>
    <span id="visible" class="muted small"></span>
  </div>
</section>
{''.join(sections)}
<footer>离线调试：不连接设备、不点击游戏、不修改资源；表中 <code>#n</code> 对应标注图中的矩形编号。截图与识别框坐标均按原图分辨率计算；报告中的节点名、文本与路径仅保存在本机。</footer>
</main>
<script>{_REPORT_JS}</script>
</body>
</html>
"""
