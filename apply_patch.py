#!/usr/bin/env python3
"""
将已通过校验的排期补丁 JSON 备份并原子合并到 schedule-data.js。
供 Antigravity 定时自动化或手动补录调用：
  python apply_patch.py --patch logs/draft-patch-2026-12-30.json
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

from sync_schedule import (
    TZ_UTC8,
    atomic_write_text,
    backup_schedule_js,
    load_schedule_js,
    merge_patch,
    render_schedule_js,
    run_final_validation,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="校验并合并排期补丁到 schedule-data.js")
    parser.add_argument("--patch", required=True, help="补丁 JSON 路径（相对 work-dir 或绝对路径）")
    parser.add_argument("--work-dir", default=".", help="calendar 项目目录，默认当前目录")
    parser.add_argument("--dry-run", action="store_true", help="仅校验并预览合并统计，不写入 schedule-data.js")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    logger = logging.getLogger("apply_patch")

    work_dir = Path(args.work_dir).resolve()
    patch_path = Path(args.patch)
    if not patch_path.is_absolute():
        patch_path = (work_dir / patch_path).resolve()
    js_path = work_dir / "schedule-data.js"
    lock_path = work_dir / ".last_sync_date"

    now_utc8 = datetime.now(TZ_UTC8)
    today_str = now_utc8.strftime("%Y-%m-%d")

    run_final_validation(work_dir, patch_path, js_path, logger)

    patch = json.loads(patch_path.read_text(encoding="utf-8"))
    mode = patch.get("mode") or ("monthly" if now_utc8.day == 25 else "daily")
    state = load_schedule_js(js_path, now_utc8, logger)
    new_state, stats = merge_patch(state, patch, now_utc8, mode)

    has_changes = any([
        stats["added"],
        stats["updated"],
        stats["canceled"],
        stats["timeline_changed"],
        stats["highlights_changed"],
    ])

    logger.info(
        "合并统计 | 新增=%d 更新=%d 取消=%d 时间窗变更=%s | 摘要: %s",
        stats["added"],
        stats["updated"],
        stats["canceled"],
        stats["timeline_changed"],
        new_state["meta"]["lastSummary"],
    )

    if args.dry_run:
        logger.info("[Dry-Run] 校验与合并模拟通过，未写入 schedule-data.js。")
        return 0

    if has_changes or not js_path.exists():
        backup_schedule_js(js_path, work_dir / "backups")
        atomic_write_text(js_path, render_schedule_js(new_state))
        logger.info("已备份并原子更新 %s", js_path.name)
    else:
        logger.info("今日无数据变动，保持现有 %s 不变。", js_path.name)

    lock_path.write_text(today_str, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
