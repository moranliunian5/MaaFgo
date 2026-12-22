"""PC 端配置备份与恢复：打包 config 下的方案、草稿与库存，支持恢复最近备份。

只处理白名单目录，排除日志、缓存、旧备份和密钥类文件；恢复前先校验整包，
写回前自动再备份当前配置，避免不可逆覆盖。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import time
from datetime import datetime
import zipfile

BACKUP_DIR = Path("config/Backups")
MANIFEST_NAME = "backup-manifest.json"
BACKUP_PREFIX = "MaaFgo-backup"
PRE_RESTORE_PREFIX = "MaaFgo-pre-restore"
SCHEMA = 1
MAX_TOTAL_BYTES = 200 * 1024 * 1024
MAX_FILES = 5000
MAX_MANIFEST_BYTES = 4 * 1024 * 1024

CATEGORIES = {
    "Battle": "config/Battle",
    "BattleEditor": "config/BattleEditor",
    "Inventory": "config/Inventory",
}
EXCLUDED_PREFIXES = (
    "config/BattleEditor/backups",
    "config/BattleEditor/ai-team",
    "config/Inventory/capture_backups",
)
EXCLUDED_SUFFIXES = (".log", ".lock", ".tmp")


class BackupError(RuntimeError):
    def __init__(self, message: str, *, pre_backup: str = ""):
        super().__init__(message)
        self.pre_backup = pre_backup


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _now_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time()).astimezone().isoformat(
        timespec="seconds"
    )


def _clean_rel(rel: str) -> str:
    rel = str(rel).replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    return rel


def is_allowed_relative(rel: str) -> bool:
    """Whether a manifest/zip path is a writable config asset path."""
    rel = _clean_rel(rel)
    if not rel or rel.startswith("/") or ":" in rel or "\\" in rel:
        return False
    path = PurePosixPath(rel)
    if path.is_absolute() or ".." in path.parts or "." in path.parts:
        return False
    parts = path.parts
    if len(parts) < 3 or parts[0] != "config" or parts[1] not in CATEGORIES:
        return False
    if parts[-1].lower().endswith(EXCLUDED_SUFFIXES):
        return False
    for excluded in EXCLUDED_PREFIXES:
        if rel == excluded or rel.startswith(excluded + "/"):
            return False
    return True


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_bytes(path: Path) -> bytes:
    return path.read_bytes()


def collect_files(root: str | Path) -> list[dict]:
    """Collect allowed local files with sha256 and size, sorted by relative path."""
    root = Path(root)
    records = []
    for category, base_rel in CATEGORIES.items():
        base = root / base_rel
        if not base.is_dir():
            continue
        for directory, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames.sort()
            dirnames[:] = [
                name for name in dirnames
                if not (Path(directory) / name).is_symlink()
                and is_allowed_relative(_clean_rel((Path(directory) / name).relative_to(root).as_posix() + "/x"))
            ]
            for filename in sorted(filenames):
                path = Path(directory) / filename
                if path.is_symlink() or not path.is_file():
                    continue
                rel = _clean_rel(path.relative_to(root).as_posix())
                if not is_allowed_relative(rel):
                    continue
                data = _read_bytes(path)
                records.append({
                    "path": rel,
                    "size": len(data),
                    "sha256": _sha256(data),
                    "category": category,
                    "_data": data,
                })
    records.sort(key=lambda item: item["path"])
    return records


def _unique_path(directory: Path, prefix: str, stamp: str) -> Path:
    target = directory / f"{prefix}-{stamp}.zip"
    suffix = 2
    while target.exists():
        target = directory / f"{prefix}-{stamp}-{suffix}.zip"
        suffix += 1
    return target


def create_backup(root: str | Path | None = None, *, prefix: str = BACKUP_PREFIX,
                  now: float | None = None) -> dict:
    root = Path(root) if root else project_root()
    stamp = datetime.fromtimestamp(now if now is not None else time.time()).strftime("%Y%m%d-%H%M%S")
    directory = root / BACKUP_DIR
    directory.mkdir(parents=True, exist_ok=True)
    records = collect_files(root)
    total_size = sum(item["size"] for item in records)
    if len(records) > MAX_FILES:
        raise BackupError(f"配置文件过多（{len(records)} 个，上限 {MAX_FILES}），已取消备份")
    if total_size > MAX_TOTAL_BYTES:
        raise BackupError(f"配置文件总大小过大（{total_size} 字节），已取消备份")
    target = _unique_path(directory, prefix, stamp)
    manifest = {
        "schema": SCHEMA,
        "created_at": _now_iso(now),
        "categories": list(CATEGORIES),
        "file_count": len(records),
        "total_size": total_size,
        "files": [
            {key: item[key] for key in ("path", "size", "sha256")}
            for item in records
        ],
    }
    fd, temp_name = tempfile.mkstemp(prefix=".backup-", suffix=".tmp", dir=directory)
    os.close(fd)
    try:
        with zipfile.ZipFile(temp_name, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for item in records:
                archive.writestr(item["path"], item["_data"])
            archive.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        os.replace(temp_name, target)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return {
        "ok": True,
        "path": str(target),
        "name": target.name,
        "created_at": manifest["created_at"],
        "file_count": len(records),
        "total_size": total_size,
        "files": manifest["files"],
    }


def _resolve_backup(root: Path, backup_path: str | Path) -> Path:
    path = Path(backup_path)
    if not path.is_absolute():
        path = root / path
    return path


def latest_backup(root: str | Path | None = None) -> Path | None:
    root = Path(root) if root else project_root()
    directory = root / BACKUP_DIR
    candidates = [
        path for path in directory.glob(f"{BACKUP_PREFIX}-*.zip")
        if path.is_file() and not path.is_symlink()
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return candidates[0]


def list_backups(root: str | Path | None = None) -> list[dict]:
    root = Path(root) if root else project_root()
    directory = root / BACKUP_DIR
    entries = []
    for path in sorted(directory.glob("MaaFgo-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
        if path.is_file() and not path.is_symlink():
            entries.append({
                "name": path.name,
                "path": str(path),
                "size": path.stat().st_size,
                "kind": "pre-restore" if path.name.startswith(PRE_RESTORE_PREFIX) else "backup",
            })
    return entries


def _target_path(root: Path, rel: str) -> Path:
    target = (root / rel).resolve()
    config_root = (root / "config").resolve()
    if not target.is_relative_to(config_root):
        raise BackupError(f"备份文件路径越界：{rel}")
    return target


def _read_manifest(archive: zipfile.ZipFile) -> tuple[dict, list[dict]]:
    try:
        info = archive.getinfo(MANIFEST_NAME)
    except KeyError:
        raise BackupError("备份包缺少 backup-manifest.json，无法恢复") from None
    if info.file_size > MAX_MANIFEST_BYTES:
        raise BackupError("备份包清单过大，无法恢复")
    try:
        manifest = json.loads(archive.read(info).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise BackupError("备份包清单损坏，无法恢复") from None
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
        raise BackupError("不支持的备份包版本，无法恢复")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise BackupError("备份包清单为空或格式错误")
    if len(files) > MAX_FILES:
        raise BackupError("备份包文件数量超过限制")
    seen = set()
    total = 0
    entries = []
    for item in files:
        if not isinstance(item, dict):
            raise BackupError("备份包清单项格式错误")
        rel = _clean_rel(item.get("path", ""))
        size = item.get("size")
        digest = item.get("sha256")
        if not is_allowed_relative(rel) or rel in seen:
            raise BackupError(f"备份包包含不允许或重复的路径：{rel or '<empty>'}")
        if type(size) is not int or size < 0 or not isinstance(digest, str) or len(digest) != 64:
            raise BackupError(f"备份包清单字段无效：{rel}")
        seen.add(rel)
        total += size
        if total > MAX_TOTAL_BYTES:
            raise BackupError("备份包解压后总大小超过限制")
        entries.append({"path": rel, "size": size, "sha256": digest.lower()})
    names = {info.filename for info in archive.infolist()}
    expected = {MANIFEST_NAME, *(item["path"] for item in entries)}
    extra = names - expected
    if extra:
        raise BackupError(f"备份包包含清单外文件：{sorted(extra)[0]}")
    missing = expected - names
    if missing:
        raise BackupError(f"备份包缺少清单内文件：{sorted(missing)[0]}")
    return manifest, entries


def validate_backup(root: str | Path, backup_path: str | Path) -> dict:
    """Validate manifest, paths, file sizes and SHA-256 without writing anything."""
    root = Path(root)
    path = _resolve_backup(root, backup_path)
    if not path.is_file():
        raise BackupError(f"备份文件不存在：{backup_path}")
    try:
        with zipfile.ZipFile(path, "r") as archive:
            manifest, entries = _read_manifest(archive)
            for item in entries:
                info = archive.getinfo(item["path"])
                if info.is_dir():
                    raise BackupError(f"备份包包含目录项：{item['path']}")
                if info.file_size != item["size"]:
                    raise BackupError(f"备份文件大小与清单不一致：{item['path']}")
                if info.file_size > MAX_TOTAL_BYTES:
                    raise BackupError(f"备份文件过大：{item['path']}")
                data = archive.read(info)
                if len(data) != item["size"] or _sha256(data) != item["sha256"]:
                    raise BackupError(f"备份文件校验失败：{item['path']}")
    except zipfile.BadZipFile:
        raise BackupError("备份文件不是有效的 zip 包") from None
    return {"manifest": manifest, "files": entries, "path": str(path)}


def restore_backup(root: str | Path | None, backup_path: str | Path | None = None, *,
                   now: float | None = None) -> dict:
    root = Path(root) if root else project_root()
    path = _resolve_backup(root, backup_path) if backup_path is not None else latest_backup(root)
    if path is None:
        raise BackupError("没有可恢复的备份；请先运行一次「配置备份与恢复」（备份操作）。")
    checked = validate_backup(root, path)
    entries = checked["files"]
    pre_backup = create_backup(root, prefix=PRE_RESTORE_PREFIX, now=now)
    temp_dir = Path(tempfile.mkdtemp(prefix=".restore-", dir=root / "config"))
    try:
        with zipfile.ZipFile(path, "r") as archive:
            for item in entries:
                rel = item["path"]
                destination = temp_dir / rel
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.read(item["path"]))
        restored = 0
        try:
            for item in entries:
                rel = item["path"]
                source = temp_dir / rel
                target = _target_path(root, rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(source, target)
                restored += 1
        except OSError as exc:
            raise BackupError(
                f"恢复中途失败（已完成 {restored}/{len(entries)}）：{exc}；"
                f"恢复前的自动备份位于 {pre_backup['path']}",
                pre_backup=pre_backup["path"],
            ) from exc
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    return {
        "ok": True,
        "path": str(path),
        "name": path.name,
        "restored": restored,
        "file_count": len(entries),
        "pre_backup": pre_backup["path"],
        "created_at": checked["manifest"].get("created_at"),
    }
