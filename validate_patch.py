#!/usr/bin/env python3
"""
多游戏排期补丁校验脚本（支持大模型自检自修 + 落盘前独立终审）
用法:
  python validate_patch.py --patch logs/draft-patch-2026-12-27.json --baseline schedule-data.js
退出码:
  0 = 校验通过 (PASS)
  1 = 存在阻塞性错误 (FAIL)
"""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

# ==================== 常量与白名单 ====================
VALID_GAMES = {"ww", "ba", "ak", "gf2", "gi", "zzz", "ef", "ap", "al", "wows", "sp"}
VALID_TYPES = {"bar", "stream", "update"}
VALID_TAGS = {"主活动", "卡池", "高难", "活动", "福利", "签到", "版本"}
VALID_CONFIDENCE = {"confirmed", "estimated"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

KNOWN_ABYSS_SERIES = [
    "式舆防卫战", "危局强袭战",
    "幻想真境剧诗", "深境螺旋", "幽境危战",
    "逆境深塔", "冥歌海墟", "终焉矩阵",
    "总力战", "大决战", "制约解除",
    "汐变圜影", "脑力激荡",
]

# ==================== 插件化规则注册表 ====================
RULES = []


def rule(name: str):
    """装饰器：后续新增校验规则只需添加一个带 @rule 的函数即可"""
    def decorator(fn):
        RULES.append((name, fn))
        return fn
    return decorator


def add_issue(issues: list, level: str, rule_name: str, location: str, message: str, fix: str) -> None:
    issues.append({
        "level": level,
        "rule": rule_name,
        "location": location,
        "message": message,
        "fix": fix,
    })


def parse_date(val: str):
    if not isinstance(val, str) or not DATE_RE.match(val):
        return None
    try:
        return datetime.strptime(val, "%Y-%m-%d").date()
    except ValueError:
        return None


def load_baseline(baseline_path: Path) -> dict:
    if not baseline_path.exists():
        return {"events": []}
    raw = baseline_path.read_text(encoding="utf-8")
    if baseline_path.suffix == ".json":
        return json.loads(raw)
    match = re.search(r"window\.GACHA_SCHEDULE_DATA\s*=\s*(\{.*\})\s*;?\s*$", raw, re.S)
    if not match:
        raise RuntimeError(f"无法解析基线文件 {baseline_path}，请确认格式为标准 JSON。")
    return json.loads(match.group(1))


# ==================== 内置校验规则 ====================
@rule("json_schema")
def check_json_schema(patch: dict, baseline: dict, issues: list) -> None:
    if not isinstance(patch, dict):
        add_issue(issues, "ERROR", "json_schema", "root", "补丁根节点必须是 JSON 对象。", "请确保整个文件是一个合法的 {...} 对象。")
        return

    expected_types = {
        "ADD_EVENTS": list,
        "UPDATE_EVENTS": dict,
        "CANCEL_EVENTS": list,
    }
    for key, typ in expected_types.items():
        if key in patch and patch[key] is not None and not isinstance(patch[key], typ):
            add_issue(
                issues, "ERROR", "json_schema", key,
                f"字段 {key} 类型错误，期望 {typ.__name__}，实际为 {type(patch[key]).__name__}。",
                f"请将 {key} 修改为合法的 {typ.__name__} 类型。"
            )

    if "HIGHLIGHTS_PATCH" in patch and patch["HIGHLIGHTS_PATCH"] is not None:
        if not isinstance(patch["HIGHLIGHTS_PATCH"], list):
            add_issue(
                issues, "ERROR", "json_schema", "HIGHLIGHTS_PATCH",
                "HIGHLIGHTS_PATCH 必须为数组或 null。",
                "若无变动请填 null，有变动请填对象数组。"
            )


@rule("enum_and_required")
def check_enum_and_required(patch: dict, baseline: dict, issues: list) -> None:
    for idx, ev in enumerate(patch.get("ADD_EVENTS") or []):
        loc = f"ADD_EVENTS[{idx}] (id='{ev.get('id', '?')}')" if isinstance(ev, dict) else f"ADD_EVENTS[{idx}]"
        if not isinstance(ev, dict):
            add_issue(issues, "ERROR", "enum_and_required", loc, "元素必须是对象。", "请改为合法的活动对象。")
            continue

        for req in ("id", "game", "type", "title", "start"):
            if not ev.get(req):
                add_issue(issues, "ERROR", "enum_and_required", loc, f"缺少必填字段 '{req}'。", f"请补充必填字段 '{req}'。")

        if ev.get("game") and ev["game"] not in VALID_GAMES:
            add_issue(
                issues, "ERROR", "enum_and_required", loc,
                f"非法 game id: '{ev['game']}'。",
                f"game 必须属于白名单：{sorted(VALID_GAMES)}。"
            )

        ev_type = ev.get("type")
        if ev_type and ev_type not in VALID_TYPES:
            add_issue(
                issues, "ERROR", "enum_and_required", loc,
                f"非法 type: '{ev_type}'。",
                f"type 必须是 {sorted(VALID_TYPES)} 之一。"
            )

        if ev_type == "bar":
            if ev.get("tag") not in VALID_TAGS:
                add_issue(
                    issues, "ERROR", "enum_and_required", loc,
                    f"bar 类型缺少合法 tag（当前: '{ev.get('tag')}'）。",
                    f"请将 tag 设为 {sorted(VALID_TAGS)} 之一。"
                )
        elif ev_type in ("stream", "update"):
            if ev.get("tag"):
                add_issue(
                    issues, "ERROR", "enum_and_required", loc,
                    f"{ev_type} 类型节点不应填写 tag（当前: '{ev.get('tag')}'）。",
                    "请将 tag 设为空字符串 \"\" 或删除该字段。"
                )
            if ev.get("series"):
                add_issue(
                    issues, "ERROR", "enum_and_required", loc,
                    f"{ev_type} 类型为单日节点，不应填写周期 series（当前: '{ev.get('series')}'）。",
                    "周期高难/系列活动请将 type 改为 \"bar\" 并填写对应 tag（如 \"高难\"）。"
                )
            s_str = ev.get("start")
            e_str = ev.get("end") or s_str
            if s_str and e_str and s_str != e_str:
                add_issue(
                    issues, "ERROR", "enum_and_required", loc,
                    f"{ev_type} 仅用于单日前瞻直播或维护更新节点，但当前跨越多天 ({s_str} ~ {e_str})。",
                    f"若为跨日活动/福利/卡池/高难，请将 type 改为 \"bar\" 并补充合法 tag（{sorted(VALID_TAGS)}）；若确为单日节点，请令 end == start。"
                )

        conf = ev.get("confidence")
        if conf and conf not in VALID_CONFIDENCE:
            add_issue(
                issues, "ERROR", "enum_and_required", loc,
                f"非法 confidence: '{conf}'。",
                "confidence 必须是 'confirmed' 或 'estimated'。"
            )

    base_map = {e["id"]: e for e in baseline.get("events", []) if isinstance(e, dict) and e.get("id")}
    for ev_id, fields in (patch.get("UPDATE_EVENTS") or {}).items():
        if not isinstance(fields, dict):
            continue
        loc = f"UPDATE_EVENTS['{ev_id}']"
        merged = {**base_map.get(ev_id, {}), **fields}
        ev_type = merged.get("type")
        if "type" in fields and ev_type not in VALID_TYPES:
            add_issue(
                issues, "ERROR", "enum_and_required", loc,
                f"非法 type: '{ev_type}'。",
                f"type 必须是 {sorted(VALID_TYPES)} 之一。"
            )
        if ev_type == "bar" and ("type" in fields or "tag" in fields):
            if merged.get("tag") not in VALID_TAGS:
                add_issue(
                    issues, "ERROR", "enum_and_required", loc,
                    f"更新后 bar 类型缺少合法 tag（当前: '{merged.get('tag')}'）。",
                    f"请将 tag 设为 {sorted(VALID_TAGS)} 之一。"
                )
        elif ev_type in ("stream", "update") and any(k in fields for k in ("type", "start", "end", "tag", "series")):
            if merged.get("tag"):
                add_issue(
                    issues, "ERROR", "enum_and_required", loc,
                    f"{ev_type} 类型节点不应填写 tag（当前: '{merged.get('tag')}'）。",
                    "请将 tag 设为空字符串 \"\"。"
                )
            s_str = merged.get("start")
            e_str = merged.get("end") or s_str
            if s_str and e_str and s_str != e_str:
                add_issue(
                    issues, "ERROR", "enum_and_required", loc,
                    f"{ev_type} 仅用于单日节点，但更新后跨越多天 ({s_str} ~ {e_str})。",
                    "跨日活动请将 type 改为 \"bar\" 并填写合法 tag。"
                )


@rule("date_format_order")
def check_date_format_order(patch: dict, baseline: dict, issues: list) -> None:
    base_map = {e["id"]: e for e in baseline.get("events", []) if isinstance(e, dict) and e.get("id")}

    for idx, ev in enumerate(patch.get("ADD_EVENTS") or []):
        if not isinstance(ev, dict):
            continue
        loc = f"ADD_EVENTS[{idx}] (id='{ev.get('id', '?')}')"
        s_str = ev.get("start")
        e_str = ev.get("end") or s_str
        s_dt = parse_date(s_str)
        e_dt = parse_date(e_str)

        if not s_dt:
            add_issue(issues, "ERROR", "date_format_order", loc, f"start 日期非法: '{s_str}'。", "请使用真实存在的 YYYY-MM-DD 日期。")
        if not e_dt:
            add_issue(issues, "ERROR", "date_format_order", loc, f"end 日期非法: '{e_str}'。", "请使用真实存在的 YYYY-MM-DD 日期。")
        if s_dt and e_dt and e_dt < s_dt:
            add_issue(issues, "ERROR", "date_format_order", loc, f"结束日期早于开始日期 ({s_str} > {e_str})。", "请检查并修正 start 与 end。")

    for ev_id, fields in (patch.get("UPDATE_EVENTS") or {}).items():
        if not isinstance(fields, dict):
            add_issue(issues, "ERROR", "date_format_order", f"UPDATE_EVENTS['{ev_id}']", "更新内容必须是对象。", "请改为字段键值对对象。")
            continue
        old = base_map.get(ev_id, {})
        s_str = fields.get("start", old.get("start"))
        e_str = fields.get("end", old.get("end") or s_str)
        s_dt = parse_date(s_str) if s_str else None
        e_dt = parse_date(e_str) if e_str else None

        if "start" in fields and not s_dt:
            add_issue(issues, "ERROR", "date_format_order", f"UPDATE_EVENTS['{ev_id}']", f"start 日期非法: '{fields['start']}'。", "请使用合法 YYYY-MM-DD。")
        if "end" in fields and not e_dt:
            add_issue(issues, "ERROR", "date_format_order", f"UPDATE_EVENTS['{ev_id}']", f"end 日期非法: '{fields['end']}'。", "请使用合法 YYYY-MM-DD。")
        if s_dt and e_dt and e_dt < s_dt:
            add_issue(issues, "ERROR", "date_format_order", f"UPDATE_EVENTS['{ev_id}']", f"更新后日期倒挂 ({s_str} > {e_str})。", "请确保 end >= start。")


@rule("id_uniqueness")
def check_id_uniqueness(patch: dict, baseline: dict, issues: list) -> None:
    base_ids = {e["id"] for e in baseline.get("events", []) if isinstance(e, dict) and e.get("id")}
    seen_add = set()

    for idx, ev in enumerate(patch.get("ADD_EVENTS") or []):
        if not isinstance(ev, dict) or not ev.get("id"):
            continue
        eid = ev["id"]
        loc = f"ADD_EVENTS[{idx}] (id='{eid}')"
        if eid in seen_add:
            add_issue(issues, "ERROR", "id_uniqueness", loc, f"ADD_EVENTS 内部存在重复 id '{eid}'。", "请合并或删除重复条目。")
        seen_add.add(eid)

        if eid in base_ids:
            add_issue(
                issues, "ERROR", "id_uniqueness", loc,
                f"id '{eid}' 已存在于 schedule-data.js 中。",
                f"若要修改该活动，请从 ADD_EVENTS 移除并改写到 UPDATE_EVENTS['{eid}']。"
            )


@rule("target_exists")
def check_target_exists(patch: dict, baseline: dict, issues: list) -> None:
    base_ids = {e["id"] for e in baseline.get("events", []) if isinstance(e, dict) and e.get("id")}

    for ev_id in (patch.get("UPDATE_EVENTS") or {}).keys():
        if ev_id not in base_ids:
            add_issue(
                issues, "ERROR", "target_exists", f"UPDATE_EVENTS['{ev_id}']",
                f"待更新的 id '{ev_id}' 在基线中不存在。",
                "请核对传入的既有活动清单中的精确 id；若为新活动请移入 ADD_EVENTS。"
            )

    for idx, ev_id in enumerate(patch.get("CANCEL_EVENTS") or []):
        if ev_id not in base_ids:
            add_issue(
                issues, "ERROR", "target_exists", f"CANCEL_EVENTS[{idx}] (id='{ev_id}')",
                f"待取消的 id '{ev_id}' 在基线中不存在。",
                "请核对既有活动清单中的精确 id，或移除该无效项。"
            )


@rule("known_abyss_series")
def check_known_abyss_series(patch: dict, baseline: dict, issues: list) -> None:
    for idx, ev in enumerate(patch.get("ADD_EVENTS") or []):
        if not isinstance(ev, dict):
            continue
        title = str(ev.get("title") or "")
        for series_name in KNOWN_ABYSS_SERIES:
            if series_name in title and ev.get("series") != series_name:
                add_issue(
                    issues, "ERROR", "known_abyss_series",
                    f"ADD_EVENTS[{idx}] (id='{ev.get('id', '?')}')",
                    f"标题包含周期高难 '{series_name}'，但 series 字段为 '{ev.get('series')}'。",
                    f"请将 series 显式设为 \"{series_name}\"，以便触发同系列防重与同行排布。"
                )


@rule("series_overlap_and_boundary")
def check_series_overlap(patch: dict, baseline: dict, issues: list) -> None:
    """
    核心防重规则：模拟合并后的全量状态，检查本次新增/更新涉及的 (game, series)
    是否存在重叠 >= 3 天（重复录入）或 1~2 天边界碰撞（未按凌晨前一日记 end）。
    """
    # 1. 构建模拟合并后的事件表
    merged = {}
    for ev in baseline.get("events", []):
        if isinstance(ev, dict) and ev.get("id"):
            merged[ev["id"]] = dict(ev)

    touched_ids = set()
    for ev_id in patch.get("CANCEL_EVENTS") or []:
        merged.pop(ev_id, None)

    for ev_id, fields in (patch.get("UPDATE_EVENTS") or {}).items():
        if ev_id in merged and isinstance(fields, dict):
            merged[ev_id].update(fields)
            touched_ids.add(ev_id)

    for ev in patch.get("ADD_EVENTS") or []:
        if isinstance(ev, dict) and ev.get("id"):
            ev_copy = dict(ev)
            ev_copy.setdefault("end", ev_copy.get("start"))
            merged[ev_copy["id"]] = ev_copy
            touched_ids.add(ev_copy["id"])

    # 2. 按 (game, series) 分组检查
    groups = {}
    for ev in merged.values():
        series = ev.get("series")
        game = ev.get("game")
        if not series or not game:
            continue
        groups.setdefault((game, series), []).append(ev)

    for (game, series), items in groups.items():
        # 仅当该分组内有本次新增或修改的条目时才检查
        if not any(it["id"] in touched_ids for it in items):
            continue

        parsed_items = []
        for it in items:
            s_dt = parse_date(it.get("start"))
            e_dt = parse_date(it.get("end") or it.get("start"))
            if s_dt and e_dt:
                parsed_items.append((s_dt, e_dt, it))
        parsed_items.sort(key=lambda x: (x[0], x[1]))

        for i in range(len(parsed_items)):
            s1, e1, it1 = parsed_items[i]
            for j in range(i + 1, len(parsed_items)):
                s2, e2, it2 = parsed_items[j]
                if it1["id"] not in touched_ids and it2["id"] not in touched_ids:
                    continue
                overlap_days = (min(e1, e2) - max(s1, s2)).days + 1
                if overlap_days <= 0:
                    continue

                # 定位本次触发冲突的新/改条目
                target = it2 if it2["id"] in touched_ids else it1
                other = it1 if target is it2 else it2

                if overlap_days >= 3:
                    add_issue(
                        issues, "ERROR", "series_overlap",
                        f"id='{target['id']}' ({game}/{series})",
                        f"与既有条目 '{other['id']}' ({other['start']}~{other['end']}) 在同系列重叠 {overlap_days} 天，疑似重复录入同期深渊！",
                        f"请删除 ADD_EVENTS 中的 '{target['id']}'，改为在 UPDATE_EVENTS['{other['id']}'] 中沿用原 id 更新；若旧条目已废弃，请将其加入 CANCEL_EVENTS。"
                    )
                else:
                    add_issue(
                        issues, "ERROR", "series_boundary",
                        f"id='{target['id']}' ({game}/{series})",
                        f"与相邻期 '{other['id']}' ({other['start']}~{other['end']}) 存在 {overlap_days} 天首尾重叠。",
                        "若上期在次日凌晨 03:59/04:00 结算，请将上期的 end 设为新期 start 的前一天，避免甘特图挤成两行。"
                    )


@rule("recurring_series_hint")
def check_recurring_series_hint(patch: dict, baseline: dict, issues: list) -> None:
    rec_pairs = {
        (r.get("game"), r.get("series"))
        for r in (baseline.get("recurringSeries") or [])
        if isinstance(r, dict) and r.get("game") and r.get("series")
    }
    if not rec_pairs:
        return
    for idx, ev in enumerate(patch.get("ADD_EVENTS") or []):
        if not isinstance(ev, dict):
            continue
        pair = (ev.get("game"), ev.get("series"))
        if pair in rec_pairs:
            add_issue(
                issues, "WARN", "recurring_series_hint",
                f"ADD_EVENTS[{idx}] (id='{ev.get('id', '?')}')",
                f"({pair[0]}/{pair[1]}) 已配置在 recurringSeries 自动无限循环，常规轮换无需手动补录。",
                "仅当官方公告对某一期做了特殊提前/延期调档时才保留此覆盖条目；否则请移除。"
            )


@rule("source_url_hint")
def check_source_url_hint(patch: dict, baseline: dict, issues: list) -> None:
    for idx, ev in enumerate(patch.get("ADD_EVENTS") or []):
        if not isinstance(ev, dict):
            continue
        url = ev.get("sourceUrl") or ""
        if not str(url).startswith(("http://", "https://")):
            add_issue(
                issues, "WARN", "source_url_hint",
                f"ADD_EVENTS[{idx}] (id='{ev.get('id', '?')}')",
                "缺少有效的官方公告 sourceUrl。",
                "建议补充 http(s):// 开头的官方公告或社区信源链接。"
            )


# ==================== 主入口 ====================
def validate(patch_path: Path, baseline_path: Path, strict: bool = False) -> int:
    if not patch_path.exists():
        print(f"[FAIL] 补丁文件不存在: {patch_path}")
        return 1

    try:
        raw_text = patch_path.read_text(encoding="utf-8").strip()
        if raw_text.startswith("```"):
            print("[FAIL] 补丁文件包含 Markdown 代码围栏 (```)，请写入纯 JSON 内容。")
            return 1
        patch = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        print(f"[FAIL] JSON 语法解析失败: {exc}")
        print("修复建议: 请检查引号、逗号和括号是否完整，确保文件为合法纯 JSON。")
        return 1

    try:
        baseline = load_baseline(baseline_path)
    except Exception as exc:
        print(f"[FAIL] 读取基线文件失败: {exc}")
        return 1

    issues = []
    for _, rule_fn in RULES:
        rule_fn(patch, baseline, issues)

    errors = [i for i in issues if i["level"] == "ERROR"]
    warns = [i for i in issues if i["level"] == "WARN"]

    if warns:
        print(f"[WARN] 发现 {len(warns)} 条提示（不阻断）：")
        for idx, w in enumerate(warns, 1):
            print(f"  {idx}. [{w['rule']}] {w['location']} -> {w['message']} ({w['fix']})")

    if errors or (strict and warns):
        print(f"\n[FAIL] 发现 {len(errors)} 个阻塞性错误，请修复草稿文件后重新运行校验：")
        for idx, e in enumerate(errors, 1):
            print(f"  {idx}. [ERROR][{e['rule']}] {e['location']}")
            print(f"     原因: {e['message']}")
            print(f"     修复建议: {e['fix']}")
        return 1

    add_cnt = len(patch.get("ADD_EVENTS") or [])
    upd_cnt = len(patch.get("UPDATE_EVENTS") or {})
    del_cnt = len(patch.get("CANCEL_EVENTS") or [])
    print(f"[PASS] 校验通过！共 {add_cnt} 条新增、{upd_cnt} 条更新、{del_cnt} 条取消。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="校验多游戏排期增量补丁 JSON")
    parser.add_argument("--patch", required=True, help="待校验的草稿 JSON 路径")
    parser.add_argument("--baseline", default="schedule-data.js", help="当前主数据文件路径")
    parser.add_argument("--strict", action="store_true", help="严格模式：将 WARN 视为 ERROR")
    args = parser.parse_args()
    return validate(Path(args.patch), Path(args.baseline), args.strict)


if __name__ == "__main__":
    sys.exit(main())