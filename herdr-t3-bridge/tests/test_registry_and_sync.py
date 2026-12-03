"""Tests for BindingRegistry, resume command construction, and catalog directoryKey."""

from __future__ import annotations

import os
import tempfile
import unittest

from herdr_t3_bridge.catalog import directory_key
from herdr_t3_bridge.config import build_agent_start_argv
from herdr_t3_bridge.core_client import CoreClient, CoreUnavailableError, is_herdr_core_running
from herdr_t3_bridge.registry import BindingRegistry, SessionBinding


class RegistryAndConfigTests(unittest.TestCase):
    def test_resume_command_builders(self) -> None:
        codex_argv = build_agent_start_argv("codex", "uuid-1", use_login_shell_wrapper=False)
        self.assertEqual(codex_argv, ["codex", "--no-daemon", "--approve-for-me", "resume", "uuid-1"])

        claude_argv = build_agent_start_argv("claude", "uuid-2", use_login_shell_wrapper=False)
        self.assertEqual(claude_argv, ["claude", "--permission-mode", "auto", "--resume", "uuid-2"])

        agy_argv = build_agent_start_argv("antigravity", "uuid-3", use_login_shell_wrapper=False)
        self.assertEqual(agy_argv, ["agy", "--mode", "auto", "--conversation", "uuid-3"])

        wrapped = build_agent_start_argv("codex", "uuid-1", use_login_shell_wrapper=True)
        self.assertEqual(wrapped[0], "sh")
        self.assertEqual(wrapped[-5:], ["codex", "--no-daemon", "--approve-for-me", "resume", "uuid-1"])

    def test_binding_registry_atomic_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reg = BindingRegistry(os.path.join(tmp, "bindings.json"))
            b = SessionBinding(
                binding_id="herdr-c1-t3m-123",
                terminal_address="t3m",
                created_ms=123,
                core_id="c1",
                provider="codex",
                native_session_id="sid-1",
                transcript_path="/tmp/x.jsonl",
                cwd="/home/demo-user",
                project_name="demo-user",
                title="排查",
                space_id="sp1",
                tab_id="tb1",
            )
            reg.upsert(b)
            found = reg.find_by_terminal("t3m", 123)
            self.assertIsNotNone(found)
            self.assertEqual(found.binding_id, "herdr-c1-t3m-123")

            reg.update("herdr-c1-t3m-123", synced=False, t3_thread_id="th-9")
            reloaded = reg.get("herdr-c1-t3m-123")
            self.assertFalse(reloaded.synced)
            self.assertEqual(reloaded.t3_thread_id, "th-9")

    def test_directory_key_wsl_case_sensitive(self) -> None:
        self.assertEqual(directory_key("wsl", "/mnt/e/App/"), directory_key("wsl", "/mnt/e/App"))
        self.assertNotEqual(directory_key("wsl", "/mnt/e/App"), directory_key("wsl", "/mnt/e/app"))

    def test_core_client_disallow_autostart_never_spawns_when_socket_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_sock = os.path.join(tmp, "default.sock")
            self.assertFalse(is_herdr_core_running(missing_sock))
            client = CoreClient(allow_autostart=False, socket_path=missing_sock)
            with self.assertRaises(CoreUnavailableError):
                client.hello()


if __name__ == "__main__":
    unittest.main()
