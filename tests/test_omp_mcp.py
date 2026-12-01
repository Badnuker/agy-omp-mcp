"""Unit tests for agy-omp-mcp."""

from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch

from omp_mcp.omp_client import (
    BackgroundTask,
    OmpError,
    OmpEventAccumulator,
    OmpRunResult,
    build_omp_command,
)
from omp_mcp.server import OmpMcpServer, format_background_task_text, format_run_result_text


class TestBuildOmpCommand(unittest.TestCase):
    def test_read_only_with_codebase_read(self) -> None:
        cmd = build_omp_command(
            omp_bin="omp",
            prompt="Review auth flow",
            cwd="/repo",
            model="opus",
            thinking="high",
            session_id="sess-123",
            read_only=True,
            allow_codebase_read=True,
            max_time=120,
        )
        self.assertEqual(
            cmd,
            [
                "omp",
                "--mode",
                "json",
                "-p",
                "--cwd",
                "/repo",
                "--model",
                "opus",
                "--thinking",
                "high",
                "--resume",
                "sess-123",
                "--no-tools",
                "--tools",
                "read,grep,glob",
                "--max-time",
                "120",
                "Review auth flow",
            ],
        )

    def test_read_only_pure_text(self) -> None:
        cmd = build_omp_command(
            omp_bin="omp",
            prompt="Explain MCP",
            read_only=True,
            allow_codebase_read=False,
            ephemeral=True,
        )
        self.assertIn("--no-tools", cmd)
        self.assertNotIn("--tools", cmd)
        self.assertIn("--no-session", cmd)

    def test_write_task_enables_auto_approve(self) -> None:
        cmd = build_omp_command(
            omp_bin="omp",
            prompt="Fix bug",
            cwd="/repo",
            read_only=False,
            tools="read,edit,bash",
        )
        self.assertIn("--auto-approve", cmd)
        self.assertIn("--tools", cmd)
        self.assertIn("read,edit,bash", cmd)
        self.assertNotIn("--no-tools", cmd)

    def test_invalid_thinking_level_raises(self) -> None:
        with self.assertRaises(OmpError):
            build_omp_command(omp_bin="omp", prompt="hi", thinking="turbo")


class TestOmpEventAccumulator(unittest.TestCase):
    def test_extracts_model_session_usage_tools_and_final_text(self) -> None:
        detected: list[str] = []
        acc = OmpEventAccumulator(
            configured_default_model="openai-codex/gpt-6.2-sol",
            on_model_detected=detected.append,
        )
        events = [
            {"type": "session", "id": "sid-001", "cwd": "D:/repo"},
            {"type": "thinking_level_changed", "resolved": "medium"},
            {
                "type": "message_start",
                "message": {
                    "role": "assistant",
                    "provider": "openai-codex",
                    "model": "gpt-6.2-sol",
                    "content": [],
                },
            },
            {
                "type": "tool_execution_start",
                "toolName": "read",
                "args": {"path": "src/app.py"},
            },
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "provider": "openai-codex",
                    "model": "gpt-6.2-sol",
                    "content": [{"type": "text", "text": "All checks passed."}],
                    "usage": {
                        "input": 1000,
                        "output": 20,
                        "cacheRead": 500,
                        "cacheWrite": 0,
                        "totalTokens": 1520,
                        "cost": {"total": 0.0025},
                    },
                    "stopReason": "stop",
                },
            },
            {
                "type": "agent_end",
                "messages": [
                    {
                        "role": "assistant",
                        "provider": "openai-codex",
                        "model": "gpt-6.2-sol",
                        "content": [{"type": "text", "text": "All checks passed."}],
                    }
                ],
            },
        ]
        for ev in events:
            acc.feed_line(json.dumps(ev))

        res = acc.build_result(returncode=0, duration_ms=1250)
        self.assertTrue(res.ok)
        self.assertEqual(detected, ["openai-codex/gpt-6.2-sol"])
        self.assertEqual(res.display_model, "openai-codex/gpt-6.2-sol")
        self.assertEqual(res.session_id, "sid-001")
        self.assertEqual(res.thinking_level, "medium")
        self.assertEqual(res.text, "All checks passed.")
        self.assertEqual(res.usage["totalTokens"], 1520)
        self.assertEqual(len(res.tools_used), 1)
        self.assertEqual(res.tools_used[0]["tool"], "read")

        formatted = format_run_result_text(res, mode_label="只读问答/审查")
        self.assertTrue(formatted.startswith("当前通过 omp 调用的模型：openai-codex/gpt-6.2-sol"))
        self.assertIn("Session: sid-001", formatted)
        self.assertIn("All checks passed.", formatted)

    def test_tracks_multiple_models_when_switched(self) -> None:
        acc = OmpEventAccumulator()
        acc.feed_line(
            json.dumps(
                {
                    "type": "message_start",
                    "message": {"role": "assistant", "provider": "anthropic", "model": "claude-opus-4"},
                }
            )
        )
        acc.feed_line(
            json.dumps(
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "provider": "deepseek",
                        "model": "deepseek-flash",
                        "content": [{"type": "text", "text": "Done"}],
                    },
                }
            )
        )
        res = acc.build_result(returncode=0, duration_ms=500)
        self.assertEqual(res.models_used, ["anthropic/claude-opus-4", "deepseek/deepseek-flash"])
        formatted = format_run_result_text(res, mode_label="任务执行")
        self.assertIn("本次执行涉及的模型：anthropic/claude-opus-4, deepseek/deepseek-flash", formatted)


class TestMcpServerProtocol(unittest.TestCase):
    def _make_server(self) -> tuple[OmpMcpServer, io.BytesIO]:
        out = io.BytesIO()
        err = io.StringIO()
        server = OmpMcpServer(stdin=io.BytesIO(), stdout=out, stderr=err)
        return server, out

    def _read_messages(self, buf: io.BytesIO) -> list[dict]:
        raw = buf.getvalue().decode("utf-8").strip().splitlines()
        return [json.loads(line) for line in raw if line.strip()]

    def test_initialize_and_tools_list(self) -> None:
        server, out = self._make_server()
        server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "clientInfo": {"name": "test"}},
            }
        )
        server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})

        msgs = self._read_messages(out)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("模型", msgs[0]["result"]["instructions"])
        tool_names = [t["name"] for t in msgs[1]["result"]["tools"]]
        self.assertEqual(
            tool_names,
            [
                "omp_get_model",
                "omp_ask",
                "omp_run_task",
                "omp_start_task",
                "omp_task_status",
                "omp_cancel_task",
            ],
        )

    @patch("omp_mcp.server.get_omp_model_config")
    @patch("omp_mcp.server.run_omp")
    def test_omp_ask_emits_model_notification_and_banner(
        self, mock_run_omp, mock_get_config
    ) -> None:
        mock_get_config.return_value = {"default_model": "openai-codex/gpt-6.2-sol"}

        def _fake_run(**kwargs):
            cb = kwargs.get("on_model_detected")
            if cb:
                cb("openai-codex/gpt-6.2-sol")
            return OmpRunResult(
                ok=True,
                text="42",
                model="openai-codex/gpt-6.2-sol",
                provider="openai-codex",
                model_id="gpt-6.2-sol",
                models_used=["openai-codex/gpt-6.2-sol"],
                session_id="sess-xyz",
                thinking_level="low",
                duration_ms=420,
            )

        mock_run_omp.side_effect = _fake_run
        server, out = self._make_server()
        res = server.call_tool("omp_ask", {"prompt": "What is 6*7?"}, progress_token="pt-1")

        self.assertFalse(res["isError"])
        text = res["content"][0]["text"]
        self.assertTrue(text.startswith("当前通过 omp 调用的模型：openai-codex/gpt-6.2-sol"))
        self.assertIn("42", text)

        notifs = self._read_messages(out)
        log_notifs = [m for m in notifs if m.get("method") == "notifications/message"]
        prog_notifs = [m for m in notifs if m.get("method") == "notifications/progress"]
        self.assertTrue(any("openai-codex/gpt-6.2-sol" in m["params"]["data"] for m in log_notifs))
        self.assertTrue(any(m["params"]["progressToken"] == "pt-1" for m in prog_notifs))

    def test_timeout_seconds_validation(self) -> None:
        server, _ = self._make_server()
        res = server.call_tool("omp_ask", {"prompt": "hi", "timeout_seconds": 0})
        self.assertTrue(res["isError"])
        self.assertIn("timeout_seconds", res["content"][0]["text"])

    def test_completed_background_task_keeps_model_on_first_line(self) -> None:
        task = BackgroundTask(
            task_id="abc123",
            prompt_preview="demo",
            cwd="/repo",
            read_only=False,
            status="completed",
            result=OmpRunResult(
                ok=True,
                text="Done",
                model="openai-codex/gpt-6.2-sol",
                session_id="sess-9",
                duration_ms=800,
            ),
        )
        text = format_background_task_text(task)
        lines = text.splitlines()
        self.assertEqual(lines[0], "当前通过 omp 调用的模型：openai-codex/gpt-6.2-sol")
        self.assertIn("Task ID: abc123", lines[1])


if __name__ == "__main__":
    unittest.main()
