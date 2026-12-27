#!/usr/bin/env python3
"""
多游戏排期定时同步脚本（单文件直写 schedule-data.js + 独立规则校验双重终审）
调度器只需执行: python sync_schedule.py --work-dir "D:/gacha-schedule"
"""

import argparse
import calendar
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ_UTC8 = timezone(timedelta(hours=8))


# ==================== 工具函数 ====================
def load_dotenv(env_path: Path) -> None:
    """可选加载同目录 .env 文件；不存在时直接跳过，不影响 .claude/settings.json"""
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def setup_logger(log_dir: Path, today_str: str) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("gacha_sync")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        fh = logging.FileHandler(log_dir / f"sync-{today_str}.log", encoding="utf-8")
        fh.setFormatter(fmt)
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(fh)
        logger.addHandler(sh)
    return logger


def atomic_write_text(path: Path, content: str) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)


def add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta
    return total // 12, (total % 12) + 1


def calculate_timeline_window(now_utc8: datetime) -> tuple[str, str]:
    """25号只扩右边界，1号再切左边界"""
    start_str = f"{now_utc8.year:04d}-{now_utc8.month:02d}-01"
    months_ahead = 2 if now_utc8.day >= 25 else 1
    end_y, end_m = add_months(now_utc8.year, now_utc8.month, months_ahead)
    end_d = calendar.monthrange(end_y, end_m)[1]
    end_str = f"{end_y:04d}-{end_m:02d}-{end_d:02d}"
    return start_str, end_str


def load_schedule_js(js_path: Path, now_utc8: datetime, logger: logging.Logger) -> dict:
    if js_path.exists():
        raw_js = js_path.read_text(encoding="utf-8")
        match = re.search(r"window\.GACHA_SCHEDULE_DATA\s*=\s*(\{.*\})\s*;?\s*$", raw_js, re.S)
        if not match:
            raise RuntimeError(f"无法解析 {js_path.name}，请确保其为标准 JSON 结构的 window.GACHA_SCHEDULE_DATA = {{...}};")
        data = json.loads(match.group(1))
        data.setdefault("meta", {})
        data.setdefault("timeline", {"storageKey": "gacha_gantt_persistent_v1"})
        data.setdefault("events", [])
        data.setdefault("highlights", [])
        data.setdefault("monthlyPasses", [])
        return data

    logger.warning("未找到 %s，将初始化空白数据文件。", js_path.name)
    start_str, end_str = calculate_timeline_window(now_utc8)
    return {
        "meta": {},
        "timeline": {"start": start_str, "end": end_str, "storageKey": "gacha_gantt_persistent_v1"},
        "events": [],
        "highlights": [],
        "monthlyPasses": [],
    }


def backup_schedule_js(js_path: Path, backup_dir: Path, keep: int = 30) -> None:
    if not js_path.exists():
        return
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(TZ_UTC8).strftime("%Y%m%d-%H%M%S")
    shutil.copy2(js_path, backup_dir / f"schedule-data-{ts}.js")
    backups = sorted(backup_dir.glob("schedule-data-*.js"))
    for old in backups[:-keep]:
        old.unlink(missing_ok=True)


def build_existing_context(state: dict, today_str: str) -> str:
    """提取未结束及待转正的既有条目（含 series），供 Claude CLI 核对防重"""
    active = []
    for ev in state.get("events", []):
        end_date = ev.get("end") or ev.get("start") or ""
        if end_date >= today_str or ev.get("confidence") == "estimated":
            item = {
                "id": ev.get("id"),
                "game": ev.get("game"),
                "title": ev.get("title"),
                "start": ev.get("start"),
                "end": ev.get("end"),
                "confidence": ev.get("confidence", "confirmed"),
            }
            if ev.get("series"):
                item["series"] = ev["series"]
            active.append(item)
    return json.dumps(active, ensure_ascii=False)


def build_full_prompt(
    prompt_file: Path, state: dict, now_utc8: datetime, mode: str, draft_rel_path: str
) -> str:
    today_str = now_utc8.strftime("%Y-%m-%d")
    weekday_cn = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][now_utc8.weekday()]
    rules = prompt_file.read_text(encoding="utf-8") if prompt_file.exists() else ""
    existing_json = build_existing_context(state, today_str)

    mode_desc = (
        "25日六维全量核对与下月排期预录（时间窗左边界不变，右边界由脚本自动扩展）"
        if mode == "monthly"
        else f"每日近48小时增量同步（{'周四重点复核' if now_utc8.weekday() == 3 else '常规巡检'}）"
    )

    execution_protocol = f"""
【强制执行与自检自修闭环】
1. 禁止直接修改 `schedule-data.js`。
2. 联网检索完毕后，使用 Write 工具将纯 JSON 补丁写入临时草稿文件：`{draft_rel_path}`。
   JSON 顶层结构：
   {{
     "mode": "{mode}",
     "summary": "简明中文变动摘要，若无变动填：今日无新增或变更排期",
     "ADD_EVENTS": [],
     "UPDATE_EVENTS": {{}},
     "CANCEL_EVENTS": [],
     "HIGHLIGHTS_PATCH": null
   }}
3. 写入草稿后，必须使用 Bash 工具运行校验命令：
   `python validate_patch.py --patch {draft_rel_path} --baseline schedule-data.js`
4. 若校验返回 `[FAIL]`，请严格根据错误原因与修复建议修改 `{draft_rel_path}` 并重新运行上述校验命令，直到输出 `[PASS]` 为止。
5. 校验通过后，回复一句简短的中文完成摘要即可结束。
""".strip()

    return (
        f"当前时间: {today_str} ({weekday_cn}, UTC+8)\n"
        f"本次执行模式: {mode_desc}\n\n"
        f"{execution_protocol}\n\n"
        f"【当前已收录的进行中/待转正活动（更新时必须沿用原 id，同 series 深渊严禁重复新增）】\n"
        f"{existing_json}\n\n"
        f"【同步规则】\n"
        f"{rules}\n"
    )


def invoke_claude_cli(
    prompt: str, claude_bin: str, work_dir: Path, timeout: int, max_turns: int, logger: logging.Logger
) -> str:
    resolved_bin = shutil.which(claude_bin) or claude_bin
    cmd = [
        resolved_bin,
        "-p",
        "--allowedTools", "WebSearch,WebFetch,Write,Bash(python validate_patch.py *)",
        "--max-turns", str(max_turns),
        "--output-format", "text",
    ]
    logger.info("调用 Claude CLI: %s (cwd=%s, max_turns=%d, timeout=%ss)", resolved_bin, work_dir, max_turns, timeout)
    proc = subprocess.run(
        cmd,
        input=prompt,
        text=True,
        encoding="utf-8",
        capture_output=True,
        cwd=str(work_dir),
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Claude CLI 退出码 {proc.returncode}，stderr:\n{proc.stderr.strip()}")
    return proc.stdout.strip()


def run_final_validation(work_dir: Path, draft_path: Path, js_path: Path, logger: logging.Logger) -> None:
    """落盘前由主脚本独立复验一次（Trust, but Verify）"""
    validator = work_dir / "validate_patch.py"
    if not validator.exists():
        raise RuntimeError(f"未找到校验脚本: {validator}")
    proc = subprocess.run(
        [sys.executable, str(validator), "--patch", str(draft_path), "--baseline", str(js_path)],
        text=True,
        encoding="utf-8",
        capture_output=True,
        cwd=str(work_dir),
        check=False,
    )
    if proc.stdout.strip():
        logger.info("终审校验输出:\n%s", proc.stdout.strip())
    if proc.returncode != 0:
        raise RuntimeError(f"终审校验未通过 (exit={proc.returncode})，已中止落盘！\n{proc.stderr.strip()}")


def merge_patch(state: dict, patch: dict, now_utc8: datetime, mode: str) -> tuple[dict, dict]:
    new_state = json.loads(json.dumps(state))
    stats = {"added": 0, "updated": 0, "canceled": 0, "timeline_changed": False, "highlights_changed": False}

    calc_start, calc_end = calculate_timeline_window(now_utc8)
    tl = new_state.setdefault("timeline", {"storageKey": "gacha_gantt_persistent_v1"})
    if tl.get("start") != calc_start or tl.get("end") != calc_end:
        tl["start"] = calc_start
        tl["end"] = calc_end
        stats["timeline_changed"] = True

    event_map = {ev["id"]: ev for ev in new_state.get("events", []) if ev.get("id")}
    order = [ev["id"] for ev in new_state.get("events", []) if ev.get("id")]

    for ev_id in patch.get("CANCEL_EVENTS") or []:
        if ev_id in event_map:
            del event_map[ev_id]
            stats["canceled"] += 1

    for ev_id, fields in (patch.get("UPDATE_EVENTS") or {}).items():
        if ev_id in event_map:
            event_map[ev_id].update(fields)
            stats["updated"] += 1

    for ev in patch.get("ADD_EVENTS") or []:
        ev_copy = dict(ev)
        ev_copy.setdefault("end", ev_copy["start"])
        if ev_copy["id"] in event_map:
            event_map[ev_copy["id"]].update(ev_copy)
            stats["updated"] += 1
        else:
            event_map[ev_copy["id"]] = ev_copy
            order.append(ev_copy["id"])
            stats["added"] += 1

    new_state["events"] = [event_map[eid] for eid in order if eid in event_map]

    if isinstance(patch.get("HIGHLIGHTS_PATCH"), list) and patch["HIGHLIGHTS_PATCH"]:
        new_state["highlights"] = patch["HIGHLIGHTS_PATCH"]
        stats["highlights_changed"] = True

    new_state["meta"] = {
        "updatedAt": now_utc8.isoformat(timespec="seconds"),
        "lastSyncDate": now_utc8.strftime("%Y-%m-%d"),
        "mode": mode,
        "lastSummary": patch.get("summary") or "同步完成",
    }
    return new_state, stats


def render_schedule_js(state: dict) -> str:
    updated_at = state.get("meta", {}).get("updatedAt", "")
    header = (
        "// ============================================================================\n"
        "// 多游戏限时活动跨月甘特图 — 自动生成数据文件 (schedule-data.js)\n"
        f"// 最近同步时间 (UTC+8): {updated_at}\n"
        "// 提示：此文件由 sync_schedule.py 自动维护，可直接由 index-v6.html 加载\n"
        "// ============================================================================\n\n"
    )
    return header + "window.GACHA_SCHEDULE_DATA = " + json.dumps(state, ensure_ascii=False, indent=2) + ";\n"


# ==================== 主流程 ====================
def main() -> int:
    parser = argparse.ArgumentParser(description="调用 Claude CLI 同步游戏排期并直写 schedule-data.js")
    parser.add_argument("--work-dir", default=".", help="项目根目录")
    parser.add_argument("--prompt-file", default="prompt-sync.md", help="同步规则文件相对路径")
    parser.add_argument("--claude-bin", default="claude", help="Claude CLI 可执行文件名或绝对路径")
    parser.add_argument("--mode", choices=["auto", "daily", "monthly"], default="auto", help="强制指定运行模式")
    parser.add_argument("--timeout", type=int, default=360, help="Claude CLI 超时秒数")
    parser.add_argument("--max-turns", type=int, default=12, help="Claude CLI 最大自修轮次")
    parser.add_argument("--force", action="store_true", help="忽略今日日期锁，强制重跑")
    parser.add_argument("--dry-run", action="store_true", help="仅生成并校验草稿，不写入 schedule-data.js")
    args = parser.parse_args()

    work_dir = Path(args.work_dir).resolve()
    load_dotenv(work_dir / ".env")
    claude_bin = os.environ.get("CLAUDE_BIN") or args.claude_bin

    now_utc8 = datetime.now(TZ_UTC8)
    today_str = now_utc8.strftime("%Y-%m-%d")

    logger = setup_logger(work_dir / "logs", today_str)
    js_path = work_dir / "schedule-data.js"
    lock_path = work_dir / ".last_sync_date"
    draft_rel = f"logs/draft-patch-{today_str}.json"
    draft_path = work_dir / draft_rel

    if not args.force and not args.dry_run and lock_path.exists():
        if lock_path.read_text(encoding="utf-8").strip() == today_str:
            logger.info("今日 (%s) 已完成同步，跳过重复执行（使用 --force 可强制重跑）。", today_str)
            return 0

    mode = ("monthly" if now_utc8.day == 25 else "daily") if args.mode == "auto" else args.mode
    logger.info("开始执行同步 | 日期=%s | 模式=%s", today_str, mode)

    try:
        # 清理旧草稿，防止误读上次残余文件
        draft_path.unlink(missing_ok=True)

        state = load_schedule_js(js_path, now_utc8, logger)
        prompt = build_full_prompt(work_dir / args.prompt_file, state, now_utc8, mode, draft_rel)

        cli_reply = invoke_claude_cli(prompt, claude_bin, work_dir, args.timeout, args.max_turns, logger)
        logger.info("Claude CLI 回复摘要: %s", cli_reply)

        if not draft_path.exists():
            raise RuntimeError(f"Claude CLI 未生成预期草稿文件: {draft_rel}")

        # 独立终审校验
        run_final_validation(work_dir, draft_path, js_path, logger)

        patch = json.loads(draft_path.read_text(encoding="utf-8"))
        new_state, stats = merge_patch(state, patch, now_utc8, mode)
        has_changes = any([
            stats["added"], stats["updated"], stats["canceled"],
            stats["timeline_changed"], stats["highlights_changed"],
        ])

        logger.info(
            "合并完成 | 新增=%d 更新=%d 取消=%d 时间窗变更=%s | 摘要: %s",
            stats["added"], stats["updated"], stats["canceled"],
            stats["timeline_changed"], new_state["meta"]["lastSummary"],
        )

        if args.dry_run:
            logger.info("[Dry-Run] 终审通过，草稿保留在 %s，未修改 schedule-data.js。", draft_rel)
            return 0

        if has_changes or not js_path.exists():
            backup_schedule_js(js_path, work_dir / "backups")
            atomic_write_text(js_path, render_schedule_js(new_state))
            logger.info("已备份并原子更新 %s", js_path.name)
        else:
            logger.info("今日无数据变动，保持现有 %s 不变。", js_path.name)

        lock_path.write_text(today_str, encoding="utf-8")
        return 0

    except Exception as exc:
        logger.exception("同步失败: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())