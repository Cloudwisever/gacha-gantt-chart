#!/usr/bin/env python3
"""Launch Claude CLI for gacha schedule sync with isolated project settings.

sync_schedule.py invokes this wrapper as --claude-bin. The wrapper:
- loads Anthropic endpoint/auth from ~/.claude/settings.json env;
- overrides the model with a CLI-valid alias (strips a context suffix like [1m]);
- loads only project-local settings (our PreToolUse guard, not user hooks);
- exposes only WebSearch, WebFetch, Write and Bash to the model.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

USER_SETTINGS = Path.home() / ".claude" / "settings.json"


def resolve_claude_cmd() -> str:
    override = os.environ.get("CLAUDE_CMD_BIN")
    if override:
        return override
    found = shutil.which("claude.cmd") or shutil.which("claude")
    if found:
        return found
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidate = Path(appdata) / "npm" / "claude.cmd"
        if candidate.exists():
            return str(candidate)
    return "claude"
DEFAULT_MODEL = "deepseek-flash"
AUTH_KEYS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
APPEND_SYSTEM_PROMPT = (
    "你是排期同步执行器。只使用 WebSearch、WebFetch、Write、Bash 工具；"
    "Bash 仅允许运行 `python validate_patch.py ...`，不要探索本地文件或执行其他命令。"
    "先用 WebSearch/WebFetch 检索官方公告，再用 Write 写用户指定的 JSON 草稿。"
    "随后必须运行用户提示中的 validate_patch.py 校验命令；若 FAIL，按错误修改草稿并重跑，"
    "直到 PASS 后简短总结并结束。绝不修改 schedule-data.js 或其他文件。"
)


def load_user_env() -> dict:
    try:
        data = json.loads(USER_SETTINGS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    env = data.get("env")
    return env if isinstance(env, dict) else {}


def pick_model(env: dict) -> str:
    model = os.environ.get("GACHA_CLAUDE_MODEL") or env.get("ANTHROPIC_MODEL") or DEFAULT_MODEL
    return re.sub(r"\[[^\]]+\]$", "", str(model).strip())


def main() -> int:
    user_env = load_user_env()
    for key in AUTH_KEYS:
        value = user_env.get(key)
        if value:
            os.environ[key] = str(value)

    cmd = [
        resolve_claude_cmd(),
        "--model", pick_model(user_env),
        "--setting-sources", "local",
        "--tools", "WebSearch,WebFetch,Write,Bash",
        "--append-system-prompt", APPEND_SYSTEM_PROMPT,
        *sys.argv[1:],
    ]
    return subprocess.call(cmd)


if __name__ == "__main__":
    sys.exit(main())
