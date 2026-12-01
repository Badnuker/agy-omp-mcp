"""Minimal zero-dependency MCP stdio server bridging Antigravity to local `omp`."""

from __future__ import annotations

import json
import sys
import threading
from typing import Any, BinaryIO

from . import __version__
from .omp_client import (
    BackgroundTask,
    BackgroundTaskManager,
    OmpError,
    OmpRunResult,
    get_omp_model_config,
    list_omp_models,
    run_omp,
)

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

MODEL_DISCLOSURE_INSTRUCTION = (
    "重要提示：调用本工具及向用户汇报结果时，必须明确告知用户当前通过 omp 调用的模型名称"
    "（以返回结果中的模型提示行为准）。"
)

TOOLS: list[dict[str, Any]] = [
    {
        "name": "omp_get_model",
        "description": (
            "查询本机 omp 当前默认配置的模型、各角色模型（default/smol/slow/plan）、预设与思考深度，"
            "也可按需列出或搜索本机可用模型列表。"
            + MODEL_DISCLOSURE_INSTRUCTION
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "list_available": {
                    "type": "boolean",
                    "description": "是否同时查询 `omp models --json` 返回本机可用模型列表（默认 false）。",
                    "default": False,
                },
                "filter": {
                    "type": "string",
                    "description": "当 list_available 为 true 时，按 provider/id/name 子串过滤模型。",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "omp_ask",
        "description": (
            "以只读模式调用本机 omp 进行问答、代码审查、架构建议或问题诊断（禁止修改文件与执行写入命令）。"
            + MODEL_DISCLOSURE_INSTRUCTION
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "要向 omp 提问或审查的内容。",
                },
                "cwd": {
                    "type": "string",
                    "description": "可选的项目工作目录（供 omp 只读检索代码）。",
                },
                "model": {
                    "type": "string",
                    "description": "可选，指定本次调用使用的 omp 模型（如 openai-codex/gpt-6.2-sol 或模糊名称）；不传则使用本机 omp 默认模型。",
                },
                "thinking": {
                    "type": "string",
                    "enum": ["off", "minimal", "low", "medium", "high", "xhigh", "max", "auto"],
                    "description": "可选，覆盖本次思考深度。",
                },
                "session_id": {
                    "type": "string",
                    "description": "可选，传入上次返回的 session_id 以继续同一多轮会话。",
                },
                "allow_codebase_read": {
                    "type": "boolean",
                    "description": "是否允许 omp 使用只读工具（read/grep/glob）查看 cwd 下的代码（默认 true；设为 false 则纯文本问答）。",
                    "default": True,
                },
                "timeout_seconds": {
                    "type": "integer",
                    "description": "超时时间（秒），默认 300。",
                    "default": 300,
                    "minimum": 10,
                    "maximum": 3600,
                },
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "omp_run_task",
        "description": (
            "同步委托本机 omp 在指定项目目录中执行编码、重构、调试或验证任务（允许读写与命令执行，自动审批工具调用）。"
            + MODEL_DISCLOSURE_INSTRUCTION
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "清晰、有边界的任务说明与验收标准。",
                },
                "cwd": {
                    "type": "string",
                    "description": "目标项目目录的绝对路径。",
                },
                "model": {
                    "type": "string",
                    "description": "可选，指定本次任务使用的 omp 模型；不传则使用本机 omp 默认模型。",
                },
                "thinking": {
                    "type": "string",
                    "enum": ["off", "minimal", "low", "medium", "high", "xhigh", "max", "auto"],
                    "description": "可选，覆盖本次思考深度。",
                },
                "session_id": {
                    "type": "string",
                    "description": "可选，传入上次返回的 session_id 继续同一会话。",
                },
                "tools": {
                    "type": "string",
                    "description": "可选，逗号分隔的 omp 内置或扩展工具白名单；不传则使用本机 omp 默认工具集。",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "description": "超时时间（秒），默认 600。",
                    "default": 600,
                    "minimum": 10,
                    "maximum": 7200,
                },
            },
            "required": ["prompt", "cwd"],
            "additionalProperties": False,
        },
    },
    {
        "name": "omp_start_task",
        "description": (
            "在后台异步启动一个较耗时的本机 omp 任务，立即返回 task_id 与当前配置的模型，避免同步等待超时。"
            "后续配合 omp_task_status 轮询进度或 omp_cancel_task 取消。"
            + MODEL_DISCLOSURE_INSTRUCTION
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "任务说明。",
                },
                "cwd": {
                    "type": "string",
                    "description": "目标项目目录的绝对路径。",
                },
                "model": {
                    "type": "string",
                    "description": "可选，指定本次任务使用的 omp 模型；不传则使用本机 omp 默认模型。",
                },
                "thinking": {
                    "type": "string",
                    "enum": ["off", "minimal", "low", "medium", "high", "xhigh", "max", "auto"],
                    "description": "可选，覆盖本次思考深度。",
                },
                "session_id": {
                    "type": "string",
                    "description": "可选，传入上次返回的 session_id 继续同一会话。",
                },
                "read_only": {
                    "type": "boolean",
                    "description": "是否以只读模式运行（默认 false）。",
                    "default": False,
                },
                "tools": {
                    "type": "string",
                    "description": "可选，逗号分隔的 omp 工具列表（仅 read_only=false 时生效）。",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "description": "超时时间（秒），默认 900。",
                    "default": 900,
                    "minimum": 10,
                    "maximum": 7200,
                },
            },
            "required": ["prompt", "cwd"],
            "additionalProperties": False,
        },
    },
    {
        "name": "omp_task_status",
        "description": (
            "查询由 omp_start_task 启动的后台 omp 任务状态、实时识别到的模型名称、工具活动以及最终输出。"
            + MODEL_DISCLOSURE_INSTRUCTION
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "omp_start_task 返回的 task_id。",
                },
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "omp_cancel_task",
        "description": (
            "取消正在运行的后台 omp 任务并终止对应的本地 omp 进程。"
            + MODEL_DISCLOSURE_INSTRUCTION
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "omp_start_task 返回的 task_id。",
                },
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
    },
]


def _parse_timeout(raw: Any, *, default: int, minimum: int, maximum: int) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise OmpError(f"参数 `timeout_seconds` 必须为整数（范围 {minimum}-{maximum}）。")
    if raw < minimum or raw > maximum:
        raise OmpError(f"参数 `timeout_seconds` 超出允许范围（{minimum}-{maximum} 秒）：{raw}")
    return raw


def format_run_result_text(result: OmpRunResult, *, mode_label: str) -> str:
    """Format an OmpRunResult with an unmistakable model disclosure header."""
    lines: list[str] = [
        f"当前通过 omp 调用的模型：{result.display_model}",
    ]
    if len(result.models_used) > 1:
        lines.append(f"本次执行涉及的模型：{', '.join(result.models_used)}")

    meta_parts = [f"模式: {mode_label}"]
    if result.thinking_level:
        meta_parts.append(f"Thinking: {result.thinking_level}")
    if result.session_id:
        meta_parts.append(f"Session: {result.session_id}")
    if result.duration_ms:
        meta_parts.append(f"耗时: {result.duration_ms / 1000:.2f}s")
    total_tokens = result.usage.get("totalTokens")
    if total_tokens:
        meta_parts.append(f"Tokens: {total_tokens}")
    lines.append(" | ".join(meta_parts))

    if result.tools_used:
        tool_counts: dict[str, int] = {}
        for item in result.tools_used:
            tname = str(item.get("tool") or "unknown")
            tool_counts[tname] = tool_counts.get(tname, 0) + 1
        summary = ", ".join(f"{k}×{v}" for k, v in tool_counts.items())
        lines.append(f"omp 工具调用：{summary}")

    lines.append(
        "[提示：请在回复用户时明确说明上述 omp 调用的模型名称]"
    )
    lines.append("")

    if result.text:
        lines.append(result.text)
    if result.error:
        if result.text:
            lines.append("")
        lines.append(f"[Error] {result.error}")

    return "\n".join(lines).strip()


def format_background_task_text(task: BackgroundTask) -> str:
    """Format background task status with the active/configured model prominently shown."""
    if task.result is not None and task.status in ("completed", "failed", "cancelled"):
        mode_label = "异步只读" if task.read_only else "异步任务"
        body = format_run_result_text(task.result, mode_label=mode_label)
        lines = body.splitlines()
        task_line = f"Task ID: {task.task_id} | 状态: {task.status}"
        if lines:
            return "\n".join([lines[0], task_line, *lines[1:]])
        return task_line

    lines = [
        f"当前通过 omp 调用的模型：{task.current_model}",
        f"Task ID: {task.task_id} | 状态: {task.status} | 已运行: {task.elapsed_seconds:.1f}s",
    ]
    if task.cwd:
        lines.append(f"工作目录：{task.cwd}")
    if task.recent_tools:
        lines.append(f"最近工具活动：{', '.join(task.recent_tools[-5:])}")
    lines.append("[提示：请向用户明确说明当前通过 omp 调用的模型名称]")
    return "\n".join(lines)


class OmpMcpServer:
    """JSON-RPC 2.0 MCP server over stdio."""

    def __init__(
        self,
        stdin: BinaryIO | None = None,
        stdout: BinaryIO | None = None,
        stderr: Any | None = None,
    ) -> None:
        self._stdin = stdin or sys.stdin.buffer
        self._stdout = stdout or sys.stdout.buffer
        self._stderr = stderr or sys.stderr
        self._write_lock = threading.Lock()
        self._inflight_lock = threading.Lock()
        self._inflight_cancels: dict[Any, threading.Event] = {}
        self._tasks = BackgroundTaskManager()
        self._client_protocol_version: str = DEFAULT_PROTOCOL_VERSION

    def _log_stderr(self, msg: str) -> None:
        try:
            self._stderr.write(f"[agy-omp-mcp] {msg}\n")
            self._stderr.flush()
        except Exception:
            pass

    def send_message(self, payload: dict[str, Any]) -> None:
        encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            self._stdout.write(encoded)
            self._stdout.flush()

    def send_response(self, req_id: Any, result: dict[str, Any]) -> None:
        self.send_message({"jsonrpc": "2.0", "id": req_id, "result": result})

    def send_error(self, req_id: Any, code: int, message: str, data: Any = None) -> None:
        err: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        self.send_message({"jsonrpc": "2.0", "id": req_id, "error": err})

    def send_log_notification(self, message: str, level: str = "info") -> None:
        self._log_stderr(message)
        try:
            self.send_message(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/message",
                    "params": {
                        "level": level,
                        "logger": "agy-omp-mcp",
                        "data": message,
                    },
                }
            )
        except Exception:
            pass

    def send_progress_notification(
        self, progress_token: Any, progress: float, message: str
    ) -> None:
        if progress_token is None:
            return
        try:
            self.send_message(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/progress",
                    "params": {
                        "progressToken": progress_token,
                        "progress": progress,
                        "message": message,
                    },
                }
            )
        except Exception:
            pass

    def _make_tool_result(
        self,
        text: str,
        *,
        is_error: bool = False,
    ) -> dict[str, Any]:
        return {
            "content": [{"type": "text", "text": text}],
            "isError": is_error,
        }

    def _handle_omp_get_model(self, args: dict[str, Any]) -> dict[str, Any]:
        config = get_omp_model_config()
        list_available = bool(args.get("list_available", False))
        filter_text = args.get("filter")
        available: list[dict[str, Any]] | None = None
        if list_available:
            available = list_omp_models(filter_text=str(filter_text) if filter_text else None)

        default_model = config.get("default_model") or "未显式配置（使用 omp 内置默认）"
        lines = [
            f"当前通过 omp 调用的默认模型：{default_model}",
            f"omp 版本：{config.get('omp_version') or 'unknown'} | 路径：{config.get('omp_binary')}",
            f"默认思考深度：{config.get('default_thinking_level') or 'auto'}",
        ]
        roles = config.get("model_roles") or {}
        if roles:
            role_str = ", ".join(f"{k}={v}" for k, v in roles.items())
            lines.append(f"模型角色配置：{role_str}")
        presets = config.get("model_presets") or {}
        if presets:
            lines.append(f"已保存预设：{', '.join(presets.keys())}")
        if available is not None:
            lines.append("")
            lines.append(f"本机可用模型（共 {len(available)} 个）：")
            for item in available[:50]:
                name_part = f" ({item['name']})" if item.get("name") else ""
                lines.append(f"- {item['selector']}{name_part}")
            if len(available) > 50:
                lines.append(f"... 其余 {len(available) - 50} 个模型已省略，可传入 filter 精确搜索。")

        return self._make_tool_result("\n".join(lines))

    def _handle_omp_sync_call(
        self,
        args: dict[str, Any],
        *,
        read_only: bool,
        cancel_event: threading.Event,
        progress_token: Any,
    ) -> dict[str, Any]:
        prompt = args.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise OmpError("参数 `prompt` 必须为非空字符串。")
        cwd = args.get("cwd")
        if not read_only and (not isinstance(cwd, str) or not cwd.strip()):
            raise OmpError("参数 `cwd` 必须为有效的项目目录路径。")
        if cwd is not None and not isinstance(cwd, str):
            raise OmpError("参数 `cwd` 必须为字符串。")

        model = args.get("model")
        if model is not None and not isinstance(model, str):
            raise OmpError("参数 `model` 必须为字符串。")
        thinking = args.get("thinking")
        if thinking is not None and not isinstance(thinking, str):
            raise OmpError("参数 `thinking` 必须为字符串。")
        session_id = args.get("session_id")
        if session_id is not None and not isinstance(session_id, str):
            raise OmpError("参数 `session_id` 必须为字符串。")
        tools = args.get("tools")
        if tools is not None and not isinstance(tools, str):
            raise OmpError("参数 `tools` 必须为字符串。")
        allow_codebase_read = bool(args.get("allow_codebase_read", True))
        default_timeout = 300 if read_only else 600
        max_timeout = 3600 if read_only else 7200
        timeout_seconds = _parse_timeout(
            args.get("timeout_seconds"), default=default_timeout, minimum=10, maximum=max_timeout
        )

        configured_default: str | None = None
        if not model:
            try:
                configured_default = get_omp_model_config(timeout=8.0).get("default_model")
            except Exception:
                configured_default = None

        initial_model_label = model.strip() if model else (configured_default or "omp 默认模型")
        start_msg = f"正在通过 omp 调用模型：{initial_model_label}"
        self.send_log_notification(start_msg)
        self.send_progress_notification(progress_token, 1, start_msg)

        progress_step = 1

        def _on_model_detected(detected: str) -> None:
            nonlocal progress_step
            progress_step += 1
            msg = f"当前通过 omp 实际调用的模型：{detected}"
            self.send_log_notification(msg)
            self.send_progress_notification(progress_token, progress_step, msg)

        def _on_tool_event(tool_name: str, _tool_args: dict[str, Any]) -> None:
            nonlocal progress_step
            progress_step += 1
            self.send_progress_notification(
                progress_token, progress_step, f"omp 正在执行工具：{tool_name}"
            )

        result = run_omp(
            prompt=prompt,
            cwd=cwd,
            model=model,
            thinking=thinking,
            session_id=session_id,
            read_only=read_only,
            allow_codebase_read=allow_codebase_read,
            tools=tools,
            timeout_seconds=timeout_seconds,
            configured_default_model=configured_default,
            on_model_detected=_on_model_detected,
            on_tool_event=_on_tool_event,
            cancel_event=cancel_event,
        )
        mode_label = "只读问答/审查" if read_only else "任务执行"
        text = format_run_result_text(result, mode_label=mode_label)
        return self._make_tool_result(
            text,
            is_error=not result.ok,
        )

    def _handle_omp_start_task(self, args: dict[str, Any]) -> dict[str, Any]:
        prompt = args.get("prompt")
        cwd = args.get("cwd")
        if not isinstance(prompt, str) or not prompt.strip():
            raise OmpError("参数 `prompt` 必须为非空字符串。")
        if not isinstance(cwd, str) or not cwd.strip():
            raise OmpError("参数 `cwd` 必须为有效的项目目录路径。")

        model = args.get("model") if isinstance(args.get("model"), str) else None
        thinking = args.get("thinking") if isinstance(args.get("thinking"), str) else None
        session_id = args.get("session_id") if isinstance(args.get("session_id"), str) else None
        read_only = bool(args.get("read_only", False))
        tools = args.get("tools") if isinstance(args.get("tools"), str) else None
        timeout_seconds = _parse_timeout(
            args.get("timeout_seconds"), default=900, minimum=10, maximum=7200
        )

        def _on_bg_model(task_id: str, detected: str) -> None:
            self.send_log_notification(f"后台任务 {task_id} 当前通过 omp 实际调用的模型：{detected}")

        task = self._tasks.start_task(
            prompt=prompt,
            cwd=cwd,
            model=model,
            thinking=thinking,
            session_id=session_id,
            read_only=read_only,
            tools=tools,
            timeout_seconds=timeout_seconds,
            on_model_detected=_on_bg_model,
        )
        self.send_log_notification(
            f"已启动后台 omp 任务 {task.task_id}，当前通过 omp 调用的模型：{task.current_model}"
        )
        text = (
            f"当前通过 omp 调用的模型：{task.current_model}\n"
            f"已启动后台 omp 任务，Task ID: {task.task_id}（状态: {task.status}）\n"
            f"工作目录：{task.cwd}\n"
            "请使用 `omp_task_status` 查询进度与最终结果。\n"
            "[提示：请立即向用户说明当前通过 omp 调用的模型名称]"
        )
        return self._make_tool_result(text)

    def _handle_omp_task_status(self, args: dict[str, Any]) -> dict[str, Any]:
        task_id = args.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise OmpError("参数 `task_id` 必须为非空字符串。")
        task = self._tasks.get_task(task_id.strip())
        if task is None:
            raise OmpError(f"未找到 task_id 为 '{task_id}' 的后台任务。")

        text = format_background_task_text(task)
        is_error = task.status == "failed"
        return self._make_tool_result(text, is_error=is_error)

    def _handle_omp_cancel_task(self, args: dict[str, Any]) -> dict[str, Any]:
        task_id = args.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise OmpError("参数 `task_id` 必须为非空字符串。")
        task = self._tasks.cancel_task(task_id.strip())
        if task is None:
            raise OmpError(f"未找到 task_id 为 '{task_id}' 的后台任务。")
        text = (
            f"当前通过 omp 调用的模型：{task.current_model}\n"
            f"已请求取消后台任务 {task.task_id}（当前状态：{task.status}）。"
        )
        return self._make_tool_result(text)

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None,
        *,
        cancel_event: threading.Event | None = None,
        progress_token: Any = None,
    ) -> dict[str, Any]:
        args = arguments if isinstance(arguments, dict) else {}
        effective_cancel = cancel_event or threading.Event()
        try:
            if name == "omp_get_model":
                return self._handle_omp_get_model(args)
            if name == "omp_ask":
                return self._handle_omp_sync_call(
                    args,
                    read_only=True,
                    cancel_event=effective_cancel,
                    progress_token=progress_token,
                )
            if name == "omp_run_task":
                return self._handle_omp_sync_call(
                    args,
                    read_only=False,
                    cancel_event=effective_cancel,
                    progress_token=progress_token,
                )
            if name == "omp_start_task":
                return self._handle_omp_start_task(args)
            if name == "omp_task_status":
                return self._handle_omp_task_status(args)
            if name == "omp_cancel_task":
                return self._handle_omp_cancel_task(args)
            raise OmpError(f"Unknown tool: {name}")
        except OmpError as exc:
            return self._make_tool_result(f"[OMP Error] {exc}", is_error=True)
        except Exception as exc:
            return self._make_tool_result(f"[Unexpected Error] {exc}", is_error=True)

    def handle_request(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        req_id = message.get("id")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}

        # Notifications (no id)
        if req_id is None:
            if method == "notifications/cancelled":
                target_id = params.get("requestId")
                with self._inflight_lock:
                    ev = self._inflight_cancels.get(target_id)
                if ev is not None:
                    ev.set()
            return

        if method == "initialize":
            requested_ver = params.get("protocolVersion")
            if isinstance(requested_ver, str) and requested_ver in SUPPORTED_PROTOCOL_VERSIONS:
                negotiated = requested_ver
            else:
                negotiated = DEFAULT_PROTOCOL_VERSION
            self._client_protocol_version = negotiated
            self.send_response(
                req_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "logging": {},
                    },
                    "serverInfo": {
                        "name": "agy-omp-mcp",
                        "version": __version__,
                    },
                    "instructions": (
                        "本 MCP 服务用于将任务委托给本机 omp (oh-my-pi)。"
                        "每次调用 omp_* 工具时，请务必向用户明确提示当前通过 omp 调用的模型名称。"
                    ),
                },
            )
            return

        if method == "ping":
            self.send_response(req_id, {})
            return

        if method == "logging/setLevel":
            self.send_response(req_id, {})
            return

        if method == "tools/list":
            self.send_response(req_id, {"tools": TOOLS})
            return

        if method == "tools/call":
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or not tool_name:
                self.send_error(req_id, -32602, "Invalid params: missing tool name")
                return
            arguments = params.get("arguments")
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            progress_token = meta.get("progressToken")

            cancel_event = threading.Event()
            with self._inflight_lock:
                self._inflight_cancels[req_id] = cancel_event

            def _run_tool() -> None:
                try:
                    result = self.call_tool(
                        tool_name,
                        arguments if isinstance(arguments, dict) else {},
                        cancel_event=cancel_event,
                        progress_token=progress_token,
                    )
                    if not cancel_event.is_set():
                        self.send_response(req_id, result)
                finally:
                    with self._inflight_lock:
                        self._inflight_cancels.pop(req_id, None)

            thread = threading.Thread(target=_run_tool, daemon=True)
            thread.start()
            return

        self.send_error(req_id, -32601, f"Method not found: {method}")

    def serve_forever(self) -> None:
        """Read newline-delimited JSON-RPC messages from stdin until EOF."""
        try:
            for raw_line in self._stdin:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except json.JSONDecodeError as exc:
                    self.send_error(None, -32700, f"Parse error: {exc}")
                    continue
                if not isinstance(message, dict):
                    self.send_error(None, -32600, "Invalid Request: expected JSON object")
                    continue
                self.handle_request(message)
        finally:
            with self._inflight_lock:
                for ev in self._inflight_cancels.values():
                    ev.set()
            self._tasks.cancel_all()


def main() -> None:
    server = OmpMcpServer()
    server.serve_forever()
