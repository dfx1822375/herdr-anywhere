"""Tests for HerdrAcpServer protocol handling, prompt unwrapping, permissions, and auto-resume."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest

from herdr_t3_bridge.acp_server import HerdrAcpServer, extract_clean_user_prompt
from herdr_t3_bridge.registry import BindingRegistry, SessionBinding


class FakeCore:
    def __init__(self) -> None:
        self.terminals: dict[str, dict] = {}
        self.sent: list[tuple[str, str]] = []
        self.keys: list[tuple[str, list[str]]] = []
        self.run_calls: list[dict] = []
        self.screens: dict[str, str] = {}
        self.on_send = None

    def hello(self) -> dict:
        return {"core": {"id": "core-1234", "name": "wsl"}}

    def doc_get(self, name: str = "herdr-app"):
        return {"spaces": [{"id": "sp-existing", "folder": "/tmp", "tabs": []}]}, 1

    def terminal_list(self, *, all_terminals: bool = False, labels=None):
        return [t for t in self.terminals.values() if all_terminals or t.get("state") == "live"]

    def terminal_get(self, addr: str):
        return self.terminals.get(addr)

    def terminal_read(self, addr: str, *, history: int = 0) -> str:
        return self.screens.get(addr, "")

    def terminal_send(self, addr: str, text: str):
        self.sent.append((addr, text))
        if self.on_send:
            self.on_send(addr, text)
        return {}

    def terminal_keys(self, addr: str, keys: list[str]):
        self.keys.append((addr, list(keys)))
        # Simulate unblocking after permission key sent
        if addr in self.terminals:
            self.terminals[addr]["status"] = {"state": "idle", "app": "codex"}
            self.terminals[addr]["turn"] = int(self.terminals[addr].get("turn", 0)) + 1
        return {}

    def terminal_interrupt(self, addr: str):
        return {}

    def terminal_label(self, addr: str, labels: dict[str, str]):
        if addr in self.terminals:
            self.terminals[addr].setdefault("labels", {}).update(labels)
        return {}

    def terminal_run(self, **kwargs):
        self.run_calls.append(kwargs)
        addr = f"t{90 + len(self.run_calls)}"
        t = {
            "address": addr,
            "state": "live",
            "created_ms": 9999,
            "cwd": kwargs["cwd"],
            "labels": dict(kwargs["labels"]),
            "status": {"state": "idle", "app": "codex"},
            "reported": True,
            "turn": 1,
        }
        self.terminals[addr] = t
        return t

    def close(self) -> None:
        pass


class CollectingWriter:
    def __init__(self, on_message=None) -> None:
        self.messages: list[dict] = []
        self._on_message = on_message

    def write(self, data: str) -> int:
        for ln in data.splitlines():
            if ln.strip():
                obj = json.loads(ln)
                self.messages.append(obj)
                if self._on_message:
                    self._on_message(obj)
        return len(data)

    def flush(self) -> None:
        pass


class AcpServerTests(unittest.TestCase):
    def test_extract_clean_user_prompt_unwraps_t3_instructions(self) -> None:
        blocks = [
            {
                "type": "text",
                "text": (
                    "<t3_code_instructions>LONG SYSTEM TEXT</t3_code_instructions>\n\n"
                    "<user_request>\n[T3 Code: this message came through T3 Code's tools, not from the user typing in this chat.]\n\n"
                    "请检查接口返回值\n</user_request>"
                ),
            },
            {"type": "text", "text": "<runtime_info>info</runtime_info>"},
        ]
        self.assertEqual(extract_clean_user_prompt(blocks), "请检查接口返回值")
        self.assertEqual(extract_clean_user_prompt([{"type": "text", "text": "直接打字消息"}]), "直接打字消息")

    def test_initialize_and_lazy_session_new_do_not_spawn_terminals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core = FakeCore()
            reg = BindingRegistry(os.path.join(tmp, "bindings.json"))
            out = CollectingWriter()
            srv = HerdrAcpServer(core=core, registry=reg, stdin=io.StringIO(""), stdout=out)

            srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 2}})
            init_res = out.messages[-1]["result"]
            self.assertEqual(init_res["protocolVersion"], 1)
            self.assertTrue(init_res["agentCapabilities"]["loadSession"])
            self.assertIn("list", init_res["agentCapabilities"]["sessionCapabilities"])

            srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": tmp}})
            new_res = [m for m in out.messages if m.get("id") == 2][0]["result"]
            self.assertEqual(len(new_res["models"]["availableModels"]), 3)
            self.assertEqual(len(core.run_calls), 0)

            srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "session/delete", "params": {"sessionId": new_res["sessionId"]}})
            self.assertEqual(len(core.run_calls), 0)

    def test_prompt_streams_codex_transcript_and_handles_permission_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = os.path.join(tmp, "rollout-demo.jsonl")
            with open(tpath, "w", encoding="utf-8") as fh:
                fh.write("")

            core = FakeCore()
            core.terminals["t1"] = {
                "address": "t1",
                "state": "live",
                "created_ms": 1000,
                "cwd": tmp,
                "status": {"state": "idle", "app": "codex"},
                "reported": True,
                "turn": 1,
                "labels": {"herdr.space": "sp-existing"},
            }
            core.screens["t1"] = "Allow command `pytest`? [Enter=Allow / Esc=Deny]"

            reg = BindingRegistry(os.path.join(tmp, "bindings.json"))
            reg.upsert(
                SessionBinding(
                    binding_id="b-1",
                    terminal_address="t1",
                    created_ms=1000,
                    core_id="core-1234",
                    provider="codex",
                    native_session_id="01a22f01-0000-7000-8000-000000000001",
                    transcript_path=tpath,
                    cwd=tmp,
                    project_name="demo",
                    title="Demo Codex",
                    space_id="sp-existing",
                    tab_id="tb-1",
                )
            )

            srv_holder: list[HerdrAcpServer] = []

            def auto_approve(msg: dict) -> None:
                if msg.get("method") == "session/request_permission":
                    # Simulate user tapping "Allow" on phone
                    def reply() -> None:
                        time.sleep(0.05)
                        with open(tpath, "a", encoding="utf-8") as fh:
                            fh.write(json.dumps({
                                "type": "response_item",
                                "payload": {
                                    "type": "message",
                                    "role": "assistant",
                                    "content": [{"type": "output_text", "text": "单测已全部通过。"}],
                                },
                            }) + "\n")
                        srv_holder[0].handle_message({
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "result": {"outcome": {"outcome": "selected", "optionId": "allow_once"}},
                        })
                    threading.Thread(target=reply, daemon=True).start()

            def on_send(addr: str, _txt: str) -> None:
                # Transition into blocked state requiring permission
                core.terminals[addr]["status"] = {"state": "blocked", "app": "codex"}

            core.on_send = on_send
            out = CollectingWriter(on_message=auto_approve)
            srv = HerdrAcpServer(core=core, registry=reg, stdin=io.StringIO(""), stdout=out)
            srv_holder.append(srv)

            srv.handle_message({
                "jsonrpc": "2.0",
                "id": 10,
                "method": "session/prompt",
                "params": {
                    "sessionId": "b-1",
                    "prompt": [{"type": "text", "text": "<user_request>跑一下单测</user_request>"}],
                },
            })
            for t in srv._active_workers:
                t.join(timeout=5)

            self.assertEqual(core.sent, [("t1", "跑一下单测")])
            self.assertEqual(core.keys, [("t1", ["enter"])])
            agent_texts = [
                m["params"]["update"]["content"]["text"]
                for m in out.messages
                if m.get("method") == "session/update"
                and m["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
            ]
            self.assertTrue(any("单测已全部通过" in txt for txt in agent_texts))
            final = [m for m in out.messages if m.get("id") == 10][0]
            self.assertEqual(final["result"]["stopReason"], "end_turn")

    def test_auto_resume_when_original_terminal_exited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core = FakeCore()
            # Original t1 is finished (exited)
            core.terminals["t1"] = {"address": "t1", "state": "finished", "created_ms": 1000, "cwd": tmp}
            reg = BindingRegistry(os.path.join(tmp, "bindings.json"))
            reg.upsert(
                SessionBinding(
                    binding_id="b-res",
                    terminal_address="t1",
                    created_ms=1000,
                    core_id="core-1234",
                    provider="codex",
                    native_session_id="01a22f01-1111-7000-8000-000000000002",
                    transcript_path=None,
                    cwd=tmp,
                    project_name="demo",
                    title="Exited Codex",
                    space_id="sp-existing",
                    tab_id="tb-old",
                )
            )

            def on_send(addr: str, _txt: str) -> None:
                core.screens[addr] = "Resumed reply OK"
                core.terminals[addr]["turn"] = int(core.terminals[addr].get("turn", 0)) + 1

            core.on_send = on_send
            out = CollectingWriter()
            srv = HerdrAcpServer(core=core, registry=reg, stdin=io.StringIO(""), stdout=out)
            srv.handle_message({
                "jsonrpc": "2.0",
                "id": 20,
                "method": "session/prompt",
                "params": {"sessionId": "b-res", "prompt": [{"type": "text", "text": "继续"}]},
            })
            for t in srv._active_workers:
                t.join(timeout=5)

            self.assertEqual(len(core.run_calls), 1)
            argv = core.run_calls[0]["argv"]
            self.assertIn("resume", argv)
            self.assertIn("01a22f01-1111-7000-8000-000000000002", argv)
            self.assertEqual(core.run_calls[0]["labels"]["herdr.space"], "sp-existing")
            self.assertEqual(core.sent[0][0], "t91")
            self.assertEqual(core.sent[0][1], "继续")
            updated = reg.get("b-res")
            self.assertIsNotNone(updated)
            self.assertEqual(updated.terminal_address, "t91")

    def test_slash_sessions_resume_live_and_new(self) -> None:
        from unittest.mock import patch
        from herdr_t3_bridge.session_resolver import DiskHistorySession, ProviderQuota, QuotaWindow

        with tempfile.TemporaryDirectory() as tmp:
            core = FakeCore()
            core.terminals["t1"] = {
                "address": "t1",
                "state": "live",
                "created_ms": 1000,
                "cwd": tmp,
                "title": "会话一",
                "status": {"state": "idle", "app": "codex"},
                "reported": True,
                "turn": 1,
                "labels": {"herdr.space": "sp-existing"},
            }
            core.terminals["t2"] = {
                "address": "t2",
                "state": "live",
                "created_ms": 2000,
                "cwd": tmp,
                "title": "会话二",
                "status": {"state": "working", "app": "claude"},
                "reported": True,
                "turn": 2,
                "labels": {"herdr.space": "sp-existing"},
            }
            reg = BindingRegistry(os.path.join(tmp, "bindings.json"))
            reg.upsert(
                SessionBinding(
                    binding_id="b-sw",
                    terminal_address="t1",
                    created_ms=1000,
                    core_id="core-1234",
                    provider="codex",
                    native_session_id=None,
                    transcript_path=None,
                    cwd=tmp,
                    project_name="demo",
                    title="会话一",
                    space_id="sp-existing",
                    tab_id="tb-1",
                )
            )

            hist = [
                DiskHistorySession(
                    provider="codex",
                    native_session_id="01a22f01-9999-7000-8000-000000000009",
                    transcript_path=os.path.join(tmp, "missing.jsonl"),
                    cwd=tmp,
                    title="昨天排查的日志",
                    updated_at="2026-11-30T10:00:00Z",
                    mtime=1700000000.0,
                )
            ]

            srv_holder: list[HerdrAcpServer] = []

            def auto_pick_second(msg: dict) -> None:
                if msg.get("method") == "elicitation/create":
                    def reply() -> None:
                        time.sleep(0.05)
                        srv_holder[0].handle_message({
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "result": {"action": "accept", "content": {"session": "2"}},
                        })
                    threading.Thread(target=reply, daemon=True).start()

            out = CollectingWriter(on_message=auto_pick_second)
            srv = HerdrAcpServer(core=core, registry=reg, stdin=io.StringIO(""), stdout=out)
            srv_holder.append(srv)

            fake_quotas = [
                ProviderQuota(
                    provider="codex",
                    display_name="Codex",
                    plan_type="plus",
                    reset_credits_count=1,
                    windows=(
                        QuotaWindow("primary", "session", "5h 额度", 21.0, resets_at_epoch=1796123618, window_minutes=300),
                        QuotaWindow("secondary", "weekly", "周额度", 93.0, resets_at_epoch=1796222394, window_minutes=10080),
                    ),
                )
            ]

            with patch("herdr_t3_bridge.acp_server.list_disk_history_sessions", return_value=hist), \
                 patch.object(srv, "_rename_t3_thread_best_effort"), \
                 patch.object(srv, "_collect_provider_quotas", return_value=fake_quotas):
                # 1. `/resume` without args pops native elicitation picker card & switches immediately to choice #2 (live t2)!
                srv.handle_message({
                    "jsonrpc": "2.0",
                    "id": 31,
                    "method": "session/prompt",
                    "params": {"sessionId": "b-sw", "prompt": [{"type": "text", "text": "/resume"}]},
                })
                for t in srv._active_workers:
                    t.join(timeout=5)

                elic_reqs = [m for m in out.messages if m.get("method") == "elicitation/create"]
                self.assertEqual(len(elic_reqs), 1)
                one_of = elic_reqs[0]["params"]["requestedSchema"]["properties"]["session"]["oneOf"]
                self.assertEqual(len(one_of), 3)
                self.assertIn("会话二", one_of[1]["title"])
                self.assertEqual(reg.get("b-sw").terminal_address, "t2")
                self.assertEqual(len(core.run_calls), 0)

                # 2. `/resume 3` launches disk history session via `codex --no-daemon resume <uuid>`
                srv.handle_message({
                    "jsonrpc": "2.0",
                    "id": 33,
                    "method": "session/prompt",
                    "params": {"sessionId": "b-sw", "prompt": [{"type": "text", "text": "/resume 3"}]},
                })
                for t in srv._active_workers:
                    t.join(timeout=5)
                self.assertEqual(len(core.run_calls), 1)
                self.assertIn("01a22f01-9999-7000-8000-000000000009", core.run_calls[0]["argv"])
                self.assertEqual(reg.get("b-sw").terminal_address, "t91")

                # 3. `/status` displays token usage block
                srv.handle_message({
                    "jsonrpc": "2.0",
                    "id": 35,
                    "method": "session/prompt",
                    "params": {"sessionId": "b-sw", "prompt": [{"type": "text", "text": "/status"}]},
                })
                for t in srv._active_workers:
                    t.join(timeout=5)
                status_texts = [
                    m["params"]["update"]["content"]["text"]
                    for m in out.messages
                    if m.get("method") == "session/update"
                    and m["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
                ]
                self.assertTrue(any(
                    "当前绑定状态" in txt
                    and "5h 额度" in txt
                    and "已用 **21%**" in txt
                    and "周额度" in txt
                    and "已用 **93%**" in txt
                    and "⚠️" in txt
                    and "用量" in txt
                    for txt in status_texts
                ))

                # 4. `/new claude` spawns a fresh Claude Code session in the same directory
                srv.handle_message({
                    "jsonrpc": "2.0",
                    "id": 34,
                    "method": "session/prompt",
                    "params": {"sessionId": "b-sw", "prompt": [{"type": "text", "text": "/new claude"}]},
                })
                for t in srv._active_workers:
                    t.join(timeout=5)
                self.assertEqual(len(core.run_calls), 2)
                self.assertIn("claude", core.run_calls[1]["argv"])
                self.assertEqual(reg.get("b-sw").provider, "claude")

    def test_sync_command_and_auto_catchup_for_pc_turns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = os.path.join(tmp, "transcript.jsonl")
            with open(tpath, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>电脑端第1轮</USER_REQUEST>"}) + "\n")
                fh.write(json.dumps({"type": "PLANNER_RESPONSE", "response": "电脑端第1轮回复"}) + "\n")

            core = FakeCore()
            core.terminals["t1"] = {
                "address": "t1",
                "state": "live",
                "created_ms": 1000,
                "cwd": tmp,
                "title": "AGY",
                "status": {"state": "idle", "app": "antigravity"},
                "reported": True,
                "turn": 1,
                "labels": {"herdr.space": "sp-existing"},
            }
            reg = BindingRegistry(os.path.join(tmp, "bindings.json"))
            reg.upsert(
                SessionBinding(
                    binding_id="b-sync",
                    terminal_address="t1",
                    created_ms=1000,
                    core_id="core-1234",
                    provider="antigravity",
                    native_session_id="11111111-2222-4000-8000-000000000001",
                    transcript_path=tpath,
                    cwd=tmp,
                    project_name="demo",
                    title="AGY",
                    space_id="sp-existing",
                    tab_id="tb-1",
                )
            )

            out = CollectingWriter()
            srv = HerdrAcpServer(core=core, registry=reg, stdin=io.StringIO(""), stdout=out)

            # 1. `/sync` pulls initial turns and records last_synced_offset
            srv.handle_message({
                "jsonrpc": "2.0",
                "id": 41,
                "method": "session/prompt",
                "params": {"sessionId": "b-sync", "prompt": [{"type": "text", "text": "/sync"}]},
            })
            for t in srv._active_workers:
                t.join(timeout=5)
            chunks = [
                m["params"]["update"]["content"]["text"]
                for m in out.messages
                if m.get("method") == "session/update"
                and m["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
            ]
            self.assertTrue(any("电脑端第1轮" in c and "电脑端第1轮回复" in c for c in chunks))
            b_after = reg.get("b-sync")
            self.assertGreater(b_after.last_synced_offset, 0)

            # 2. Simulate new PC-side turn appended directly to transcript.jsonl
            with open(tpath, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>电脑端第2轮新问题</USER_REQUEST>"}) + "\n")
                fh.write(json.dumps({"type": "PLANNER_RESPONSE", "response": "电脑端第2轮新回答"}) + "\n")

            # 3. Sending a phone message auto-catches-up PC turn 2 BEFORE answering the phone message!
            def on_send(addr: str, txt: str) -> None:
                with open(tpath, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"type": "USER_INPUT", "content": f"<USER_REQUEST>{txt}</USER_REQUEST>"}) + "\n")
                    fh.write(json.dumps({"type": "PLANNER_RESPONSE", "response": "手机端第3轮回复"}) + "\n")
                core.terminals[addr]["turn"] = 2

            core.on_send = on_send
            out.messages.clear()
            srv.handle_message({
                "jsonrpc": "2.0",
                "id": 42,
                "method": "session/prompt",
                "params": {"sessionId": "b-sync", "prompt": [{"type": "text", "text": "手机端追问"}]},
            })
            for t in srv._active_workers:
                t.join(timeout=5)
            chunks2 = [
                m["params"]["update"]["content"]["text"]
                for m in out.messages
                if m.get("method") == "session/update"
                and m["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
            ]
            self.assertTrue(any("已自动补齐电脑端新增对话" in c and "电脑端第2轮新回答" in c for c in chunks2))
            self.assertTrue(any("手机端第3轮回复" in c for c in chunks2))

    def test_pc_to_t3_mirror_watcher_and_zero_echo_replay(self) -> None:
        from unittest.mock import patch
        from herdr_t3_bridge.mirror_sync import MirrorStateStore, PcToT3MirrorWatcher, extract_completed_pc_turns

        with tempfile.TemporaryDirectory() as tmp:
            tpath = os.path.join(tmp, "transcript.jsonl")
            with open(tpath, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>旧问题</USER_REQUEST>"}) + "\n")
                fh.write(json.dumps({"type": "PLANNER_RESPONSE", "response": "旧回答"}) + "\n")
            initial_size = os.path.getsize(tpath)

            core = FakeCore()
            core.terminals["t1"] = {
                "address": "t1",
                "state": "live",
                "created_ms": 1000,
                "cwd": tmp,
                "title": "AGY",
                "status": {"state": "idle", "app": "antigravity"},
                "reported": True,
                "turn": 1,
                "labels": {"herdr.space": "sp-existing"},
            }
            reg = BindingRegistry(os.path.join(tmp, "bindings.json"))
            reg.upsert(
                SessionBinding(
                    binding_id="b-mir",
                    terminal_address="t1",
                    created_ms=1000,
                    core_id="core-1234",
                    provider="antigravity",
                    native_session_id="11111111-2222-4000-8000-000000000001",
                    transcript_path=tpath,
                    cwd=tmp,
                    project_name="demo",
                    title="AGY",
                    space_id="sp-existing",
                    tab_id="tb-1",
                    t3_thread_id="thread-mir-1",
                    synced=True,
                    last_synced_offset=initial_size,
                    last_synced_transcript=tpath,
                )
            )
            store = MirrorStateStore(os.path.join(tmp, "mirror.json"))
            out = CollectingWriter()
            srv = HerdrAcpServer(core=core, registry=reg, mirror_store=store, stdin=io.StringIO(""), stdout=out)

            # Append a new PC turn with an intermediate narration + final answer
            with open(tpath, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>电脑端自动镜像测试</USER_REQUEST>"}) + "\n")
                fh.write(json.dumps({"type": "PLANNER_RESPONSE", "response": "正在检查…", "tool_calls": [{"id": "c1", "name": "read"}]}) + "\n")
                fh.write(json.dumps({"type": "PLANNER_RESPONSE", "response": "电脑端最终完整答复"}) + "\n")

            # Verify extractor omits trailing turn when not settled, includes collapsed final reply when settled
            self.assertEqual(extract_completed_pc_turns("antigravity", tpath, byte_offset=initial_size, include_final_turn=False), [])
            settled_turns = extract_completed_pc_turns("antigravity", tpath, byte_offset=initial_size, include_final_turn=True)
            self.assertEqual(len(settled_turns), 1)
            self.assertEqual(settled_turns[0].user_text, "电脑端自动镜像测试")
            self.assertEqual(settled_turns[0].assistant_text, "电脑端最终完整答复")

            # While phone turn is active, watcher MUST skip this binding
            watcher = PcToT3MirrorWatcher(registry=reg, mirror_store=store, core=core, quiet_settle_sec=0.0)
            store.mark_phone_turn_active("b-mir")
            self.assertEqual(watcher.poll_once(), 0)
            store.clear_phone_turn_active("b-mir")

            # Simulate watcher dispatching T3 turn -> T3 invokes herdr-acp session/prompt
            dispatched: list[tuple[str, str]] = []

            def fake_dispatch(thread_id: str, user_text: str) -> bool:
                dispatched.append((thread_id, user_text))
                srv.handle_message({
                    "jsonrpc": "2.0",
                    "id": 51,
                    "method": "session/prompt",
                    "params": {"sessionId": "b-mir", "prompt": [{"type": "text", "text": user_text}]},
                })
                for t in srv._active_workers:
                    t.join(timeout=5)
                return True

            with patch("herdr_t3_bridge.mirror_sync.dispatch_t3_mirror_turn", side_effect=fake_dispatch):
                count = watcher.poll_once()

            self.assertEqual(count, 1)
            self.assertEqual(dispatched, [("thread-mir-1", "电脑端自动镜像测试")])
            # CRITICAL: Zero echo back into the PC Herdr terminal!
            self.assertEqual(core.sent, [])
            chunks = [
                m["params"]["update"]["content"]["text"]
                for m in out.messages
                if m.get("method") == "session/update"
                and m["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
            ]
            self.assertEqual(chunks, ["电脑端最终完整答复"])
            self.assertEqual(reg.get("b-mir").last_synced_offset, os.path.getsize(tpath))

    def test_mirror_skips_intermediate_tool_calls_and_rebinds_resumed_terminal(self) -> None:
        from unittest.mock import patch
        from herdr_t3_bridge.mirror_sync import MirrorStateStore, PcToT3MirrorWatcher, extract_completed_pc_turns
        from herdr_t3_bridge.session_resolver import ResolvedSession

        with tempfile.TemporaryDirectory() as tmp:
            tpath = os.path.join(tmp, "transcript.jsonl")
            # Mid-turn: user prompt + intermediate PLANNER_RESPONSE WITH tool_calls (NOT final!)
            with open(tpath, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>帮我查代理</USER_REQUEST>"}) + "\n")
                fh.write(json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "response": "我马上排查一下…",
                    "tool_calls": [{"id": "tc1", "name": "run_command"}],
                }) + "\n")

            # Even when include_final_turn=True, an intermediate tool-calling reply MUST NOT be emitted!
            self.assertEqual(
                extract_completed_pc_turns("antigravity", tpath, byte_offset=0, include_final_turn=True),
                [],
            )

            # Once the true final reply (no tool_calls) arrives, it MUST be emitted completely
            with open(tpath, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "PLANNER_RESPONSE", "response": "排查确认，完整结论如下…"}) + "\n")
            turns = extract_completed_pc_turns("antigravity", tpath, byte_offset=0, include_final_turn=True)
            self.assertEqual(len(turns), 1)
            self.assertEqual(turns[0].assistant_text, "排查确认，完整结论如下…")

            # Rebind test: old terminal t4c is dead, new live terminal t9x runs the same native_session_id
            core = FakeCore()
            core.terminals["t4c"] = {"address": "t4c", "state": "finished", "created_ms": 1000, "cwd": tmp}
            core.terminals["t9x"] = {
                "address": "t9x",
                "state": "live",
                "created_ms": 9000,
                "cwd": tmp,
                "title": "AGY",
                "status": {"state": "idle", "app": "antigravity"},
                "labels": {"herdr.space": "sp-new", "herdr.tab": "tb-new"},
            }
            reg = BindingRegistry(os.path.join(tmp, "bindings.json"))
            reg.upsert(
                SessionBinding(
                    binding_id="b-rebind",
                    terminal_address="t4c",
                    created_ms=1000,
                    core_id="core-1234",
                    provider="antigravity",
                    native_session_id="11111111-2222-4000-8000-000000000001",
                    transcript_path=tpath,
                    cwd=tmp,
                    project_name="demo",
                    title="AGY",
                    space_id="sp-old",
                    tab_id="tb-old",
                    t3_thread_id="thread-rebind-1",
                    synced=True,
                    last_synced_offset=os.path.getsize(tpath),
                    last_synced_transcript=tpath,
                )
            )
            store = MirrorStateStore(os.path.join(tmp, "mirror.json"))
            watcher = PcToT3MirrorWatcher(registry=reg, mirror_store=store, core=core, quiet_settle_sec=0.0)
            fake_res = ResolvedSession("antigravity", "11111111-2222-4000-8000-000000000001", tpath)
            with patch("herdr_t3_bridge.mirror_sync.resolve_live_session", return_value=fake_res):
                watcher.poll_once()

            updated = reg.get("b-rebind")
            self.assertEqual(updated.terminal_address, "t9x")
            self.assertEqual(updated.created_ms, 9000)
            self.assertEqual(core.terminals["t9x"]["labels"].get("herdr.t3.synced"), "1")
            self.assertEqual(core.terminals["t9x"]["labels"].get("herdr.t3.binding"), "b-rebind")


if __name__ == "__main__":
    unittest.main()
