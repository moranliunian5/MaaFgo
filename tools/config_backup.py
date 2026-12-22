"""PC 端配置备份/恢复命令行（与 MXU 任务「配置备份与恢复」共用核心）。

用法：
    python tools/config_backup.py --backup
    python tools/config_backup.py --list
    python tools/config_backup.py --restore-latest
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent" / "custom"))
import config_backup  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="MaaFgo 配置备份与恢复（PC 端）")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--backup", action="store_true", help="备份当前配置到 config/Backups")
    group.add_argument("--restore-latest", action="store_true", help="恢复最近一次备份（先自动备份当前配置）")
    group.add_argument("--list", action="store_true", help="列出已有备份")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    try:
        if args.list:
            items = config_backup.list_backups(ROOT)
            if args.json:
                print(json.dumps(items, ensure_ascii=False, indent=2))
            else:
                if not items:
                    print("暂无备份（config/Backups 为空）。")
                for item in items:
                    print(f"{item['name']}  ({item['size']} 字节, {item['kind']})")
            return 0
        if args.backup:
            result = config_backup.create_backup(ROOT)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(f"已备份 {result['file_count']} 个文件（{result['total_size']} 字节）：{result['path']}")
            return 0
        result = config_backup.restore_backup(ROOT)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(
                f"已从 {result['name']} 恢复 {result['restored']} 个文件；"
                f"恢复前自动备份：{result['pre_backup']}"
            )
        return 0
    except config_backup.BackupError as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
