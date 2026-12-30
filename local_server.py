#!/usr/bin/env python3
"""
本地静态预览与持久化保存服务（仅监听 127.0.0.1）。
启动后在浏览器访问 http://127.0.0.1:8765/index-v6.html，
点击页面「💾 保存数据」或勾选「保存月卡时同步写入 schedule-data.js」即可免弹窗直接备份并覆写 schedule-data.js。
"""

from __future__ import annotations

import argparse
import json
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from sync_schedule import atomic_write_text, backup_schedule_js

WORK_DIR = Path(__file__).resolve().parent


class CalendarHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WORK_DIR), **kwargs)

    def do_POST(self) -> None:
        if self.path != "/api/save-schedule":
            self.send_error(404, "Not Found")
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            payload = json.loads(raw)
            content = payload.get("content")
            if not isinstance(content, str) or "window.GACHA_SCHEDULE_DATA" not in content:
                raise ValueError("无效的 schedule-data.js 内容")

            # 基础合法性验证：确保能解析为有效 JSON
            match = re.search(r"window\.GACHA_SCHEDULE_DATA\s*=\s*(\{.*\})\s*;?\s*$", content, re.S)
            if not match:
                raise ValueError("无法提取 window.GACHA_SCHEDULE_DATA JSON 对象")
            json.loads(match.group(1))

            js_path = WORK_DIR / "schedule-data.js"
            backup_schedule_js(js_path, WORK_DIR / "backups")
            atomic_write_text(js_path, content)

            body = json.dumps({"ok": True}, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as exc:
            body = json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8")
            self.send_response(400)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description="启动本地甘特图服务（支持免弹窗直接写入 schedule-data.js）")
    parser.add_argument("--port", type=int, default=8765, help="监听端口，默认 8765")
    args = parser.parse_args()

    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer(("127.0.0.1", args.port), CalendarHandler)
    print(f"Calendar local server running at: http://127.0.0.1:{args.port}/index-v6.html")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
