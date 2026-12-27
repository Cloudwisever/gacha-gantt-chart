import json
import logging
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sync_schedule  # noqa: E402


def _logger():
    logger = logging.getLogger("test_gacha_sync")
    logger.handlers = [logging.NullHandler()]
    logger.propagate = False
    return logger


class SyncScheduleUsageTests(unittest.TestCase):
    def test_parse_cli_output_extracts_usage_and_reply(self):
        payload = {
            "result": "完成",
            "total_cost_usd": 0.1234,
            "usage": {
                "input_tokens": 1000,
                "output_tokens": 200,
                "cache_read_input_tokens": 50,
                "cache_creation_input_tokens": 0,
                "server_tool_use": {"web_search_requests": 3, "web_fetch_requests": 1},
            },
            "num_turns": 12,
            "duration_ms": 120000,
            "modelUsage": {"deepseek-flash": {"costBasis": "unknown"}},
        }

        reply, usage = sync_schedule.parse_cli_output(json.dumps(payload))

        self.assertEqual("完成", reply)
        self.assertEqual(0.1234, usage["cost_usd"])
        self.assertEqual("unknown", usage["cost_basis"])
        self.assertEqual(1000, usage["input_tokens"])
        self.assertEqual(200, usage["output_tokens"])
        self.assertEqual(50, usage["cache_read_input_tokens"])
        self.assertEqual(3, usage["web_search_requests"])
        self.assertEqual(1, usage["web_fetch_requests"])
        self.assertEqual(12, usage["num_turns"])
        self.assertEqual(120000, usage["duration_ms"])
        self.assertEqual("deepseek-flash", usage["model"])

    def test_parse_cli_output_falls_back_to_plain_text(self):
        reply, usage = sync_schedule.parse_cli_output("plain text\n")

        self.assertEqual("plain text", reply)
        self.assertIsNone(usage)

    def test_merge_patch_reports_only_newly_added_events(self):
        state = {
            "events": [
                {"id": "old", "game": "ak", "title": "旧活动", "start": "2026-12-01", "end": "2026-12-02"}
            ],
            "highlights": [],
            "timeline": {"start": "2026-12-01", "end": "2027-01-31"},
        }
        patch = {
            "summary": "更新旧活动并新增鸣潮活动",
            "ADD_EVENTS": [
                {
                    "id": "old",
                    "title": "更新后的旧活动",
                    "start": "2026-12-01",
                    "end": "2026-12-02",
                },
                {
                    "id": "new",
                    "game": "ww",
                    "title": "新活动",
                    "start": "2026-12-30",
                    "end": "2027-01-05",
                    "confidence": "confirmed",
                },
            ],
            "UPDATE_EVENTS": {},
            "CANCEL_EVENTS": [],
            "HIGHLIGHTS_PATCH": None,
        }

        new_state, stats = sync_schedule.merge_patch(
            state, patch, datetime(2026, 12, 27, 23, 0, tzinfo=sync_schedule.TZ_UTC8), "daily"
        )

        self.assertEqual(1, stats["added"])
        self.assertEqual(
            [{
                "id": "new",
                "game": "ww",
                "game_name": "鸣潮",
                "title": "新活动",
                "start": "2026-12-30",
                "end": "2027-01-05",
                "confidence": "confirmed",
            }],
            stats["added_events"],
        )
        old_event = next(event for event in new_state["events"] if event["id"] == "old")
        self.assertEqual("更新后的旧活动", old_event["title"])

    def test_usage_ledger_sums_today_cost_and_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp)
            first = sync_schedule.record_usage(
                work_dir,
                datetime(2026, 12, 27, 23, 0, tzinfo=sync_schedule.TZ_UTC8),
                "daily",
                True,
                {"cost_usd": 0.1, "input_tokens": 10},
                _logger(),
            )
            second = sync_schedule.record_usage(
                work_dir,
                datetime(2026, 12, 27, 23, 10, tzinfo=sync_schedule.TZ_UTC8),
                "daily",
                False,
                {"cost_usd": 0.2, "input_tokens": 20},
                _logger(),
            )
            sync_schedule.record_usage(
                work_dir,
                datetime(2026, 12, 28, 20, 30, tzinfo=sync_schedule.TZ_UTC8),
                "daily",
                False,
                {"cost_usd": 0.05, "input_tokens": 5},
                _logger(),
            )

            self.assertEqual({"calls": 1, "cost_usd": 0.1}, first)
            self.assertEqual({"calls": 2, "cost_usd": 0.3}, second)
            self.assertEqual(
                {"calls": 2, "cost_usd": 0.3},
                sync_schedule.read_daily_usage(work_dir, "2026-12-27"),
            )
            self.assertEqual(
                {"calls": 0, "cost_usd": None},
                sync_schedule.read_daily_usage(work_dir, "2026-12-26"),
            )

    def test_emit_sync_report_writes_parseable_marker(self):
        records = []

        class Capture:
            def info(self, message, *args):
                records.append(message % args if args else message)

        sync_schedule.emit_sync_report(Capture(), {"date": "2026-12-27", "status": "success"})

        prefix = "GACHA_SYNC_REPORT: "
        self.assertTrue(records[-1].startswith(prefix))
        payload = json.loads(records[-1][len(prefix):])
        self.assertEqual(1, payload["schema_version"])
        self.assertEqual("2026-12-27", payload["date"])
        self.assertEqual("success", payload["status"])


if __name__ == "__main__":
    unittest.main()
