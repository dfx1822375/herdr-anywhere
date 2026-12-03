"""Tests for Codex, Claude Code, and Antigravity transcript parsing and screen diff fallback."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from pathlib import Path

from herdr_t3_bridge.agy_quota import (
    agy_snapshot_to_provider_quotas,
    parse_agy_usage_screen,
    to_t3_http_quota_response,
)
from herdr_t3_bridge.session_resolver import (
    compute_session_usage,
    extract_first_user_title,
    format_quota_reset,
    format_token_count,
    merge_provider_quotas,
    parse_t3_config_quotas,
    parse_transcript_line,
    read_codex_rate_limits,
    read_conversation_turns,
    read_transcript_events,
    screen_diff_text,
    strip_ansi,
)
from herdr_t3_bridge.sync_cli import derive_session_title


class SessionResolverTests(unittest.TestCase):
    def test_parse_codex_lines(self) -> None:
        ev_msg = parse_transcript_line(
            "codex",
            json.dumps({
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "修复已完成"}],
                },
            }),
        )
        self.assertEqual(len(ev_msg), 1)
        self.assertEqual(ev_msg[0].kind, "assistant")
        self.assertEqual(ev_msg[0].text, "修复已完成")

        ev_reason = parse_transcript_line(
            "codex",
            json.dumps({
                "type": "response_item",
                "payload": {"type": "reasoning", "summary": [{"type": "summary_text", "text": "检查配置"}]},
            }),
        )
        self.assertEqual(ev_reason[0].kind, "thought")

        ev_tool = parse_transcript_line(
            "codex",
            json.dumps({
                "type": "response_item",
                "payload": {"type": "custom_tool_call", "call_id": "c1", "name": "exec_command", "input": "ls"},
            }),
        )
        self.assertEqual(ev_tool[0].kind, "tool_call")
        self.assertEqual(ev_tool[0].tool_id, "c1")

    def test_parse_claude_lines(self) -> None:
        ev = parse_transcript_line(
            "claude",
            json.dumps({
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "分析中"},
                        {"type": "tool_use", "id": "tu1", "name": "Read", "input": {"file": "a.py"}},
                        {"type": "text", "text": "读取完成"},
                    ],
                },
            }),
        )
        self.assertEqual([e.kind for e in ev], ["thought", "tool_call", "assistant"])
        self.assertEqual(ev[2].text, "读取完成")

    def test_parse_agy_lines_and_incremental_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "transcript.jsonl")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "USER_INPUT", "content": "帮我排查"}) + "\n")
                fh.write(json.dumps({"type": "PLANNER_RESPONSE", "thinking": "看日志", "response": "定位完成"}) + "\n")

            evs1, off1 = read_transcript_events("antigravity", p, byte_offset=0)
            self.assertEqual([e.kind for e in evs1], ["user", "thought", "assistant"])

            # Append partial line without newline -> must not advance offset
            with open(p, "a", encoding="utf-8") as fh:
                fh.write('{"type": "PLANNER_RESPONSE", "response": "part')
            evs_partial, off_partial = read_transcript_events("antigravity", p, byte_offset=off1)
            self.assertEqual(evs_partial, [])
            self.assertEqual(off_partial, off1)

            # Complete the line
            with open(p, "a", encoding="utf-8") as fh:
                fh.write('2"}\n')
            evs2, off2 = read_transcript_events("antigravity", p, byte_offset=off_partial)
            self.assertEqual(len(evs2), 1)
            self.assertEqual(evs2[0].text, "part2")
            self.assertGreater(off2, off1)

    def test_ansi_strip_and_screen_diff(self) -> None:
        before = "\x1b[32muser@host:~\x1b[0m$ echo hi\n"
        after = before + "hi\n\x1b[32muser@host:~\x1b[0m$ "
        self.assertEqual(strip_ansi("\x1b[1;31mERR\x1b[0m"), "ERR")
        diff = screen_diff_text(before, after)
        self.assertIn("hi", diff)

    def test_derive_human_readable_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "transcript.jsonl")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "type": "USER_INPUT",
                    "content": '<USER_REQUEST>\n完成"\\\\wsl.localhost\\Ubuntu-22.04\\home\\demo-user\\Documents\\project-plan.md"的开发任务\n</USER_REQUEST>\n<ADDITIONAL_METADATA>time</ADDITIONAL_METADATA>',
                }) + "\n")

            t = extract_first_user_title("antigravity", p)
            self.assertIsNotNone(t)
            self.assertIn("project-plan.md", t or "")
            self.assertNotIn("wsl.localhost", t or "")

            derived = derive_session_title(
                term={"title": ""},
                provider="antigravity",
                project_name="demo-user",
                tab_name="Antigravity",
                transcript_path=p,
            )
            self.assertIn("project-plan.md", derived)

            codex_derived = derive_session_title(
                term={"title": "分析 metrics 计算流程 | demo-service"},
                provider="codex",
                project_name="demo-service",
                tab_name="Codex",
            )
            self.assertEqual(codex_derived, "分析 metrics 计算流程")

    def test_compute_session_usage_all_providers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Codex
            codex_p = os.path.join(tmp, "codex.jsonl")
            with open(codex_p, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "session_meta", "payload": {"context_window": 400000}}) + "\n")
                fh.write(json.dumps({"type": "turn_context", "payload": {"model": "gpt-5.4"}}) + "\n")
                fh.write(json.dumps({
                    "type": "token_usage_record",
                    "payload": {
                        "response_id": "r1",
                        "usage": {"input_tokens": 25000, "cached_input_tokens": 15000, "output_tokens": 500},
                    },
                }) + "\n")
                # Duplicate response_id should be deduplicated
                fh.write(json.dumps({
                    "type": "token_usage_record",
                    "payload": {
                        "response_id": "r1",
                        "usage": {"input_tokens": 25000, "cached_input_tokens": 15000, "output_tokens": 500},
                    },
                }) + "\n")
            u_codex = compute_session_usage("codex", codex_p)
            self.assertIsNotNone(u_codex)
            self.assertEqual(u_codex.requests, 1)
            self.assertEqual(u_codex.uncached_input, 10000)
            self.assertEqual(u_codex.cache_read, 15000)
            self.assertEqual(u_codex.output, 500)
            self.assertEqual(u_codex.context_window, 400000)

            # Claude
            claude_p = os.path.join(tmp, "claude.jsonl")
            with open(claude_p, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "type": "assistant",
                    "message": {
                        "id": "m1",
                        "model": "claude-opus-5",
                        "usage": {"input_tokens": 1200, "cache_read_input_tokens": 8000, "cache_creation_input_tokens": 300, "output_tokens": 400},
                    },
                }) + "\n")
                fh.write(json.dumps({"type": "cost-state", "totalCostUSD": 0.042}) + "\n")
            u_claude = compute_session_usage("claude", claude_p)
            self.assertEqual(u_claude.uncached_input, 1200)
            self.assertEqual(u_claude.cache_write, 300)
            self.assertAlmostEqual(u_claude.cost_usd, 0.042)

            # Antigravity
            agy_p = os.path.join(tmp, "agy.jsonl")
            with open(agy_p, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4",
                    "input_tokens": 2000,
                    "cache_read_tokens": 50000,
                    "output_tokens": 600,
                }) + "\n")
            u_agy = compute_session_usage("antigravity", agy_p)
            self.assertEqual(u_agy.uncached_input, 2000)
            self.assertEqual(u_agy.cache_read, 50000)
            self.assertEqual(u_agy.last_context, 52000)
            self.assertEqual(format_token_count(1_500_000), "1.50M")

    def test_codex_rate_limits_and_t3_quota_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess_dir = Path(tmp) / "sessions" / "2026" / "12" / "01"
            sess_dir.mkdir(parents=True)
            rollout = sess_dir / "rollout-2026-12-01-22222222-3333-7000-8000-000000000002.jsonl"
            rollout.write_text(
                json.dumps({
                    "timestamp": "2026-12-01T10:15:00.000Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {"input_tokens": 10000, "cached_input_tokens": 6000, "output_tokens": 500, "total_tokens": 10500},
                            "last_token_usage": {"input_tokens": 4000, "cached_input_tokens": 2000, "output_tokens": 200},
                            "model_context_window": 258400,
                        },
                        "rate_limits": {
                            "primary": {"used_percent": 25.0, "window_minutes": 300, "resets_at": 1796123618},
                            "secondary": {"used_percent": 94.0, "window_minutes": 10080, "resets_at": 1796222394},
                            "plan_type": "plus",
                        },
                    },
                }) + "\n",
                encoding="utf-8",
            )
            local_q = read_codex_rate_limits(codex_home=Path(tmp))
            self.assertIsNotNone(local_q)
            self.assertEqual(local_q.plan_type, "plus")
            self.assertEqual(len(local_q.windows), 2)
            self.assertEqual(local_q.windows[0].label, "5h 额度")
            self.assertEqual(local_q.windows[0].used_percent, 25.0)
            self.assertEqual(local_q.windows[1].label, "周额度")
            self.assertEqual(local_q.windows[1].used_percent, 94.0)

            t3_cfg = {
                "providers": [
                    {
                        "instanceId": "codex",
                        "displayName": "Codex",
                        "usageLimits": {
                            "checkedAt": "2026-12-01T10:14:00.000Z",
                            "windows": [
                                {"id": "primary", "kind": "session", "label": "Session", "usedPercent": 21, "resetsAt": "2026-12-01T11:13:37.000Z", "windowDurationMins": 300},
                                {"id": "secondary", "kind": "weekly", "label": "Weekly", "usedPercent": 93, "resetsAt": "2026-12-02T14:39:54.000Z", "windowDurationMins": 10080},
                            ],
                            "resetCredits": {"availableCount": 1},
                        },
                    },
                    {
                        "instanceId": "claudeAgent",
                        "displayName": "Claude",
                        "usageLimits": {
                            "checkedAt": "2026-12-01T10:14:00.000Z",
                            "windows": [
                                {"id": "five_hour", "kind": "session", "label": "Session", "usedPercent": 12, "resetsAt": "2026-12-01T12:00:00.000Z", "windowDurationMins": 300},
                            ],
                        },
                    },
                ]
            }
            t3_quotas = parse_t3_config_quotas(t3_cfg)
            merged = merge_provider_quotas(t3_quotas, local_q)
            self.assertEqual(len(merged), 2)
            codex_m = [q for q in merged if q.provider == "codex"][0]
            # Rollout is newer (10:15 > 10:14), so windows come from rollout while reset_credits comes from T3
            self.assertEqual(codex_m.windows[0].used_percent, 25.0)
            self.assertEqual(codex_m.reset_credits_count, 1)
            self.assertEqual(codex_m.plan_type, "plus")
            self.assertIn("约", format_quota_reset(1796123618, now_epoch=1796120000))

    def test_parse_agy_usage_screen_and_t3_http_schema(self) -> None:
        sample = """
      ▄▀▀▄        Antigravity CLI 1.5.21
     ▀▀▀▀▀▀       user@example.com (Google AI Pro)
└ Models & Quota

  Account: user@example.com

GEMINI MODELS
  Models within this group: Gemini 4 Neon, Gemini 4 Carbon

  Weekly Limit Remaining
    [████████████████████████████████████████░░░░░░░░░░] 79.64%
    Refreshes in 6d 17h 5m

  Five Hour Limit Remaining
    [████████████████████████████████████████████████░░] 96.14%
    Refreshes in 4h 57m

CLAUDE AND GPT MODELS
  Models within this group: Claude Opus 5.5, Claude Sonnet 5.5

  Weekly Limit Remaining
    [█████████████████████████░░░░░░░░░░░░░░░░░░░░░░░░░] 50.00%
    Refreshes in 5d 21h 0m

  Five Hour Limit Remaining
    [██████████████████████████████████████████████████] 100.00%
    Quota available
"""
        now_ts = 1796130000.0
        snap = parse_agy_usage_screen(sample, now_epoch=now_ts)
        self.assertIsNotNone(snap)
        self.assertEqual(snap["account"], "user@example.com")
        self.assertEqual(snap["plan"], "Google AI Pro")
        self.assertEqual(len(snap["groups"]), 2)

        http_resp = to_t3_http_quota_response(snap)
        self.assertEqual(http_resp["version"], 1)
        self.assertEqual(len(http_resp["accounts"]), 2)
        gem = http_resp["accounts"][0]
        self.assertEqual(gem["providerInstanceId"], "antigravity")
        self.assertEqual(gem["windows"][0]["kind"], "session")
        self.assertAlmostEqual(gem["windows"][0]["usedPercent"], 3.86)
        self.assertIn("resetsAt", gem["windows"][0])
        self.assertEqual(gem["windows"][1]["kind"], "weekly")
        self.assertAlmostEqual(gem["windows"][1]["usedPercent"], 20.36)

        cl = http_resp["accounts"][1]
        # Quota available -> resetsAt MUST be omitted (not null)
        self.assertNotIn("resetsAt", cl["windows"][0])
        self.assertEqual(cl["windows"][0]["usedPercent"], 0.0)
        self.assertAlmostEqual(cl["windows"][1]["usedPercent"], 50.0)

        pqs = agy_snapshot_to_provider_quotas(snap)
        self.assertEqual(len(pqs), 2)
        self.assertEqual(pqs[0].plan_type, "Google AI Pro")

    def test_read_conversation_turns_collapses_intermediate_assistant_updates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "agy.jsonl")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>第一个问题</USER_REQUEST>"}) + "\n")
                fh.write(json.dumps({"type": "PLANNER_RESPONSE", "response": "正在查看文件…", "tool_calls": [{"id": "1", "name": "read"}]}) + "\n")
                fh.write(json.dumps({"type": "PLANNER_RESPONSE", "response": "第一个最终回答"}) + "\n")
                fh.write(json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>第二个问题</USER_REQUEST>"}) + "\n")
                fh.write(json.dumps({"type": "PLANNER_RESPONSE", "response": "第二个最终回答"}) + "\n")
            turns, end_off = read_conversation_turns("antigravity", p, byte_offset=0, max_messages=10)
            self.assertEqual([t.text for t in turns], ["第一个问题", "第一个最终回答", "第二个问题", "第二个最终回答"])
            self.assertGreater(end_off, 0)


if __name__ == "__main__":
    unittest.main()
